"""Counts of mature microRNAs in trimmed reads (task kind ``mirna/1``): the one piece of code a satellite and the server both have.

KEEP THIS FILE IDENTICAL in the two places it lives: ``mirna/counting.py`` in SpaceBio and ``spacebio_satellite/mirna_counting.py`` in the
program. It uses Python alone, so every computer gives the same bytes.

* Reads of 16 to 30 bases are kept (others, and those with an N, are only tallied). Equal reads are counted once and weighed by their number.
* Each one is looked for in the species' hairpins (miRBase), exactly; when it is in none, with one mismatch.
* It belongs to a mature microRNA when it starts at most 2 bases from its start and ends at most 5 from its end.
* A read of n mature microRNAs (the sequences of a family can be the same) gives 1/n to each.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from fractions import Fraction

VERSION = "1"
SHORTEST, LONGEST = 16, 30
START_ROOM, END_ROOM = 2, 5
WORD = 8                                      # two words of 8 in the first 16 bases: one mismatch leaves one of them whole
MAX_LENGTH = 60                               # lengths of the tally; longer reads are put there


class Reference:
    """``hairpins``: ``[[name, sequence (DNA letters), [[mature name, start, end], ...]], ...]``, 0-based, end not included."""

    def __init__(self, hairpins):
        self.hairpins, self.words = hairpins, defaultdict(list)
        for i, (_name, sequence, _matures) in enumerate(hairpins):
            for p in range(len(sequence) - WORD + 1):
                self.words[sequence[p:p + WORD]].append((i, p))

    def places(self, read):
        """``({(hairpin, start)}, mismatches)``: the exact places, or else those with one mismatch."""
        exact = {(i, p) for i, p in self.words.get(read[:WORD], ()) if self.hairpins[i][1].startswith(read, p)}
        if exact:
            return exact, 0
        near = set()
        for offset in (0, WORD):
            for i, p in self.words.get(read[offset:offset + WORD], ()):
                start = p - offset
                if start < 0 or (i, start) in near:
                    continue
                there = self.hairpins[i][1][start:start + len(read)]
                if len(there) == len(read) and sum(a != b for a, b in zip(there, read)) == 1:
                    near.add((i, start))
        return near, 1

    def matures(self, read):
        """``(names of the mature microRNAs, was it in a hairpin, mismatches)``."""
        found, mismatches = self.places(read)
        names = {name for i, p in found for name, start, end in self.hairpins[i][2]
                 if abs(p - start) <= START_ROOM and abs(p + len(read) - end) <= END_ROOM}
        return names, bool(found), mismatches


def count(lines, reference):
    """``{"counts": {name: number}, "tally": {...}, "lengths": {length: reads}}`` from the lines of a FASTQ file (text)."""
    distinct = Counter()
    for k, line in enumerate(lines):
        if k % 4 == 1:
            distinct[line.rstrip("\r\n")] += 1
    shares, tally, lengths = Counter(), Counter(reads=0, too_short=0, too_long=0, unclear=0, mirna=0, exact=0, hairpin=0, other=0), Counter()
    for read, n in distinct.items():
        tally["reads"] += n
        lengths[min(len(read), MAX_LENGTH)] += n
        if len(read) < SHORTEST:
            tally["too_short"] += n
        elif len(read) > LONGEST:
            tally["too_long"] += n
        elif "N" in read:
            tally["unclear"] += n
        else:
            names, inside, mismatches = reference.matures(read)
            if names:
                tally["mirna"] += n
                tally["exact"] += n if mismatches == 0 else 0
                for name in names:
                    shares[name, len(names)] += n
            else:
                tally["hairpin" if inside else "other"] += n
    totals = defaultdict(Fraction)
    for (name, among), n in shares.items():
        totals[name] += Fraction(n, among)
    tally["distinct"] = len(distinct)
    return {"counts": {name: float(round(totals[name], 3)) for name in sorted(totals)}, "tally": dict(tally), "lengths": {str(k): lengths[k] for k in sorted(lengths)}}


def text(result):
    """The result as the text whose SHA-256 two computers must agree on."""
    return json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(result):
    return hashlib.sha256(text(result).encode()).hexdigest()
