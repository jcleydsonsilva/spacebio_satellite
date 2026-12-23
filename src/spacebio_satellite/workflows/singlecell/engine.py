"""The computing of one study's single-cell analysis, from the count matrices of its samples to its cell types: numpy, scipy and scanpy alone.

KEEP THIS FILE IDENTICAL in the two places it lives: ``singlecell/engine.py`` in SpaceBio and ``workflows/singlecell/engine.py`` in the satellite (and so ``ambient.py``
and ``doublets.py`` beside it): the core and a volunteer's computer must do the same. It knows nothing of databases, downloads or comparisons.

* :func:`read` and :func:`read_star` read what authors (Cell Ranger) and NASA GeneLab (STARsolo) publish; :func:`droplets` leaves out the empty droplets authors sometimes publish.
* :func:`run` goes from the samples to the clusters, their types, the maps and the counts added up per type and sample. ``analysis.py`` tells its steps.
"""
from __future__ import annotations

import csv
import gzip
import io
import os
import re
import zipfile

import numpy as np

try:
    from . import ambient, doublets
except ImportError:                      # on a satellite the three files are beside each other, not in a package
    import ambient
    import doublets

VERSION = "2"                   # raise it with any change that can change a result: a satellite with another version gets no work
MIN_GENES = 200
MAX_MITO = 20.0
MIN_CELLS_PER_GENE = 3
N_HVG = 2000
N_PCS = 30
NEIGHBOURS = 15
RESOLUTION = 1.0
ROUNDS, TRIES = 10, 10        # of the Leiden algorithm: rounds of improvement, and starts of which the best grouping is kept
SEED = 0
MAX_POINTS = 20000              # UMAP points drawn on the page
DOMINANT_COPY = 10             # a repeated barcode is kept only in the sample where it has this many times more UMIs than in any other
MIN_CELLS_PSEUDOBULK = 20
TOP_MARKERS = 8

MIN_DETECTED = 0.20     # a type can name a cluster only if at least half of its markers are seen in this share of the cluster's cells
MIN_SCORE = 1.0         # mean z-score (across clusters) of a type's markers: below it the second look decides
SECOND_SCORE = 1.5      # second look, only for clusters the first left without a name: every type weighs one, however many clusters it fills
SECOND_LEAD = 0.5       # and the best type must be this much ahead of the next one

EXPRESSION = "gene expression"
HASHTAG_KINDS = ("antibody capture", "multiplexing capture")
LOW_PEAK = 1000          # molecules: the peak of the empty droplets is below this
MAX_CUT = 3000           # never leave out a droplet with more molecules than this
VALLEY = 0.8             # the valley must be this much lower than the smaller of the two peaks
MIN_PEAK = 0.2           # a low peak smaller than this share of the main one is noise
MIXTURE = 0.95           # correlation (square roots of the counts per gene) between the droplets of the low peak and the others
BANDWIDTH = 0.10         # of the smoothed histogram, in log10 molecules


class AnalysisError(Exception):
    """The samples cannot be analysed (together)."""


class Unreadable(Exception):
    """A published file is not a count matrix this program reads."""


# ------------------------------------------------------------------------------------------------------------ the published files
def _open(path):
    with open(path, "rb") as handle:
        packed = handle.read(2) == b"\x1f\x8b"
    return gzip.open(path, "rb") if packed else open(path, "rb")


