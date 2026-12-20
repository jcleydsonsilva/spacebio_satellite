"""isolate/1: one assembled genome downloaded and measured, Bakta's and AMRFinderPlus's databases set up once, both tools run (faked here), the numbers sent."""
import gzip
import hashlib
import io
import os
import tarfile
import types

import pytest

from spacebio_satellite import isolate, metagenome

from test_amplicon import Session
from test_metagenome import PLATFORM

pytestmark = pytest.mark.skipif(not isolate.supported(), reason="Bakta has builds for macOS and Linux on x86 only")

KEY = "bakta-db-light-6.0+amrfinderplus-2026-10-29.1"
FASTA = b">contig_one first\nGGGGCCCCAT\nATATNN\n>contig_two\nACGTACGTAC\n>contig_three\nAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n"     # 3 contigs, 16 + 10 + 28 = 54 bases
GZ = gzip.compress(FASTA)
AMR_FILES = {"AMR.LIB": b"library", "AMRProt.fa": b"proteins", "version.txt": b"2026-10-29.1\n"}
SUMMARY = ("Sequence(s):\nLength: 54\nCount: 3\n\nAnnotation:\ntRNAs: 2\ntmRNAs: 0\nrRNAs: 1\nncRNAs: 3\nncRNA regions: 4\nCRISPR arrays: 0\nCDSs: 5\n"
           "pseudogenes: 0\nhypotheticals: 2\nsORFs: 1\ngaps: 0\noriCs: 0\noriVs: 0\noriTs: 0\n")
AMR_TABLE = ("Protein id\tContig id\tStart\tStop\tStrand\tElement symbol\tElement name\tScope\tType\tSubtype\tClass\tSubclass\tMethod\tTarget length\tReference sequence length\t"
             "% Coverage of reference\t% Identity to reference\n"
             "NA\tcontig_one\t3\t12\t-\tblaACT\tACT family beta-lactamase\tcore\tAMR\tAMR\tBETA-LACTAM\tBETA-LACTAM\tBLASTX\t10\t10\t100.00\t99.50\n")


