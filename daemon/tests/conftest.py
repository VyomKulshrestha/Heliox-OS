"""Shared test fixtures."""

import contextlib
import importlib.util
import os
import sys
from pathlib import Path
from typing import Any, Callable

import pytest

# Before any pilot module is imported: Heliox's folders go to a session folder, and the real ones are refused
# (tests/folder_guard.py). Loaded by path, so it is the same module whichever way pytest imports this file.
_spec = importlib.util.spec_from_file_location("folder_guard", Path(__file__).with_name("folder_guard.py"))
folder_guard = sys.modules.setdefault("folder_guard", importlib.util.module_from_spec(_spec))
if not hasattr(folder_guard, "install"):
    _spec.loader.exec_module(folder_guard)
_session = folder_guard.install()

# The person's graphics card is not the suite's: no test may need it or disturb it. On the owner's laptop a whole
# suite run fell inside a batch of NVIDIA driver faults (13 November). Before any import, every card is hidden from
# this process and from every process a test starts (Kokoro, Whisper through CTranslate2, PyTorch and sherpa-onnx all
# honour it, and the product reads it as "every card hidden"), unless HELIOX_TEST_GPU=1 asks for the card on purpose.
if os.environ.get("HELIOX_TEST_GPU") != "1":
    os.environ["CUDA_VISIBLE_DEVICES"] = "-1"  # not "": Windows drops an empty variable from a child process
# The Hugging Face cache is the session folder's, so no test loads a real model (Whisper, Kokoro, an embedding model)
# from the person's cache by accident, onto any device. The opt-in model tests (HELIOX_REAL_VOICE_MODELS=1) keep it.
if os.environ.get("HELIOX_REAL_VOICE_MODELS") != "1":
    for _name in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "TRANSFORMERS_CACHE", "SENTENCE_TRANSFORMERS_HOME"):
        os.environ.pop(_name, None)
    os.environ["HF_HOME"] = str(_session / "huggingface")
    os.environ["HF_HUB_OFFLINE"] = "1"  # and nothing is fetched into it

from pilot.config import PilotConfig  # noqa: E402
from pilot.security import credential_store  # noqa: E402
from pilot.system import (  # noqa: E402  (takes the real SMTP classes before any test replaces them)
    screen_guard,
    system_guard,
)
from tests.gate_learner import gate_learner_restored  # noqa: E402

if os.environ.get("HELIOX_TEST_GPU") != "1":
    # nvidia-smi is the driver's own program and reads the card whatever CUDA_VISIBLE_DEVICES says. The GPU arbiter
    # every test shares reads a machine without an NVIDIA driver, as on CI; a test that decides over made-up cards
    # gives its arbiter its own reading and environment.
    import functools

    from pilot.system import gpu_arbiter as _gpu_arbiter

    _gpu_arbiter.arbiter().read = functools.partial(_gpu_arbiter.read_machine, nvidia=lambda: None)

# Keep ordinary CI lightweight; research checks can explicitly use real Torch.
if os.environ.get("HELIOX_TEST_REAL_TORCH") != "1":
    sys.modules["torch"] = None

# No test loads a speech model: the speech libraries are absent under tests, as on CI, which does not install them.
# A test that needs one gives its own fake module (monkeypatch.setitem(sys.modules, ...)); the opt-in model tests
# (HELIOX_REAL_VOICE_MODELS=1) keep the real ones.
_SPEECH_MODEL_LIBRARIES = (
    "faster_whisper",
    "ctranslate2",
    "whisper",
    "kokoro",
    "kokoro_onnx",
    "pocket_tts",
    "sherpa_onnx",
)
if os.environ.get("HELIOX_REAL_VOICE_MODELS") != "1":
    for _name in _SPEECH_MODEL_LIBRARIES:
        sys.modules[_name] = None


