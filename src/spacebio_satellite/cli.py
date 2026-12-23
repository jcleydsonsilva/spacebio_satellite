"""The command line: ``spacebio-satellite <command>`` (also ``sbsat``). See ``spacebio-satellite --help``."""
from __future__ import annotations

import argparse
import os
import platform
import signal
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass

from . import COLLECT_KIND, COLLECT3_KIND, DE_KIND, FETCH_KIND, NER_KIND, RECORD_SCHEMAS, TASK_KINDS, VECTOR_KIND, __version__, auth
from . import de as de_work
from . import amplicon as amplicon_work
from . import assemble as assemble_work
from . import chipseq as chipseq_work
from . import methyl as methyl_work
from . import metabolome as metabolome_work
from . import singlecell as singlecell_work
from . import proteome as proteome_work
from . import mirna as mirna_work
from . import isolate as isolate_work
from . import metagenome as metagenome_work
from . import quant as quant_work
from . import ner as ner_work
from . import chat as chat_work
from . import vectors as vector_work
from . import machine as machine_info
from .api import ApiClient
from .config import ENV_TOKEN, Device, Paths, Settings, get_paths, resolve_server
from .credentials import TokenStore, keyring_description, keyring_is_secure
from .errors import ApiError, InvalidToken, NetworkError, NotLoggedIn, SatelliteError, UsageError
from .outbox import Outbox
from .output import Output
from .privacy import render as privacy_lines
from .runner import RunOptions, Runner
from .util import duration, human_duration, iso, parse_duration, parse_iso, parse_version, utcnow

DESCRIPTION = """Lend a little of your computer to SpaceBio: ask the core for a small task, search the public scientific databases
from your computer, and send back the papers you found. The core verifies everything. Nothing here can delete or change anything."""
EPILOG = """first steps:
  spacebio-satellite privacy         read what leaves your computer
  spacebio-satellite login           connect this computer (approve in your browser)
  spacebio-satellite run --dry-run   see what a task would send, sending nothing
  spacebio-satellite run --for 30m   work for half an hour

exit codes: 0 ok · 1 failure · 2 wrong usage · 3 sign in needed · 4 not allowed · 5 update needed · 6 network/server down · 130 stopped by you"""


@dataclass
class Deps:
    """What tests replace: time and the browser."""

    sleep: object = time.sleep
    clock: object = time.monotonic
    now: object = utcnow
    opener: object = webbrowser.open


DEPS = Deps()


# ==================================================================================================== context
class Context:
    def __init__(self, args):
        self.paths: Paths = get_paths()
        self.settings = Settings.load(self.paths)
        self.server = resolve_server(getattr(args, "server", None), self.settings)
        self.store = TokenStore(self.paths)

    def token(self):
        token, where = self.store.get(self.server)
        if not token:
            raise NotLoggedIn("You are not logged in.")
        return token, where

    def api(self, *, authed=True):
        token = self.token()[0] if authed else ""
        return ApiClient(self.server, token, sleep=DEPS.sleep)

    def outbox(self):
        return Outbox(self.paths.outbox_file)


def _split_words(values):
    out = []
    for value in values or []:
        for word in str(value).split(","):
            word = word.strip()
            if word and word.lower() not in [w.lower() for w in out]:
                out.append(word)
    return out


