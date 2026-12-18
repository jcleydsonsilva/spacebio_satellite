"""quant/1: reads streamed into the toolbox's Snakemake workflow (a fake ``snakemake`` here: it reads the pipes and writes Salmon's files)."""
import gzip
import hashlib
import json
import os
import sys

import pytest

from spacebio_satellite.errors import HostNotAllowed
from spacebio_satellite import quant, toolbox

pytestmark = pytest.mark.skipif(not quant.supported(), reason="the toolboxes have builds for macOS and Linux only")

FAKE_SNAKEMAKE = f"""#!{sys.executable}
import gzip, json, os, sys
args = sys.argv[1:]
config = json.load(open(args[args.index("--configfile") + 1]))
assert os.path.basename(args[args.index("--snakefile") + 1]) == "quant.smk"
if os.environ.get("FAKE_DIE_FIRST"):
    print("ERROR: fastp could not start")
    sys.exit(1)
os.makedirs(os.path.join(config["ref_dir"], "index"), exist_ok=True)
open(os.path.join(config["ref_dir"], "index.done"), "w").close()
if config.get("sra"):
    data = open(config["sra"], "rb").read()
    reads, files = data.count(b"@r"), 1
else:
    files = config["reads"]
    lines = 0
    for path in files:
        with open(path, "rb") as fh:
            lines += gzip.decompress(fh.read()).count(b"\\n")
    reads = lines // 4 // len(files)
out = os.path.join(config["out"], "salmon")
os.makedirs(os.path.join(out, "aux_info"))
with open(os.path.join(out, "quant.genes.sf"), "w") as fh:
    fh.write("Name\\tLength\\tEffectiveLength\\tTPM\\tNumReads\\nENSG1.4\\t100\\t80\\t1.0\\t%d.000\\nENSG2.1\\t90\\t70\\t0.0\\t0.500\\n" % (reads - 1))
json.dump({{"num_processed": reads, "num_mapped": reads - 1, "percent_mapped": 90.0, "library_types": ["ISR"]}}, open(os.path.join(out, "aux_info", "meta_info.json"), "w"))
json.dump({{"expected_format": "ISR", "compatible_fragment_ratio": 0.95}}, open(os.path.join(out, "lib_format_counts.json"), "w"))
if config.get("trim"):
    mates = 1 if config.get("sra") else len(files)
    json.dump({{"summary": {{"before_filtering": {{"total_reads": reads * mates, "total_bases": reads * mates * 4, "q30_rate": 0.9, "read1_mean_length": 4}},
                           "after_filtering": {{"total_reads": reads * mates, "total_bases": reads * mates * 4, "q30_rate": 0.95, "gc_content": 0.5, "read1_mean_length": 4}}}},
               "filtering_result": {{"passed_filter_reads": reads * mates, "low_quality_reads": 0, "too_many_N_reads": 0, "too_short_reads": 0}},
               "adapter_cutting": {{"adapter_trimmed_reads": 3, "adapter_trimmed_bases": 9}}, "duplication": {{"rate": 0.1}}, "insert_size": {{"peak": 150}}}},
              open(os.path.join(config["out"], "fastp.json"), "w"))
    open(os.path.join(config["out"], "fastp.html"), "w").write("<html>fastp report</html>")
if os.environ.get("FAKE_FAIL"):
    sys.exit(1)
"""

TRANSCRIPTS = gzip.compress(b">ENST1.2 cdna chromosome:x gene:ENSG1.4\nACGT\n", mtime=0)
PLATFORM = toolbox.platform_key()


def fastq(n):
    return gzip.compress(b"".join(b"@r%d\nACGT\n+\nIIII\n" % i for i in range(n)), mtime=0)


class Response:
    def __init__(self, data, status=200):
        self.data, self.status_code, self.is_redirect, self.headers = data, status, False, {}

    def iter_content(self, size):
        for i in range(0, len(self.data), 7):
            yield self.data[i:i + 7]

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Session:
    def __init__(self, files):
        self.files, self.asked = files, []

    def get(self, url, **kw):
        self.asked.append(url)
        return Response(self.files[url]) if url in self.files else Response(b"", 404)


