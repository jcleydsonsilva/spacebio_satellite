"""fetch/1: slow requests to a rate-limited public API (fetch.py) and in the work loop."""
import pytest

from spacebio_satellite import fetch
from spacebio_satellite.runner import RunOptions
from tests.test_runner import Rig

URL = "https://ll.thespacedevs.com/2.3.0/astronauts/{}/?mode=detailed"


def task(ids=("1", "2", "3"), hosts=("ll.thespacedevs.com",), interval=240):
    return {"allowed_hosts": list(hosts), "min_interval_s": interval, "items": [{"id": i, "url": URL.format(i)} for i in ids]}


class Clock:
    def __init__(self):
        self.now, self.naps = 0.0, []

    def __call__(self):
        return self.now

    def nap(self, seconds):
        self.naps.append(round(seconds))
        self.now += seconds


def getter(answers):
    def get(url, max_bytes):
        key = url.split("/astronauts/")[1].split("/")[0]
        return answers.pop(0) if isinstance(answers, list) else (200, {"id": int(key), "name": f"A{key}"}, None)
    return get


def test_fetches_every_address_slowly_and_sends_the_answers_as_they_came():
    clock = Clock()
    body = fetch.run(task(), nap=clock.nap, clock=clock, getter=getter(None))
    assert [r["id"] for r in body["results"]] == ["1", "2", "3"] and body["results"][0]["data"] == {"id": 1, "name": "A1"}
    assert clock.naps == [240, 240]                                            # one request every min_interval_s


def test_never_faster_than_a_minute_whatever_the_task_says():
    clock = Clock()
    fetch.run(task(interval=1), nap=clock.nap, clock=clock, getter=getter(None))
    assert clock.naps == [60, 60]


def test_only_the_hosts_written_into_the_program():
    with pytest.raises(fetch.FetchRefused):
        fetch.check(task(hosts=("evil.example",)))
    bad = task()
    bad["items"][0]["url"] = "https://evil.example/x"
    with pytest.raises(Exception, match="allowed hosts"):
        fetch.check(bad)


def test_honours_retry_after_and_gives_up_on_a_long_pause():
    clock = Clock()
    body = fetch.run(task(ids=("1",)), nap=clock.nap, clock=clock, getter=getter([(429, None, 120), (200, {"id": 1, "name": "A1"}, None)]))
    assert clock.naps == [120] and body["results"][0]["status"] == 200
    with pytest.raises(fetch.FetchBusy):
        fetch.run(task(ids=("1",)), nap=Clock().nap, clock=Clock(), getter=getter([(429, None, 3600)]), max_wait=1800)


@pytest.fixture
def rig(core, token, tmp_path, fake_time, monkeypatch):
    monkeypatch.setattr(fetch, "get", lambda url, max_bytes: (200, {"id": int(url.split("/astronauts/")[1].split("/")[0]), "name": "X"}, None))
    return Rig(core, token, tmp_path, fake_time)


def test_the_loop_offers_fetch_and_sends_the_answers(rig, core):
    core.add_fetch({"7": URL.format(7), "8": URL.format(8)}, lease_id=71)
    core.add_task("europepmc")
    stats = rig.runner.run(RunOptions(max_tasks=1, fetch=True))
    assert "fetch/1" in rig.posts("/tasks/claim")[0]["body"]["capabilities"]
    assert [r["id"] for r in core.fetch_results[71]["results"]] == ["7", "8"] and stats.fetched == 2 and stats.tasks == 0


def test_a_task_for_another_host_is_given_back(rig, core):
    core.add_fetch({"7": "https://evil.example/7"}, lease_id=72, hosts=["evil.example"])
    core.add_task("europepmc")
    rig.runner.run(RunOptions(max_tasks=1, fetch=True))
    assert core.fetch_released == [72] and 72 not in core.fetch_results


def test_without_fetch_the_kind_is_not_offered(rig, core):
    core.add_task("europepmc")
    rig.runner.run(RunOptions(max_tasks=1))
    assert "fetch/1" not in rig.posts("/tasks/claim")[0]["body"]["capabilities"]