def read(paths: dict) -> dict:
    """``{"counts": CSR cells x genes, "genes", "symbols", "barcodes"}`` from the files of one sample, and ``"hashtags": (names, cells x hashtags)`` when it has them."""
    from scipy import io as sio
    from scipy import sparse

    if "h5" in paths:
        import h5py

        with h5py.File(paths["h5"], "r") as h:
            if "matrix" not in h or "features" not in h["matrix"]:
                raise Unreadable(f"{os.path.basename(paths['h5'])}: not a Cell Ranger 3+ matrix")
            g, f = h["matrix"], h["matrix"]["features"]
            m = sparse.csc_matrix((g["data"][:], g["indices"][:], g["indptr"][:]), shape=tuple(g["shape"][:]))
            text = lambda d: [x.decode() for x in d[:]]                                             # noqa: E731
            features = list(zip(text(f["id"]), text(f["name"]), text(f["feature_type"])))
            barcodes = text(g["barcodes"])
    else:
        with _open(paths["matrix"]) as handle:
            m = sio.mmread(io.BytesIO(handle.read())).tocsc()
        with _open(paths["features"]) as handle:
            features = [tuple(line.split("\t")) for line in handle.read().decode().splitlines() if line]
        with _open(paths["barcodes"]) as handle:
            barcodes = [line.strip() for line in handle.read().decode().splitlines() if line.strip()]
    if m.shape != (len(features), len(barcodes)):
        raise Unreadable(f"matrix {m.shape} but {len(features)} features and {len(barcodes)} barcodes")
    if m.nnz and (np.abs(m.data - np.round(m.data)) > 1e-6).any():
        raise Unreadable("the matrix has decimals: normalised values, not counts")
    rows = np.array([len(f) < 3 or f[2].strip().lower() == EXPRESSION for f in features])
    kept = [f for f, keep in zip(features, rows) if keep]
    if not kept:
        raise Unreadable("no gene expression rows")
    tags = np.array([len(f) > 2 and f[2].strip().lower() in HASHTAG_KINDS for f in features])
    tagged = {"hashtags": ([f[1] for f, keep in zip(features, tags) if keep], m[tags].T.toarray())} if tags.sum() > 1 else {}
    return {**tagged, "counts": m[rows].T.tocsr(), "genes": [f[0] for f in kept], "symbols": [f[1] if len(f) > 1 else f[0] for f in kept], "barcodes": barcodes}


def read_star(path: str) -> dict:
    """The filtered matrix of one STARsolo zip, GeneLab's summary and, when it can be told, the molecules per gene of the droplets without a cell (``ambient``)."""
    from scipy import io as sio

    with zipfile.ZipFile(path) as z:
        names = z.namelist()

        def one(tail):
            found = [n for n in names if n.endswith(tail)]
            if len(found) != 1:
                raise Unreadable(f"{os.path.basename(path)}: expected one {tail}, found {len(found)}")
            return found[0]

        with z.open(one("/filtered/matrix.mtx")) as handle:
            m = sio.mmread(io.BytesIO(handle.read())).tocsc()            # genes x cells
        features = [line.split("\t") for line in z.read(one("/filtered/features.tsv")).decode().splitlines() if line]
        barcodes = [line.strip() for line in z.read(one("/filtered/barcodes.tsv")).decode().splitlines() if line.strip()]
        profile = None
        if any(n.endswith("/raw/matrix.mtx") for n in names):
            with z.open(one("/raw/matrix.mtx")) as handle:
                raw = sio.mmread(io.BytesIO(handle.read())).tocsc()
            if raw.shape[0] != len(features):
                raise Unreadable(f"{os.path.basename(path)}: the raw matrix has {raw.shape[0]} genes, the filtered one {len(features)}")
            molecules = np.asarray(raw.sum(axis=0)).ravel()
            profile = np.asarray(raw[:, (molecules > 0) & (molecules <= ambient.EMPTY_MAX)].sum(axis=1)).ravel()
        summary = {}
        found = [n for n in names if n.endswith("/Summary.csv")]
        if found:
            for row in csv.reader(io.StringIO(z.read(found[0]).decode(errors="replace"))):
                if len(row) >= 2:
                    summary[row[0].strip()[:80]] = row[1].strip()[:40]
    if m.shape != (len(features), len(barcodes)):
        raise Unreadable(f"{os.path.basename(path)}: matrix {m.shape} but {len(features)} features and {len(barcodes)} barcodes")
    genes = [f[0] for f in features]
    symbols = [f[1] if len(f) > 1 else f[0] for f in features]
    return {"counts": m.T.tocsr(), "genes": genes, "symbols": symbols, "barcodes": barcodes, "summary": summary, "ambient": profile}


