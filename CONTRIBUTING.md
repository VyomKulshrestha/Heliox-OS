# Contributing to Heliox

This page gets you from a fresh clone to a passing test run and a first change. The full guide (architecture, the
desktop app's setup on each system, code style, the full validation list) is [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## A passing test run in ten minutes

You need Python 3.11 or 3.12 and Git. Nothing here needs a model key, a microphone or the desktop app.

```bash
git clone https://github.com/VyomKulshrestha/Heliox-OS.git
cd Heliox-OS/daemon
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS and Linux: source .venv/bin/activate
python -m pip install -e ".[full,dev]"
python -m pytest tests/test_live_catches.py -q
```

`.[full,dev]` is what CI installs. The whole suite (`python -m pytest tests`) takes 8 to 13 minutes on CI's runners.

## A first change

The quickest change to review is data, not code: a rule for Heliox Live, the companion that notices slips as you
type. Add a rule to `daemon/pilot/live/catches/writing-idioms.json` (the format is in
[docs/LIVE_CATCHES.md](docs/LIVE_CATCHES.md)), then check it and run its tests:

```bash
python -m pilot.live.catches check pilot/live/catches/writing-idioms.json
python -m pytest tests/test_live_catches.py -q
```

A rule is used only if it catches its own examples, leaves its look-alikes alone and stays quiet on about 3,000
ordinary lines. Every other kind of extension (skills, plugins, MCP servers, faces, model providers) is in
[docs/EXTENDING.md](docs/EXTENDING.md).

## Before you open a pull request

1. In `daemon/`: `ruff check . --no-cache` and `ruff format --check . --no-cache`, and the tests for what you
   changed. For the window (`tauri-app/ui`) and the Rust shell, the commands are in
   [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md#full-validation).
2. A test never sleeps and hopes; see [Tests and time](#tests-and-time).
3. No keys, tokens or personal data in code, tests or fixtures. Tests use invented values.
4. Open the pull request against `main` and say what you changed, why, and how you tested it. The template asks for
   the rest.

Who reviews and how decisions are made: [GOVERNANCE.md](GOVERNANCE.md). Security problems are never reported in a
public issue: [SECURITY.md](SECURITY.md).

## Tests and time

CI runs on loaded runners, and on Windows before Python 3.13 `time.monotonic()` moves in 15.6 ms steps, so a
test's result must be a function of events, never of how fast the machine is:

- Wait for the thing you mean: an `asyncio.Event` the fake sets, the task or thread itself, or a counted number of
  `await asyncio.sleep(0)` turns. Never `sleep(x)` and hope it happened by then.
- Give the code a clock or a sleep the test controls instead of asserting on `perf_counter`, `monotonic` or
  `loop.time()` differences, and say "before" or "after" with an ordered log of events.
- Describe the machine (memory, cores) to the code instead of letting it read the runner's.
- A real timeout belongs only as a ceiling that ends a test which is already failing.

`daemon/tests/test_execution_companion.py` and `daemon/tests/test_late_start.py` show the pattern.

## Licence

By contributing, you agree that your contributions will be licensed under the MIT License.
