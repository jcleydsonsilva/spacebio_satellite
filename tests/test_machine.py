"""The machine budget: reading the computer, what its owner allows, what is sent, and keeping the work inside it."""
import json
import os

import pytest

from spacebio_satellite import chat, machine
from spacebio_satellite.cli import main
from spacebio_satellite.machine import Budget, Machine

BIG = Machine(cpus=10, ram_gb=32.0, disk_free_gb=412.7, gpu="mps")


def test_detect_reads_this_computer_without_extra_packages(tmp_path):
    found = machine.detect(tmp_path)
    assert found.cpus >= 1 and found.gpu in ("mps", "cuda", "none")
    assert found.ram_gb is None or found.ram_gb > 0
    assert found.disk_free_gb is None or found.disk_free_gb >= 0


def test_by_default_half_the_cores_and_half_the_memory():
    assert machine.budget(BIG) == Budget(threads=5, ram_gb=16.0)
    assert machine.budget(Machine(cpus=1, ram_gb=None, disk_free_gb=None, gpu="none")) == Budget(threads=1, ram_gb=None)


@pytest.mark.parametrize("text, threads", [("4", 4), ("50%", 5), ("25%", 2), ("1%", 1), ("99", 10), ("2.7", 2)])
def test_max_cpu_takes_cores_or_a_share(text, threads):
    assert machine.parse_cpu(text, 10) == threads


@pytest.mark.parametrize("text, gb", [("8", 8.0), ("8G", 8.0), ("8 GB", 8.0), ("25%", 8.0), ("100", 32.0)])
def test_max_ram_takes_gigabytes_or_a_share(text, gb):
    assert machine.parse_ram(text, 32.0) == gb


@pytest.mark.parametrize("bad", ["0", "-2", "lots", "50%%"])
def test_nonsense_limits_are_refused_in_words(bad):
    with pytest.raises(ValueError):
        machine.parse_cpu(bad, 10)
    with pytest.raises(ValueError):
        machine.parse_ram(bad, 32.0)


def test_the_environment_sets_the_budget_too(monkeypatch):
    monkeypatch.setenv(machine.ENV_MAX_CPU, "3")
    monkeypatch.setenv(machine.ENV_MAX_RAM, "6G")
    assert machine.budget(BIG) == Budget(threads=3, ram_gb=6.0)
    assert machine.budget(BIG, "8", "10") == Budget(threads=8, ram_gb=10.0)        # the command line wins


def test_only_whole_numbers_and_nothing_that_identifies_the_machine_is_sent():
    sent = machine.profile(Machine(cpus=10, ram_gb=31.7, disk_free_gb=412.7, gpu="mps"), Budget(threads=5, ram_gb=15.6))
    assert sent == {"cpus": 5, "ram_gb": 15.0, "cpus_total": 10, "ram_total_gb": 31.0, "disk_free_gb": 412.0, "gpu": "mps"}


def test_what_a_kind_needs_is_said_like_the_server_says_it():
    need = {"cpus": 4, "ram_gb": 12, "disk_free_gb": 1}
    assert machine.missing(need, {"cpus": 5, "ram_gb": 16.0, "disk_free_gb": 400.0, "gpu": "mps"}) == ""
    assert machine.missing(need, {"cpus": 2, "ram_gb": 8.0}) == "needs 4 cores (you allow 2), 12 GB of memory (you allow 8)"
    assert machine.missing({"gpu": ["cuda"]}, {"gpu": "mps"}) == "needs graphics acceleration (cuda)"


def test_threads_of_the_numeric_libraries_are_capped():
    machine.apply_threads(3)
    assert all(os.environ[name] == "3" for name in machine.THREAD_VARIABLES)


def test_ollama_is_told_how_many_threads_it_may_use():
    class Session:
        def post(self, url, json=None, timeout=None):
            self.sent = json
            return type("R", (), {"status_code": 200, "json": lambda self: {"message": {"content": "ok"}}})()
    session = Session()
    task = {"id": 1, "kind": "chat/1", "payload": {"model": "gemma3:12b", "messages": [{"role": "user", "content": "x"}], "options": {"temperature": 0, "num_thread": 64}}}
    chat.run(task, session=session, threads=4)
    assert session.sent["options"] == {"temperature": 0, "num_thread": 4}
    chat.run({**task, "payload": {k: v for k, v in task["payload"].items() if k != "options"}}, session=session)
    assert "options" not in session.sent                                            # no budget given: the payload is untouched


# ---------------------------------------------------------------------------------------------------- in the work loop
def claims(core):
    return [r["body"] for r in core.log if r["method"] == "POST" and r["path"].endswith("tasks/claim")]


