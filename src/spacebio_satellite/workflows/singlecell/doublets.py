"""Doublets: two cells in one droplet, read as one cell with the genes of both.

Scrublet (Wolock et al. 2019, Cell Systems 8:281; scanpy's implementation) scores each cell of a sample by how much its neighbourhood looks like
pairs of cells added together. Its automatic threshold is not used: on OSD-403 and OSD-404 it called almost nothing. Instead the highest scores
are left out, as many as the 10x protocol makes: ``RATE_PER_THOUSAND`` more for every 1,000 cells of the sample.

Limits, measured by adding random pairs of a sample's own cells to it: 29 to 66% of them are found on OSD-403, 24 to 55% on OSD-404's samples of 500 cells or more. Two
cells of the same type cannot be told from one, some of the cells left out are single, and a white cell with a red one is not seen (red cells
are not among the cells scored).
"""
from __future__ import annotations

import numpy as np

RATE_PER_THOUSAND = 0.008
MIN_SAMPLE_CELLS = 500        # below it the score does no better than chance on some samples, and under 0.4% of the cells are expected to be doublets


def find(counts, seed: int = 0):
    """Mask of the cells of ONE sample (``counts``: CSR cells x genes, raw) taken for doublets, None when the sample is too small to tell."""
    import anndata as ad
    import scanpy as sc

    n = counts.shape[0]
    if n < MIN_SAMPLE_CELLS:
        return None
    rate = RATE_PER_THOUSAND * n / 1000
    cells = ad.AnnData(counts.astype(np.float32))
    sc.pp.scrublet(cells, expected_doublet_rate=rate, threshold=1.0, random_state=seed, verbose=False)
    out = np.zeros(n, dtype=bool)
    out[np.argsort(-cells.obs["doublet_score"].values, kind="stable")[:round(rate * n)]] = True
    return out
