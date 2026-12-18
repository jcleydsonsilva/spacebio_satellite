"""amplicon/1: a 16S or ITS target of a study, downloaded and checked, primers looked for, DADA2 and IDTAXA run (faked here), tables sent."""
import csv
import gzip
import hashlib
import os
import shutil
import types

import pytest
import requests

from spacebio_satellite import amplicon, toolbox

pytestmark = pytest.mark.skipif(not amplicon.supported(), reason="the toolboxes have builds for macOS and Linux only")

PLATFORM = toolbox.platform_key()
TRAINING = b"RDX3 fake training set"
P515, P806 = "GTGCCAGCAGCCGCGGTAA", "GGACTACAAGGGTATCTAAT"


def fastq(n, start="", body="TACGGAGGGTGCAAGCGTTAATCGGAATTACTGGGCGTAAAG", quality="I"):
    seq = start + body
    return gzip.compress(b"".join(b"@r%d\n%s\n+\n%s\n" % (i, seq.encode(), (quality * len(seq)).encode()) for i in range(n)), mtime=0)


class Response:
    def __init__(self, data, status=200, cut=None):
        self.data, self.status_code, self.is_redirect, self.headers, self.cut = data, status, False, {}, cut

    def iter_content(self, size):
        for i in range(0, len(self.data), 64):
            if self.cut is not None and i >= self.cut:
                raise requests.ConnectionError("Remote end closed connection without response")
            yield self.data[i:i + 64]

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Session:
    def __init__(self, files, drop_first=()):
        self.files, self.asked, self.drop = files, [], set(drop_first)

    def get(self, url, **kw):
        self.asked.append(url)
        if url in self.drop:                                           # this file's first download is cut short
            self.drop.discard(url)
            return Response(self.files[url], cut=64)
        return Response(self.files[url]) if url in self.files else Response(b"", 404)


