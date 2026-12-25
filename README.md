# Heliox OS: an open-source AI agent that controls your computer

<p align="center">
  <a href="https://github.com/VyomKulshrestha/Heliox-OS/releases"><img src="https://img.shields.io/github/v/release/VyomKulshrestha/Heliox-OS?color=00f0ff&label=Release" alt="Latest release"></a>
  <a href="https://github.com/VyomKulshrestha/Heliox-OS/releases"><img src="https://img.shields.io/github/downloads/VyomKulshrestha/Heliox-OS/total?color=7c6fe0&label=Downloads" alt="Total release downloads"></a>
  <a href="https://github.com/VyomKulshrestha/Heliox-OS/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/VyomKulshrestha/Heliox-OS/ci.yml?label=CI" alt="CI status"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/VyomKulshrestha/Heliox-OS?color=blue" alt="MIT license"></a>
  <a href="https://olud.ai/project/vyomkulshrestha-heliox-os.html"><img src="https://olud.ai/badge.php?tool=vyomkulshrestha-heliox-os" alt="Heliox OS stars and world-model rank on olud.ai"></a>
</p>

**Tell Heliox what you want done on your computer. It shows the plan, has it checked before it acts, and can put
things back afterwards.**

Heliox OS is a free, MIT-licensed desktop app for Windows, macOS and Linux. You can type to it or talk to it, and it
answers out loud. You choose which apps it may read by itself. With the live companion turned on, it speaks up the
second before you send a mistake.

<p align="center">
  <img src="./docs/assets/heliox-approval-card-dark.png" alt="Heliox OS approval card in dark mode: three reviewers answer Flagged, Stopped and Clear above two steps, each saying what it will do and how much it touches, with Deny and Approve buttons" width="900">
</p>

## What you can check in a minute