def valley(umis) -> int:
    """Molecules under which a droplet belongs to a separate low peak (the empty droplets), 0 when there is no such peak."""
    x = np.log10(np.maximum(np.asarray(umis, dtype=float), 1))
    if x.size < 500:
        return 0
    edge, step = x.min(), 0.01
    counts = np.bincount(((x - edge) / step).astype(int), minlength=100)
    counts = np.append(counts, np.zeros(50, dtype=int))
    reach = np.arange(-50, 51) * step
    # the authors' cut may go through the low peak: mirroring the droplets at the edge keeps the smoothing from flattening it there
    smooth = np.convolve(np.concatenate([counts[::-1], counts]), np.exp(-0.5 * (reach / BANDWIDTH) ** 2), mode="same")[counts.size:]
    grid = edge + (np.arange(counts.size) + 0.5) * step
    peaks = [i for i in range(counts.size - 1) if (i == 0 or smooth[i - 1] < smooth[i]) and smooth[i] > smooth[i + 1]]
    low = [i for i in peaks if grid[i] < np.log10(LOW_PEAK)]
    high = [i for i in peaks if grid[i] >= np.log10(LOW_PEAK)]
    if not low or not high:
        return 0
    first, main = max(low, key=lambda i: smooth[i]), max(high, key=lambda i: smooth[i])
    if smooth[first] < MIN_PEAK * smooth[main]:
        return 0
    lowest = first + int(np.argmin(smooth[first:main + 1]))
    if smooth[lowest] > VALLEY * min(smooth[first], smooth[main]):
        return 0
    return min(round(10 ** grid[lowest]), MAX_CUT)


def mixed(counts, low) -> bool:
    """Whether the droplets ``low`` (mask) hold, together, the genes of the sample in the proportions of the other droplets: free RNA, not a cell type."""
    if not low.any() or low.all():
        return False
    a, b = (np.sqrt(np.asarray(counts[rows].sum(axis=0)).ravel().astype(float)) for rows in (low, ~low))
    return bool(np.corrcoef(a, b)[0, 1] >= MIXTURE)


def droplets(counts) -> tuple:
    """``(mask of the droplets that hold a cell, molecules under which they were left out: 0 for none)`` of what an author published for one sample."""
    umis = np.asarray(counts.sum(axis=1)).ravel()
    cut = valley(umis)
    if cut and not mixed(counts, umis < cut):
        cut = 0
    return umis >= cut, cut


def prepare(name: str, paths: dict) -> tuple:
    """``(sample for load_cells, molecules per gene of its free RNA or None, note)`` from the published files of one sample: GeneLab's ``{"zip"}``, or an author's
    ``{"h5"}`` or ``{"matrix", "features", "barcodes"}``. As ``genelab.py`` and ``geo.py`` import them: GeneLab publishes the droplets without a cell, so they tell the free RNA;
    authors do not, so all the droplets of the sample added up stand for it."""
    if "zip" in paths:
        found = read_star(paths["zip"])
        counts, barcodes, free, note = found["counts"], found["barcodes"], found["ambient"], {}
    else:
        found = read(paths)
        if found.get("hashtags"):
            raise AnalysisError(f"{name}: several samples are pooled in its matrix, told apart by hashtags")
        full, cut = droplets(found["counts"])
        counts, barcodes = found["counts"][full], [b for b, keep in zip(found["barcodes"], full) if keep]
        free, note = np.asarray(found["counts"].sum(axis=0)).ravel(), {"empty": int((~full).sum()), "empty_cut": cut}
    return {"name": name, "counts": counts, "genes": found["genes"], "symbols": found["symbols"], "barcodes": barcodes}, free, note


# ------------------------------------------------------------------------------------------------------------ the analysis
def repeated_barcodes(samples: dict) -> dict:
    """``{sample: keep mask}`` for ``{sample: (barcodes, umis)}``: a barcode seen in one sample only is kept; one seen in several is kept only where it
    clearly comes from (``DOMINANT_COPY`` times the UMIs of its next copy), else nowhere."""
    seen = {}
    for barcodes, umis in samples.values():
        for barcode, n in zip(barcodes, umis):
            seen.setdefault(barcode, []).append(float(n))
    top = {barcode: sorted(values)[-2:] for barcode, values in seen.items() if len(values) > 1}
    return {name: np.array([b not in top or (n == top[b][1] and n >= DOMINANT_COPY * top[b][0]) for b, n in zip(barcodes, umis)], dtype=bool)
            for name, (barcodes, umis) in samples.items()}


