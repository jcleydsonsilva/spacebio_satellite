"""From the mzML runs of one LC-MS study to one table of its features per ion mode (run by ``metabolome.py`` with the toolbox's Python).

    python -I metabolome_table.py config.json out.json

1. Every run: survey spectra of the ion mode; profile spectra are centroided first (told from the points themselves, not from the label).
   OpenMS finds the mass traces, splits them into chromatographic peaks and joins isotopes into features (FeatureFindingMetabo).
2. The runs are aligned in time and their features linked (FeatureGroupingAlgorithmKD: a LOESS warp, then linking in a k-d tree). A feature is kept when it was found in ``min_runs`` runs.
3. Every kept feature is measured again in every run, in the same window of m/z and (aligned) time: the area under the highest peak of each scan.
   So a value is missing only where there is no signal, not where the peak finder missed it.
4. Ions of one compound (adducts, 13C, water loss, dimers) are joined when they come out together, rise and fall together over the runs, and their masses differ as those ions do.
5. Fragment spectra taken on a feature are compared with MassBank's of the same precursor and ion mode (matchms, spectral entropy).

Values are areas as measured: normalisation, the quality filters and every comparison are the core's work.
"""
import json
import math
import multiprocessing
import os
import sys

for _name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ[_name] = "1"                    # the runs are what is done side by side, as many as the volunteer allows

import numpy as np  # noqa: E402

PROTON, CARBON13 = 1.007276, 1.003355
# name -> (molecules, what is added in Da, charge); the first is what an ion is taken for when nothing says otherwise
IONS = {"positive": {"[M+H]+": (1, PROTON, 1), "[M+Na]+": (1, 22.989218, 1), "[M+NH4]+": (1, 18.033826, 1), "[M+K]+": (1, 38.963158, 1), "[M+H-H2O]+": (1, PROTON - 18.010565, 1),
                     "[2M+H]+": (2, PROTON, 1), "[M+2H]2+": (1, 2 * PROTON, 2)},
        "negative": {"[M-H]-": (1, -PROTON, 1), "[M+Cl]-": (1, 34.969402, 1), "[M+HCOO]-": (1, 44.998201, 1), "[M-H-H2O]-": (1, -PROTON - 18.010565, 1), "[2M-H]-": (2, -PROTON, 1)}}
SAME_TIME, TOGETHER = 2.0, 0.8                 # seconds, and the correlation over the runs, for two ions of one compound
MIN_SCORE, MIN_PEAKS = 0.75, 3                 # spectral entropy similarity (Li et al. 2021: 0.75) and fragments in common, the precursor not counted
SPECTRA_PER_FEATURE = 5
PEAKS_PER_SCAN = 400                           # the noise is the median peak, or higher where a scan has thousands (a time-of-flight writes every ion it counts)
MAX_FEATURES = 40_000


def ion_mz(mass, ion):
    n, add, z = ion
    return (n * mass + add) / z


def is_profile(mz, intensity):
    """Whether a spectrum is a drawn curve and not a list of peaks: most points with signal stand closer than two peaks could. The zeros say nothing:
    some converters put them around peaks already centroided."""
    mz = mz[np.asarray(intensity) > 0]
    if len(mz) < 50:
        return False
    return bool(np.mean(np.diff(mz) / mz[1:] < 30e-6) > .5)


