"""chipseq/1: one run's reads downloaded and checked, the genome's index built once, fastp and bowtie2 run (faked here), the fragments' positions
read by the program's own script and sent."""
import base64
import gzip
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import types
import zlib

import pytest

from spacebio_satellite import chipseq, metagenome

from test_amplicon import Session, fastq
from test_metagenome import PLATFORM, fake_tools as fastp_only

pytestmark = pytest.mark.skipif(not chipseq.supported(), reason="the toolboxes have builds for macOS and Linux only")
numpy = pytest.importorskip("numpy")

GENOME = gzip.compress(b">1\n" + b"ACGT" * 250 + b"\n>2\n" + b"GGCC" * 100 + b"\n>Mt\nACGT\n", mtime=0)
CHROMOSOMES = [["1", 1000], ["2", 400]]
SCRIPT = os.path.join(os.path.dirname(chipseq.__file__), "workflows", "chipseq_tags.py")
spec = importlib.util.spec_from_file_location("chipseq_tags", SCRIPT)
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)


def single(name, flag, chrom, position, mapq=42, cigar="50M"):
    return f"{name}\t{flag}\t{chrom}\t{position}\t{mapq}\t{cigar}\t*\t0\t0\t*\t*\n"


def mates(name, chrom, start, length, mapq=(42, 42)):
    end = start + length - 50
    return (f"{name}\t99\t{chrom}\t{start}\t{mapq[0]}\t50M\t=\t{end}\t{length}\t*\t*\n"
            f"{name}\t147\t{chrom}\t{end}\t{mapq[1]}\t50M\t=\t{start}\t-{length}\t*\t*\n")


SINGLE = ("@SQ\tSN:1\tLN:1000\n" + single("a", 0, "1", 101) + single("b", 0, "1", 101) + single("c", 16, "1", 301) + single("d", 0, "1", 501, cigar="20M2D30M") + single("e", 0, "2", 11)
          + single("f", 0, "1", 700, mapq=3) + single("g", 0, "Mt", 1) + single("h", 0, "KI27", 5) + single("i", 16, "1", 351, cigar="30M1I19M") + single("j", 4, "*", 0, 0) + single("k", 256, "1", 9))
PAIRS = mates("a", "1", 101, 200) + mates("b", "1", 101, 200) + mates("c", "1", 101, 180) + mates("d", "2", 21, 150) + mates("e", "1", 401, 210, (42, 5))


def make_task(files, **over):
    task = {"id": 11, "kind": "chipseq/1", "workflow": "chipseq/1", "tools": {"bowtie2": "2.5.5", "fastp": "1.4.0"}, "accession": "OSD-9", "sample": "SRR1", "layout": "PAIRED" if len(files) == 2 else "SINGLE",
            "files": [{"name": n, "url": f"https://ftp.sra.ebi.ac.uk/{n}", "bytes": len(d), "md5": hashlib.md5(d).hexdigest(), "reads": 20} for n, d in files.items()],
            "toolbox": {"name": "chipseq-1", "lists": {PLATFORM: "a" * 64}, "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": "b" * 64}}},
            "database": "tiny-1", "genome": {"key": "tiny-1", "url": "https://ftp.ensembl.org/tiny.fa.gz", "sha256": hashlib.sha256(GENOME).hexdigest(), "bytes": len(GENOME),
                                             "chromosomes": CHROMOSOMES, "organelles": ["Mt"]},
            "settings": {"mapq": 30, "max_tags": 1000, "length_required": 25},
            "allowed_hosts": ["github.com", "ftp.sra.ebi.ac.uk", "ftp.ensembl.org", "conda.anaconda.org"], "max_download_bytes": 10**9}
    task.update(over)
    return task


def reads(paired=False):
    return {f"SRR1_{i}.fastq.gz": fastq(20) for i in (1, 2)} if paired else {"SRR1.fastq.gz": fastq(20)}


