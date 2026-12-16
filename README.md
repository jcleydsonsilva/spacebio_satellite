# SpaceBio Satellite

A small command-line program that lets you **lend a little of your computer to SpaceBio**.

It asks the SpaceBio core for a small task ("search *microgravity* in Europe PMC for 2023"), runs that search against the public scientific databases **from your computer**, cleans the papers it finds and sends them back. The core then checks a sample of every batch against the original source before it accepts anything. You earn points and a place in the (opt-in) community ranking.

> **Status: alpha.** The program works with the production site, https://www.spacebio.space. Besides papers it can lend your computer for meaning-search vectors, entities in papers, gene-expression comparisons and the requests of SpaceBio's weekly data collections (see *Install*). It is tested against a faithful stand-in of the SpaceBio core ([`devtools/mock_core.py`](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/devtools/mock_core.py)) and against recorded answers of the real databases. The API contract is in [`docs/CONTRACT.md`](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/docs/CONTRACT.md).

## What it does, and what it never does

| It does | It never does |
|---|---|
| Fetch papers (title, abstract, authors, journal, year, identifiers) from Europe PMC, PubMed, Crossref and OpenAlex | Delete, merge or edit anything in SpaceBio: it can only **add** records |
| Talk **only** to the hosts the core lists for each task, over https, at a polite pace | Post anything anywhere, or run any other pipeline of SpaceBio |
| Keep your access token in the operating system's keyring | Send your IP, user name, host name, files, other programs or your own API keys to SpaceBio |
| Save every batch locally before sending it, so a crash loses nothing | Run in the background by itself: it works only while you run it |
| Show exactly what would be sent (`--dry-run`) | Follow a redirect to a host the task did not allow |

Run `spacebio-satellite privacy` for the full statement.

## Install

You need Python 3.10 or newer.

```bash
pipx install spacebio-satellite          # recommended: its own isolated environment
# or
pip install spacebio-satellite
```

`pipx upgrade spacebio-satellite` updates it. If you installed it from GitHub before it was on PyPI, switch once with `pipx install --force spacebio-satellite`.

The development version, straight from GitHub:

```bash
pipx install git+https://github.com/jcleydsonsilva/spacebio_satellite
```

From a clone of this repository:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

Two commands are installed and are identical: `spacebio-satellite` and the short `sbsat`.

**Optional: meaning-search vectors.** To lend the computer for the papers' vectors too (task `embed/1`), install the `vectors` extra. It adds PyTorch and sentence-transformers (about 2 GB) and needs 2 cores, 3 GB of memory and 3 GB of free disk:

```bash
pipx install "spacebio-satellite[vectors]"
# or, in an environment that already has the program
pip install "spacebio-satellite[vectors]"
```

**Optional: entities in papers.** The `entities` extra (task `ner/1`) adds transformers and PyTorch. The program then reads papers with seven pinned biomedical models to find genes, species, drugs and diseases. It needs 2 cores, 4 GB of memory and 7 GB of free disk (the models are downloaded once).

**Optional: gene expression.** The `expression` extra (task `de/1`) adds pydeseq2 0.4.12. The program then computes DESeq2 comparisons for studies that published only a count table. It needs 2 cores, 4 GB of memory and 2 GB of free disk.

```bash
pipx install "spacebio-satellite[vectors,entities,expression]"
```

Each extra is turned off for one run with `--no-vectors`, `--no-entities` or `--no-expression`.

**Slow requests (no extra needed).** By default the program also accepts `fetch/1`: a few addresses of Launch Library 2, which allows 15 requests an hour for each internet address. It fetches them one every four minutes and uses almost no processor time. It also accepts `fetch/2`: the requests of SpaceBio's weekly collections (NASA OSDR, NCBI GEO, Grants.gov, USAspending, Crossref, DataCite, Wikidata), at most one a second per database. `--no-fetch` turns both off.

## First steps