# ------------------------------------------------------------------------------------------------ one run
def read(job):
    """The survey peaks of a run and mode (three arrays: scan times, m/z and intensity with their scan) and its fragment spectra, kept in a file."""
    import pyopenms as oms

    path, mode, keep = job
    exp = oms.MSExperiment()
    oms.MzMLFile().load(path, exp)
    polarity = {"positive": oms.IonSource.Polarity.POSITIVE, "negative": oms.IonSource.Polarity.NEGATIVE}
    picker, times, sizes, all_mz, all_int, fragments, profile, unsaid = oms.PeakPickerHiRes(), [], [], [], [], [], 0, 0
    for s in exp:
        said = s.getInstrumentSettings().getPolarity()
        if said == polarity["negative" if mode == "positive" else "positive"]:
            continue
        unsaid += said != polarity[mode]
        level = s.getMSLevel()
        if level > 2 or not s.size():
            continue
        s.sortByPosition()
        mz, intensity = s.get_peaks()
        if is_profile(mz, intensity):
            profile += level == 1
            s.setType(oms.SpectrumSettings.SpectrumType.PROFILE)
            picked = oms.MSSpectrum()
            picker.pick(s, picked)
            mz, intensity = picked.get_peaks()
        mz, intensity = np.asarray(mz, np.float64), np.asarray(intensity, np.float32)
        good = intensity > 0
        mz, intensity = mz[good], intensity[good]
        if level == 1:
            times.append(s.getRT())
            sizes.append(len(mz))
            all_mz.append(mz)
            all_int.append(intensity)
        elif s.getPrecursors() and len(mz) >= MIN_PEAKS:
            top = np.sort(np.argsort(-intensity, kind="stable")[:100])
            fragments.append((s.getRT(), s.getPrecursors()[0].getMZ(), mz[top], intensity[top]))
    if not times:
        return {"survey": 0, "fragments": len(fragments), "profile": False, "unsaid": unsaid, "noise": 0.0, "peaks": 0}
    order = np.argsort(times, kind="stable")
    mz, intensity = np.concatenate([all_mz[i] for i in order]), np.concatenate([all_int[i] for i in order])
    np.savez(keep, rt=np.array(times)[order], size=np.array(sizes)[order], mz=mz, intensity=intensity,
             f_rt=np.array([f[0] for f in fragments]), f_mz=np.array([f[1] for f in fragments]), f_size=np.array([len(f[2]) for f in fragments], int),
             f_peaks=np.concatenate([f[2] for f in fragments]) if fragments else np.zeros(0), f_int=np.concatenate([f[3] for f in fragments]) if fragments else np.zeros(0))
    return {"survey": len(times), "fragments": len(fragments), "profile": profile > len(times) / 2, "unsaid": unsaid, "noise": float(np.quantile(intensity, max(.5, 1 - PEAKS_PER_SCAN * len(times) / len(mz)))) if len(mz) else 0.0,
            "peaks": len(mz), "minutes": round((max(times) - min(times)) / 60, 2)}


def find(job):
    """The features of a run, kept as featureXML. Returns how many."""
    import pyopenms as oms

    keep, out, ppm, noise = job
    data = np.load(keep)
    exp, at = oms.MSExperiment(), 0
    for rt, n in zip(data["rt"], data["size"]):
        s = oms.MSSpectrum()
        s.setRT(float(rt))
        s.setMSLevel(1)
        s.set_peaks((data["mz"][at:at + n], data["intensity"][at:at + n]))
        s.setType(oms.SpectrumSettings.SpectrumType.CENTROID)
        exp.addSpectrum(s)
        at += n
    traces = _run(oms.MassTraceDetection(), "run", exp, mass_error_ppm=float(ppm), noise_threshold_int=float(noise))
    peaks = _run(oms.ElutionPeakDetection(), "detectPeaks", traces, width_filtering="fixed", masstrace_snr_filtering="false")
    found = oms.FeatureMap()
    _run(oms.FeatureFindingMetabo(), "run", peaks, found, isotope_filtering_model="none", remove_single_traces="false", mz_scoring_13C="false", report_convex_hulls="false")
    found.sortByMZ()
    found.setUniqueIds()
    oms.FeatureXMLFile().store(out, found)
    return found.size()


def _run(tool, how, *data, **settings):
    p = tool.getDefaults()
    for k, v in settings.items():
        p.setValue(k, v)
    tool.setParameters(p)
    return getattr(tool, how)(*data)


def measure(job):
    """Area of every feature in one run: ``windows`` is (m/z, start, end) in this run's own time. NaN where fewer than three scans have signal."""
    keep, windows, ppm = job
    data = np.load(keep)
    rt = data["rt"]
    scan = np.repeat(np.arange(len(rt)), data["size"])
    order = np.argsort(data["mz"], kind="stable")
    mz, intensity, scan = data["mz"][order], data["intensity"][order].astype(float), scan[order]
    low, high = np.searchsorted(mz, windows[:, 0] * (1 - ppm * 1e-6)), np.searchsorted(mz, windows[:, 0] * (1 + ppm * 1e-6))
    first, last = np.searchsorted(rt, windows[:, 1]), np.searchsorted(rt, windows[:, 2], side="right")
    out = np.full(len(windows), np.nan)
    for i in range(len(windows)):
        s = scan[low[i]:high[i]]
        inside = (s >= first[i]) & (s < last[i])
        if inside.sum() < 3:
            continue
        line = np.zeros(last[i] - first[i])
        np.maximum.at(line, s[inside] - first[i], intensity[low[i]:high[i]][inside])
        if (line > 0).sum() >= 3:
            out[i] = np.trapezoid(line, rt[first[i]:last[i]])
    return out


