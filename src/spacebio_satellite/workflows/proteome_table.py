"""From Sage's matches and MS2Rescore's scores to one table of proteins (run by ``proteome.py`` with the toolbox's Python; needs numpy only).

    python -I proteome_table.py config.json out.json

1. False discoveries are counted on the rescored matches of the whole study with the decoys (reversed sequences) at three levels: spectrum matches,
   peptides, and proteins (picked: a protein competes with its own decoy). What is above 1% at any level is not used.
2. Proteins: those with the same peptides are one group; a group whose peptides are all found in a better group is dropped (parsimony). A group is
   measured with the peptides of its own only, never with one it shares.
3. Label-free: the peptides' areas (Sage; traced between runs with its own decoys, 1%). Sage gives an area in every run, where a peptide is absent that of
   the background, a thousand times too small: an area below those of 95% of the peptides identified in that run is "not measured". The others are summed over the fractions of a sample, then joined per protein
   as MaxLFQ does: the median ratio of every two samples over the peptides both have, solved by least squares. Isobaric labels: the reporter ions of
   each spectrum against their own mean, the median over the spectra of a protein, at the level of the protein's summed signal.

Quantities are log2 and not normalised between samples: that is the core's work, as is every comparison.
"""
import csv
import json
import re
import sys
from collections import Counter, defaultdict

import numpy as np

FDR = 0.01
FLOOR, FLOOR_PEPTIDES = 5, 100  # percent of a run's identified peptides whose areas set its floor; with fewer peptides than this no floor is set
MIN_PAIR = 1                   # peptides two samples must share for a ratio between them


def plain(peptide):
    """A peptide's modified sequence, whoever wrote it: residues with the rounded mass of what they carry."""
    text = re.sub(r"/\d+$", "", peptide).replace("]-", "]")
    return re.sub(r"\[([+-]?[\d.]+)\]", lambda m: f"[{float(m.group(1)):+.2f}]", text)


def qvalues(scores, decoys):
    """The share of false targets among those at least as good, never rising with the score: (decoys + 1) / targets."""
    order = np.argsort(-scores, kind="stable")
    d = np.cumsum(decoys[order])
    t = np.cumsum(~decoys[order])
    last = np.r_[np.diff(scores[order]) != 0, True] if len(order) else np.array([], bool)         # ties share the worst of their values
    q = np.where(last, (d + 1) / np.maximum(t, 1), np.inf)
    q = np.minimum(np.minimum.accumulate(q[::-1])[::-1], 1.0)
    out = np.empty(len(scores))
    out[order] = q
    return out


def groups_of(peptides):
    """``[(members, own peptides, all peptides)]`` of ``{peptide: proteins}``: same peptides, same group; the fewest groups that explain every peptide."""
    holds = defaultdict(set)
    for pep, prots in peptides.items():
        for p in prots:
            holds[p].add(pep)
    same = defaultdict(list)
    for p, peps in holds.items():
        same[frozenset(peps)].append(p)
    waiting = {tuple(sorted(m)): set(s) for s, m in same.items()}
    left, chosen = set(peptides), []
    by_pep = defaultdict(set)
    for m, s in waiting.items():
        for pep in s:
            by_pep[pep].add(m)
    gain = {m: len(s) for m, s in waiting.items()}
    buckets = defaultdict(set)
    for m, n in gain.items():
        buckets[n].add(m)
    for n in range(max(buckets, default=0), 0, -1):
        while buckets[n]:
            m = min(buckets[n], key=lambda x: (-len(waiting[x]), x))
            buckets[n].discard(m)
            chosen.append(m)
            for pep in waiting[m] & left:
                left.discard(pep)
                for other in by_pep[pep]:
                    if other != m and gain[other] and other in buckets[gain[other]]:
                        buckets[gain[other]].discard(other)
                        gain[other] -= 1
                        buckets[gain[other]].add(other)
    kept = set(chosen)
    users = Counter(pep for m in kept for pep in waiting[m])
    return [(list(m), {p for p in waiting[m] if users[p] == 1}, waiting[m]) for m in sorted(kept)]