def load_cells(samples):
    """All the samples in one AnnData (cells x genes, raw counts), with ``obs['sample']``. ``samples``: dicts of ``name``, ``counts``, ``genes``, ``symbols`` and ``barcodes``, in the order of their names."""
    import anndata as ad
    import pandas as pd

    parts, genes, symbols, sample_called = [], None, None, {}
    for m in samples:
        name = m["name"]
        called = np.asarray(m["counts"].getnnz(axis=1)).ravel() >= MIN_GENES      # barcodes the publisher called but with too few genes are dropped at once
        counts, barcodes = m["counts"][called], [b for b, keep in zip(m["barcodes"], called) if keep]
        sample_called[name] = int(called.size)
        if genes is None:
            genes, symbols = m["genes"], m["symbols"]
        elif list(m["genes"]) != list(genes):
            raise AnalysisError(f"{name}: its genes differ from the other samples' (another annotation?)")
        obs = pd.DataFrame({"sample": name, "barcode": barcodes}, index=[f"{name}:{b}" for b in barcodes])
        parts.append(ad.AnnData(X=counts.astype(np.float32), obs=obs))
    if not parts:
        raise AnalysisError("no sample")
    cells = ad.concat(parts, join="outer", fill_value=0)
    masks = repeated_barcodes({name: (group["barcode"], np.asarray(cells[group.index].X.sum(axis=1)).ravel()) for name, group in cells.obs.groupby("sample", observed=True)})
    cells.obs["repeated"] = False
    for name, mask in masks.items():
        cells.obs.loc[cells.obs["sample"] == name, "repeated"] = ~mask
    repeated = {name: int((~mask).sum()) for name, mask in masks.items()}
    cells = cells[~cells.obs["repeated"].values].copy()
    if not cells.n_obs:
        raise AnalysisError("every cell barcode is repeated across the samples")
    cells.var_names = genes
    cells.var["symbol"] = symbols
    cells.var["position"] = np.arange(len(genes))
    cells.uns["called"], cells.uns["repeated"] = sample_called, repeated
    return cells


def quality(cells):
    import scanpy as sc

    cells.var["mt"] = [bool(re.match(r"^mt-", s, re.I)) for s in cells.var["symbol"]]
    sc.pp.calculate_qc_metrics(cells, qc_vars=["mt"], percent_top=None, log1p=False, inplace=True)
    before = cells.obs.groupby("sample", observed=True).agg(cells=("n_genes_by_counts", "size"), umis=("total_counts", "median"),
                                                            genes=("n_genes_by_counts", "median"), mito=("pct_counts_mt", "median"))
    keep = (cells.obs["n_genes_by_counts"] >= MIN_GENES) & (cells.obs["pct_counts_mt"] <= MAX_MITO)
    kept = cells[keep.values].copy()
    gene_keep = np.asarray((kept.X > 0).sum(axis=0)).ravel() >= MIN_CELLS_PER_GENE
    kept = kept[:, gene_keep].copy()
    after = kept.obs.groupby("sample", observed=True).size()
    called = cells.uns.get("called", {})
    repeated = cells.uns.get("repeated", {})
    qc = {name: {"cells": int(called.get(name, row.cells)), "repeated": repeated.get(name, 0), "median_umis": round(float(row.umis)), "median_genes": round(float(row.genes)),
                 "median_mito": round(float(row.mito), 2), "kept": int(after.get(name, 0))} for name, row in before.iterrows()}
    return kept, qc


def without_doublets(cells, qc: dict):
    """The cells without the likely doublets of each sample. Fills ``qc[sample]["doublets"]`` (absent for a sample too small to tell)."""
    drop = np.zeros(cells.n_obs, dtype=bool)
    samples = cells.obs["sample"].values
    for name, row in qc.items():
        rows = np.flatnonzero(samples == name)
        found = doublets.find(cells.X[rows], SEED)
        if found is not None:
            drop[rows[found]] = True
            row["doublets"] = int(found.sum())
            row["kept"] -= row["doublets"]
    return cells[~drop].copy()


