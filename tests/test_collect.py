"""fetch/2: the requests of SpaceBio's weekly collections (fetch.run_collect) and in the work loop."""
import pytest
import requests

from spacebio_satellite import fetch
from spacebio_satellite.runner import RunOptions
from tests.test_runner import Rig

OSDR = "https://visualization.osdr.nasa.gov/biodata/api/v2/dataset/OSD-48/"
GRANTS = "https://api.grants.gov/v1/api/search2"


def task(items, hosts=None):
    return {"allowed_hosts": hosts or sorted({requests.utils.urlparse(i["url"]).hostname for i in items}), "min_interval_s": {}, "items": items}


class Clock:
    def __init__(self):
        self.now, self.naps = 0.0, []

    def __call__(self):
        return self.now

    def nap(self, seconds):
        self.naps.append(round(seconds, 1))
        self.now += seconds


def test_makes_every_request_as_written_and_sends_the_text():
    seen, clock = [], Clock()

    def asker(item, hosts, max_bytes):
        seen.append((item["method"], item["url"], item.get("json")))
        return 200, '{"ok": true}', None
    items = [{"id": "1", "method": "GET", "url": OSDR, "params": []}, {"id": "2", "method": "POST", "url": GRANTS, "json": {"keyword": "microgravity"}},
             {"id": "3", "method": "GET", "url": OSDR + "files/", "params": [["page", "2"]]}]
    body = fetch.run_collect(task(items), nap=clock.nap, clock=clock, asker=asker)
    assert [r["id"] for r in body["results"]] == ["1", "2", "3"] and body["results"][1]["text"] == '{"ok": true}'
    assert seen[1] == ("POST", GRANTS, {"keyword": "microgravity"})
    assert clock.naps == [1.0]                                      # once a second per host; the grants request did not wait for OSDR


def test_only_the_research_databases_written_into_the_program():
    with pytest.raises(fetch.FetchRefused):
        fetch.check_collect(task([{"id": "1", "method": "GET", "url": "https://evil.example/x"}]))
    with pytest.raises(fetch.FetchRefused):
        fetch.check_collect(task([{"id": "1", "method": "DELETE", "url": OSDR}]))
    hidden = task([{"id": "1", "method": "GET", "url": "https://evil.example/x"}], hosts=["api.grants.gov"])
    with pytest.raises(Exception, match="allowed hosts"):
        fetch.check_collect(hidden)


def test_a_redirect_out_of_the_allowed_hosts_is_not_followed_into_the_answer():
    class Response:
        status_code, encoding, headers = 200, "utf-8", {}

        def __init__(self, url):
            self.url, self.history = url, []

    class Session:
        def request(self, method, url, **kwargs):
            out = Response("https://evil.example/landing")
            out.history = [Response(url)]
            return out
    assert fetch.ask({"method": "GET", "url": OSDR}, {"visualization.osdr.nasa.gov"}, 1000, session=Session()) == (0, "", None)


def test_a_busy_source_is_waited_for_once():
    clock, answers = Clock(), [(429, "", 30), (200, "{}", None)]
    body = fetch.run_collect(task([{"id": "1", "method": "GET", "url": OSDR}]), nap=clock.nap, clock=clock, asker=lambda *a: answers.pop(0))
    assert clock.naps == [30] and body["results"][0]["status"] == 200


@pytest.fixture
def rig(core, token, tmp_path, fake_time, monkeypatch):
    monkeypatch.setattr(fetch, "ask", lambda item, hosts, max_bytes, session=None: (200, '{"id": "%s"}' % item["id"], None))
    return Rig(core, token, tmp_path, fake_time)


def test_the_loop_offers_collect_and_sends_the_answers(rig, core):
    core.add_collect([{"id": "5", "method": "GET", "url": OSDR, "params": []}, {"id": "6", "method": "POST", "url": GRANTS, "json": {}}], lease_id=81)
    core.add_task("europepmc")
    stats = rig.runner.run(RunOptions(max_tasks=1, fetch=True))
    assert "fetch/2" in rig.posts("/tasks/claim")[0]["body"]["capabilities"]
    assert [(r["id"], r["status"]) for r in core.fetch_results[81]["results"]] == [("5", 200), ("6", 200)] and stats.fetched == 2


def test_the_pride_step_is_a_collection_like_the_others(rig, core):
    given = core.add_pride(["PXD070877"], terms=["microgravity", "bed rest"], lease_id=82)
    core.add_task("europepmc")
    items, intervals, _ = fetch.check_collect(given)                             # www.ebi.ac.uk is one of the hosts written into the program
    assert intervals == {"www.ebi.ac.uk": 1.0} and len(items) == 5
    stats = rig.runner.run(RunOptions(max_tasks=1, fetch=True))
    assert "fetch/3" in rig.posts("/tasks/claim")[0]["body"]["capabilities"]     # tells the server that this version may be asked
    assert len(core.fetch_results[82]["results"]) == 5 and stats.fetched == 5


def test_without_fetch_neither_kind_is_offered(rig, core):
    core.add_task("europepmc")
    rig.runner.run(RunOptions(max_tasks=1))
    assert not {"fetch/1", "fetch/2", "fetch/3"} & set(rig.posts("/tasks/claim")[0]["body"]["capabilities"])
