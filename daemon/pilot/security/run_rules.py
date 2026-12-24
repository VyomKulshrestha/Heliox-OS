"""What runs code, what the system runs later by itself, and what a background job may read: the rules as data.

Three tables, each walked by a contract test (tests/test_run_rules_contract.py) so a new action type cannot be left
out:

- ``CODE_RUNNERS``: every action type that runs code or a command, with what runs it and the rule it is under.
  Code a model or a plan wrote runs without an approval card only inside a backend that isolates it (a container with
  no network, ``pilot.system.sandbox_exec.backend_isolates``). Anywhere else the step asks every time
  (``Action.asks_every_time``, which no setting skips), its card says it runs with the person's own access, and a
  background job may not run it: the autonomous and self-healing profiles deny it, and a step that runs a command
  under another type counts as ``shell_command`` for those deny lists (``counts_as``). A trigger's stored steps are
  judged as their maker's own when the trigger is made and again at every fire (``AgentGateway.stored_step_reason``). Code a model writes when the step runs
  (``code_generate_and_run``) cannot be shown on a card, so without isolation it is refused for every source.
- ``pilot.security.autorun_places``: places the system runs or loads files from by itself. A write there asks every
  time and counts as ``schedule_create`` (a command left for the system to run later), which background jobs may not
  do.
- ``BACKGROUND_READS``: every read a step can do, allowed or not for a background job, with the reason. A typed or
  spoken request may do all of them; a background job (the autonomous and self-healing sources) may only do the
  allowed ones, unless the read is a trigger's stored, approved step.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from pilot.actions import ActionType

A = ActionType

# ── 1. Code and commands ──

ISOLATED_ONLY = "isolated_only"  # runs only in an isolating backend; refused anywhere else
LONG_COMMAND = 150  # characters: the most of a scheduled command that its card sentence quotes
ASKS_EVERY_TIME = "asks_every_time"  # the card shows the code or command and asks every time
INSTALLED = "installed"  # code the person installed (a skill, a plugin, an MCP server); the step passes arguments
ASKS = "asks"  # a card by its tier (SYSTEM_MODIFY), with the package or settings named


@dataclass(frozen=True)
class CodeRunner:
    runs_on: str  # what runs it, on every platform
    rule: str  # ISOLATED_ONLY, ASKS_EVERY_TIME or INSTALLED
    background: bool  # whether a background job may run it (trigger_steps run a stored, approved step)


CODE_RUNNERS: dict[ActionType, CodeRunner] = {
    A.CODE_GENERATE_AND_RUN: CodeRunner(
        "a local model writes the code when the step runs; the sandbox backend runs it", ISOLATED_ONLY, True
    ),
    A.CODE_EXECUTE: CodeRunner(
        "the sandbox backend: a container where one runs, else a child process with the person's own access",
        ASKS_EVERY_TIME,
        False,
    ),
    A.SHELL_COMMAND: CodeRunner("a child process with the person's own access and environment", ASKS_EVERY_TIME, False),
    A.SHELL_SCRIPT: CodeRunner(
        "the chosen interpreter as a child process with the person's own access", ASKS_EVERY_TIME, False
    ),
    A.PTY_EXEC: CodeRunner(
        "a persistent bash session (macOS and Linux) with the person's own access", ASKS_EVERY_TIME, False
    ),
    A.SSH_COMMAND: CodeRunner("the login shell of a configured host, as its configured user", ASKS_EVERY_TIME, False),
    A.SSH_SCRIPT: CodeRunner("bash on a configured host, as its configured user", ASKS_EVERY_TIME, False),
    A.BROWSER_EXECUTE_JS: CodeRunner(
        "the automation browser's current page, with that page's cookies", ASKS_EVERY_TIME, False
    ),
    A.OPEN_APPLICATION: CodeRunner(
        "the named program; with an interpreter or a script and arguments it runs a command", ASKS_EVERY_TIME, True
    ),
    A.SCHEDULE_CREATE: CodeRunner(
        "the system's task scheduler (schtasks, cron, launchd) later, outside Heliox", ASKS_EVERY_TIME, False
    ),
    A.ENV_SET: CodeRunner(
        "nothing at once; a variable such as PATH changes what programs started later run", ASKS_EVERY_TIME, True
    ),
    A.DBUS_CALL: CodeRunner(
        "a method of a desktop or system service (Linux), which can start programs or change settings",
        ASKS_EVERY_TIME,
        False,
    ),
    A.PACKAGE_INSTALL: CodeRunner("the package manager, whose install scripts run", ASKS, True),
    A.PACKAGE_UPDATE: CodeRunner("the package manager, whose install scripts run", ASKS, True),
    # A skill runs inside Heliox's own process; one whose code changed since the person approved it asks again
    # (pilot.skills.approval). A background job runs a skill only as a trigger's stored step.
    A.SKILL_RUN: CodeRunner("a skill file in Heliox's skills folder, inside Heliox's own process", INSTALLED, False),
    A.PLUGIN_CALL: CodeRunner(
        "an installed plugin: WASM in a runtime with no network, or Python in a child process whose declared limits "
        "are checked only inside that process",
        ASKS_EVERY_TIME,
        False,
    ),
    A.WASM_CALL: CodeRunner(
        "an installed WASM tool: no network, only the folders its manifest names, no processes", INSTALLED, True
    ),
    A.MCP_CALL_TOOL: CodeRunner("a tool of an MCP server the person configured", INSTALLED, True),
}

# Programs that run whatever their arguments say: opening one with arguments runs a command.
COMMAND_PROGRAMS = frozenset(
    {
        "cmd", "powershell", "pwsh", "powershell_ise", "wscript", "cscript", "mshta", "rundll32", "regsvr32",
        "msiexec", "wsl", "bash", "sh", "zsh", "dash", "fish", "ksh", "python", "python3", "pythonw", "py", "node",
        "deno", "bun", "perl", "ruby", "php", "osascript", "env", "sudo", "pkexec", "runas", "schtasks", "at",
        "crontab", "launchctl", "systemctl", "reg", "regedit", "certutil", "bitsadmin", "java", "javaw", "dotnet",
        "conhost", "nohup", "xterm", "gnome-terminal", "konsole", "wt", "terminal", "iterm",
    }
)  # fmt: skip
SCRIPT_SUFFIXES = frozenset({".ps1", ".psm1", ".py", ".pyw", ".sh", ".bash", ".zsh", ".js", ".mjs", ".rb", ".pl"})
# Programs that open a file with its default program: opening a script or a launcher file with one runs it.
OPENERS = frozenset({"explorer", "open", "xdg-open", "start", "gio", "kde-open", "gnome-open"})

# Registry keys Windows reads to start programs by itself (compared without case, as parts of the key path).
AUTORUN_REGISTRY_KEYS = (
    "/currentversion/run",  # Run, RunOnce, RunServices, RunOnceEx
    "/currentversion/winlogon",
    "/currentversion/image file execution options",
    "/currentversion/explorer/shell folders",
    "/currentversion/explorer/user shell folders",
    "/currentversion/policies/explorer/run",
    "/microsoft/command processor",  # AutoRun
    "/microsoft/active setup/installed components",
    "/currentcontrolset/services",
    "/shell/open/command",  # what opening a file type runs
    "hkcu/environment",
    "hkey_current_user/environment",
    "/control/session manager/environment",
)

# Variables that decide which program or library a later start loads, or where its connections go, with what each
# changes (said on the card). Names are compared in upper case; a prefix entry ends with "*".
STEERING_VARIABLES: dict[str, str] = {
    **dict.fromkeys(("PATH", "PATHEXT", "COMSPEC", "SHELL", "EDITOR", "VISUAL", "PAGER"), "which program runs"),
    **dict.fromkeys(("LD_PRELOAD", "LD_LIBRARY_PATH", "LD_*", "DYLD_*"), "which libraries every program loads"),
    **dict.fromkeys(
        (
            "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME", "PYTHONUSERBASE", "NODE_OPTIONS", "NODE_PATH", "PERL5OPT",
            "PERL5LIB", "RUBYOPT", "RUBYLIB", "BASH_ENV", "ENV", "ZDOTDIR", "PROMPT_COMMAND", "PSMODULEPATH",
            "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS",
        ),
        "the code an interpreter runs when it starts",
    ),
    **dict.fromkeys(
        ("GIT_SSH", "GIT_SSH_COMMAND", "GIT_ASKPASS", "GIT_EXEC_PATH", "GIT_CONFIG_*", "SSH_ASKPASS", "SUDO_ASKPASS"),
        "a program git or sudo runs, or the settings git uses",
    ),
    **dict.fromkeys(
        ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY"),
        "where programs send their network traffic",
    ),
    **dict.fromkeys(
        ("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
         "GIT_SSL_CAINFO", "PIP_CERT"),
        "which certificates programs trust for secure connections",
    ),
}  # fmt: skip


def steering_change(name: str) -> str:
    """What setting ``name`` changes for the programs started later, or "" for an ordinary variable."""
    upper = name.strip().upper()
    if upper in STEERING_VARIABLES:
        return STEERING_VARIABLES[upper]
    for key, what in STEERING_VARIABLES.items():
        if key.endswith("*") and upper.startswith(key[:-1]):
            return what
    return ""


LOADER_VARIABLES = frozenset(name for name in STEERING_VARIABLES if not name.endswith("*"))


def opens_a_command(action: Any) -> bool:
    """An open_application step that runs a command: an interpreter or command runner with arguments, or a script."""
    if action.action_type != A.OPEN_APPLICATION:
        return False
    params = action.parameters
    name = str(getattr(params, "name", "") or action.target or "").strip().strip('"')
    args = [str(item) for item in getattr(params, "args", None) or []]
    base = os.path.basename(name.replace("\\", "/")).casefold()
    stem, suffix = os.path.splitext(base)
    if suffix in SCRIPT_SUFFIXES:
        return True
    from pilot.security.autorun_places import LAUNCHER_SUFFIXES

    if suffix in LAUNCHER_SUFFIXES - {".exe", ".com", ".lnk", ".url", ".desktop"}:
        return True  # a batch file, a script host file, an HTML application, an installer, a registry file
    program = stem if suffix in {".exe", ".com", ""} else base
    if program in OPENERS:
        runs = SCRIPT_SUFFIXES | LAUNCHER_SUFFIXES
        return any(os.path.splitext(arg.strip().strip('"').casefold())[1] in runs for arg in args)
    return bool(args) and program in COMMAND_PROGRAMS


def _code_unisolated() -> bool:
    from pilot.system.sandbox_exec import isolation_available

    return not isolation_available()


def runs_code_unisolated(action: Any) -> bool:
    """Whether ``action`` runs code or a command that nothing isolates on this computer."""
    kind = action.action_type
    if kind in (A.SHELL_COMMAND, A.SHELL_SCRIPT, A.PTY_EXEC):
        return True
    if kind in (A.CODE_EXECUTE, A.CODE_GENERATE_AND_RUN):
        return _code_unisolated()
    return opens_a_command(action)


def asks_every_time_reason(action: Any, *, type_lines: bool = True) -> str:
    """Why a step asks every time under these rules (no setting skips it), or "". The card shows this sentence;
    ``type_lines=False`` leaves out the reasons the card already says in its own line for the step's type (a local
    address, a download above the size limit: ``pilot.server._approval_effect``)."""
    kind = action.action_type
    if kind == A.TRIGGER_CREATE:
        steps = getattr(action.parameters, "steps", None) or []
        if any(asks_every_time_reason(step) for step in steps):
            return "A step of this trigger is one Heliox always asks about; approving the trigger approves it for every fire."
        return ""
    if kind == A.CODE_GENERATE_AND_RUN and _code_unisolated():
        return (
            "A model would write this code when the step runs, so you could not read it first, and this computer has "
            "no isolated sandbox: Heliox does not run it."
        )
    if kind == A.CODE_EXECUTE and _code_unisolated():
        return (
            "This runs the code shown here with your own access: it can read and change your files, start programs "
            "and use the network. Nothing on this computer isolates it."
        )
    if elevated(action):
        return (
            "This asks the system for administrator rights (pkexec shows its own password prompt) and then runs the "
            "command shown here with them: it can change anything on this computer."
        )
    if kind in (A.SHELL_COMMAND, A.SHELL_SCRIPT, A.PTY_EXEC):
        return (
            "This runs the command shown here with your own access: it can read and change your files, start "
            "programs and use the network."
        )
    if kind == A.SKILL_RUN:
        from pilot.skills.approval import skill_card_line

        line = skill_card_line(action)
        if line:
            return line
    if kind == A.PLUGIN_CALL:
        tool = str(getattr(action.parameters, "tool", "") or action.target or "this plugin tool")
        return (
            f"This runs {tool}, a plugin's code, in a process of its own with your own access: the limits its plugin "
            "declares are checked inside that process and do not stop every file, network or program it could reach."
        )
    if opens_a_command(action):
        name = str(getattr(action.parameters, "name", "") or action.target or "this program")
        return (
            f"This starts {name} with the arguments shown, which runs a command with your own access to your files, "
            "your programs and the network."
        )
    if kind == A.DBUS_CALL:
        params = action.parameters
        method = f"{getattr(params, 'interface', '')}.{getattr(params, 'method', '')}".strip(".")
        return (
            f"This calls {method or 'a method'} on the {getattr(params, 'bus', 'session')} bus, which can start "
            "programs or change settings with your own access."
        )
    if kind == A.SCHEDULE_CREATE:
        line = (
            "The system will run this command by itself on its schedule, in this computer's local time, outside "
            "Heliox, until the task is removed."
        )
        command = " ".join(str(getattr(action.parameters, "command", "") or "").split())
        # The card's sentence names a long command by its program; the person approves the whole of it.
        return f"{line} The whole command: {command}" if len(command) > LONG_COMMAND else line
    if kind == A.REGISTRY_WRITE:
        key = str(getattr(action.parameters, "key_path", "") or "")
        folded = key.replace("\\", "/").replace(":", "").casefold()  # "HKCU:\Environment" too
        if any(part in folded for part in AUTORUN_REGISTRY_KEYS):
            return (
                f"Windows reads {key} to decide what to run by itself, so this changes what starts without asking you."
            )
        return ""
    if kind == A.ENV_SET:
        name = str(getattr(action.parameters, "name", "") or "").strip()
        changes = steering_change(name)
        if changes:
            return f"Programs this conversation starts later read {name}: it changes {changes}."
        if bool(getattr(action.parameters, "persistent", False)):
            return "This variable is kept after a restart: every program started later sees it."
        return ""
    from pilot.security.autorun_places import autorun_finding, write_targets

    for path in write_targets(action):
        found = autorun_finding(path)
        if found is None:
            continue
        if found.launcher:
            return f"This writes a {found.launcher} file, a kind of file that starts a program when it is opened."
        return (
            f"This writes into {found.what}: the system will run or load this file by itself later, without asking you."
        )
    if not type_lines:
        return ""
    params = getattr(action, "parameters", None)
    if kind in (A.API_REQUEST, A.API_SCRAPE, A.DOWNLOAD_FILE) and bool(getattr(params, "allow_private_network", False)):
        return "This reaches an address on this computer or your own network."
    local = getattr(action, "local_address_reason", None)
    if local:
        return f"This opens an address on this computer or your own network: {local}"
    from pilot.actions import DOWNLOAD_DEFAULT_MAX_BYTES

    if kind == A.DOWNLOAD_FILE and int(getattr(params, "max_bytes", None) or 0) > DOWNLOAD_DEFAULT_MAX_BYTES:
        return "This download may be larger than the usual size limit."
    return ""


def lands_in_autorun_place(action: Any) -> bool:
    """A write into a place the system runs or loads files from by itself (not only a launcher file elsewhere), or a
    variable that changes what later starts run."""
    from pilot.security.autorun_places import autorun_finding, write_targets

    if action.action_type == A.ENV_SET:
        params = action.parameters
        return bool(getattr(params, "persistent", False)) or bool(steering_change(str(getattr(params, "name", ""))))
    return any((found := autorun_finding(path)) is not None and not found.launcher for path in write_targets(action))


def counts_as(action: Any) -> frozenset[str]:
    """The action types ``action`` also counts as for a profile's deny list: a step that runs a command nothing
    isolates counts as ``shell_command``; a write the system will run or load later counts as ``schedule_create``."""
    names: set[str] = set()
    if action.action_type not in (A.SHELL_COMMAND,) and runs_code_unisolated(action):
        names.add(A.SHELL_COMMAND.value)
    if action.action_type != A.SCHEDULE_CREATE and lands_in_autorun_place(action):
        names.add(A.SCHEDULE_CREATE.value)
    return frozenset(names)


def elevated(action: Any) -> bool:
    """A shell command or script that asks for administrator rights."""
    return action.action_type in (A.SHELL_COMMAND, A.SHELL_SCRIPT) and bool(
        getattr(action.parameters, "elevated", False)
    )


# The sources that may run an elevated step: a request the person typed, carried by the agent that runs it.
ELEVATION_SOURCES = frozenset({"interactive", "system_agent", "code_agent"})


def elevation_platform() -> str:
    from pilot.system.platform_detect import CURRENT_PLATFORM

    return str(getattr(CURRENT_PLATFORM, "value", CURRENT_PLATFORM))


def refused_for_source(action: Any, source: str) -> str:
    """Why ``source`` may not run ``action``, or "": an elevated step runs only for a typed request. A spoken one, a
    phone request, a background job and a trigger's stored step may not ask the system for administrator rights."""
    if elevated(action) and source not in ELEVATION_SOURCES:
        return (
            f"{action.action_type.value} asks for administrator rights, which only a request you type may do "
            f"(source '{source}')."
        )
    return ""