def bakta_tar(members=None):
    out = io.BytesIO()
    members = members or {"db-light/bakta.db": b"database", "db-light/version.json": b"{}", "db-light/amrfinderplus-db/2024-12-18.1/AMR.LIB": b"too old"}
    with tarfile.open(fileobj=out, mode="w|xz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


TAR = bakta_tar()


def make_task(group="bacteria", data=GZ, **over):
    amr_url = "https://ftp.ncbi.nlm.nih.gov/pathogen/Antimicrobial_resistance/AMRFinderPlus/database/4.2/2026-10-29.1/"
    task = {"id": 5, "kind": "isolate/1", "workflow": "isolate/1", "group": group, "accession": "OSD-9", "sample": "JC-01",
            "tools": dict(isolate.TOOLS) if group == "bacteria" else {},
            "toolbox": {"name": "isolate-1", "lists": {PLATFORM: "a" * 64}, "micromamba": {PLATFORM: {"url": "https://github.com/micromamba", "sha256": "b" * 64}}} if group == "bacteria" else None,
            "database": {"key": KEY, "bakta": {"url": "https://zenodo.org/records/1/files/db-light.tar.xz", "md5": hashlib.md5(TAR).hexdigest(), "bytes": len(TAR)},
                         "amrfinder": {"version": "2026-10-29.1", "url": amr_url,
                                       "files": {n: {"sha256": hashlib.sha256(d).hexdigest(), "bytes": len(d)} for n, d in AMR_FILES.items()}}} if group == "bacteria" else None,
            "files": [{"name": "GLDS-9_wgs_JC-01.fasta.gz", "url": "https://genelab-repo-prod.s3.amazonaws.com/JC-01.fasta.gz", "bytes": len(data), "md5": "", "reads": 0}],
            "settings": {"amrfinder_plus": True}, "allowed_hosts": ["github.com", "genelab-repo-prod.s3.amazonaws.com", "zenodo.org", "ftp.ncbi.nlm.nih.gov", "conda.anaconda.org"],
            "max_download_bytes": 150 * 10**6}
    task.update(over)
    return task


def served(task, data=GZ, tar=TAR, amr=AMR_FILES):
    out = {task["files"][0]["url"]: data}
    if task["database"]:
        out[task["database"]["bakta"]["url"]] = tar
        out.update({task["database"]["amrfinder"]["url"] + n: d for n, d in amr.items()})
    return out


def fake_tools(calls):
    def run(cmd, **kw):
        calls.append(cmd)
        tool = os.path.basename(cmd[0])
        if tool == "bakta":
            out = cmd[cmd.index("--output") + 1]
            os.makedirs(out)
            open(os.path.join(out, "genome.txt"), "w").write(SUMMARY)
        elif tool == "amrfinder":
            open(cmd[cmd.index("-o") + 1], "w").write(AMR_TABLE)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


@pytest.fixture
def world(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "env").mkdir()

    def go(task, session, **kw):
        kw.setdefault("ensure_toolbox", lambda box, **k: str(tmp_path / "env"))
        return isolate.run(task, cache=str(tmp_path / "cache"), threads=4, session=session, workdir=str(tmp_path), subprocess_run=fake_tools(calls), sleep=lambda s: None, **kw)
    return types.SimpleNamespace(calls=calls, go=go, tmp=tmp_path)


def test_the_statistics_of_a_fasta_are_counted_as_a_genome_browser_would(tmp_path):
    for name, data in (("a.fasta", FASTA), ("a.fasta.gz", GZ)):
        path = tmp_path / name
        path.write_bytes(data)
        assert isolate.statistics(str(path)) == {"contigs": 3, "bases": 54, "largest": 28, "n50": 28, "l50": 1, "n_bases": 2, "gc": 25.0}
    empty = tmp_path / "e.fasta"
    empty.write_text("")
    with pytest.raises(metagenome.MetagenomeFailed, match="no sequence"):
        isolate.statistics(str(empty))


def test_a_bacterial_genome_is_downloaded_measured_annotated_and_screened(world):
    task = make_task()
    session = Session(served(task))
    body = world.go(task, session)
    assert (body["workflow"], body["group"], body["database"], body["tools"]) == ("isolate/1", "bacteria", KEY, {"bakta": "1.12.2", "amrfinderplus": "4.2.22"})
    assert body["files"] == [{"name": "GLDS-9_wgs_JC-01.fasta.gz", "md5": hashlib.md5(GZ).hexdigest(), "sha256": hashlib.sha256(GZ).hexdigest(), "bytes": len(GZ)}]
    assert body["assembly"]["contigs"] == 3 and body["assembly"]["bases"] == 54
    assert body["annotation"]["cds"] == 5 and body["annotation"]["ncrna_region"] == 4 and sorted(body["annotation"]) == sorted(isolate.SUMMARY)
    assert body["amr"] == [{"contig": "contig_one", "start": 3, "stop": 12, "strand": "-", "symbol": "blaACT", "name": "ACT family beta-lactamase", "type": "AMR", "subtype": "AMR",
                            "klass": "BETA-LACTAM", "subclass": "BETA-LACTAM", "method": "BLASTX", "coverage": 100.0, "identity": 99.5}]
    assert isolate.summary(body) == "3 contigs, 0.0 Mb, N50 0 kb, GC 25%, 5 genes, 1 resistance/stress/virulence hit(s)"
    bakta = [c for c in world.calls if os.path.basename(c[0]) == "bakta"][0]
    amr = [c for c in world.calls if os.path.basename(c[0]) == "amrfinder"][0]
    folder = bakta[bakta.index("--db") + 1]
    assert " " not in folder and sorted(os.listdir(folder)) == ["amrfinderplus-db", "bakta.db", "spacebio-ready.json", "version.json"]      # the tar's old AMRFinderPlus folder is not kept
    assert sorted(os.listdir(os.path.join(folder, "amrfinderplus-db"))) == ["2026-10-29.1", "latest"]
    assert amr[amr.index("-d") + 1] == os.path.join(folder, "amrfinderplus-db", "latest") and "--plus" in amr and bakta[bakta.index("--threads") + 1] == "4"
    assert [os.path.basename(c[0]) for c in world.calls] == ["amrfinder_index", "bakta", "amrfinder"]
    assert not [n for n in os.listdir(world.tmp) if n.startswith("spacebio-isolate-")]
    before = len(session.asked)
    world.go(task, session)
    assert len(session.asked) == before + 1                            # the databases are kept: only the assembly again
    assert [os.path.basename(c[0]) for c in world.calls].count("amrfinder_index") == 1


def test_a_fungal_genome_gets_its_statistics_and_nothing_else_and_needs_no_toolbox(world):
    task = make_task("fungi")
    body = world.go(task, Session(served(task)), ensure_toolbox=lambda *a, **k: pytest.fail("no toolbox for a fungus"))
    assert (body["group"], body["tools"], body["database"], body["annotation"], body["amr"], body["versions"]) == ("fungi", {}, "", None, None, [])
    assert body["assembly"]["bases"] == 54 and world.calls == []


def test_a_database_that_is_not_the_pinned_one_is_never_used(world):
    task = make_task()
    with pytest.raises(metagenome.MetagenomeSetupFailed, match="md5"):
        world.go(task, Session(served(task, tar=bakta_tar({"db-light/bakta.db": b"other"}))))
    assert not [n for _d, _s, names in os.walk(world.tmp / "cache") for n in names if n in ("bakta.db", "bakta.db.part")]
    with pytest.raises(metagenome.MetagenomeSetupFailed, match="checksum"):
        world.go(task, Session(served(task, amr={**AMR_FILES, "AMR.LIB": b"tampered"})))
    assert not os.path.exists(world.tmp / "cache" / "database" / next(iter(os.listdir(world.tmp / "cache" / "database"))) / "spacebio-ready.json")


def test_an_assembly_that_is_not_the_archives_is_refused(world):
    task = make_task()
    short = Session(served(task, data=GZ[:-3]))
    with pytest.raises(metagenome.MetagenomeFailed, match="stopped early"):
        world.go(task, short)
    task["files"][0]["md5"] = "f" * 32
    with pytest.raises(metagenome.MetagenomeFailed, match="md5 differs"):
        world.go(task, Session(served(task)))


def test_a_task_this_program_would_not_run_is_refused():
    base = make_task()
    cases = {"workflow": dict(workflow="isolate/2"), "group": dict(group="plants"), "tools": dict(tools={"bakta": "1.11.0", "amrfinderplus": "4.2.22"}),
             "host": dict(allowed_hosts=["github.com"]), "toolbox": dict(toolbox=None), "files": dict(files=[]),
             "size": dict(max_download_bytes=10), "database": dict(database={**base["database"], "bakta": {**base["database"]["bakta"], "md5": "x"}})}
    for field, change in cases.items():
        with pytest.raises(metagenome.MetagenomeRefused):
            isolate.check({**base, **change})
    with pytest.raises(metagenome.MetagenomeRefused, match="needs no tool"):
        isolate.check(make_task("fungi", tools={"bakta": "1.12.2"}))
    files = dict(base["database"]["amrfinder"]["files"])
    files["../evil"] = {"sha256": "0" * 64, "bytes": 1}
    with pytest.raises(metagenome.MetagenomeRefused, match="no name, size or checksum"):
        isolate.check({**base, "database": {**base["database"], "amrfinder": {**base["database"]["amrfinder"], "files": files}}})
    assert isolate.check(base)[1] == "bacteria" and isolate.check(make_task("fungi"))[1] == "fungi"


def test_the_summary_and_the_resistance_table_must_be_complete():
    with pytest.raises(metagenome.MetagenomeFailed, match="lacks"):
        isolate.parse_bakta_summary("CDSs: 5\n")
    with pytest.raises(metagenome.MetagenomeFailed, match="header"):
        isolate.parse_amr("a\tb\n1\t2\n")
    with pytest.raises(metagenome.MetagenomeFailed, match="not a number"):
        isolate.parse_amr(AMR_TABLE.replace("\t3\t12\t", "\tx\t12\t"))
    assert isolate.parse_amr("") == [] and isolate.parse_bakta_summary(SUMMARY)["cds"] == 5


def test_a_tool_that_fails_is_reported_and_leaves_nothing_behind(world):
    task = make_task()

    def failing(cmd, **kw):
        if os.path.basename(cmd[0]) == "bakta":
            return types.SimpleNamespace(returncode=1, stdout="", stderr="no more memory")
        return fake_tools([])(cmd, **kw)
    with pytest.raises(metagenome.MetagenomeFailed, match="Bakta failed: no more memory"):
        isolate.run(task, cache=str(world.tmp / "cache"), session=Session(served(task)), workdir=str(world.tmp), ensure_toolbox=lambda box, **k: str(world.tmp / "env"),
                    subprocess_run=failing, sleep=lambda s: None)
    assert not [n for n in os.listdir(world.tmp) if n.startswith("spacebio-isolate-")]
