"""Differential expression from a published table of counts (task kind ``de/1``): the one piece of code a satellite and the server both run.

KEEP THIS FILE IDENTICAL in the two places it lives: ``expression/de_engine.py`` in SpaceBio (which re-computes a sample to check a satellite)
and ``spacebio_satellite/de_engine.py`` in the program (which does the work). It imports nothing from either project.

What it does, for each comparison the server designed (two groups of columns of the same table, ``test`` and ``ref``):

* reads the table (comma, tab or semicolon separated, gzip or plain; ``#`` lines are comments), keeps the gene column and the columns named;
* rounds the counts (RSEM writes expected counts with decimals), sums the rows of a gene listed twice, drops genes with fewer than
  ``MIN_TOTAL`` reads in the two groups together;
* fits DESeq2 (pydeseq2 ``ENGINE_VERSION``, the version is checked: another one gives slightly different numbers) with one factor, ``ref`` as
  the reference level, Cook's distance refitting on; then the Wald test of ``test`` against ``ref``;
* returns, per gene kept: base mean, log2 fold change, Wald statistic, p-value and adjusted p-value (Benjamini-Hochberg), rounded to
  7 significant digits; ``None`` where DESeq2 gives no value (an outlier, a gene with no reads).

Nothing here touches the network: the caller downloads the file.
"""
from __future__ import annotations

import gzip
import math
import time

ENGINE = "pydeseq2"
ENGINE_VERSION = "0.4.12"
MIN_TOTAL = 10                    # reads, over the samples of one comparison (the usual pre-filter)
MIN_REPLICATES = 2                # samples per group
MAX_COLUMNS = 400
METRICS = ("basemean", "log2fc", "stat", "pvalue", "padj")
NA_VALUES = ["NA", "N/A", "NaN", "nan", "NULL", "null", "", "-", "---", "#N/A"]


class EngineError(Exception):
    """The table or the comparison cannot be computed (a missing column, too few samples, negative counts...)."""


def installed_version() -> str | None:
    try:
        from importlib.metadata import version

        return version(ENGINE)
    except Exception:                                                  # noqa: BLE001 - not installed
        return None


def _delimiter(path: str) -> tuple[str, str | None]:
    with open(path, "rb") as handle:
        magic = handle.read(2)
    compression = "gzip" if magic == b"\x1f\x8b" else None
    opener = gzip.open if compression else open
    with opener(path, "rb") as handle:
        text = handle.read(8192).decode("utf-8", errors="replace")
    first = next((line for line in text.splitlines() if line.strip() and not line.startswith("#")), "")
    counts = {"\t": first.count("\t"), ",": first.count(","), ";": first.count(";")}
    delimiter = max(counts, key=counts.get)
    if counts[delimiter] == 0:
        raise EngineError("no delimiter found in the first line")
    return delimiter, compression


def read_counts(path: str, gene_column: str, columns: list[str]):
    """The table as a DataFrame of whole numbers: one row per gene (the index, as text), one column per name in ``columns``."""
    import pandas as pd

    if not columns or len(columns) > MAX_COLUMNS:
        raise EngineError(f"a comparison needs 1 to {MAX_COLUMNS} columns")
    delimiter, compression = _delimiter(path)
    frame = None
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            frame = pd.read_csv(path, sep=delimiter, compression=compression or "infer", encoding=encoding, comment="#", low_memory=False,
                                na_values=NA_VALUES, keep_default_na=True, dtype={gene_column: str} if gene_column else None)
            break
        except UnicodeDecodeError:
            continue
    if frame is None:
        raise EngineError("cannot decode the text")
    frame.columns = [str(c) for c in frame.columns]
    gene = gene_column if gene_column in frame.columns else frame.columns[0]
    missing = [c for c in columns if c not in frame.columns]
    if missing:
        raise EngineError(f"columns not in the table: {', '.join(missing[:5])}")
    genes = frame[gene].astype(str).str.strip()
    counts = frame[columns].apply(pd.to_numeric, errors="coerce")
    keep = genes.ne("") & genes.str.lower().ne("nan") & counts.notna().all(axis=1)
    counts, genes = counts[keep], genes[keep]
    if (counts.values < 0).any():
        raise EngineError("the table holds negative numbers: these are not counts")
    counts.index = genes.values
    counts = counts.round().astype("int64").groupby(level=0, sort=True).sum()
    return counts


def _round(value) -> float | None:
    if value is None:
        return None
    value = float(value)
    if not math.isfinite(value):
        return None
    return float(f"{value:.7g}")