# ------------------------------------------------------------------------------------------------ all the runs
def link(files, ppm, min_runs):
    """``(m/z, time, width, time in every run, charge)`` of the features found in ``min_runs`` runs or more, in the time of the consensus."""
    import pyopenms as oms

    maps = []
    for path in files:
        m = oms.FeatureMap()
        oms.FeatureXMLFile().load(path, m)
        maps.append(m)
    group = oms.FeatureGroupingAlgorithmKD()
    p = group.getDefaults()
    for k, v in {"mz_unit": "ppm", "warp:enabled": "true" if len(maps) > 1 else "false", "warp:rt_tol": 30.0, "warp:mz_tol": float(ppm), "link:rt_tol": 10.0, "link:mz_tol": float(ppm)}.items():
        old = p.getValue(k)
        p.setValue(k, (v == "true") if isinstance(old, bool) else v)
    group.setParameters(p)
    together = oms.ConsensusMap()
    headers = together.getColumnHeaders()
    for i, m in enumerate(maps):
        h = oms.ColumnHeader()
        h.filename, h.size, h.unique_id = f"run{i}", m.size(), m.getUniqueId()
        headers[i] = h
    together.setColumnHeaders(headers)
    group.group(maps, together)
    rows, seen = [], []
    for c in together:
        at = {h.getMapIndex(): (h.getRT(), h.getWidth()) for h in c.getFeatureList()}
        if len(at) < min_runs:
            continue
        rows.append((c.getMZ(), c.getRT(), float(np.median([w for _, w in at.values()])), c.getCharge()))
        seen.append(at)
    order = sorted(range(len(rows)), key=lambda i: rows[i][:2])
    return np.array([rows[i] for i in order], float).reshape(-1, 4), [seen[i] for i in order]


