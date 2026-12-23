"""Run with the toolbox's python: ``singlecell_cells.py task.json answer.json``. The computing is ``singlecell/engine.py``, the file SpaceBio's core uses too.

``task.json``: ``{"samples": [{"name", "files": {"h5"} | {"matrix", "features", "barcodes"} | {"zip"}}], "sets": {type: [marker genes]}, "threads"}``.
"""
import json
import os
import sys


def main(config, answer):
    with open(config) as fh:
        task = json.load(fh)
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMBA_NUM_THREADS"):       # read when the libraries load
        os.environ[name] = str(task["threads"])
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "singlecell"))
    import anndata
    import engine
    import scanpy

    samples, free, notes = [], {}, {}
    for s in sorted(task["samples"], key=lambda s: s["name"]):
        try:
            sample, own, note = engine.prepare(s["name"], s["files"])
        except (engine.Unreadable, engine.AnalysisError, OSError, ValueError, KeyError) as exc:
            sys.exit(f"{s['name']}: its count matrix cannot be used ({exc})")
        for path in s["files"].values():
            os.remove(path)
        notes[s["name"]] = {**note, "droplets": len(sample["barcodes"]) + note.get("empty", 0), "genes": int((sample["counts"].getnnz(axis=0) > 0).sum())}
        samples.append(sample)
        if own is not None:
            free[s["name"]] = own
    try:
        found = engine.run(samples, task["sets"], free)
    except engine.AnalysisError as exc:
        sys.exit(str(exc))
    with open(answer, "w") as fh:
        json.dump({"found": found, "notes": notes, "tools": {"scanpy": scanpy.__version__, "anndata": anndata.__version__, "engine": engine.VERSION}}, fh)


if __name__ == "__main__":
    main(*sys.argv[1:])