_folder_guard_lines: list[str] = []
# Tests whose code tried to change the real system and was refused (pilot.system.system_guard), by node id.
_system_refused: dict[str, list[tuple[str, str]]] = {}
# CI-only tests marked real_system(...) that made the changes they named, by node id.
_system_opted_in: dict[str, list[tuple[str, str]]] = {}
_system_snapshot_fakes: list[str] = []
# Tests whose code reached this computer's credential store and was refused (pilot.security.credential_store).
_credential_refused: dict[str, list[str]] = {}
# Tests whose code asked for the real screen, a window or the clipboard and was refused (pilot.system.screen_guard).
_screen_refused: dict[str, list[str]] = {}
# Tests whose code tried to start the local voice worker process and was refused (_no_real_voice), by node id.
_voice_refused: dict[str, list[str]] = {}


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "real_system(*changes): a CI-only test may make exactly these changes to the real system "
        "(names as pilot.system.system_guard reports them, such as Set-ItemProperty)",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    """Watchdog to catch and debug test teardown hangs; and what reached Heliox's real folders (folder_guard)."""
    lines, failed = folder_guard.report()
    _folder_guard_lines.extend(lines)
    failed = failed or screen_guard.counts()[1] > 0  # nothing in the suite may read the real screen
    if failed and session.exitstatus == 0:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    import os
    import threading
    import time
    import traceback

    def watchdog():
        time.sleep(30)
        print("\n\n!!! WATCHDOG: Test suite hung during teardown! Dumping threads: !!!\n", file=sys.stderr)
        for th in threading.enumerate():
            print(f"--- Thread: {th.name} ---", file=sys.stderr)
            frame = sys._current_frames().get(th.ident)
            if frame:
                traceback.print_stack(frame, file=sys.stderr)
        print("\n!!! Forcing exit !!!\n", file=sys.stderr)
        os._exit(1)

    t = threading.Thread(target=watchdog, daemon=True, name="TeardownWatchdog")
    t.start()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """A test that reached Heliox's real folders fails at its teardown, even when the code it ran swallowed the
    refusal (folder_guard.failure_for)."""
    outcome = yield
    report = outcome.get_result()
    if report.when == "teardown" and report.outcome == "passed":
        why = folder_guard.failure_for(item.nodeid)
        if why is None and item.nodeid in _system_refused:
            attempts = "; ".join(f"{kind}: {what}" for kind, what in _system_refused[item.nodeid])
            why = f"SYSTEM-GUARD: this test tried to change the real system and was refused ({attempts})"
        if why is None and item.nodeid in _credential_refused:
            reached = "; ".join(_credential_refused[item.nodeid][:5])
            why = f"CREDENTIAL-GUARD: this test reached this computer's credential store and was refused ({reached})"
        if why is None and item.nodeid in _voice_refused:
            reached = "; ".join(_voice_refused[item.nodeid][:5])
            why = f"VOICE-GUARD: this test tried to start the local voice worker and was refused ({reached})"
        if why is not None:
            report.outcome = "failed"
            report.longrepr = why


def pytest_terminal_summary(terminalreporter):
    for line in _folder_guard_lines:
        terminalreporter.write_line(line)
    refused, real = screen_guard.counts()
    terminalreporter.write_line(
        f"SCREEN-GUARD {len(_screen_refused)} tests asked for the real screen, a window or the clipboard and were "
        f"refused ({refused} attempts in all); {real} real reads"
    )
    for nodeid, asked in sorted(_screen_refused.items()):
        terminalreporter.write_line(f"  {nodeid}: " + "; ".join(dict.fromkeys(asked[:20])))
    terminalreporter.write_line(
        f"SYSTEM-GUARD {len(_system_refused)} tests reached the real system and were refused; "
        f"{len(_system_snapshot_fakes)} system snapshot requests went to the test fake"
    )
    for nodeid, attempts in sorted(_system_refused.items()):
        terminalreporter.write_line(f"  {nodeid}: " + "; ".join(f"{kind}: {what}" for kind, what in attempts))
    if _system_opted_in:
        terminalreporter.write_line(
            f"SYSTEM-GUARD {len(_system_opted_in)} CI-only tests opted in and made the real-system changes they named"
        )
        for nodeid, uses in sorted(_system_opted_in.items()):
            terminalreporter.write_line(f"  {nodeid}: " + "; ".join(f"{kind}: {what}" for kind, what in uses))
    outside = [what for where, what in credential_store.attempts() if where == "outside the test suite"]
    terminalreporter.write_line(
        f"CREDENTIAL-GUARD {len(_credential_refused)} tests reached this computer's credential store and were "
        f"refused (store in use: {credential_store.mode() or 'not isolated'})"
        + (f"; {len(outside)} more reaches outside any test" if outside else "")
    )
    for nodeid, reached in sorted(_credential_refused.items()):
        terminalreporter.write_line(f"  {nodeid}: " + "; ".join(reached[:5]))
    terminalreporter.write_line(
        f"VOICE-GUARD {len(_voice_refused)} tests tried to start the local voice worker and were refused"
        + (f"; {len(_voice_outside)} more tries outside any test" if _voice_outside else "")
        + ("; speech model libraries absent" if os.environ.get("HELIOX_REAL_VOICE_MODELS") != "1" else "")
    )
    for nodeid, reached in sorted(_voice_refused.items()):
        terminalreporter.write_line(f"  {nodeid}: " + "; ".join(reached[:5]))