def shifts(table, seen, runs):
    """For every run a function from the consensus time to the run's own: the running median of what its linked features moved."""
    out = []
    for r in range(runs):
        pairs = np.array(sorted((table[i, 1], at[r][0] - table[i, 1]) for i, at in enumerate(seen) if r in at)).reshape(-1, 2)
        if len(pairs) < 20:
            out.append((np.array([0.0]), np.array([0.0])))
            continue
        parts = np.array_split(pairs, max(5, min(50, len(pairs) // 40)) if len(pairs) >= 100 else 3)
        out.append((np.array([np.median(p[:, 0]) for p in parts]), np.array([np.median(p[:, 1]) for p in parts])))
    return out


def compounds(mz, rt, values, mode, ppm):
    """``(group, ion)`` of every feature: features of one group are ions of one compound. ``ion`` is "" when nothing tells it."""
    n = len(mz)
    group, ion = np.full(n, -1), [""] * n
    if not n:
        return group, ion
    with np.errstate(divide="ignore", invalid="ignore"):
        logs = np.log2(values)
    strength = np.nan_to_num(np.nanmean(np.where(np.isfinite(logs), logs, np.nan), axis=1), nan=0) if values.shape[1] else np.zeros(n)
    by_mz = np.argsort(mz, kind="stable")
    sorted_mz = mz[by_mz]

    def alike(i, j):
        both = np.isfinite(logs[i]) & np.isfinite(logs[j])
        if both.sum() < 5:
            return False
        a, b = logs[i][both], logs[j][both]
        return a.std() > 1e-9 and b.std() > 1e-9 and np.corrcoef(a, b)[0, 1] >= TOGETHER

    def near(i, target):
        a, b = np.searchsorted(sorted_mz, [target * (1 - ppm * 1e-6), target * (1 + ppm * 1e-6)])
        rows = [j for j in by_mz[a:b] if j != i and group[j] < 0 and abs(rt[j] - rt[i]) <= SAME_TIME]
        rows = [j for j in sorted(rows, key=lambda j: abs(mz[j] - target)) if alike(i, j)]
        return rows[0] if rows else None

    names, number = list(IONS[mode]), 0
    for i in sorted(range(n), key=lambda i: (-strength[i], i)):
        if group[i] >= 0:
            continue
        best = {}
        for name in names:
            many, add, z = IONS[mode][name]
            mass = (mz[i] * z - add) / many
            if mass < 50:
                continue
            found = {other: j for other in names if other != name and (j := near(i, ion_mz(mass, IONS[mode][other]))) is not None}
            if name != names[0] and names[0] not in found:            # the plain ion must be there too: a lone pair of odd ions is mostly chance
                continue
            if len(found) > len(best.get("found", {})):
                best = {"name": name, "found": found}
        group[i] = number
        if best:
            ion[i] = best["name"]
            for other, j in best["found"].items():
                group[j], ion[j] = number, other
        for j in [k for k in range(n) if group[k] == number] if best else [i]:
            carbon = near(j, mz[j] + CARBON13 / (IONS[mode][ion[j]][2] if ion[j] else 1))
            if carbon is not None:
                group[carbon], ion[carbon] = number, "13C"
        number += 1
    return group, ion


# ------------------------------------------------------------------------------------------------ fragment spectra
def library(path, mode, wanted, ppm):
    """MassBank's spectra (NIST text format) of this ion mode whose precursor is one of ``wanted`` (sorted m/z)."""
    out, entry, peaks, left = [], {}, [], 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if left:
                a, b = line.split()[:2]
                peaks.append((float(a), float(b)))
                left -= 1
                if not left and len(peaks) >= MIN_PEAKS:
                    out.append((entry, peaks))
                continue
            key, _, value = line.partition(":")
            value = value.strip()
            if key == "Name":
                entry, peaks = {"name": value}, []
            elif key in ("DB#", "InChIKey", "Formula", "PrecursorMZ", "Precursor_type", "Ion_mode", "Spectrum_type", "Instrument_type"):
                entry[key] = value
            elif key == "Num Peaks":
                try:
                    precursor = float(entry.get("PrecursorMZ", ""))
                except ValueError:
                    precursor = 0.0
                at = np.searchsorted(wanted, precursor)
                close = any(abs(wanted[k] - precursor) <= ppm * 1e-6 * precursor for k in (at - 1, at) if 0 <= k < len(wanted))
                right = entry.get("Ion_mode", "").lower() == mode and entry.get("Spectrum_type", "MS2") == "MS2" and "GC" not in entry.get("Instrument_type", "")
                count = int(value or 0)
                if precursor and close and right and count:
                    left, peaks = count, []
                    entry["mz"] = precursor
                else:
                    for _ in range(count):
                        next(fh, None)
    out.sort(key=lambda x: (x[0]["mz"], x[0].get("DB#", "")))
    return out


def identify(table, moved, keeps, mode, ppm, massbank):
    """``{feature: the best MassBank spectrum}`` and how many features have a fragment spectrum."""
    from matchms import Spectrum
    from matchms.similarity import Entropy

    taken = {}
    order = np.argsort(table[:, 0], kind="stable")
    mz = table[order, 0]
    for r, keep in enumerate(keeps):
        data = np.load(keep)
        ends = np.cumsum(data["f_size"])
        for k in range(len(data["f_mz"])):
            precursor, rt = data["f_mz"][k], data["f_rt"][k]
            a, b = np.searchsorted(mz, [precursor * (1 - 2 * ppm * 1e-6), precursor * (1 + 2 * ppm * 1e-6)])
            rows = [i for i in order[a:b] if abs(rt - table[i, 1] - moved[r][i]) <= max(6.0, table[i, 2])]
            if not rows:
                continue
            i = min(rows, key=lambda i: (abs(rt - table[i, 1] - moved[r][i]), i))
            piece = slice(ends[k] - data["f_size"][k], ends[k])
            taken.setdefault(int(i), []).append((float(data["f_int"][piece].sum()), r, k, data["f_peaks"][piece].copy(), data["f_int"][piece].astype(float)))
    if not taken or not massbank:
        return {}, len(taken)
    known = library(massbank, mode, np.sort(table[sorted(taken), 0]), 2 * ppm)
    known_mz = np.array([e["mz"] for e, _ in known])
    made = {}

    def spectrum(peaks, intensity, precursor):
        by = np.argsort(peaks, kind="stable")
        return Spectrum(mz=np.asarray(peaks, float)[by], intensities=np.asarray(intensity, float)[by] / max(intensity), metadata={"precursor_mz": float(precursor), "ionmode": mode})

    score, out = Entropy(tolerance=0.02), {}
    for i in sorted(taken):
        a, b = np.searchsorted(known_mz, [table[i, 0] * (1 - 2 * ppm * 1e-6), table[i, 0] * (1 + 2 * ppm * 1e-6)])
        best = None
        for _, _, _, peaks, intensity in sorted(taken[i], key=lambda x: (-x[0], x[1], x[2]))[:SPECTRA_PER_FEATURE]:
            ours = spectrum(peaks, intensity, table[i, 0])
            for k in range(a, b):
                entry, theirs = known[k]
                if k not in made:
                    made[k] = spectrum([p for p, _ in theirs], [v for _, v in theirs], entry["mz"])
                s = score.pair(ours, made[k])
                value = float(s["score"]) if getattr(s, "dtype", None) is not None and s.dtype.names else float(s)
                if value < MIN_SCORE or best and value <= best["score"]:
                    continue
                mine, other = peaks[peaks < table[i, 0] - 1.6], np.array([p for p, _ in theirs if p < entry["mz"] - 1.6])
                common = int(sum(bool(len(other)) and np.abs(other - p).min() <= 0.02 for p in mine))
                if common >= MIN_PEAKS:
                    best = {"score": value, "peaks": common, "name": entry["name"], "record": entry.get("DB#", ""), "inchikey": entry.get("InChIKey", ""), "formula": entry.get("Formula", ""), "ion": entry.get("Precursor_type", "")}
        if best:
            out[i] = {**best, "score": round(best["score"], 3)}
    return out, len(taken)


def one_mode(pool, mode, runs, config):
    """The table of one ion mode: ``runs`` is ``[(sample, mzML)]`` in the order of the columns."""
    folder, ppm = config["folder"], float(config["ppm"])
    keeps = [os.path.join(folder, f"{mode}{i:03d}.npz") for i in range(len(runs))]
    seen = pool.map(read, [(path, mode, keep) for (_, path), keep in zip(runs, keeps)], chunksize=1)
    empty = [runs[i][0] for i, s in enumerate(seen) if not s["survey"] or not s["peaks"]]
    if empty:
        raise SystemExit(f"no survey spectra of {mode} ions in: {', '.join(empty)[:200]}")
    noise = float(np.median([s["noise"] for s in seen]))
    maps = [k[:-4] + ".featureXML" for k in keeps]
    counts = pool.map(find, [(k, m, ppm, noise) for k, m in zip(keeps, maps)], chunksize=1)
    table, at = link(maps, ppm, int(config["min_runs"]))
    if not len(table):
        raise SystemExit(f"no feature of {mode} ions was found in enough runs")
    if len(table) > MAX_FEATURES:
        raise SystemExit(f"{len(table)} features of {mode} ions: more than this workflow accepts")
    lines = shifts(table, at, len(runs))
    moved = [np.interp(table[:, 1], x, y) for x, y in lines]
    half = np.clip(table[:, 2], 3.0, 30.0)                              # twice the half width at half height: nearly the whole peak
    windows = [np.column_stack([table[:, 0], table[:, 1] + m - half, table[:, 1] + m + half]) for m in moved]
    values = np.column_stack(pool.map(measure, [(k, w, ppm) for k, w in zip(keeps, windows)], chunksize=1))
    alive = np.isfinite(values).sum(axis=1) >= int(config["min_runs"])
    table, values, moved = table[alive], values[alive], [m[alive] for m in moved]
    group, ion = compounds(table[:, 0], table[:, 1], values, mode, ppm)
    named, with_fragments = identify(table, moved, keeps, mode, ppm, config.get("massbank"))
    features = [{"mz": round(float(table[i, 0]), 5), "rt": round(float(table[i, 1]), 2), "group": int(group[i]), "ion": ion[i], "charge": int(table[i, 3]), "spectrum": named.get(i),
                 "values": [None if not math.isfinite(v) else float(f"{v:.5g}") for v in values[i]]} for i in range(len(table))]
    about = {sample: {**s, "features": c, "shift": round(float(np.median(np.abs(m))) if len(m) else 0.0, 2)} for (sample, _), s, c, m in zip(runs, seen, counts, moved)}
    return {"columns": [s for s, _ in runs], "features": features}, about, {"noise": noise, "features": len(features), "compounds": int(group.max()) + 1, "with_fragments": with_fragments, "identified": len(named)}


def main(config, out):
    with open(config) as fh:
        config = json.load(fh)
    answer = {"modes": {}, "runs": {}, "totals": {}}
    with multiprocessing.get_context("spawn").Pool(max(1, int(config.get("threads") or 1))) as pool:
        for mode, runs in config["modes"].items():
            answer["modes"][mode], answer["runs"][mode], answer["totals"][mode] = one_mode(pool, mode, runs, config)
    with open(out, "w") as fh:
        json.dump(answer, fh)


if __name__ == "__main__":
    main(*sys.argv[1:3])