def without_ambient(cells, free: dict, qc: dict):
    """The cells with the ambient RNA of their sample removed (unchanged when no sample has its empty droplets). Fills ``qc[sample]["ambient"]``.
    ``free``: ``{sample: molecules per gene}`` of its free RNA, over all the genes read."""
    genes = cells.var["position"].values
    profiles = {}
    for name, per_gene in free.items():
        per_gene = np.asarray(per_gene, dtype=float)
        if per_gene.sum() > 0:
            profiles[name] = per_gene[genes] / per_gene.sum()
    if not profiles:
        return cells
    first = cluster(cells.copy(), draw=False).obs["cluster"].values
    corrected, info = ambient.remove(cells.X, cells.obs["sample"].values, first, profiles, seed=SEED, usable=ambient.measuring(cells.var["symbol"]))
    cells.X = corrected.astype(np.float32)
    cells = cells[np.asarray((cells.X > 0).sum(axis=1)).ravel() >= MIN_GENES].copy()
    cells = cells[:, np.asarray((cells.X > 0).sum(axis=0)).ravel() >= MIN_CELLS_PER_GENE].copy()
    left = cells.obs.groupby("sample", observed=True).size()
    for name, row in qc.items():
        row["kept"] = int(left.get(name, 0))
        if name in info:
            row["ambient"], row["ambient_own"] = round(100 * info[name]["share"], 1), info[name]["own"]
    return cells


def components(x, n):
    """The first principal components of the scaled genes, in double precision from the genes' covariance and rounded, so that two computers get the same numbers
    (the usual solvers stop at a tolerance and leave differences that later move cells from one group to another)."""
    x = np.asarray(x, dtype=np.float64)
    x = x - x.mean(axis=0)
    _values, vectors = np.linalg.eigh(x.T @ x)
    vectors = vectors[:, ::-1][:, :min(n, *x.shape)]
    vectors = vectors * np.sign(vectors[np.abs(vectors).argmax(axis=0), np.arange(vectors.shape[1])])
    return np.round(x @ vectors, 4)


def groups(graph):
    """Leiden groups of the cells, numbered from the largest: the best of ``TRIES`` starts by modularity. One start with two rounds, as scanpy does by default,
    gave other groups when a few cells were left out: on the marrows of GSE295428 the two kinds of monocytes were sometimes one."""
    import random

    import igraph
    import pandas as pd

    graph = graph.tocoo()
    once = graph.row < graph.col
    weights = np.round(graph.data[once].astype(float), 3).clip(1e-3).tolist()
    g = igraph.Graph(n=graph.shape[0], edges=np.column_stack([graph.row[once], graph.col[once]]).tolist())
    best, found = None, None
    try:
        for start in range(TRIES):
            igraph.set_random_number_generator(random.Random(SEED + start))
            members = g.community_leiden(objective_function="modularity", weights=weights, resolution=RESOLUTION, n_iterations=ROUNDS).membership
            value = g.modularity(members, weights=weights, resolution=RESOLUTION)
            if best is None or value > best + 1e-9:
                best, found = value, np.array(members)
    finally:
        igraph.set_random_number_generator(random)
    order = np.argsort(-np.bincount(found), kind="stable")
    number = np.empty_like(order)
    number[order] = np.arange(len(order))
    return pd.Categorical([str(k) for k in number[found]], categories=[str(k) for k in range(len(order))])


def cluster(cells, draw: bool = True):
    import scanpy as sc

    cells.layers["counts"] = cells.X.copy()
    sc.pp.normalize_total(cells, target_sum=1e4)
    sc.pp.log1p(cells)
    batch = "sample" if cells.obs["sample"].nunique() > 1 else None
    sc.pp.highly_variable_genes(cells, n_top_genes=N_HVG, flavor="seurat", batch_key=batch)
    work = cells[:, cells.var["highly_variable"]].copy()
    sc.pp.scale(work, max_value=10)
    work.obsm["X_pca"] = components(work.X, N_PCS)
    sc.pp.neighbors(work, n_neighbors=NEIGHBOURS, use_rep="X_pca", random_state=SEED, transformer="sklearn")      # every distance measured, not the approximate search
    cells.obs["cluster"] = groups(work.obsp["connectivities"])
    if draw:
        sc.tl.umap(work, random_state=SEED, n_components=3)
        cells.obsm["X_umap3"] = work.obsm["X_umap"].copy()
        sc.tl.umap(work, random_state=SEED)
        cells.obsm["X_umap"] = work.obsm["X_umap"]
    return cells