# The local voice worker (pilot.system.local_tts_worker) is a process of about 820 MB that loads a speech model. Under
# tests its start is refused for the whole run, background threads included: every manager starts its worker through
# the module's _default_spawn, looked up when it starts, and that is this guard. A test that gives its manager its own
# spawn, or replaces subprocess.Popen to read the command, is unaffected. A refusal fails the test it happened in.
_voice_outside: list[str] = []
_voice_test: list[str] = [""]


def _install_voice_guard() -> None:
    import subprocess

    from pilot.system import local_tts_worker

    real_spawn, real_popen = local_tts_worker._default_spawn, subprocess.Popen

    def refused_spawn(engine: str, device: str, gpu_lease: bool = False) -> Any:
        if local_tts_worker.subprocess.Popen is not real_popen:
            return real_spawn(engine, device, gpu_lease)  # the test's own Popen stands in for the process
        what = f"{engine} on {device}"
        if _voice_test[0]:
            _voice_refused.setdefault(_voice_test[0], []).append(what)
        else:
            _voice_outside.append(what)
        raise OSError(f"VOICE-GUARD: the local voice worker ({what}) is not started under tests")

    local_tts_worker._default_spawn = refused_spawn


_install_voice_guard()


@pytest.fixture(autouse=True)
def _no_real_voice(request):
    """No test starts the local voice worker or loads a speech model (_install_voice_guard, _SPEECH_MODEL_LIBRARIES);
    this names the test a refusal belongs to, and the test fails at its teardown."""
    _voice_test[0] = request.node.nodeid
    yield
    _voice_test[0] = ""


class InlineRecognisers:
    """The recognisers' process (pilot.system.asr_worker) without a process: its own request handler, run in line, with
    every request and answer through JSON as on the pipe. The speech libraries are the test's fakes (or absent)."""

    def __init__(self, on_end: Any) -> None:
        from pilot.system.asr_worker import Host

        self.host, self.loaded, self.ended, self.closing = Host(), {}, False, False

    def send(self, request: dict[str, Any], audio: Any, _doing: str, _device: str) -> Any:
        import json
        from concurrent.futures import Future

        future: Future[dict[str, Any]] = Future()
        future.set_result(json.loads(json.dumps(self.host.handle(json.loads(json.dumps(request)), audio))))
        return future

    def close(self) -> None:
        self.ended = True


_recogniser_records = iter(range(10**9))


@pytest.fixture(autouse=True)
def _no_real_recognisers(monkeypatch):
    """No test starts the recognisers' process: each has its own stand-in for it and its own record of stops. A test
    that needs a process gives Recognisers its own ``start``."""
    from pilot.system import asr_process

    path = _session / "recogniser-stops" / f"{next(_recogniser_records)}.json"  # written only if one stops
    record = asr_process.StopRecord(path, versions=lambda: {"faster-whisper": "1.2.1", "Python": "3.12.6"})
    monkeypatch.setattr(asr_process, "_shared", asr_process.Recognisers(start=InlineRecognisers, record=record))


