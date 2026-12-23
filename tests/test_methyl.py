"""methyl/1: one bisulfite sequencing run trimmed, aligned and extracted (the tools are faked here), its CpGs packed by the program's own script and sent."""
import base64
import gzip
import hashlib
import json
import os
import subprocess
import sys
import types
import zlib

import pytest

from spacebio_satellite import methyl, metagenome

from test_amplicon import Session, fastq
from test_metagenome import PLATFORM

pytestmark = pytest.mark.skipif(not methyl.supported(), reason="the toolboxes have builds for macOS and Linux only")
numpy = pytest.importorskip("numpy")

GENOME = gzip.compress(b">1\n" + b"ACGT" * 250 + b"\n>2\n" + b"GGCC" * 100 + b"\n", mtime=0)
COV = "2\t30\t30\t100\t2\t0\n1\t18\t18\t50\t1\t1\n1\t2\t2\t0\t0\t70000\nMT\t5\t5\t100\t1\t0\n"
REPORT = """Sequence{s} analysed in total:\t18
Number of {p}alignments with a unique best hit{f}:\t{n}
Mapping efficiency:\t66.7%
Total methylated C's in CpG context:\t30
Total methylated C's in CHH context:\t4
{u} in CHH context:\t396
"""


def make_task(files, library="wgbs", **over):
    paired = len(files) == 2
    task = {"id": 12, "kind": "methyl/1", "workflow": "methyl/1", "tools": dict(methyl.TOOLS), "accession": "OSD-9", "sample": "SRR1", "layout": "PAIRED" if paired else "SINGLE",
            "files": [{"name": n, "url": f"https://ftp.sra.ebi.ac.uk/{n}", "bytes": len(d), "md5": hashlib.md5(d).hexdigest(), "reads": 20} for n, d in files.items()],
            "toolbox": {"name": "methyl-1", "lists": {PLATFORM: "a" * 64}, "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": "b" * 64}}},
            "database": "tiny-1", "genome": {"key": "tiny-1", "url": "https://ftp.ensembl.org/tiny.fa.gz", "sha256": hashlib.sha256(GENOME).hexdigest(), "bytes": len(GENOME), "chromosomes": [["1", 1000], ["2", 400]]},
            "settings": {"library": library, "strands": "directional", "max_sites": 100}, "allowed_hosts": ["github.com", "ftp.sra.ebi.ac.uk", "ftp.ensembl.org"], "max_download_bytes": 10**9}
    task.update(over)
    return task


def reads(paired=False):
    return {f"SRR1_{i}.fastq.gz": fastq(20) for i in (1, 2)} if paired else {"SRR1.fastq.gz": fastq(20)}


@pytest.fixture
def world(tmp_path):
    calls = []

    def go(task, files, unique=12, code=0, **kw):
        def run(cmd, **how):
            name, args = os.path.basename(cmd[0]), cmd[1:]
            calls.append([name, *args])
            after = lambda flag: args[args.index(flag) + 1]                                    # noqa: E731
            out = ""
            if name == "bismark_genome_preparation":
                assert open(os.path.join(args[-1], "genome.fa")).read().startswith(">1\n")
                return types.SimpleNamespace(returncode=code, stdout="", stderr="no room")
            if name == "trim_galore":
                for n in ("run_val_1.fq.gz", "run_val_2.fq.gz") if "--paired" in args else ("run_trimmed.fq.gz",):
                    open(os.path.join(after("--output_dir"), n), "w").close()
            elif name == "bismark":
                os.makedirs(after("-o"))
                pair = "-1" in args
                stem = os.path.join(after("-o"), "run_bismark_bt2" + ("_pe" if pair else ""))
                open(stem + ".bam", "w").close()
                with open(stem + ("_PE_report.txt" if pair else "_SE_report.txt"), "w") as fh:
                    fh.write(REPORT.format(s=" pairs" if pair else "s", p="paired-end " if pair else "", f="" if pair else " from the different alignments", n=unique, u="Total unmethylated C's" if pair else "Total C to T conversions"))
            elif name == "deduplicate_bismark":
                open(args[-1].replace(".bam", ".deduplicated.bam"), "w").close()
                out = "Total number duplicated alignments removed:\t3 (25.00%)\n"
            elif name == "bismark_methylation_extractor":
                os.makedirs(after("-o"))
                with gzip.open(os.path.join(after("-o"), "run.bismark.cov.gz"), "wt") as fh:
                    fh.write(COV)
            elif name == "python":
                return subprocess.run([sys.executable, *args], capture_output=True, text=True)                 # the script is the real one
            return types.SimpleNamespace(returncode=0, stdout=out, stderr="")
        session = Session({**{f["url"]: files[f["name"]] for f in task["files"]}, task["genome"]["url"]: GENOME})
        return methyl.run(task, cache=str(tmp_path / "cache"), threads=8, session=session, workdir=str(tmp_path), ensure_toolbox=lambda box, **k: str(tmp_path / "env"), subprocess_run=run, sleep=lambda s: None, **kw)
    return types.SimpleNamespace(calls=calls, go=go, tmp=tmp_path)


