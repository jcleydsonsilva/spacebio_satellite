"""Run by the toolbox's Python (it has numpy): reads bowtie2's SAM on standard input and keeps where the fragments of the genome start.

    bowtie2 ... | python chipseq_tags.py config.json out.tags out.json

Kept: reads (pairs) mapped once (MAPQ of the config, both mates for a pair), on the config's chromosomes (not the mitochondrion, the plastid or
loose scaffolds), and only one of those with the same position (PCR duplicates). What is written says where fragments lie, not what their
sequence is.

``out.tags`` (the same bytes on every computer): a line ``SBT1``, a line of JSON ``{"chromosomes": [[name, length, n, m]...], "layout", "read_length"}``
and then the numbers, chromosome by chromosome, as differences from the one before, their bytes grouped by weight (all lowest bytes first...):
* SINGLE: 0-based 5' ends, 32 bits: the ``n`` of the plus strand, then the ``m`` of the minus strand.
* PAIRED: 0-based starts of the ``n`` fragments (32 bits; ``m`` is 0), and after all of them the fragments' lengths (16 bits), grouped the same way.
"""
import json
import re
import sys
from array import array
from collections import Counter

import numpy as np

CIGAR = re.compile(rb"(\d+)([MDN=X])")


def reference_length(cigar, known={}):
    if cigar not in known:
        known[cigar] = sum(int(n) for n, _op in CIGAR.findall(cigar))
    return known[cigar]


def read_sam(stream, paired, mapq, keep, organelles):
    """``({chromosome: (first numbers, second numbers)}, tallies, read lengths)``."""
    found = {name: (array("I"), array("I")) for name in keep}
    tally, lengths, first = Counter(), Counter(), None
    for line in stream:
        if line[:1] == b"@":
            continue
        cells = line.split(b"\t", 9)
        flag = int(cells[1])
        if flag & 0x904:                                      # unmapped, secondary or supplementary
            continue
        if paired:
            if not flag & 2:
                continue
            if first is None or first[0] != cells[0]:
                first = cells
                continue
            quality, cells, first = min(int(first[4]), int(cells[4])), first, None
        else:
            quality = int(cells[4])
        tally["mapped"] += 1
        chrom = cells[2]
        if chrom in organelles:
            tally["organelle"] += 1
            continue
        if chrom not in found:
            tally["other_sequences"] += 1
            continue
        if quality < mapq:
            tally["low_mapq"] += 1
            continue
        start, span = int(cells[3]) - 1, reference_length(cells[5])
        one, two = found[chrom]
        if paired:
            length = abs(int(cells[8]))
            one.append(min(start, int(cells[7]) - 1))
            two.append(length)
        elif int(cells[1]) & 16:
            two.append(start + span - 1)
        else:
            one.append(start)
        lengths[span] += 1
    return found, tally, lengths


def keep_most(keys, limit):
    """Which of ``keys`` (unique, 64 bits) stay when there are more than ``limit``: those whose scrambled value is smallest, so every computer
    drops the same ones and no region is favoured."""
    x = keys.astype(np.uint64)
    with np.errstate(over="ignore"):
        x = (x ^ (x >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        x = (x ^ (x >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        x = x ^ (x >> np.uint64(31))
    chosen = np.zeros(len(keys), bool)
    chosen[np.argsort(x, kind="stable")[:limit]] = True
    return chosen


def unique_positions(found, keep, paired):
    """One 64-bit key per distinct position, in order (chromosome, strand or none, position, length), and how many reads each had."""
    keys = []
    for i, name in enumerate(keep):
        one, two = (np.frombuffer(a, dtype=np.uint32).astype(np.uint64) if len(a) else np.zeros(0, np.uint64) for a in found[name])
        top = np.uint64(i) << np.uint64(48)
        if paired:
            keys.append(top | (one << np.uint64(16)) | np.minimum(two, np.uint64(65535)))
        else:
            keys += [top | one, top | (np.uint64(1) << np.uint64(47)) | two]
    return np.unique(np.concatenate(keys) if keys else np.zeros(0, np.uint64), return_counts=True)


def planes(numbers, width):
    raw = np.asarray(numbers, dtype=f"<u{width}").view(np.uint8).reshape(-1, width)
    return raw.T.tobytes()


def pack(keys, keep, sizes, paired, read_length):
    chromosomes, deltas, spans = [], [], []
    index = (keys >> np.uint64(48)).astype(np.int64)
    for i, name in enumerate(keep):
        mine = keys[index == i]
        if paired:
            start = ((mine >> np.uint64(16)) & np.uint64(0xFFFFFFFF)).astype(np.int64)
            chromosomes.append([name.decode(), sizes[name.decode()], len(start), 0])
            deltas.append(np.diff(start, prepend=0))
            spans.append((mine & np.uint64(0xFFFF)).astype(np.int64))
        else:
            minus = (mine >> np.uint64(47)) & np.uint64(1)
            position = (mine & np.uint64(0xFFFFFFFF)).astype(np.int64)
            parts = [position[minus == s] for s in (0, 1)]
            chromosomes.append([name.decode(), sizes[name.decode()], len(parts[0]), len(parts[1])])
            deltas += [np.diff(p, prepend=0) for p in parts]
    header = {"chromosomes": chromosomes, "layout": "PAIRED" if paired else "SINGLE", "read_length": read_length}
    out = b"SBT1\n" + json.dumps(header, sort_keys=True, separators=(",", ":")).encode() + b"\n" + planes(np.concatenate(deltas), 4)
    return out + (planes(np.concatenate(spans), 2) if paired else b"")


def main(config_path, tags_path, stats_path, stream=None):
    with open(config_path) as fh:
        config = json.load(fh)
    paired, sizes = config["layout"] == "PAIRED", dict(config["chromosomes"])
    keep = [name.encode() for name, _length in config["chromosomes"]]
    found, tally, lengths = read_sam(stream or sys.stdin.buffer, paired, int(config["mapq"]), keep, {o.encode() for o in config["organelles"]})
    keys, copies = unique_positions(found, keep, paired)
    if not len(keys):
        sys.exit("no read maps once to the genome's chromosomes")
    usable, distinct = int(copies.sum()), len(keys)
    stats = {k: int(tally[k]) for k in ("mapped", "organelle", "other_sequences", "low_mapq")}
    stats.update(usable=usable, distinct=distinct, once=int((copies == 1).sum()), twice=int((copies == 2).sum()))
    limit = int(config["max_tags"])
    if distinct > limit:
        keys = keys[keep_most(keys, limit)]
    read_length = min(lengths, key=lambda n: (-lengths[n], n))
    stats.update(kept=len(keys), read_length=int(read_length))
    with open(tags_path, "wb") as fh:
        fh.write(pack(keys, keep, sizes, paired, int(read_length)))
    with open(stats_path, "w") as fh:
        json.dump(stats, fh)


if __name__ == "__main__":
    main(*sys.argv[1:4])
