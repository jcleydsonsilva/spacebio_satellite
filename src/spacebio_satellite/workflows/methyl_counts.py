"""Run by the toolbox's Python (it has numpy): packs Bismark's counts of the CpGs (``*.bismark.cov.gz``).

    python methyl_counts.py config.json counts.cov.gz out.sites out.json

``out.sites`` (the same bytes on every computer): a line ``SBM1``, a line of JSON ``{"chromosomes": [[name, length, n]...]}`` and then the numbers of
all the chromosomes, their bytes grouped by weight: the 1-based positions as differences from the one before (32 bits), the methylated reads and
the unmethylated reads (16 bits each). Only the chromosomes of the config are kept. A CpG has two positions, one on each strand.
"""
import gzip
import json
import sys

import numpy as np

MOST = 65535


def planes(numbers, width):
    return np.asarray(numbers, dtype=f"<u{width}").view(np.uint8).reshape(-1, width).T.tobytes()


def read(path, keep):
    """``{chromosome: [positions, methylated, unmethylated]}``, in the order of the positions."""
    found = {name: ([], [], []) for name in keep}
    with gzip.open(path, "rt") as fh:
        for line in fh:
            chrom, start, _end, _share, m, u = line.rstrip("\n").split("\t")
            if chrom in found:
                for column, value in zip(found[chrom], (start, m, u)):
                    column.append(int(value))
    out = {}
    for name, columns in found.items():
        at, m, u = (np.array(c, dtype=np.int64) for c in columns)
        order = np.argsort(at, kind="stable")
        out[name] = at[order], np.minimum(m[order], MOST), np.minimum(u[order], MOST)
    return out


def pack(data, sizes):
    chromosomes = [[name, size, len(data[name][0])] for name, size in sizes]
    head = json.dumps({"chromosomes": chromosomes}, sort_keys=True, separators=(",", ":")).encode()
    column = lambda k: np.concatenate([np.diff(data[name][0], prepend=0) if k == 0 else data[name][k] for name, _ in sizes])                # noqa: E731
    return b"SBM1\n" + head + b"\n" + planes(column(0), 4) + planes(column(1), 2) + planes(column(2), 2)


def main(config_path, counts, out, stats):
    with open(config_path) as fh:
        config = json.load(fh)
    data = read(counts, [name for name, _ in config["chromosomes"]])
    n = sum(len(d[0]) for d in data.values())
    if n > config["max_sites"]:
        sys.exit(f"{n:,} positions, more than the task takes ({config['max_sites']:,})")
    with open(out, "wb") as fh:
        fh.write(pack(data, config["chromosomes"]))
    with open(stats, "w") as fh:
        json.dump({"sites": n, "methylated": int(sum(d[1].sum() for d in data.values())), "unmethylated": int(sum(d[2].sum() for d in data.values()))}, fh)


if __name__ == "__main__":
    main(*sys.argv[1:])