# ==================================================================================================== commands
def cmd_login(args, out):
    ctx = Context(args)
    label = (args.label or "").strip()
    if not label:
        label = f"{platform.system() or 'My'} computer"
        if sys.stdin.isatty() and sys.stdout.isatty() and not out.json_mode:
            typed = input(f"A name for this computer [{label}]: ").strip()
            label = typed or label
    api = ctx.api(authed=False)
    computer = machine_info.detect(ctx.paths.data_dir)
    try:
        plan = machine_info.budget(computer)
    except ValueError:                                          # a bad SPACEBIO_SATELLITE_MAX_* value: describe the default budget; `run` explains the error
        plan = machine_info.budget(computer, str(max(1, computer.cpus // 2)), "50%" if computer.ram_gb else None)
    kinds = ((VECTOR_KIND,) if vector_work.installed() else ()) + ((NER_KIND,) if ner_work.installed() else ()) + ((DE_KIND,) if de_work.installed() else ()) + (FETCH_KIND, COLLECT_KIND, COLLECT3_KIND) + TASK_KINDS
    result = auth.login(api, out, label=label, machine=machine_info.profile(computer, plan), capabilities=kinds, open_browser=not args.no_browser, sleep=DEPS.sleep, clock=DEPS.clock, opener=DEPS.opener)
    where = ctx.store.set(ctx.server, result["access_token"], allow_plaintext=args.allow_plaintext_token)
    ctx.settings.default_server = ctx.server
    ctx.settings.devices[ctx.server] = Device(device_id=str(result.get("device_id", "")), label=label, token_storage=where,
                                              token_expires_at=str(result.get("expires_at", "")), logged_in_at=iso(DEPS.now()))
    ctx.settings.save(ctx.paths)
    lines = [f"Logged in to {ctx.server} as '{label}'.", f"The token is stored in your {'system keyring' if where == 'keyring' else 'private file (' + str(ctx.paths.token_file) + ')'}."]
    if where == "file":
        lines.append("Warning: a plain file is less safe than a keyring. Anyone who can read your files can use the token.")
    if ENV_TOKEN in os.environ:
        lines.append(f"Note: {ENV_TOKEN} is set in your environment and will be used instead of the stored token.")
    waiting = result.get("approval") == "pending"
    if waiting:
        lines.append("This computer now waits for approval by a SpaceBio administrator. Nothing works until then: run `spacebio-satellite status` later to see when it is approved.")
    else:
        lines.append("Next: spacebio-satellite run --dry-run")
    out.result({"logged_in": True, "server": ctx.server, "device_id": result.get("device_id"), "label": label, "token_storage": where,
                "expires_at": result.get("expires_at"), "approval": result.get("approval") or "approved"}, lines)
    return 0


def cmd_logout(args, out):
    ctx = Context(args)
    token, where = ctx.store.get(ctx.server)
    if not token:
        out.result({"logged_in": False, "server": ctx.server}, ["You are not logged in."])
        return 0
    revoked = False
    if not args.local_only:
        try:
            ApiClient(ctx.server, token, sleep=DEPS.sleep, retries=1).revoke()
            revoked = True
        except InvalidToken:
            revoked = True                                     # it was already dead on the server: nothing left to revoke
        except (NetworkError, ApiError) as exc:
            out.warn(f"could not revoke this device on the server ({exc}). The token is removed here; revoke the device on the SpaceBio website too.")
    if where == "env":
        out.warn(f"The token comes from {ENV_TOKEN}; unset it in your shell.")
    else:
        ctx.store.delete(ctx.server)
    ctx.settings.devices.pop(ctx.server, None)
    ctx.settings.save(ctx.paths)
    pending = len(ctx.outbox().pending(ctx.server))
    lines = ["Logged out." + (" This device was revoked on the server." if revoked else "")]
    if pending:
        lines.append(f"{pending} unsent batch(es) remain in the local outbox (spacebio-satellite outbox --clear removes them).")
    out.result({"logged_out": True, "revoked": revoked, "outbox_pending": pending}, lines)
    return 0


def cmd_status(args, out):
    ctx = Context(args)
    api = ctx.api()
    meta = api.meta()
    me = api.me()
    device = ctx.settings.device(ctx.server)
    outbox = ctx.outbox()
    pending = len(outbox.pending(ctx.server))
    totals = outbox.totals(ctx.server)
    latest = meta.get("latest_client_version") or ""
    newer = bool(latest) and parse_version(latest) > parse_version(__version__)
    data = {"server": ctx.server, "client_version": __version__, "api_version": api.api_version, "latest_client_version": latest, "update_available": newer,
            "status": me.get("status"), "tier": me.get("tier"), "trust": me.get("trust"), "points_total": me.get("points_total"), "points_today": me.get("points_today"),
            "points_left": me.get("points_left"), "daily_points": me.get("daily_points"), "tasks_last_hour": me.get("tasks_last_hour"),
            "max_tasks_per_hour": me.get("max_tasks_per_hour"), "focus": me.get("focus") or [], "device": me.get("device") or {"label": device.label}, "approval": (me.get("device") or {}).get("approval") or "approved",
            "token_expires": api.token_expires or (me.get("device") or {}).get("expires_at") or device.token_expires_at, "outbox_pending": pending, "local_totals": totals}
    lines = [
        f"Server        {ctx.server}  (API {api.api_version or '?'})",
        f"Account       {me.get('status')} · tier {me.get('tier')} · trust {me.get('trust')}",
        f"Points        {me.get('points_total')} total · {me.get('points_today')} today · {me.get('points_left')} left of {me.get('daily_points')} daily",
        f"Work          {me.get('tasks_last_hour')} task(s) in the last hour (up to {me.get('max_tasks_per_hour')})",
        f"Focus         {', '.join(me.get('focus') or []) or '(none: any task)'}",
        f"This device   {(me.get('device') or {}).get('label') or device.label or '?'}",
        f"Outbox        {pending} batch(es) waiting to be sent",
        f"Seen locally  {totals['batches']} batch(es): {totals['new']} new, {totals['completed']} completed, {totals['rejected']} rejected",
    ]
    computer = machine_info.detect(ctx.paths.data_dir)
    try:
        plan = machine_info.budget(computer)
    except ValueError:                                          # a bad SPACEBIO_SATELLITE_MAX_* value: show the default; `run` explains the error
        plan = machine_info.budget(computer, str(max(1, computer.cpus // 2)), "50%" if computer.ram_gb else None)
    battery = machine_info.on_battery()
    sent = machine_info.profile(computer, plan)
    needs = {kind: machine_info.missing(need, sent) for kind, need in sorted((meta.get("task_requirements") or {}).items())}
    data.update(machine={**sent, "cpus_total": computer.cpus, "ram_total_gb": computer.ram_gb, "on_battery": battery}, can_run={k: not v for k, v in needs.items()})
    lines.append(f"This machine  {machine_info.describe(computer, plan, battery)}")
    data["vectors_installed"] = vector_work.installed()
    lines.append("Vectors       " + ("ready (the [vectors] extra is installed)" if data["vectors_installed"] else f"not installed; {vector_work.INSTALL_HINT}"))
    data["entities_installed"] = ner_work.installed()
    lines.append("Entities      " + ("ready (the [entities] extra is installed)" if data["entities_installed"] else f"not installed; {ner_work.INSTALL_HINT}"))
    data["expression_installed"] = de_work.installed()
    lines.append("Expression    " + ("ready (the [expression] extra is installed)" if data["expression_installed"] else f"not installed; {de_work.INSTALL_HINT}"))
    lent = me.get("processing") or {}
    data["processing"] = lent
    if lent.get("tasks"):
        cpu = lent.get("cpu_seconds", lent.get("cpu_hours", 0) * 3600)          # servers before 0.5.0 send hours only
        wall = lent.get("wall_seconds", lent.get("wall_hours", 0) * 3600)
        lines.append(f"Lent          {duration(cpu)} of processor time · {duration(wall)} of work in {lent['tasks']} task(s), all your computers")
    if needs:
        lines.append("Can run       " + " · ".join(f"{kind}: {'yes' if not lack else lack}" for kind, lack in needs.items()))
    if newer:
        lines.append(f"A newer version is available: {latest} (you have {__version__}).")
    if data["approval"] == "pending":
        lines.append("This computer is waiting for approval by a SpaceBio administrator. Nothing works until then; ask again later.")
    if me.get("status") == "paused":
        lines.append("Contributions are paused on the website.")
    out.result(data, lines)
    return 0


def _stop_flag():
    """Ctrl-C (or SIGTERM) asks to stop at the next safe point; a second one stops at once."""
    event = threading.Event()
    previous = {}

    def handler(signum, frame):
        if event.is_set():
            raise KeyboardInterrupt
        event.set()
        print("\nStopping after the current step... (press Ctrl-C again to stop now)", file=sys.stderr, flush=True)

    def install():
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                previous[sig] = signal.signal(sig, handler)
            except (ValueError, OSError):                       # not the main thread (tests) or not supported
                pass

    def restore():
        for sig, old in previous.items():
            try:
                signal.signal(sig, old)
            except (ValueError, OSError):
                pass

    return event, install, restore


def cmd_run(args, out):
    ctx = Context(args)
    try:
        duration = parse_duration(args.duration) if args.duration else None
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    if args.max_tasks is not None and args.max_tasks < 1:
        raise UsageError("--max-tasks must be at least 1")
    api = ctx.api()
    auth.check_client_version(api.meta())
    options = RunOptions(duration=duration, max_tasks=args.max_tasks, once=args.once, dry_run=args.dry_run, show_payload=args.show_payload,
                         focus=_split_words(args.focus) or None, focus_only=args.focus_only, skip_sources=_split_words(args.skip_source),
                         wait_verdict=not args.no_wait, max_batch_records=args.max_batch_records,
                         chat=bool(args.chat), chat_only=bool(args.chat_only), ollama=args.ollama or chat_work.DEFAULT_OLLAMA,
                         models=tuple(_split_words(args.model)) or chat_work.DEFAULT_MODELS)
    computer = machine_info.detect(ctx.paths.data_dir)
    try:
        plan = machine_info.budget(computer, args.max_cpu, args.max_ram)
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    options.machine, options.pause_on_battery = machine_info.profile(computer, plan), not (args.allow_battery or os.environ.get(machine_info.ENV_ALLOW_BATTERY) == "1")
    options.vectors = not args.no_vectors and not options.chat_only and vector_work.installed()
    options.expression = not args.no_expression and not options.chat_only and de_work.installed()
    options.entities = not args.no_entities and not options.chat_only and ner_work.installed()
    options.fetch = not args.no_fetch and not options.chat_only
    options.raw_reads = bool(args.raw_reads) and not options.chat_only
    options.raw_reads_max_gb = args.raw_reads_max_gb or quant_work.DEFAULT_MAX_GB
    options.data_dir = str(ctx.paths.data_dir)
    if options.raw_reads and not quant_work.supported():
        raise UsageError(f"--raw-reads needs macOS or Linux (the toolbox has no build for {quant_work.platform_key()}; on Windows use WSL)")
    options.amplicon = bool(args.amplicon) and not options.chat_only
    options.amplicon_max_gb = args.amplicon_max_gb or amplicon_work.DEFAULT_MAX_GB
    if options.amplicon and not amplicon_work.supported():
        raise UsageError(f"--amplicon needs macOS or Linux (the toolbox has no build for {quant_work.platform_key()}; on Windows use WSL)")
    options.metagenome = bool(args.metagenome) and not options.chat_only
    options.metagenome_max_gb = args.metagenome_max_gb or metagenome_work.DEFAULT_MAX_GB
    if options.metagenome and not metagenome_work.supported():
        raise UsageError(f"--metagenome needs macOS or Linux (the toolbox has no build for {quant_work.platform_key()}; on Windows use WSL)")
    options.kraken = bool(args.kraken) and not options.chat_only
    if options.kraken and not metagenome_work.supported():
        raise UsageError(f"--kraken needs macOS or Linux (the toolbox has no build for {quant_work.platform_key()}; on Windows use WSL)")
    options.assemble = bool(args.assemble) and not options.chat_only
    if options.assemble and not assemble_work.supported():
        raise UsageError(f"--assemble needs macOS or Linux (the toolbox has no build for {quant_work.platform_key()}; on Windows use WSL)")
    options.chipseq = bool(args.chipseq) and not options.chat_only
    if options.chipseq and not chipseq_work.supported():
        raise UsageError(f"--chipseq needs macOS or Linux (the toolbox has no build for {quant_work.platform_key()}; on Windows use WSL)")
    options.mirna = bool(args.mirna) and not options.chat_only
    if options.mirna and not mirna_work.supported():
        raise UsageError(f"--mirna needs macOS or Linux (the toolbox has no build for {quant_work.platform_key()}; on Windows use WSL)")
    options.methylation = bool(args.methylation) and not options.chat_only
    if options.methylation and not methyl_work.supported():
        raise UsageError(f"--methylation needs macOS or Linux (the toolbox has no build for {quant_work.platform_key()}; on Windows use WSL)")
    options.proteomics = bool(args.proteomics) and not options.chat_only
    options.proteomics_max_gb = args.proteomics_max_gb or proteome_work.DEFAULT_MAX_GB
    if options.proteomics and not proteome_work.supported():
        raise UsageError(f"--proteomics needs a Mac with an Apple chip or Linux on x86 (the toolbox has no build for {quant_work.platform_key()}; on Windows use WSL)")
    if options.proteomics:
        out.say("Proteomics: on. Thermo raw files are read with RawFileReader reading tool. Copyright (c) 2016 by Thermo Fisher Scientific, Inc. All rights reserved (its licence comes with the ThermoRawFileParser package).")
    options.metabolomics = bool(args.metabolomics) and not options.chat_only
    options.metabolomics_max_gb = args.metabolomics_max_gb or metabolome_work.DEFAULT_MAX_GB
    if options.metabolomics and not metabolome_work.supported():
        raise UsageError(f"--metabolomics needs macOS 14 or later, or Linux on x86 (OpenMS has no build for this {quant_work.platform_key()} system; on Windows use WSL)")
    if options.metabolomics and not options.proteomics:
        out.say("Metabolomics: on. Thermo raw files are read with RawFileReader reading tool. Copyright (c) 2016 by Thermo Fisher Scientific, Inc. All rights reserved (its licence comes with the ThermoRawFileParser package).")
    options.single_cell = bool(args.single_cell) and not options.chat_only
    options.single_cell_max_gb = args.single_cell_max_gb or singlecell_work.DEFAULT_MAX_GB
    if options.single_cell and not singlecell_work.supported():
        raise UsageError(f"--single-cell needs macOS or Linux (the toolbox has no build for {quant_work.platform_key()}; on Windows use WSL)")
    options.isolates = bool(args.isolates) and not options.chat_only
    if options.isolates and not isolate_work.supported():
        raise UsageError(f"--isolates needs macOS or Linux on x86 (Bakta has no build for {quant_work.platform_key()}; on Windows use WSL)")
    machine_info.apply_threads(plan.threads)
    if not args.no_nice:
        machine_info.lower_priority()
    out.say(f"Using up to {plan.threads} of {computer.cpus} cores" + (f" and {plan.ram_gb:g} GB of memory" if plan.ram_gb else "") + " (change with --max-cpu and --max-ram).")
    if options.vectors:
        out.say("Meaning-search vectors: on (the papers' vectors come before new searches; turn off with --no-vectors).")
    elif not args.no_vectors and not options.chat_only:
        out.say(f"Meaning-search vectors: off; to lend this computer for them too, {vector_work.INSTALL_HINT}.")
    if options.entities:
        out.say("Entities: on (genes, species, drugs and diseases are read in papers here; turn off with --no-entities).")
    elif not args.no_entities and not options.chat_only:
        out.say(f"Entities: off; to lend this computer for them too, {ner_work.INSTALL_HINT}.")
    if options.expression:
        out.say("Gene expression: on (studies that published only counts are compared with DESeq2 here; turn off with --no-expression).")
    elif not args.no_expression and not options.chat_only:
        out.say(f"Gene expression: off; to lend this computer for it too, {de_work.INSTALL_HINT}.")
    if options.raw_reads:
        out.say(f"Raw reads: on (runs of up to {options.raw_reads_max_gb:g} GB are streamed from ENA/OSDR into Salmon, never stored; change with --raw-reads-max-gb).")
    if options.chat or options.chat_only:
        try:
            chat_work.local_url(options.ollama)
        except chat_work.ChatRefused as exc:
            raise UsageError(str(exc)) from exc
    if options.dry_run and options.max_tasks is None:
        options.max_tasks = 1
    if not options.dry_run and options.max_tasks is None and duration is None and not options.once:
        out.say("No limit given: working until you press Ctrl-C. (Use --for 30m or --max-tasks 5 to stop by itself.)")
    event, install, restore = _stop_flag()
    runner = Runner(api, ctx.outbox(), ctx.server, out, sleep=DEPS.sleep, clock=DEPS.clock, now=DEPS.now, stop=event.is_set)
    install()
    error = None
    began = DEPS.clock()
    try:
        runner.run(options)
    except KeyboardInterrupt:
        runner.stats.stopped_reason = "interrupted"
    except SatelliteError as exc:                               # still tell the person what was done before it failed
        runner.stats.stopped_reason = "error"
        error = exc
    finally:
        restore()
    done = runner.stats
    elapsed = DEPS.clock() - began
    lines = [f"Done ({done.stopped_reason or 'finished'}) in {human_duration(elapsed)}: {done.tasks} task(s), {done.new} new paper(s), {done.completed} completed, +{done.points} points"
             + (f", {done.rejected} rejected" if done.rejected else "") + (f", {done.chats} answer(s) written for SpaceBio" if done.chats else "") + (f", vectors for {done.vectors} paper(s)" if done.vectors else "") + (f", {done.comparisons} gene expression comparison(s)" if done.comparisons else "") + (f", entities of {done.entity_papers} paper(s)" if done.entity_papers else "") + (f", {done.fetched} slow request(s) for SpaceBio" if done.fetched else "") + (f", {done.runs_quantified} sequencing run(s) quantified" if done.runs_quantified else "") + (f", {done.amplicon_tables} amplicon table(s) made" if done.amplicon_tables else "") + (f", {done.metagenome_profiles} shotgun sample(s) profiled" if done.metagenome_profiles else "")]
    out.result({"done": error is None, **done.as_dict(), "elapsed_s": int(elapsed), "dry_run": options.dry_run}, lines)
    if error is not None:
        raise error
    return 130 if done.stopped_reason == "interrupted" else 0


def cmd_focus(args, out):
    ctx = Context(args)
    api = ctx.api()
    if args.clear and args.keywords:
        raise UsageError("Give keywords or --clear, not both.")
    if args.clear or args.keywords:
        words = [] if args.clear else _split_words(args.keywords)
        me = api.set_focus(words)
    else:
        me = api.me()
    focus = me.get("focus") or []
    out.result({"focus": focus}, [f"Focus: {', '.join(focus)}" if focus else "Focus: none (you get any task). Example: spacebio-satellite focus radiation microgravity"])
    return 0


def cmd_outbox(args, out):
    ctx = Context(args)
    outbox = ctx.outbox()
    pending = outbox.pending(ctx.server)
    if args.clear:
        if pending and not args.yes:
            if not sys.stdin.isatty():
                raise UsageError("Add --yes to confirm: the unsent batches would be lost (their tasks will be offered again later).")
            if input(f"Remove {len(pending)} unsent batch(es)? [y/N] ").strip().lower() != "y":
                out.say("Nothing removed.")
                return 0
        removed = outbox.clear(ctx.server)
        out.result({"removed": removed}, [f"Removed {removed} batch(es)."])
        return 0
    if args.flush:
        api = ctx.api()
        runner = Runner(api, outbox, ctx.server, out, sleep=DEPS.sleep, clock=DEPS.clock, now=DEPS.now)
        runner.flush_outbox(RunOptions())
        pending = outbox.pending(ctx.server)
        lines = [f"Accepted {runner.stats.batches} batch(es); {len(pending)} still waiting."]
        out.result({"accepted": runner.stats.batches, "pending": len(pending)}, lines)
        return 0
    rows = [{"task_id": p["task_id"], "source": p["source"], "keyword": p["keyword"], "records": p["records"], "created_at": p["created_at"], "sent": bool(p["batch_id"]),
             "attempts": p["attempts"], "last_error": p["last_error"]} for p in pending]
    lines = [f"{len(rows)} batch(es) waiting to be sent." if rows else "The outbox is empty."]
    lines += [f"  task {r['task_id']} · {r['source']} · {r['keyword']} · {r['records']} records · {'sent, waiting verdict' if r['sent'] else 'not sent'}"
              + (f" · last error: {r['last_error']}" if r["last_error"] else "") for r in rows]
    if rows:
        lines.append("Send them now with: spacebio-satellite outbox --flush")
    out.result({"pending": rows}, lines)
    return 0


def cmd_history(args, out):
    ctx = Context(args)
    rows = ctx.outbox().history(ctx.server, args.n)
    lines = [f"{r['at']}  {r['status']:<9} {r['source']:<9} {r['keyword'][:24]:<24} new {r['new']:<4} completed {r['completed']:<4} +{r['points']}" + (f"  ({r['reason']})" if r["reason"] else "")
             for r in rows] or ["No batches yet."]
    out.result({"history": rows}, lines)
    return 0


def cmd_contributions(args, out):
    """What this account put into SpaceBio, paper by paper: the same list as the website's "What you added" page."""
    ctx = Context(args)
    kind = "new" if args.new else "completed" if args.completed else ""
    answer = ctx.api().contributions(kind=kind, page=args.page, limit=args.limit)
    totals = answer.get("summary") or {}
    items = answer.get("items") or []
    lines = [f"You added {totals.get('new', 0)} new paper(s) and completed {totals.get('completed', 0)} · {totals.get('points', 0)} points in total."]
    if not items:
        lines.append("Nothing in this list yet." if answer.get("total") == 0 else f"No page {answer.get('page')}: there are {answer.get('pages')}.")
    for item in items:
        label = "new      " if item.get("kind") == "new" else "completed"
        title = (item.get("title") or item.get("article_id") or "?").replace("\n", " ")
        where = ", ".join(x for x in (item.get("journal"), item.get("year")) if x)
        gone = "  (not found in the library by this identifier)" if item.get("in_library") is False else ""
        lines.append(f"{str(item.get('at', ''))[:16].replace('T', ' ')}  {label} +{item.get('points', 0):<3} {title[:110]}" + (f"  [{where}]" if where else "") + gone)
        if item.get("url"):
            lines.append(f"{'':27}{item['url']}")
    if answer.get("pages", 1) > answer.get("page", 1):
        lines.append(f"Page {answer.get('page')} of {answer.get('pages')}. Next: spacebio-satellite contributions --page {answer.get('page', 1) + 1}")
    out.result(answer, lines)
    return 0


def cmd_privacy(args, out):
    out.result({"privacy": privacy_lines()}, privacy_lines())
    return 0


def cmd_version(args, out):
    out.result({"version": __version__, "task_kinds": list(TASK_KINDS), "record_schemas": list(RECORD_SCHEMAS), "python": platform.python_version()}, [f"spacebio-satellite {__version__}"])
    return 0


def cmd_doctor(args, out):
    ctx = Context(args)
    checks = []

    def add(name, state, detail):
        checks.append({"check": name, "state": state, "detail": detail})

    add("python", "ok" if sys.version_info >= (3, 10) else "fail", platform.python_version())
    add("keyring", "ok" if keyring_is_secure() else "warn", keyring_description() + ("" if keyring_is_secure() else " (not secure: login will ask for --allow-plaintext-token)"))
    for label, path in (("config folder", ctx.paths.config_dir), ("data folder", ctx.paths.data_dir)):
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".write-test"
            probe.write_text("x")
            probe.unlink()
            add(label, "ok", str(path))
        except OSError as exc:
            add(label, "fail", f"{path}: {exc}")
    api = ctx.api(authed=False)
    meta = None
    try:
        meta = api.meta()
        add("server", "ok", f"{ctx.server} (API {api.api_version or meta.get('api_version')})")
    except (NetworkError, ApiError) as exc:
        add("server", "fail", f"{ctx.server}: {exc}")
    if meta:
        minimum = meta.get("min_client_version") or "0.0.0"
        add("version", "ok" if parse_version(__version__) >= parse_version(minimum) else "fail", f"you have {__version__}, the server needs {minimum} or newer")
        latest = meta.get("latest_client_version")
        if latest and parse_version(latest) > parse_version(__version__):
            add("update", "warn", f"version {latest} is available")
        server_time = parse_iso(meta.get("server_time"))
        if server_time:
            skew = abs((DEPS.now() - server_time).total_seconds())
            add("clock", "ok" if skew < 300 else "warn", f"{int(skew)} s apart from the server" + ("" if skew < 300 else " (fix your clock: leases depend on it)"))
    token, where = ctx.store.get(ctx.server)
    if not token:
        add("login", "warn", "not logged in (spacebio-satellite login)")
    else:
        try:
            me = ApiClient(ctx.server, token, sleep=DEPS.sleep, retries=1).me()
            add("login", "ok", f"{me.get('status')} · token from {where}")
            expires = parse_iso(ctx.settings.device(ctx.server).token_expires_at)
            if expires and (expires - DEPS.now()).days < 14:
                add("token", "warn", f"expires in {max(0, (expires - DEPS.now()).days)} day(s); it renews while you use it")
        except InvalidToken:
            add("login", "fail", "the stored token is not valid any more (spacebio-satellite login)")
        except (NetworkError, ApiError) as exc:
            add("login", "warn", f"could not check the token: {exc}")
    keys = [name for name in ("NCBI_API_KEY", "OPENALEX_API_KEY") if os.environ.get(name)]
    add("your API keys", "ok", ", ".join(keys) + " (used only for requests to that database)" if keys else "none set (optional; OpenAlex asks for a free key)")
    try:
        add("outbox", "ok", f"{len(ctx.outbox().pending(ctx.server))} batch(es) waiting")
    except Exception as exc:                                    # a damaged outbox file deserves a clear message
        add("outbox", "fail", str(exc))
    marks = {"ok": "ok  ", "warn": "WARN", "fail": "FAIL"}
    out.result({"checks": checks}, [f"[{marks[c['state']]}] {c['check']:<14} {c['detail']}" for c in checks])
    return 1 if any(c["state"] == "fail" for c in checks) else 0


COMMANDS = {"login": cmd_login, "logout": cmd_logout, "status": cmd_status, "run": cmd_run, "focus": cmd_focus, "outbox": cmd_outbox, "history": cmd_history,
            "contributions": cmd_contributions, "privacy": cmd_privacy, "doctor": cmd_doctor, "version": cmd_version}


# ==================================================================================================== parser
def _common(parser, suppress):
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument("--server", metavar="URL", default=default, help="SpaceBio server (default: the one you logged in to, or the SPACEBIO_SATELLITE_URL variable)")
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS if suppress else False, help="print results and events as JSON lines (for scripts)")
    parser.add_argument("-q", "--quiet", action="store_true", default=argparse.SUPPRESS if suppress else False, help="print only warnings and errors")
    parser.add_argument("-v", "--verbose", action="count", default=argparse.SUPPRESS if suppress else 0, help="print debugging details")


def build_parser():
    parser = argparse.ArgumentParser(prog="spacebio-satellite", description=DESCRIPTION, epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"spacebio-satellite {__version__}")
    _common(parser, suppress=False)
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    def add(name, help_text):
        p = sub.add_parser(name, help=help_text, description=help_text)
        _common(p, suppress=True)
        return p

    p = add("login", "connect this computer to your SpaceBio account (you approve in your browser)")
    p.add_argument("--label", help="a name for this computer, shown in your devices list")
    p.add_argument("--no-browser", action="store_true", help="do not open the browser; just show the address and code")
    p.add_argument("--allow-plaintext-token", action="store_true", help="if no secure keyring exists, keep the token in a private file (less safe)")

    p = add("logout", "disconnect: revoke this device on the server and delete the local token")
    p.add_argument("--local-only", action="store_true", help="only delete the local token; do not contact the server")

    add("status", "your account, points, limits and the local outbox")

    p = add("run", "work: claim tasks, search the databases, send the papers")
    p.add_argument("--for", dest="duration", metavar="TIME", help="work for this long, then stop (30m, 2h, 1h30m). No new task starts after it.")
    p.add_argument("--max-tasks", type=int, metavar="N", help="stop after N tasks")
    p.add_argument("--once", action="store_true", help="ask once for work; stop even if there is nothing to do")
    p.add_argument("--dry-run", action="store_true", help="fetch and clean one task but send nothing and lease nothing")
    p.add_argument("--show-payload", action="store_true", help="with --dry-run, print the exact batch that would be sent")
    p.add_argument("--focus", action="append", metavar="WORDS", help="prefer tasks about these keywords (comma separated; repeatable)")
    p.add_argument("--focus-only", action="store_true", help="take nothing outside --focus")
    p.add_argument("--skip-source", action="append", metavar="SOURCE", help="never take tasks for this database (europepmc, pubmed, crossref, openalex)")
    p.add_argument("--no-wait", action="store_true", help="do not wait for the verdict after sending (collected on the next run)")
    p.add_argument("--max-batch-records", type=int, metavar="N", help="send at most N records per batch (the server's limit still applies)")
    p.add_argument("--max-cpu", metavar="N|P%", help="cores the work may use: a number (4) or a share (50%%); default half (or SPACEBIO_SATELLITE_MAX_CPU)")
    p.add_argument("--max-ram", metavar="GB|P%", help="memory the work may use: gigabytes (8, 8G) or a share (50%%); default half (or SPACEBIO_SATELLITE_MAX_RAM)")
    p.add_argument("--allow-battery", action="store_true", help="keep working on battery (by default a laptop waits until it is plugged in; or SPACEBIO_SATELLITE_ALLOW_BATTERY=1)")
    p.add_argument("--no-fetch", action="store_true", help="do not make requests to public research databases for SpaceBio (astronauts' flights, the weekly collections)")
    p.add_argument("--no-entities", action="store_true", help="do not read the entities of papers even when the [entities] extra is installed")
    p.add_argument("--no-expression", action="store_true", help="do not compute gene expression comparisons even when the [expression] extra is installed")
    p.add_argument("--raw-reads", action="store_true", help="also quantify raw sequencing reads with Salmon (studies that published only FASTQ files): large downloads, so off by default")
    p.add_argument("--amplicon", action="store_true", help="also make 16S/ITS microbiome tables with DADA2 (amplicon studies that published only their reads): large downloads, so off by default")
    p.add_argument("--metagenome", action="store_true", help="also profile shotgun metagenomics samples with MetaPhlAn 4 (studies that published only their reads): needs about 24 GB of memory and 40 GB of disk, so off by default")
    p.add_argument("--kraken", action="store_true", help="also profile shotgun metagenomics samples with Kraken2 (GeneLab's lighter method): needs about 12 GB of memory and 20 GB of disk, so off by default")
    p.add_argument("--assemble", action="store_true", help="also assemble microbial isolates from their raw reads with fastp and SPAdes (about 2 GB of reads per task, 12 GB of memory, 25 GB of disk, half an hour to two hours of work), so off by default")
    p.add_argument("--chipseq", action="store_true", help="also align ChIP-seq, CUT&RUN and CUT&Tag reads with fastp and bowtie2 (where proteins and histone marks sit on the genome; studies that published only their reads): about 8 GB of memory, 15 GB of disk, up to 2 GB of reads per task, so off by default")
    p.add_argument("--mirna", action="store_true", help="also count the microRNAs of small RNA-seq samples (studies that published only their reads): about 4 GB of memory, 5 GB of disk, a download of about 0.25 GB per task, so off by default")
    p.add_argument("--methylation", action="store_true", help="also count the DNA methylation of bisulfite sequencing runs with Trim Galore and Bismark (studies that published only their reads): about 16 GB of memory, 60 GB of disk, several GB of reads per task, hours of work, so off by default")
    p.add_argument("--proteomics", action="store_true", help="also find and measure the proteins of mass spectrometry studies from their raw files with Sage and MS2Rescore (one whole study per task): about 16 GB of memory, 50 GB of disk, several GB of raw files per task, up to a few hours of work, so off by default; on a Mac it needs an Apple chip and Rosetta. The raw files are read with Thermo Fisher's RawFileReader, under Thermo's own licence")
    p.add_argument("--proteomics-max-gb", type=float, metavar="GB", help=f"the largest study to download for --proteomics (default {proteome_work.DEFAULT_MAX_GB:g} GB; deleted after each task)")
    p.add_argument("--metabolomics", action="store_true", help="also find and measure the metabolites of LC-MS studies from their files with OpenMS, and compare their fragment spectra with MassBank (one whole study per task): about 8 GB of memory, 25 GB of disk, one to ten GB of files per task, so off by default; needs macOS 14 or later, or Linux on x86. Thermo raw files are read with Thermo Fisher's RawFileReader, under Thermo's own licence")
    p.add_argument("--metabolomics-max-gb", type=float, metavar="GB", help=f"the largest study to download for --metabolomics (default {metabolome_work.DEFAULT_MAX_GB:g} GB; deleted after each task)")
    p.add_argument("--single-cell", action="store_true", help="also group the cells of single-cell RNA-seq studies and name their types with scanpy, from the count matrices their authors published (one study or one tissue per task): about 12 GB of memory, 8 GB of disk, usually under 0.5 GB of matrices per task (up to 4 GB), some minutes of work, so off by default")
    p.add_argument("--single-cell-max-gb", type=float, metavar="GB", help=f"the largest study to download for --single-cell (default {singlecell_work.DEFAULT_MAX_GB:g} GB; deleted after each task)")
    p.add_argument("--isolates", action="store_true", help="also annotate assembled isolate genomes (microbes from the ISS and spacecraft clean rooms) with Bakta and screen them for resistance genes with AMRFinderPlus: about 4 GB of memory, a 1.5 GB database kept on disk, tasks of a few minutes, so off by default")
    p.add_argument("--metagenome-max-gb", type=float, metavar="GB", help=f"the largest sample to download for --metagenome, --kraken, --chipseq, --mirna and --methylation (default {metagenome_work.DEFAULT_MAX_GB:g} GB; deleted after each task)")
    p.add_argument("--amplicon-max-gb", type=float, metavar="GB", help=f"the largest study to download for --amplicon (default {amplicon_work.DEFAULT_MAX_GB:g} GB; deleted after each task)")
    p.add_argument("--raw-reads-max-gb", type=float, metavar="GB", help=f"the largest run to download (default {quant_work.DEFAULT_MAX_GB:g} GB; the reads are streamed, not stored)")
    p.add_argument("--no-vectors", action="store_true", help="do not compute meaning-search vectors of papers even when the [vectors] extra is installed")
    p.add_argument("--no-nice", action="store_true", help="do not lower this program's priority (by default your own work on the computer comes first)")
    p.add_argument("--chat", action="store_true", help="also write for SpaceBio with your local Ollama (scripts of videos and posts; administrators' computers only)")
    p.add_argument("--chat-only", action="store_true", help="only that: no paper searches (keep it running and SpaceBio's jobs get their scripts)")
    p.add_argument("--ollama", metavar="URL", help=f"your Ollama address, on this computer (default {chat_work.DEFAULT_OLLAMA})")
    p.add_argument("--model", action="append", metavar="NAME", help=f"models SpaceBio may ask for (default {', '.join(chat_work.DEFAULT_MODELS)}; comma separated; repeatable)")

    p = add("focus", "show or set the topics you prefer (kept on your account)")
    p.add_argument("keywords", nargs="*", help="keywords to prefer, for example: radiation microgravity")
    p.add_argument("--clear", action="store_true", help="remove your focus")

    p = add("outbox", "batches saved locally and not yet confirmed")
    p.add_argument("--flush", action="store_true", help="send them (or collect their verdict) now")
    p.add_argument("--clear", action="store_true", help="throw them away")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")

    p = add("history", "what the core decided about your recent batches")
    p.add_argument("-n", type=int, default=20, help="how many lines (default 20)")

    p = add("contributions", "the papers you added to SpaceBio, with title, link and points")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--new", action="store_true", help="only papers that SpaceBio did not have")
    group.add_argument("--completed", action="store_true", help="only papers SpaceBio had, that your record completed")
    p.add_argument("--limit", type=int, default=20, help="how many per page (default 20, up to 200)")
    p.add_argument("--page", type=int, default=1, help="which page (default 1: the newest)")

    add("privacy", "what leaves your computer")
    add("doctor", "check your setup: python, keyring, server, version, login, clock")
    add("version", "show the version")
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:                                   # argparse exits by itself for --help, --version and usage errors
        return int(exc.code or 0)
    if not args.command:
        parser.print_help()
        return 2
    out = Output(json_mode=args.json, quiet=args.quiet, verbose=args.verbose)
    try:
        return COMMANDS[args.command](args, out)
    except SatelliteError as exc:
        out.error(str(exc), exc.hint)
        return exc.exit_code
    except KeyboardInterrupt:
        out.error("Interrupted.")
        return 130
    except BrokenPipeError:                                     # `... | head`
        return 0


if __name__ == "__main__":           # pragma: no cover
    sys.exit(main())