@pytest.fixture
def world(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    fastp = fastp_only(calls)

    def run(cmd, **kw):
        if os.path.basename(cmd[0]) != "bowtie2-build":
            return fastp(cmd, **kw)
        calls.append(cmd)
        assert open(cmd[-2]).read().startswith(">1\n")                      # the unpacked genome
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def go(task, session, sam=SINGLE, code=0, **kw):
        path = tmp_path / "alignments.sam"
        path.write_text(sam)

        def popen(cmd, **how):                                               # bowtie2 writes our alignments; the script that reads them is the real one
            calls.append(cmd)
            how.pop("env", None)
            if os.path.basename(cmd[0]) == "bowtie2":
                return subprocess.Popen([sys.executable, "-c", f"import sys; sys.stdout.write(open({str(path)!r}).read()); sys.stderr.write('no index' if {code} else ''); sys.exit({code})"], **how)
            return subprocess.Popen([sys.executable] + cmd[1:], **how)
        return chipseq.run(task, cache=str(tmp_path / "cache"), threads=4, session=session, workdir=str(tmp_path), ensure_toolbox=lambda box, **k: str(tmp_path / "env"),
                           subprocess_run=run, popen=popen, sleep=lambda s: None, **kw)
    return types.SimpleNamespace(calls=calls, go=go, tmp=tmp_path)


def served(files, task):
    return Session({**{f["url"]: files[f["name"]] for f in task["files"]}, task["genome"]["url"]: GENOME})


def unpack(raw):
    """What the core reads back: the header, then each chromosome's positions (and lengths)."""
    mark, header, body = raw.split(b"\n", 2)
    head = json.loads(header)
    counts = [c for row in head["chromosomes"] for c in row[2:]] if head["layout"] == "SINGLE" else [row[2] for row in head["chromosomes"]]
    total = sum(counts)
    numbers = numpy.frombuffer(body[:4 * total], numpy.uint8).reshape(4, total).T.copy().view("<u4").ravel()
    parts, at = [], 0
    for n in counts:
        parts.append(numpy.cumsum(numbers[at:at + n]).tolist())
        at += n
    spans = numpy.frombuffer(body[4 * total:], numpy.uint8).reshape(2, total).T.copy().view("<u2").ravel().tolist() if head["layout"] == "PAIRED" else None
    assert mark == b"SBT1"
    return head, parts, spans


def test_a_run_becomes_the_positions_of_its_fragments(world):
    files = reads()
    task = make_task(files)
    body = world.go(task, served(files, task))
    assert (body["workflow"], body["database"], body["tools"]) == ("chipseq/1", "tiny-1", {"bowtie2": "2.5.5", "fastp": "1.4.0"})
    raw = zlib.decompress(base64.b64decode(body["tags"]))
    assert hashlib.sha256(raw).hexdigest() == body["tags_sha256"]
    head, parts, _spans = unpack(raw)
    # plus strand: the leftmost base; minus strand: the rightmost (301 + 50 bases; 351 + 49, an insertion takes no place on the genome)
    assert parts == [[100, 500], [349, 398], [10], []] and head["read_length"] == 50
    assert body["alignment"] == {"mapped": 9, "organelle": 1, "other_sequences": 1, "low_mapq": 1, "usable": 6, "distinct": 5, "once": 4, "twice": 1, "kept": 5, "read_length": 50}
    assert chipseq.summary(body) == "9 mapped, 5 positions of reads that map once, 5 sent"
    aligner = [c for c in world.calls if os.path.basename(c[0]) == "bowtie2"][0]
    assert "--very-sensitive" in aligner and aligner[aligner.index("-p") + 1] == "4" and "-U" in aligner and "-X" not in aligner
    assert not [n for n in os.listdir(world.tmp) if n.startswith("spacebio-chipseq-")]             # the reads are gone


def test_a_paired_run_keeps_whole_fragments_and_drops_pairs_with_one_unsure_mate(world):
    files = reads(paired=True)
    task = make_task(files)
    body = world.go(task, served(files, task), sam=PAIRS)
    head, parts, spans = unpack(zlib.decompress(base64.b64decode(body["tags"])))
    assert head["layout"] == "PAIRED" and parts == [[100, 100], [20]] and spans == [180, 200, 150]
    assert (body["alignment"]["mapped"], body["alignment"]["low_mapq"], body["alignment"]["distinct"], body["alignment"]["twice"]) == (5, 1, 3, 1)
    aligner = [c for c in world.calls if os.path.basename(c[0]) == "bowtie2"][0]
    assert aligner[aligner.index("-X") + 1] == "1000" and {"--no-mixed", "--no-discordant", "--dovetail"} <= set(aligner)


def test_the_index_is_built_once_and_the_genome_leaves_the_disk(world):
    files = reads()
    task = make_task(files)
    first, second = served(files, task), served(files, task)
    one, two = world.go(task, first), world.go(task, second)
    assert one["tags_sha256"] == two["tags_sha256"]
    assert task["genome"]["url"] in first.asked and task["genome"]["url"] not in second.asked
    assert len([c for c in world.calls if os.path.basename(c[0]) == "bowtie2-build"]) == 1
    assert not [n for _d, _s, names in os.walk(world.tmp / "cache") for n in names if n.startswith("genome.fa")]


def test_another_genome_than_the_one_named_is_not_used(world):
    files = reads()
    task = make_task(files)
    task["genome"]["sha256"] = "f" * 64
    with pytest.raises(metagenome.MetagenomeSetupFailed):
        world.go(task, served(files, task))
    assert not [c for c in world.calls if os.path.basename(c[0]) == "bowtie2-build"]


def test_a_failing_bowtie2_and_a_run_without_usable_reads_are_reported(world):
    files = reads()
    task = make_task(files)
    with pytest.raises(metagenome.MetagenomeFailed, match="bowtie2 failed: no index"):
        world.go(task, served(files, task), code=1)
    with pytest.raises(metagenome.MetagenomeFailed, match="no read maps once"):
        world.go(task, served(files, task), sam=single("a", 0, "Mt", 5))
    assert not [n for n in os.listdir(world.tmp) if n.startswith("spacebio-chipseq-")]


def test_too_many_positions_are_thinned_the_same_way_everywhere(tmp_path):
    sam = "".join(single(f"r{i}", 0, "1", 1 + i) for i in range(900)).encode()
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"layout": "SINGLE", "mapq": 30, "max_tags": 300, "chromosomes": CHROMOSOMES, "organelles": []}))
    out = []
    for order in (sam, b"".join(reversed(sam.splitlines(keepends=True)))):
        script.main(str(config), str(tmp_path / "tags"), str(tmp_path / "stats"), io.BytesIO(order))
        out.append((tmp_path / "tags").read_bytes())
    assert out[0] == out[1]
    kept = unpack(out[0])[1][0]
    assert len(kept) == 300 and sum(p < 450 for p in kept) in range(115, 186)                       # from all along the chromosome
    assert json.loads((tmp_path / "stats").read_text())["distinct"] == 900