def unpack(body):
    raw = zlib.decompress(base64.b64decode(body["sites"]))
    assert hashlib.sha256(raw).hexdigest() == body["sites_sha256"]
    mark, header, rest = raw.split(b"\n", 2)
    rows = json.loads(header)["chromosomes"]
    n = sum(r[2] for r in rows)
    number = lambda part, width: numpy.frombuffer(part, numpy.uint8).reshape(width, n).T.copy().view(f"<u{width}").ravel().tolist()             # noqa: E731
    assert mark == b"SBM1"
    return rows, number(rest[:4 * n], 4), number(rest[4 * n:6 * n], 2), number(rest[6 * n:], 2)


def named(world, name):
    return [c for c in world.calls if c[0] == name]


def test_a_whole_genome_run_becomes_the_counts_of_its_cpgs(world):
    files = reads()
    body = world.go(make_task(files), files)
    # sorted, as differences, the mitochondrion left out and what does not fit 16 bits held at the most
    assert unpack(body) == ([["1", 1000, 2], ["2", 400, 1]], [2, 16, 30], [0, 1, 2], [65535, 1, 0])
    assert body["alignment"] == {"analysed": 18, "unique": 12, "duplicates": 3, "chh_methylated": 4, "chh_unmethylated": 396, "sites": 3, "methylated": 3, "unmethylated": 65536}
    assert body["fastp"] == {"reads_in": 20, "reads_out": 18} and methyl.summary(body) == "12 of 18 reads with one best place, 3 positions of CpGs counted"
    assert "--rrbs" not in named(world, "trim_galore")[0] and "--single" in named(world, "deduplicate_bismark")[0]
    assert named(world, "bismark_methylation_extractor")[0][-1].endswith(".deduplicated.bam")
    assert not [n for n in os.listdir(world.tmp) if n.startswith("spacebio-methyl-")]


def test_a_paired_rrbs_run_keeps_its_duplicates(world):
    files = reads(paired=True)
    body = world.go(make_task(files, "rrbs", settings={"library": "rrbs", "strands": "non_directional", "max_sites": 100}), files)
    assert body["fastp"] == {"reads_in": 40, "reads_out": 36} and body["alignment"]["duplicates"] == 0 and not named(world, "deduplicate_bismark")
    assert {"--rrbs", "--paired", "--non_directional"} <= set(named(world, "trim_galore")[0]) and {"--non_directional", "-1", "-2"} <= set(named(world, "bismark")[0])
    assert {"--paired-end", "--no_overlap"} <= set(named(world, "bismark_methylation_extractor")[0])


def test_the_genome_is_prepared_once_and_again_when_it_failed(world):
    files = reads()
    with pytest.raises(metagenome.MetagenomeSetupFailed, match="no room"):
        world.go(make_task(files), files, code=1)
    world.go(make_task(files), files)
    world.go(make_task(files), files)
    assert len(named(world, "bismark_genome_preparation")) == 2


def test_a_run_that_does_not_align_and_too_many_positions_fail(world):
    files = reads()
    with pytest.raises(metagenome.MetagenomeFailed, match="no read of this run"):
        world.go(make_task(files), files, unique=0)
    with pytest.raises(metagenome.MetagenomeFailed, match="more than the task takes"):
        world.go(make_task(files, settings={"library": "wgbs", "strands": "directional", "max_sites": 2}), files)


@pytest.mark.parametrize("change", [{"workflow": "methyl/2"}, {"tools": {"bismark": "0.24.0"}}, {"settings": {"library": "wgbs", "strands": "--genome /", "max_sites": 5}},
                                    {"settings": {"library": "other", "strands": "directional", "max_sites": 5}}, {"settings": {"library": "wgbs", "strands": "pbat", "max_sites": 10**9}},
                                    {"genome": {"key": "../x", "url": "https://ftp.ensembl.org/x", "sha256": "a" * 64}}, {"layout": "PAIRED"}, {"allowed_hosts": ["github.com"]}, {"max_download_bytes": 5}])
def test_tasks_this_program_does_not_run_are_refused(change):
    with pytest.raises(metagenome.MetagenomeRefused):
        methyl.check(make_task(reads(), **change))
