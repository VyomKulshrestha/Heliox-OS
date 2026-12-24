"""What a person says or types is logged with secrets left out, on every path: at the handlers for every logging call
there is or will be, at the lines that log a person's words, where a split sentence is joined, and in the zip
``--export-logs`` makes."""

from __future__ import annotations

import ast
import io
import logging
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import pilot
from pilot import export_logs as export_module
from pilot import server as server_module
from pilot.config import PilotConfig
from pilot.conversation.layer import ConversationLayer
from pilot.conversation.withheld import for_log, forget_recent, left_out
from pilot.security import log_redaction
from pilot.security.log_redaction import LogFilter
from pilot.server import PilotServer
from pilot.system.voice import ContinuousVoiceListener

SAID = "My pin is 4471, no wait, open Notepad"
KEPT = "My pin is [left out: a PIN], no wait, open Notepad"


@pytest.fixture(autouse=True)
def _fresh():
    forget_recent()
    yield
    forget_recent()


@pytest.fixture
def written():
    """A logger with the rule on its handler, and what that handler wrote."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(LogFilter())
    log = logging.getLogger("tests.log_redaction")
    log.addHandler(handler)
    log.propagate = False
    log.setLevel(logging.DEBUG)
    yield log, stream
    log.removeHandler(handler)


# ── the rule on the handlers ──


@pytest.mark.parametrize(
    "call",
    [
        lambda log: log.info("Heard: %r", SAID),
        lambda log: log.info("Heard: %s", [SAID]),
        lambda log: log.info("Heard: %(words)s", {"words": SAID}),
        lambda log: log.info(f"Heard: {SAID}"),
        lambda log: log.info("Failed: %s", ValueError(SAID)),
        lambda log: log.error(ValueError(SAID)),
    ],
)
def test_a_secret_in_any_value_of_a_log_call_is_left_out_and_the_rest_is_there(written, call):
    log, stream = written
    call(log)
    assert "4471" not in stream.getvalue() and "open Notepad" in stream.getvalue()


def test_a_traceback_that_quotes_the_words_is_written_without_the_secret(written):
    log, stream = written
    try:
        raise RuntimeError(SAID)
    except RuntimeError:
        log.exception("The turn failed")
    text = stream.getvalue()
    assert "4471" not in text and "open Notepad" in text and "test_log_redaction.py" in text


def test_numbers_and_the_messages_own_words_stay(written):
    log, stream = written
    log.info("API key stored for provider: %s after %d ms, port %s", "openai", 1234, 8785)
    assert stream.getvalue() == "API key stored for provider: openai after 1234 ms, port 8785\n"


def test_two_handlers_write_the_same_line(written):
    log, first = written
    second = io.StringIO()
    handler = logging.StreamHandler(second)
    handler.addFilter(LogFilter())
    log.addHandler(handler)
    try:
        log.info("password check of %s took %d ms", "the form", 1234)
    finally:
        log.removeHandler(handler)
    assert first.getvalue() == second.getvalue() == "password check of the form took 1234 ms\n"


def test_a_value_taken_out_a_moment_ago_is_left_out_on_its_own_and_a_logged_number_is_not_remembered(written):
    log, stream = written
    log.info("%s", "the token is 90210")
    assert left_out("room 90210") == "room 90210"  # logging taught the conversation nothing
    left_out("my PIN is 4471")
    log.info("Not taken: %r", "was it 4471?")
    assert "4471" not in stream.getvalue() and "was it" in stream.getvalue()


def test_a_value_the_rule_cannot_read_is_not_written(written, monkeypatch):
    log, stream = written

    def broken(_text):
        raise RuntimeError("no rule")

    monkeypatch.setattr("pilot.conversation.withheld.for_log", broken)
    log.info("Heard: %s", SAID)
    assert stream.getvalue() == f"Heard: {log_redaction.UNREADABLE}\n"


def test_the_daemons_own_log_file_is_written_by_the_rule(tmp_path, monkeypatch):
    root = logging.getLogger()
    before, level = root.handlers[:], root.level
    quiet = logging.getLogger("httpx")
    quiet_level = quiet.level
    root.handlers = []
    monkeypatch.setattr(server_module, "STATE_DIR", tmp_path)
    monkeypatch.setattr(server_module, "LOG_FILE", tmp_path / "pilot.log")
    try:
        server_module._setup_logging()
        logging.getLogger("pilot.anything").warning("Heard: %r", SAID)
        for handler in root.handlers:
            handler.close()
    finally:
        root.handlers = before
        root.setLevel(level)
        quiet.setLevel(quiet_level)
    text = (tmp_path / "pilot.log").read_text(encoding="utf-8")
    assert "4471" not in text and KEPT in text


# ── the lines that log a person's words, at the record itself ──


async def _dispatched(words: str, caplog) -> str:
    server = PilotServer(PilotConfig())

    async def nothing(*_args, **_kwargs):
        return None

    class Dispatched(Exception):
        pass

    def begin(_pending):
        raise Dispatched

    server._reminder_heard = nothing
    server._speak_voice_response = nothing
    server._arm_voice_follow_up = nothing
    server._answer_say_back = lambda _words: False
    server._voice_turns = SimpleNamespace(rest_of_split=lambda words: words, begin=begin)
    with caplog.at_level(logging.DEBUG):
        try:
            await server._voice_command_dispatch(words)
        except Dispatched:
            pass
    return caplog.text


async def test_words_repaired_as_they_were_said(caplog):
    text = await _dispatched(SAID, caplog)
    assert "Repaired as it was said" in text and "4471" not in text
    assert text.count(KEPT) == 2  # as received, and as repaired


async def test_a_request_taken_back_as_it_was_said(caplog, monkeypatch):
    monkeypatch.setattr("pilot.conversation.repair.resolve", lambda _words: "")
    text = await _dispatched(SAID, caplog)
    assert "took the request back" in text and "4471" not in text and text.count(KEPT) == 2


async def test_a_command_misheard_after_the_wake_phrase(caplog):
    async def sink(_text, _channel, _key):
        return "spoken"

    layer = ConversationLayer(sink=sink, model=lambda: None, addressed=lambda: "wake")
    with caplog.at_level(logging.DEBUG):
        await layer.take("opened my pin 4471 in Notepad")
    assert "said right after the wake phrase" in caplog.text
    assert "4471" not in caplog.text and "in Notepad" in caplog.text


# ── a sentence split at a pause: neither half holds a secret, the whole one does ──


def _listener() -> ContinuousVoiceListener:
    return ContinuousVoiceListener(wake_words=["hey heliox"], config=PilotConfig())


async def test_the_rest_of_an_unfinished_sentence(caplog):
    listener = _listener()

    async def rest(**_kwargs):
        return left_out("4471, no wait, open Notepad")

    listener._final_words = rest
    with caplog.at_level(logging.DEBUG):
        joined = await listener._finish_sentence("My pin is")
    assert joined == KEPT
    assert "4471" not in caplog.text and KEPT in caplog.text


def test_a_sentence_continued_after_its_first_half_was_dispatched():
    listener = _listener()
    listener._last_turn = (100.0, "My pin is", "v1")
    listener._recorder.speech_started_at = 101.0
    listener.note_yield()
    decision = listener._continuation("4471, no wait, open Notepad")
    assert decision.command == KEPT
    previous, turn, rest = listener._continuation_of
    assert (previous, turn) == ("My pin is", "v1") and "4471" not in rest and "open Notepad" in rest


# ── what --export-logs gathers ──


def test_the_bug_report_leaves_secrets_out_of_logs_an_older_version_wrote(tmp_path, monkeypatch, capsys):
    state = tmp_path / "state"
    state.mkdir()
    old = f"2026-12-24 10:00:01,123 [pilot.server] INFO: Voice command received: '{SAID}'\n"
    for name in ("pilot.log", "pilot.log.1", "pilot.log.3"):
        (state / name).write_text(
            old + "2026-12-24 10:00:02,123 [pilot.server] INFO: Client connected: 127.0.0.1\n", encoding="utf-8"
        )
    (state / "question_counts.json").write_text('{"asked": 3}', encoding="utf-8")
    config = tmp_path / "config.toml"
    hook = "https://hooks.slack.com/services/T0001/B0001/madeUpHookXyZ9"
    config.write_text(f"api_key = 'made-up-key'\nhook = \"{hook}\"\nport = 587\n", encoding="utf-8")
    monkeypatch.setattr(export_module, "STATE_DIR", state)
    monkeypatch.setattr(export_module, "CONFIG_FILE", config)
    monkeypatch.setattr(export_module.Path, "home", classmethod(lambda _cls: tmp_path))

    with zipfile.ZipFile(export_module.export_logs()) as report:
        files = {name: report.read(name).decode("utf-8") for name in report.namelist()}

    assert set(files) == {
        "logs/pilot.log",
        "logs/pilot.log.1",
        "logs/pilot.log.3",
        "logs/question_counts.json",
        "config.toml",
    }
    for name in ("logs/pilot.log", "logs/pilot.log.1", "logs/pilot.log.3"):
        first, second = files[name].splitlines()
        # Read back as one line, the frame and the words together: the rule may take the whole message.
        assert first.startswith("2026-12-24 10:00:01,123 [pilot.server] INFO: ")
        assert "4471" not in first and "[left out: " in first
        assert second == "2026-12-24 10:00:02,123 [pilot.server] INFO: Client connected: 127.0.0.1"
    assert files["logs/question_counts.json"] == '{"asked": 3}'
    assert "made-up-key" not in files["config.toml"] and "madeUpHook" not in files["config.toml"]
    assert "port = 587" in files["config.toml"]


# ── the rule from now on, read from the source ──

SOURCES = sorted(Path(pilot.__file__).parent.rglob("*.py"))
LOG_CALLS = {"debug", "info", "warning", "warn", "error", "exception", "critical"}

# Modules that may print, each with why no person's words reach a log that way. Everything else uses logging.
PRINTS = {
    "coadaptation/core/dynamics.py": "a command run by hand: thresholds",
    "export_logs.py": "the --export-logs command: file names and counts",
    "live/bench.py": "a bench run by hand, on scenarios in the repository",
    "live/catches.py": "a command run by hand: a rule pack's check",
    "live/grounded_eval.py": "an evaluation run by hand, on cases in the repository",
    "live/learning_week.py": "a bench run by hand, on made-up weeks",
    "memory/bench.py": "a bench run by hand, on made-up memories",
    "memory/tune.py": "a tuning command run by hand: scores",
    "neural/benchmark.py": "a bench run by hand: numbers",
    "personal/bench.py": "a bench run by hand, on made-up conversations",
    "personal/offer_day.py": "a bench run by hand, on made-up days",
    "plugins/native_runner.py": "the plugin process's answer to Heliox, on its pipe",
    "server.py": "why the daemon did not start",
    "system/credential_cleanup.py": "a command run by hand: the names of entries removed",
    "system/kokoro_tts.py": "the voice process: why it uses the processor",
    "system/screen_guard.py": "the tests' count of refused screen reads",
    "workflows/task_receipts.py": "the receipt check run by hand",
}


def _calls():
    for path in SOURCES:
        name = path.relative_to(Path(pilot.__file__).parent).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                yield name, node


def test_every_place_that_sets_up_logging_puts_the_rule_on_its_handlers():
    sets_up = set()
    for name, call in _calls():
        called = ast.unparse(call.func)
        assert not called.endswith((".addHandler", ".fileConfig", ".dictConfig")), (name, call.lineno)
        if called == "logging.basicConfig":
            sets_up.add(name)
    assert sets_up == {"server.py", "mcp_server.py"}
    for name in sets_up:
        tree = ast.parse((Path(pilot.__file__).parent / name).read_text(encoding="utf-8"))
        for function in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
            called = [ast.unparse(n.func) for n in ast.walk(function) if isinstance(n, ast.Call)]
            assert ("logging.basicConfig" in called) == ("filter_handlers" in called), (name, function.name)


def test_only_reviewed_modules_print():
    found = {name for name, call in _calls() if isinstance(call.func, ast.Name) and call.func.id == "print"}
    assert found == set(PRINTS)


def test_the_rule_changes_no_fixed_message():
    """A message without values goes through the rule whole. One it would change reads wrong in the log: reword it."""
    changed = []
    for name, call in _calls():
        function = call.func
        if not (isinstance(function, ast.Attribute) and function.attr in LOG_CALLS and len(call.args) == 1):
            continue
        message = call.args[0]
        if "log" in ast.unparse(function.value).lower() and isinstance(message, ast.Constant):
            if for_log(str(message.value)) != message.value:
                changed.append(f"{name}:{call.lineno}")
    assert changed == []