```bash
spacebio-satellite privacy            # 1. read what leaves your computer
spacebio-satellite login              # 2. connect this computer (you approve in your browser)
spacebio-satellite run --dry-run      # 3. see what one task would send, sending nothing
spacebio-satellite run --for 30m      # 4. work for half an hour
spacebio-satellite status             # your points, limits and outbox
```

**Login** uses the *device flow*: the terminal shows an address and a short code, you open the address in your browser (where you are already signed in to SpaceBio with Google), check the code, read the consent text and approve. The terminal then receives a token. You never type a password in the terminal.

## Commands

| Command | What it does |
|---|---|
| `login [--label NAME] [--no-browser] [--allow-plaintext-token]` | Connect this computer. `--label` names it in your devices list on the website. |
| `logout [--local-only]` | Revoke this device on the server and delete the local token. |
| `status` | Your account state, tier, points today and left, focus, outbox and local totals, and this machine: its budget and which kinds of work it can run. |
| `run [options]` | Work. See below. |
| `focus [WORDS...] [--clear]` | Show or set the topics you prefer (kept on your account). |
| `outbox [--flush] [--clear [--yes]]` | List, send or discard batches saved locally and not yet confirmed. |
| `history [-n N]` | What the core decided about your recent batches. |
| `contributions [--new\|--completed] [--limit N] [--page N]` | The papers you added to SpaceBio, with title, link and points (the same list as the website's "What you added" page). |
| `privacy` | What leaves your computer. |
| `doctor` | Check Python, keyring, folders, server, version, clock, login and outbox. |
| `version` | Print the version. |

Options valid for every command, before or after it: `--server URL`, `--json`, `-q/--quiet`, `-v/--verbose`.

### `run`

```bash
spacebio-satellite run --for 1h30m                       # stop starting tasks after 90 minutes
spacebio-satellite run --max-tasks 5                      # five tasks, then stop
spacebio-satellite run --once                             # ask once; stop even if there is nothing to do
spacebio-satellite run --focus radiation,plants --focus-only
spacebio-satellite run --skip-source openalex
spacebio-satellite run --dry-run --show-payload           # fetch one task, print the exact batch, send nothing
spacebio-satellite run --max-cpu 75% --max-ram 12G        # lend more of a big computer
```

| Option | Meaning |
|---|---|
| `--for TIME` | Work this long (`30m`, `2h`, `1h30m`, `90s`; a unit is always required). No new task starts after it; the one in hand finishes. |
| `--max-tasks N` | Stop after N tasks. |
| `--once` | One claim, then stop. |
| `--dry-run` | Fetch and clean one task but **send nothing and lease nothing**. Pending batches of earlier runs are left alone. |
| `--show-payload` | With `--dry-run`, print the batch as it would be sent. |
| `--focus WORDS` | Prefer tasks about these keywords (comma separated, repeatable). `--focus-only` accepts nothing else. |
| `--skip-source NAME` | Never take tasks for this database (`europepmc`, `pubmed`, `crossref`, `openalex`). |
| `--no-wait` | Do not wait for the verdict after sending; it is collected on the next run. |
| `--max-batch-records N` | Send at most N records per batch (the server's limit still applies). |
| `--max-cpu N\|P%` | Cores the work may use: a number (`4`) or a share (`75%`). Default: half. Also `SPACEBIO_SATELLITE_MAX_CPU`. |
| `--max-ram GB\|P%` | Memory the work may use: gigabytes (`8`, `8G`) or a share (`50%`). Default: half. Also `SPACEBIO_SATELLITE_MAX_RAM`. |
| `--allow-battery` | Keep working on battery. By default a laptop waits until it is plugged in. Also `SPACEBIO_SATELLITE_ALLOW_BATTERY=1`. |
| `--no-nice` | Do not lower the program's priority. By default your own programs come first. |

### Fitting the work to your computer

The program reads the cores, the memory, the free disk space, the graphics acceleration (Apple `mps`, NVIDIA `cuda`) and the power supply, using the standard library only. With each request for work it sends the **budget you allow**, in whole numbers (cores, gigabytes of memory, free gigabytes, kind of acceleration) and nothing that identifies the machine; SpaceBio then offers only the kinds of work that fit. `status` shows the budget and which kinds this computer can run; when nothing fits, `run` says what is missing (for example `chat/1: needs 12 GB of memory`).

It also sends the computer's own cores and memory (whole numbers), and with each batch the processor time the program used for it (with `--chat`, the tokens the model read and wrote), so SpaceBio can count the processing each person lends; `status` shows the total of all your computers.

The threads of the numeric libraries (OpenMP, BLAS, Accelerate, MKL, PyTorch) are capped to the cores you allow, and with `--chat` Ollama is told the same (`num_thread`), so the program never takes more of the processor than you gave it.

With no limit given, `run` works until you press **Ctrl-C**. The first Ctrl-C finishes cleanly (the task in hand is given back and nothing is lost); a second one stops at once.

### Meaning-search vectors

With the `vectors` extra installed, `run` also offers `embed/1` (turn it off with `--no-vectors`): SpaceBio lends a handful of papers that have no vector yet, the program reads their public abstracts with the S-BioBert model and sends back the vectors (768 numbers per paper). This work comes before new paper searches. The program runs **only** the model and revision written into it and refuses a task that names any other, so SpaceBio can never make it download something else; the model (about 420 MB) is downloaded from Hugging Face the first time. SpaceBio re-computes a sample of every lease before saving anything, and one vector that does not agree counts a strike. It uses the cores you allow and the graphics acceleration it found (`mps`, `cuda`).

### Scripts

`--json` prints one JSON object per line on stdout: events (`login_code`, `batch`, `dry_run`) and a final result. Messages for humans go to stderr as usual. Combine with the exit codes below.

## Writing scripts for SpaceBio (administrators only)

SpaceBio's server has no language model. An administrator's computer with [Ollama](https://ollama.com) can write the scripts of its videos and posts:

```bash
ollama pull gemma3:12b
spacebio-satellite run --chat-only            # keep it running; SpaceBio's jobs send work when they need a script
spacebio-satellite run --chat --for 2h        # scripts and paper searches
```

| Option | Meaning |
|---|---|
| `--chat` | Also take language-model work (`chat/1`). The server gives it only to administrators' computers. |
| `--chat-only` | Only that: no paper searches. |
| `--ollama URL` | Your Ollama, which must be on this computer (default `http://127.0.0.1:11434`). |
| `--model NAME` | Models SpaceBio may ask for (default `gemma3:12b`; repeatable). Any other model is refused. |

The program runs the exact request SpaceBio sends on your local Ollama and sends back only the model's text; SpaceBio checks every script before it is used.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Other failure (also: `doctor` found a failed check) |
| 2 | Wrong usage (bad option, bad duration) |
| 3 | You need to log in (no token, or it expired or was revoked) |
| 4 | Not allowed: account suspended, consent missing or outdated, login refused |
| 5 | This program is too old for the server: update it |
| 6 | Network problem or the server is unavailable |
| 130 | You stopped it with Ctrl-C |

## Where things are stored

| What | Where |
|---|---|
| Access token | Your OS keyring (macOS Keychain, Windows Credential Locker, Secret Service/KWallet on Linux). Never in the settings file. |
| Settings (server, device label, token expiry; **no secrets**) | `config.json` in the platform config folder (`~/Library/Application Support/spacebio-satellite`, `~/.config/spacebio-satellite`, `%APPDATA%\spacebio-satellite`...) |
| Outbox and history | `outbox.sqlite3` in the platform data folder |

If your machine has no usable keyring (a headless server, a container) `login` refuses to store the token unless you choose: set the `SPACEBIO_SATELLITE_TOKEN` environment variable, or pass `--allow-plaintext-token` to keep it in a file only you can read (mode 0600). `doctor` tells you which situation you are in.

### Environment variables

| Variable | Use |
|---|---|
| `SPACEBIO_SATELLITE_URL` | The server (default `https://www.spacebio.space`; `spacebio.space` means the same). Plain `http://` is accepted only for `localhost`. |
| `SPACEBIO_SATELLITE_TOKEN` | A token to use instead of the keyring (headless machines). |
| `SPACEBIO_SATELLITE_HOME` | Keep config and data in one folder (portable use, tests, demos). |
| `OPENALEX_API_KEY` | Your own free OpenAlex key. **OpenAlex now needs one to read more than the first page of a search.** Without it the program still contributes the first page and tells you so. Get one at <https://openalex.org/settings/api>. |
| `NCBI_API_KEY` | Your own NCBI key (optional; raises PubMed's rate limit). |

Your API keys are added **only** to requests that go straight to their own database. They are never sent to SpaceBio and never appear in any output.

Behind a proxy? The standard `HTTPS_PROXY` / `HTTP_PROXY` variables are honoured.

## Troubleshooting

Start with `spacebio-satellite doctor`.

* **"No secure credential manager is available"**: see *Where things are stored* above.
* **"clock … apart from the server"**: leases depend on time; fix your system clock.
* **Exit 5 / "update"**: `pipx upgrade spacebio-satellite` (or `pip install -U spacebio-satellite`).
* **OpenAlex warnings about a key**: set `OPENALEX_API_KEY`, or ignore them (the first page is still contributed) or add `--skip-source openalex`.
* **A batch stays in the outbox**: the network or server was unavailable. `spacebio-satellite outbox --flush` sends it; resending is always safe.
* **"rejected … verification_failed"**: a record did not match its source. This counts as a strike (three suspend the account). Please open an issue if you did not modify the program.

## Try it without the real server

A stand-in core and stand-in databases (serving real recorded answers) ship with the repository:

```bash
python devtools/mock_core.py --port 8765 --tasks 6        # terminal 1

export SPACEBIO_SATELLITE_URL=http://127.0.0.1:8765         # terminal 2
export SPACEBIO_SATELLITE_HOME=/tmp/satellite-demo          # keeps the demo apart from your real settings
spacebio-satellite login --no-browser --allow-plaintext-token
spacebio-satellite run --max-tasks 4
spacebio-satellite history
```

## Development

```bash
pip install -e ".[dev]"
pytest                       # no network, never touches your real keyring
```

* `src/spacebio_satellite/`: `cli` (commands), `api` (the contract's endpoints), `auth` (device flow), `runner` (the work loop), `sources/` (one reader per database), `fetcher` (the only code that talks to the databases), `cleaning` (`paper/1` rules), `outbox` (SQLite), `credentials`, `config`, `output`, `privacy`, `errors`.
* [`docs/ARCHITECTURE.md`](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/docs/ARCHITECTURE.md): how the pieces fit, and how to add a database or a task kind.
* [`docs/CONTRACT.md`](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/docs/CONTRACT.md): the API contract with the SpaceBio core (a mirror; the core owns it).
* `tests/fixtures/`: real answers recorded from the four databases. The readers are tested against them, not against invented data.

See [CONTRIBUTING.md](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/CONTRIBUTING.md) and [SECURITY.md](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/SECURITY.md).

## Roadmap (not implemented)

The contract reserves `complete/1` (fill in missing abstracts or identifiers) and `mirror/1` (shards of the research-data mirrors). This version runs `harvest/1`, `fetch/1`, `fetch/2`, `embed/1` (with the `vectors` extra), `ner/1` (`entities`), `de/1` (`expression`) and, on administrators' computers, `chat/1`, and gives back any other kind it is handed.

## License

MIT (see [LICENSE](https://github.com/jcleydsonsilva/spacebio_satellite/blob/main/LICENSE)).