def run_contrast(counts, test: list[str], ref: list[str], threads: int = 1) -> dict:
    """``{"genes": [...], "basemean": [...], "log2fc": [...], "stat": [...], "pvalue": [...], "padj": [...]}`` for ``test`` against ``ref``."""
    import pandas as pd
    from pydeseq2.dds import DeseqDataSet
    from pydeseq2.ds import DeseqStats

    if len(test) < MIN_REPLICATES or len(ref) < MIN_REPLICATES:
        raise EngineError(f"each group needs at least {MIN_REPLICATES} samples")
    if set(test) & set(ref):
        raise EngineError("a sample cannot be in both groups")
    sub = counts[list(test) + list(ref)]
    sub = sub[sub.sum(axis=1) >= MIN_TOTAL]
    if len(sub) < 100:
        raise EngineError("fewer than 100 genes have reads in these samples")
    metadata = pd.DataFrame({"group": ["test"] * len(test) + ["ref"] * len(ref)}, index=list(test) + list(ref))
    dds = DeseqDataSet(counts=sub.T, metadata=metadata, design_factors="group", ref_level=["group", "ref"], refit_cooks=True, n_cpus=max(1, int(threads)), quiet=True)
    dds.deseq2()
    stats = DeseqStats(dds, contrast=["group", "test", "ref"], quiet=True)
    stats.summary()
    table = stats.results_df
    out = {"genes": [str(g) for g in table.index]}
    for metric, column in (("basemean", "baseMean"), ("log2fc", "log2FoldChange"), ("stat", "stat"), ("pvalue", "pvalue"), ("padj", "padj")):
        out[metric] = [_round(v) for v in table[column].tolist()]
    return out


def run_job(path: str, design: dict, threads: int = 1, only=None, clock=time.monotonic) -> dict:
    """Every comparison of ``design`` (``{"gene_column", "contrasts": [{"id", "test": [...], "ref": [...]}]}``) on the table at ``path``.
    ``only`` = ids of the comparisons to compute (the server re-computes a sample). Returns ``{"results": [{"id", ...run_contrast}], "seconds"}``."""
    started = clock()
    contrasts = [c for c in design.get("contrasts") or [] if only is None or c.get("id") in only]
    columns = sorted({col for c in contrasts for col in list(c.get("test") or []) + list(c.get("ref") or [])})
    counts = read_counts(path, design.get("gene_column") or "", columns)
    results = []
    for contrast in contrasts:
        results.append({"id": contrast["id"], **run_contrast(counts, contrast["test"], contrast["ref"], threads)})
    return {"results": results, "seconds": round(clock() - started, 2)}


def compare(ours: dict, theirs: dict, max_lfc_diff: float = 0.01, min_agreement: float = 0.995) -> str:
    """Whether a re-computed comparison (``ours``) agrees with what was sent (``theirs``): ``''`` when it does, else the reason.

    The two may come from different computers and library builds: DESeq2's fit then differs in a handful of genes whose adjusted p-value is
    empty (Cook's outliers and the like, which DESeq2 itself sets aside). Only genes with an adjusted p-value in OUR computation are compared;
    at least ``min_agreement`` of them must have the same log2 fold change (within ``max_lfc_diff``) and the same p-value (within 1e-3 or 1%),
    and the base means, which involve no fitting, must all agree."""
    if ours.get("genes") != theirs.get("genes"):
        return "the genes differ from the server's computation"
    n = len(ours["genes"])
    for metric in METRICS:
        if len(theirs.get(metric) or []) != n:
            return f"{metric}: wrong length"
    for a, b in zip(ours["basemean"], theirs["basemean"]):
        if (a is None) != (b is None) or (a is not None and abs(a - b) > max(1e-6, 1e-4 * abs(a))):
            return "the base means differ from the server's computation"
    compared = agree = 0
    for i in range(n):
        if ours["padj"][i] is None:
            continue
        compared += 1
        lfc_a, lfc_b, p_a, p_b = ours["log2fc"][i], theirs["log2fc"][i], ours["pvalue"][i], theirs["pvalue"][i]
        if None in (lfc_a, lfc_b, p_a, p_b):
            continue
        if abs(lfc_a - lfc_b) <= max_lfc_diff and abs(p_a - p_b) <= max(1e-3, 0.01 * abs(p_a)):
            agree += 1
    if compared and agree / compared < min_agreement:
        return f"only {agree} of {compared} genes agree with the server's computation"
    return ""
