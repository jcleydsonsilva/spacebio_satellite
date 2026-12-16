> Mirror of the contract owned by the SpaceBio core (`contrib/SATELLITE_API.md` in the core repository). If the two differ, the core wins: open an issue here.

# SpaceBio Satellite API, contract v1 (implemented in the core: see section 11 for what the implementation adds)

A **satellite** is a small program (`spacebio_satellite`, open source, its own repository) that a community member runs on their own computer. It asks the core for a piece of work, does the heavy part locally (searching public databases), and sends back the result. The core never trusts it.

This document is the contract between the two. The core repository owns it; the satellite repository follows it. Anything not written here is not promised.

## 0. Principles

1. **One door, one brain.** The satellite is a new *transport* for what `contrib` already does (`tasks.claim` to hand out work, `pipeline.process` to clean, deduplicate, verify, score and pay). Same tasks, same records, same ledger, same ranking as the browser. No second set of rules.
2. **The server decides, the client runs.** The core builds the exact request (`tasks.build_request`); the client only executes it against the hosts the task lists. The client never decides relevance, duplicates, points or trust.
3. **A satellite can only add.** It proposes records. It can never delete, merge, edit existing papers, or publish. Anything destructive (relevance cleanup with its 3% cap, dedupe with its 15% cap, the 3D map, social posts) stays in the core.
4. **Limits are data, not constants.** Sizes, delays, quotas and lease times travel in responses, so they change without a new client.
5. **Additive evolution.** Within `v1` the server only adds optional fields; clients ignore fields they do not know. Breaking changes mean `/v2/`.
6. **Nothing personal leaves the machine** except the token and public paper records (see section 9).

## 1. Conventions

* Base URL: `https://<host>/api/satellite/v1/`. HTTPS only. JSON, UTF-8. Request bodies may be gzip (`Content-Encoding: gzip`); the *decompressed* size is limited.
* Every request carries `User-Agent: spacebio-satellite/<version> (<os family>)` and `X-Satellite-Client: <version>`. Nothing else about the machine (no hostname, user name, paths, IP is not stored).
* Authentication: `Authorization: Bearer <token>` on everything except `GET /` and the two `device/` calls. **Cookies and CSRF are not accepted on this API** (a browser session must never reach it).
* Time: ISO 8601 UTC. IDs: integers for tasks, UUID strings for batches.
* Every response carries `X-Satellite-API: 1.<minor>`.

### Errors

Always HTTP status plus one body shape:

```json
{"error": {"code": "task_not_yours_or_expired", "message": "Human readable, English.", "retry_after": 30, "details": {}}}
```