def maxlfq(x):
    """One protein's log2 quantity per sample from its peptides (rows; log2, NaN where not seen)."""
    n = x.shape[1]
    seen = np.isfinite(x)
    out = np.full(n, np.nan)
    a, b = np.zeros((n, n)), np.zeros(n)
    linked = {i: {i} for i in range(n) if seen[:, i].any()}
    for i in range(n):
        for j in range(i + 1, n):
            both = seen[:, i] & seen[:, j]
            if both.sum() >= MIN_PAIR:
                r = np.median(x[both, i] - x[both, j])
                a[i, i] += 1; a[j, j] += 1; a[i, j] -= 1; a[j, i] -= 1                             # noqa: E702
                b[i] += r; b[j] -= r                                                              # noqa: E702
                if linked[i] is not linked[j]:
                    linked[i] |= linked[j]
                    for k in linked[j]:
                        linked[k] = linked[i]
    for part in {id(s): s for s in linked.values()}.values():                                      # samples no peptide links cannot be put on one scale by ratios
        idx = np.array(sorted(part))
        m = len(idx)
        top = np.log2(np.nansum(2.0 ** x[:, idx]))                                                 # the protein's whole signal, shared out by the ratios
        if m == 1:
            out[idx] = top
            continue
        sol = np.linalg.lstsq(np.vstack([a[np.ix_(idx, idx)], np.ones(m)]), np.r_[b[idx], 0.0], rcond=None)[0]
        out[idx] = sol + top - np.log2(np.sum(2.0 ** sol))
    return out