def make_task(files, target="16S", **over):
    samples = []
    for name in sorted({n.split("_R")[0] for n in files}):
        mates = sorted(n for n in files if n.startswith(name + "_R"))
        samples.append({"sample": name, "files": [{"name": m, "url": f"https://genelab-repo-prod.s3.amazonaws.com/{m}", "bytes": len(files[m]),
                                                   "md5": hashlib.md5(files[m]).hexdigest(), "reads": gzip.decompress(files[m]).count(b"\n") // 4} for m in mates]})
    task = {"id": 3, "kind": "amplicon/1", "workflow": "amplicon/1", "tools": {"dada2": "1.38.0", "DECIPHER": "3.6.0", "cutadapt": "5.2"},
            "accession": "OSD-9", "target": target, "layout": "PAIRED", "samples": samples,
            "toolbox": {"name": "amplicon-1", "lists": {PLATFORM: "a" * 64}, "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": "b" * 64}}},
            "training_set": {"key": "SILVA_SSU_r138_2_2024", "url": "https://drive.usercontent.google.com/download?id=x", "sha256": hashlib.sha256(TRAINING).hexdigest()},
            "settings": {"max_ee": [2, 2], "primer_share": 0.3, "quality_floor": 25},
            "allowed_hosts": ["github.com", "genelab-repo-prod.s3.amazonaws.com", "drive.usercontent.google.com", "conda.anaconda.org"], "max_download_bytes": 10**9}
    task.update(over)
    return task


def fake_tools(calls):
    """cutadapt copies its inputs; Rscript writes the three tables from the manifest, like amplicon.R."""
    def run(cmd, **kw):
        calls.append(cmd)
        tool = os.path.basename(cmd[0])
        if tool == "cutadapt":
            outs = [cmd[cmd.index("-o") + 1]] + ([cmd[cmd.index("-p") + 1]] if "-p" in cmd else [])
            for src, dst in zip(cmd[-len(outs):], outs):
                shutil.copy(src, dst)
        elif tool == "Rscript":
            manifest, out = cmd[2], cmd[3]
            rows = list(csv.DictReader(open(manifest), delimiter="\t"))
            calls.append(("manifest", rows))
            names = [r["sample"] for r in rows]
            open(os.path.join(out, "taxonomy-and-counts.tsv"), "w").write("ASV_ID\tdomain\tphylum\t" + "\t".join(names) + "\nASV_1\tBacteria\tBacillota\t" + "\t".join("7" for _ in names) + "\n")
            open(os.path.join(out, "ASVs.fasta"), "w").write(">ASV_1\nTACGGAGGGTGCAAGCGTTAATCGG\n")
            open(os.path.join(out, "read-count-tracking.tsv"), "w").write("sample\tstarting_reads\tdada2_chimera_removed\tfinal_perc_reads_retained\n" +
                                                                         "".join(f"{n}\t20\t7\t35\n" for n in names))
            open(os.path.join(out, "versions.txt"), "w").write("R 4.5.3\ndada2 1.38.0\nDECIPHER 3.6.0\ntraining set x.RData\ntruncLen 240,200\nmaxEE 2,2\n")
            assert all(r["r2"] for r in rows) or not any(r["r2"] for r in rows)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


@pytest.fixture
def world(tmp_path):
    calls, asked = [], []

    def ensure_toolbox(box, **kw):
        asked.append(box["name"])
        return str(tmp_path / "env")

    def go(task, session, **kw):
        return amplicon.run(task, cache=str(tmp_path / "cache"), threads=2, session=session, workdir=str(tmp_path), ensure_toolbox=ensure_toolbox,
                            subprocess_run=fake_tools(calls), sleep=lambda s: None, **kw)
    return types.SimpleNamespace(calls=calls, asked=asked, go=go, tmp=tmp_path)


def served(files, task):
    return {**{f["url"]: files[f["name"]] for s in task["samples"] for f in s["files"]}, task["training_set"]["url"]: TRAINING}


def test_a_study_is_downloaded_checked_trimmed_and_its_tables_sent(world):
    files = {f"S{i}_R1_raw.fastq.gz": fastq(20, "A" + P515) for i in (1, 2)} | {f"S{i}_R2_raw.fastq.gz": fastq(20, P806, "CCTGTTTGCTCCCCACGCTTTCG") for i in (1, 2)}
    task = make_task(files)
    session = Session(served(files, task), drop_first=[task["samples"][0]["files"][0]["url"]])
    body = world.go(task, session)
    assert world.asked == ["amplicon-1"]
    assert (body["workflow"], body["training_set"], body["tools"]["dada2"]) == ("amplicon/1", "SILVA_SSU_r138_2_2024", "1.38.0")
    assert [f["name"] for f in body["files"]] == ["S1_R1_raw.fastq.gz", "S1_R2_raw.fastq.gz", "S2_R1_raw.fastq.gz", "S2_R2_raw.fastq.gz"]
    assert all(f["reads"] == 20 and f["md5"] == hashlib.md5(files[f["name"]]).hexdigest() for f in body["files"])     # resumed after the dropped connection
    assert body["method"]["primers"] == ["515F", "806R"] and body["method"]["mates"] == "R1 and R2"
    cut = [c for c in world.calls if os.path.basename(c[0]) == "cutadapt"]
    assert len(cut) == 2 and cut[0][cut[0].index("-g") + 1] == amplicon.PRIMERS["16S"]["forward"]["515F"] and "-a" not in cut[0]   # 16S: no read-through cut
    assert body["tables"]["counts"].startswith("ASV_ID\tdomain\tphylum\tS1\tS2") and "training set" not in " ".join(body["versions"])
    assert amplicon.summary(body) == "1 ASVs, 14 reads kept"
    assert not [n for n in os.listdir(world.tmp) if n.startswith("spacebio-amplicon-")]        # the reads are deleted
    before = len(session.asked)
    world.go(task, session)
    assert len(session.asked) == before + 4                            # the training set is kept: only the reads again


def test_its_uses_the_first_reads_alone_when_the_second_are_too_poor(world):
    files = {f"S{i}_R1_raw.fastq.gz": fastq(20, "GCATCGATGAAGAACGCAGC") for i in (1, 2)} | \
            {f"S{i}_R2_raw.fastq.gz": fastq(20, "TCCTCCGCTTATTGATATGC", quality="#") for i in (1, 2)}
    task = make_task(files, target="ITS")
    body = world.go(task, Session(served(files, task)))
    assert body["method"]["primers"] == ["ITS3", "ITS4"] and body["method"]["mates"].startswith("R1 only (0% of pairs")
    assert body["method"]["trunc_len"] == [0, 0]
    cut = [c for c in world.calls if os.path.basename(c[0]) == "cutadapt"][0]
    assert cut[cut.index("-a") + 1] == amplicon.revcomp("TCCTCCGCTTATTGATATGC") and cut[cut.index("-A") + 1] == amplicon.revcomp("GCATCGATGAAGAACGCAGC")
    rows = [c[1] for c in world.calls if c[0] == "manifest"][0]
    assert [r["r2"] for r in rows] == ["", ""]                         # DADA2 gets the first reads only


def test_a_file_that_is_not_the_archives_stops_the_task(world):
    files = {"S1_R1_raw.fastq.gz": fastq(20), "S1_R2_raw.fastq.gz": fastq(20)}
    task = make_task(files)
    task["samples"][0]["files"][1]["md5"] = "0" * 32
    with pytest.raises(amplicon.AmpliconFailed, match="md5 differs"):
        world.go(task, Session(served(files, task)))
    task = make_task(files)
    task["samples"][0]["files"][0]["reads"] = 19
    with pytest.raises(amplicon.AmpliconFailed, match="20 reads, the archive says 19"):
        world.go(task, Session(served(files, task)))


def test_tasks_it_will_not_run_are_refused(world):
    files = {"S1_R1_raw.fastq.gz": fastq(20)}
    for over, why in (({"tools": {"dada2": "1.30.0", "DECIPHER": "3.6.0", "cutadapt": "5.2"}}, "runs dada2"), ({"workflow": "amplicon/9"}, "own workflow"),
                      ({"allowed_hosts": ["github.com", "drive.usercontent.google.com"]}, "allowed hosts"), ({"max_download_bytes": 10}, "over your")):
        with pytest.raises(amplicon.AmpliconRefused, match=why):
            amplicon.check(make_task(files, **over))
    with pytest.raises(amplicon.AmpliconRefused, match="over your"):
        amplicon.check(make_task({"S1_R1_raw.fastq.gz": fastq(2000)}), max_gb=0.000001)


def test_reads_are_counted_across_gzip_members_and_primers_found_after_spacers():
    lines = amplicon.Lines()
    data = fastq(3) + fastq(5)                                         # two gzip members, as some sequencers write
    for i in range(0, len(data), 10):
        lines.feed(data[i:i + 10])
    assert lines.reads == 8
    assert amplicon.find_primer(["ACGT" + P515 + "TACG"] * 10, amplicon.PRIMERS["16S"]["forward"])[0] == "515F"
    assert amplicon.find_primer(["TACGGAGGGTGCAAGCGTTAATCGG"] * 10, amplicon.PRIMERS["16S"]["forward"]) is None
    assert amplicon.revcomp("GTGYCAGCMGCCGCGGTAA") == "TTACCGCGGCKGCTGRCAC"
    assert amplicon.passing(["I" * 100] * 4, 2, ["I" * 50 + "#" * 50] * 3 + ["I" * 100], 2) == 0.25
    assert amplicon.trunc_length(["I" * 180 + "+" * 70] * 10) == 182


class FakeApi:
    def __init__(self, status="done", fail=None):
        self.sent, self.released, self.status, self.fail = [], [], status, fail

    def amplicon_result(self, lid, body):
        if self.fail:
            raise self.fail
        self.sent.append((lid, body))
        return {"status": self.status}

    def amplicon_release(self, lid):
        self.released.append(lid)


def make_runner(tmp_path, api):
    from spacebio_satellite.outbox import Outbox
    from spacebio_satellite.output import Output
    from spacebio_satellite.runner import RunOptions, Runner

    runner = Runner(api, Outbox(tmp_path / "o.sqlite3"), "https://example.org", Output(json_mode=False), sleep=lambda s: None)
    return runner, RunOptions(amplicon=True, data_dir=str(tmp_path), machine={"cpus": 4})


def test_the_runner_sends_the_tables_or_gives_the_task_back(tmp_path, monkeypatch, capsys):
    files = {"S1_R1_raw.fastq.gz": fastq(20)}
    task = make_task(files)
    body = {"tables": {"counts": "ASV_ID\tS1\nASV_1\t7\n", "tracking": "sample\tstarting_reads\tdada2_chimera_removed\tfinal_perc_reads_retained\nS1\t20\t7\t35\n"}, "seconds": 5.0}
    seen = {}

    def fake_run(t, **kw):
        seen.update(kw)
        return body
    monkeypatch.setattr(amplicon, "run", fake_run)
    api = FakeApi()
    runner, options = make_runner(tmp_path, api)
    runner._process(task, options)
    assert api.sent == [(3, body)] and runner.stats.amplicon_tables == 1 and seen["threads"] == 4 and seen["cache"].endswith("amplicon")
    assert "1 ASVs, 7 reads kept" in capsys.readouterr().out

    def broken(t, **kw):
        raise amplicon.AmpliconFailed("DADA2 failed: out of memory")
    monkeypatch.setattr(amplicon, "run", broken)
    api = FakeApi()
    runner, options = make_runner(tmp_path, api)
    runner._process(task, options)
    assert api.sent == [] and api.released == [3] and runner.stats.amplicon_tables == 0


def test_a_study_offered_again_after_a_refusal_turns_amplicon_off(tmp_path, monkeypatch):
    task = make_task({"S1_R1_raw.fastq.gz": fastq(20)})

    def refused(t, **kw):
        raise amplicon.AmpliconRefused("two samples (or two files) have the same name")
    monkeypatch.setattr(amplicon, "run", refused)
    api = FakeApi()
    runner, options = make_runner(tmp_path, api)
    runner._process(task, options)
    assert options.amplicon is True
    runner._process(task, options)                                     # the same study again: stop asking for amplicon work
    assert options.amplicon is False and api.released == [3, 3]
