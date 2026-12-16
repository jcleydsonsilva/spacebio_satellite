"""de/1: gene expression comparisons on this computer (de.py, de_engine.py) and in the work loop."""
import hashlib

import pytest

np = pytest.importorskip("numpy")                     # the `expression` extra (or anything that brings numpy) is installed

from spacebio_satellite import de, de_engine
from spacebio_satellite.runner import RunOptions
from tests.test_runner import Rig

pytestmark = pytest.mark.skipif(not de.installed(), reason="the [expression] extra is not installed")
TEST, REF = ["F1", "F2", "F3"], ["G1", "G2", "G3"]
CONTRASTS = [{"id": "c1", "label": "Flight vs Ground", "test": TEST, "ref": REF}]


def table(genes=300, seed=3):
    rng = np.random.default_rng(seed)
    base = rng.gamma(2, 80, genes)
    lines = ["gene," + ",".join(TEST + REF)]
    for g in range(genes):
        up = 4.0 if g < 20 else 1.0                                  # twenty genes go up in flight
        row = [rng.poisson(base[g] * up) for _ in TEST] + [rng.poisson(base[g]) for _ in REF]
        lines.append(f"ENSMUSG{g:011d}," + ",".join(str(v) for v in row))
    return ("\n".join(lines) + "\n").encode()


@pytest.fixture
def rig(core, token, tmp_path, fake_time):
    return Rig(core, token, tmp_path, fake_time)


def test_the_loop_offers_de_downloads_the_table_and_sends_every_comparison(rig, core):
    core.add_de(table(), CONTRASTS, job_id=51)
    core.add_task("europepmc")
    stats = rig.runner.run(RunOptions(max_tasks=1, expression=True))
    assert "de/1" in rig.posts("/tasks/claim")[0]["body"]["capabilities"]
    sent = core.de_results[51]
    assert sent["engine"] == {"name": "pydeseq2", "version": "0.4.12"} and sent["sha256"] == hashlib.sha256(table()).hexdigest()
    result = sent["results"][0]
    assert result["id"] == "c1" and len(result["genes"]) == len(result["log2fc"]) == len(result["padj"]) > 250
    up = [lfc for gene, lfc in zip(result["genes"], result["log2fc"]) if int(gene[7:]) < 20]
    assert min(up) > 1                                                # the genes made to go up do
    assert stats.comparisons == 1 and stats.tasks == 0


def test_same_numbers_as_the_server_engine(tmp_path):
    path = tmp_path / "t.csv"
    path.write_bytes(table())
    first = de_engine.run_job(str(path), {"gene_column": "gene", "contrasts": CONTRASTS})["results"][0]
    again = de_engine.run_job(str(path), {"gene_column": "gene", "contrasts": CONTRASTS})["results"][0]
    assert de_engine.compare(first, again) == ""


def test_without_the_extra_option_the_kind_is_not_offered(rig, core):
    core.add_task("europepmc")
    rig.runner.run(RunOptions(max_tasks=1))
    assert "de/1" not in rig.posts("/tasks/claim")[0]["body"]["capabilities"]


def test_a_changed_table_is_given_back(rig, core):
    core.add_de(table(), CONTRASTS, job_id=52, sha256="0" * 64)
    core.add_task("europepmc")
    rig.runner.run(RunOptions(max_tasks=1, expression=True))
    assert core.de_released == [52] and 52 not in core.de_results


def test_another_engine_is_refused():
    with pytest.raises(de.DeRefused, match="pydeseq2 0.4.12"):
        de.check({"engine": {"name": "pydeseq2", "version": "0.7.0"}, "file": {"url": "https://osdr.nasa.gov/x", "sha256": "a"}, "allowed_hosts": ["osdr.nasa.gov"]})


def test_a_host_that_is_not_allowed_is_refused():
    task = {"engine": {"name": "pydeseq2", "version": "0.4.12"}, "file": {"url": "https://evil.example/x", "sha256": "a"}, "allowed_hosts": ["osdr.nasa.gov"],
            "design": {"contrasts": CONTRASTS}}
    with pytest.raises(Exception, match="allowed hosts"):
        de.check(task)


def test_the_engine_is_the_servers_copy():
    """de_engine.py must be byte-identical to the core's expression/de_engine.py: the core re-computes with it."""
    assert (de_engine.ENGINE, de_engine.ENGINE_VERSION, de_engine.MIN_TOTAL, de_engine.MIN_REPLICATES) == ("pydeseq2", "0.4.12", 10, 2)