def test_a_task_this_program_would_not_run_is_refused():
    base = make_task(reads())
    genome = base["genome"]
    cases = [dict(workflow="chipseq/3"), dict(settings={"mapq": 30, "max_tags": 1000, "length_required": 25, "preset": "sensitive"}),
             dict(workflow="chipseq/2", settings={"mapq": 30, "max_tags": 1000, "length_required": 25, "preset": "fast"}),
             dict(files=[{**base["files"][0], "format": "sra"}]), dict(tools={"bowtie2": "2.4.0", "fastp": "1.4.0"}), dict(allowed_hosts=["github.com"]), dict(toolbox=None), dict(max_download_bytes=10), dict(layout="PAIRED"),
             dict(genome={**genome, "key": "../x"}), dict(genome={**genome, "sha256": ""}), dict(genome={**genome, "chromosomes": []}), dict(settings={"mapq": 30, "max_tags": 10**9, "length_required": 25})]
    for change in cases:
        with pytest.raises(metagenome.MetagenomeRefused):
            chipseq.check({**base, **change})
    assert chipseq.check(base)[0] == base["files"]



def sra_task(paired=True):
    data = b"SRA-FILE"
    task = make_task(reads(paired), workflow="chipseq/2", kind="chipseq/2", settings={"mapq": 30, "max_tags": 1000, "length_required": 25, "preset": "sensitive"},
                     allowed_hosts=["github.com", "sra-pub-run-odp.s3.amazonaws.com", "ftp.ensembl.org", "conda.anaconda.org"])
    task["files"] = [{"name": "SRR1.sra", "url": "https://sra-pub-run-odp.s3.amazonaws.com/sra/SRR1/SRR1", "bytes": len(data), "md5": hashlib.md5(data).hexdigest(),
                      "format": "sra", "source": "ncbi", "reads": 40 if paired else 20}]
    task["layout"] = "PAIRED" if paired else "SINGLE"
    return task, data


