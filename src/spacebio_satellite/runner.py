"""The work loop: claim a task, run it against the public database, clean the records, send one batch, read the verdict.

Safety nets, all from the contract:
* a batch is saved in the local outbox before it is sent and removed only after the verdict, so a crash loses nothing;
* resending is harmless (``client_batch_id``); a task whose lease expired is dropped without blame;
* Ctrl-C finishes cleanly: the task in hand is given back, pending batches stay in the outbox;
* a database that says "busy" gives the task back and is left alone for six hours;
* the program only ever adds records: it has no way to delete, merge, edit or publish anything.
"""
from __future__ import annotations

import os

import json
import time
import uuid
from dataclasses import dataclass, field

import requests

from . import AMPLICON_KIND, CHAT_KIND, CHIPSEQ_KIND, CHIPSEQ2_KIND, METHYL_KIND, MIRNA_KIND, PROTEOME_KIND, METABOLOME_KIND, SINGLECELL_KIND, COLLECT_KIND, COLLECT3_KIND, DE_KIND, FETCH_KIND, ASSEMBLE_KIND, ISOLATE_KIND, KRAKEN_KIND, METAGENOME_KIND, NER_KIND, QUANT_KIND, TASK_KINDS, VECTOR_KIND
from . import amplicon as amplicon_work
from . import assemble as assemble_work
from . import chipseq as chipseq_work
from . import methyl as methyl_work
from . import metabolome as metabolome_work
from . import singlecell as singlecell_work
from . import proteome as proteome_work
from . import mirna as mirna_work
from . import isolate as isolate_work
from . import kraken as kraken_work
from . import metagenome as metagenome_work
from . import fetch as fetch_work
from . import de as de_work
from . import quant as quant_work
from . import ner as ner_work
from . import vectors as vector_work
from . import chat as chat_work
from . import machine as machine_info
from .cleaning import clean_records
from .errors import (ApiError, DuplicateBatch, HostNotAllowed, InvalidPayload, NetworkError, NotConsented, PendingApproval, RateLimited, SourceError, StopRequested, Suspended,
                     TaskExpired, TooLarge, Unavailable)
from .fetcher import SourceHttp
from .outbox import Outbox
from .sources import get_source
from .util import iso, parse_iso, utcnow

FINAL = ("accepted", "rejected", "retry")
SKIP_SOURCE_SECONDS = 6 * 3600
VERDICT_TIMEOUT = 180
MAX_UNCHECKED = 3                          # batches the server has not checked in time: past this, more work only piles up on its side, so the run stops
DEFAULT_MAX_RECORDS = 1000
BATTERY_CHECK = 120                        # seconds between two looks at the power supply while on battery
RELEASE_REASONS = {"source_unavailable", "rate_limited_by_source", "user_stopped", "unsupported_kind", "error"}
EXPLAIN = {
    "verification_failed": "a record did not match its source (this counts as a strike: please report a bug if you did not change anything)",
    "unconfirmed": "none of the checked records could be confirmed at the source",
    "verification_unavailable": "the core could not verify right now; the task went back to the pool",
}


@dataclass
class RunOptions:
    duration: float | None = None          # seconds; no new task is started after it
    max_tasks: int | None = None
    once: bool = False                     # one claim, then stop even if nothing was offered
    dry_run: bool = False                  # fetch and clean, show what would be sent, send nothing
    show_payload: bool = False
    focus: list | None = None
    focus_only: bool = False
    skip_sources: list = field(default_factory=list)
    wait_verdict: bool = True
    max_batch_records: int | None = None
    chat: bool = False                     # also run language-model work (chat/1) on the local Ollama
    chat_only: bool = False                # only that: no paper searches
    ollama: str = chat_work.DEFAULT_OLLAMA
    models: tuple = chat_work.DEFAULT_MODELS
    machine: dict | None = None            # the budget its owner allows (machine.profile), sent with each claim
    pause_on_battery: bool = True          # wait while the computer runs on battery
    vectors: bool = False                  # also compute meaning-search vectors (embed/1); cli turns it on when the [vectors] extra is installed
    expression: bool = False               # also compute gene expression comparisons (de/1); cli turns it on when the [expression] extra is installed
    entities: bool = False                 # also read the entities of papers (ner/1); cli turns it on when the [entities] extra is installed
    fetch: bool = False                    # also fetch a rate-limited public API slowly (fetch/1); cli turns it on unless --no-fetch
    raw_reads: bool = False                # also quantify raw reads with Salmon (quant/1): off unless --raw-reads (large downloads)
    raw_reads_max_gb: float = quant_work.DEFAULT_MAX_GB    # the largest run this computer takes
    data_dir: str = ""                     # where Salmon and the reference indexes are kept (quant/1)
    amplicon: bool = False                 # also make 16S/ITS tables with DADA2 (amplicon/1): off unless --amplicon (large downloads)
    amplicon_max_gb: float = amplicon_work.DEFAULT_MAX_GB    # the largest study target this computer takes
    metagenome: bool = False               # also profile shotgun samples with MetaPhlAn (metagenome/1): off unless --metagenome (24 GB of memory)
    assemble: bool = False                 # also assemble isolates from raw reads (assemble/1: fastp and SPAdes, 12 GB of memory): off unless --assemble
    chipseq: bool = False                  # also align ChIP-seq, CUT&RUN and CUT&Tag reads (chipseq/1: fastp and bowtie2, 8 GB of memory): off unless --chipseq
    methylation: bool = False              # also count the methylation of bisulfite sequencing runs (methyl/1: Trim Galore and Bismark, 16 GB of memory): off unless --methylation
    proteomics: bool = False               # also find and measure the proteins of mass spectrometry studies (proteome/1: Sage and MS2Rescore, 16 GB of memory): off unless --proteomics
    proteomics_max_gb: float = proteome_work.DEFAULT_MAX_GB    # the largest study this computer takes
    metabolomics: bool = False             # also find and measure the metabolites of LC-MS studies (metabolome/1: OpenMS and MassBank, 8 GB of memory): off unless --metabolomics
    metabolomics_max_gb: float = metabolome_work.DEFAULT_MAX_GB
    single_cell: bool = False              # also group and name the cells of single-cell studies (singlecell/1: scanpy, 12 GB of memory): off unless --single-cell
    single_cell_max_gb: float = singlecell_work.DEFAULT_MAX_GB
    mirna: bool = False                    # also count the microRNAs of small RNA-seq samples (mirna/1: fastp and matching, 4 GB of memory): off unless --mirna
    isolates: bool = False                 # also annotate assembled isolate genomes (isolate/1: Bakta and AMRFinderPlus, 4 GB of memory): off unless --isolates
    kraken: bool = False                   # also profile shotgun samples with Kraken2 (kraken/1): off unless --kraken (12 GB of memory)
    metagenome_max_gb: float = metagenome_work.DEFAULT_MAX_GB    # the largest sample this computer takes (metagenome/1 and kraken/1)