def test_run_sends_the_budget_with_each_claim(logged_in, capsys):
    logged_in.add_task("europepmc")
    assert main(["run", "--max-tasks", "1", "--max-cpu", "2", "--max-ram", "3"]) == 0
    sent = claims(logged_in)[0]["machine"]
    assert (sent["cpus"], sent["ram_gb"]) == (2, 3.0) and set(sent) <= {"cpus", "ram_gb", "cpus_total", "ram_total_gb", "disk_free_gb", "gpu"}
    assert "Using up to 2 of" in capsys.readouterr().out


def test_a_bad_limit_is_a_usage_error(logged_in, capsys):
    assert main(["run", "--max-cpu", "lots"]) == 2
    assert "--max-cpu" in capsys.readouterr().err


def test_on_battery_the_run_waits_for_power(logged_in, monkeypatch, capsys):
    monkeypatch.setattr(machine, "on_battery", lambda: True)
    logged_in.add_task("europepmc")
    assert main(["run", "--once"]) == 0
    assert "on battery" in capsys.readouterr().out and claims(logged_in) == []
    assert main(["run", "--max-tasks", "1", "--allow-battery"]) == 0
    assert len(claims(logged_in)) == 1
    monkeypatch.setenv(machine.ENV_ALLOW_BATTERY, "1")
    logged_in.add_task("europepmc")
    assert main(["run", "--max-tasks", "1"]) == 0
    assert len(claims(logged_in)) == 2


def test_the_server_says_why_a_machine_got_no_work(logged_in, capsys):
    logged_in.claim_reason, logged_in.claim_refused = "machine_too_small", {"chat/1": "needs 12 GB of memory (this computer allows 4)"}
    assert main(["run", "--once"]) == 0
    out = capsys.readouterr().out
    assert "more than you allow" in out and "chat/1: needs 12 GB of memory" in out


def test_status_shows_the_machine_and_what_it_can_run(logged_in, capsys, monkeypatch):
    monkeypatch.setattr(machine, "detect", lambda data_dir=None: Machine(cpus=4, ram_gb=8.0, disk_free_gb=100.0, gpu="none"))
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "This machine  4 cores (2 allowed) · 8 GB memory (up to 4 allowed)" in out
    assert "harvest/1: yes" in out and "chat/1: needs 4 cores (you allow 2), 12 GB of memory (you allow 4)" in out
    assert main(["--json", "status"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["can_run"] == {"chat/1": False, "embed/1": True, "harvest/1": True} and data["machine"]["cpus_total"] == 4


# ---------------------------------------------------------------------------------------------------- counting what was lent
def test_each_batch_says_how_much_processor_time_it_took(core, token, tmp_path, fake_time):
    from spacebio_satellite.api import ApiClient
    from spacebio_satellite.outbox import Outbox
    from spacebio_satellite.output import Output
    from spacebio_satellite.runner import RunOptions, Runner
    ticks = iter([10.0, 12.75])
    runner = Runner(ApiClient(core.url, token, sleep=fake_time.sleep), Outbox(tmp_path / "o.sqlite3"), core.url, Output(), sleep=fake_time.sleep, clock=fake_time.clock,
                    cpu_clock=lambda: next(ticks))
    core.add_task("europepmc")
    runner.run(RunOptions(max_tasks=1))
    batch = [r["body"] for r in core.log if r["method"] == "POST" and r["path"].endswith("/batches")][0]
    assert batch["cpu_seconds"] == 2.75 and batch["started_at"] <= batch["finished_at"]


def test_the_tokens_ollama_counted_go_back_with_the_answer():
    class Session:
        def __init__(self, body):
            self.body = body

        def post(self, url, json=None, timeout=None):
            return type("R", (), {"status_code": 200, "json": lambda _self: self.body})()
    task = {"id": 1, "kind": "chat/1", "payload": {"model": "gemma3:12b", "messages": [{"role": "user", "content": "x"}]}}
    got = chat.run(task, session=Session({"message": {"content": "ok"}, "prompt_eval_count": 812, "eval_count": 344}))
    assert got["tokens"] == {"prompt": 812, "output": 344}
    assert "tokens" not in chat.run(task, session=Session({"message": {"content": "ok"}}))        # an Ollama that does not count: nothing invented


def test_status_shows_what_all_your_computers_lent(logged_in, capsys):
    logged_in.processing = {"tasks": 34, "wall_hours": 20.1, "cpu_hours": 12.3, "records": 9000, "tokens": 0, "by_kind": {}}
    assert main(["status"]) == 0
    assert "Lent          12 h 18 min of processor time · 20 h 6 min of work in 34 task(s)" in capsys.readouterr().out


def test_status_shows_small_totals_in_minutes_not_zero_hours(logged_in, capsys):
    logged_in.processing = {"tasks": 4, "wall_hours": 0.0, "cpu_hours": 0.0, "wall_seconds": 87.0, "cpu_seconds": 13.4, "records": 9, "tokens": 0, "by_kind": {}}
    assert main(["status"]) == 0
    assert "Lent          13 s of processor time · 1 min of work in 4 task(s)" in capsys.readouterr().out
