---
title: Heliox OS changelog
canonical_url: https://www.helioxos.dev/changelog.md
last_updated: 2026-12-25
---

# Heliox OS changelog

This page is generated from the changelog shipped by the Heliox daemon. It distinguishes published installers from draft and source-only milestones; current limitations remain in the proof center.

## 0.18.0 — A Choice of Apps, One Question and Task Costs

Status: **Published**

Released: **2026-12-25**

A choice of which apps Heliox may read by itself, one question when a request fits several things, what each task has cost with a limit you set, dropped documents that say why they cannot be read, speech recognition in its own process, WASAPI sound on Windows, one form for system schedules, and steps that cannot be done named on the card

- **Which Apps May Heliox Read?** — You choose what Heliox may read by itself: "Every app except these", "Only these apps" or "None for now". A new install reads no app by itself until you answer. Password fields, password managers and what is in Heliox's own window are never read, and every change is shown in Settings, Your data.
- **Which One Do You Mean?** — When a request fits two to four files, folders or triggers equally well and a wrong pick would change something, Heliox asks one question and does nothing until you click, type or say the answer. An answer chooses and never approves. Settings, Security has the switch.
- **What a Task Costs, and a Limit** — The plan and approval cards show what the request has spent on model calls and, once 5 earlier tasks like it have finished, what those cost to run. A limit in dollars, for one task or for every task, pauses the task before its next model call.
- **Dropped Documents Say What Is Wrong** — A dropped file that cannot be read is named above the message field with the reason: a type Heliox does not read, too large, protected with a password, damaged, without text or too slow. Word text comes back as it reads in Word, and a PDF is read in a process of its own.
- **Hearing in Its Own Process** — Speech recognition runs in a process of its own, so a crash in it does not end Heliox. It is started again once; after a second stop within a day, Heliox says so and offers Try again.
- **Sound Through WASAPI on Windows** — Heliox's voice plays through WASAPI on Windows, which starts sooner, and goes on through MME when a device fails. Settings, Voice, Sound output has Automatic, WASAPI and Classic (MME).
- **One Form for System Schedules** — Once, every so many minutes or hours, daily, on chosen weekdays or on a day of the month means the same on Windows, macOS and Linux. A schedule the system cannot run exactly is refused with what it can do, and a task Heliox did not make is never replaced.
- **Steps Left Out Are Named** — A step that cannot be done is named on the approval card with the reason, and the result and the receipt count it as not done. A plan that shows no card does not start.