@pytest.fixture(autouse=True)
def _no_real_credential_store(request):
    """No test reads or writes this computer's credential store (Credential Manager, the keychain, the Secret
    Service). keyring's fail backend stands in for it (tests/folder_guard.py), and a system backend or Windows'
    credential functions reached another way refuse (pilot.security.credential_store); this records which test asked,
    and the test fails at its teardown even when the code it ran swallowed the refusal."""
    before = len(credential_store.attempts())
    yield
    new = credential_store.attempts()[before:]
    if new:
        _credential_refused[request.node.nodeid] = [what for _where, what in new]


@pytest.fixture(autouse=True)
def _no_real_screen(request):
    """No test reads this computer's screen, windows or clipboard: the reads are refused where they leave the process
    (pilot.system.screen_guard); this records which test asked. A refusal is what a system without a screen answers, so
    the test goes on; one that needs an answer gives its own fake."""
    before = len(screen_guard.attempts())
    yield
    asked = [what for _thread, what in screen_guard.attempts()[before:]]
    if asked:
        _screen_refused[request.node.nodeid] = asked


@pytest.fixture(autouse=True)
def _no_real_system_changes(monkeypatch, request):
    """No test changes the computer it runs on (pilot.system.system_guard refuses the commands; this records which
    test asked). Executors built in a test get a snapshot manager whose system snapshot is a fake that takes nothing
    and answers "no backend", as on a computer without one; file snapshots stay real (they live in the test's folder).
    A CI-only test that truly needs the real system is marked real_system("<change>", ...): exactly those changes
    pass while it runs, only where CI is set, and are counted apart from the refusals."""
    if not system_guard.guarded():
        yield
        return
    marker = request.node.get_closest_marker("real_system")
    allowed = system_guard.real_system_allowed(*marker.args) if marker else contextlib.nullcontext()
    from pilot.agents import executor as executor_module
    from pilot.system.snapshots import SnapshotManager

    class GuardedSnapshotManager(SnapshotManager):
        async def create_snapshot(self, action_id: str, description: str = "") -> str | None:
            _system_snapshot_fakes.append(request.node.nodeid)
            return None

    monkeypatch.setattr(executor_module, "SnapshotManager", GuardedSnapshotManager)
    before = len(system_guard.attempts())
    used_before = len(system_guard.allowed_uses())
    with allowed:
        yield
    new = system_guard.attempts()[before:]
    if new:
        _system_refused[request.node.nodeid] = new
    used = system_guard.allowed_uses()[used_before:]
    if used:
        _system_opted_in[request.node.nodeid] = used


@pytest.fixture(autouse=True)
def _no_real_windows(monkeypatch):
    """No test lists or pictures the windows of the computer it runs on: one made-up window is on every screen. Nor
    does a daemon started by one test decide which apps the readers may touch in the next."""
    from pilot.live import focused_text_policy
    from pilot.system import window_picture

    monkeypatch.setattr(focused_text_policy, "_excluded_source", focused_text_policy._excluded_none)

    monkeypatch.setattr(window_picture, "visible_windows", lambda: [("Editor", "Notes")])
    monkeypatch.setattr(
        window_picture, "front_window_picture", lambda refuses: None if refuses("Editor", "Notes") else b"one window"
    )


@pytest.fixture(autouse=True)
def _no_real_output_line(monkeypatch):
    """Warming Heliox's voice opens the real output device in the daemon; never in tests."""
    monkeypatch.setattr("pilot.system.voice.warm_output_line", lambda *_args, **_kwargs: None)


@pytest.fixture(autouse=True)
def _a_healthy_computer_for_the_risk_gate(monkeypatch):
    """The risk gate reads the computer's state before a plan (processes, disk and memory in use). Under tests that is
    a fixed, healthy reading, not the machine's: on a nearly full system drive the world model paused every plan
    with a card no test answers. A test that needs another reading sets its own."""
    from pilot.security.risk_observation import OsSnapshot

    snapshot = OsSnapshot(proc_count=150, disk_usage_fraction=0.5, memory_usage_fraction=0.5, disk_path=os.sep)
    monkeypatch.setattr("pilot.security.risk_gate.capture_os_snapshot", lambda *args, **kwargs: snapshot)


