# Contributing

Thank you for helping. This is a small, deliberately boring program: please keep it that way.

## Set up and test

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest                    # no network; never touches your real keyring or settings
```

Tests run with an in-memory keyring, a private `SPACEBIO_SATELLITE_HOME` and a fake clock (see `tests/conftest.py`), against `devtools/mock_core.py`. If your change needs the contract to change, change the core's `contrib/SATELLITE_API.md` first (the core owns it) and mirror it into `docs/CONTRACT.md`.

## Rules of the house

1. **It only adds.** No feature may delete, edit, merge or publish anything on SpaceBio's side.
2. **Nothing personal leaves the computer.** If you add a field to a request, update `privacy.py`, `docs/CONTRACT.md` and the privacy test.
3. **The token is never printed or stored in plain settings.** `tests/test_cli.py::test_the_token_never_appears_in_any_output` must stay green.
4. **Only listed hosts.** All traffic to public databases goes through `fetcher.SourceHttp`.
5. **Parsers are tested against real recorded answers** in `tests/fixtures/`, not invented ones.
6. **Add dependencies only with a strong reason.** Four is already the budget.
7. **Failures are exceptions with an exit code** (`errors.py`) and a hint for the person; no bare tracebacks reach the user.

## Style

`ruff check src devtools tests` should be clean. Comments explain *why*. User-facing messages are plain English, short, and say what to do next.

## Releasing

The package is published on PyPI by GitHub Actions (`.github/workflows/publish.yml`) when a version tag is pushed. PyPI trusts that workflow directly, so no password or token is kept anywhere.

One-time setup, by the owner of the PyPI account:

1. Sign in at https://pypi.org and open *Your account → Publishing*.
2. Under *Add a new pending publisher*, choose *GitHub* and fill in: PyPI project name `spacebio-satellite`, owner `jcleydsonsilva`, repository `spacebio_satellite`, workflow name `publish.yml`, environment name `pypi`.
3. In the GitHub repository, *Settings → Environments → New environment*, name it `pypi` (optionally require your approval before each release).

Each release:

1. Set `__version__` in `src/spacebio_satellite/__init__.py` and add the version to `CHANGELOG.md`.
2. Commit, then tag and push: `git tag v0.5.1 && git push origin main v0.5.1`.
3. The workflow runs the tests on Python 3.10 and 3.13, checks that the tag matches `__version__`, builds, and publishes. A version cannot be uploaded twice: fix and release the next number instead.