@dataclass
class RunStats:
    tasks: int = 0
    batches: int = 0
    records_sent: int = 0
    new: int = 0
    completed: int = 0
    points: int = 0
    rejected: int = 0
    retried: int = 0
    released: int = 0
    expired: int = 0
    stopped_reason: str = ""
    chats: int = 0
    vectors: int = 0
    comparisons: int = 0
    entity_papers: int = 0
    fetched: int = 0
    runs_quantified: int = 0
    amplicon_tables: int = 0
    metagenome_profiles: int = 0

    def as_dict(self):
        return dict(vars(self))


class LeaseKeeper:
    """Extends the lease while a long task is still running."""

    def __init__(self, api, task, now, *, enabled=True, margin=180):
        self.api, self.task_id, self.now, self.enabled, self.margin = api, task.get("id"), now, enabled, margin
        self.lease_until = parse_iso(task.get("lease_until"))

    def tick(self):
        if not self.enabled or self.lease_until is None:
            return
        if (self.lease_until - self.now()).total_seconds() >= self.margin:
            return
        try:
            answer = self.api.heartbeat(self.task_id)
            self.lease_until = parse_iso(answer.get("lease_until")) or self.lease_until
        except (NetworkError, Unavailable, RateLimited):
            pass                                                # try again at the next page; a lost lease is reported by the submit