@pytest.fixture(autouse=True)
def _card_lookups_in_line(monkeypatch, request):
    """The look before an approval card runs its lookups on threads (pilot.effect_facts.measure_card_async). Under
    tests the lookups run in line, so a card is sent within the loop turns a test gives it, as it was when they ran on
    the event loop. tests/test_effect_facts_off_loop.py tests the threads themselves."""
    if request.node.module.__name__.endswith("test_effect_facts_off_loop"):
        return
    import asyncio

    from pilot import effect_facts

    async def in_line(actions, **_kwargs):
        facts, folders = effect_facts.look_up(actions)
        if not folders:
            return facts
        return await asyncio.to_thread(effect_facts.walk_folders, facts, folders)

    monkeypatch.setattr(effect_facts, "measure_card_async", in_line)


@pytest.fixture(autouse=True)
def _world_model_outcomes_forgotten():
    """The daemon's risk gate is one per process: what one test's checks taught it (a mismatch, an approval) must not
    pause a plan in the next test (pilot.security.outcome_evidence)."""
    with gate_learner_restored():
        yield
    risk_gate = sys.modules.get("pilot.security.risk_gate")  # never imported by this fixture itself
    if risk_gate is not None and risk_gate._gate is not None:
        from pilot.security.outcome_evidence import OutcomeEvidence

        risk_gate._gate._history = OutcomeEvidence()


@pytest.fixture(autouse=True, scope="module")
def _learner_of_a_test_daemon_detached():
    """A daemon started in a test attaches its learner to the process's one risk gate. It goes with the test, or with
    the file for a daemon the file shares: a ledger one file fills with steps that went wrong (test_start_loop_steps)
    must not pause a plan in the next."""
    with gate_learner_restored():
        yield


@pytest.fixture(autouse=True)
def _gpu_paths_forgotten():
    """What one test found not installed on its fake card is not what the next test's machine has."""
    from pilot.system import gpu_paths

    gpu_paths.reset()
    yield
    gpu_paths.reset()


@pytest.fixture(autouse=True)
def kokoro_module_restored():
    """Every test leaves the voice's process-wide settings as it found them. The worker's loop
    (local_tts_worker._serve("kokoro_tts")) and kokoro_tts.configure set the Kokoro module's device for their process
    ("cpu" when no card is visible), and a daemon started in a test hands the voice its settings object
    (voice.use_daemon_config). In a test that process is the test run, so a later test_kokoro_tts.py or a later reply
    would see them. Autouse: a new test that runs the loop or configures the voice cannot forget it."""
    from pilot.system import kokoro_tts, local_tts_worker, voice

    saved = (kokoro_tts._device, kokoro_tts._offline_by_us, voice._daemon_config)
    # A change of voice is told from the voice configured last, and may leave a standby loading (_begin_switch): each
    # test starts as a daemon does, with neither.
    voices = (local_tts_worker._configured, local_tts_worker._handover, local_tts_worker._manager)
    # Whether a voice's file is on the computer reads the Hugging Face cache, which under tests is an empty session
    # folder: every voice counts as installed unless a test gives its manager its own check.
    installed = local_tts_worker.voice_installed
    local_tts_worker.voice_installed = lambda _engine, _voice: True
    # The power state is this computer's, not the test's: psutil answers as a desktop (no battery) unless a test
    # gives its own. Work made ahead waits while on battery, so with a test's instant fake sleep a laptop running
    # on battery turned make_ahead into a loop that never ended (test_voice_takeover_hums.py held a run for 50 min).
    import psutil

    real_battery = getattr(psutil, "sensors_battery", None)
    psutil.sensors_battery = lambda: None
    local_tts_worker._configured, local_tts_worker._handover = None, None
    # The voice's store, set on the module's manager by configure_local_voice, and the fixed sentences being made
    # ahead: a later test that warms the voice (PilotServer._prewarm_voice) would otherwise start making them in its
    # own loop and end with that task pending ("Task was destroyed but it is pending").
    store, making = local_tts_worker._manager.head_cache, local_tts_worker._making_ahead
    local_tts_worker._making_ahead = None
    yield
    kokoro_tts._device, kokoro_tts._offline_by_us, voice._daemon_config = saved
    started = local_tts_worker._making_ahead
    if started is not None and started is not making and not started[1].done():
        with contextlib.suppress(RuntimeError):  # its loop has closed: it can no longer run, only be dropped
            started[1].cancel()
    local_tts_worker._configured, local_tts_worker._handover, local_tts_worker._manager = voices
    local_tts_worker.voice_installed = installed
    if real_battery is not None:
        psutil.sensors_battery = real_battery
    local_tts_worker._manager.head_cache, local_tts_worker._making_ahead = store, making