| Status | `code` | Meaning |
|---|---|---|
| 400 | `bad_request` | Not JSON, wrong types |
| 401 | `invalid_token` | Missing, unknown, expired or revoked token |
| 403 | `not_consented` | Consent withdrawn or outdated: reopen the device page |
| 403 | `suspended` | Account suspended (3 strikes); do not retry |
| 403 | `insufficient_scope` | Token lacks the scope |
| 403 | `pending_approval` | The computer is connected but an administrator has not approved it yet (only when the server requires approval). Only `GET /me` and `POST /device/revoke` work until then |
| 409 | `task_not_yours_or_expired` | Lease expired or task belongs to another device |
| 404 | `not_found` | Unknown batch or task (also for another device's batch) |
| 409 | `duplicate_batch` | Same `client_batch_id` already received; `details` is `{"batch_id": "...", "status": "..."}` of the original |
| 413 | `too_large` | Over the advertised size limit |
| 422 | `invalid_payload` | Structurally valid JSON, unusable content (`details` lists the fields) |
| 426 | `upgrade_required` | Client older than `min_client_version`; `details.latest` says what to install |
| 429 | `rate_limited` | `Retry-After` header and `retry_after` field in seconds |
| 503 | `unavailable` | Try later; the task, if any, was given back without blame |

## 2. Endpoints

| Method and path | Auth | Purpose |
|---|---|---|
| `GET /` | none | API meta: versions, limits, consent version, embedding model |
| `POST /device/code` | none | Start the browser login (device flow) |
| `POST /device/token` | none | Poll until the person approved; returns the token |
| `GET /me` | token | Who am I: status, tier, quotas, points, focus |
| `PATCH /me` | token | Change `focus` only (everything else is done on the website) |
| `POST /tasks/claim` | token | Lease one or more tasks |
| `POST /tasks/{id}/heartbeat` | token | Extend a lease |
| `POST /tasks/{id}/release` | token | Give a task back (no blame) |
| `POST /tasks/{id}/batches` | token | Send the result of a task |
| `GET /batches/{batch_id}` | token | The server's verdict (optionally waits) |
| `POST /device/revoke` | token | This device deletes its own token |

Website pages (not API): `/satellite/` (explanation, consent, my devices, revoke, focus, my contributions), `/satellite/activate/` (where the code is typed).

### 2.1 `GET /` (meta)

```json
{
  "api_version": "1.0",
  "min_client_version": "0.1.0",
  "latest_client_version": "0.1.0",
  "server_time": "2026-11-23T01:00:00Z",
  "consent_version": 1,
  "task_kinds": ["harvest/1"],
  "record_schemas": ["paper/1"],
  "task_requirements": {"harvest/1": {"cpus": 1, "ram_gb": 0.5, "disk_free_gb": 0.5}, "chat/1": {"cpus": 4, "ram_gb": 12, "disk_free_gb": 1}},
  "embedding": {"model": "<MODEL_NAME>", "revision": "<pinned>", "dim": 768}
}
```

`embedding` is advertised from v1 so clients can cache it, but no vector task exists until phase 2 (section 7).

### 2.2 Login: device flow (RFC 8628 shape)

The account uses Google sign-in, so there is no password for the client to send. The person approves in the browser instead.

```
POST /device/code
{"client_name": "spacebio-satellite", "client_version": "0.1.0", "device_label": "Home laptop"}
→ 200 {"device_code": "<opaque, 32 bytes>", "user_code": "WDJB-MJHT",
       "verification_uri": "https://<host>/satellite/activate/",
       "verification_uri_complete": "https://<host>/satellite/activate/?code=WDJB-MJHT",
       "expires_in": 600, "interval": 5}
```

Since 0.5.0 the program also sends, optionally, `"machine"` (the same rounded object as a claim, 2.4) and `"capabilities"` (the kinds it can run, for example `["embed/1", "harvest/1"]`). The core keeps only known keys and kinds, shows them on the approval page ("Computer", "Can do") and copies them to the new device, so each device is stored with the computer it was connected from. Both stay optional: an older program logs in as before.

The person opens the page (already signed in with Google), sees the consent text (section 9), optionally edits the device name and approves. Then:

```
POST /device/token  {"device_code": "..."}
→ 400 {"error": {"code": "authorization_pending"}}      keep polling every `interval` s
→ 400 {"error": {"code": "slow_down"}}                  add 5 s to the interval
→ 400 {"error": {"code": "access_denied"}}              the person refused
→ 400 {"error": {"code": "expired_token"}}              start again
→ 200 {"access_token": "sbs_...", "token_type": "Bearer", "expires_at": "2027-02-21T00:00:00Z", "approval": "approved",
       "scopes": ["harvest:run"], "device_id": "uuid"}
```

Token facts:
* Format `sbs_` + 43 base64url characters (256 random bits). The prefix lets secret scanners find leaks.
* The server stores only a hash and the first 8 characters. **Shown once.**
* One token per device; scopes are fixed per token. v1 has one scope: `harvest:run`.
* Lifetime 90 days, **sliding**: each authenticated day extends it (`X-Satellite-Token-Expires` header). Idle devices expire by themselves.
* The client keeps it in the OS keyring. If no secure keyring exists it must say so and refuse to write a plaintext file unless the person passes an explicit flag (and then the file is mode 0600).
* The person can revoke any device on `/satellite/`; an admin can revoke any device or suspend the account on `/manage/automation/`.

### 2.3 `GET /me`

```json
{
  "status": "active",
  "tier": "newcomer",
  "trust": 4,
  "points_total": 120, "points_today": 30, "daily_points": 10000, "points_left": 9970,
  "tasks_last_hour": 2, "max_tasks_per_hour": 30,
  "focus": ["radiation", "microgravity"],
  "device": {"id": "uuid", "label": "Home laptop", "created_at": "...", "expires_at": "...", "approval": "approved"},
  "limits": {"claim_min_interval_s": 4, "max_tasks_per_claim": 1, "max_body_bytes": 2000000, "max_records_per_batch": 1000}
}
```

`device.approval` is `approved | pending` (`pending` while an administrator has not approved this computer; also returned as `approval` by `POST /device/token`). `status` is `active | paused | suspended | consent_needed`. Pausing is done on the website. A paused account gets `200` with `tasks: []` and `reason: "paused"` from `claim`, so a long-running satellite just waits; `403 not_consented` is only for withdrawn or outdated consent.

### 2.3b `GET /contributions`: what the person added

`GET /contributions?kind=new|completed&page=1&limit=50` (scope `harvest:run`; a computer still waiting for approval gets `403 pending_approval`). The papers this person's work put into the database, newest first: the ones that were **new** to SpaceBio and the ones it already had but that the record **completed** with missing information. It is the same list as the website's "What you added" page (`/contribute/mine/`, with a CSV download), for the browser and for satellites alike, and only the person sees it.

```json
{"summary": {"new": 114, "completed": 64, "tasks": 30, "points": 800, "first_at": "2026-11-23T01:10:00Z", "last_at": "2026-11-25T03:47:00Z"},
 "kind": "all", "page": 1, "pages": 4, "total": 178,
 "items": [{"at": "2026-11-25T03:47:12Z", "kind": "new", "points": 10, "article_id": "10.1038/s41526-026-00612-1",
            "title": "...", "doi": "10.1038/...", "pmid": "", "journal": "npj Microgravity", "year": "2026", "source": "EuropePMC",
            "url": "https://doi.org/10.1038/...", "in_library": true}]}
```

`limit` is 1 to 200 (default 50) and `page` starts at 1; anything else is `422 invalid_payload`. A page past the end has no `items`. A paper that cannot be found by its identifier any more (merged with another record, or removed) keeps its row with `in_library: false` and empty paper data. `points` can be `0` for a paper added after the daily points limit was reached: it still counts as added. Nothing here can change anything: the list is read only.

### 2.4 Claim, heartbeat, release

```
POST /tasks/claim
{"capabilities": ["harvest/1"], "focus": ["radiation"], "focus_only": false,
 "skip_sources": ["openalex"], "max_tasks": 1, "dry_run": false,
 "machine": {"cpus": 5, "ram_gb": 16.0, "cpus_total": 10, "ram_total_gb": 32.0, "disk_free_gb": 412.0, "gpu": "mps"}}
```

* `capabilities`: task kinds this client can run. The server never hands out a kind the client did not list. A client that meets an unknown `kind` anyway must release it with `reason: "unsupported_kind"`.
* `focus`: keywords the person prefers (overrides the profile for this call). `focus_only: false` means "prefer, but take anything"; `true` means "nothing else".
* `skip_sources`: sources the client could not reach lately (same idea as the browser's `skip`).
* `machine` (optional, section 11c): the budget the person allows this computer to use. The server only hands out kinds whose `task_requirements` fit it. Absent (clients before 0.4.0): nothing is filtered.
* `dry_run: true` returns what *would* be handed out, **without a lease**, without counting against any limit (`lease_until` is `null`). The client's own dry run then fetches and cleans locally and prints what it would send, but sends nothing: the server has no "dry submit".

```json
{"tasks": [{
   "id": 8123, "kind": "harvest/1", "pipeline": "Papers end to end",
   "lease_until": "2026-11-23T01:15:00Z", "max_lease_until": "2026-11-23T02:00:00Z",
   "source": "europepmc", "keyword": "microgravity", "window": {"start": "2024-01-01", "end": "2024-12-31"},
   "request": {"url": "https://www.ebi.ac.uk/europepmc/...", "pages": 10, "page_size": 100},
   "allowed_hosts": ["www.ebi.ac.uk"], "min_interval_ms": 1200,
   "contact_email": "<the PROJECT's address, never the person's>",
   "record_schema": "paper/1"}],
 "limits": {"max_records_per_batch": 1000}}
```

No task: `{"tasks": [], "reason": "no_tasks | slow_down | daily_limit | hourly_limit | paused | machine_too_small", "retry_after": 900}`. When `machine` ruled out a kind the client offered, the answer also has `"refused": {"chat/1": "needs 12 GB of memory (this computer allows 4)"}`; `machine_too_small` (retry after 3600 s) means every kind offered was ruled out.

Rules for the client: contact **only** `allowed_hosts`, at most one request per `min_interval_ms` per host, follow pagination as `request` and the source's own cursor say, stop at `pages`.

The `keyword` is a **phrase**, searched as one (in quotes), never as loose words: the `request.url` of Europe PMC, PubMed and OpenAlex already asks for the exact phrase in title and abstract, so the answer holds the papers that contain it and not whatever shares a few of its words. **Crossref has no phrase search** (its API ignores quotes and answers the same papers with or without them), so for `source: "crossref"` the client must check the phrase itself and send only the papers whose title or abstract contain `keyword` as whole words (ignoring case and punctuation); it may stop after a few pages in a row without a single match. The server still re-checks relevance and discards what is off topic, so a client that does not do this only wastes its own time and the server's.

Heartbeat: `POST /tasks/{id}/heartbeat` extends the lease by the standard lease length up to `max_lease_until`; the answer has the new `lease_until`. Release: `POST /tasks/{id}/release {"reason": "source_unavailable | rate_limited_by_source | user_stopped | unsupported_kind | error", "detail": "optional, 200 chars"}`. Release never counts against the person; an expired lease is the same.

### 2.5 Send a result

```
POST /tasks/8123/batches        Idempotency: the body's client_batch_id
{"client_batch_id": "3f0c...uuid", "started_at": "...", "finished_at": "...", "pages_fetched": 3,
 "error": null,
 "records": [ <paper/1>, ... ]}
→ 202 {"batch_id": "uuid", "status": "received"}
```

* `client_batch_id` is chosen by the client and makes a retry safe: resending the same id returns the original batch (`409 duplicate_batch` carries its `batch_id` and `status` in `details`), never a second copy.
* `error` (instead of records) means "I could not do it": `{"code": "source_unavailable", "message": "..."}`. The task is given back and nobody is blamed (same as the browser).
* The answer is always `202`: the core queues the work (clean, score, deduplicate, verify, save) so the web process is never held. Then:

```
GET /batches/{batch_id}?wait=20       long-poll up to 20 s (max 30)
→ 200 {"batch_id": "uuid", "task_id": 8123, "status": "accepted",
       "counts": {"received": 300, "invalid": 2, "off_topic": 40, "known": 150, "new": 90, "completed": 18,
                  "verified_ok": 10, "verified_bad": 0, "verified_unknown": 1},
       "points": 940, "reason": "", "suspended": false, "limits": {"points_left": 0, "tasks_last_hour": 3}}
```

`status`: `received → processing → accepted | rejected | retry`.
* `rejected`, `reason: "verification_failed"`: a checked record did not match its source. **One forged record rejects the whole batch and counts a strike** (3 strikes suspend). Same rule as the browser.
* `rejected`, `reason: "unconfirmed"`: three or more records checked and none confirmable. No strike.
* `retry`, `reason: "verification_unavailable"`: the core's own checker was down; the task went back to the pool, send nothing again.
* Points are computed by the server only; the client cannot claim any.

### 2.6 Record schema `paper/1`

Identical to what the browser sends today (so `validation.clean_record` is reused unchanged):

```json
{"title": "…", "doi": "10.1234/abc", "pmid": "12345678", "abstract": "…", "authors": "A. One; B. Two",
 "journal": "…", "year": "2024", "language": "eng", "urls": ["https://…"]}
```

Limits: `title` 15 to 500 characters; `abstract` 15,000; `authors` 2,000; `journal` 300; `urls` at most 5 of 400; **a DOI or a PMID is required** (otherwise the record can be neither verified nor merged). The server strips markup and control characters, recomputes `id`, relevance and duplicates itself, and ignores unknown fields.

## 3. Quotas and trust tiers

`daily_points` is **this person's own** cap for the day, not one number for everybody: it grows with trust (10000 for a new contributor, 50000 from trust 20, 200000 from trust 200, each a server setting), so read it from `GET /me` instead of assuming a value. At 10 points a new paper those are 1,000, 5,000 and 20,000 new papers a day. The day ends at **midnight in New York** (daylight saving time included), not at UTC midnight; every timestamp in the API stays in UTC. One new paper is worth 10 points, a completed one 2, a task 1; a paper added after the cap is reached is still kept and counts as added, it just earns 0.

One ledger and one **daily points cap per person**, shared by browser and every device (so extra computers do not multiply the cap and the ranking stays fair). Values below are the current `contrib` numbers; the `veteran` tier is a first guess and is configuration (see section 10).

| Tier | Trust | Verification sample of new records | Tasks per hour |
|---|---|---|---|
| newcomer | < 20 | min(new, 10) | 30 (as today) |
| trusted | 20 to 199 | 25% (at least 2) | 30 |
| veteran (configurable) | ≥ 200 | 10% (at least 2) | 60 |

Trust grows with verified records and falls by 10 per strike. Suspension is by account, not by device.

## 4. What the server stores

In `contrib/models.py`: `SatelliteDevice` (user, label, **SHA-256 of the token** and its first 8 characters, scopes, program version, operating-system family, created, last seen, expires, revoked and by whom), `DeviceAuthRequest` (hashed device code, user code, status, interval, expiry), `SatelliteBatch` (device, task, `client_batch_id` unique per device, status, reason, sizes, the records **until processed**, the verdict counts), `SatelliteControl` (the administrators' switches, one row). `ContributorProfile` gets `satellite_consent_at`, `satellite_consent_version`, `satellite_active` and `satellite_focus`; `HarvestTask` gets `assigned_device`; `Submission` gets `device` and `known`. No IP address is stored, in line with the browser module (the address of a caller is only ever the key of a counter that expires within the hour, as a keyed hash).

## 5. Governance (`/manage/automation/`)

A Satellites page for administrators (`/manage/automation/satellites/`, menu entry "Satellites", superusers only) in five tabs (*Overview*, *Computers*, *Members & invitations*, *Activity*, *Settings*) and a page per computer (rename, approve, refuse, disconnect, its batches): devices (last seen, client version, status), batches accepted and rejected, trust and strikes, **approve or refuse a computer** that waits for approval (switch "require approval of each new computer", off by default; turning it off approves whoever was waiting), what each computer sent in the last 7 days, the logins in progress, the disconnected computers, **revoke a device**, **suspend or reinstate an account**, a global switch "accept satellite batches" (when off, `claim` answers `paused` and `batches` answers `503 unavailable`) and the minimum client version. Every admin action is written to `entities.AuditEntry` (`satellite.*` actions).

## 6. Security checklist (for the implementation)

* Tokens hashed at rest; constant-time comparison; revoked or expired tokens answer `401` identically to unknown ones.
* Device codes single use, 10-minute expiry, user codes rate limited, approval requires an authenticated, consented session.
* `claim`, `batches` and `device/*` rate limited per token or per IP (device endpoints, which have no token).
* Decompressed body cap (zip-bomb guard); JSON depth and record count limits before any parsing work.
* The API ignores cookies; no CORS headers.
* No endpoint takes a URL, path or command from the client.
* Everything a batch changes goes through the same `store.save_record` the browser path uses.

## 7. Reserved for later phases (not part of v1 work)

* `complete/1` task: fill missing abstract, authors or identifiers of given papers (feeds "Complete paper records").
* ~~`embed/1` task and `vector/1` record~~: implemented differently in 11f (plain numbers in JSON; open to every tier, with a bigger re-computed sample for newcomers instead of trusted-only).
* `mirror/1` tasks for the research data mirrors (OSDR, GEO, …), sharded by accession.
* `webhook`/push notifications: not planned; clients poll.

Never on a satellite: `broadcast`, `broadcast-autopilot`, `broadcast-publish`, `relevance` cleanup, `dedupe`, `galaxy`.

## 8. Compatibility and deprecation

* `X-Satellite-API: 1.<minor>` grows with additive changes. A client that sees a higher minor keeps working.
* Raising `min_client_version` makes older clients get `426 upgrade_required` on their next call; announce it in `latest_client_version` first.
* A removed behaviour is announced with the `Sunset` header at least 90 days ahead.

## 9. What leaves the computer (the consent text must say exactly this)

Stays on the computer: the access token (system keyring or a private file). The program works until the person stops it (Ctrl-C) or reaches the limit given (`--for`, `--max-tasks`); the core never starts it.

Sent to SpaceBio: the access token, public paper records found in public databases (title, abstract, authors, journal, year, language, DOI or PubMed ID, full-text links), the client name and version, the operating system family, the device label the person typed and, with each claim (0.4.0 and later), the budget the person allows (cores and gigabytes of memory), the computer's own cores and gigabytes of memory, the free gigabytes of disk, all in whole numbers, and the kind of graphics acceleration (`mps`, `cuda` or `none`); and with each batch or model answer, how long it took, the processor time the program measured and, for model answers, the number of tokens read and written. **Not** sent: anything that identifies the machine (model, serial, processor name, exact memory), whether it runs on battery, file names, other programs, API keys the person may use for sources, personal e-mail (the sources only ever see the **project's** contact address from the task).

Kept by SpaceBio: per device, its label, the program version, the system family, the last machine and budget it sent, the last use and a one-way fingerprint (SHA-256) of the token. A batch is deleted once checked; only the verdict counts stay. For each finished piece of work, its kind, its time, its processor time, the machine and budget it ran on and the records or tokens it produced are kept, to count the processing lent (removed by "Delete my contribution data"). Papers and points are linked to the account.

IP address: not kept with the account or the contributions. The servers and the protection layer in front of them see it while answering, and the abuse counters hold it for at most an hour (the satellite's own counters use a keyed hash; the shield's use the address itself, with a short expiry).

The public databases (Europe PMC, PubMed, Crossref, OpenAlex) **do** see the person's IP address when the satellite contacts them directly, exactly as for the browser module. Three strikes switch contributions off for the whole account, browser included. Contributions are opt-in per account, separate from the browser consent (`satellite_consent_version`), withdrawable at any time, and "Delete my contribution data" removes profile, ledger, devices and submissions (papers stay: they are public records).

## 10. Decisions taken

1. **One shared pool of tasks** with the browser module (`HarvestTask`), no partition. A lease already prevents double work. Revisit only if browsers and satellites are seen competing for the same windows.
2. **Batch size for satellites: up to 1,000 records** (a task may ask for `pages` up to 10). The browser stays at 300. The value travels in `limits.max_records_per_batch`, so it can change without a new client.
3. **Token lifetime: 90 days, sliding.** Configurable by the server (`SATELLITE_TOKEN_DAYS`).
4. **Separate consent** from the browser module (`satellite_consent_version`): a program that runs unattended and keeps a token on disk is a different thing from an open tab.
5. **Tier numbers are settings, not constants.** The `veteran` tier (trust >= 200, 10% sample, 60 tasks per hour) is a first guess, set in configuration and tuned with real data. The `newcomer` and `trusted` values are today's `contrib` numbers.

Status: contract v1 is implemented in the core (`contrib/satellite/`) and was exercised end to end by the real program (see `contrib/tests_satellite_live.py`). **Wording of section 9 (the consent text, shown on `/satellite/` and `/satellite/activate/`) still needs the owner's review before it goes live.**

Reference client: `spacebio_satellite` (a separate repository) implements this contract for `harvest/1`. Its own tests run against a stand-in core (`devtools/mock_core.py`) and the live public databases; the core's tests run the real program against the real core.

## 11. What the implementation does exactly (additions and choices the draft left open)

Everything here is additive: a client written to sections 1 to 10 keeps working.

* **Extra fields.** `GET /` and `GET /me` carry `accepting_batches` (the administrators' switch). `claim` limits also carry `points_left` and `tasks_last_hour`. `heartbeat` answers `{task_id, lease_until, max_lease_until}`, `release` answers `{released, task_id}`, `device/revoke` answers `{revoked: true}`.
* **A program that could not do the task** sends `error` without records. The answer is `202`, and the batch is at once `retry` with `reason: "given_back"`; the task is back in the pool and nobody is blamed.
* **Approval.** With `require_approval` on, a device minted by `POST /device/token` has `approved_at = null`. Right after the token check, every endpoint except `GET /me` and `POST /device/revoke` answers `403 pending_approval` (a `PATCH /me` too). A device that existed before the switch, or one minted while it was off, is approved (`approved_by` is `automatic`, or `before approval existed` for devices from before this feature). The member's consent is separate and comes first: the administrator approves a computer, never the consent.
* **Order of checks** on an authenticated call: program version (`426`), token (`401`), scope (`403`), approval (`403 pending_approval`), per-device rate (`429`), account state (`403 suspended | not_consented`), then the body. `/me` and `device/revoke` work in every account state, and `device/revoke` and `GET /` skip the version check, so an old or suspended program can still see its state and log out. A paused account may still *send* a batch it had finished; it just gets no new work.
* **Limits** (all settings, defaults in `contrib/satellite/config.py`): 120 requests a minute per device; 10 login codes an hour and 30 token polls a minute per network address; one `claim` every 4 seconds per device; 10 devices per person; a body of at most 2,000,000 bytes **decompressed** (a gzip bomb is stopped while it inflates); at most 1,000 records; a task may ask for up to 10 pages; a lease is 15 minutes, extendable to 60 by heartbeats.
* **Release.** `user_stopped`, `rate_limited_by_source` and `unsupported_kind` do not use up one of the task's three attempts; `source_unavailable` and `error` do (after the third the task stops being offered).
* **Long-poll.** `GET /batches/{id}?wait=N` holds a web thread, so at most `SATELLITE_MAX_WAITERS` (3) are held at once across the site; above that the answer is immediate and the program asks again (it already loops).
* **Processing** is the job `satellite-batches` (command `process_satellite_batches`), every minute, in its own scheduler lane (`intake`) so a long news job cannot delay verdicts. A crashed batch is retried up to 3 times, then rejected as `processing_error` (our failure, no strike). A task whose result is waiting is never recycled when its lease runs out.
* **Reasons of a rejected batch:** `verification_failed` (strike), `unconfirmed`, `suspended`, `consent_withdrawn`, `task_not_held`, `task_gone`, `processing_error` (the last five without a strike).
* **The veteran tier applies to satellites only** (`SATELLITE_VETERAN_TRUST` 200, `SATELLITE_VETERAN_SAMPLE` 0.1, `SATELLITE_VETERAN_TASKS_PER_HOUR` 60). The browser keeps today's numbers whatever the person's trust. Trust, strikes, points, the daily cap and suspension are one per person across both.
* **Retention.** The records of a batch are removed from the database as soon as it is settled; verdict rows are kept 90 days; login attempts 2 days.
* **Login page.** `/satellite/activate/` shows what is asking (computer name, operating-system family, program version, age) and warns to approve only a login the person started. Approving is where the satellite consent is given (a person who already agreed is not asked again). Withdrawing consent, or "Delete my contribution data" on either page, disconnects every computer at once.
* **Where it is configured:** *Environment keys* (group "Satellites"): install command and source address shown to members, token lifetime and the veteran numbers. *Satellites tab*: the global switch and the minimum and latest program versions.

### 11b. `chat/1`: language-model work (scripts), additive

The production server has no language model. A satellite run with `--chat` (or `--chat-only`) adds `"chat/1"` to `capabilities`; the core hands this kind **only to devices of superusers** (what the model writes becomes public posts after the core's checks), approved and not revoked, while `SATELLITE_SCRIPTS` is on.

* `claim` answers `{"tasks": [{"id": 41, "kind": "chat/1", "pipeline": "Scripts", "lease_until": "...", "model": "gemma3:12b", "payload": {<the exact body of Ollama's /api/chat>}, "result_path": "chat/41/result", "release_path": "chat/41/release"}]}`. With nothing waiting, a client that offers only `chat/1` gets `no_tasks` with `retry_after: 5`. Model work is offered before harvest work and is not counted in points or limits. Every claim marks the device as online for model work (`chat_seen_at`); the core only queues a call when one was online in the last `SATELLITE_CHAT_ONLINE_SECONDS` (180).
* `POST chat/{id}/result` `{"content": "<the model's text>", "model": "gemma3:12b", "seconds": 41.2}` → `{"accepted": true}`; or `{"error": {"code": "model_unavailable | refused", "message": "..."}}`: the call goes back to the queue, and fails after `SATELLITE_CHAT_MAX_ATTEMPTS` (2). A call not leased to this device answers `409 task_not_yours_or_expired`. `POST chat/{id}/release` gives it back.
* The client runs the payload **only** on the Ollama of its own computer (127.0.0.1 / localhost), **only** for models the person allowed (`--model`, default `gemma3:12b`; the core allows `SATELLITE_CHAT_MODELS`), refuses unknown payload fields, and never acts on the text: it only sends it back. The core keeps every check of the script (numbers, names, length, the verify pass), exactly as with a local model.
* Leases last `SATELLITE_CHAT_LEASE_MINUTES` (10); calls are deleted after a day.

### 11c. `machine`: fitting the work to the computer, additive

* The client reads the cores, the memory, the free disk space of its data folder, the graphics acceleration (`mps` on Apple silicon, `cuda` when an NVIDIA driver is installed, else `none`) and the power supply, with the standard library only.
* The person sets the budget: `--max-cpu N|P%` and `--max-ram GB|P%` (or `SPACEBIO_SATELLITE_MAX_CPU` / `SPACEBIO_SATELLITE_MAX_RAM`); by default **half** the cores and half the memory. Only that budget is sent, rounded down to whole numbers.
* The server keeps the requirements per kind as data (`SATELLITE_TASK_REQUIREMENTS`: `cpus`, `ram_gb`, `disk_free_gb` minimums and an optional `gpu` list) and publishes them in `GET /` as `task_requirements`. A kind not listed needs nothing. The server cleans `machine` (known keys only, numbers clamped and rounded) and keeps the last one on the device, shown to administrators.
* The client keeps to the budget: it caps `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`, `VECLIB_MAXIMUM_THREADS` and `NUMEXPR_NUM_THREADS` (and PyTorch's threads, when loaded) to the cores allowed, sets Ollama's `num_thread` to the same for `chat/1`, lowers its own priority (`--no-nice` to keep it) and does not claim while a laptop is on battery (`--allow-battery` to work anyway). The battery state is never sent.

### 11d. Counting the processing lent, additive

* The client adds to `machine` the computer's own `cpus_total` and `ram_total_gb` (whole numbers). Only the budget (`cpus`, `ram_gb`) decides what is offered; the totals are kept with the work.
* A batch may carry `"cpu_seconds": 2.75`: the processor time the program used for the task (all its threads), measured from the start of the search to the end of the cleaning. `started_at` and `finished_at` (UTC, with their offset) give the time it took.
* A model answer may carry `"tokens": {"prompt": 812, "output": 344}`, Ollama's own counts (`prompt_eval_count`, `eval_count`). Its processor time is estimated by the core as `seconds x cores allowed`, because Ollama is another program that uses every thread it is given (`num_thread`).
* The core keeps one `SatelliteWork` row per new batch (accepted or given back: the time was spent either way; a resent batch is a duplicate and is not counted again) and per accepted model answer: kind, task, times, `wall_seconds`, `cpu_seconds`, `cpu_estimated`, the cores allowed, the machine as sent, records, tokens. Every number comes from the program, so each is clamped: a time without an offset or that ends before it starts counts 0, a task counts at most 6 h (scripts 2 h), and the processor time at most the time multiplied by the computer's cores. It is a count of what was lent, not proof of it.
* `GET /me` answers `"processing": {"tasks", "wall_hours", "cpu_hours", "records", "tokens", "by_kind": {...}}` for all the person's computers; the panel shows the totals overall, per member and per computer.

### 11e. Papers since 1950, shared with the server's own collection (no change for the program)

* The pool of `harvest/1` tasks now starts in **1950** (it started in 2010), one task per keyword, database and year, the same periods the server's nightly `backfill_history` searches. Tasks of the same priority are handed out **oldest period first**; the server's job goes newest first, so the two meet in the middle.
* Whoever does a period first spares the other. The server skips a database whose task for every keyword and every year of a window is done, and before it searches a window itself it closes the pending tasks of that window (`done_by = "server"`; given back if its run fails or is retried). Periods the server already finished are closed the same way at the start of each run. Tasks an administrator reserved for somebody are never closed.

### 11f. `embed/1`: meaning-search vectors, additive

* A program that lists `"embed/1"` in `capabilities` may be lent a handful of papers that have no meaning-search vector yet, **before** any new paper search (and after `chat/1` for administrators). It is not offered to a computer that allows less than 2 cores, 3 GB of memory and 3 GB of free disk (`task_requirements`), nor when the administrators switch `SATELLITE_VECTORS` off.
* The task: `{"id": 17, "kind": "embed/1", "pipeline": "Vectors", "lease_until": "...", "model": {"name": "pritamdeka/S-BioBert-snli-multinli-stsb", "revision": "21e0a553d5ef08802bacbd8331dfb93b5299c151", "dim": 768, "normalize": true}, "items": [{"id": "10.1016/...", "text": "..."}], "result_path": "vectors/17/result", "release_path": "vectors/17/release"}`. Up to 64 papers (`SATELLITE_VECTOR_BATCH`); the text is the abstract, or the title when there is none, cut at 20,000 characters. The lease lasts 20 minutes and no two computers are lent the same paper.
* The program runs **only** the model and revision it knows (the official client hard-codes them) and refuses any other, so the core can never make a computer download something else. `GET /` publishes the pinned revision in `embedding.revision`.
* `POST vectors/{id}/result` with `{"vectors": [{"id": "...", "vector": [768 numbers]}], "model": "...", "revision": "...", "seconds": 8.1, "cpu_seconds": 30.2}` answers `202 {"accepted": true, "status": "checking"}`. Every paper of the lease must be there, each vector 768 finite numbers of length 1 (± 0.01), or `422 invalid_request`. `POST vectors/{id}/release` gives the papers back without blame.
* Nothing is saved as sent. The job of every minute (`process_satellite_batches`) re-computes a sample on the server (a newcomer's: a quarter of the papers; trusted: a tenth; veteran: a twentieth; at least two) and compares by cosine similarity. Every sampled vector must agree at `SATELLITE_VECTOR_MIN_SIMILARITY` (0.995; the same model on another computer gives more than 0.9999), or the whole lease is refused, costs a **strike**, and the papers are lent again. A paper whose text changed meanwhile is skipped.
* Accepted vectors count as work (`SatelliteWork`, kind `embed/1`, `records` = vectors saved, processor time as measured by the program). They earn no points.
* While a computer that offered `embed/1` asked for work in the last 30 minutes (`SATELLITE_VECTOR_ONLINE_SECONDS`) and `SATELLITE_VECTOR_DEFER` is on, the server's collection of papers since 1950 leaves the vectors of the papers it adds to satellites. The weekly `paper-vectors` job still embeds whatever is left, so no paper waits more than a week.
* What leaves the computer for this kind: the vectors, how long it took and the processor time. The texts come from SpaceBio and are public abstracts.

### 11g. Completing the papers the library has (`complete/1`, no change for the program)
* Many papers lack an abstract, or have a DOI and no PubMed id (and then no PubMed Central id either). A **completion task** asks OpenAlex about up to 50 of them by identifier. It is an ordinary `harvest/1` task with source `openalex`, `"pipeline": "Completion"`, a keyword such as `fill in 50 papers (3fa2c1d0e9)` and today as its window; the server writes the URL (`filter=doi:https://doi.org/a|https://doi.org/b`, or `pmid:1|2`), `pages` is 1. Every version of the program runs it like any OpenAlex search and sends `paper/1` records back, which already carry `pmid` and `abstract`.
* Its priority (2) puts it after the recent periods (5) and before the older years (1). Browsers are never given one, and these tasks are left out of the history figures.
* The server keeps only the records of the papers it asked about. **Nothing new comes in through a completion task**, and nothing is overwritten: a record only fills in what the paper lacks (abstract, PubMed and PubMed Central ids, authors, affiliations, journal...). Links are never taken from a completion. A record that changes nothing is neither saved nor paid.
* The re-checked sample is taken from the papers the batch would change. The server asks OpenAlex itself and compares the title, the abstract (same text, markup and case aside, at least 85% alike), the PubMed id and the DOI, looking the paper up by every identifier the record claims. A paper OpenAlex does not know, or a made-up abstract or id, is a strike, like a made-up paper. Each paper completed earns `PAPER_COMPLETED` points.
* SpaceBio also completes papers on its own: the `complete_papers` step of the weekly `sync_space_data` asks OpenAlex for up to 5,000 papers no satellite was given. `COMPLETION_BY` in the settings says who does it: `both` (default), `satellites` or `server`. A paper is not asked about again for 180 days, whoever asked (`CompletionAsk`). The job that settles batches tops up the completion tasks to 100 at most once an hour.

### 11h. `de/1`: gene expression comparisons of studies that published only counts, additive
* Many OSDR and GEO studies publish their raw read counts but no differential-expression table. The server designs their comparisons (`satellite_de`, every 10 minutes): it reads the counts table, matches each sample column to the sample metadata (OSDR `Sample Name`; GEO accession, title, source, description), finds the factor of interest and its control level (ground, 1 g, vivarium, pre-flight, sham, placebo, wild type... ground first when there are several), and makes one comparison per test level within each combination of the other factors (tissue, sex, time...), at most 24 per study, each with at least 2 replicates per group.
* **Only raw counts.** A study whose authors published their own differential-expression file (loaded or still waiting) uses that file and is never given to `de/1`. A table that is not raw counts is kept with its reason and not computed: more than half of its values with decimals (normalized counts, FPKM, TPM; RSEM's expected counts have at most about a quarter), columns adding up to one million (TPM, CPM), negative values or small values with decimals (log scale), or fold changes and p-values (already a result). Nothing is deleted.
* A program that lists `"de/1"` in `capabilities` may be lent **one study** after `embed/1` and `ner/1` and before any new paper search. It is not offered to a computer that allows less than 2 cores, 4 GB of memory and 2 GB of free disk (`task_requirements`), nor when the administrators switch `SATELLITE_DE` off.
* The task: `{"id": 2, "kind": "de/1", "pipeline": "Gene expression", "lease_until": "...", "engine": {"name": "pydeseq2", "version": "0.4.12", "min_total": 10, "min_replicates": 2}, "study": "GEO GSE113165", "file": {"url": "https://ftp.ncbi.nlm.nih.gov/geo/series/...", "name": "GSE113165_counts.txt.gz", "size_bytes": 1830042, "sha256": "..."}, "allowed_hosts": ["osdr.nasa.gov", "ftp.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov"], "max_file_bytes": 524288000, "design": {"gene_column": "gene", "contrasts": [{"id": "4be1c09a2f", "label": "post bed rest vs pre bed rest (sex: Female)", "test": ["col", ...], "ref": ["col", ...]}]}, "result_path": "de/2/result", "release_path": "de/2/release"}`. The lease lasts 90 minutes (`SATELLITE_DE_LEASE_MINUTES`); a study refused 4 times (`SATELLITE_DE_MAX_ATTEMPTS`) waits for an administrator (`satellite_de --requeue`).
* The program downloads the table from the allowed hosts only (redirects too), within the size limit (the official client never takes more than 1 GB), checks its SHA-256, and runs **only** the engine and version the task names, which the official client hard-codes (pydeseq2 0.4.12, the optional `[expression]` extra). `expression/de_engine.py` in the core and `de_engine.py` in the client are the same file: it reads the counts (rounded to whole numbers, genes summed by identifier), keeps the genes with at least 10 reads in the compared samples, and runs DESeq2 (`design ~ group`, the control as reference, Cook's outliers refitted). The table is deleted when the task ends.
* `POST de/{id}/result` with `{"results": [{"id": "4be1c09a2f", "genes": [...], "basemean": [...], "log2fc": [...], "stat": [...], "pvalue": [...], "padj": [...]}], "engine": {"name": "pydeseq2", "version": "0.4.12"}, "sha256": "...", "seconds": 101.7, "cpu_seconds": 38.0}` answers `202 {"accepted": true, "status": "checking"}`. Every comparison must be there once, each metric one number or `null` per gene, p-values between 0 and 1, or `422 invalid_request`. This endpoint takes up to 60 MB once decompressed (`SATELLITE_DE_MAX_BODY_BYTES`; send it gzipped). A table that changed at the source is refused (`sha256`): release the task. `POST de/{id}/release` gives the study back without blame.
* Nothing is loaded as sent. `satellite_de` downloads the table again and checks that every comparison holds exactly the genes the pre-filter keeps. It then re-computes a sample of the comparisons on the server (a newcomer's: half; trusted: a quarter; veteran: 15%; at least one) and compares them: the base means must agree, and at least 99.5% of the genes with an adjusted p-value must have the same log2 fold change (within 0.01) and p-value (within 0.001 or 1%). The same engine on two computers differs only in a handful of genes without an adjusted p-value. A disagreement refuses the whole study, costs a **strike**, and the study is lent again.
* Accepted comparisons are loaded into the expression tables as a file of their own, named after the counts table with " (DESeq2 by SpaceBio)", with the method "DESeq2, computed by SpaceBio from the published counts", so they are never mistaken for the authors' own analysis. They count as work (`SatelliteWork`, kind `de/1`, `records` = comparisons loaded) and earn no points. `satellite_de --compute ID` lets the server compute a study itself.
* What leaves the computer for this kind: the comparison results (numbers per gene), the table's checksum, how long it took and the processor time. The table comes from a public database.

### 11i. `ner/1`: genes, species, drugs and diseases in papers, additive
* The server's entity pipeline (`bionlp`) reads each paper's title and abstract with seven biomedical encoder models (four PubMedBERT "BENT", three BioBERT: genes, diseases, chemicals, organisms), fills an entity type they left empty with a fallback engine (scispaCy...), applies its safeguards and confirms every name with NCBI. The encoders are about two thirds of the time on a processor; a satellite takes that part.
* A program that lists `"ner/1"` in `capabilities` may be lent up to 32 papers (`SATELLITE_NER_BATCH`) of the pipeline's queue, most biological first, after `embed/1` and before `de/1` and new paper searches. It is not offered to a computer that allows less than 2 cores, 4 GB of memory and 7 GB of free disk (`task_requirements`), nor when the administrators switch `SATELLITE_NER` off. The papers are marked PROCESSING in the pipeline's queue (worker `satellite:<lease>`) so the server's own worker never reads them at the same time; the lease lasts 20 minutes, less than the pipeline's own (30).
* The task: `{"id": 5, "kind": "ner/1", "pipeline": "Entities", "lease_until": "...", "engine": {"min_score": 0.5, "chunk_chars": 1200}, "models": {"GENE_PROTEIN": [{"name": "pruas/BENT-PubMedBERT-NER-Gene", "revision": "cec1a07..."}, {"name": "alvaroalon2/biobert_genetic_ner", "revision": "cff3362..."}], "SPECIES": [...], "DRUG_CHEMICAL": [...], "DISEASE": [...]}, "items": [{"id": "10.1016/...", "title": "...", "abstract": "..."}], "result_path": "ner/5/result", "release_path": "ner/5/release"}`.
* The program runs **only** the models and revisions it knows (the official client hard-codes the same seven) and refuses any other. `bionlp/ner_engine.py` in the core and `ner_engine.py` in the client are the same file: it cuts the text at sentence ends, decodes the token labels into mentions widened to whole words, and keeps each model's best score per mention. `GET /` publishes the pinned revisions in `ner.models`.
* `POST ner/{id}/result` with `{"results": [{"id": "10.1016/...", "entities": [{"type": "GENE_PROTEIN", "mention": "SOST", "scores": {"pruas/BENT-PubMedBERT-NER-Gene": 0.97}}]}], "models": {"name": "revision", ...}, "seconds": 35.2, "cpu_seconds": 120.4}` answers `202 {"accepted": true, "status": "checking"}`. Every paper of the lease must be there (an empty list when it has none), each mention of a known type, written in the paper, at most 200 characters, scored only by that type's models between `min_score` and 1, or `422 invalid_request`. `POST ner/{id}/release` gives the papers back without blame (the attempt is not counted).
* Nothing is saved as sent. The `satellite-ner` job (every 5 minutes) reads a sample of the papers again on the server (a newcomer's: a quarter; trusted: a tenth; veteran: a twentieth; at least two) and compares: of the clear mentions (every score at least `min_score + 0.10`), 95% must be found by both, with scores within 0.05. A processor and a graphics card give the same mentions and scores within 0.0001. A disagreement refuses the whole lease, costs a **strike**, and the papers go back to the queue.
* When it agrees, every paper goes through the rest of the server's pipeline as if the server had read it (fallbacks for an empty type, PubTator, safeguards, NCBI) and is saved with the same model version. A paper whose text changed meanwhile is read again later. Accepted leases count as work (`SatelliteWork`, kind `ner/1`, `records` = papers saved) and earn no points.
* What leaves the computer for this kind: the mentions found (their text and the models' scores), how long it took and the processor time. The texts come from SpaceBio and are public abstracts.

### 11j. `fetch/1`: slow requests to a rate-limited public API, additive
* Some public sources limit each internet address, not the work: Launch Library 2 (The Space Devs) answers 15 requests an hour. The flights of each astronaut need one request, so the server's daily `astronauts` job links five astronauts a day. A satellite has an address, and a quota, of its own.
* A program that lists `"fetch/1"` in `capabilities` may be lent up to 4 addresses (`SATELLITE_FETCH_BATCH`) after the other kinds and before new paper searches, when `SATELLITE_FETCH` is on. The official client offers it by default (it needs nothing installed and almost no processor time); `run --no-fetch` turns it off. Its requirements are 1 core, 0.5 GB of memory and 0.5 GB of free disk.
* The task: `{"id": 9, "kind": "fetch/1", "pipeline": "Astronauts", "purpose": "astronaut-flights", "lease_until": "...", "allowed_hosts": ["ll.thespacedevs.com"], "min_interval_s": 240, "max_bytes": 2000000, "items": [{"id": "276", "url": "https://ll.thespacedevs.com/2.3.0/astronauts/276/?mode=detailed"}], "result_path": "fetch/9/result", "release_path": "fetch/9/release"}`. The server writes every address; the lease lasts 45 minutes (`SATELLITE_FETCH_LEASE_MINUTES`). Astronauts who flew and whose flights are not linked come first (those in space now, then the most recent flyers); an astronaut answered by a satellite is not asked again for 30 days.
* The program fetches only the hosts written into it (the official client: `ll.thespacedevs.com`), whatever the task says; one request every `min_interval_s` seconds and never more often than once a minute; it honours `Retry-After`, follows no redirect, and refuses an answer over `max_bytes`. It interprets nothing.
* `POST fetch/{id}/result` with `{"results": [{"id": "276", "status": 200, "data": {...the answer as it came...}}, {"id": "277", "status": 404}], "seconds": 480.0, "cpu_seconds": 0.4}` answers `202 {"accepted": true, "status": "checking"}`. Every result must be an address of the lease, once; an answer must be the record it was asked for (for astronauts: the same `id`, a `name`, `flights` a list), at least one must have status 200, or `422 invalid_request`. `POST fetch/{id}/release` gives the addresses back without blame.
* Nothing is used as sent. The `satellite-fetch` job (every 10 minutes) fetches a sample again with the server's own quota (one address of each lease; two for a newcomer) and compares what is saved (name, records, date of birth, the launches flown). A disagreement refuses the whole lease, costs a **strike**, and the addresses are lent again. When the server is itself rate-limited, the check waits for a later run.
* When it agrees, every answer is read with the daily job's own code: the astronaut is saved and linked to the launches SpaceBio already has. Accepted leases count as work (`SatelliteWork`, kind `fetch/1`, `records` = answers used; the processor time is what the program measured, since it mostly waits) and earn no points.
* What leaves the computer for this kind: the public answers, how long it took and the processor time.

### 11k. `fetch/2`: the requests of the weekly collections, additive
* The weekly job reads public research databases: NASA OSDR (datasets and samples), NCBI GEO, Grants.gov, USAspending (contracts and grant awards), Crossref and DataCite (paper records), Wikidata (the space-industry directory). Each step asks thousands of questions. With `fetch/2` satellites ask them; the server keeps everything else.
* The server does not change those steps. A step that satellites may take (`SATELLITE_COLLECT_STEPS`) is handed over by the weekly job when a computer offered `fetch/2` in the last 48 hours (`SATELLITE_COLLECT_ONLINE_HOURS`); otherwise the server runs it as before. A handed-over step becomes a *run*. A round runs the step's own command on the server, inside a transaction, with every HTTP request answered from the answers gathered so far. A request without an answer fails like a network error, the command carries on, and the request is written down. The round is then undone. When all written-down requests have answers, the next round runs (it may need the next page, or the details of what a page listed). The round that needs nothing is kept. A run not finished in 72 hours (`SATELLITE_COLLECT_FALLBACK_HOURS`) is done by the server.
* A program that lists `"fetch/2"` in `capabilities` may be lent up to 30 requests (`SATELLITE_COLLECT_BATCH`), after `fetch/1` and before new paper searches: `{"id": 12, "kind": "fetch/2", "pipeline": "NASA OSDR datasets", "allowed_hosts": ["visualization.osdr.nasa.gov"], "min_interval_s": {"visualization.osdr.nasa.gov": 1}, "max_bytes": 8000000, "items": [{"id": "501", "method": "GET", "url": "https://visualization.osdr.nasa.gov/biodata/api/v2/dataset/OSD-48/", "params": []}, {"id": "502", "method": "POST", "url": "https://api.grants.gov/v1/api/search2", "params": [], "json": {...}}], "result_path": "fetch/12/result", "release_path": "fetch/12/release"}`. `params` and a form `data` are `[name, value]` pairs; `data` may also be a string; `json` is a JSON body. The lease lasts 40 minutes.
* Keys and e-mail addresses never leave the server: `api_key`, `email`, `mailto`, `token` and similar parameters are left out before a request is lent (the public answer is the same). A request that logs in, or goes to a host not listed for the step (Unpaywall, which needs the project's e-mail), is made by the server itself.
* The program asks only the hosts written into it (the official client: OSDR, NCBI E-utilities and GEO, Grants.gov, USAspending, Crossref, DataCite, Wikidata and Wikipedia, Launch Library), at most once a second per host (once a minute for Launch Library), honours `Retry-After`, follows redirects only inside the allowed hosts and refuses an answer over `max_bytes`.
* `POST fetch/{id}/result` with `{"results": [{"id": "501", "status": 200, "text": "...the body as it came..."}, {"id": "502", "status": 0, "text": ""}], "seconds": 45.0, "cpu_seconds": 0.3}` answers `202`. Status 0 means the network failed. A request may be left out; each result must be a request of the lease, once (`422 invalid_request` otherwise). The body may be up to 60 MB decompressed (`SATELLITE_COLLECT_MAX_BODY_BYTES`). `POST fetch/{id}/release` gives the requests back without blame.
* The `satellite-collect` job (every 5 minutes) asks a sample of each lease again (one answer; two for a newcomer). JSON is compared as data. If an answer differs, the server asks once more: when its own two answers differ too, the source changes by itself and the member is not blamed; otherwise the lease is refused, costs a **strike**, and its requests are lent again. Answers with status 200 to 499 (except 408, 425, 429) are used as they are; the others are asked again, and after 4 failed attempts the server asks itself. Answers are cleared when the run ends. Accepted leases count as work (`SatelliteWork`, kind `fetch/2`, `records` = answers used) and earn no points.
* **Vectors of datasets, series, companies and funding** go through `embed/1`, with no change to the program: the server cuts each row's text into the pieces `embed_document` encodes (same tokenizer, window and limit), lends them as items `"osdr:123:0"`, `"osdr:123:1"`... (a row whole, in one lease, up to 64 pieces), checks a sample like paper vectors, and saves the mean of the pieces, normalised. They come after the papers that have no vector.
* NASA SBIR awards stay on the server: one 90 MB file a month, downloaded only when it changed.
* What leaves the computer for this kind: the public answers, how long it took and the processor time.

### Invitations and the administrator's approval of a login (website only, not part of the API)

* **Invitations.** An administrator adds a member by e-mail: the core makes a **one-time link** `/satellite/invite/<token>/` (`sbi_` + 43 characters; only a SHA-256 is stored; shown once, valid `SATELLITE_INVITE_DAYS` = 14 days by default, replaceable). The person signs in, reads the terms of section 9 and accepts. Accepting records **their own** consent (`satellite_consent_version`) and **pre-approves** their computers (`ContributorProfile.satellite_preapproved_at`): a device minted for a pre-approved member is approved at once even when `require_approval` is on. The account that accepts must carry the invited address (its own, or one the sign-in provider verified); every other failure (unknown, expired, used, cancelled, wrong account) is the same plain page, and the address is only shown masked (`b**@example.com`). One live invitation per address; guessing links is throttled (30 wrong tokens per address per hour). The page sets `Referrer-Policy: same-origin`: `no-referrer` would make browsers send `Origin: null` and Django would refuse the form.
* **Pre-approval without a link.** An address that already belongs to a member who accepted the terms is simply pre-approved (*Add a member*); *Trust* / *Require approval* in the Members table toggles it.
* **A login in progress.** The administrator can **approve it for their own account** (*Approve as me*; if they have not accepted the terms yet they are sent to the activation page to read them first) or **cancel** it. It is never approved for somebody else: nobody can give another person's consent. To connect a computer for someone else, invite them.
* **Audit.** `satellite.invite`, `invite_revoke`, `invite_accept` (by the member), `preapprove`, `unpreapprove`, `login_approve`, `login_cancel`, `rename`, besides the earlier `approve`, `deny`, `revoke`, `suspend`, `reinstate`, `control`. The *Activity* tab lists them.
