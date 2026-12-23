"""Ambient RNA: molecules free in the cell suspension that end up in every droplet, so that neutrophil genes show up in plasma cells.

The method follows SoupX (Young & Behjati 2020, GigaScience 9:giaa151), written here in numpy, with another estimator of the share: SoupX's
posterior mode jumped between 0.1% and 5% with its lower limit on OSD-403, the weighted median does not.

1. **Profile**: the genes of the droplets that hold no cell (1 to ``EMPTY_MAX`` molecules) say what the ambient RNA of that sample is made of.
2. **Share** (rho): genes that mark one cluster should be absent from the others. What is seen of them there, against what the profile predicts,
   gives the share of each cell's molecules that is ambient: the median over the genes and clusters, weighted by what is predicted. One value per sample; a sample too small to tell takes the median of the others.
3. **Removal**: in each sample and cluster, rho x its molecules are taken away gene by gene following the profile, never more than were counted.
   Within a cluster each molecule of a gene is dropped with the same probability (seeded), so that the counts stay whole numbers.
"""
from __future__ import annotations

import re

import numpy as np

EMPTY_MAX = 100          # a droplet with at most this many molecules holds no cell
MIN_CELLS = 10           # clusters smaller than this in a sample say nothing about its ambient share
MIN_SAMPLE_CELLS = 500   # with fewer cells two halves of the same sample disagree: the median of the other samples is used
N_MARKERS = 100
MIN_TFIDF = 1.0
SOUP_QUANTILE = 0.90     # only genes abundant in the ambient RNA can measure it
MAX_SHARE = 0.80
MIN_PAIRS = 10           # cluster x gene pairs needed for a sample's own estimate


def _bh(p):
    p = np.asarray(p, dtype=float)
    if not p.size:
        return p
    order = np.argsort(p)[::-1]
    q = np.minimum.accumulate(p[order] * p.size / np.arange(p.size, 0, -1))
    out = np.empty_like(q)
    out[order] = np.minimum(q, 1)
    return out


def share(counts, clusters, profile, usable=None) -> float | None:
    """Ambient share of one sample's cells (``counts``: CSR cells x genes; ``profile``: fractions, same genes), None when it cannot be told.
    ``usable``: mask of the genes that may measure it (see :func:`measuring`)."""
    from scipy import stats

    clusters = np.asarray(clusters)
    names = [c for c in np.unique(clusters) if (clusters == c).sum() >= MIN_CELLS]
    if counts.shape[0] < MIN_SAMPLE_CELLS or len(names) < 2:
        return None
    umis = np.asarray(counts.sum(axis=1)).ravel()
    seen = counts > 0
    idf = np.log(counts.shape[0] / np.maximum(np.asarray(seen.sum(axis=0)).ravel(), 1))
    tfidf = np.max([np.asarray(seen[clusters == c].mean(axis=0)).ravel() * idf for c in names], axis=0)
    abundant = profile > np.quantile(profile[profile > 0], SOUP_QUANTILE) if (profile > 0).any() else profile > 0
    if usable is not None:
        abundant = abundant & usable
    genes = np.flatnonzero((tfidf >= MIN_TFIDF) & abundant)
    genes = genes[np.argsort(-tfidf[genes], kind="stable")][:N_MARKERS]
    if not genes.size:
        return None
    x = counts[:, genes].toarray()
    expected = umis[:, None] * profile[genes][None, :]
    p = stats.poisson.sf(x - 1, expected)
    expressed = np.column_stack([_bh(p[:, j]) < 0.05 for j in range(genes.size)])      # more than pure ambient RNA could give: the cell makes the gene
    observed, predicted = [], []
    for c in names:
        inside = clusters == c
        ok = ~expressed[inside].any(axis=0)
        observed.extend(x[inside][:, ok].sum(axis=0))
        predicted.extend(expected[inside][:, ok].sum(axis=0))
    observed, predicted = np.array(observed, dtype=float), np.array(predicted, dtype=float)
    if not observed.size:
        return None
    pairs = predicted > 0
    if pairs.sum() < MIN_PAIRS:
        return None
    return min(weighted_median(observed[pairs] / predicted[pairs], predicted[pairs]), MAX_SHARE)


def weighted_median(values, weights) -> float:
    order = np.argsort(values, kind="stable")
    reached = np.cumsum(weights[order])
    return float(values[order][int(np.searchsorted(reached, reached[-1] / 2))])


def allocate(total: float, limits, weights):
    """Split ``total`` over genes in proportion to ``weights``, no gene above its limit; what a full gene cannot take goes to the others."""
    out = np.zeros_like(limits, dtype=float)
    free = (weights > 0) & (limits > 0)
    left = min(total, float(limits[free].sum()))
    while left > 1e-6 and free.any():
        step = weights * free
        step = step * (left / step.sum())
        take = np.minimum(step, limits - out)
        out += take
        left -= float(take.sum())
        free &= out < limits - 1e-9
        if take.sum() <= 1e-9:
            break
    return out


def measuring(symbols):
    """Genes that may measure the ambient share: all but haemoglobin, which reaches the droplets inside whole or broken red cells and so says
    nothing about the free RNA (in OSD-404 it is as abundant in T cells as in the empty droplets while every other foreign gene is under 1%)."""
    return np.array([not re.match(r"^hb[abdegmqz]\d?(-|$)|^hb[abq][a-z]?\d?(-|$)", str(s), re.I) for s in symbols])


def remove(counts, samples, clusters, profiles: dict, seed: int = 0, usable=None):
    """``(corrected CSR, {sample: {"share": rho, "own": bool}})``. ``profiles``: ``{sample: fractions per gene}``; a sample without one is left as it is."""
    counts = counts.tocsr().copy()
    samples, clusters = np.asarray(samples), np.asarray(clusters).astype(str)
    rows = {s: np.flatnonzero(samples == s) for s in np.unique(samples)}
    own = {s: share(counts[rows[s]], clusters[rows[s]], profiles[s], usable) for s in rows if profiles.get(s) is not None}
    known = [v for v in own.values() if v is not None]
    if not known:
        return counts, {}
    info = {s: {"share": round(v if v is not None else float(np.median(known)), 3), "own": v is not None} for s, v in own.items()}
    rng = np.random.default_rng(seed)
    data = counts.data
    for s in sorted(info):
        for c in np.unique(clusters[rows[s]]):
            cells = rows[s][clusters[rows[s]] == c]
            total = np.asarray(counts[cells].sum(axis=0)).ravel().astype(float)
            gone = allocate(info[s]["share"] * total.sum(), total, profiles[s])
            keep = np.where(total > 0, 1 - gone / np.maximum(total, 1), 1).clip(0, 1)
            at = np.concatenate([np.arange(counts.indptr[r], counts.indptr[r + 1]) for r in cells])
            data[at] = rng.binomial(data[at].astype(np.int64), keep[counts.indices[at]])
    counts.eliminate_zeros()
    return counts, info