[Release artifacts](https://github.com/VyomKulshrestha/Heliox-OS/releases/tag/v0.18.0)

## 0.17.0 — Conversation, the Live Companion and Plain Approval Cards

Status: **Published**

Released: **2026-12-23**

Real-time spoken conversation, the live companion, approval cards that say what each step does, clicked approvals for spoken requests, checks after actions, undo that names what it left, jobs limited to their maker, a dark window and a new first run

- **Conversation in Real Time** — Heliox answers out loud as a conversation and stops when you start speaking. An optional face moves its mouth with the voice. Replies are written as sentences, and the planner plans the request in front of it.
- **Plain Approval Cards** — Each step on the card says in one sentence what it will do and whether it can be undone, under what you asked. The three reviewers answer in one strip: Clear, Flagged, Stopped or Did not run. A spoken request may ask for what a typed one may. A card it raises is approved by a click or a typed confirmation in the window, or, if you have turned camera gestures on, by a thumbs-up or a palm pushed forward once the card has been on screen for a second.
- **Live Companion** — Turned on in Settings or by saying "be my live companion", it notices a slip while you type or speak (a weekday that does not match its date, a wrong sum, a pasted key, a risky command) and says so at your next pause. It never reads password fields, Heliox's own window or the apps on the "Apps Heliox never reads" list, which you can edit.
- **Checks After Actions and Undo** — 85 of the 106 actions that change something are checked independently afterwards, and 15 more when the plan declares a check. Undo names anything it could not put back.
- **Jobs Keep to Their Maker** — A background job or a trigger's stored steps may do only what the person who started or made them could do directly. Code a model writes runs isolated or asks, and a write into a place the system runs by itself asks every time.
- **A Dark Window and Speak Aloud** — The window is dark unless you choose light. "Speak aloud" in Settings, Voice turns Heliox's speech off and keeps everything on screen. Settings has a Brain interface section that says what works in software today and what waits for a headset.
- **First Run and Checked Downloads** — Nothing is installed until you press Set up Heliox, and every part shows its size first. A computer without a suitable Python gets a private one. The release workflow attaches SHA256SUMS.txt and makes build attestations for every file.

[Release artifacts](https://github.com/VyomKulshrestha/Heliox-OS/releases/tag/v0.17.0)

## 0.16.0 — To-dos, Watchers, Habits and Quick Answers

Status: **Published**

Released: **2026-10-26**

A to-do list, watchers, repeating and app reminders, good morning and good night, habits, focus history, quick answers, a password generator, file and download questions, a health check, opt-in clipboard history, snippets and focus heads-ups

- **To-Do List** — "Add call the bank to my list", "what's on my list" and "mark call the bank as done" are handled in code. Open items show in the Today tab, the daily brief and the exported report; "mark this email as done" still goes to the planner.
- **Tell Me When** — "Tell me when Chrome closes", "let me know when my download finishes", "tell me when my battery is full" and "tell me when my computer calms down" watch until it happens and say it once. Watchers only look, never change anything, and give up after a day.
- **Repeating and App Reminders** — "Remind me every hour to stand up" and "remind me every weekday at 9 to check email" repeat; interval reminders skip the night. "Remind me to submit my timesheet when I open Outlook" waits for that app to come to the front.
- **Good Morning, Good Night and Habits** — "Good morning" gives today's reminders, your list, streaks to keep and a nearly full drive; "good night" sums up the day with focus time and tomorrow's first reminder. "Log a workout", "how many workouts this week" and "what's my workout streak" track habits, and "how long did I focus this week" reads your focus history.
- **Quick Answers and Helpers** — Sums, percentages, unit conversions, date countdowns and the time in about 60 cities are worked out exactly in code. "Generate a password" puts one on the clipboard only; coin flips, dice, random picks, a stopwatch and "how long until 5 pm" need no model.
- **Your Files and This Computer** — "What did I download today", "where is my budget spreadsheet" and "why is my computer slow" are answered from folder listings and a quick reading of processor, memory and disks. Heliox only reports; closing anything still asks first.
- **Clipboard History, Snippets and Focus Heads-Ups** — Opt-in clipboard history is kept in memory only and skips passwords and private windows. "Save that as my signature" and "copy my signature" reuse text. "During focus, tell me if I open YouTube" gives one gentle heads-up per session and blocks nothing.

[Release artifacts](https://github.com/VyomKulshrestha/Heliox-OS/releases/tag/v0.16.0)

## 0.15.0 — Undoable Tasks, Signed Receipts and Your Day

Status: **Published**

Released: **2026-10-24**

Per-task undo, signed task receipts, an activity timeline with a Today tab and daily brief, focus sessions, reminders, notes, routines, voice shortcuts, setups, phone task requests, a command palette and a Your data panel

- **Per-Task Undo** — Before Heliox writes, moves, copies or deletes a file, replaces the clipboard, sets an environment variable or changes the volume or brightness, it keeps what it needs to reverse that change. Each finished task shows Undo; the preview lists what will be put back, what changed since (left alone) and what can never be undone, and shows a line-by-line diff of each file. "Undo the last two tasks" opens each preview in turn. Undo is computed in code, never by a model, and every undo needs a click.
- **Signed Task Receipts** — Every task that ran actions leaves an Ed25519-signed, hash-chained receipt of what ran, what you approved and what happened, with contents only as hashes. Verify one in chat or check the whole chain in Settings; "what did you do today" and "when did I ask you to" are answered from them, and the Today tab exports a Markdown report.
- **Your Day: Timeline, Today Tab and Daily Brief** — An opt-in activity timeline records which app and window title were in front (never pixels or screen text) so "what was I working on yesterday afternoon" gets an answer. The Today tab shows what Heliox ran, where your time went and what can still be undone; an opt-in daily brief and usage nudges build on it.
- **Focus, Reminders, Notes and Timers** — Focus sessions, pomodoros and quiet hours hold reminders and the brief while approvals still come through. Reminders, timers and quick notes are set and read by voice, kept across restarts and answered in code without the planner.
- **Routines, Voice Shortcuts and Setups** — "Do that every day at 9" turns a finished task into a routine that may use only the actions it used; "when I say start work" creates a voice shortcut; "save this as my coding setup" remembers your open apps; "do that again" repeats the last task with fresh approvals.
- **Phone Task Requests** — A paired Air Handoff phone can send an encrypted, signed request. It waits for Run on the computer, or, if allowed, status checks start at once with a fixed read-only list; the answer goes back to the phone, which can never approve anything.
- **Command Palette and Your Data** — Ctrl+K or "what can I say?" lists every built-in command with working examples. Settings -> Your data shows everything Heliox keeps on this computer with a Clear button for each, "forget my activity from the last hour" removes that stretch, and backups never include settings, tokens or keys.

[Release artifacts](https://github.com/VyomKulshrestha/Heliox-OS/releases/tag/v0.15.0)

## 0.14.0 — Co-Adaptive Assistance and Governed Desktop Agency

Status: **Published**

Released: **2026-10-16**

Consented assistance co-adaptation, accessibility-grounded desktop control, durable and scheduled autonomy, MCP tools, voice-first control while working, and fail-closed settings and approvals

- **Assistance Co-Adaptation** — An opt-in, consented selection study models how a person, the interface and Heliox adapt to each other and predicts which help suits this person today (a larger target, a confirm step, a clarifying question or another input) within rules the person sets. It changes presentation only, never commits an ambiguous selection by guessing, and every published result so far comes from simulated users.
- **Accessibility-Grounded Desktop Control** — Desktop clicks are grounded in the accessibility tree instead of pixels, buttons can be pressed in the background without moving the cursor, browser actions use page snapshots, and the person can take the desktop back at any time while Heliox can hand it over when it needs help. No virtual machine is involved.
- **Durable and Scheduled Autonomy** — Autonomous jobs survive daemon restarts and resume only when the person asks, scheduled runs are limited to an approved list of actions, unreachable goals are reported instead of faked, and each tool call of background work appears as a card in chat.
- **Tools from Your MCP Servers** — Heliox can call tools from the person's own MCP servers listed in mcp_servers.json. Read-only tools run directly, every other tool asks first, and Settings shows each server with a reload button.
- **Voice-First Control While Heliox Works** — Speaking while a task runs does what the person means: corrections, questions and a spoken no reach the running task, background approval dialogs stay open while the person keeps working, and the approval dialog shows what an action will actually run. The world model reviews every autonomous plan.
- **Fail-Closed Settings and Approvals** — Settings change safely while work runs and survive unreadable or hand-edited config files; an action family a gateway profile does not list is read-only; an approval that is never answered expires instead of running; a plan resumed after a restart runs only the ticked actions; and a gesture can approve only a dialog the person can see.

[Release artifacts](https://github.com/VyomKulshrestha/Heliox-OS/releases/tag/v0.14.0)

## 0.13.0 — Verified Autonomy and Runtime Hardening

Status: **Published**

Released: **2026-08-27**

Truthful outcomes, transactional settings, authenticated collaboration, coordinated multimodal control, bounded resources, and measured execution quality

- **Truthful Execution Contracts** — Completed work is revalidated against executor and checkpoint contracts, while failed, rejected, skipped, partial, and unavailable paths remain visible instead of being reported as successful.
- **Transactional Live Settings** — Runtime configuration changes are validated and applied atomically, roll back on failure, and can update supported model limits, devices, calendars, camera, gesture, voice, and mesh controls without leaving split state.
- **Authenticated Peer Collaboration** — Opt-in LAN peers use authenticated setup, bounded timeouts, constrained delegation, and the same permission and startup gates as local collaboration.
- **Coordinated Multimodal Control** — Voice, gesture, gaze, cursor, approval, and staged neural inputs arbitrate shared resources more reliably, including camera ownership, gesture priority, and neural-sidecar diagnostics.
- **Bounded Runtime Resources** — Daemon shutdown now quiesces autonomous jobs, monitors, browser resources, subscription CLIs, input services, and collaboration work; idle local TTS and model workers release heavy memory outside the long-lived daemon.
- **Measured Execution Quality** — The executor records step-budget quality, skips actions only when deterministic postconditions are already satisfied, preserves fast local status paths, and publishes a refreshed reproducible benchmark bundle.

[Release artifacts](https://github.com/VyomKulshrestha/Heliox-OS/releases/tag/v0.13.0)

## 0.12.0 — Governed Intelligence and Handoff

Status: **Published**

Released: **2026-08-16**

Subscription-backed planning, local MCP, secure Air Handoff, verified integrations, and one governed cognitive runtime

- **Existing AI Subscription Providers** — Use an existing Codex or Claude Code login through the provider's official CLI, choose an available model, and inspect bounded plan-usage evidence without copying OAuth credentials into Heliox.
- **Local Heliox MCP** — IDE agents can stage Heliox tasks through a local MCP server while the Heliox daemon retains identity checks, permission gates, approvals, and execution.
- **Secure Air Handoff** — Cast a deliberately selected Heliox view to a paired mobile browser over an ephemeral encrypted session, with explicit start, stop, and gesture controls.
- **Verified Integrations** — Email, calendar, and SSH settings now reach their executable specialists through credential-vault, RPC, policy, and result contracts.
- **Unified Cognitive Runtime** — Companion narration, learned-risk interruption, follow-up suggestions, and autonomous execution now use the live production gateway instead of duplicate runtime state.
- **Evidence-Driven Reliability** — Local health reviews, neural staged-goal dispatch, model timeouts, microphone capture, MCP version reporting, and forensic results now fail more truthfully.

[Release artifacts](https://github.com/VyomKulshrestha/Heliox-OS/releases/tag/v0.12.0)

## 0.11.1 — Adaptive Companion Release

Status: **Published**

Released: **2026-08-12**

The complete v0.11 companion feature set with deterministic Windows packaging

- **Reliable Windows Release Delivery** — The Windows release pipeline now prefetches and checksum-verifies WiX with explicit retries before building MSI and NSIS installers.

[Release artifacts](https://github.com/VyomKulshrestha/Heliox-OS/releases/tag/v0.11.1)

## 0.11.0 — Adaptive Multimodal Companion

Status: **Source Milestone**

Source milestone: **2026-08-12**

Adaptive learning, coordinated multimodal control, expanded specialists, and guarded neural research

- **Continuous Companion Loop** — Always-on voice, spoken suggestions, interruption, and autonomous browser or application control now share one coordinated execution loop.
- **Adaptive Intelligence Stack** — A bounded experience ledger, temporal memory, verified online adaptation, strategy evolution, and an optional JEPA-style predictor advise future plans.
- **Expanded Specialist Mesh** — Twenty-one specialists provide concrete coverage for all 156 declared action types across desktop, browser, developer, integration, and research workflows.
- **Reliable Multimodal Control** — Gaze, 3D hand gestures, cursor control, wake-word audio, and workflow bindings can operate together with temporal false-positive rejection.
- **Guarded Neural Research Pipeline** — Synthetic BrainFlow and recorded EEGBCI paths now exercise calibrated, signed, consent-bounded neural intents without claiming live brain control.
- **Truthful Execution and Delivery** — Application launch, browser targeting, approvals, cancellations, result reporting, first-run Chromium setup, and cross-platform packaging are more deterministic.

This milestone is included in source and has no separate public installer.

## 0.10.1 — Reliable Interactive Sessions

Status: **Source Milestone**

Source milestone: **2026-07-30**

Persistent sessions, faster browser control, and coordinated companion reliability

- **Persistent Private Sessions** — Start isolated chats, reopen prior sessions, and retain adaptive memory without leaking one conversation's transcript into another.
- **Faster Semantic Browser Control** — Common browser tasks use bounded planning, resolve controls by meaning, and serialize shared-page actions to avoid slow or conflicting execution.
- **Coordinated Companion Services** — Narration, learned-risk interruption, voice, and verified follow-up suggestions remain available together while approvals pass through every action gate.
- **Safer, Truthful Task Results** — Cancelled work, cloud-provider failures, destructive file changes, and exact findings now produce bounded, redacted, recoverable results.

This milestone is included in source and has no separate public installer.

## 0.10.0 — Interactive Companion and Reliability

Status: **Source Milestone**

Source milestone: **2026-07-29**

Companion intelligence, learned safety, multimodal control, and reliable execution

- **Interactive Companion** — Opt-in narration, risk interruption, spoken follow-up, and suggestions now share one coordinated conversation loop.
- **Learned Risk World Model** — On-device learned predictions now advise the deterministic safety gate and can add caution or pause risky actions.
- **Unified Camera Intelligence** — Gaze, hand gestures, and cursor control can run together from one camera stream without suppressing enabled inputs.
- **Moderated Plugin Marketplace** — Reviewed packages are verified by manifest and SHA-256 before installation, and merged catalog entries appear without a desktop release.
- **Reliable Approvals and Results** — Approval responses remain live on the active connection, while cancelled, blocked, and failed actions now finish with truthful terminal results.
- **Durable Voice and Gesture Workflows** — Multi-step workflows can be submitted, paused, resumed, and inspected while autonomous healing remains separately permission-gated.

This milestone is included in source and has no separate public installer.

## 0.9.0 — JARVIS Autonomy

Status: **Published**

Released: **2026-07-22**

Background autonomy and local multimodal control

- **Autonomous Background Tasks** — Run permission-gated multi-step tasks while continuing to use the app.
- **Live Execution Narrator** — Optionally hear short progress descriptions and risk interruptions.
- **Local Voice, Gesture, and Gaze Inputs** — Use on-device multimodal controls without sending camera frames.

[Release artifacts](https://github.com/VyomKulshrestha/Heliox-OS/releases/tag/v0.9.0)

## Current evidence

See [evidence and limitations](https://www.helioxos.dev/proof.md) and the [machine-readable capability catalog](https://www.helioxos.dev/capabilities.json).