- **The plan comes before anything runs.** Each step gets a permission tier and a risk score in code, and risky
  steps wait for you to press Approve. Three reviewers can look at a plan: a second model checks it against your words
  (before it runs whenever a step could do harm), a safety reviewer reads the plans the risk score marks as dangerous,
  and an optional local model, Gnomon, can ask for one more check. A reviewer can stop a plan or ask for your
  approval; none can remove an approval a step needs. ([How a plan is checked](docs/SECURITY_DESIGN.md),
  [the reviewers in the code path](docs/INTERACTION_MODEL.md#handing-over-to-the-planner))
- **"Can undo" or "Can't undo" on each step of the approval card, before you approve.** Afterwards, Undo on the task
  puts back the files, clipboard, environment variables, volume and brightness Heliox changed, and leaves alone
  anything you changed since. ([Per-task undo](docs/SECURITY_DESIGN.md))
- **A signed receipt for every task that ran actions**, which anyone can check with one command from the daemon
  package (`pip install pilot-daemon`): `python -m pilot.workflows.task_receipts verify receipt.json`.
  ([Signed task receipts](docs/SECURITY_DESIGN.md))
- **You choose which apps Heliox may read by itself**, and a new install reads none before you choose. Every change is
  recorded and shown in Settings > Your data.
  ([What it reads](docs/SECURITY_DESIGN.md#-heliox-live-always-on-companion-opt-in))
- **Your own model, and speech on your computer.** Use your own key (OpenAI, Gemini, Claude, OpenRouter or Meta), an
  existing Codex or Claude subscription, or a local model through Ollama or the built-in llama.cpp runner. Speech
  recognition and Heliox's voices run on your computer. ([Model providers](docs/EXTENDING.md#model-provider))

Heliox can take 162 kinds of action ([capabilities.json](capabilities.json)). From your last word to the first sound of
its answer took 1.48 to 2.10 s (median, depending on the voice) and 2.00 to 4.33 s on the slowest turn, measured on one
laptop with synthetic questions and Claude Haiku 5.5 as the talk model on 24 November 2026
([how it was measured](docs/INTERACTION_MODEL.md#3-measured)).

## Install

Download from the [latest release](https://github.com/VyomKulshrestha/Heliox-OS/releases/latest):

| System | Download | Then |
| --- | --- | --- |
| Windows 10 and 11 | `Heliox-OS_<version>_x64-setup.exe` | Run it. The installer is not code-signed yet, so SmartScreen shows "Windows protected your PC": choose More info, then Run anyway. With Smart App Control on, Windows 11 blocks it. |
| macOS 10.15 or later | `Heliox-OS_<version>_aarch64.dmg` (Apple Silicon) or `_x64.dmg` (Intel) | Drag Heliox-OS to Applications. The app is not notarised yet, so the first time macOS says it cannot verify it: open System Settings > Privacy & Security and press Open Anyway. |
| Linux (x86_64) | `.deb`, `.rpm` or `.AppImage` | `sudo apt install ./Heliox-OS_<version>_amd64.deb`, or `sudo dnf install ./Heliox-OS-<version>-1.x86_64.rpm`, or make the AppImage executable and run it. |

On first run the app shows what it will download, with sizes, before it downloads anything: the core is about 450 MB
on Windows, 430 MB on macOS and 530 MB on Linux once installed. If the computer has no Python 3.11 to 3.13, it fetches
its own (about 110 to 160 MB) and leaves the system's alone. Then add a model key, sign in with a subscription, or pick
a local model. What each step does, and which check proves it on which system, is in
[docs/FIRST_RUN.md](docs/FIRST_RUN.md). To check a download against the release's checksums, see
[docs/RELEASE_SIGNING.md](docs/RELEASE_SIGNING.md).

To send tasks from an MCP client, start Heliox and have the client run `uvx pilot-daemon mcp`. Every action still waits
for your approval in the window ([docs/MCP.md](docs/MCP.md)).

**Make Heliox yours:** [Extending Heliox](docs/EXTENDING.md) (catch packs, skills, plugins, MCP servers, faces) ·
[Contributing](CONTRIBUTING.md) · [Roadmap](ROADMAP.md) · [Governance](GOVERNANCE.md)

## What Heliox is

<p align="center">
  <a href="https://www.helioxos.dev/"><strong>Website</strong></a> •
  <a href="https://github.com/VyomKulshrestha/Heliox-OS/releases"><strong>Download</strong></a> •
  <a href="https://www.helioxos.dev/proof.html"><strong>Evidence</strong></a> •
  <a href="https://www.helioxos.dev/#comparisons"><strong>Compare</strong></a> •
  <a href="docs/SPONSORING.md"><strong>Sponsor</strong></a>
</p>

Heliox OS is an MIT-licensed, local-first desktop agent for Windows, macOS, and Linux. It translates typed or spoken requests into validated plans, routes actions to specialist providers, asks before risky or irreversible work, and reports completion only through the guarded execution path.

Heliox is an application that runs on top of an existing operating system; it is not an operating-system kernel. Local-first also does not mean every configuration is offline: cloud models and third-party integrations receive the context required for tasks that use them.

**Name disambiguation:** Heliox OS is this desktop-agent project at `helioxos.dev` and `VyomKulshrestha/Heliox-OS`. It is unrelated to heliox helium-oxygen medical gas and to other products named Heliox, including Heliox IDE.

```text
User intent → Planner → Permission and risk gates → Specialist → Executor → Verifier
                    ↘ durable task state, memory, audit, cancellation and recovery ↗
```

Published release: **v0.18.0** · Windows is the primary hardware-development platform.

v0.18.0 adds a choice of which apps Heliox may read by itself ("Every app except these", "Only these apps" or "None for now", with nothing read on a new install before you choose), one question when a request fits two to four files, folders or triggers equally well, what each task has cost in model calls with a limit you can set, dropped documents that say why they cannot be read, speech recognition in a process of its own so a crash in it does not end Heliox, speech output through WASAPI on Windows, fewer looks at the screen while nothing happens, one form for system schedules on Windows, macOS and Linux, and approval cards that name a step that cannot be done ([release notes](docs/releases/v0.18.0.md)). It builds on v0.17.0's spoken conversation in real time, live companion, plain approval cards and checks after actions, v0.16.0's built-in commands answered in code, v0.15.0's per-task undo, signed task receipts and activity timeline, and v0.14.0's MCP tools and fail-closed approvals. Provider subscriptions, integrations, peers, hardware inputs, and host actions remain subject to their documented availability and safety boundaries.

## Why Heliox

- **Acts instead of only answering:** supported browser, desktop, file, process, package, Git, integration, screen, and workflow operations enter a real execution path.
- **Verifies instead of assuming:** results pass through executor contracts, and selected actions also have independent post-condition checks.
- **Keeps authority explicit:** five permission tiers, irreversibility flags, per-action approvals, source-scoped gateway policy, cancellation, and fail-closed snapshot requirements bound risky work.
- **Coordinates multiple inputs:** text, continuous voice, gesture, gaze, screen context, and experimental neural intent share one priority-controlled interaction path.
- **Runs locally by default:** the daemon, action execution, preferences, audit stores, and supported local models remain on the user's computer.
- **Exposes evidence:** capability coverage, limitations, benchmark data, CI, release feeds, and machine-readable metadata are public.

<a id="action-catalog"></a>

## Evidence snapshot

| Surface              | Current evidence                                                                              | Important boundary                                                                             |
| -------------------- | --------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| Action schema        | 162 declared action types                                                                     | Availability depends on OS, dependencies, permissions, credentials, and policy                 |
| Specialist mesh      | 21 executable specialists with providers for 162/162 declared actions                         | Provider coverage is not universal environment compatibility                                   |
| Outcome verification | 85 of 106 actions that change something have an independent post-condition check, plus 15 checked when a plan declares a check; 56 read-only actions need none | The other 6 rely on the executor result; a read that fails now fails its action instead of returning an error message as data |
| Guarded fast path    | 25.234 ms median, 26.930 ms p95 across 100 non-LLM CPU-usage iterations; zero model calls (26 October 2026) | This is not provider, browser, voice, camera, TTS, neural, or full-workflow latency            |
| Subscription planning | 3/3 fixed Codex CLI cases; 14.708 s median; zero executed or destructive actions             | One account and planning only; not action-execution, Claude, or universal provider evidence     |
| Intent dispatch      | 59/59 curated bounded-intent and ambiguous-fall-through regression cases                     | Fixed corpus; not population-level language-understanding accuracy                            |
| Typed decisions      | Gnomon v4.1 (Qwen3.5-2B QLoRA): 98.3% yes/no and 100% choice accuracy, 0 false allowances on a fresh 128-case authored set | Opt-in; reviews autonomous plans but can only ask for approval; authored labels; rating error 0.202 vs 0.024 for the hosted reference model |
| Learned risk model   | 25,200 training, 5,400 calibration, and 5,400 temporal-validation samples; 5/5 direction invariants | Covers 12 coarse disk/process action transitions; deterministic policy remains authoritative |
| Async responsiveness | 65 heartbeats during a real one-second CPU monitor; 16.618 ms maximum heartbeat interval      | Windows timer granularity and host load apply; this is not UI or hardware-input latency        |
| Assistance co-adaptation | 3/3 policy agency audits passed on two simulated tuning families, five simulated people per family | In-sample simulation only; the adaptive engine does not beat the plain interface for every family; no human accuracy claim |
| Long-term memory | [Memory Bench](docs/MEMORY.md): 11/11 probes after weeks of scripted use, 0 stale facts, also with twice the filler at budgets of 1,500 to 4,000 tokens; 3 of the first 8 passed before the fixes (9 November 2026) | Checks what reaches the prompt, not how a model uses it; scripted sessions |
| Live companion, own data | 29 sentences against a fixed week of calendar, to-dos and reminders: code alone 11/13 contradictions caught, 0 false alarms; with qwen3.5:4b in Ollama 12/13, 0 false alarms, 2.07 s median per model call on a laptop CPU (9 November 2026) | Authored sentences and one synthetic week; [raw results](docs/evidence/live-grounded-eval-2026-11-09.json) |
| Live companion timing | [Live Bench](docs/LIVE_BENCH.md), three typing personas: personal timing 165/168 catches, 0 false alarms, 3 interruptions; first week, before anything is learned (3.0 s mid-sentence wait), 165/168, 0 false alarms, 0 interruptions; the 3 misses are the same spoken slip, once per persona (the known recogniser case) (12 November 2026) | 105 scripted scenarios and simulated people, not recordings of real sessions |
| Plugins              | 6 manifests in the generated public catalog                                                   | Marketplace and local plugins remain capability-constrained                                    |
| CI                   | Python, frontend, visual, Rust, marketplace, and installer gates                              | CI does not prove camera, microphone, speaker, EEG, or human accuracy                          |
| Windows signing      | SignPath test-policy workflow signs and verifies EXE, MSI, and embedded application artifacts | The production certificate is pending; current public installers are not yet production-signed |

> [!IMPORTANT]
> **162/162 provider coverage does not mean 162 independently verified outcomes.** The generated catalog records the provider, permission tier, platform declarations, approval requirements, and verification method for every action.

- [Human-readable evidence and limitations](https://www.helioxos.dev/proof.html)
- [Detailed Markdown evidence](proof.md)
- [Machine-readable capability catalog](capabilities.json)
- [v0.16.0 release software benchmark snapshot (26 October 2026)](docs/evidence/software-benchmarks-2026-10-26.json): includes the new built-in command suite (91/91 handled in code, 1.384 ms median, 14.111 ms p95 per reply, zero model calls)
- [v0.15.0 snapshot (24 October)](docs/evidence/software-benchmarks-2026-10-24.json) and earlier v0.14.0 snapshots: [18 October](docs/evidence/software-benchmarks-2026-10-18.json), [16 October](docs/evidence/software-benchmarks-2026-10-16.json)
- [Raw subscription-planning evidence](docs/evidence/subscription-planning-codex-2026-08-16.json)
- [Historical guarded fast-path benchmark](docs/evidence/react-latency-2026-08-12.json)
- [Live CI history](https://github.com/VyomKulshrestha/Heliox-OS/actions)
- [Release changelog](changelog.md) and [JSON release feed](releases.feed.json)

## Use-case guides

These pages describe the actual workflow, safety boundary, hardware requirements, and known limitations—not only the feature headline.

| Guide                                                                                            | What it answers                                                                     |
| ------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------- |
| [Voice-controlled desktop automation](https://www.helioxos.dev/voice-control.html)               | Continuous listening, speech, approvals, barge-in, and microphone limits            |
| [Browser and application control](https://www.helioxos.dev/browser-app-control.html)             | Target selection, application discovery, visible actions, and verified outcomes     |
| [Accessibility and hands-free operation](https://www.helioxos.dev/accessibility-hands-free.html) | Alternative input paths, stop controls, and remaining validation needs              |
| [Gesture and gaze control](https://www.helioxos.dev/gesture-gaze-control.html)                   | On-device signals, shared-camera behavior, calibration, and false-positive controls |
| [Autonomous workflows](https://www.helioxos.dev/autonomous-workflows.html)                       | Durable jobs, bounded observe-act-verify loops, and approval boundaries             |
| [Plugin marketplace](https://www.helioxos.dev/plugin-marketplace.html)                           | Moderation, integrity verification, permissions, and constrained execution          |
| [Heliox OS neural intent research](https://www.helioxos.dev/neural-research.html)                | BrainFlow synthetic and recorded EEG evidence; no validated live brain-control claim |
| [Existing AI subscription models](https://www.helioxos.dev/subscription-models.html)            | Official CLI login, model selection, quota evidence, and credential boundaries       |
| [Download and first run](https://www.helioxos.dev/download.html)                                 | Files per system, unsigned-installer warnings, checksums and download sizes         |
| [Local AI assistant](https://www.helioxos.dev/local-ai-assistant.html)                           | What stays on the computer with a local model, and what does not                    |
| [Approval and undo](https://www.helioxos.dev/ai-agent-approval-and-undo.html)                    | How to make an agent ask first, and what can be undone                              |
| [Live companion](https://www.helioxos.dev/live-companion.html)                                   | What it notices, what it reads and what it skips                                    |
| [Choosing which apps Heliox may read](https://www.helioxos.dev/choose-which-apps-ai-can-read.html) | The three answers, what is never read, and where a window's name and title go       |
| [Local MCP server](https://www.helioxos.dev/mcp-server-control-computer.html)                    | What an MCP client can ask Heliox to do, its setup, and approval in the window      |
| [Questions and answers](https://www.helioxos.dev/faq.html)                                       | Cost, safety, offline use, models, updating and troubleshooting                     |

## Honest comparisons

The comparison pages are dated, source-linked, and explain when another product or deterministic automation is a better choice.

| Comparison                                                                                           | Decision focus                                                              |
| ---------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------- |
| [Heliox vs Copilot on Windows](https://www.helioxos.dev/heliox-vs-windows-copilot.html)              | Microsoft-integrated assistance versus inspectable cross-platform execution |
| [Heliox vs Open Interpreter](https://www.helioxos.dev/heliox-vs-open-interpreter.html)               | Multimodal desktop companion versus coding-agent harness                    |
| [Heliox vs scripts, macros, and RPA](https://www.helioxos.dev/heliox-vs-traditional-automation.html) | Adaptive interaction versus deterministic repeatability                     |
| [Open-source computer use agents compared](https://www.helioxos.dev/open-source-computer-use-agents.html) | OpenClaw, Agent S, Cua, OpenAdapt, UI-TARS Desktop and Heliox OS by system, approvals and undo |
| [Heliox vs OpenClaw](https://www.helioxos.dev/heliox-vs-openclaw.html)                               | A desktop app with step-by-step approval versus an assistant in your chat apps |
| [Claude Cowork alternative](https://www.helioxos.dev/claude-cowork-alternative.html)                 | Systems, plans, models, approvals and undo                                  |

No comparison declares a universal winner. See the [transparent cost page](https://www.helioxos.dev/cost.html) for software, provider, model-download, and hardware costs.

<a id="jarvis-autonomy"></a>

## Core capabilities

| Capability             | Implemented behavior                                                                                                                                       |
| ---------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Guarded task execution | Typed plans, source-scoped policy, approvals, cancellation, execution claims, and visible terminal results                                                 |
| Adaptive app tasks     | Bounded observe → act → verify loops with fresh screen evidence, target-window reacquisition, replanning, and no-progress termination                      |
| Continuous voice       | Faster-Whisper/OpenAI Whisper recognition, adaptive-noise VAD with pre-roll, wake-word and follow-up listening, coordinated TTS, barge-in, self-speech suppression, and a non-executing microphone test |
| Interactive companion  | Can warn, revise, stop, accept spoken or typed corrections, answer explicit questions without cancelling a running task, and offer grounded next steps after verified results |
| Local chat sessions    | Separate transcripts and task context with bounded cross-session preference and evidence memory                                                            |
| Dropped documents      | Drop a file on the window and its text goes with your next message. Heliox reads Word documents (.docx), PDFs and plain text files, up to 50 MB a file and 500,000 bytes of text in each, as many as fit in one message. A file it cannot read is named above the message field with the reason: a type it does not read, too large, protected with a password, damaged, without text, too slow to read (a PDF gets 30 seconds), could not be opened, or no room left in the message |
| Gesture and gaze       | 30+ gesture mappings, MediaPipe Tasks 3D landmarks, coarse gaze fusion, calibration, temporal rejection, and opt-in cursor control                         |
| Background workflows   | Durable jobs with pause, resume, cancellation, restart recovery, and guarded autonomous execution                                                          |
| Hybrid risk model      | Deterministic policy plus structured transitions, learned risk, executor-callback history, verified outcome adaptation, and optional shadow UI-JEPA; learned output can only add caution |
| Assistance co-adaptation | Opt-in, consented selection study inside Heliox's window: a world model of the person, the interface and Heliox predicts which help (larger targets, a confirm step, a clarifying question, another input) suits this person today, within rules the person sets; it changes presentation only and never approves or runs anything |
| Per-task undo          | Before a file write, move, copy or delete, a clipboard change, an environment variable, or a volume or brightness change, Heliox keeps what it needs to reverse it. Each finished task's message in chat has **Undo** and **Verify receipt**. After the task, **Review undo** shows what will be put back, what you changed since (left alone) and what can never be undone (messages, web actions, commands); the approval dialog marks each action "Can undo" or "Can't undo" |
| Bounded learning       | Provenance-aware temporal memory, repeated-evidence promotion, replay, drift detection, and reset controls                                                 |
| Plugin ecosystem       | Reviewed GitHub marketplace, signed local plugins, per-file hashes, capability manifests, and constrained native/WASM brokers                              |
| Neural research        | BrainFlow synthetic, recorded EEG playback, public EEGBCI benchmarking, calibrated SSVEP selection, replay-safe Tier 0/1 goals, and explicit staged autonomous task launch |
| MCP interfaces         | Public read-only documentation MCP plus a local, separately authenticated stdio bridge whose tasks use visible Heliox approvals                           |
| Air Handoff            | Opt-in same-LAN phone pairing and one-target encrypted transfer of a held screenshot, text value, or immutable file snapshot. Optionally, a paired phone can send a request that waits for **Run** on the computer; status checks can start at once and answer back to the phone. The phone never approves anything |
| Signed task receipts   | After each task that ran actions, an Ed25519-signed, hash-chained receipt of what ran, what you approved and what happened; contents appear only as hashes, and `python -m pilot.workflows.task_receipts verify` checks one anywhere |
| Today view and brief   | A Today tab shows what Heliox ran, where your time went and what can still be undone, with Undo on each task; an opt-in daily brief arrives at the time you choose, as a notification and in chat, optionally read aloud. "Undo the last two tasks" opens each task's undo preview in turn |
| Your data              | Settings → Your data lists everything Heliox keeps on this computer with sizes and a Clear button for each; "forget my activity from the last hour"; backups to Downloads (never settings, tokens or keys) and restore |
| Command palette        | Ctrl+K (or "what can I say?") lists every built-in command with working examples and your recent requests; choosing one fills the command box so you can check it before it runs |
| Notes, nudges, settings | "Note that the plumber comes Tuesday" / "read my notes"; "tell me if I spend more than an hour on YouTube today" (once a day, from the activity timeline, nothing blocked); "turn on the activity timeline" or "send me a daily brief at 7 pm" by voice (security settings never change by voice) |
| Setups and history     | "Save this as my coding setup" remembers which apps are open and "open my coding setup" brings them back (with normal approvals); "when did I ask you to email the invoice?" searches your task history; "set a timer for 10 minutes" |
| Focus and reports      | "Start a pomodoro", quiet hours ("focus every weekday from 9 to 12") and "say that again"; "Focus for 45 minutes" holds reminders and the brief and keeps Heliox quiet (approvals still come through), then gives one summary of where the time went; the Today tab adds **This week** and **Export report** (Markdown with every task and its receipt id) |
| Reminders and recall   | "Remind me in 20 minutes to stretch" or "tomorrow at 9 to send the report" (kept across restarts, spoken when due); "where did you put my report?" from what Heliox moved or saved; **Show what changed** in the undo preview gives a line-by-line diff of each file Heliox wrote |
| Routines and shortcuts | "Do that every day at 9" turns the last task into a routine that may use only the actions that task used (you confirm on screen); "when I say start work, open VS Code and Slack" creates a voice shortcut; "do that again" repeats the last task with fresh approvals |
| Screen awareness       | Once you have let Heliox read apps: the name and title of the window in front, and a picture of the screen, every 3 seconds while you are active. The picture is shrunk to 64 by 64 to tell whether anything changed. After a minute with no input and nothing new the interval grows to 30 seconds (60 on battery), and your next key or click brings it back within about a second, where the system reports input. Nothing is looked at before you choose which apps Heliox may read, and no picture is taken while the computer is locked, the display is off, or an app Heliox never reads is in front ([how often](docs/ARCHITECTURE.md#how-often-heliox-looks-at-the-screen)) |
| Activity timeline      | Opt-in local record of which app and window title were in front, so "what was I working on yesterday afternoon?" gets an answer by voice or chat (and "what did you do today?" is answered from receipts); never pixels or screen text, password managers and private windows skipped |
| To-do list and habits  | "Add call the bank to my list" / "mark it as done"; "log a workout", "how many workouts this week", "what's my workout streak"; open items and habits show in the Today tab |
| Watchers and reminders | "Tell me when Chrome closes", "…when my download finishes", "…when my battery is full" (only looks, gives up after a day); "remind me every weekday at 9 to check email"; "remind me to submit my timesheet when I open Outlook" |
| Good morning and night | "Good morning" gives today's reminders, your list, streaks to keep and a nearly full drive; "good night" sums up the day with focus time and tomorrow's first reminder; "how long did I focus this week" |
| Quick answers          | Sums and percentages, unit conversions, date countdowns and the time in about 60 cities, worked out exactly in code; "generate a password" (clipboard only, never kept), coin flips, dice, a stopwatch |
| Files and this computer | "What did I download today", "where is my budget spreadsheet" (your own folders, a few seconds at most) and "why is my computer slow" (processor, memory, disks and the biggest apps; closing still asks first) |
| Clipboard and snippets | Opt-in clipboard history in memory only (never passwords or private windows): "what did I copy earlier", "copy the second one back"; "save that as my signature" / "copy my signature"; "during focus, tell me if I open YouTube" |
| Secure integrations    | Settings-managed CalDAV, IMAP/SMTP, and allowlisted SSH connections with secrets kept in the operating-system credential store                            |

While a task runs, choose **Ask without stopping** to ask a question, **Correct task** to interrupt the current step and replan, or **Queue next task** to submit another task for execution afterward. Spoken “quick question …”, status questions, and “next task …” use the corresponding paths. Queued interactive tasks are serialized through the normal approval and verification gates; they are not parallel desktop controllers. The passive screen monitor tracks the active window and visual changes; it does not continuously understand every pixel. “Read my screen” invokes local OCR on demand. Screen context never grants an action or bypasses approval.

## Architecture

```mermaid
flowchart LR
    Input[Text · voice · gesture · gaze] --> Gateway[Interaction gateway]
    Gateway --> Planner[Planner + context]
    Planner --> Safety[Policy · risk · approval]
    Safety --> Mesh[21-specialist mesh]
    Mesh --> Executor[Shared executor]
    Executor --> Verifier[Outcome verifier]
    Verifier --> Result[Visible result]
    Verifier --> Memory[Ledger · memory · replay]
    Memory --> Planner
    Neurod[Synthetic / recorded / local neural sidecar] --> NeuralSelect[Bounded neural selection]
    NeuralSelect --> Gateway
    MCPHost[Local MCP host] --> MCPBridge[Least-privilege stdio bridge]
    MCPBridge --> Safety
    Safety --> Handoff[Explicit one-target Air Handoff]
```

The desktop is a Tauri/Svelte application. A local Python daemon owns planning, permissions, specialist routing, execution, verification, durable state, memory, and model adapters. Browser, OS, integration, plugin, and research paths enter the same safety and audit backbone.

- [Architecture and process boundaries](docs/ARCHITECTURE.md)
- [IPC message formats](IPC_MESSAGE_FORMATS.md)
- [Agent development guide](AGENT_DEVELOPMENT_GUIDE.md)

<a id="security"></a>

## Security and privacy

> [!WARNING]
> Heliox can execute code, modify files, control applications, and invoke external services. Do not run it as root or Administrator for ordinary work. Review approval dialogs, keep backups, and treat model output as untrusted until execution evidence confirms the requested result.

Core guarantees:

- Structured schema validation before execution.
- Five permission tiers plus a separate irreversibility flag for effects that snapshots cannot undo.
- Per-action approval for system-modifying, destructive, root-critical, and irreversible work. An approval that is never answered, or whose reply never reaches the window, expires instead of running; a plan resumed after a restart runs only the actions that were ticked.
- A gesture can approve only a dialog that has been visible for a second, and only the ticked actions.
- Source-scoped gateway floors that a task override may narrow but cannot widen; an action family a profile does not list is read-only.
- Snapshot requirements that fail closed when a required backend is unavailable.
- Per-task undo computed in code, never by a model: it restores only what Heliox recorded, skips anything changed since, needs a click on the preview you saw, and never runs while a task is running.
- HMAC-chained audit records for elevated permission and gateway decisions.
- Real cancellation of in-flight commands and durable reconciliation after reconnect or restart.
- Learned risk, cognitive estimates, adaptation, and neural input cannot grant permission or remove deterministic warnings.
- OS credential stores for API keys; credentials are never written to `.env` or included in plans.
- Air Handoff is off by default; a paired phone can receive only content explicitly held and dropped to it, never daemon RPC or desktop-control authority. Phone requests are a separate opt-in: they wait for Run on the computer, and only a fixed list of status checks may start without you.
- Every task that ran actions leaves a signed, hash-chained receipt; the activity timeline is off by default and never stores pixels or screen text.
- Heliox reads no app by itself until you choose which apps it may read: every app except your list, only the apps on your list, or none for now. The first-run screen asks, with nothing preselected, and **Settings > Live companion** changes it. The choice is checked on every read and holds for Live, screen awareness, the activity timeline, clipboard history, supervision, app reminders, focus heads-ups and what the model is told about the app in front. Once it allows a look, the name and title of the window in front go with your request to the model you chose: they go to the provider with a cloud model, and stay on this computer with a local one unless a cloud provider you also set answers in its place. With the live companion on, the end of the text field you are typing in (at most 400 characters) goes with what you ask Heliox to a model on this computer, and to any other model only if you set `share_screen_text = "on"` under `[conversation]` in config.toml; `"off"` sends it to neither. With none chosen Heliox still does what you ask, and "close this window" and "what app am I in?" still work, because it looks when you ask, once, for that request alone. An install from before v0.18.0 keeps every app except your list, and the record says so. An app Heliox cannot name is not read. Reading the screen covers only the window in front on Windows and macOS, never the windows beside it. Linux cannot picture one window by itself: on X11, with "Every app except these", Heliox reads the screen only while every window on it is one it may read; with "Only these apps", and on Wayland, the screen is not read. Password fields, password managers and what is in Heliox's own window are never read. Each change is written to `live_consent.jsonl` in the data folder, shown in **Settings > Your data**, and can be exported or cleared there. A step you ask for in an app is not governed by this choice.
- Gesture cursor control is off by default and exits on an open palm, stop control, or disabled setting.
- Assistance co-adaptation is off by default and stores nothing without a per-purpose consent record. Its data is encrypted with a per-participant key in the OS keyring, and revoking, expiry or erasing deletes the data and the key. It never commits an ambiguous selection by guessing.

| Tier | Level         | Default behavior | Examples                                             |
| ---- | ------------- | ---------------- | ---------------------------------------------------- |
| 0    | Read only     | Auto-execute     | `file_read`, `system_info`, `clipboard_read`         |
| 1    | User write    | Auto-execute     | `file_write`, `clipboard_write`, `env_set`           |
| 2    | System modify | Confirm          | `package_install`, `service_restart`, `wifi_connect` |
| 3    | Destructive   | Confirm          | `file_delete`, `process_kill`, `power_shutdown`      |
| 4    | Root critical | Confirm          | privileged and disk operations                       |

Some lower-tier effects—such as sending email, invoking a remote SSH command, or pushing a commit—are still irreversible and therefore require confirmation.

Read [docs/SECURITY_DESIGN.md](docs/SECURITY_DESIGN.md) for the threat model, rollback boundaries and supervision controls, and [SECURITY.md](SECURITY.md) for how to report a vulnerability. Read the [privacy policy](https://www.helioxos.dev/privacy.html) before enabling cloud models or integrations.

<a id="installation"></a>

## Installation

### Download the desktop application

The downloads for each system and what the first run does are at the [top of this page](#install). More detail:

- Windows: the setup program, `Heliox-OS_<version>_x64-setup.exe`, is the recommended download; a `.msi` is also published. The `.exe`'s uninstaller stops Heliox's background service and says what it leaves in your home folder. The `.msi`'s uninstall does neither: before uninstalling it, use Settings > "Remove Heliox's files", or sign out of Windows so the service stops ([FIRST_RUN.md](docs/FIRST_RUN.md#removing-helioxs-files)).
- The app starts the local daemon itself. First launch takes longer while Heliox creates its environment and downloads the parts you chose; the window keeps reconnecting during setup.

Windows installers are not yet production-signed. The SignPath test workflow is validated, but Windows may continue to show reputation warnings until the production certificate is issued and connected to the release workflow ([what signing needs](docs/RELEASE_SIGNING.md)). The macOS app is not notarised yet.

### Build from source

```bash
git clone https://github.com/VyomKulshrestha/Heliox-OS.git
cd Heliox-OS/daemon
python -m pip install -e ".[all,dev]"
python -m pilot.server
```

In a separate terminal:

```bash
cd Heliox-OS/tauri-app/ui
npm ci
npm run dev
```

To run the native desktop shell:

```bash
cd Heliox-OS/tauri-app
npm ci
npm run tauri dev
```

Windows contributors can use `setup.ps1`. See [CONTRIBUTING.md](CONTRIBUTING.md) for platform prerequisites and test commands.

### Connect a local MCP host

Start the Heliox desktop application, then configure an MCP host to launch the
installed `heliox-mcp` command (`uvx pilot-daemon mcp` runs the same server from the published package):

```json
{
  "mcpServers": {
    "heliox-local": {
      "command": "heliox-mcp"
    }
  }
}
```

The local server exposes status, capabilities, task preview, submission,
polling, cancellation, and optional local research-only typed-decision scoring
with [Gnomon](docs/GNOMON_TRAINING.md) for single or batched questions. Every submitted action requires visible
approval in Heliox; neither the MCP client nor the research scorer can approve
its own work. See [MCP interfaces](docs/MCP.md) for the tool list and security
boundary.

### Give Heliox tools from other MCP servers

Heliox is also an MCP client. List servers in `mcp_servers.json` inside Heliox's
config folder, in the same format, and the planner can call their tools
(GitHub, Slack, Notion, databases and so on) as ordinary actions:

```json
{
  "mcpServers": {
    "github": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": { "GITHUB_PERSONAL_ACCESS_TOKEN": "..." }
    }
  }
}
```

Tools the server marks read-only run straight away; every other tool asks for
approval with its arguments shown. Call `mcp_client_refresh` (or restart the
daemon) after editing the file.

## Try these tasks

```text
Show me my system information.
Open an installed application and verify its window appears.
Go to Wikipedia's artificial-intelligence page and summarize the introduction.
Create a Python project with tests and run them.
Monitor CPU usage and alert me above 80%.
List every Python file on my Desktop.
Take a screenshot and read the visible text.
Set my volume to 50%.
```

Risky and irreversible tasks may pause for approval. A completed plan is not by itself proof that the requested environmental outcome occurred.

## Configuration

User configuration is stored at `~/.config/heliox-os/config.toml`. Most settings are also available in the desktop Settings panel.

```toml
[model]
provider = "ollama"          # "ollama", "cloud", or "subscription"
ollama_model = "llama3.1:8b"
cloud_provider = "gemini"    # "gemini", "openai", "openrouter", "claude", or "meta"
cloud_model = ""             # OpenRouter defaults to "openrouter/auto"; try "deepseek/deepseek-v4-pro"
subscription_provider = "codex" # "codex" or "claude"
subscription_model = ""      # blank uses the official CLI default
subscription_timeout_seconds = 120
subscription_max_prompt_chars = 48000

[security]
root_enabled = false
snapshot_on_destructive = true

[vision]
mediapipe_backend = "tasks"
gaze_tracking_enabled = false

[gesture_cursor]
enabled = false

[voice]
transcription_engine = "auto"   # "streaming" decodes while you speak (English, live captions, instant text)
turn_detection = "smart_turn"   # answers when your sentence sounds finished, waits when you pause to think
turn_hold_ms = 2500
whisper_model = "small"
language = "auto"
tts_engine = "kokoro_tts"

[undo]
enabled = true               # keep what is needed to undo file and clipboard changes
retention_days = 7
max_task_mb = 512            # larger changes still run, but are listed as not undoable
max_total_mb = 2048

[receipts]
enabled = true
retention_days = 90

[timeline]
enabled = false              # app and window-title history for "what was I working on?"
retention_days = 7
# Apps Heliox never reads by itself while [live] app_mode is "except" (with "only", only the apps listed there are). Edit the list
# in Settings (Live companion or Activity timeline); a name matches any window whose app name or title contains it, in any case, ".exe" optional.
excluded_apps = ["1password", "bitwarden", "keepass", "lastpass", "dashlane", "keychain access"]

[brief]
enabled = false              # one summary of the day at `time`
time = "18:00"
speak = false

[clipboard]
history = false              # remember recent copies in memory for "what did I copy earlier?"

[suggestions]
enabled = false              # offer one gentle, code-computed nudge now and then; never acts

[live]
enabled = false              # always-on companion: notices slips as you type or speak, says so at your pause
level = "balanced"           # "quiet", "balanced" or "proactive"
read_focused_text = true     # the field you're typing in; never password fields. Windows: UI Automation. macOS: needs
                             # the Accessibility permission. Linux: apps on the accessibility bus (X11 and Wayland)
                             # nor the apps in [timeline] excluded_apps ("Apps Heliox never reads" in Settings)
app_mode = ""                # what Heliox may read by itself. "except": every app except [timeline] excluded_apps;
                             # "only": only the apps in only_apps; "none": none for now; "": not chosen yet.
                             # With the last two, and any other value, it reads nothing
only_apps = []               # up to 50 names; the window title does not count, only the app's name
listen_to_speech = true      # check what you say to Heliox, too
ocr_fallback = false         # read the window in front for errors when no field is readable
personal_timing = true       # learn how long you pause mid-sentence, so it waits for a real break
grounded_checks = false      # check what you write against your own calendar, to-dos and reminders
grounded_model = "qwen3.5:4b"  # the local Ollama model that links paraphrases; code does the rest

[co_adaptation]
enabled = false              # the selection study; also needs a consent record per participant
adaptive_enabled = false     # learned choices from the second session; also needs the adaptive_assistance purpose
learn_across_sessions = false
ambiguity_threshold = 0.25   # may only be made stricter; never learned
```

Mail, GitHub and chat actions are connected in Settings. Mail uses the account under **Settings > Email integration** (both mail actions send from it); Slack, Discord and GitHub are under **Settings > Connections**. Every secret goes to the operating system's credential store (Windows Credential Manager, macOS Keychain, or a Secret Service keyring on Linux) and is never shown again: Settings shows only whether a connection is set and, for a webhook, its host and last four characters. A plan never needs a token, password or webhook address.

The daemon's environment variables still work for setups that already use them. Settings comes first; a variable is read only when nothing is saved in Settings for that service, and Settings says when both are set. On Linux with no Secret Service (a headless or minimal desktop) Settings cannot save a connection and says so; the variables are then the way to connect.

| Settings | Environment variable (fallback) | Used by |
| --- | --- | --- |
| Email integration: SMTP host, port, user name, app password | `SMTP_SERVER`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS` | `api_send_email`, `email_reply` (the email agent uses Settings only) |
| Connections > GitHub: personal access token | `GITHUB_TOKEN` | `api_github`; without a token only public reads work |
| Connections > Slack: webhook address | `SLACK_WEBHOOK_URL` | `api_slack` (an incoming webhook) |
| Connections > Slack: bot token and channel ID | `SLACK_BOT_TOKEN`, `SLACK_CHANNEL_ID` | optional: read a sent Slack message back from the channel to confirm it arrived. The token needs `channels:history` (or `groups:history` for a private channel) and the app must be in the channel the webhook posts to. Without them a Slack send is reported, not verified |
| Connections > Discord: webhook address | `DISCORD_WEBHOOK_URL` | `api_discord` |

When a service is not connected, or it refuses the saved secret, the action fails and names the Settings place to fix it. "Post a test message" in Connections posts a real message to the connected Slack or Discord channel and asks first; the GitHub check only reads the token's own user; opening Settings sends nothing.

A webhook address is itself a password: anyone who has it can post. Wherever Heliox shows or keeps a plan (the approval, the audit log, receipts, task history, a saved plan, its logs) the address appears masked as the host and its last four characters, and so does any address with a user, a password or a token in it, and any GitHub token, mail password or credential header (`Authorization`, `Cookie`, `X-Api-Key` and similar; the scheme word such as `Bearer` and the last four characters stay) a plan carries. The approval still says which host receives a credential. A saved plan that holds such a value keeps the real value in the credential store, tied to that plan, so the plan can be continued after an interruption or a later approval; the entry is removed when the plan finishes or is turned down, and after seven days at most. Without a credential store, or when the value is too large for it, the value is kept in memory until Heliox restarts, and a step resumed after that fails before sending anything and says why.

OpenRouter uses its OpenAI-compatible endpoint. Settings and first-run setup offer automatic routing, DeepSeek V4 Pro, the latest DeepSeek V4 Flash alias, and other current aliases; an exact OpenRouter catalog model ID can also be entered manually. Provider keys remain in the operating-system credential store.

### Use an existing Codex or Claude subscription

Install and sign in through the provider's official CLI (`codex login` or
`claude auth login`), then choose **Existing AI subscription** in first-run
setup or Settings. Heliox does not copy browser sessions, read OAuth files, or
store these credentials. The CLI runs as a text-only model helper in a sterile
temporary directory; Codex is read-only and ephemeral, while Claude has tools,
browser integration, slash commands, and session persistence disabled. Heliox
still owns schema validation, policy, approval, execution, and verification.
See the official [Codex with ChatGPT plan guide](https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan)
and [Claude Code authentication guide](https://code.claude.com/docs/en/authentication)
for provider-owned installation and login requirements.

The provider CLI adds its own instruction overhead. Settings separates the
Heliox prompt estimate from provider-reported input, cached input, uncached
input, and output. Exact repeated requests use Heliox's response cache and do
not consume provider quota. The prompt-context cap prevents unbounded history;
simple deterministic commands continue to use local fast paths with zero model
calls. Subscription allowance and model availability remain governed by the
user's provider plan, not by Heliox.

Run the optional planning-only benchmark from `daemon/` to measure latency,
plan quality, and reported usage without executing any proposed action:

```bash
python benchmarks/subscription_planning_suite.py --provider codex
```

Kokoro, Pocket TTS, gaze, gesture tracking, and the learned-risk model are CPU-capable; CUDA is not required. Kokoro and Pocket synthesis runs in a short-lived worker that remains available for a 10-second speech burst, then exits so PyTorch/CUDA libraries do not stay mapped in the control daemon. Optional models still consume storage, memory, CPU time, and download bandwidth while active.

## Platform and research boundaries

| Surface                 | Current status                                                                                                                             |
| ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| Windows 10/11           | Primary development and hardware-validation platform                                                                                       |
| Ubuntu/Debian           | Python/UI CI plus desktop packages; integrations and permissions vary                                                                      |
| macOS                   | Python/UI CI plus desktop packages; permissions and hardware require local validation                                                      |
| Camera gesture and gaze | Automated geometry, calibration, fusion, and false-positive tests; physical accuracy is not established across users and environments      |
| Voice and TTS           | Routing, fallback, interruption, cancellation, synthetic ASR, and non-executing microphone-test coverage; human microphone accuracy and audible quality still require human checks |
| Neural intent           | Synthetic BrainFlow and recorded EEG paths are tested. A user may stage up to eight text-authored goals and use calibrated focus/select to launch one through normal autonomous decomposition, specialist routing, permissions, approvals, and verification. No live headset accuracy, unrestricted thought reading, medical use, or physical authority is established. |
| Cognitive HUD           | Behavioural estimates from local interaction signals, not physiological or medical measurements                                            |
| Assistance co-adaptation | Model, policy, consent store and in-app study are built and tested; every published result comes from simulated users. No claim about people until the pre-registered human study reports. EEG is not part of it. |
| Air Handoff             | Automated pairing, cryptography, replay, expiry, file-snapshot, and browser-receiver tests pass. A real phone, LAN/firewall, QR scan, and mobile download still require a human hardware/network check. |

<a id="troubleshooting"></a>

## Troubleshooting

| Problem                                     | First check                                                                                                    |
| ------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| Daemon remains offline                      | Confirm first-run setup finished, inspect `~/.local/state/heliox-os/pilot.log`, and ensure port 8785 is free   |
| Provider key is rejected                    | Re-enter it through Settings and confirm the OS credential store is available; Heliox does not use `.env` keys |
| Voice or camera is unavailable              | Grant OS/WebView permission, select the correct device, and close other applications using that hardware       |
| Installed application is not found          | Use its installed display name; missing or ambiguous application matches fail visibly                          |
| Optional Windows model reports missing DLLs | Install the Microsoft Visual C++ Redistributable, open a new terminal (or restart Windows if the error stays), then reinstall the relevant daemon extra in 64-bit Python |

Open a [bug report](https://github.com/VyomKulshrestha/Heliox-OS/issues/new/choose) with the operating system, Heliox version, logs, expected result, and observed result. Hardware-dependent reports should also include the device and environment.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [MCP interfaces and local-host setup](docs/MCP.md)
- [Security policy](SECURITY.md) and [security design](docs/SECURITY_DESIGN.md)
- [Windows signing](docs/WINDOWS_SIGNING.md)
- [Gesture and gaze control](GESTURES.md)
- [Plugin marketplace](docs/PLUGIN_MARKETPLACE.md)
- [Neural intent research controls](docs/NEURAL_INTENT.md)
- [Intelligence evaluation and research map](docs/INTELLIGENCE_EVALUATION.md)
- [Assistance co-adaptation: model, consent and evidence](docs/COADAPTATION.md)
- [Heliox Live Bench: when the live companion speaks up, measured](docs/LIVE_BENCH.md)
- [Memory and context: what reaches the model, measured with Heliox Memory Bench](docs/MEMORY.md)
- [Catch packs: teach Heliox Live new slips, through a precision gate](docs/LIVE_CATCHES.md)
- [Opt-in recorded workflows and local visual samples](docs/RECORDED_WORKFLOWS.md)
- [Gnomon typed-decision model: training, gates and results](docs/GNOMON_TRAINING.md)
- [Public decision-corpus adaptation log](docs/PUBLIC_CORPUS_ADAPTATION.md)
- [Forensics runbook](docs/FORENSICS_RUNBOOK.md)
- [Extending Heliox](docs/EXTENDING.md)
- [Contributing](CONTRIBUTING.md), [governance](GOVERNANCE.md) and [roadmap](ROADMAP.md)
- [Checking a download, and release signing](docs/RELEASE_SIGNING.md)
- [Website agent index](https://www.helioxos.dev/llms.txt) and [repository agent index](llms.txt)
- [CodeMeta](codemeta.json), [citation metadata](CITATION.cff), and [machine-readable releases](releases.json)

### Agent and search discovery

Heliox publishes public, read-only discovery surfaces so search engines and assistants can inspect current capabilities and limitations instead of inferring them from marketing copy:

- [Agent index](https://www.helioxos.dev/llms.txt) and [machine-readable capabilities](https://www.helioxos.dev/capabilities.json)
- [Public OpenAPI document](https://www.helioxos.dev/openapi.json) and [API catalog](https://www.helioxos.dev/.well-known/api-catalog)
- [Read-only documentation MCP manifest](https://www.helioxos.dev/.well-known/mcp.json)
- [Agent skills index](https://www.helioxos.dev/.well-known/agent-skills/index.json)
- [Human evidence center](https://www.helioxos.dev/proof.html), [Markdown evidence](https://www.helioxos.dev/proof.md), and [release feed](https://www.helioxos.dev/releases.json)

These surfaces improve technical discoverability; they do not guarantee search ranking, citations, sponsorship, or funding. External visibility is measured separately through a recurring prompt and index audit.

The public documentation MCP is intentionally unable to control a computer.
Local control uses the separately authenticated stdio bridge documented in
[MCP interfaces](docs/MCP.md), and its work remains approval-gated in the
desktop application.

## Support Heliox

<a href="https://github.com/sponsors/VyomKulshrestha"><img src="https://img.shields.io/github/sponsors/VyomKulshrestha?color=ea4aaa&label=Sponsor" alt="Sponsor Heliox OS"></a>

Heliox is free and open source. Sponsorship funds the physical validation that software-only CI cannot provide: microphones, cameras, accessibility devices, EEG acquisition hardware, clean-machine release testing, and cross-platform systems.

- [Sponsor through GitHub Sponsors](https://github.com/sponsors/VyomKulshrestha)
- [Read the funding goals and reporting policy](docs/SPONSORING.md)
- Lend test hardware, contribute code, or publish reproducible hardware results
- Connect the project with accessibility, human-computer interaction, or neurotechnology laboratories

Sponsorship never purchases security exceptions, private user data, approval bypasses, or control over technical results.

## Contributing

1. Read [CONTRIBUTING.md](CONTRIBUTING.md).
2. Choose a [good first issue](https://github.com/VyomKulshrestha/Heliox-OS/issues?q=is%3Aissue+is%3Aopen+label%3A%22good%20first%20issue%22).
3. Review the [Code of Conduct](CODE_OF_CONDUCT.md).
4. Have a question? Ask it in an [issue](https://github.com/VyomKulshrestha/Heliox-OS/issues).

## License

Heliox OS is available under the [MIT License](LICENSE).