def run_sra(tmp_path, task, served_bytes, calls, unequal=False):
    """chipseq.run with fasterq-dump writing the mates (plain FASTQ, and reads without a mate), fastp as in the other tests, bowtie2 our pairs."""
    fastp = fastp_only(calls)
    plain = lambda n: gzip.decompress(fastq(n))

    def run(cmd, **kw):
        name = os.path.basename(cmd[0])
        if name == "bowtie2-build":
            calls.append(cmd)
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        if name == "fasterq-dump":
            calls.append(cmd)
            out = cmd[cmd.index("--outdir") + 1]
            os.makedirs(out, exist_ok=True)
            assert open(cmd[-1], "rb").read() == served_bytes
            open(os.path.join(out, "run_1.fastq"), "wb").write(plain(20))
            open(os.path.join(out, "run_2.fastq"), "wb").write(plain(19 if unequal else 20))
            open(os.path.join(out, "run.fastq"), "wb").write(plain(3))
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        for flag in ("--in1", "--in2"):                                   # the fake fastp reads gzip
            path = cmd[cmd.index(flag) + 1]
            data = open(path, "rb").read()
            if data[:2] != b"\x1f\x8b":
                open(path, "wb").write(gzip.compress(data))
        return fastp(cmd, **kw)

    sam = tmp_path / "alignments.sam"
    sam.write_text(PAIRS)

    def popen(cmd, **how):
        calls.append(cmd)
        how.pop("env", None)
        if os.path.basename(cmd[0]) == "bowtie2":
            return subprocess.Popen([sys.executable, "-c", f"import sys; sys.stdout.write(open({str(sam)!r}).read())"], **how)
        return subprocess.Popen([sys.executable] + cmd[1:], **how)
    session = Session({task["files"][0]["url"]: served_bytes, task["genome"]["url"]: GENOME})
    return chipseq.run(task, cache=str(tmp_path / "cache"), threads=4, session=session, workdir=str(tmp_path), ensure_toolbox=lambda box, **k: str(tmp_path / "env"),
                       subprocess_run=run, popen=popen, sleep=lambda s: None)


def test_a_run_from_ncbi_is_its_sra_file_turned_into_fastq(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    task, data = sra_task()
    assert chipseq.check(task)[2]["preset"] == "sensitive"
    calls = []
    body = run_sra(tmp_path, task, data, calls)
    assert body["workflow"] == "chipseq/2"
    assert body["files"] == [{"name": "SRR1.sra", "md5": hashlib.md5(data).hexdigest(), "bytes": len(data), "reads": 40}]     # both mates, not the unmated reads
    dump = [c for c in calls if os.path.basename(c[0]) == "fasterq-dump"][0]
    assert "--split-3" in dump and dump[-1].endswith("run.sra")
    aligner = [c for c in calls if os.path.basename(c[0]) == "bowtie2"][0]
    assert "--sensitive" in aligner and "--very-sensitive" not in aligner and "-1" in aligner
    assert not [n for n in os.listdir(tmp_path) if n.startswith("spacebio-chipseq-")]


def test_an_sra_file_that_is_not_the_archives_or_mates_that_differ_are_not_used(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    task, data = sra_task()
    calls = []
    with pytest.raises(metagenome.MetagenomeFailed):
        run_sra(tmp_path, task, b"OTHER-FILE", calls)
    assert not [c for c in calls if os.path.basename(c[0]) in ("fasterq-dump", "bowtie2")]
    with pytest.raises(metagenome.MetagenomeFailed, match="different numbers"):
        run_sra(tmp_path, task, data, [], unequal=True)