class Runner:
    def __init__(self, api, outbox: Outbox, server, out, *, sleep=time.sleep, clock=time.monotonic, now=utcnow, http_factory=None, stop=None, battery=None, cpu_clock=time.process_time):
        self.api, self.outbox, self.server, self.out = api, outbox, server, out
        self.cpu_clock = cpu_clock                                     # processor time of this program (all its threads), for the count of what was lent
        self.battery = battery or machine_info.on_battery
        self.sleep, self.clock, self.now = sleep, clock, now
        self.stop = stop or (lambda: False)
        self.http_factory = http_factory or (lambda task: SourceHttp(task.get("allowed_hosts") or [], min_interval_ms=task.get("min_interval_ms", 1200)))
        self.skip_until: dict[str, float] = {}
        self.collect_hosts = None                                      # fetch/2: None = the hosts written into fetch.py (tests point it at a local server)
        self.limits: dict = {}
        self.last_claim: float | None = None
        self.stats = RunStats()
        self._amplicon_refused = {}                                    # studies that could not be done here in this run
        self._metagenome_refused = {}                                  # samples that could not be done here in this run
        self.unchecked = 0                 # batches in a row whose verdict did not arrive in time

    # ================================================================================================ the loop
    def run(self, options: RunOptions) -> RunStats:
        stats = self.stats = RunStats()
        deadline = self.clock() + options.duration if options.duration else None
        me = self.api.me()
        self._check_account(me)
        self.limits = dict(me.get("limits") or {})
        self.out.stamp(f"connected as {me.get('tier', 'contributor')} · {me.get('points_today', 0)} points today · {me.get('points_left', '?')} left")
        try:
            if not options.dry_run:
                self.flush_outbox(options)
            done = 0
            while True:
                if self.stop():
                    stats.stopped_reason = "interrupted"
                    break
                if options.max_tasks is not None and done >= options.max_tasks:
                    stats.stopped_reason = "max_tasks"
                    break
                if self.unchecked >= MAX_UNCHECKED:
                    stats.stopped_reason = "server_not_checking"
                    self.out.warn(f"stopping: the server has not checked the last {self.unchecked} batches yet. This is on the server's side (the site's background job that checks "
                                  "batches may be stopped), not on your computer. Nothing is lost: the batches stay in the outbox and their verdicts are collected on your next run.")
                    break
                if deadline is not None and self.clock() >= deadline:
                    stats.stopped_reason = "time_up"
                    break
                if options.pause_on_battery and not options.dry_run and self.battery():
                    if getattr(self, "_last_reason", None) != "on_battery":
                        self.out.stamp("on battery: waiting until the computer is plugged in (use --allow-battery to work anyway)")
                    self._last_reason = "on_battery"
                    if options.once or (deadline is not None and self.clock() + BATTERY_CHECK >= deadline):
                        stats.stopped_reason = "on_battery"
                        break
                    self._nap(BATTERY_CHECK)
                    continue
                claimed = self._claim(options)
                tasks = claimed.get("tasks") or []
                if not tasks:
                    reason = claimed.get("reason") or "no_tasks"
                    if reason != getattr(self, "_last_reason", None):      # said once, not every few seconds while a writer waits
                        self.out.stamp(self._why_no_task(reason) + (" (waiting for SpaceBio to need a script)" if options.chat_only and reason == "no_tasks" else ""))
                        for kind, lack in sorted((claimed.get("refused") or {}).items()):
                            self.out.say(f"   {kind}: {lack}")
                    self._last_reason = reason
                    if reason == "daily_limit":
                        stats.stopped_reason = "daily_limit"
                        break
                    if options.once or options.dry_run:
                        stats.stopped_reason = reason
                        break
                    wait = min(max(int(claimed.get("retry_after") or 60), 5), 600)
                    if deadline is not None and self.clock() + wait >= deadline:
                        stats.stopped_reason = "time_up"
                        break
                    self._nap(wait)
                    continue
                self._last_reason = None
                for task in tasks:
                    self._process(task, options)
                    done += 1
                    if self.stop():
                        break
                if options.once:
                    stats.stopped_reason = "once"
                    break
        except StopRequested:
            stats.stopped_reason = "interrupted"
        return stats

    # ================================================================================================ account and claiming
    def _check_account(self, me):
        status = me.get("status", "active")
        if status == "suspended":
            raise Suspended("suspended", "This account is suspended from contributing.")
        if status == "consent_needed":
            raise NotConsented("not_consented", "Your consent is missing or outdated.")
        if (me.get("device") or {}).get("approval") == "pending":
            raise PendingApproval("pending_approval", "This computer is waiting for approval by a SpaceBio administrator.")

    def _active_skips(self, options):
        now = self.clock()
        self.skip_until = {s: t for s, t in self.skip_until.items() if t > now}
        return sorted(set(options.skip_sources) | set(self.skip_until))

    def _claim(self, options):
        gap = float(self.limits.get("claim_min_interval_s", 4) or 0)
        if self.last_claim is not None and gap:
            wait = gap - (self.clock() - self.last_claim)
            if wait > 0:
                self._nap(wait)
        self.last_claim = self.clock()
        try:
            kinds = ((CHAT_KIND,) if options.chat or options.chat_only else ()) + ((VECTOR_KIND,) if options.vectors and not options.chat_only else ()) + ((NER_KIND,) if options.entities and not options.chat_only else ()) + ((DE_KIND,) if options.expression and not options.chat_only else ()) + ((QUANT_KIND,) if options.raw_reads and not options.chat_only else ()) + ((AMPLICON_KIND,) if options.amplicon and not options.chat_only else ()) + ((METAGENOME_KIND,) if options.metagenome and not options.chat_only else ()) + ((KRAKEN_KIND,) if options.kraken and not options.chat_only else ()) + ((ISOLATE_KIND,) if options.isolates and not options.chat_only else ()) + ((ASSEMBLE_KIND,) if options.assemble and not options.chat_only else ()) + ((CHIPSEQ_KIND, CHIPSEQ2_KIND) if options.chipseq and not options.chat_only else ()) + ((MIRNA_KIND,) if options.mirna and not options.chat_only else ()) + ((METHYL_KIND,) if options.methylation and not options.chat_only else ()) + ((PROTEOME_KIND,) if options.proteomics and not options.chat_only else ()) + ((METABOLOME_KIND,) if options.metabolomics and not options.chat_only else ()) + ((SINGLECELL_KIND,) if options.single_cell and not options.chat_only else ()) + ((FETCH_KIND, COLLECT_KIND, COLLECT3_KIND) if options.fetch and not options.chat_only else ()) + (() if options.chat_only else TASK_KINDS)
            answer = self.api.claim(capabilities=kinds, focus=options.focus, focus_only=options.focus_only, skip_sources=self._active_skips(options),
                                    max_tasks=1, dry_run=options.dry_run, machine=options.machine,
                                    quant_max_run_gb=options.raw_reads_max_gb if options.raw_reads else None,
                                    amplicon_max_gb=options.amplicon_max_gb if options.amplicon else None,
                                    metagenome_max_gb=options.metagenome_max_gb if options.metagenome or options.kraken or options.assemble or options.chipseq or options.mirna or options.methylation else None,
                                    proteome_max_gb=options.proteomics_max_gb if options.proteomics else None,
                                    metabolome_max_gb=options.metabolomics_max_gb if options.metabolomics else None,
                                    singlecell_max_gb=options.single_cell_max_gb if options.single_cell else None)
        except RateLimited as exc:
            return {"tasks": [], "reason": "slow_down", "retry_after": exc.retry_after or 30}
        self.limits.update(answer.get("limits") or {})
        return answer

    @staticmethod
    def _why_no_task(reason):
        return {
            "no_tasks": "nothing to do right now", "slow_down": "asked to slow down", "hourly_limit": "hourly limit reached, resting",
            "daily_limit": "daily goal reached, thank you!", "paused": "contributions are paused on the website",
            "machine_too_small": "the work waiting needs more than you allow this computer to use (see `status`; raise --max-cpu or --max-ram)",
        }.get(reason, f"no task offered ({reason})")

    def _nap(self, seconds):
        """Sleep in short slices so Ctrl-C and the time limit are noticed quickly."""
        end = self.clock() + seconds
        while True:
            remaining = end - self.clock()
            if remaining <= 0 or self.stop():
                return
            self.sleep(min(1.0, remaining))

    # ================================================================================================ one task
    def _process(self, task, options):
        stats = self.stats
        stats.tasks += 1
        tid, source_name, keyword = task.get("id"), str(task.get("source") or ""), str(task.get("keyword") or "")
        window = task.get("window") or {}
        label = f"task {tid} · {source_name} · {keyword} · {window.get('start', '?')[:4]}"
        if task.get("kind") == CHAT_KIND and (options.chat or options.chat_only):
            stats.tasks -= 1
            return self._chat(task, options)
        if task.get("kind") == VECTOR_KIND and options.vectors:
            stats.tasks -= 1
            return self._vectors(task, options)
        if task.get("kind") in (FETCH_KIND, COLLECT_KIND) and options.fetch:
            stats.tasks -= 1
            return self._fetch(task, options)
        if task.get("kind") == NER_KIND and options.entities:
            stats.tasks -= 1
            return self._ner(task, options)
        if task.get("kind") == DE_KIND and options.expression:
            stats.tasks -= 1
            return self._de(task, options)
        if task.get("kind") == QUANT_KIND and options.raw_reads:
            stats.tasks -= 1
            return self._quant(task, options)
        if task.get("kind") == AMPLICON_KIND and options.amplicon:
            stats.tasks -= 1
            return self._amplicon(task, options)
        if (task.get("kind") == METAGENOME_KIND and options.metagenome) or (task.get("kind") == KRAKEN_KIND and options.kraken) or (task.get("kind") == ISOLATE_KIND and options.isolates) or (task.get("kind") == ASSEMBLE_KIND and options.assemble) or (task.get("kind") in (CHIPSEQ_KIND, CHIPSEQ2_KIND) and options.chipseq) or (task.get("kind") == MIRNA_KIND and options.mirna) or (task.get("kind") == METHYL_KIND and options.methylation) or (task.get("kind") == PROTEOME_KIND and options.proteomics) or (task.get("kind") == METABOLOME_KIND and options.metabolomics) or (task.get("kind") == SINGLECELL_KIND and options.single_cell):
            stats.tasks -= 1
            return self._metagenome(task, options)
        if task.get("kind") not in TASK_KINDS:
            return self._release(task, "unsupported_kind", f"kind {task.get('kind')}", options)
        source = get_source(source_name)
        if source is None:
            return self._release(task, "unsupported_kind", f"source {source_name}", options)
        if any(entry["task_id"] == tid for entry in self.outbox.pending(self.server)):             # already harvested and sent: the server has not settled it yet
            self.out.warn(f"{label}: this task was already sent and is still being checked; not doing it twice")
            self._nap(30)
            return None
        self.out.stamp(label)
        keeper = LeaseKeeper(self.api, task, self.now, enabled=not options.dry_run)
        pages = [0]
        started = self.now()
        cpu_before = self.cpu_clock()

        def tick(page):
            if self.stop():
                raise StopRequested("stop requested")
            pages[0] = page + 1
            keeper.tick()

        cap = min(int(self.limits.get("max_records_per_batch") or DEFAULT_MAX_RECORDS), options.max_batch_records or 10**9)
        http = self.http_factory(task)
        notes: list = []
        try:
            raw = source.collect(task, http, max_records=cap, tick=tick, notes=notes)
        except StopRequested:
            self._release(task, "user_stopped", "", options)
            raise
        except HostNotAllowed as exc:
            self.out.warn(f"{label}: the task asked for a host it did not allow ({exc}); ignoring it")
            return self._release(task, "error", "host_not_allowed", options)
        except SourceError as exc:
            reason = exc.code if exc.code in RELEASE_REASONS else ("error" if exc.code == "source_bad_answer" else "source_unavailable")
            if exc.busy:
                self.skip_until[source_name] = self.clock() + SKIP_SOURCE_SECONDS
                self.out.warn(f"{source_name} is busy; leaving it alone for 6 hours")
            elif exc.code == "source_needs_key":
                self.skip_until[source_name] = self.clock() + SKIP_SOURCE_SECONDS
                self.out.warn(f"{label}: {exc}. Leaving {source_name} alone for 6 hours.")
            else:
                self.out.warn(f"{label}: {exc}")
            return self._release(task, reason, str(exc), options)
        except TaskExpired:
            stats.expired += 1
            self.out.warn(f"{label}: the lease expired before the work was done; the task went back to the pool")
            return None
        for note in notes:
            self.out.warn(f"{label}: {note}")
        records, cstats = clean_records(raw, max_records=cap)
        batch = {"client_batch_id": str(uuid.uuid4()), "started_at": iso(started), "finished_at": iso(self.now()), "cpu_seconds": round(max(0.0, self.cpu_clock() - cpu_before), 2),
                 "pages_fetched": pages[0], "error": None, "records": records}
        left_out = getattr(source, "left_out", 0)                              # sources that cannot search a phrase (Crossref) leave out what does not contain it
        without = f", {left_out} without the exact phrase left out" if left_out else ""
        self.out.stamp(f"   {pages[0]} page(s), {cstats['received']} found{without}, {len(records)} to send ({cstats['invalid']} unusable, {cstats['duplicates']} repeated)")
        if options.dry_run:
            return self._show_dry_run(task, batch, cstats, options)
        self.outbox.add(self.server, tid, batch, source_name, keyword)
        entry = {"client_batch_id": batch["client_batch_id"], "task_id": tid, "batch": batch, "source": source_name, "keyword": keyword, "batch_id": ""}
        return self._deliver(entry, options)

    def _show_dry_run(self, task, batch, cstats, options):
        self.out.say("   DRY RUN: nothing was sent and no task was leased.")
        for record in batch["records"][:3]:
            self.out.say(f"   - {record['title'][:90]}  [{record['doi'] or 'pmid:' + record['pmid']}]")
        if len(batch["records"]) > 3:
            self.out.say(f"   ... and {len(batch['records']) - 3} more")
        if options.show_payload and not self.out.json_mode:
            self.out.say(json.dumps(batch, indent=2, ensure_ascii=False))
        self.out.event("dry_run", task_id=task.get("id"), records=len(batch["records"]), stats=cstats, **({"batch": batch} if options.show_payload else {}))

    def _chat(self, task, options):
        """One language-model request: the local Ollama answers, the text goes back to the core (which checks it)."""
        cid = task.get("id")
        try:
            answer = chat_work.run(task, ollama=options.ollama, models=options.models, clock=self.clock, threads=(options.machine or {}).get("cpus"))
        except chat_work.ChatRefused as exc:
            self.out.warn(f"model call {cid} refused: {exc}")
            answer = {"error": {"code": "refused", "message": str(exc)[:200]}}
        except chat_work.ChatFailed as exc:
            self.out.warn(f"model call {cid} failed: {exc}")
            answer = {"error": {"code": "model_unavailable", "message": str(exc)[:200]}}
        try:
            self.api.chat_result(cid, answer)
        except (ApiError, NetworkError) as exc:
            self.out.warn(f"could not send the answer of model call {cid} ({exc}); the core will ask again")
            return None
        if "error" not in answer:
            self.stats.chats += 1
            self.out.stamp(f"wrote for SpaceBio: model call {cid} · {answer['model']} · {answer['seconds']:.0f} s")
        return None

    def _vectors(self, task, options):
        """Meaning-search vectors for a handful of papers: the model runs here, the core re-computes a sample before saving them."""
        lid, count = task.get("id"), len(task.get("items") or [])
        if not getattr(self, "_model_said", False):
            self.out.stamp("loading the meaning-search model (the first time it is downloaded, about 420 MB)")
            self._model_said = True
        machine = options.machine or {}
        try:
            body = vector_work.run(task, gpu=machine.get("gpu"), threads=machine.get("cpus"), clock=self.clock, cpu_clock=self.cpu_clock)
        except (vector_work.VectorsRefused, vector_work.VectorsFailed) as exc:
            self.out.warn(f"vectors {lid}: {exc}")
            if isinstance(exc, vector_work.VectorsFailed) and not vector_work.installed():
                options.vectors = False                            # do not ask for this work again in this run
            try:
                self.api.vectors_release(lid)
            except (ApiError, NetworkError):
                pass
            return None
        try:
            self.api.vectors_result(lid, body)
        except (ApiError, NetworkError) as exc:
            self.out.warn(f"could not send the vectors of lease {lid} ({exc}); the papers go back to the queue")
            return None
        self.stats.vectors += count
        self.out.stamp(f"vectors for {count} paper(s) · {body['seconds']:.0f} s · sent for checking")
        return None

    def _fetch(self, task, options):
        """A few addresses of a rate-limited public API, fetched slowly from this computer; the core fetches one again before using them."""
        lid, count = task.get("id"), len(task.get("items") or [])
        collect = task.get("kind") == COLLECT_KIND
        pace = "" if collect else f" · one every {task.get('min_interval_s', fetch_work.MIN_INTERVAL)} s"
        self.out.stamp(f"fetching {count} {'request(s)' if collect else 'address(es)'} for {task.get('pipeline', 'SpaceBio')}{pace}")
        try:
            if collect:
                body = fetch_work.run_collect(task, nap=self._nap, stop=self.stop, clock=self.clock, cpu_clock=self.cpu_clock, max_wait=1800, allowed=self.collect_hosts)
            else:
                body = fetch_work.run(task, nap=self._nap, stop=self.stop, clock=self.clock, cpu_clock=self.cpu_clock, max_wait=1800)
        except (fetch_work.FetchRefused, fetch_work.FetchBusy, requests.RequestException) as exc:
            self.out.warn(f"fetch {lid}: {exc}")
            try:
                self.api.fetch_release(lid)
            except (ApiError, NetworkError):
                pass
            return None
        try:
            self.api.fetch_result(lid, body)
        except (ApiError, NetworkError) as exc:
            self.out.warn(f"could not send the answers of lease {lid} ({exc}); the addresses go back to the queue")
            return None
        got = sum(1 for r in body["results"] if r["status"] == 200)            # same field name in both kinds
        self.stats.fetched += got
        self.out.stamp(f"fetched {got} of {count} {'request(s)' if collect else 'address(es)'} · {body['seconds']:.0f} s · sent for checking")
        return None

    def _ner(self, task, options):
        """Entities of a handful of papers: the biomedical models run here, the core reads a sample again before saving them."""
        lid, count = task.get("id"), len(task.get("items") or [])
        if not getattr(self, "_ner_said", False):
            self.out.stamp("loading the entity models (the first time they are downloaded, about 3 to 6 GB)")
            self._ner_said = True
        machine = options.machine or {}
        try:
            body = ner_work.run(task, gpu=machine.get("gpu"), threads=machine.get("cpus"), clock=self.clock, cpu_clock=self.cpu_clock)
        except (ner_work.NerRefused, ner_work.NerFailed) as exc:
            self.out.warn(f"entities {lid}: {exc}")
            if isinstance(exc, ner_work.NerFailed) and not ner_work.installed():
                options.entities = False                           # do not ask for this work again in this run
            try:
                self.api.ner_release(lid)
            except (ApiError, NetworkError):
                pass
            return None
        try:
            self.api.ner_result(lid, body)
        except (ApiError, NetworkError) as exc:
            self.out.warn(f"could not send the entities of lease {lid} ({exc}); the papers go back to the queue")
            return None
        self.stats.entity_papers += count
        found = sum(len(r["entities"]) for r in body["results"])
        self.out.stamp(f"entities of {count} paper(s) · {found} mention(s) · {body['seconds']:.0f} s · sent for checking")
        return None

    def _de(self, task, options):
        """Gene expression comparisons of one study: the table is downloaded and DESeq2 runs here; the core re-computes a sample."""
        jid, count = task.get("id"), len((task.get("design") or {}).get("contrasts") or [])
        self.out.stamp(f"gene expression {jid} · {task.get('study', '?')} · {count} comparison(s) · downloading the counts table")
        machine = options.machine or {}
        try:
            body = de_work.run(task, threads=machine.get("cpus"), clock=self.clock, cpu_clock=self.cpu_clock)
        except (de_work.DeRefused, de_work.DeFailed) as exc:
            self.out.warn(f"gene expression {jid}: {exc}")
            if isinstance(exc, de_work.DeFailed) and not de_work.installed():
                options.expression = False                         # do not ask for this work again in this run
            try:
                self.api.de_release(jid)
            except (ApiError, NetworkError):
                pass
            return None
        try:
            self.api.de_result(jid, body)
        except (ApiError, NetworkError) as exc:
            self.out.warn(f"could not send the gene expression of {jid} ({exc}); the study goes back to the queue")
            return None
        self.stats.comparisons += count
        self.out.stamp(f"gene expression {jid}: {count} comparison(s) · {body['seconds']:.0f} s · sent for checking")
        return None

    def _quant(self, task, options):
        """One sequencing run: Salmon reads it straight from the archive (never stored here); the core compares with another computer's result."""
        lid, run = task.get("id"), task.get("run") or {}
        size = sum(int(f.get("bytes") or 0) for f in run.get("files") or []) / 1e9
        self.out.stamp(f"raw reads {lid} · {task.get('study', '?')} · {run.get('accession', '?')} · {size:.1f} GB streamed into Salmon")
        machine = options.machine or {}
        try:
            body = quant_work.run(task, cache=os.path.join(options.data_dir or ".", "quant"), api=self.api, threads=machine.get("cpus"),
                                  max_gb=options.raw_reads_max_gb, clock=self.clock, say=lambda text: self.out.stamp(f"   {text}"))
        except (quant_work.QuantRefused, quant_work.QuantFailed) as exc:
            self.out.warn(f"raw reads {lid}: {exc}")
            if isinstance(exc, quant_work.QuantRefused) and not quant_work.supported():
                options.raw_reads = False                          # this computer cannot run Salmon: do not ask again in this run
            try:
                self.api.quant_release(lid)
            except (ApiError, NetworkError):
                pass
            return None
        try:
            answer = self.api.quant_result(lid, body)
        except (ApiError, NetworkError) as exc:
            self.out.warn(f"could not send the counts of {run.get('accession')} ({exc}); the run goes back to the queue")
            if isinstance(exc, ApiError) and getattr(exc, "status", None) == 422:     # refused for good: give it back now, not when the lease ends
                try:
                    self.api.quant_release(lid)
                except (ApiError, NetworkError):
                    pass
            return None
        self.stats.runs_quantified += 1
        meta = body.get("meta") or {}
        status = "done" if (answer or {}).get("status") == "done" else "waiting for a second computer to agree"
        self.out.stamp(f"raw reads {lid}: {meta.get('num_processed', 0):,} reads, {meta.get('percent_mapped', 0):.0f}% mapped · {body['seconds']:.0f} s · {status}")
        return None

    def _amplicon(self, task, options):
        """One 16S or ITS target of a study: its reads are downloaded to a temporary folder, DADA2 and IDTAXA run, the folder is deleted."""
        lid = task.get("id")
        size = sum(int(f.get("bytes") or 0) for s in task.get("samples") or [] for f in s.get("files") or []) / 1e9
        name = f"{task.get('accession', '?')} {task.get('target', '?')}"
        self.out.stamp(f"amplicon {lid} · {name} · {len(task.get('samples') or [])} samples · {size:.1f} GB of reads")
        machine = options.machine or {}
        try:
            body = amplicon_work.run(task, cache=os.path.join(options.data_dir or ".", "amplicon"), api=self.api, threads=machine.get("cpus"),
                                     max_gb=options.amplicon_max_gb, clock=self.clock, say=lambda text: self.out.stamp(f"   {text}"))
        except (amplicon_work.AmpliconRefused, amplicon_work.AmpliconFailed) as exc:
            self.out.warn(f"amplicon {lid}: {exc}")
            self._amplicon_refused.setdefault(name, 0)
            self._amplicon_refused[name] += 1
            if isinstance(exc, amplicon_work.AmpliconSetupFailed) or (isinstance(exc, amplicon_work.AmpliconRefused) and not amplicon_work.supported()):
                options.amplicon = False                           # this computer cannot run the toolbox: do not ask again in this run
                self.out.warn("amplicon work is off for this run (the toolbox could not be installed here)")
            elif self._amplicon_refused[name] >= 2:                # the server lent the same study again: do not loop on it
                options.amplicon = False
                self.out.warn(f"amplicon work is off for this run ({name} was offered again after it could not be done here)")
            try:
                self.api.amplicon_release(lid)
            except (ApiError, NetworkError):
                pass
            return None
        try:
            answer = self.api.amplicon_result(lid, body)
        except (ApiError, NetworkError) as exc:
            self.out.warn(f"could not send the tables of {name} ({exc}); the study goes back to the queue")
            if isinstance(exc, ApiError) and getattr(exc, "status", None) == 422:
                try:
                    self.api.amplicon_release(lid)
                except (ApiError, NetworkError):
                    pass
            return None
        self.stats.amplicon_tables += 1
        status = "done" if (answer or {}).get("status") == "done" else "waiting for a second computer to agree"
        self.out.stamp(f"amplicon {lid}: {amplicon_work.summary(body)} · {body['seconds']:.0f} s · {status}")
        return None

    def _metagenome(self, task, options):
        """One shotgun sample: its reads are downloaded to a temporary folder, fastp and MetaPhlAn (metagenome/1) or Kraken2 (kraken/1) run,
        the folder is deleted. Also one assembled isolate genome (isolate/1: Bakta and AMRFinderPlus), one isolate's reads (assemble/1)
        one run of a ChIP-seq study (chipseq/1: fastp and bowtie2) one sample of a small RNA-seq study (mirna/1) one bisulfite sequencing run (methyl/1) the raw files of one proteomics study (proteome/1), the files of one metabolomics study (metabolome/1) and the count matrices of one single-cell study (singlecell/1), the same way."""
        lid = task.get("id")
        kind = task.get("kind")
        work, word, flag, tool = {KRAKEN_KIND: (kraken_work, "kraken", "kraken", "Kraken2"), ISOLATE_KIND: (isolate_work, "isolate", "isolates", "Bakta"),
                                                   ASSEMBLE_KIND: (assemble_work, "assemble", "assemble", "SPAdes"),
                                                   CHIPSEQ_KIND: (chipseq_work, "chipseq", "chipseq", "bowtie2"), CHIPSEQ2_KIND: (chipseq_work, "chipseq", "chipseq", "bowtie2"), MIRNA_KIND: (mirna_work, "mirna", "mirna", "fastp"),
                                                   METHYL_KIND: (methyl_work, "methyl", "methylation", "Bismark"), PROTEOME_KIND: (proteome_work, "proteome", "proteomics", "MS2PIP"),
                                                   METABOLOME_KIND: (metabolome_work, "metabolome", "metabolomics", "MassBank"),
                                                   SINGLECELL_KIND: (singlecell_work, "singlecell", "single_cell", "scanpy")}.get(
            kind, (metagenome_work, "metagenome", "metagenome", "MetaPhlAn"))
        size = sum(int(f.get("bytes") or 0) for f in task.get("files") or []) / 1e9
        name = f"{task.get('accession', '?')} {task.get('sample', '?')}"
        self.out.stamp(f"{word} {lid} · {name} · {size:.3f} GB" + (" (assembly)" if kind == ISOLATE_KIND else " of raw files" if kind in (PROTEOME_KIND, METABOLOME_KIND) else " of count matrices" if kind == SINGLECELL_KIND else " of reads"))
        machine = options.machine or {}
        try:
            body = work.run(task, cache=os.path.join(options.data_dir or ".", word), api=self.api, threads=machine.get("cpus"),
                                       max_gb={PROTEOME_KIND: options.proteomics_max_gb, METABOLOME_KIND: options.metabolomics_max_gb, SINGLECELL_KIND: options.single_cell_max_gb}.get(kind, options.metagenome_max_gb), clock=self.clock, say=lambda text: self.out.stamp(f"   {text}"))
        except (metagenome_work.MetagenomeRefused, metagenome_work.MetagenomeFailed) as exc:
            self.out.warn(f"{word} {lid}: {exc}")
            key = (word, name)
            self._metagenome_refused[key] = self._metagenome_refused.get(key, 0) + 1
            if isinstance(exc, metagenome_work.MetagenomeSetupFailed) or (isinstance(exc, metagenome_work.MetagenomeRefused) and not work.supported()):
                setattr(options, flag, False)                      # the toolbox or the database cannot be set up here: do not ask again in this run
                self.out.warn(f"{word} work is off for this run (the toolbox or {tool}'s database could not be set up here)")
            elif self._metagenome_refused[key] >= 2:               # the server lent the same sample again: do not loop on it
                setattr(options, flag, False)
                self.out.warn(f"{word} work is off for this run ({name} was offered again after it could not be done here)")
            try:
                self.api.metagenome_release(lid)
            except (ApiError, NetworkError):
                pass
            return None
        try:
            answer = self.api.metagenome_result(lid, body)
        except (ApiError, NetworkError) as exc:
            self.out.warn(f"could not send the result of {name} ({exc}); the sample goes back to the queue")
            if isinstance(exc, ApiError) and getattr(exc, "status", None) == 422:
                try:
                    self.api.metagenome_release(lid)
                except (ApiError, NetworkError):
                    pass
            return None
        self.stats.metagenome_profiles += 1
        status = "done" if (answer or {}).get("status") == "done" else "waiting for a second computer to agree"
        self.out.stamp(f"{word} {lid}: {work.summary(body)} · {body['seconds']:.0f} s · {status}")
        return None

    def _release(self, task, reason, detail, options):
        if options.dry_run:
            return None
        self.stats.released += 1
        try:
            self.api.release(task.get("id"), reason, detail)
            self.out.stamp(f"   gave task {task.get('id')} back ({reason})")
        except (ApiError, NetworkError) as exc:
            self.out.warn(f"could not give task {task.get('id')} back ({exc}); its lease will expire by itself")
        return None

    # ================================================================================================ sending and the verdict
    def flush_outbox(self, options: RunOptions):
        pending = self.outbox.pending(self.server)
        if not pending:
            return
        self.out.stamp(f"{len(pending)} batch(es) from an earlier run are waiting; finishing them first")
        for entry in pending:
            if self.stop():
                break
            self._deliver(entry, options)

    def _deliver(self, entry, options):
        cbid = entry["client_batch_id"]
        batch_id = entry.get("batch_id") or ""
        if not batch_id:
            try:
                answer = self.api.submit_batch(entry["task_id"], entry["batch"])
                batch_id = str(answer.get("batch_id") or "")
                self.outbox.mark_sent(cbid, batch_id)
            except DuplicateBatch as exc:
                batch_id = str((exc.details or {}).get("batch_id") or "")
                if not batch_id:
                    self.outbox.remove(cbid)
                    return None
                self.outbox.mark_sent(cbid, batch_id)
            except TaskExpired:
                self.stats.expired += 1
                self._finish_entry(entry, "expired", "task_not_yours_or_expired")
                self.out.warn(f"task {entry['task_id']}: the lease expired before the batch arrived; nothing was stored and nobody is blamed")
                return None
            except (InvalidPayload, TooLarge) as exc:
                self._finish_entry(entry, "rejected", exc.code)
                self.out.warn(f"task {entry['task_id']}: the core refused the batch format ({exc}); it was dropped")
                return None
            except (NetworkError, Unavailable, RateLimited) as exc:
                self.outbox.mark_failed(cbid, exc)
                self.out.warn(f"could not send the batch of task {entry['task_id']} ({exc}); it stays in the outbox for the next run")
                return None
        if not options.wait_verdict:
            self.out.stamp(f"   sent (batch {batch_id[:8]}); the verdict will be collected on the next run")
            return None
        verdict = self._await_verdict(batch_id)
        if verdict is None:
            self.unchecked += 1
            self.out.stamp(f"   batch {batch_id[:8]} was not checked by the server in {VERDICT_TIMEOUT // 60} minutes; it stays safely in the outbox and is collected on the next run")
            return None
        self.unchecked = 0
        self.outbox.remove(cbid)                                   # the verdict is final: never keep it, even if it ends in a suspension
        self._apply_verdict(entry, batch_id, verdict)
        return verdict

    def _await_verdict(self, batch_id):
        end = self.clock() + VERDICT_TIMEOUT
        while True:
            try:
                answer = self.api.get_batch(batch_id, wait=20)
            except ApiError as exc:
                if exc.status == 404:
                    return {"status": "rejected", "reason": "lost_by_server", "counts": {}, "points": 0}
                raise
            except (NetworkError, Unavailable, RateLimited):
                return None
            if answer.get("status") in FINAL:
                return answer
            if self.clock() >= end or self.stop():
                return None
            self.sleep(1)

    def _finish_entry(self, entry, status, reason):
        self.outbox.record(self.server, task_id=entry["task_id"], source=entry.get("source", ""), keyword=entry.get("keyword", ""), status=status, reason=reason,
                           received=len(entry["batch"].get("records") or []))
        self.outbox.remove(entry["client_batch_id"])

    def _apply_verdict(self, entry, batch_id, verdict):
        stats = self.stats
        status, reason = verdict.get("status"), str(verdict.get("reason") or "")
        counts = verdict.get("counts") or {}
        points = int(verdict.get("points") or 0)
        new, completed = int(counts.get("new") or 0), int(counts.get("completed") or 0)
        received = len(entry["batch"].get("records") or [])
        self.outbox.record(self.server, task_id=entry["task_id"], source=entry.get("source", ""), keyword=entry.get("keyword", ""), batch_id=batch_id, status=status,
                           reason=reason, received=received, new=new, completed=completed, points=points)
        if status == "accepted":
            stats.batches += 1
            stats.records_sent += received
            stats.new += new
            stats.completed += completed
            stats.points += points
            self.out.stamp(f"   accepted: {new} new, {completed} completed, +{points} points")
        elif status == "rejected":
            stats.rejected += 1
            self.out.warn(f"task {entry['task_id']} rejected: {EXPLAIN.get(reason, reason or 'no reason given')}")
        else:
            stats.retried += 1
            self.out.stamp(f"   {EXPLAIN.get(reason, 'the core asked to retry later')}")
        self.out.event("batch", task_id=entry["task_id"], batch_id=batch_id, status=status, reason=reason, counts=counts, points=points)
        if verdict.get("suspended"):
            raise Suspended("suspended", "This account was suspended after repeated rejected batches.")
