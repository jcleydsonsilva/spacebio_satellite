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
* The weekly job reads public research databases: NASA OSDR (datasets and samples), NCBI GEO, PRIDE Archive, ProteomeXchange, Europe PMC, Grants.gov, USAspending (contracts and grant awards), Crossref and DataCite (paper records), Wikidata (the space-industry directory). Each step asks thousands of questions. With `fetch/2` satellites ask them; the server keeps everything else.
* The server does not change those steps. A step that satellites may take (`SATELLITE_COLLECT_STEPS`) is handed over by the weekly job when a computer offered `fetch/2` in the last 48 hours (`SATELLITE_COLLECT_ONLINE_HOURS`); otherwise the server runs it as before. A handed-over step becomes a *run*. A round runs the step's own command on the server, inside a transaction, with every HTTP request answered from the answers gathered so far. A request without an answer fails like a network error, the command carries on, and the request is written down. The round is then undone. When all written-down requests have answers, the next round runs (it may need the next page, or the details of what a page listed). The round that needs nothing is kept. A run not finished in 72 hours (`SATELLITE_COLLECT_FALLBACK_HOURS`) is done by the server.
* A program that lists `"fetch/2"` in `capabilities` may be lent up to 30 requests (`SATELLITE_COLLECT_BATCH`), after `fetch/1` and before new paper searches: `{"id": 12, "kind": "fetch/2", "pipeline": "NASA OSDR datasets", "allowed_hosts": ["visualization.osdr.nasa.gov"], "min_interval_s": {"visualization.osdr.nasa.gov": 1}, "max_bytes": 8000000, "items": [{"id": "501", "method": "GET", "url": "https://visualization.osdr.nasa.gov/biodata/api/v2/dataset/OSD-48/", "params": []}, {"id": "502", "method": "POST", "url": "https://api.grants.gov/v1/api/search2", "params": [], "json": {...}}], "result_path": "fetch/12/result", "release_path": "fetch/12/release"}`. `params` and a form `data` are `[name, value]` pairs; `data` may also be a string; `json` is a JSON body. The lease lasts 40 minutes.
* Keys and e-mail addresses never leave the server: `api_key`, `email`, `mailto`, `token` and similar parameters are left out before a request is lent (the public answer is the same). A request that logs in, or goes to a host not listed for the step (Unpaywall, which needs the project's e-mail), is made by the server itself.
* `"fetch/3"` in `capabilities`, beside `"fetch/2"`, says that the program also knows the hosts added later: `www.ebi.ac.uk` and `ftp.pride.ebi.ac.uk` (the PRIDE Archive of proteomics projects and their sample tables, step `pride`) and `proteomecentral.proteomexchange.org` (the projects of jPOST, MassIVE, iProX and other repositories, step `proteomexchange`; the step `europepmc`, papers that name a proteomics project, asks both). Nothing else changes: the tasks are `fetch/2` tasks, with the same results and checks. The server lends requests to these hosts, and hands the step over, only to computers that offer `fetch/3`; an older program would refuse the whole lease.
* The program asks only the hosts written into it (the official client: OSDR, NCBI E-utilities and GEO, the PRIDE Archive, ProteomeXchange, Grants.gov, USAspending, Crossref, DataCite, Wikidata and Wikipedia, Launch Library), at most once a second per host (once a minute for Launch Library), honours `Retry-After`, follows redirects only inside the allowed hosts and refuses an answer over `max_bytes`.
* `POST fetch/{id}/result` with `{"results": [{"id": "501", "status": 200, "text": "...the body as it came..."}, {"id": "502", "status": 0, "text": ""}], "seconds": 45.0, "cpu_seconds": 0.3}` answers `202`. Status 0 means the network failed. A request may be left out; each result must be a request of the lease, once (`422 invalid_request` otherwise). The body may be up to 60 MB decompressed (`SATELLITE_COLLECT_MAX_BODY_BYTES`). `POST fetch/{id}/release` gives the requests back without blame.
* The `satellite-collect` job (every 5 minutes) asks a sample of each lease again (one answer; two for a newcomer). JSON is compared as data. If an answer differs, the server asks once more: when its own two answers differ too, the source changes by itself and the member is not blamed; otherwise the lease is refused, costs a **strike**, and its requests are lent again. Answers with status 200 to 499 (except 408, 425, 429) are used as they are; the others are asked again, and after 4 failed attempts the server asks itself. Answers are cleared when the run ends. Accepted leases count as work (`SatelliteWork`, kind `fetch/2`, `records` = answers used) and earn no points.
* **Vectors of datasets, series, companies and funding** go through `embed/1`, with no change to the program: the server cuts each row's text into the pieces `embed_document` encodes (same tokenizer, window and limit), lends them as items `"osdr:123:0"`, `"osdr:123:1"`... (a row whole, in one lease, up to 64 pieces), checks a sample like paper vectors, and saves the mean of the pieces, normalised. They come after the papers that have no vector.
* NASA SBIR awards stay on the server: one 90 MB file a month, downloaded only when it changed.
* What leaves the computer for this kind: the public answers, how long it took and the processor time.

### 11l. `quant/1`: raw reads of studies that published only FASTQ files, additive
* Many RNA-seq studies of NASA OSDR and NCBI GEO published only their reads. The server's triage (`reads/triage.py`, `manage.py reads_triage`, page `/manage/reads/`) decides from metadata alone which are bulk RNA-seq of an organism with a pinned reference; it never downloads a read. OSDR files that are copies of SRA runs are taken from ENA, which gives the md5 of every file.
* One **sequencing run** is one task. A program that lists `"quant/1"` in `capabilities` may be lent one after `de/1` and before `fetch/1`, when its computer allows at least 2 cores, 6 GB of memory and 3 GB of free disk. The claim may carry `"quant_max_run_gb": 5` (the largest run the person accepts; the server's own ceiling is `SATELLITE_QUANT_MAX_RUN_GB`, 20). Runs waiting for a second opinion come first, then the oldest ready study, smallest runs first. A person is never lent a run they already sent. Only runs with the archive's read count and the md5 of every file are lent.
* The task: `{"id": 7, "kind": "quant/1", "pipeline": "Raw reads", "lease_until": "...", "study": "NCBI GEO GSE199468", "engine": {"name": "salmon", "version": "2.13.0", "args": ["--libType", "A"]}, "workflow": "quant/2", "trim": {"name": "fastp", "version": "1.4.0"}, "toolbox": {"name": "rnaseq-2", "lists": {"osx-arm64": "<sha256>", "osx-64": "...", "linux-64": "...", "linux-aarch64": "..."}, "list_path": "toolboxes/rnaseq-2/{platform}", "micromamba": {"osx-arm64": {"url": "https://github.com/mamba-org/micromamba-releases/releases/download/2.10.0-0/micromamba-osx-arm64", "sha256": "c547…"}, "...": {}}, "package_hosts": ["conda.anaconda.org"], "size_mb": {"osx-arm64": 82, "...": 0}}, "reference": {"key": "human-ens113", "organism": "Homo sapiens", "release": "Ensembl 113, GRCh38", "transcripts": [{"url": "https://ftp.ensembl.org/pub/release-113/fasta/homo_sapiens/cdna/Homo_sapiens.GRCh38.cdna.all.fa.gz", "sha256": "34f8…", "bytes": 79685174}, {...}]}, "run": {"accession": "SRR18490253", "layout": "PAIRED", "read_count": 909936, "files": [{"url": "https://ftp.sra.ebi.ac.uk/vol1/fastq/…_1.fastq.gz", "bytes": 48000000, "md5": "18bb…"}, {...}]}, "allowed_hosts": [...], "max_download_bytes": 20000000000, "result_path": "quant/7/result", "release_path": "quant/7/release"}`. A run found only in the SRA is one file `{"url": "https://sra-pub-run-odp.s3.amazonaws.com/sra/SRR…/SRR…", "bytes": …, "md5": "…", "format": "sra"}`. A file may list `"mirrors"`: other copies with the same md5 (OSDR's copy of an ENA file); the program tries the next one only when a source fails before its first byte, and the hosts are in `allowed_hosts`. Runs taken from OSDR itself carry the md5 of GeneLab's `*raw_md5sum*` list and the read count of its raw MultiQC report (FastQC "Total Sequences"; for paired runs, the reads of R1); a run is lent only when both are known. GEO samples are matched to their runs by the SRA experiment GEO links each sample to (`relation`), when ENA names the sample another way. The lease lasts 30 minutes plus one per 100 MB of reads.
* **Toolbox.** `GET toolboxes/{name}/{platform}` answers the toolbox's package list for one platform: `{"toolbox": "rnaseq-1", "platform": "osx-arm64", "packages": [{"name": "salmon", "version": "2.13.0", "url": "https://conda.anaconda.org/bioconda/osx-arm64/salmon-2.13.0-….conda", "sha256": "…", "size": …}, ...]}` (`404` for another name or platform). The program checks the SHA-256 of those exact bytes against `toolbox.lists`, installs the pinned micromamba (SHA-256 checked), downloads every package itself (conda-forge and bioconda on `conda.anaconda.org` only, each SHA-256 checked) and creates the environment offline, once per list. The core makes a list with `manage.py toolbox_lock <name>` (micromamba resolves the spec for each platform; nothing is installed) and keeps it in `reads/toolboxes/<name>.json`. `rnaseq-1`: python 3.12, salmon 2.13.0, sra-tools 3.4.1, snakemake-minimal 9.27.2 (82 to 148 MB). `rnaseq-2` (the toolbox of `quant/2`): the same plus fastp 1.4.0 (83 to 152 MB).
* **Workflow.** The steps run as a Snakemake workflow shipped inside the program (`workflows/quant.smk`); the task names it (`"workflow": "quant/1"`) and the program refuses any other: the core can never send code to run. The program downloads the reference files once (SHA-256 checked); the workflow builds the transcript-to-gene map and the index once per reference, then runs `salmon quant`. Reads from ENA or OSDR are **streamed through named pipes, computing each file's md5 on the way: they are never written to disk**. An SRA-only run is downloaded to a temporary folder (md5 checked), turned into FASTQ by `fasterq-dump` and deleted with it. The program refuses to send anything when an md5 or a size differs from the task's. It is off unless the person turns it on (`run --raw-reads`), because a run is a large download.
* **Trimming and the reads QC report (`quant/2`).** The task names the workflow: `quant/1` runs Salmon on the raw reads; `quant/2`, the one the server lends now, first runs fastp (`"trim": {"name": "fastp", "version": "1.4.0"}`; the program refuses another version). fastp reads the streamed run, trims adapters (detected from the overlap of the mates on paired runs; on single-end runs, the start of Illumina's TruSeq adapter) and low-quality bases, and drops reads that become too short or have too many N. What it keeps is written compressed in the run's temporary folder, read by Salmon and deleted: a quant/2 run needs about as much free disk as its download, for the length of the run (two pipes cannot carry it: fastp writes each mate's file in large blocks, Salmon reads the two in step, and each would wait for the other). fastp's report replaces FastQC: its HTML stays on the computer (`<data>/quant/reports/<run>.fastp.html`) and a summary goes with the result. One table is made by one workflow: when a study is complete, its runs quantified by another workflow (before the change) go back to waiting and are quantified again.
* `POST quant/{id}/result` with `{"engine": {"name": "salmon", "version": "2.13.0"}, "reference": "human-ens113", "md5": ["…", "…"], "genes": ["ENSG…", ...], "num_reads": [12.0, ...], "meta": {"num_processed": 909936, "num_mapped": 802268, "percent_mapped": 88.2, "library_types": ["ISR"], "expected_format": "ISR", "compatible_fragment_ratio": 0.95, "trim": {"reads_in": 909936, "reads_out": 905112, "bases_in": …, "bases_out": …, "q30_in": 0.93, "q30_out": 0.94, "gc_out": 0.49, "mean_length_in": 101, "mean_length_out": 99, "adapter_trimmed_reads": 41210, "adapter_trimmed_bases": …, "low_quality_reads": 3120, "too_short_reads": 1704, "too_many_n_reads": 0, "duplication_rate": 0.21, "insert_size_peak": 187}}, "workflow": "quant/2", "trim": {"name": "fastp", "version": "1.4.0"}, "seconds": 30.0, "cpu_seconds": 21.0}` (from Salmon's `quant.genes.sf`, `aux_info/meta_info.json` and `lib_format_counts.json`; `meta.trim` from fastp's `fastp.json`, reads counted in pairs for paired runs; `quant/1` sends no `trim`, and a program older than `quant/2` no `workflow`) answers `202` with `"status": "done"` or `"waiting_for_confirmation"`. It is refused (`422 invalid_request`) when the engine or reference is not the task's, the workflow or the trimming program is not the task's, an md5 differs from the archive's, the reads read differ from the archive's `read_count` (an incomplete download: `num_processed` for `quant/1`, `meta.trim.reads_in` for `quant/2`), Salmon's `num_processed` differs from the reads fastp kept (`meta.trim.reads_out`), or more reads are assigned than processed. The body may be up to 20 MB decompressed. `POST quant/{id}/release` gives the run back without blame.
* **Checking without re-computing.** Salmon 2 is deterministic: the same reads give byte-identical results on any computer and with any number of threads. The server hashes the genes and counts each computer sent. A run is accepted when two people sent the same hash, or when a single result was not picked for a second opinion (every newcomer's result is; 1 in 10 of a trusted member's, 1 in 20 of a veteran's). Different hashes wait for a third computer: the hash two people agree on wins, and the others are refused with a **strike**. Accepted results count as work (`SatelliteWork`, kind `quant/1`, `records` = 1 run) and earn no points.
* When every run of a study is done, the server adds up each sample's runs into one table of whole read counts (gene versions removed), serves it at `/reads/{accession}/counts.tsv.gz` and registers it as the study's counts file `{accession}_Salmon_by_SpaceBio_gene_counts.tsv.gz`. The expression import and `de/1` then take it like a table the authors published (a `de/1` task for it also lists the SpaceBio host in `allowed_hosts`).
* What leaves the computer for this kind: the gene counts, Salmon's summary (reads processed, mapping rate, library type), fastp's summary (`quant/2`: reads in and kept, quality, adapters, duplication), the md5s it computed, how long it took and the processor time.

### 11m. `amplicon/1`: 16S and ITS tables of studies GeneLab did not process, additive
* Most amplicon studies of NASA OSDR come with GeneLab's tables (imported by the core, `manage.py microbiome_import`). Some published only their raw reads. `manage.py microbiome_queue` makes one **job per target** (16S, ITS) of those studies: every sample of the assay with its raw FASTQ files (address, size and, when GeneLab published them, the md5 of its `*raw_md5sum*` list and the read count of its raw MultiQC report). A target GeneLab published a table for is not queued.
* One **target of a study** is one task (DADA2 learns its error model from the whole run, so the samples are not split). A program that lists `"amplicon/1"` in `capabilities` may be lent one after `quant/1` and before `fetch/1`, when its computer allows at least 2 cores, 6 GB of memory and 12 GB of free disk. The claim may carry `"amplicon_max_gb": 5` (the largest target the person accepts; the server's own ceiling is `SATELLITE_AMPLICON_MAX_GB`, 10). Jobs waiting for a second opinion come first, then the smallest. A person is never lent a job they already sent.
* The task: `{"id": 3, "kind": "amplicon/1", "pipeline": "SpaceBio amplicon (DADA2 + IDTAXA)", "workflow": "amplicon/1", "lease_until": "...", "study": "NASA OSDR OSD-414", "accession": "OSD-414", "target": "16S", "layout": "PAIRED", "tools": {"dada2": "1.38.0", "DECIPHER": "3.6.0", "cutadapt": "5.2"}, "toolbox": {"name": "amplicon-1", ...}, "training_set": {"key": "SILVA_SSU_r138_2_2024", "url": "https://drive.usercontent.google.com/download?id=…&export=download&confirm=t", "sha256": "61b0…", "bytes": 298544996}, "samples": [{"sample": "…", "files": [{"name": "GLDS-…_R1_raw.fastq.gz", "url": "https://osdr.nasa.gov/…", "bytes": 3105922, "md5": "…" or "", "reads": 41210 or 0}, {...}]}], "settings": {"max_ee": [2, 2], "trunc_q": 2, "min_len": 50, "taxonomy_threshold": 50, "primer_share": 0.3, "quality_floor": 25}, "allowed_hosts": [...], "max_download_bytes": 10000000000, "result_path": "amplicon/3/result", "release_path": "amplicon/3/release"}`. The lease lasts an hour plus one minute per 50 MB of reads and per 10 samples.
* **Toolbox** `amplicon-1` (installed like `rnaseq-2`): r-base 4.5.3, bioconductor-dada2 1.38.0, bioconductor-decipher 3.6.0, cutadapt 5.2 (378 to 446 MB). **Training sets**: DECIPHER's IDTAXA sets (SILVA SSU r138.2 for 16S, 299 MB; UNITE 2025 for ITS, 120 MB), downloaded once and kept, SHA-256 checked.
* **Workflow** (all in the program; the R script `workflows/amplicon.R` is a file of the program, the same one the core runs): the reads are downloaded to a temporary folder (DADA2 reads them several times), each file's size, md5 (when known) and read count checked against the task while it downloads (a dropped connection is retried); the common primers are looked for at the start of the reads (IUPAC, up to 2 mismatches, up to 7 spacer bases) and cut with cutadapt (`--discard-untrimmed`) when at least 30% of the reads have one (most facilities cut them already); 16S reads are truncated where their mean quality falls below 25 (never shorter than 100 bases); ITS reads are not truncated, cutadapt also cuts the other primer where short amplicons read into it, and when under 30% of whole pairs pass maxEE but the first reads alone do, only the first reads are used (`method.mates` says so); then DADA2 (filterAndTrim maxEE 2,2, truncQ 2, minLen 50, phiX removed; learnErrors; dada; mergePairs; removeBimeraDenovo consensus) and IDTAXA (threshold 50, both strands). The folder is deleted when the task ends.
* `POST amplicon/{id}/result` with `{"workflow": "amplicon/1", "tools": {...}, "training_set": "SILVA_SSU_r138_2_2024", "files": [{"name", "md5", "bytes", "reads"}, ...] (in the task's order), "method": {"primers": ["515F", "806R"], "trunc_len": [251, 250], "mates": "R1 and R2", "max_ee": [2, 2]}, "tables": {"counts": "<taxonomy-and-counts.tsv>", "fasta": "<ASVs.fasta>", "tracking": "<read-count-tracking.tsv>"}, "versions": ["R 4.5.3", "dada2 1.38.0", "DECIPHER 3.6.0"], "seconds": 900.0, "cpu_seconds": 3000.0}` answers `202` with `"status": "done"` or `"waiting_for_confirmation"`. The tables are GeneLab's formats (ASV_ID, the ranks, one column per sample). It is refused (`422 invalid_request`) when the workflow, tools or training set are not the task's; a file's size or md5 differs from the archive's or its read count from GeneLab's; the counts table names a sample not in the task or an ASV without its sequence; or a sample's counts do not add up to the reads the tracking says it kept (`dada2_chimera_removed`). The body may be up to 80 MB decompressed. `POST amplicon/{id}/release` gives the job back without blame.
* **Checking without re-computing.** DADA2 and IDTAXA give byte-identical tables for the same reads whatever the number of threads (measured 17 December 2026). The server hashes the three tables; a job is accepted as for `quant/1` (two people with the same hash, or one result not picked for a second opinion; the odd ones out get a strike). Accepted results count as work (`SatelliteWork`, kind `amplicon/1`, `records` = samples) and earn no points. The accepted tables are loaded as the study's microbiome table "computed by SpaceBio" (`{accession}_SpaceBio-amplicon_{target}-taxonomy-and-counts.tsv`, shown at `/microbiome/`).
* What leaves the computer for this kind: the three tables, the primers found, the truncation chosen, the size, md5 and read count of each file it read, how long it took and the processor time.

### 11n. `metagenome/1`: MetaPhlAn profiles of shotgun samples GeneLab did not process, additive
* NASA GeneLab processed 16 of the 25 shotgun metagenomics studies of OSDR (GL-DPPD-7107: MetaPhlAn, assembly, KO functions). The others published only their reads (`*_HRremoved_raw.fastq.gz`: human reads already removed). `manage.py microbiome_queue_shotgun` makes one **job per sample** of those studies (each file's address and size and, when GeneLab published them, the md5 of its `*raw_md5sum*` list and the read count of its raw MultiQC report). Studies with GeneLab's `Metaphlan-taxonomy` table, and long-read studies (no `_R1_`/`_R2_` files), are not queued.
* One **sample** is one task (shotgun samples are profiled independently). A program that lists `"metagenome/1"` in `capabilities` may be lent one after `amplicon/1` and before `fetch/1`, when its computer allows at least 4 cores, **24 GB of memory and 40 GB of free disk** (measured on the smallest OSD-989 sample: bowtie2 holds about 18 GB of MetaPhlAn's index, MetaPhlAn itself under 5 GB; the database takes 22 GB of disk). The claim may carry `"metagenome_max_gb": 5` (the largest sample the person accepts; the server's ceiling is `SATELLITE_METAGENOME_MAX_GB`, 10). Samples waiting for a second opinion come first, then the smallest. A person is never lent a sample they already sent; a computer that gave a sample back gets others for a day.
* The task: `{"id": 8, "kind": "metagenome/1", "pipeline": "SpaceBio shotgun metagenomics (fastp + MetaPhlAn 4, GeneLab GL-DPPD-7107-B)", "workflow": "metagenome/1", "lease_until": "...", "study": "NASA OSDR OSD-989", "accession": "OSD-989", "sample": "NASA-31_Adhesive-1_S5_L001", "layout": "PAIRED", "tools": {"metaphlan": "4.1.0", "bowtie2": "2.5.5", "fastp": "1.4.0"}, "toolbox": {"name": "metagenome-1", ...}, "database": {"key": "mpa_vJun23_CHOCOPhlAnSGB_202403", "url": "https://cmprod1.cibio.unitn.it/biobakery4/metaphlan_databases/mpa_vJun23_CHOCOPhlAnSGB_202403.tar", "md5": "d985…", "sha256": "a329…", "bytes": 3316336640, "index": {"url": "https://cmprod1.cibio.unitn.it/biobakery4/metaphlan_databases/bowtie2_indexes/mpa_vJun23_CHOCOPhlAnSGB_202403_bt2.tar", "md5": "8caae86b…", "sha256": "8f5fde97…", "bytes": 22989752320}}, "files": [{"name": "GLDS-800_metagenomics_…_R1_HRremoved_raw.fastq.gz", "url": "https://osdr.nasa.gov/…", "bytes": 5315279, "md5": "24de…" or "", "reads": 43181 or 0}, {...}], "settings": {"qualified_quality_phred": 20, "length_required": 50, "unclassified_estimation": true, "add_viruses": true}, "allowed_hosts": [...], "max_download_bytes": 10000000000, "result_path": "metagenome/8/result", "release_path": "metagenome/8/release"}`. The lease lasts an hour plus one minute per 20 MB of reads.
* **Toolbox** `metagenome-1` (installed like `rnaseq-2`): python 3.12, MetaPhlAn 4.1.0, bowtie2 2.5.5, fastp 1.4.0 (GeneLab names fastp 1.3.1, which has no ARM builds; 816 to 977 MB). **Database**: MetaPhlAn 4.1.0's own (`mpa_vJun23_CHOCOPhlAnSGB_202403`, the one GL-DPPD-7107-B uses), as `metaphlan --install` fetches it: the markers' tar (3.3 GB; `database.url`, SHA-256) and the prebuilt bowtie2 index (`database.index`: `…/bowtie2_indexes/mpa_vJun23_CHOCOPhlAnSGB_202403_bt2.tar`, 23 GB, the publisher's md5 and its SHA-256). The program streams each tar (never stored whole), keeps only the files MetaPhlAn reads (pkl, viral sequences and information, the six `.bt2l` files) and refuses the whole tar when its checksum differs. **Satellites never build the index** (building it on a 24 GB laptop filled its swap for hours).
* **Workflow** (all in the program): the reads are downloaded to a temporary folder, each file's size, md5 (when known) and read count checked while it downloads; fastp runs twice as in GeneLab's steps 2a and 2b (`--qualified_quality_phred 20 --length_required 50 --detect_adapter_for_pe`, first `--disable_trim_poly_g`, then `--trim_poly_g`); both mates go to MetaPhlAn in one file, as GeneLab gives them to HUMAnN (`metaphlan --input_type fastq --index mpa_vJun23_CHOCOPhlAnSGB_202403 --offline --unclassified_estimation --add_viruses --sample_id <sample>`). The folder is deleted when the task ends.
* `POST metagenome/{id}/result` with `{"workflow": "metagenome/1", "tools": {...}, "database": "mpa_vJun23_CHOCOPhlAnSGB_202403", "files": [{"name", "md5", "bytes", "reads"}, ...], "fastp": {"reads_in": 86362, "reads_out": 80114, "q30_in": 0.9, "q30_out": 0.95, "gc_out": 0.5, "duplication_rate": 0.1, "adapter_trimmed_reads": 1200}, "profile": "#mpa_vJun23_CHOCOPhlAnSGB_202403\n#80114 reads processed\n#clade_name\t…\nUNCLASSIFIED\t-1\t12.3\t\nk__Bacteria\t2\t87.7\t\n…", "versions": [...], "seconds": 600.0, "cpu_seconds": 3000.0}` (MetaPhlAn's profile without its command line, which names the computer's folders; reads counted with both mates) answers `202` with `"status": "done"` or `"waiting_for_confirmation"`. It is refused (`422 invalid_request`) when the workflow, tools or database are not the task's; a file's size or md5 differs from the archive's or its read count from GeneLab's; the two mates hold different numbers of reads; fastp's reads in are not the files' reads, or it kept more than it read; MetaPhlAn processed no reads, or more reads than fastp kept (fewer is normal: MetaPhlAn drops reads under 70 bases); or the kingdoms and the unclassified share do not add up to 100%. The body may be up to 20 MB. `POST metagenome/{id}/release` gives the sample back without blame.
* **Checking without re-computing.** The server hashes the normalised profile (the database line, the reads processed and the clade rows) and accepts a sample as for `amplicon/1`. Accepted results count as work (`SatelliteWork`, kind `metagenome/1`, `records` = 1 sample) and earn no points. When every sample of a study is done, the profiles make its table "computed by SpaceBio" (`{accession}_SpaceBio-metagenomics_MetaPhlAn-species-table.tsv`, target `shotgun`, unit `SGB`), stored like GeneLab's MetaPhlAn tables: one row per species (and one for the unclassified share) with its relative abundance in parts per million.
* What leaves the computer for this kind: the profile, fastp's summary, the size, md5 and read count of each file it read, how long it took and the processor time.

### 11o. `kraken/1`: Kraken2 reports of the same shotgun samples, for computers with less memory, additive

The samples of §11n, profiled as step 19 of GeneLab's GL-DPPD-7107-B, for computers that cannot hold MetaPhlAn's index. Each sample of a study
has one job per profiler (MetaPhlAn and Kraken2); each makes its own table. A `claim` with `"kraken/1"` in `capabilities` may get:

```json
{"id": 31, "kind": "kraken/1", "workflow": "kraken/1", "tools": {"kraken2": "2.1.6", "fastp": "1.4.0"},
 "toolbox": {"name": "kraken-1", "lists": {"<platform>": "<sha256>"}, "micromamba": {...}},
 "accession": "OSD-989", "sample": "...", "layout": "PAIRED", "files": [{"name", "url", "bytes", "md5", "reads"}],
 "database": {"key": "k2_pluspfp_08_GB_20250714", "url": "https://genome-idx.s3.amazonaws.com/kraken/k2_pluspfp_08_GB_20250714.tar.gz",
              "md5": "83ad2bb9…", "bytes": 5546851320, "files": {"hash.k2d": "<md5>", "opts.k2d": "<md5>", "taxo.k2d": "<md5>"}},
 "settings": {"qualified_quality_phred": 20, "length_required": 50, "paired": false, "confidence": 0.0},
 "allowed_hosts": [...], "max_download_bytes": 10000000000, "result_path": "metagenome/31/result", "release_path": "metagenome/31/release"}
```

* **Database.** Kraken2's PlusPFP database capped at 8 GB (the same libraries as GeneLab's full PlusPFP: RefSeq archaea, bacteria, viruses,
  plasmids, human, UniVec_Core, protozoa, fungi, plants; fewer k-mers kept). The client streams the tar (never stored whole), checks its md5
  and the md5 of `hash.k2d`, `opts.k2d` and `taxo.k2d` (from the publisher's `pluspfp_08_GB.md5`), and keeps only those three files (8.6 GB).
* **Run.** fastp twice as in §11n, then `kraken2 --db <folder> --gzip-compressed --threads N --use-names --report report.tsv R1 R2`
  **without `--paired`**, as GeneLab: each mate is classified on its own and the report counts reads, both mates.
* **Requirements.** `{"cpus": 2, "ram_gb": 12, "disk_free_gb": 20}`: Kraken2 loads the 8 GB hash table in memory.
* **Result**, to `result_path` (the same endpoints as §11n): `{"workflow", "tools", "database", "files", "fastp", "report", "versions",
  "seconds", "cpu_seconds"}`, `report` being Kraken2's `--report` as written. The core checks the files and fastp's counts as in §11n,
  that the report is one tree whose counts add up (each taxon's clade reads = its own + its children's clade reads), and that
  root + unclassified = the reads fastp kept. It hashes the normalised report (rank, taxid, clade reads, own reads, depth, name: not the
  percent column) and settles samples as in §11n.
* **Table.** When every sample of a study is done, the core builds GeneLab's species table (`merge_kraken_reports`: each species' clade
  reads, and the unclassified reads): target `kraken2`, unit `TAX`, read counts.

### 11p. Metatranscriptomes: the same tasks, their own tables

OSDR also holds the RNA reads of microbial communities (measurement type "metatranscriptome sequencing assay": OSD-572, OSD-573, OSD-574
and OSD-701 today), which NASA GeneLab published without a processed table. Profiling RNA reads takes the same steps as DNA reads, so their
samples are lent as ordinary `kraken/1` tasks: the same fields, tools, checks and digests, and nothing new for a satellite (a task does
not say whether its reads are DNA or RNA). They are not lent as `metagenome/1`: RNA reads are mostly ribosomal and few hit MetaPhlAn's
protein-coding markers (measured: 2 species and 92% unclassified, against 1,616 species with Kraken2). The server keeps them apart: a study's RNA samples make their own tables
(`…_SpaceBio-metatranscriptomics_…`), which show which organisms were active (ribosomal RNA included) rather than which were present, and
are never mixed with a DNA table. OSD-307 is not taken: its lanes were merged into single files and its authors published their own
Kraken reports.

### 11q. `isolate/1`: what is in an assembled isolate genome (Bakta and AMRFinderPlus), additive

Microbes isolated on the International Space Station and in spacecraft clean rooms: 24 genome-sequencing studies of NASA OSDR published the
assembled contigs of each isolate (a FASTA of a few MB) but nothing about what the genomes hold. A task is one such assembly. It uses the same
machinery as §11n/§11o (job, lending, two computers that must agree, endpoints `metagenome/<id>/result` and `metagenome/<id>/release`), with
`profiler: isolate` and `assay: genomics`. A `claim` with `"isolate/1"` in `capabilities` may get:

```json
{"id": 41, "kind": "isolate/1", "workflow": "isolate/1", "tools": {"bakta": "1.12.2", "amrfinderplus": "4.2.22"}, "group": "bacteria",
 "toolbox": {"name": "isolate-1", "lists": {"<platform>": "<sha256>"}, "micromamba": {...}},
 "accession": "OSD-302", "sample": "JC-0032", "files": [{"name": "GLDS-302_wgs_JC-0032.fasta.gz", "url": "...", "bytes": 1520039, "md5": "..."}],
 "database": {"key": "bakta-db-light-6.0+amrfinderplus-2026-10-29.1",
              "bakta": {"url": "https://zenodo.org/records/14916843/files/db-light.tar.xz", "md5": "4a6e059d...", "bytes": 1344199496},
              "amrfinder": {"version": "2026-10-29.1", "url": ".../database/4.2/2026-10-29.1/", "files": {"AMR.LIB": {"sha256": "...", "bytes": 0}}}},
 "settings": {"amrfinder_plus": true}, "allowed_hosts": [...], "max_download_bytes": 150000000, "result_path": "...", "release_path": "..."}
```

* **Groups.** `bacteria`: statistics, Bakta and AMRFinderPlus. `fungi` (Bakta annotates bacteria; about a third of the isolates are fungi): statistics
  only; `toolbox`, `database` and `tools` are empty and a fungal result carries no annotation.
* **Platforms.** macOS (Apple silicon, Intel) and Linux on x86 only (Bakta needs BLAST 2.17, which has no Linux ARM build). Fungi run anywhere.
* **Databases.** Bakta's light database (1.3 GB tar, md5 pinned; the tar's own, outdated AMRFinderPlus folder is not used) and AMRFinderPlus's
  database 2026-10-29.1 as 43 files each pinned by SHA-256, indexed with `amrfinder_index` and linked as `latest`. Both are kept after the first task.
* **Run.** Measure the FASTA (contigs, bases, largest, N50, L50, N, GC over A/C/G/T); `bakta --db <folder> --threads N --skip-plot --force`;
  `amrfinder -n <fasta> -d <folder>/amrfinderplus-db/latest --plus --threads N`. Both give identical output on any computer and any thread count.
* **Requirements.** `{"cpus": 2, "ram_gb": 4, "disk_free_gb": 8}`. Measured: 2 to 4 minutes for a 5 Mb genome, 3 GB at most.
* **Result** (`POST …/result`): `{"workflow", "tools", "group", "database" ("" for fungi), "files": [{"name", "bytes", "md5", "sha256"}],
  "assembly": {"contigs", "bases", "largest", "n50", "l50", "n_bases", "gc"}, "annotation": {"cds", "trna", "tmrna", "rrna", "ncrna", "ncrna_region",
  "crispr", "sorf", "gap", "pseudogene", "hypothetical", "orit", "oric", "oriv"} (null for fungi), "amr": [{"contig", "start", "stop", "strand",
  "symbol", "name", "type", "subtype", "klass", "subclass", "method", "coverage", "identity"}] (null for fungi), "versions", "seconds", "cpu_seconds"}`.
  The core checks every number for consistency, the SHA-256 and size of the file read, and compares the canonical text of two computers.
* **Storage.** An accepted result becomes one `IsolateGenome` row, listed at `/microbiome/isolates/` (MultiOmics access).

### 11r. `assemble/1`: contigs of an isolate studied only as raw reads (fastp and SPAdes), additive

A few genome-sequencing studies of NASA OSDR published only the reads of their isolates (OSD-233: twelve *Aspergillus nidulans* samples, 28 GB; Nanopore
studies are not taken). One task is one sample: a pair of FASTQ files of about 2 GB. Same machinery as §11n to §11q (`profiler: assemble`,
`assay: genomics`). A `claim` with `"assemble/1"` in `capabilities` may get:

```json
{"id": 52, "kind": "assemble/1", "workflow": "assemble/1", "tools": {"spades": "4.3.0", "fastp": "1.4.0"}, "database": null,
 "toolbox": {"name": "assemble-1", "lists": {"<platform>": "<sha256>"}, "micromamba": {...}},
 "accession": "OSD-233", "sample": "SRR7724118", "layout": "PAIRED", "files": [{"name": "GLDS-233_wgs_SRR7724118_1.fastq.gz", "url": "...", "bytes": 981331829, "md5": "", "reads": 0}, {...}],
 "settings": {"qualified_quality_phred": 20, "length_required": 50, "paired": true, "spades_mode": "isolate"},
 "allowed_hosts": [...], "max_download_bytes": 12000000000, "result_path": "...", "release_path": "..."}
```

* **Run.** fastp twice as in §11n (the archive lists no md5 or read count for these files: the size is checked, and the two files must hold the same number of
  reads), then `spades.py --isolate -1 R1 -2 R2 -o out -t N -m 12`. Measured on 110x of a 30 Mb fungus: 29 minutes with 8 threads, 8 GB at the peak; the
  contigs were identical with 8 and 2 threads.
* **Requirements.** `{"cpus": 4, "ram_gb": 12, "disk_free_gb": 25}`; the lease lasts 240 minutes. All four platforms have the toolbox.
* **Result** (`POST …/result`): `{"workflow", "tools", "database": "", "files": [{"name", "bytes", "md5", "reads"}], "fastp": {"reads_in", "reads_out", ...},
  "assembly": {"contigs", "bases", "largest", "n50", "l50", "n_bases", "gc"}, "contigs_sha256": "<SHA-256 of contigs.fasta>", "versions", "seconds", "cpu_seconds"}`.
  The contigs stay on the volunteer's computer and are deleted. Two computers must agree on the SHA-256, the statistics and the reads fastp kept.
* **Storage.** An accepted sample becomes an `IsolateGenome` (statistics only), listed with the others at `/microbiome/isolates/`.

### 11s. `chipseq/1`: where the fragments of a ChIP-seq run lie (fastp and bowtie2), additive

ChIP-seq, CUT&RUN and CUT&Tag studies of NASA OSDR and NCBI GEO that published only their reads. One task is one sequencing run of one sample (an
immunoprecipitation or its control). Same machinery as §11n to §11r (`profiler: chipseq`, `assay: chipseq`). A `claim` with `"chipseq/1"` in
`capabilities` (and optionally `metagenome_max_gb`) may get:

```json
{"id": 61, "kind": "chipseq/1", "workflow": "chipseq/1", "tools": {"bowtie2": "2.5.5", "fastp": "1.4.0"}, "database": "arabidopsis-ensp60",
 "toolbox": {"name": "chipseq-1", "lists": {"<platform>": "<sha256>"}, "micromamba": {...}},
 "genome": {"key": "arabidopsis-ensp60", "release": "Ensembl Plants 60, TAIR10", "url": "...fa.gz", "sha256": "...", "bytes": 36462703,
            "chromosomes": [["1", 30427671], ...], "organelles": ["Mt", "Pt"]},
 "accession": "OSD-496", "sample": "SRR6919522", "layout": "SINGLE", "files": [{"name": "SRR6919522.fastq.gz", "url": "...", "bytes": 1, "md5": "...", "reads": 1}],
 "settings": {"mapq": 30, "max_tags": 25000000, "length_required": 25},
 "allowed_hosts": [...], "max_download_bytes": 10000000000, "result_path": "...", "release_path": "..."}
```

* **Run.** `fastp --length_required 25` (paired: `--detect_adapter_for_pe`), then `bowtie2 --very-sensitive --seed 0 --no-unal` (paired: `-X 1000 --no-mixed
  --no-discordant --dovetail`) piped into `workflows/chipseq_tags.py`: reads with a mapping quality of at least `mapq`, on the chromosomes listed, one per position (single:
  the 5' end on its strand; paired: start and length). More than `max_tags` are thinned by a fixed rule. The index is built once from the genome's FASTA and kept.
* **Requirements.** `{"cpus": 2, "ram_gb": 8, "disk_free_gb": 15}`; the lease lasts 90 minutes plus one per 40 MB of reads. All four platforms have the toolbox.
* **Result** (`POST …/result`, up to 130 MB decompressed): `{"workflow", "tools", "database": "<genome key>", "files": [{"name", "bytes", "md5", "reads"}], "fastp": {"reads_in",
  "reads_out", ...}, "alignment": {"mapped", "organelle", "other_sequences", "low_mapq", "usable", "distinct", "once", "twice", "kept", "read_length"},
  "tags": "<base64 of the zlib-compressed SBT1 bytes>", "tags_sha256": "<SHA-256 of the SBT1 bytes>", "versions", "seconds", "cpu_seconds"}`.
* **SBT1.** The line `SBT1`, one line of JSON (`{"chromosomes": [[name, length, n, m], ...], "layout", "read_length"}`: `n` plus- and `m` minus-strand positions, or `n` fragments and 0),
  then the sorted positions as differences (unsigned 32 bits, all lowest bytes first, then the next ones) and, for paired reads, the lengths (16 bits, the same way).
* **Checks.** The core reads every position (inside its chromosome, in order, as many as counted). Two computers must agree on the SHA-256, the counts and the reads fastp kept.
* **Storage.** The positions go to the run's sample; when every sample of the study is there the core analyses it and shows it at `/chipseq/`.

### 11t. `mirna/1`: the microRNAs of a small RNA-seq sample (fastp and matching), additive

Small RNA-seq studies of NASA OSDR that published only their reads. One task is one sample, one file of single reads. Same machinery as §11n to §11s (`profiler: mirna`, `assay: mirna`).
A `claim` with `"mirna/1"` in `capabilities` (and optionally `metagenome_max_gb`) may get:

```json
{"id": 71, "kind": "mirna/1", "workflow": "mirna/1", "tools": {"fastp": "1.4.0", "counting": "1"}, "database": "mirbase-23.1-mmu-<8 characters>",
 "toolbox": {"name": "chipseq-1", "lists": {"<platform>": "<sha256>"}, "micromamba": {...}},
 "reference": {"key": "mirbase-23.1-mmu-<8 characters>", "sha256": "<of the JSON>", "hairpins": "<base64 of the gzip of the JSON [[name, sequence, [[mature, start, end], ...]], ...]>"},
 "accession": "OSD-334", "sample": "F1-Heart", "layout": "SINGLE", "files": [{"name": "..._RawData.fq.gz", "url": "...", "bytes": 1, "md5": "", "reads": 0}],
 "settings": {"adapter": "TGGAATTCTCGGGTGCCAAGG", "length_required": 16},
 "allowed_hosts": [...], "max_download_bytes": 5000000000, "result_path": "...", "release_path": "..."}
```

* **Run.** `fastp --adapter_sequence <adapter> --length_required 16`, then the program's `mirna_counting.py`, the same file as the core's `mirna/counting.py` (its `VERSION` is `tools.counting`): reads of 16 to 30
  bases, found in a hairpin exactly or else with one mismatch, belong to a mature microRNA when they start within 2 bases of it and end within 5; a read of n microRNAs gives 1/n to each.
* **Requirements.** `{"cpus": 2, "ram_gb": 4, "disk_free_gb": 5}`; the lease lasts 40 minutes plus one per 20 MB of reads.
* **Result** (`POST …/result`): `{"workflow", "tools", "database", "files": [{"name", "bytes", "md5", "reads"}], "fastp": {"reads_in", "reads_out", "adapter_trimmed_reads", ...},
  "counts": {"mmu-miR-1a-3p": 1234.5, ...}, "tally": {"reads", "too_short", "too_long", "unclear", "mirna", "exact", "hairpin", "other", "distinct"}, "lengths": {"22": 1000, ...}, "versions", "seconds", "cpu_seconds"}`.
* **Checks.** Names of the reference, numbers that add up, and two computers that send the same counts, tally and lengths.
* **Storage.** The counts go to the sample; when every sample of the study is there the core compares its groups and shows them at `/mirna/`.

### 11u. `chipseq/2`: reads from NCBI and long reads, additive

The same task as §11s with three differences. A program offers `chipseq/1`, `chipseq/2` or both.

* **Reads from NCBI.** `files` may be one entry with `"format": "sra", "source": "ncbi"`: the run's `.sra` file on NCBI's free copy at Amazon, with its size and md5 (both mates in one file). The program turns it into FASTQ
  with `fasterq-dump` (sra-tools 3.4.1, in the toolbox `chipseq-2`) and reports the one file, with the reads of both mates counted.
* **`settings.preset`** is `very-sensitive`, or `sensitive` when the reads are 100 bases or longer (measured on 150-base reads: about the same fragments in much less time).
* **`workflow`** is `chipseq/2`, and `tools` and `toolbox` are its own. The result, the checks and the storage are those of `chipseq/1`.

### 11v. `methyl/1`: the DNA methylation of a bisulfite sequencing run (Trim Galore and Bismark), additive

Bisulfite sequencing studies of NASA OSDR and NCBI GEO that published only their reads. One task is one sequencing run. Same machinery as §11n to §11u (`profiler: methyl`, `assay: methyl`).
A `claim` with `"methyl/1"` in `capabilities` (and optionally `metagenome_max_gb`) may get:

```json
{"id": 81, "kind": "methyl/1", "workflow": "methyl/1", "tools": {"bismark": "0.25.1", "bowtie2": "2.5.5", "trim-galore": "0.6.11"}, "database": "mouse-ens113",
 "toolbox": {"name": "methyl-1", "lists": {"<platform>": "<sha256>"}, "micromamba": {...}},
 "genome": {"key": "mouse-ens113", "url": "...fa.gz", "sha256": "...", "bytes": 1, "chromosomes": [["1", 195154279], ...], "organelles": ["MT"]},
 "accession": "OSD-…", "sample": "SRR…", "layout": "SINGLE", "files": [{"name": "SRR….sra", "url": "...", "bytes": 1, "md5": "...", "reads": 0, "format": "sra", "source": "ncbi"}],
 "settings": {"library": "rrbs", "strands": "directional", "max_sites": 45000000},
 "allowed_hosts": [...], "max_download_bytes": 10000000000, "result_path": "...", "release_path": "..."}
```

* **Run.** `trim_galore` (`--rrbs` when `library` is `rrbs`), `bismark --bowtie2` (`strands`: `directional`, `non_directional` or `pbat`), for `wgbs` `deduplicate_bismark` (in `rrbs` every fragment begins at a
  cut, so duplicates cannot be told and are kept), `bismark_methylation_extractor --comprehensive --bedGraph` (paired: `--no_overlap`), then `workflows/methyl_counts.py`. The genome is prepared once and kept.
* **Requirements.** `{"cpus": 4, "ram_gb": 16, "disk_free_gb": 60}`; the lease lasts four hours plus a minute per 8 MB of reads. All four platforms have the toolbox.
* **Result** (`POST …/result`, up to 200 MB decompressed): `{"workflow", "tools", "database", "files", "fastp": {"reads_in", "reads_out"} (before and after the trimming, both mates counted), "alignment": {"analysed",
  "unique", "duplicates", "chh_methylated", "chh_unmethylated", "sites", "methylated", "unmethylated"}, "sites": "<base64 of the zlib-compressed SBM1 bytes>", "sites_sha256", "versions", "seconds", "cpu_seconds"}`.
* **SBM1.** The line `SBM1`, one line of JSON (`{"chromosomes": [[name, length, n], ...]}`, the genome's, in its order), then for all the positions: the 1-based positions as differences (unsigned 32 bits, all lowest
  bytes first), the methylated reads and the unmethylated reads (16 bits each, the same way; 65,535 at the most). The two strands of a CpG are two positions.
* **Checks.** The core reads every position (inside its chromosome, in order, with at least one read, as many as counted) and refuses a result with fewer than 98% of them on CpGs of its own genome. Two computers must agree
  on the SHA-256 and the numbers.
* **Storage.** The accepted counts are written as Bismark's `.cov.gz`; when every run of the study is there, `methylation_import` brings it in and it is shown at `/methylation/`.

### Invitations and the administrator's approval of a login (website only, not part of the API)

* **Invitations.** An administrator adds a member by e-mail: the core makes a **one-time link** `/satellite/invite/<token>/` (`sbi_` + 43 characters; only a SHA-256 is stored; shown once, valid `SATELLITE_INVITE_DAYS` = 14 days by default, replaceable). The person signs in, reads the terms of section 9 and accepts. Accepting records **their own** consent (`satellite_consent_version`) and **pre-approves** their computers (`ContributorProfile.satellite_preapproved_at`): a device minted for a pre-approved member is approved at once even when `require_approval` is on. The account that accepts must carry the invited address (its own, or one the sign-in provider verified); every other failure (unknown, expired, used, cancelled, wrong account) is the same plain page, and the address is only shown masked (`b**@example.com`). One live invitation per address; guessing links is throttled (30 wrong tokens per address per hour). The page sets `Referrer-Policy: same-origin`: `no-referrer` would make browsers send `Origin: null` and Django would refuse the form.
* **Pre-approval without a link.** An address that already belongs to a member who accepted the terms is simply pre-approved (*Add a member*); *Trust* / *Require approval* in the Members table toggles it.
* **A login in progress.** The administrator can **approve it for their own account** (*Approve as me*; if they have not accepted the terms yet they are sent to the activation page to read them first) or **cancel** it. It is never approved for somebody else: nobody can give another person's consent. To connect a computer for someone else, invite them.
* **Audit.** `satellite.invite`, `invite_revoke`, `invite_accept` (by the member), `preapprove`, `unpreapprove`, `login_approve`, `login_cancel`, `rename`, besides the earlier `approve`, `deny`, `revoke`, `suspend`, `reinstate`, `control`. The *Activity* tab lists them.

### 11w. `proteome/1`: the proteins of one mass spectrometry study from its raw files (Sage and MS2Rescore), additive

Proteomics projects of the PRIDE Archive (and other ProteomeXchange repositories) whose Thermo raw files are public. One task is one whole study, since quantities are compared across all its runs. Same machinery as §11n to §11v (`profiler: proteome`, `assay: proteome`).
A `claim` with `"proteome/1"` in `capabilities` (and optionally `proteome_max_gb`, the largest study this computer takes) may get:

```json
{"id": 90, "kind": "proteome/1", "workflow": "proteome/1", "tools": {"sage": "0.14.7", "ms2rescore": "4.0.2", "thermorawfileparser": "2.0.0.dev", "table": "1"}, "database": "dradiodurans-2026-04",
 "toolbox": {"name": "proteome-1", "lists": {"<platform>": "<sha256>"}, "micromamba": {...}}, "reader": {"name": "thermoraw-1", ...the same form...},
 "accession": "PXD020047", "sample": "PXD020047", "proteome": {"key": "dradiodurans-2026-04", "sha256": "...", "bytes": 1234567, "path": "proteomes/dradiodurans-2026-04"},
 "models": {"HCD2019": [{"name", "url", "sha256"}, ...two files], "CID": [...], "TMT": [...]},
 "files": [{"name": "LEO1.raw", "url": "https://ftp.pride.ebi.ac.uk/...", "bytes": 912345678, "sha1": "... or empty when the archive gives none"}],
 "samples": [{"name": "LEO1", "files": ["LEO1.raw"]}], "settings": {"label": "lfq", "enzyme": "trypsin", "cysteine": "carbamidomethyl"}, "allowed_hosts": [...], "max_download_bytes": 100000000000, "result_path": "...", "release_path": "..."}
```

* `GET proteomes/<key>` gives the proteins to search (reviewed UniProt entries, or the whole proteome of a microbe, and 81 common contaminants named `Cont_`), FASTA in gzip; `proteome.sha256` is that of the unpacked bytes. It needs the token.
* `samples`: several files under one name are fractions or repeated runs of one sample. With TMT (`label` `tmt6`, `tmt10`, `tmt11`, `tmt16`, `tmt18`) a sample is a plex.
* **What the program runs.** Each raw file is downloaded in parts that are taken up where they were cut, checked and turned into mzML by ThermoRawFileParser, then deleted. The program reads from the mzML how the spectra were made and picks the settings: it refuses data-independent runs,
  runs made in different ways, ETD and low-resolution MS1. Sage searches all runs together (20 ppm; fragments 20 ppm or 0.5 Da; two missed cleavages; oxidation of methionine and acetylation of the protein's start; decoys made by reversing). MS2Rescore scores the matches again with the spectra
  (MS2PIP) and the retention times (DeepLC) predicted for them, one run at a time so that memory does not grow with the study; `workflows/proteome_rescore.py` then trains one model for all the runs. `workflows/proteome_table.py` keeps 1% of false discoveries among spectra, peptides and proteins (target against decoy of the same protein), groups the proteins that share all their peptides and gives each a quantity per sample: MaxLFQ (areas below a run's floor, that of 95% of the peptides identified in it, are not quantities), or
  the medians of the reporters.
* **Result.** `{"workflow", "tools", "database", "files": [{"name", "bytes", "sha1", "md5"}], "method", "runs", "totals", "contaminants", "table": "<base64 of the zlib-compressed JSON>", "table_sha256", "versions", "seconds", "cpu_seconds"}`. The table is `{"columns": [...], "proteins": [{"accessions",
  "contaminant", "peptides", "own", "used", "q", "values"}]}`, the values in log2 before any normalisation, `null` when not measured. No spectrum and no file is sent.
* **Checks.** The files are those of the task (size, and SHA-1 when the archive gives it); the columns are those the task implies; each protein is in the proteome and in one group; counts add up.
* **Agreement.** Two computers do not give the same last digits, so two results agree when they name nearly the same groups (at least 95% of all) and the quantities of each sample correlate at 0.99 or more. The first of the two is kept.
* **Hosts.** The archive of the files, `genesis.ugent.be` (the MS2PIP models, pinned by SHA-256) and the toolbox's hosts.
* **Platforms.** `osx-arm64` and `linux-64`. Thermo's library exists only for Intel, so `thermoraw-1` lists the Intel packages for a Mac with an Apple chip, which runs them with Rosetta.

### 11x. `metabolome/1`: the features of one LC-MS metabolomics study from its files (OpenMS and MassBank), additive

Metabolomics studies of MetaboLights with `.mzML` or Thermo `.raw` files. One task is one whole study, since features are linked, and measured, over all its runs. Same machinery as §11n to §11w (`profiler: metabolome`, `assay: metabolome`).
A `claim` with `"metabolome/1"` in `capabilities` (and optionally `metabolome_max_gb`, the largest study this computer takes) may get:

```json
{"id": 91, "kind": "metabolome/1", "workflow": "metabolome/1", "tools": {"openms": "3.6.0", "matchms": "1.0.0", "massbank": "2026.11", "thermorawfileparser": "2.0.0.dev", "table": "1"},
 "toolbox": {"name": "metabolome-1", "lists": {"<platform>": "<sha256>"}, "micromamba": {...}}, "reader": {"name": "thermoraw-1", ...the same form, used only for .raw files...},
 "accession": "MTBLS14057", "sample": "MTBLS14057", "library": {"name": "MassBank_NISTformat.msp", "url": "https://github.com/MassBank/...", "bytes": 142757785, "sha256": "..."},
 "files": [{"name": "DERIVED_FILES/POS/C1.mzML", "url": "https://ftp.ebi.ac.uk/...", "bytes": 38100000, "sha256": "...", "sample": "C_1", "modes": ["positive"]}],
 "samples": ["C_1", "..."], "settings": {"ppm": 5, "min_runs": 3}, "allowed_hosts": [...], "max_download_bytes": 60000000000, "result_path": "...", "release_path": "..."}
```

* `modes`: the ion modes a file holds; one that alternates has both. Every sample has one file for each mode the study has. Pooled controls and blanks are samples like the others: the program is not told which they are.
* `settings.ppm`: how far an m/z may be from itself between runs (5 for an Orbitrap, 15 for a time-of-flight). `min_runs`: a feature found in fewer runs is not kept.
* **What the program runs.** `workflows/metabolome_table.py`: profile spectra are centroided (PeakPickerHiRes); mass traces, chromatographic peaks and isotopes are found in every run (MassTraceDetection, ElutionPeakDetection, FeatureFindingMetabo; the noise is the median peak of the study, or the level that leaves 400 peaks a scan when that is higher); runs are linked with
  retention times aligned (FeatureGroupingAlgorithmKD); each feature is then integrated again in every run at its aligned time, so that a value is missing only where there is no signal; ions of one compound are joined by mass difference, time (2 s) and correlation over the runs (0.8); fragment spectra are
  compared with MassBank's by spectral entropy (matchms; at least 0.75, three fragments in common).
* **Result.** `{"workflow", "tools", "files": [{"name", "bytes", "sha256"}], "runs", "totals", "table": "<base64 of the zlib-compressed JSON>", "table_sha256", "versions", "seconds", "cpu_seconds"}`. The table is `{"modes": {"positive": {"columns": [...], "features": [{"mz", "rt" (seconds), "group", "ion", "charge",
  "spectrum" (null, or {"name", "record", "inchikey", "formula", "ion", "score", "peaks"}), "values"}]}}}`, areas as measured, before any normalisation, `null` where there is no signal. No spectrum and no file is sent.
* **Checks.** The files are those of the task (size and SHA-256); modes and columns are those the task implies; masses, times, ions and areas can be; counts add up.
* **Agreement.** Two results agree when at least 90% of the features are in both (5 ppm, 5 s) and, in every run, the areas correlate at 0.98 or more. The first of the two is kept.
* **Hosts.** `ftp.ebi.ac.uk` (files by the names MetaboLights publishes; its folders are never listed), GitHub (MassBank's release, pinned by SHA-256) and the toolbox's hosts.
* **Platforms.** `osx-arm64` and `osx-64` with macOS 14 or later, and `linux-64`; `.raw` files only where `thermoraw-1` runs (`osx-arm64` with Rosetta, `linux-64`).

### 11y. `singlecell/1`: the cell types of one single-cell study from its published count matrices (scanpy), additive

Single-cell RNA-seq studies of NCBI GEO (10x matrices, one set per sample) and of NASA GeneLab (STARsolo). One task is one study, or one tissue of a study that has many, since its cells are grouped together. No reads are involved. Same machinery as §11n to §11x (`profiler: singlecell`, `assay: singlecell`).
A `claim` with `"singlecell/1"` in `capabilities` (and optionally `singlecell_max_gb`, the largest study this computer takes) may get:

```json
{"id": 95, "kind": "singlecell/1", "workflow": "singlecell/1", "tools": {"scanpy": "1.10.4", "anndata": "0.10.9", "engine": "2"},
 "toolbox": {"name": "singlecell-1", "lists": {"<platform>": "<sha256>"}, "micromamba": {...}}, "accession": "GSE295428", "sample": "GSE295428-Marrow",
 "files": [{"name": "GSM8947879_..._matrix.mtx.gz", "url": "https://ftp.ncbi.nlm.nih.gov/geo/samples/...", "bytes": 24100000, "sample": "GSM8947879_...", "role": "matrix"}],
 "settings": {"markers": {"T cells": ["Cd3e", "..."]}}, "allowed_hosts": [...], "max_download_bytes": 20000000000, "result_path": "...", "release_path": "..."}
```

* `role`: a sample is one `h5`, one `zip` (STARsolo's `Gene` folder), or `matrix`, `features` and `barcodes`. The archives publish no checksum for these files: the program checks the size and reports the SHA-256 of what it read; two computers must have read the same.
* `settings.markers`: the genes each cell type is known by in that tissue. The program is not told which samples flew.
* **What the program runs.** `workflows/singlecell/engine.py`, the same file the core uses (`engine` in `tools` is its version): empty droplets, damaged cells and doublets left out, free RNA taken away, cells grouped (PCA in double precision, exact neighbours, the best of ten Leiden starts) and each group named by its marker genes, UMAP.
* **Result.** `{"workflow", "tools", "files": [{"name", "bytes", "sha256"}], "notes": {"<sample>": {"empty", "empty_cut", "droplets", "genes"}}, "cells", "types", "found": "<base64 of the zlib-compressed JSON>", "found_sha256", "versions", "seconds", "cpu_seconds"}`. `found` has `qc`, `clusters`, `types`, `by_sample`, `cells`,
  `ambient`, `genes`, `embedding` (the points of the maps) and `pseudobulk` (molecules per gene, added up per cell type and sample). No matrix is sent.
* **Checks.** The files are those of the task; samples and types are those the task implies; cells add up over groups, types and samples; counts are whole numbers. Grouping depends on the last digits of the arithmetic, so two results agree when every sample kept the same number of cells within 2%, at least 90% of its cells have the same types, and the log counts of
  every type with 5% of the cells or more correlate at 0.98 or above. The core computes the comparisons between groups.
