# Changelog

## 0.4.0 (2026-12-15)

Contract v1, additive: `machine` in the claim, `cpu_seconds` in a batch, `tokens` in a model answer.

* **The work fits the computer.** The program reads the cores, the memory, the free disk space, the graphics acceleration (Apple `mps`, NVIDIA `cuda`) and the power supply, with the standard library only. By default it lets SpaceBio use **half the cores and half the memory**; `--max-cpu 4` / `--max-cpu 75%` and `--max-ram 8G` / `--max-ram 50%` change it (or `SPACEBIO_SATELLITE_MAX_CPU` / `SPACEBIO_SATELLITE_MAX_RAM`).
* **Each claim carries that budget**, rounded to whole numbers and with nothing that identifies the machine, so the server only offers work the computer can do. When everything it could offer needs more, the run says what is missing (for example "chat/1: needs 12 GB of memory") instead of waiting silently.
* **Threads follow the budget.** `OMP_NUM_THREADS` and the BLAS / Accelerate / MKL equivalents (and PyTorch, when loaded) are capped to the cores you allow, and with `--chat` Ollama is told the same through `num_thread`.
* **Your own work comes first.** The program runs at a lower priority (`--no-nice` to turn it off) and a laptop on battery waits until it is plugged in (`--allow-battery` to work anyway).
* **The processing you lend is counted.** Each claim also carries the computer's own cores and memory (whole numbers); each batch carries the processor time the program used for it (`cpu_seconds`), and each `--chat` answer the tokens Ollama read and wrote. SpaceBio keeps one record per finished task, so it can count the hours each person and each computer lent.
* `status` shows the machine, the budget, which kinds of work it can run, and what all your computers lent so far (`--json`: `machine`, `can_run`, `processing`).
* `privacy` lists all of this among what is sent and kept.

## 0.3.0 (2026-12-15)

Contract v1, additive kind `chat/1`.

* **`run --chat` / `--chat-only`: write for SpaceBio with your local model.** On an administrator's computer, the program also takes language-model work: SpaceBio sends the exact Ollama request for a video or post script, the program runs it on the Ollama of this computer and sends the text back; SpaceBio checks it before anything is used. It only talks to Ollama on 127.0.0.1 / localhost (`--ollama`), only runs the models you allow (`--model`, default `gemma3:12b`), and refuses anything else. `--chat-only` does no paper searches and asks for work every few seconds, so keep it running while SpaceBio's jobs need scripts.

## 0.2.0 (2026-11-24)

Still contract v1 (`harvest/1`, `paper/1`); works with servers that do not ask for approval, exactly as before.

* **`contributions`: what you added.** Lists the papers your work put into SpaceBio, newest first, with title, journal, link and points; `--new` / `--completed` filter, `--limit` / `--page` page through (`--json` for scripts). The same list is on the website, at "What you added" (`/contribute/mine/`), with a CSV download.
* **Approval by an administrator.** When the server requires it, a freshly connected computer waits until an administrator approves it. `login` and `status` say so (and `--json` carries `approval`: `pending` or `approved`), and `run` stops with exit code 4 and a clear hint instead of failing obscurely.
* **No more piling up on a server that is not checking batches.** If the server has not given a verdict for 3 batches in a row, `run` stops with a message saying the problem is on the server's side and that nothing is lost: the batches stay in the outbox and their verdicts are collected on the next run. Before, the program kept harvesting and sending for hours.
* **Searches are exact phrases.** The keyword is searched in quotes, so a task brings the papers that contain it and not whatever shares a few of its words (Europe PMC, PubMed and OpenAlex; the server builds those URLs). Crossref cannot search a phrase, so the program checks it itself: only papers whose title or abstract contain the keyword (whole words, any case) are sent, the line of the run says how many were left out, and it gives up after 3 pages in a row without a match. Before, a Crossref task sent ~1000 papers of which almost all were thrown away by the server.
* **A task is never done twice.** If the server offers a task whose batch was already sent and is still being checked, it is skipped instead of harvested and sent again.
* **A clearer error when the server is the wrong one.** "did not answer with the documented JSON" now names the server, the HTTP status and the content type, and suggests `--server` / `SPACEBIO_SATELLITE_URL`.
* The "still being checked" line now says what it means: the server did not give a verdict within 3 minutes, the batch is safe in the outbox.
* `devtools/mock_core.py`: `--approval-seconds` simulates an administrator who approves after a while.

## 0.1.0 (2026-11-23)

First version. Implements contract v1 (`harvest/1`, `paper/1`).

* Commands: `login` (device flow), `logout`, `status`, `run`, `focus`, `outbox`, `history`, `privacy`, `doctor`, `version`; `--json`, `--quiet`, `--verbose`, `--server`.
* Readers for Europe PMC, PubMed (esearch + efetch), Crossref and OpenAlex, tested against real recorded answers and checked live against the public APIs.
* Token in the OS keyring (explicit opt-in for a private file); settings without secrets.
* Local outbox: batches saved before sending, idempotent resend, verdict collection, history.
* Guarded fetcher: allowed hosts only, https, pacing, redirect and size limits, own API keys per host.
* Graceful handling of busy databases, databases that need an API key (OpenAlex paging), expired leases, a down server, suspension, Ctrl-C.
* `devtools/mock_core.py`: a stand-in core and databases for tests and offline demos.