def refused_everywhere(action: Any) -> str:
    """Why ``action`` is refused for every source, or "": code a model writes when the step runs, on a computer with
    no isolated sandbox (nobody could read it before it runs); an elevated step where Heliox has no elevation route
    (only Linux's pkexec is one: elsewhere the command would run without the rights it asked for)."""
    if elevated(action) and elevation_platform() != "linux":
        return (
            f"{action.action_type.value} asks for administrator rights, and Heliox can ask for them only on Linux "
            "(pkexec): on this system the command would run without them. Run it yourself as an administrator."
        )
    if action.action_type == A.CODE_GENERATE_AND_RUN and _code_unisolated():
        return (
            f"code_generate_and_run {UNSEEN_CODE}, and this computer has no isolated sandbox (a container runtime "
            "with no network): write the code in a code_execute step instead, which shows it for approval."
        )
    return ""


# The words of that refusal the reply sentences recognise it by (pilot.failure_sentences).
UNSEEN_CODE = "writes code at run time that no card can show"


# The action types a background job may not run: every runner that may not run in the background, and a command left
# for the system to run later. Added to the autonomous and self-healing profiles' deny lists.
BACKGROUND_DENIED_RUNS = tuple(sorted(kind.value for kind, runner in CODE_RUNNERS.items() if not runner.background))