def reporters(x):
    """One protein's log2 quantity per channel from its spectra (rows; linear, 0 where not seen)."""
    x = np.where(x > 0, x, np.nan)
    x = x[np.isfinite(x).sum(axis=1) >= max(2, x.shape[1] // 2)]
    if not len(x):
        return None
    logs = np.log2(x)
    ratio = logs - np.nanmean(logs, axis=1, keepdims=True)
    with np.errstate(all="ignore"):
        middle = np.array([np.nanmedian(c) if np.isfinite(c).any() else np.nan for c in ratio.T])
    return middle + np.log2(np.nansum(x)) - np.log2(np.nansum(2.0 ** middle))


def floors(areas, identified, stem):
    """``{run: area}`` below which nothing tells a peptide from the background."""
    known = defaultdict(list)
    for r in areas:
        pep = plain(r["peptide"])
        for name, value in r.items():
            if name and value and (stem(name), pep) in identified and float(value) > 0:
                known[stem(name)].append(float(value))
    return {run: float(np.percentile(v, FLOOR)) for run, v in known.items() if len(v) >= FLOOR_PEPTIDES}


def rows(path):
    csv.field_size_limit(2**31 - 1)
    with open(path, newline="") as fh:
        yield from csv.DictReader(fh, delimiter="\t")


def main(config_path, out_path):
    with open(config_path) as fh:
        c = json.load(fh)
    stem = lambda name: re.sub(r"\.mzML(\.gz)?$", "", name.rsplit("/", 1)[-1])                     # noqa: E731
    decoy, contaminant = c["decoy"], c["contaminant"]
    rescored = {}
    for r in rows(c["rescored"]):
        rescored[(r["run"], r["spectrum_id"])] = float(r["score"])
    psms = []
    for r in rows(c["matches"]):
        key = (stem(r["filename"]), r["scannr"])
        if key in rescored:
            psms.append((key[0], key[1], plain(r["peptide"]), r["proteins"].split(";"), r["label"] == "-1", rescored[key], float(r["precursor_ppm"]), float(r["fragment_ppm"]),
                         int(r["missed_cleavages"]), int(r["charge"]), float(r["ms2_intensity"]), float(r["spectrum_q"])))
    if not psms:
        raise SystemExit("no spectrum matched")
    score, is_decoy = np.array([p[5] for p in psms]), np.array([p[4] for p in psms])
    psm_q = qvalues(score, is_decoy)

    best = {}
    for i, p in enumerate(psms):
        if p[2] not in best or score[i] > score[best[p[2]]]:
            best[p[2]] = i
    names = sorted(best)
    pep_q = dict(zip(names, qvalues(np.array([score[best[n]] for n in names]), np.array([is_decoy[best[n]] for n in names]))))

    top = {}                                                                                       # best peptide of every protein, decoys apart
    for n in names:
        i = best[n]
        for prot in psms[i][3]:
            top[prot] = max(top.get(prot, -np.inf), score[i])
    picked = []
    for prot in {p.removeprefix(decoy) for p in top}:
        t, d = top.get(prot, -np.inf), top.get(decoy + prot, -np.inf)
        picked.append((prot, max(t, d), d >= t))
    picked.sort()
    prot_q = dict(zip([p[0] for p in picked if True], qvalues(np.array([p[1] for p in picked]), np.array([p[2] for p in picked]))))
    lost = {p[0] for p in picked if p[2]}

    accepted = {n: [p for p in psms[best[n]][3] if p not in lost and prot_q.get(p, 1) <= FDR] for n in names if pep_q[n] <= FDR and not is_decoy[best[n]]}
    accepted = {n: p for n, p in accepted.items() if p}
    groups = groups_of(accepted)
    owner = {pep: g for g, (_m, own, _all) in enumerate(groups) for pep in own}

    columns, column_of = [], {}
    if c["quantity"] == "lfq":
        for s in c["samples"]:
            for f in s["files"]:
                column_of[f] = len(columns)
            columns.append(s["name"])
        area = defaultdict(lambda: np.zeros(len(columns)))
        floor = floors(rows(c["areas"]), {(p[0], p[2]) for i, p in enumerate(psms) if psm_q[i] <= FDR and not p[4]}, stem)
        for r in rows(c["areas"]):
            pep = plain(r["peptide"])
            if pep not in owner or float(r["q_value"]) > FDR:
                continue
            for name, value in r.items():
                if name and re.search(r"\.mzML(\.gz)?$", name) and value and float(value) > 0 and float(value) >= floor.get(stem(name), 0.0):
                    area[pep][column_of[stem(name)]] += float(value)
        table = defaultdict(list)
        for pep in sorted(area):
            table[owner[pep]].append(np.where(area[pep] > 0, np.log2(np.maximum(area[pep], 1)), np.nan))
        quantities = {g: maxlfq(np.array(v)) for g, v in table.items()}
        used = {g: len(v) for g, v in table.items()}
    else:
        wide = len(c["channels"])
        for s in c["samples"]:
            for f in s["files"]:
                column_of[f] = len(columns) // wide
            columns += [f"{s['name']}|{ch}" for ch in c["channels"]]
        sure = {(p[0], p[1]): owner[p[2]] for i, p in enumerate(psms) if psm_q[i] <= FDR and not p[4] and p[2] in owner}
        which = {(p[0], p[1]): p[2] for p in psms}
        spectra, seen = defaultdict(list), defaultdict(set)
        for r in rows(c["areas"]):
            key = (stem(r["filename"]), r["scannr"])
            if key in sure:
                spectra[(sure[key], column_of[key[0]])].append([float(r[f"tmt_{i + 1}"] or 0) for i in range(wide)])
                seen[sure[key]].add(which[key])
        quantities, used = {}, {g: len(v) for g, v in seen.items()}
        for (g, plex), v in sorted(spectra.items()):
            values = reporters(np.array(v))
            if values is not None:
                quantities.setdefault(g, np.full(len(columns), np.nan))[plex * wide:(plex + 1) * wide] = values

    clean = lambda p: p.split("|")[1] if p.count("|") >= 2 else p                                  # noqa: E731
    proteins, contaminants = [], np.zeros(len(columns))
    total = np.zeros(len(columns))
    for g, (members, own, every) in enumerate(groups):
        values = quantities.get(g)
        dirty = any(contaminant in m for m in members)
        if values is not None:
            linear = np.where(np.isfinite(values), 2.0 ** values, 0)
            total += linear
            contaminants += linear * dirty
        proteins.append({"accessions": list(dict.fromkeys(clean(m).removeprefix(contaminant) for m in members)), "contaminant": dirty, "peptides": len(every), "own": len(own), "used": used.get(g, 0),
                         "q": round(min(prot_q[m] for m in members), 6), "values": [None if values is None or not np.isfinite(v) else round(float(v), 3) for v in (values if values is not None else [np.nan] * len(columns))]})

    runs = {}
    for f in sorted({p[0] for p in psms}):
        ok = [i for i, p in enumerate(psms) if p[0] == f and psm_q[i] <= FDR and not p[4]]
        pick = lambda k: np.array([psms[i][k] for i in ok], float)                                 # noqa: E731,B023
        runs[f] = {"matched": sum(p[0] == f for p in psms), "psms": len(ok), "peptides": len({psms[i][2] for i in ok}),
                   "proteins": len({owner[psms[i][2]] for i in ok if psms[i][2] in owner}),
                   **({"precursor_ppm": round(float(np.median(pick(6))), 2), "fragment_ppm": round(float(np.median(pick(7))), 2), "missed_cleavages": round(float((pick(8) > 0).mean()), 4),
                       "charge": {str(k): v for k, v in sorted(Counter(psms[i][9] for i in ok).items())}} if ok else {})}
    out = {"columns": columns, "proteins": proteins, "runs": runs,
           "totals": {"matches": len(psms), "decoys": int(is_decoy.sum()), "psms": int(((psm_q <= FDR) & ~is_decoy).sum()), "psms_before_rescoring": sum(p[11] <= FDR and not p[4] for p in psms),
                      "peptides": len(accepted), "proteins": sum(not p["contaminant"] for p in proteins), "quantified": sum(not p["contaminant"] and any(v is not None for v in p["values"]) for p in proteins)},
           "contaminant_share": [round(float(a / b), 4) if b else None for a, b in zip(contaminants, total)]}
    with open(out_path, "w") as fh:
        json.dump(out, fh, sort_keys=True, separators=(",", ":"))


if __name__ == "__main__":
    main(*sys.argv[1:3])
