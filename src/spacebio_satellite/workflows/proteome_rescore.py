"""One score for every match of a study, from the features MS2Rescore computed run by run (run by ``proteome.py`` with the toolbox's Python).

    python -I proteome_rescore.py config.json out.tsv

MS2Rescore holds every match of its input in memory with all it knows of it, about 50 KB each: a study of forty runs would need a hundred gigabytes. All its
features are computed within a run, so each run goes through it alone; here one model for the whole study is trained on them, with the engine MS2Rescore
itself uses (ristretto: Percolator's algorithm, Käll et al. 2007). Three folds, each scored by a model that never saw its peptides, in any run; a model learns
from ``MOST`` matches drawn at random at most, as Percolator does for large studies.
"""
import csv
import json
import sys
import zlib

import numpy as np

FOLDS, MOST, CHUNK, SEED = 3, 200_000, 100_000, 42
PREFIX = "rescoring:"


def read(paths):
    """``(run, spectrum) of every match, decoy, fold, features`` of the runs' tables."""
    csv.field_size_limit(2**31 - 1)
    names, keys, decoys, folds, blocks = None, [], [], [], []
    for path in paths:
        with open(path, newline="") as fh:
            lines = csv.reader(fh, delimiter="\t")
            head = next(lines)
            where = {n: i for i, n in enumerate(head)}
            mine = sorted(n for n in head if n.startswith(PREFIX))
            if names is None:
                names = mine
            elif mine != names:
                raise SystemExit("the runs do not have the same features")
            at = [where[n] for n in names]
            block = []
            for line in lines:
                keys.append((line[where["run"]], line[where["spectrum_id"]]))
                decoys.append(line[where["is_decoy"]].lower() == "true")
                sequence = "".join(ch for ch in _bare(line[where["peptidoform"]]) if ch.isalpha())
                folds.append(zlib.crc32(sequence.encode()) % FOLDS)
                block.append(np.array([float(line[i] or 0) for i in at], np.float32))
            if block:
                blocks.append(np.nan_to_num(np.stack(block), nan=0.0, posinf=0.0, neginf=0.0))
    if not blocks:
        raise SystemExit("no match has features")
    return keys, np.array(decoys), np.array(folds), np.concatenate(blocks)


def _bare(peptidoform):
    """The sequence alone: what is in brackets and the charge left out."""
    out, depth = [], 0
    for ch in peptidoform.rsplit("/", 1)[0]:
        depth += ch == "["
        if not depth:
            out.append(ch)
        depth -= ch == "]"
    return "".join(out)


def score(decoys, folds, features, threads=1):
    from ristretto._iterative import iterative_fit
    from ristretto._model import get_factory

    out = np.full(len(decoys), np.nan)
    rng = np.random.default_rng(SEED)
    for k in range(FOLDS):
        train = np.flatnonzero(folds != k)
        if len(train) > MOST:
            train = np.sort(rng.choice(train, MOST, replace=False))
        fitted = iterative_fit(features[train].astype(np.float64), ~decoys[train], get_factory("svm", seed=SEED, n_jobs=threads), train_fdr=0.01)
        test = np.flatnonzero(folds == k)
        for i in range(0, len(test), CHUNK):
            part = test[i:i + CHUNK]
            out[part] = fitted.score(features[part].astype(np.float64))
    return out


def comparable(scores, decoys, folds):
    """The folds' scores on one scale: 0 where 1% are false, -1 at the median of the decoys (Käll et al. 2007; Granholm et al. 2012)."""
    out = np.empty(len(scores))
    for k in np.unique(folds):
        mine = folds == k
        s, d = scores[mine], decoys[mine]
        order = np.argsort(-s, kind="stable")
        false = np.cumsum(d[order]) + 1
        good = np.flatnonzero(false <= 0.01 * np.maximum(np.cumsum(~d[order]), 1))
        line = s[order][good[-1]] if len(good) else s.max()
        spread = line - np.median(s[d])
        out[mine] = (s - line) / (spread if spread > 0 else 1.0)
    return out


def main(config_path, out_path):
    with open(config_path) as fh:
        c = json.load(fh)
    keys, decoys, folds, features = read(c["features"])
    scores = comparable(score(decoys, folds, features, c.get("threads", 1)), decoys, folds)
    with open(out_path, "w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["run", "spectrum_id", "score"])
        w.writerows([run, spectrum, f"{s:.6f}"] for (run, spectrum), s in zip(keys, scores))


if __name__ == "__main__":
    main(*sys.argv[1:3])