def make_task(r1, r2, layout="PAIRED", md5s=None, sra=None):
    files = [{"url": "https://ftp.sra.ebi.ac.uk/SRR1_1.fastq.gz", "bytes": len(r1), "md5": hashlib.md5(r1).hexdigest()}]
    if layout == "PAIRED":
        files.append({"url": "https://ftp.sra.ebi.ac.uk/SRR1_2.fastq.gz", "bytes": len(r2), "md5": hashlib.md5(r2).hexdigest()})
    if sra is not None:
        files = [{"url": "https://sra-pub-run-odp.s3.amazonaws.com/sra/SRR1/SRR1", "bytes": len(sra), "md5": hashlib.md5(sra).hexdigest(), "format": "sra"}]
    for f, m in zip(files, md5s or []):
        f["md5"] = m
    return {"id": 7, "kind": "quant/1", "workflow": "quant/1", "engine": {"name": "salmon", "version": "2.13.0", "args": ["--libType", "A"]},
            "toolbox": {"name": "rnaseq-1", "lists": {PLATFORM: "a" * 64}, "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": "b" * 64}}},
            "reference": {"key": "human-ens113", "transcripts": [{"url": "https://ftp.ensembl.org/t.fa.gz", "sha256": hashlib.sha256(TRANSCRIPTS).hexdigest()}]},
            "run": {"accession": "SRR1", "layout": layout, "read_count": 50, "files": files},
            "allowed_hosts": ["github.com", "ftp.ensembl.org", "ftp.sra.ebi.ac.uk", "sra-pub-run-odp.s3.amazonaws.com", "conda.anaconda.org"],
            "max_download_bytes": 10**9}


@pytest.fixture
def world(tmp_path):
    env = tmp_path / "env"
    (env / "bin").mkdir(parents=True)
    exe = env / "bin" / "snakemake"
    exe.write_text(FAKE_SNAKEMAKE)
    exe.chmod(0o755)
    r1, r2, sra = fastq(50), fastq(50), b"".join(b"@r%d\n" % i for i in range(50))
    session = Session({"https://ftp.ensembl.org/t.fa.gz": TRANSCRIPTS, "https://ftp.sra.ebi.ac.uk/SRR1_1.fastq.gz": r1,
                       "https://ftp.sra.ebi.ac.uk/SRR1_2.fastq.gz": r2, "https://sra-pub-run-odp.s3.amazonaws.com/sra/SRR1/SRR1": sra})
    asked = []

    def ensure_toolbox(box, **kw):
        asked.append(box["name"])
        return str(env)

    return {"r1": r1, "r2": r2, "sra": sra, "session": session, "cache": str(tmp_path / "cache"), "work": str(tmp_path), "ensure": ensure_toolbox, "asked": asked}


def go(world, task):
    return quant.run(task, cache=world["cache"], threads=2, session=world["session"], workdir=world["work"], ensure_toolbox=world["ensure"])


def test_a_run_is_streamed_through_the_workflow_and_its_counts_sent(world):
    task = make_task(world["r1"], world["r2"])
    body = go(world, task)
    assert world["asked"] == ["rnaseq-1"]
    assert body["engine"] == {"name": "salmon", "version": "2.13.0"} and body["reference"] == "human-ens113"
    assert body["md5"] == [f["md5"] for f in task["run"]["files"]]
    assert (body["genes"], body["num_reads"]) == (["ENSG1.4", "ENSG2.1"], [49.0, 0.5])
    assert body["meta"]["num_processed"] == 50 and body["meta"]["expected_format"] == "ISR"
    assert not [n for n in os.listdir(world["work"]) if n.startswith("spacebio-quant-")]           # nothing of the reads is left behind
    asked = len(world["session"].asked)
    go(world, task)
    assert len(world["session"].asked) == asked + 2                    # the reference is kept: only the reads again


def test_quant2_trims_with_fastp_and_keeps_the_report_here(world):
    task = make_task(world["r1"], world["r2"])
    task.update(workflow="quant/2", trim={"name": "fastp", "version": "1.4.0"})
    body = go(world, task)
    assert (body["workflow"], body["trim"]) == ("quant/2", {"name": "fastp", "version": "1.4.0"})
    trim = body["meta"]["trim"]
    assert (trim["reads_in"], trim["reads_out"], trim["q30_out"], trim["adapter_trimmed_reads"], trim["insert_size_peak"]) == (50, 50, 0.95, 3, 150)   # pairs, not mates
    report = os.path.join(world["cache"], "reports", "SRR1.fastp.html")
    assert open(report).read() == "<html>fastp report</html>"                    # kept on this computer, never sent
    assert "html" not in json.dumps(body)
    single = make_task(world["r1"], None, layout="SINGLE")
    single.update(workflow="quant/2", trim={"name": "fastp", "version": "1.4.0"})
    assert "insert_size_peak" not in go(world, single)["meta"]["trim"]