def label(cells, sets: dict) -> dict:
    """``{cluster: (label, score, {type: score})}``, from the marker genes ``sets`` (``{type: [symbols]}``).

    For each marker gene, its mean (log-normalised) expression in every cluster is turned into a z-score ACROSS the clusters; a type's score
    in a cluster is the mean z-score of its markers. Comparing each gene with itself keeps very abundant genes (haemoglobin, which ambient RNA
    spreads over every cell of a blood sample) from outweighing the others: only where a marker is higher than in the other clusters counts.
    A type is considered only if half of its markers are really seen in the cluster (``MIN_DETECTED``): a z-score alone can be high for
    genes that almost no cell expresses.

    Second look: when one type fills many clusters, its markers are high in many of them and none stands out (a z-score shared by k of n clusters
    cannot pass sqrt((n - k) / k)). The clusters left without a name are scored again against one average profile per type instead of against
    every cluster, with a stricter limit (``SECOND_SCORE``, ``SECOND_LEAD``). It never changes a name the first look gave.
    """
    import pandas as pd

    by_symbol = {}
    for i, symbol in enumerate(cells.var["symbol"]):
        by_symbol.setdefault(str(symbol).lower(), i)
    clusters = sorted(cells.obs["cluster"].unique(), key=int)
    wanted = sorted({by_symbol[g.lower()] for genes in sets.values() for g in genes if g.lower() in by_symbol})
    if not wanted:
        return {c: ("Unassigned", 0.0, {}) for c in clusters}
    x = cells.X[:, wanted]
    x = x.toarray() if hasattr(x, "toarray") else np.asarray(x)
    names = cells.obs["cluster"].astype(str).values
    means = pd.DataFrame(x, columns=wanted).groupby(names).mean().reindex(clusters)
    detected = pd.DataFrame(x > 0, columns=wanted).groupby(names).mean().reindex(clusters) >= MIN_DETECTED
    genes_of = {name: sorted({by_symbol[g.lower()] for g in genes if g.lower() in by_symbol}) for name, genes in sets.items()}
    genes_of = {name: present for name, present in genes_of.items() if len(present) >= 2}
    seen = {name: detected[present].mean(axis=1) >= 0.5 for name, present in genes_of.items()}

    def ranking(reference) -> dict:
        """``{cluster: [(score, type), …]}``, best first: z-scores against the rows of ``reference``."""
        z = ((means - reference.mean(axis=0)) / reference.std(axis=0, ddof=0).replace(0, np.nan)).fillna(0.0)
        scores = {name: z[present].mean(axis=1) for name, present in genes_of.items()}
        return {c: sorted(((float(s[c]), name) for name, s in scores.items() if seen[name][c]), reverse=True) for c in clusters}

    first, out = ranking(means), {}
    group = [first[c][0][1] if first[c] and first[c][0][0] > 0 else f"cluster {c}" for c in clusters]       # the likeliest type, however weak
    second = ranking(means.groupby(group).mean())
    for c in clusters:
        ranked = first[c]
        name = ranked[0][1] if ranked and ranked[0][0] >= MIN_SCORE else "Unassigned"
        if name == "Unassigned" and second[c]:
            again = second[c]
            if again[0][0] >= SECOND_SCORE and (len(again) == 1 or again[0][0] - again[1][0] >= SECOND_LEAD):
                ranked, name = again, again[0][1]
        out[c] = (name, round(ranked[0][0] if ranked else 0.0, 2), {n: round(v, 2) for v, n in ranked[:3]})
    return out


def top_markers(cells) -> dict:
    import scanpy as sc

    if cells.obs["cluster"].nunique() < 2:
        return {}
    sc.tl.rank_genes_groups(cells, "cluster", method="wilcoxon", n_genes=TOP_MARKERS * 3, use_raw=False)
    names = cells.uns["rank_genes_groups"]["names"]
    symbol = dict(zip(cells.var_names, cells.var["symbol"]))
    out = {}
    for c in names.dtype.names:
        picked = []
        for gene in names[c]:
            s = str(symbol.get(gene, gene))
            if not re.match(r"^(mt-|rp[sl]\d)", s, re.I) and s not in picked:
                picked.append(s)
            if len(picked) == TOP_MARKERS:
                break
        out[c] = picked
    return out