@pytest.fixture
def smtp_mock(monkeypatch):
    """Mocks smtplib.SMTP for testing without real network calls."""
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=30):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            pass

        def ehlo(self):
            pass

        def starttls(self, context=None):
            pass

        def login(self, user, password):
            pass

        def sendmail(self, from_addr, to_addrs, msg):
            sent.append({"from": from_addr, "to": to_addrs, "msg": msg})

        def quit(self):
            pass

    monkeypatch.setattr("smtplib.SMTP", FakeSMTP)
    return sent


@pytest.fixture
def imap_mock(monkeypatch):
    """Mocks imaplib.IMAP4_SSL for testing without real network calls."""

    class FakeIMAP:
        def __init__(self, host, ssl_context=None):
            pass

        def login(self, user, password):
            pass

        def select(self, mailbox):
            pass

        def search(self, charset, criterion):
            return "OK", [b"1 2"]

        def fetch(self, uid, message_parts):
            if uid == b"1":
                email_bytes = b"From: test@example.com\r\nTo: me@example.com\r\nSubject: Hello\r\nDate: Mon, 01 Jan 2024 10:00:00 +0000\r\n\r\nThis is a test email 1"
            else:
                email_bytes = b"From: another@example.com\r\nTo: me@example.com\r\nSubject: Greetings\r\nDate: Mon, 01 Jan 2024 11:00:00 +0000\r\n\r\nThis is a test email 2"

            return "OK", [(b"1 (RFC822 {100})", email_bytes)]

        def store(self, uid, command, flag):
            pass

        def logout(self):
            pass

    monkeypatch.setattr("imaplib.IMAP4_SSL", FakeIMAP)


# Assuming PilotConfig is importable from the daemon config module.
# Adjust the import path if necessary based on your project's structure.


@pytest.fixture
def config_factory() -> Callable[..., PilotConfig]:
    """
    Factory fixture to create isolated PilotConfig instances.

    Returns a callable that accepts keyword arguments to override
    default configuration values, ensuring each test gets a fresh state.
    """

    def _factory(**kwargs: Any) -> PilotConfig:
        cfg = PilotConfig()
        cfg.security.root_enabled = kwargs.get("allow_root", False)
        return cfg

    return _factory


@pytest.fixture
def default_config(config_factory: Callable[..., PilotConfig]) -> PilotConfig:
    """
    Provides a default PilotConfig instance.
    Backward-compatible fixture for tests that don't need custom configurations.
    """
    return config_factory()


@pytest.fixture
def root_enabled_config(config_factory: Callable[..., PilotConfig]) -> PilotConfig:
    """
    Provides a PilotConfig instance with root access enabled.
    Backward-compatible fixture replacing duplicated setup logic.
    """
    return config_factory(allow_root=True)


@pytest.fixture(params=[False, True], ids=["root_disabled", "root_enabled"])
def parametrized_config(request: pytest.FixtureRequest, config_factory: Callable[..., PilotConfig]) -> PilotConfig:
    """
    Parametrized fixture yielding multiple PilotConfig instances.

    Automatically runs any dependent test multiple times (e.g., once
    with allow_root=False and once with allow_root=True) using descriptive IDs.
    """
    return config_factory(allow_root=request.param)