def test_quant1_sends_no_trimming(world):
    body = go(world, make_task(world["r1"], world["r2"]))
    assert body["workflow"] == "quant/1" and "trim" not in body and "trim" not in body["meta"]


def test_single_end_runs(world):
    assert go(world, make_task(world["r1"], None, layout="SINGLE"))["meta"]["num_processed"] == 50


def test_a_run_only_in_the_sra_is_checked_then_converted(world):
    task = make_task(world["r1"], None, layout="SINGLE", sra=world["sra"])
    body = go(world, task)
    assert body["md5"] == [hashlib.md5(world["sra"]).hexdigest()] and body["meta"]["num_processed"] == 50
    bad = make_task(world["r1"], None, layout="SINGLE", sra=world["sra"], md5s=["0" * 32])
    with pytest.raises(quant.QuantFailed, match="not the archive's"):
        go(world, bad)


def test_reads_that_are_not_the_archives_are_never_sent(world):
    with pytest.raises(quant.QuantFailed, match="md5 differs"):
        go(world, make_task(world["r1"], world["r2"], md5s=["0" * 32]))


def test_a_failed_workflow_sends_nothing(world, monkeypatch):
    monkeypatch.setenv("FAKE_FAIL", "1")
    with pytest.raises(quant.QuantFailed, match="workflow failed"):
        go(world, make_task(world["r1"], world["r2"]))


def test_a_workflow_that_dies_before_reading_says_why(world, monkeypatch):
    monkeypatch.setenv("FAKE_DIE_FIRST", "1")
    with pytest.raises(quant.QuantFailed, match="stopped reading.*fastp could not start"):
        go(world, make_task(world["r1"], world["r2"]))


def test_a_source_that_fails_midway_stops_the_run(world):
    del world["session"].files["https://ftp.sra.ebi.ac.uk/SRR1_2.fastq.gz"]
    with pytest.raises(quant.QuantFailed):
        go(world, make_task(world["r1"], world["r2"]))


def test_a_source_that_fails_at_once_is_replaced_by_its_mirror(world):
    mirror = "https://osdr.nasa.gov/geode-py/ws/studies/OSD-7/download?file=R2"
    world["session"].files[mirror] = world["session"].files.pop("https://ftp.sra.ebi.ac.uk/SRR1_2.fastq.gz")
    task = make_task(world["r1"], world["r2"])
    task["run"]["files"][1]["mirrors"] = [mirror]
    with pytest.raises(HostNotAllowed):                               # a mirror on a host the task did not allow is refused
        go(world, task)
    task["allowed_hosts"].append("osdr.nasa.gov")
    assert go(world, task)["meta"]["num_processed"] == 50


def test_tasks_this_program_refuses(world):
    task = make_task(world["r1"], world["r2"])
    with pytest.raises(quant.QuantRefused, match="over your"):
        quant.check(task, max_gb=0.0000001)
    for change, message in ((lambda t: t["engine"].update(version="1.10.0"), "runs salmon 2.13.0"),
                            (lambda t: t.update(workflow="other.smk"), "its own workflows"),
                            (lambda t: t.update(workflow="quant/2", trim={"name": "fastp", "version": "0.23.4"}), "trims with fastp 1.4.0"),
                            (lambda t: t.update(workflow="quant/2"), "trims with fastp"),
                            (lambda t: t.update(toolbox=None), "no toolbox"),
                            (lambda t: t["run"].update(layout="SINGLE"), "one file"),
                            (lambda t: t["run"]["files"][0].update(md5=""), "without md5")):
        other = json.loads(json.dumps(task))
        change(other)
        with pytest.raises(quant.QuantRefused, match=message):
            quant.check(other)
    other = json.loads(json.dumps(task))
    other["allowed_hosts"] = ["github.com", "ftp.ensembl.org"]
    with pytest.raises(Exception, match="allowed hosts"):
        quant.check(other)


def test_the_workflow_ships_with_the_program():
    with open(quant.workflow_path()) as fh:
        text = fh.read()
    assert "rule quant:" in text and "fasterq-dump" in text and "salmon index" in text