def embedding(cells, types) -> dict:
    """The points of the maps, of ``MAX_POINTS`` cells at most: x, y, cluster, type, sample, and the three of the 3D map."""
    rng = np.random.default_rng(SEED)
    n = cells.n_obs
    pick = np.sort(rng.choice(n, size=min(n, MAX_POINTS), replace=False))
    samples = sorted(cells.obs["sample"].unique())
    s_index = {s: i for i, s in enumerate(samples)}
    t_index = {t: i for i, t in enumerate(types)}
    xy, xyz = cells.obsm["X_umap"][pick], cells.obsm["X_umap3"][pick]
    clusters = cells.obs["cluster"].values[pick]
    labels = cells.obs["cell_type"].values[pick]
    sample = cells.obs["sample"].values[pick]
    return {"samples": samples, "types": types, "n_cells": n,
            "points": [[round(float(x), 2), round(float(y), 2), int(c), t_index[l], s_index[s]] + [round(float(v), 2) for v in p3]
                       for (x, y), c, l, s, p3 in zip(xy, clusters, labels, sample, xyz)]}


def pseudobulk_tables(cells, types) -> dict:
    """``{type: {"columns": [samples], "counts": [per sample, one whole number per gene]}}``: raw counts of that type's cells added up per sample."""
    out = {}
    counts = cells.layers["counts"].tocsr()
    for t in types:
        if t == "Unassigned":
            continue
        columns, sums = [], []
        for s in sorted(cells.obs["sample"].unique()):
            mask = ((cells.obs["cell_type"] == t) & (cells.obs["sample"] == s)).values
            if mask.sum() >= MIN_CELLS_PSEUDOBULK:
                columns.append(s)
                sums.append(np.asarray(counts[mask].sum(axis=0)).ravel())
        if len(columns) < 4:
            continue
        out[t] = {"columns": columns, "counts": [[int(round(float(x))) for x in v] for v in sums]}
    return out


def run(samples, sets: dict, free: dict, say=lambda text: None, on_cells=None) -> dict:
    """The whole analysis. ``samples``: see :func:`load_cells`; ``sets``: marker genes of the cell types; ``free``: ``{sample: molecules per gene of its free RNA}``.
    ``on_cells`` is called with the cells once they have their types."""
    cells = load_cells(samples)
    say(f"  {cells.n_obs:,} cells x {cells.n_vars:,} genes from {len(cells.uns['called'])} samples ({sum(cells.uns['repeated'].values()):,} repeated across samples left out)")
    cells, qc = quality(cells)
    say(f"  {cells.n_obs:,} cells kept by quality control")
    cells = without_doublets(cells, qc)
    say(f"  {sum(r.get('doublets', 0) for r in qc.values()):,} likely doublets left out")
    cells = without_ambient(cells, free, qc)
    shares = [r["ambient"] for r in qc.values() if "ambient" in r]
    say(f"  {cells.n_obs:,} cells after removing the ambient RNA ({min(shares)} to {max(shares)}% of a sample's molecules)" if shares else "  ambient RNA not removed: no sample could tell its share")
    cells = cluster(cells)
    labels = label(cells, sets)
    cells.obs["cell_type"] = [labels[c][0] for c in cells.obs["cluster"]]
    if on_cells:
        on_cells(cells)
    found = top_markers(cells)
    counts = cells.obs["cell_type"].value_counts()
    types = [t for t in counts.index if t != "Unassigned"] + (["Unassigned"] if "Unassigned" in counts.index else [])
    clusters = [{"id": int(c), "label": labels[c][0], "score": labels[c][1], "candidates": labels[c][2], "n": int((cells.obs["cluster"] == c).sum()), "markers": found.get(c, [])}
                for c in sorted(labels, key=int)]
    by_sample = {s: {t: int(n) for t, n in cells.obs[cells.obs["sample"] == s]["cell_type"].value_counts().items()} for s in sorted(cells.obs["sample"].unique())}
    return {"qc": qc, "clusters": clusters, "types": [{"name": t, "n": int(counts[t])} for t in types], "by_sample": by_sample, "cells": int(cells.n_obs), "ambient": bool(shares),
            "genes": [str(g) for g in cells.var_names], "embedding": embedding(cells, types), "pseudobulk": pseudobulk_tables(cells, types)}