# ── 3. Reads a background job may do ──


@dataclass(frozen=True)
class BackgroundRead:
    allowed: bool
    reason: str


_SCREEN = "the screen shows whatever the person has open (mail, messages, documents); a job did not ask to see it"
_FILES = "files and folders the job names; Heliox's own folders and protected folders are refused for every source"
_STATE = "the computer's state, nothing a person wrote"
_OWN_BROWSER = "the automation browser's own pages, a separate profile without the person's sign-ins"

BACKGROUND_READS: dict[ActionType, BackgroundRead] = {
    # Denied: the person's screen, clipboard and environment.
    A.SCREENSHOT: BackgroundRead(False, _SCREEN),
    A.SCREEN_OCR: BackgroundRead(False, _SCREEN),
    A.SCREEN_FIND_TEXT: BackgroundRead(False, _SCREEN),
    A.SCREEN_ANALYZE: BackgroundRead(False, _SCREEN + "; the picture also goes to a vision model"),
    A.SCREEN_ELEMENT_MAP: BackgroundRead(False, _SCREEN),
    A.SCREEN_DETECT_ELEMENTS: BackgroundRead(False, _SCREEN + "; the picture also goes to a vision model"),
    A.SCREEN_ACCESSIBILITY_SNAPSHOT: BackgroundRead(False, "the names and values of the front window's fields"),
    A.CLIPBOARD_READ: BackgroundRead(False, "the clipboard holds what the person last copied, often a password"),
    A.ENV_GET: BackgroundRead(False, "environment variables hold API keys and tokens"),
    A.ENV_LIST: BackgroundRead(False, "environment variables hold API keys and tokens"),
    A.PROCESS_INFO: BackgroundRead(False, "a process's command line can hold tokens and file names"),
    # Allowed, with the reason.
    A.WINDOW_LIST: BackgroundRead(True, "window titles only; a desktop job needs them to find the window it acts on"),
    A.MOUSE_POSITION: BackgroundRead(True, "two numbers"),
    A.FILE_READ: BackgroundRead(True, _FILES),
    A.FILE_LIST: BackgroundRead(True, _FILES),
    A.FILE_SEARCH: BackgroundRead(True, _FILES),
    A.DIRECTORY_SUMMARY: BackgroundRead(True, _FILES),
    A.DIRECTORY_SIZE: BackgroundRead(True, _FILES),
    A.FILE_HASH: BackgroundRead(True, _FILES),
    A.FILE_COMPARE: BackgroundRead(True, _FILES),
    A.FILE_PARSE: BackgroundRead(True, _FILES),
    A.FILE_SEARCH_CONTENT: BackgroundRead(True, _FILES),
    A.WORKSPACE_INDEX: BackgroundRead(True, "folders the person chose to index"),
    A.WORKSPACE_SEARCH: BackgroundRead(True, "the index of folders the person chose"),
    A.GIT_STATUS: BackgroundRead(True, "a repository the job names"),
    A.GIT_DIFF: BackgroundRead(True, "a repository the job names"),
    A.GIT_LOG: BackgroundRead(True, "a repository the job names"),
    A.LOG_ANALYZE: BackgroundRead(True, "system logs, for a job that watches the computer's health"),
    A.EMAIL_FETCH: BackgroundRead(True, "mail through the connection the person set up, for jobs such as a summary"),
    A.EMAIL_SUMMARIZE: BackgroundRead(
        True, "mail through the connection the person set up, for jobs such as a summary"
    ),
    A.CALENDAR_FETCH: BackgroundRead(True, "the person's calendar, for reminders and checks they set up"),
    A.CALENDAR_RECONCILE: BackgroundRead(True, "the person's calendar, for reminders and checks they set up"),
    A.CALENDAR_PARSE: BackgroundRead(True, "a calendar file the job names"),
    A.CALENDAR_LIST_EVENTS: BackgroundRead(True, "the person's calendar, for reminders and checks they set up"),
    A.BROWSER_EXTRACT: BackgroundRead(True, _OWN_BROWSER),
    A.BROWSER_EXTRACT_TABLE: BackgroundRead(True, _OWN_BROWSER),
    A.BROWSER_EXTRACT_LINKS: BackgroundRead(True, _OWN_BROWSER),
    A.BROWSER_SCREENSHOT: BackgroundRead(True, _OWN_BROWSER),
    A.BROWSER_LIST_TABS: BackgroundRead(True, _OWN_BROWSER),
    A.BROWSER_PAGE_INFO: BackgroundRead(True, _OWN_BROWSER),
    A.BROWSER_SNAPSHOT: BackgroundRead(True, _OWN_BROWSER),
    A.BROWSER_WAIT: BackgroundRead(True, _OWN_BROWSER),
    A.API_SCRAPE: BackgroundRead(True, "a public page; a local address asks first"),
    A.REGISTRY_READ: BackgroundRead(True, "Windows settings; writing them is refused in the background"),
    A.GNOME_SETTING_READ: BackgroundRead(True, "desktop settings"),
    A.TRIGGER_LIST: BackgroundRead(True, "Heliox's own triggers"),
    A.SCHEDULE_LIST: BackgroundRead(True, "the scheduled tasks' names and commands, for a job that checks them"),
    A.MCP_LIST_TOOLS: BackgroundRead(True, "the names of the person's MCP tools"),
    A.PROCESS_LIST: BackgroundRead(True, "program names and their use of the processor and memory"),
    A.SYSTEM_INFO: BackgroundRead(True, _STATE),
    A.SYSTEM_HEALTH_REVIEW: BackgroundRead(True, _STATE),
    A.DISK_USAGE: BackgroundRead(True, _STATE),
    A.MEMORY_USAGE: BackgroundRead(True, _STATE),
    A.CPU_USAGE: BackgroundRead(True, _STATE),
    A.NETWORK_INFO: BackgroundRead(True, _STATE),
    A.BATTERY_INFO: BackgroundRead(True, _STATE),
    A.VOLUME_GET: BackgroundRead(True, _STATE),
    A.BRIGHTNESS_GET: BackgroundRead(True, _STATE),
    A.WIFI_LIST: BackgroundRead(True, _STATE),
    A.DISK_LIST: BackgroundRead(True, _STATE),
    A.USER_LIST: BackgroundRead(True, _STATE),
    A.USER_INFO: BackgroundRead(True, _STATE),
    A.SERVICE_STATUS: BackgroundRead(True, _STATE),
    A.PACKAGE_SEARCH: BackgroundRead(True, "package names from the package manager"),
    # Listed as reads but they show or open something; nothing private comes back.
    A.OPEN_URL: BackgroundRead(True, "opens a page; returns nothing private"),
    A.OPEN_APPLICATION: BackgroundRead(True, "opens a program; one that runs a command is refused as shell_command"),
    A.NOTIFY: BackgroundRead(True, "shows a notice; returns nothing"),
    A.REQUEST_HUMAN_HELP: BackgroundRead(True, "asks the person; returns nothing"),
}

BACKGROUND_DENIED_READS = tuple(sorted(kind.value for kind, read in BACKGROUND_READS.items() if not read.allowed))

__all__ = [
    "ASKS",
    "ASKS_EVERY_TIME",
    "BACKGROUND_DENIED_READS",
    "BACKGROUND_DENIED_RUNS",
    "BACKGROUND_READS",
    "CODE_RUNNERS",
    "INSTALLED",
    "ISOLATED_ONLY",
    "asks_every_time_reason",
    "counts_as",
    "opens_a_command",
    "refused_everywhere",
    "runs_code_unisolated",
]
