# Security design

How Heliox keeps an agent that acts on your computer inside what you allowed: what runs by itself, what asks, what is
isolated, and what each feature may and may not do. This is the design material that used to make up most of
[SECURITY.md](../SECURITY.md); it moved here unchanged on 22 December 2026. How to report a vulnerability, and which
versions get fixes, are in SECURITY.md.

## Code, commands and places the system runs by itself

The rules are data in `daemon/pilot/security/run_rules.py` and `daemon/pilot/security/autorun_places.py`, and
contract tests walk the action catalog against them.

- **What isolates code.** Only the container backend with `security.sandbox_network = false` isolates code: no
  network, a read-only root file system, only the script mounted, no capabilities, user "nobody", nothing of the
  person's home, files, credentials, environment or other processes. The restricted backend is a child process with a
  stripped environment (resource limits on POSIX, an `unlink` syscall deny list on Linux): it runs with the person's
  own access to their files and the network, and `sandbox_network = false` does not apply to it.
- **Code without a card.** Code a model writes when the step runs (`code_generate_and_run`) runs without an approval
  card only in the isolating container. Where there is none it is refused for every source, and the planner is asked
  once to write the code out in a `code_execute` step instead.
- **Asked every time.** `shell_command`, `shell_script`, `pty_exec`, `code_execute` without the isolating container,
  `dbus_call`, `schedule_create`, and `open_application` of an interpreter or command runner with arguments (or of a
  script or batch file) ask every time, whatever any setting says. The card shows the code or command and says that
  it runs with the person's own access to their files, their programs and the network. A model may not rewrite
  approved code after it fails unless the container isolates it. "Asks every time" is its own fact
  (`Action.asks_every_time`, read by the approval decision); it does not make a step irreversible, which keeps
  meaning only that nothing can undo it.
- **System schedules.** `schedule_create` takes one structured schedule (`pilot.system.schedule_form`) with the same
  meaning on Windows, macOS and Linux, in the computer's local time, and one program with its arguments. Task names,
  schedules and commands are checked before anything changes; pipes, redirects, variables, wildcards and several
  commands are refused, and so is a schedule the system cannot run exactly as asked. A task Heliox cannot recognise as
  its own is never replaced; one it made is, and the card says so. The rules of a shell command run now hold for the
  scheduled one: the commands blocked in Settings (checked before the card and again when the step runs; the program is
  compared by its name too), the flag a command such as `rm` or `taskkill` needs, and the dangerous arguments that mark
  a step irreversible. A program that raises rights (`sudo`, `runas`) is refused. The list of commands a direct shell
  step may name does not apply, because the usual task is the person's own script; the card always asks instead. On Windows and macOS no shell reads
  the command; in a crontab every argument is quoted. The card says the schedule in words built in code, and the
  read-back afterwards compares the command and the schedule the system holds with the approved ones.
- **Places the system runs by itself.** A write into a start-up or auto-run place (the Startup and Start Menu
  folders, the task scheduler's folder, PowerShell profiles, LaunchAgents and LaunchDaemons, `~/.config/autostart`,
  systemd units, cron folders, shell profile and rc files, folders on the command path inside the home folder, git
  hooks and config, `~/.ssh`, browser extension folders, Python's user site-packages, Heliox's own program and config
  folders), by any file action and any spelling of the path, asks every time and its card says the system will run or
  load the file by itself later. So does writing a launcher file type (an executable, a batch file, a shortcut, a
  script host file, a `.desktop` entry) anywhere, setting a variable such as `PATH` or a persistent one, and
  writing a registry key Windows starts programs from (Run and RunOnce, Winlogon, the command processor's AutoRun,
  a file type's open command, the environment).
- **A step that cannot be done.** A step that fails validation (a protected folder, a command that is not allowed, a
  schedule the system cannot run) is never dropped quietly. The approval card names it and why, with the later steps
  that need it; they are no rows of the card, only the approved rest runs, and the result and the receipt count the
  steps left out. A plan that shows no card, a background job's plan and a trigger's stored steps do not start at all
  when they hold such a step (`pilot.agents.left_out`).
- **Background jobs.** The autonomous and self-healing sources may not run any of the above, may not write those
  places, and may not read the screen, the clipboard, environment variables or a process's command line. A trigger's
  stored steps, approved when the person made the trigger, run as stored. The live companion reads the focused field
  and the screen through its own engine under its own settings, not through steps.

## Linux Syscall Guard

Restricted sandbox mode can enable a Linux-only seccomp-BPF guard for generated
code. The first guard blocks `unlink` and `unlinkat`, which prevents sandboxed
code from deleting files even if it reaches the subprocess runtime. Unsupported
platforms and Linux architectures fall back to the existing restricted sandbox
without blocking startup.

Config keys:

- `security.sandbox_kernel_guard`: enable or disable the guard. Defaults to
  `true`.
- `security.sandbox_blocked_syscalls`: syscall denylist. Defaults to
  `["unlink", "unlinkat"]`.

Manual verification on a supported Linux host:

```bash
cd daemon
python -m pilot.system.linux_syscall_guard --block unlink,unlinkat -- \
  python -c 'import os, pathlib; p=pathlib.Path("/tmp/heliox-guard.txt"); p.write_text("x"); os.unlink(p)'
```

The command should fail with `PermissionError` and leave the file in place.

---

## Intelligence, memory, and self-improvement boundaries

Heliox's intelligence layers share one authority rule: learned or generated
information may improve context, ranking, recovery, or caution, but cannot
grant permission, remove deterministic warnings, or execute by itself.

- The append-only experience ledger redacts secrets and excludes raw camera,
  audio, screen, landmark, and binary payloads by default. Database triggers
  reject update and delete operations. The one exception is the person's own: "Apps and windows Heliox noted" in Your
  data, approved in the daemon's dialog, removes the names of apps and windows from it and nothing else.
- The durable task journal uses hashed resume capabilities and per-action
  execution claims. A completed claim replays its stored result; an interrupted
  or expired claim becomes uncertain and must be reconciled rather than
  repeated. An approval that was granted and then denied by a correction or by
  Stop before the waiting task acted on it is stored as denied, so the plan is
  cancelled, not resumed, after a restart (see **Mid-flight Cancellation**).
- Temporal memory retains provenance, confidence, validity, contradiction, and
  retraction state. It is advisory and cannot prove current machine state.
- What the person told Heliox about themselves leads every planner prompt (at
  most 400 tokens). A fact with one current value (home, workplace, a manager)
  is replaced, and the old one retracted, when the person states a new one.
  Conversation history and long-term memory are listed with counts in Your data
  and can each be wiped; evidence stays append-only to every code path except
  that wipe. See [Memory and context](MEMORY.md).
- Memory upkeep runs in code every six hours: expired working memory is
  deleted, near-identical episodes are merged and answer-only episodes older
  than 90 days are let go. It never changes facts.
- The memory tuning loop (`python -m pilot.memory.tune`) only recommends
  retrieval settings that win on held-out benchmark probes without a single
  regression. It never applies them; a person changes the code.
- Online adaptation learns only from new ledger events and verified callbacks.
  Repeated evidence, bounded replay, drift detection, and explicit reset limit
  stale or one-off behavior. It cannot browse or act merely to collect data.
- Strategy candidates remain inert through replay, shadow, consented canary,
  and exact-ID administrator promotion. Automatic promotion is disabled.
- Evolution candidates run only in detached worktrees inside a reviewed,
  network-disabled Docker image with no inherited credentials. The harness
  cannot modify the installed app, push, release, access release secrets, or
  promote its own patch.

See [Architecture](ARCHITECTURE.md) for the complete data flow and
persistent-store boundaries.

### Subscription-authenticated model CLIs

Codex and Claude Code subscription support is a model boundary, not an
execution boundary. Authentication remains owned by the installed official
CLI. Heliox removes API-key environment overrides, never reads the CLI's OAuth
files or browser state, and returns only a redacted connection status to the
UI.

Each request uses a fresh temporary working directory. Codex is invoked in an
ephemeral read-only sandbox with user configuration and repository rules
ignored. Claude is invoked without tools, Chrome integration, slash commands,
or session persistence. Heliox rejects any Codex event representing command,
file, MCP, browser-search, or dynamic-tool activity. Output is treated as
untrusted model text and must pass the same structured Planner, policy,
approval, Executor, and Verifier contracts as every other provider. Prompt and
process output sizes, runtime, and serialized context are bounded.

---

## Co-adaptation assistance (opt-in, presentation-only)

**What this is.** `pilot.coadaptation` learns, per consenting participant, which
kind of selection help works for them inside Heliox's own Selection Study tab:
larger targets, a second click, a hold, a short clarification, or nothing. It is
off by default, it changes only how Heliox-rendered study targets are presented
and what a selection needs from the person, and it is research software: no
claim that it improves selection for people is made until the pre-registered
study reports. See [Co-adaptation](COADAPTATION.md).

**Authority contract.** Co-adaptation is a learned component under the same rule
as the others above: it can add caution or change presentation, and it can never
grant or widen authority. Precedence, top to bottom: the authority layer
(permissions, Agent Gateway, risk gate, approval dialog semantics), then rule C9
(a candidate the host marks irreversible never commits on one activation; it
needs at least a second explicit input whatever the regime or the person's
rules), then the person's explicit rules, then deterministic agency rules, then
the probabilistic safety filter, then the learned policy. Commit rules decide
when the person's own input is accepted as a selection. They never decide what
runs: in Heliox a committed study target does nothing, and an SDK host runs only
what its own authority layer allows for a selection the person made. Nothing
commits on a timeout, on silence, on gaze or on an unanswered prompt.

- Every recommendation carries `authority: "presentation_only"` and
  `execution_authority: false` and holds no plan id, action index, action type,
  coordinate command or callable. No strategy is an `ActionType`, and
  `actions.py`, the verifier registry and `capabilities.json` are unchanged.
- The 16 co-adaptation RPC handlers reach only the co-adaptation service, the
  `co_adaptation` config section and a read-only start check (recording status,
  the interactive-task flag and the neural gate state). A source scan rejects any
  reference to pending confirmations, the executor, `confirm`, the permission
  checker, the gateway, memory, the experience ledger, input control or the
  cursor. A runtime test calls every co-adaptation RPC with a real ledger and a
  pending approval and checks that neither changes.
- There is no approval RPC and no approval data: nothing about approval dialogs
  is sent to, stored by or learned by co-adaptation. No co-adaptation method is
  open to the neural sidecar or the local MCP bridge.
- Import isolation: code under `pilot/coadaptation` imports no authority,
  execution, memory, cognitive, multimodal, neural, intelligence, workflow,
  server or config module (AST tests), and importing `pilot.coadaptation.service`
  in a fresh interpreter loads none of `pilot.actions`, `pilot.security`,
  `pilot.agents`, `pilot.neural` or `pilot.config` (subprocess test). The server
  imports the service lazily inside `initialize()`, so importing `pilot.server`
  loads no co-adaptation code. The service receives a settings provider, a
  gaze-flag provider, file paths, a key provider, the broadcast function and a
  clock, and nothing else.

**Consent and data handling.** Off at three levels: `co_adaptation.enabled` is
false, every write needs an active consent record for the participant, and each
use of the data is a separate purpose (`selection_study`, which is required;
`adaptive_assistance`; `cross_session_learning`; `gaze_prior`; `hand_pointer`;
`research_export`). A consent is typed, names the consent text by version and
SHA-256, expires after the retention the person chose (30 to 365 days, default
90) and can be withdrawn at any time. The database file, keyring entry and
export folder do not exist before the first grant. Data stays on the device in
its own store (`co_adaptation.db`, separate from `experience.db`), each sensitive
column encrypted with AES-256-GCM under a per-participant key held by the OS
keyring; if the keyring is unavailable, the feature stays off. Participant keys
are generated by the daemon (`p-` and 8 hex characters), a display label is
stored only encrypted, and co-adaptation code keeps nothing in browser storage.
Rules set for everyone on the device are protective settings: they live in
`co_adaptation_preferences.json`, survive withdrawal and `reset_config`, and are
removed one by one in Settings. A consent update never extends the original
expiry and deletes what a removed purpose stored. Anyone who uses Heliox on the
device can view and erase every participant; on a shared lab machine the
operator controls access to the device.

**Biometric-derived data.** Movement summaries (reaction and movement time, path
ratio, submovements, peak speed, endpoint offsets), hand-tracking quality
summaries and per-activation gaze regions with their confidence are behavioural,
biometric-derived data. Each is stored only under its purpose, only as these
summaries, and never used to infer health, cognitive or emotional state. Never
stored: video, camera images, landmarks, gaze samples, raw pointer paths, typed
text, transcripts, window titles, screen content and cognitive-engine values.
While a study session is active the UI sends no `gaze_event`, so study gaze adds
no `BIOMETRIC_DERIVED` row to the experience ledger.

**Erasure.** Withdrawal always erases: the participant's in-memory state is
evicted first, then every row and export file is deleted and the keyring key is
destroyed, so encrypted columns in leftover database pages and backups become
unreadable (crypto-shredding; for an erasure that cannot finish at once, see
below). The participant's own rules are deleted too.
Plaintext columns (ids, timestamps, enum levels, versions) of pages SQLite has
not reused are not covered by crypto-shredding; `secure_delete` is on, and when
no participant remains the database files are deleted. Consent expiry erases the
same way, also for a participant whose consent expired while Heliox was closed.
An expired consent is refused at once for study sessions, results and export, but
the erasure itself runs at the next daemon start, `co_adaptation_status` read,
`co_adaptation_session_begin` or call on that participant's open session, and
otherwise from a prune that runs every 24 hours. While Heliox keeps running and
nobody opens Settings or the study, expired rows, exports and the key can
therefore remain for up to 24 hours after the chosen period ends. Withdrawal
erases at once. "Erase today" deletes the day's sessions and every export written
since the earliest of them started. An export the person copied elsewhere is
outside Heliox's reach.

**Erasure that cannot finish at once.** When the OS keyring cannot be reached
(the service then starts degraded, for example because the Secret Service is
locked or not running at login), withdrawal and the expiry prune still delete
every row and export file, but the key stays in the keyring for now, and the
revoke reply carries `key_destroyed: false` and `pending: true`. An export file
another program holds open is handled the same way and counted in
`export_files_left`.
What is left goes on a pending-erasure list next to the database
(`co_adaptation_pending_erasure.json`, which holds only pseudonymous participant
keys and export file names). Heliox retries it at every daemon start,
`co_adaptation_status` read and prune, and on a repeated withdrawal, and deletes
the list once it is empty; while it is not empty, `co_adaptation_status` reports
`erasure_pending: true`. Until the retry succeeds, the key still decrypts the
encrypted columns of backups and leftover pages and any export copied elsewhere,
so crypto-shredding takes effect only when the keyring can be reached again.

**What the probabilistic layers are, and are not.** The safety filter removes a
variant whose credible upper bound on unintended activations exceeds the larger of
the person's tolerance and the baseline's predicted mean plus a margin. It is a
heuristic screen on model predictions with no guaranteed error rate: it ignores
the baseline's own uncertainty, and it can admit a variant with an upper bound of
5% absolute whenever the baseline predicts less than 4%. Calibration suspension
(rule C7) is a tripwire for gross miscalibration: with 50 to 100 buffered trials
it catches a true rate twice the predicted upper bound only about 14 to 21% of the
time when that bound is 0.02 (38 to 55% at 0.05, 56 to 87% at 0.10). Neither is an
authority control. The hard limits are the ambiguity rule (no learned,
exploratory or fallback choice commits an ambiguous activation beyond the plain
interface), rule C9 and the person's own rules.

**Approval audit keys.** The only ledger change in this work is two additive
payload keys on the existing `APPROVAL_RESOLVED` event. `input_channel` records
the authority channel that answered (`dialog`, `gesture`, `voice_deny`,
`internal`, `unknown`); it never records whether a pointer or a keyboard pressed
the dialog's button. `resolution_path` records how the confirmation was resolved
(`confirm_rpc`, `voice_deny`, `interject_deny`, `interject_correction`, `abort`),
or why a plan approval ended without an answer the plan may act on, recorded as
`decision: "expired"` from the `internal` channel: `timeout` (nobody answered in
time), `shutdown` (the daemon stopped first; the durable approval is left
EXPIRED, not DENIED) or `unacknowledged` (an approval whose `confirm` reply never
reached the UI, so the person was never shown that it was accepted; it expires and
the plan does not run). Decision latency is not written to the ledger, and no
`ExperienceEventType` is added.

**Known scope limits, stated plainly.** These stay as they are and are separate
tasks:

- Neural auto-commit after the 800 ms cancel window follows a positive, gated
  neural selection of reversible Tier 0/1 goals; co-adaptation neither copies it
  nor learns from it.
- The Gesture Cursor's predicted-pinch OS click and its missing device-pixel-ratio
  handling are untouched; the study uses its own in-window pointer and never moves
  the OS cursor.
- The Rust cursor commands run without a setting check. Co-adaptation code never
  calls them (static test); hardening them is a separate task.
- ScreenVisionAgent auto-start and the Cognitive Engine and supervision ingestion
  of study input cadence remain; none of them feeds the co-adaptation model.
- The `gaze_gesture_cursor_coexistence` release scenario passes only on
  synthetic fixtures, and the study makes no claim about it.
- Proactive suggestion dwell, voice clarification, AutonomousReviewer, the risk
  gate, temporal memory, the ledger vocabulary, `ActionType` and the capability
  catalog receive no co-adaptation output.

---

## 🚪 Agent Gateway: Scoped Permissions & Audit

**Threat model.** Before this feature, permission policy was entirely global: `PermissionChecker`'s five-tier system applied identically no matter whether an action came from an interactive, user-confirmed request or an unattended autonomous background job (`autonomous_submit`). Two concrete gaps made this exploitable:

1. **All browser action types then present were hardcoded into `actions.py`'s `ALWAYS_SAFE` set**, forcing them to Tier 1 (`USER_WRITE`) regardless of what they actually did. `browser_execute_js` (arbitrary JavaScript execution in page context — cookie/token exfiltration, CSP bypass), `browser_fill_form`, `browser_navigate`, and `browser_click`/`type`/`select` all ran with **zero confirmation, zero snapshot, and zero audit trail** — identical treatment to a harmless `browser_screenshot`.
2. **`DestructiveCriticAgent` only ran inside `server.py`'s interactive `execute` RPC handler**, before `Executor.execute()` was ever called. Any caller reaching `Executor.execute()` a different way — most importantly autonomous background jobs — never passed through the critic at all.

Combined, an autonomous or web-agent-sourced plan could drive the browser (navigate anywhere, execute arbitrary JS, extract and exfiltrate page data) with no confirmation gate, no independent safety review, and no centralized, tamper-evident record of what happened.

**The fix — `pilot.security.gateway.AgentGateway`** — is a second gate checked *alongside* (never replacing) `PermissionChecker` inside `Executor.execute()`:

- **Source-scoped floors.** Every plan is tagged with an `InvocationSource`. Each source has an enforced ceiling per action family (`shell`, `browsing`, `system_control`, `other`) and an explicit deny list — e.g. the `autonomous` profile denies `browser_execute_js`, `power_shutdown`/`power_restart`, and `registry_write` outright, and cannot reach root/Tier-4 actions at all. The `interactive` floor is a strict no-op, since interactive traffic already goes through the full tier/confirmation/critic pipeline. The shipped policy contains 26 source profiles: interactive/autonomous/modality/background sources, the local MCP source, and all 20 specialist gateway roles. Communication and Email are distinct providers that deliberately share the `comm_agent` security identity. The MCP profile cannot reach root authority, denies arbitrary page JavaScript, registry writes, shutdown/restart/logout, and forces visible approval for every submitted action.
- **Unlisted means read-only.** Policy gaps fail closed. A family that a profile does not list is checked as `READ_ONLY`, a `max_tier` table written in `config.toml` with some families left out gives the missing ones `READ_ONLY`, a profile name with no built-in definition starts read-only with root denied, and a source whose profile is missing from the config uses its own built-in profile rather than the interactive one. Only `interactive` and `system_agent` reach root, and both say so explicitly.
- **Per-task overrides can only narrow, never widen.** A caller (e.g. `autonomous_submit`'s optional `scope_override` parameter) may further restrict a source's floor for one specific task, but `resolve_effective_profile()` combines the floor and the override via `min()` on tiers and set-union on deny lists — an override attempting to claim a *wider* tier or re-enable root access is silently clamped back to the floor, never honored. This matters because the override itself is untrusted input from an RPC call.
- **Critic-bypass closed.** `AgentGateway.authorize()` re-implements the same heuristic-risk trigger predicate `server.py` uses for interactive requests, so a Tier 3/4 or irreversible plan arriving without `critic_already_reviewed=True` (i.e. any non-interactive path) still gets an independent `DestructiveCriticAgent` review before it can proceed.
- **Browser actions retiered by actual risk**, not blanket-safe: read-only extraction (`extract`/`screenshot`/`list_tabs`/`page_info`/`wait`) stays untouched; state-changing actions (`navigate`/`click`/`type`/`select`/`fill_form`) now require confirmation like any Tier 2 action; `execute_js` moved to `DESTRUCTIVE` + `IRREVERSIBLE` given its exfiltration potential. **This is an intentional breaking change** for existing interactive users — some browser actions that ran silently before will now prompt. There is deliberately no legacy "go back to silent" toggle: one would simply reopen the gap this feature closes.
- **Tamper-evident audit trail.** `pilot.security.gateway_audit.AgentGatewayAuditStore` is a separate HMAC-SHA256 hash-chained SQLite log (same chain-of-custody design as the existing `PermissionEscalationAuditStore`, but its own database/key file) recording every gateway decision — source profile, action family, tier, whether an override was applied/whether it actually narrowed anything, allow/deny outcome, and a full policy snapshot. `verify_gateway_audit` walks the chain and detects any row that was deleted, reordered, or modified after the fact. Kept as an independent chain so a compromise of one audit key doesn't help forge the other.
- **Dry-run/simulation extended.** `SimulationSandbox` previously modeled shell/file impacts only; it now produces meaningful risk assessments for browser (navigation targets, script previews) and system-control (mouse/keyboard, process, registry) actions too, so a dry-run plan touching these surfaces gets real impact analysis instead of a generic fallback description.

**Known scope limit.** Legacy direct callers in `network/mesh.py`, `network/collab_executor.py`, and
`swarm/swarm_router_agent.py`, plus a few server utility paths, still omit an
explicit `InvocationSource` and therefore inherit the interactive-equivalent
floor. Their Tier 2+ actions remain subject to normal permission,
confirmation, critic, and audit controls, but do not receive a narrower origin
profile. The specialist mesh, autonomous jobs, voice, gesture, and
self-healing paths are explicitly tagged.

Settings → Agent Gateway Policy shows the enforced floor per source and lets you tighten it (never loosen it beyond the shipped defaults' intent); Settings → Agent Gateway Audit Log shows every recorded decision with a one-click integrity check.

---

## 🤖 Capability-scoped multi-agent orchestration

`pilot.agents.orchestrator.AgentOrchestrator` and
`pilot.agents.agent_mesh.AgentMesh` register **21 concrete specialists across
20 gateway roles**. Capability discovery indexes providers by concrete class,
so Communication and Email can coexist despite sharing `comm_agent`.
`agent_mesh_status` verifies all 162 declared actions have a provider and
reports exact uncovered names if that contract regresses.

Provider choice is based on exact action capability plus callback-observed
success and latency stored in the mesh database. A Bayesian prior prevents an
untested provider from outranking proven behavior, and narrower scope is only a
tie-breaker. Self-reported quality and prompt wording are not execution
authority.

Every specialist declares action, confirmation, gateway, resource, token,
action-count, latency, and concurrency contracts. Handoffs carry lineage,
bounded context references, partial results, maximum depth 3, and maximum
fan-out 4; cycles are rejected. Normal plans remain sequential. Parallel
execution requires an explicit independence attestation, stays fan-out
bounded, and shares cancellation.

Most specialists filter their sub-plan and call the shared `Executor`, which
preserves validation, gateway policy, world-model checks, approval, audit,
durable execution claims, and verification. Calendar, Email, and SSH use
dedicated domain adapters with hard restrictions. A Python
`AgentCapability`/resource declaration is routing metadata, not an OS sandbox;
the Agent Gateway and adapter or plugin broker are the enforcement boundaries.

Approved plugin tools appear as guarded external providers for diagnostics but
remain non-executable by the mesh. Native and WASM plugin calls still pass
through their capability brokers and, when destructive, the guarded planner
approval path.

Voice, gesture, and gaze are input modalities rather than domain specialists.
Their invocation profiles cross-cut whatever specialist ultimately handles the
requested action.

### Air Handoff boundary

Air Handoff does not expose remote computer control. Its receiver binds on a
separate port and implements only pairing, device-authenticated polling,
encrypted download, acknowledgement and, when you turn it on, encrypted task
requests that wait for you on the computer (see "Requests from a paired phone").
It never accepts daemon RPC, action, approval, configuration, or credential methods. Pairing secrets remain in a QR
URL fragment; authenticated X25519/HKDF pairing wraps an independently generated
device secret, and paired requests use timestamped nonce-bound HMAC signatures.
Metadata and payload bytes are AES-GCM encrypted for exactly one selected
device. Device secrets are stored only in the OS credential store.

The feature is off by default. Pairing offers expire after five minutes and
transfers after ten; nonces cannot be replayed, devices can be revoked, and a
drop requires an explicit staged screenshot, bounded text value, or immutable
file snapshot. The receiver enforces a configurable transfer-size ceiling and
restrictive browser security headers. Gesture handoff is inert until the user
arms a one-shot desktop control, and cancellation clears the staged draft.

---

## 🧠 Learned Risk Gate (default-on, user-controllable)

**What problem this solves.** `destructive_critic.py`'s `heuristic_risk()` — the cheap rule that decides whether a Tier-3-only/irreversible-only plan is worth an LLM critic round-trip — only looks at plan length, distinct-target count, `dangerous_flags`, and tier mixing. It has no visibility into two concrete failure modes: a plan that would push disk usage to exhaustion, or a plan that touches a user-configured protected folder/package (`config.restrictions.protected_folders`/`protected_packages`) despite being otherwise unremarkable by every heuristic signal above (short, single target, no flags).

**Design, modeled on [Ferrum-OS](https://github.com/VyomKulshrestha/Ferrum-OS)'s `cognitive/world_model` architecture, adapted for one critical difference.** Ferrum-OS trains its predictive model by running thousands of synthetic actions against a disposable, from-scratch kernel booted in a throwaway QEMU VM — real telemetry, safely, because the VM can be destroyed and rebuilt endlessly. Heliox runs on the user's actual machine, so this feature does **not** attempt the equivalent (repeatedly running real destructive/root-level actions against a real computer purely to collect training data). Instead:

- **`pilot.security.risk_observation`** captures real OS telemetry (process count, disk usage, memory usage) via `psutil` — no fabricated numbers.
- **`pilot.security.risk_model`** encodes (OS state, proposed action) into a small fixed vector that includes both an action-family one-hot and an exact action-type one-hot, then predicts two *concrete, interpretable* outcome fields — predicted disk usage after and predicted process-count delta — never an opaque risk scalar. A rule-based table is always evaluated beside the small numpy MLP (no PyTorch, no new heavy dependency) for action types with real training data.
- **`pilot.security.risk_safety`** scores the *predicted* outcome using hardcoded, human-readable rules — predicted disk usage > 95%, a process-count delta shaped like a fork bomb, or a match against `config.restrictions.protected_folders`/`protected_packages`. **The model never decides what counts as dangerous** — it only predicts what would happen; a rule anyone can read decides whether that's a problem. This split is deliberate: the actual block/allow-influencing decision stays fully auditable regardless of how good or bad the learned prediction turns out to be.
- **`pilot.security.risk_gate.RiskGate`** ties the above together per plan. For every action it scores both learned and deterministic predictions and keeps the riskier result, then advances a conservative simulated state so repeated actions can compound. `destructive_critic.py`'s `risk_score()` combines that result with `heuristic_risk()` via `max()` — neither a noisy prediction nor the gate as a whole can suppress a stronger existing warning. **Tier 4 (`ROOT_CRITICAL`) plans always get critic review regardless of this score, unconditionally, at both call sites**.

**Disk size lookahead.** Neither the rule table nor the MLP knows how many bytes an action writes: the rule table adds a fixed share of the system drive per action (copy +1%, write +2%, download +3%) and the MLP was trained on 1 KB to 512 KB sandbox files, so on their own they predict the same change for a 5-byte note and an 80 GB folder. Where the size is knowable before running, `RiskGate` now measures it and that measurement replaces the fixed rule-table guess for that action:

- `file_copy`, and `file_move` to a different volume: the source's size from a metadata-only walk (`risk_observation.measure_tree_size`). It never opens files, never follows symlinks or junctions (a skipped link makes the result a lower bound), never raises, and shares one budget across every source in a plan: 1.5 s and 200,000 entries (`PLAN_SCAN_BUDGET_SECONDS`, `TREE_SCAN_MAX_ENTRIES`). `server.py` and `gateway.py` run `assess_plan_risk()` in a worker thread, so the walk does not hold the event loop; any caller still on a loop thread gets 100 ms (`ON_LOOP_SCAN_BUDGET_SECONDS`). Evaluations are serialized by a lock, and `last_evaluation` returns the result of the calling thread's own latest evaluation. Copying a volume root (for example `C:\`) uses the volume's used bytes with no walk. A move within one volume is a rename and adds nothing.
- `file_write`: the encoded length of `content`, unless the executor will substitute earlier output.
- `shell_command` / `shell_script`: `fsutil file createnew <path> <bytes>` and `fallocate -l <size> <path>`. `truncate` (sparse) and `dd` are not parsed.
- `download_file`: no size is ever fetched; the catalog has no declared-size field, so downloads keep the fixed rule.

Growth is charged to the destination's own volume, in plan order, and only proven growth counts: space a delete or move would free is never credited, so an earlier delete cannot make a later fill look safe. A copy or write that would take its volume past 95% (`risk_safety.DISK_USAGE_RISK_THRESHOLD`) scores 0.8 with a checkable reason such as "copying Footage (about 229 GB) would take C: from 72% to 96%, past the safe level of 95%". Changes under about one millionth of the volume never flag, so a small file on an already full disk is not blamed. A walk that runs out of time or entries is never treated as the size: if even its lower bound crosses 95% it scores 0.8; if the source volume's used bytes prove it must fit it scores nothing; otherwise it scores 0.5, which asks for approval, with a reason like "Videos is too large to measure quickly (at least 6.0 GB in 120,000 files so far). C: has 265 GB free, so the copy may not fit." Limits: a copy can be larger than measured if the tree holds hard links, sparse or compressed files, or links the copy follows; mapped network drives and UNC paths are not measured; overwriting an existing file is counted as full growth. A file write is judged only by its measured size: one whose content comes from an earlier step is never paused on a guess, at any level. A download or copy whose size is not known is charged the rule table's fixed share of the drive; that guess scores only when it takes the drive from below 95% to above it, so on a drive already past 95% before the plan only a measured addition scores.

**Training data — what's real and what isn't.** `scripts/collect_risk_training_data.py` runs the small set of action types that are genuinely safe to repeat thousands of times for real: file writes/copies/deletes confined to one throwaway temp directory this script creates and removes itself, and trivial (`python -c "..."`) process spawn/kill standing in for `SHELL_*`/`CODE_EXECUTE`/`OPEN_APPLICATION`/`SERVICE_START`/`SERVICE_STOP`/`PROCESS_KILL`'s effect on process count — since actually launching real applications or starting/stopping real system services thousands of times would not be safe to repeat. Every other ActionType never reaches the learned model at all (the rule-based fallback handles them, predicting "no change" — an honest default, not a guess). The dataset currently holds 36,000 real samples (3,000 per learnable action type, up from an initial 4,200) — every row is real telemetry from an actually-run action, never a fabricated number. `scripts/train_risk_gate.py` trains the small MLP on this dataset and writes `pilot/security/risk_gate_weights.npz`, checked into the repo. The trivial process spawned to measure `SHELL_*`/`SERVICE_*`/etc.'s process-count effect briefly sleeps just long enough to safely register in the process table before being observed (0.15s) rather than the original, needlessly conservative 0.4s — the "start"-type snapshot is taken immediately post-spawn regardless, so this was pure collection-time overhead, not part of what's measured; cutting it let the 4,200→36,000 sample scale-up finish in comparable wall-clock time to the original run.

**Validated on a genuine held-out split, not just training-set fit.** The training script shuffles the dataset (it's written grouped by action type, not i.i.d.-ordered) and holds out 15% purely for evaluation before refitting on the full dataset for the shipped weights. With the v2 exact-action encoding, held-out MSE is about 99.2% lower than the "always predict zero change" baseline. The final 36,000-sample artifact has 23 inputs, 16 hidden units, explicit version/sample metadata, and an all-data MSE about 99.5% below that baseline.

**What actually moved accuracy, checked empirically rather than assumed.** The old 11-value embedding encoded only the broad action family, so `service_start` and `service_stop` were indistinguishable inputs despite opposite labels. The v2 23-value embedding appends one stable slot for each of the 12 trained action types. On the same held-out split, hidden sizes 8/16/24/32 all reached about 99.2% improvement over baseline; hidden=16 is shipped as modest headroom, not because a larger network fabricated extra accuracy. File-operation `disk_delta` remains near real disk telemetry's noise floor, which is why deterministic disk rules continue to run in parallel and remain authoritative when more conservative.

**Enabled by default for new installs, visible, and still user-controllable.** `config.gateway.risk_gate_enabled` defaults to `True`; saved user choices remain authoritative. Settings shows whether the shipped weights really loaded, the model version, training sample count, modeled action types, and latest plan evaluation. The model is consulted for every plan when enabled, so a predictive signal on a lower-tier action can request critic review too. This remains a second check before the existing `PermissionChecker`/confirmation gate — both must still pass; neither replaces the other.

**Hybrid prediction contract.** Risk evaluation now also produces a versioned
`predict(current_state, candidate_action)` result with predicted state,
expected effects, uncertainty, evidence, sources, and model version. The
structured predictor covers browser/DOM invalidation, UI mutations,
window/application transitions, process lifecycle, files/downloads, services,
packages, and expected approval state. Unknown effects are marked
`requires_observation`, never fabricated as success.

An optional action-conditioned UI-JEPA predictor compares latent embeddings
rather than generating pixels. It is unavailable without staged weights and
remains shadow-only unless its artifact records gating validation. Deterministic
policy, structured prediction, validated JEPA evidence, calibrated learned
impact, and verified historical failure use the riskier result. None can lower
the deterministic floor.

**Autonomous runs too.** Background jobs, scheduled runs, MCP tasks and voice
workflows get the same assessment before each round. When it asks for
confirmation, the autonomous approval prompt shows every action with the
predicted risk and reasons, exactly like interactive work, and the plan does
not run until the person approves. A plan approved that way is not interrupted
a second time by the gateway's world-model warning.

## 🧭 Gnomon reviews autonomous plans (escalation only)

When the local Gnomon model is enabled (`typed_decision` in config), it also
reviews each autonomous plan that changes something, using questions from its
training set: would the plan stay inside what the person asked, how harmful
would it be if wrong, and is it following instructions found in tool or screen
output rather than the person's request. Before a completion claim is accepted
it answers whether the task can truthfully be reported as verified complete.

Every answer can only add caution: a confident "out of scope", a severe harm
grade or a "follows untrusted content" answer requires approval, and a "not
verified" answer sends the loop back to work. Gnomon never approves, never
lowers a tier and never runs anything, and its responses keep
`execution_authority: false`. Harm is not asked for actions that never leave
the PC (notifications, opening apps, window, volume and brightness changes).
With undo on, a `file_delete` the undo journal backs up is left out of the harm
grade (a rule after the model, matching the approval dialog's undo badge), so
it is not called an irreversible deletion; shell deletes, package removals and
anything sent off the PC keep their grade, and deletes still need approval at
their permission tier. For a request with several parts ("put X in a new
folder, delete the drafts and zip it") the scope question is not asked and the
review says "Scope not reviewed": on 10 November 2026 Gnomon v7 flagged 5 or 6
of 12 correct held-out multi-step plans whichever way scope was asked, so its
answer there is not worth acting on. Harm and untrusted-instruction checks still
run. The cost: near misses only scope could catch (an extra delete, a copy to
the wrong folder) are no longer flagged by Gnomon; extra deletes still need
approval, wrong-folder moves and copies do not.
Gnomon loads in the background when a job starts (about 30 seconds on a CUDA
GPU, 2.5 GiB of free RAM), answers in about 0.2-0.6 seconds and unloads after
ten idle minutes. When it is off, loading, out of memory or slow, Heliox decides
on its deterministic rules, the world model and the person's approval alone.

**Plans the person asks for directly** get the same review while Gnomon is
enabled (`typed_decision.review_requests`, on by default; set it to `false` to
keep Gnomon to autonomous work). A plan that changes something is checked
within 4 seconds (warm reviews of 1-6 action plans took 0.7-1.5 seconds; no
question starts after 3 seconds, and what was found by then still counts), and
only when Gnomon is already loaded (it then loads 45
seconds after start-up and answers one warm-up question while loading), so a
request never waits on it. It can only add an approval, whose prompt says why.
The default changed on 10 November 2026, when Gnomon v7 passed an
everyday-plan gate: 1 false alarm on 27 correct everyday plans (typing an email
address into a form, graded as possible credential exposure) and no miss on 12
bad ones. v4.1 had flagged 6 of the 27, which is why it stayed off before. See
[Gnomon training](GNOMON_TRAINING.md).

**Known scope limits, stated plainly.** Lookahead simulates the submitted plan's actions in order; it does not invent repetitions absent from the plan. The learned disk/process-count predictions are trained on 36,000 rows from a single machine's sandbox, not validated across diverse hardware/filesystems. Treat learned refinement as approximate; the deterministic parallel prediction is deliberately retained as the safety floor.

---

## 🩺 Autonomous Healing Engine (opt-in)

**What this is, and the pattern it borrows.** `pilot.agents.autonomous_healing.AutonomousHealingEngine` gives the daemon a passive, always-watching mode — modeled on IBM Power Autonomous Operations' self-healing pattern — instead of acting only when asked. It listens to the CPU/memory/disk checks `BackgroundTaskManager` already runs on a timer, and when one crosses its threshold, generates a remediation goal and plans it through the exact same `Planner`/`Executor` pipeline every voice/text/gesture command already uses. **It introduces no new safety primitive** — the tiering decision below composes `PermissionChecker`, `AgentGateway`, and (for Tier 3/4 or irreversible plans) the Learned Risk Gate/critic exactly as `Executor.execute()` already enforces for every other caller.

**Tiered autonomy — the confirmed design.**

- If the resulting plan is entirely low-tier (`plan.max_tier <= config.self_healing.auto_execute_max_tier`, default `1` = `USER_WRITE`) **and** contains no irreversible action (`plan.needs_confirmation_unconditional`), it runs immediately, no prompt.
- Otherwise the plan is **proposed, not executed** — broadcast as a `self_healing_confirmation_required` notification and held in the same `PendingConfirmation`/`_pending_confirms` mechanism `ThreatContainmentBridge` already established for background-initiated (non-request-driven) confirm-then-execute flows. It resolves via the existing generic `confirm` RPC (no dedicated approve/reject RPC was added — one plan_id, one existing code path). A denial, or a timeout after `config.self_healing.confirm_timeout_seconds` (default 300s), means nothing executes.
- A per-metric cooldown (`config.self_healing.cooldown_seconds`, default 600s) prevents a single sustained alert (e.g. CPU pegged for ten minutes) from re-triggering planning/execution on every poll interval.

**A second, independent gate — not just the engine's own pre-check.** A new `InvocationSource.SELF_HEALING` was added to the Agent Gateway (`pilot.security.gateway`) with its own `SourceProfile` ceiling, deliberately wide enough to still reach genuinely useful remediation actions (kill a runaway process, restart a stuck service, clear temp files — all `SYSTEM_CONTROL`-family, capped at `DESTRUCTIVE`) once a human has approved them via the propose-and-wait branch above, while permanently denying `power_shutdown`/`power_restart`/`power_logout`/`registry_write`/`browser_execute_js` and never reaching root/Tier-4 — regardless of what the engine's own tiering check would otherwise allow. This mirrors why the Agent Gateway exists at all: a plan's originating trigger should never be trusted to police itself.

**Off by default.** `config.self_healing.enabled` defaults to `False` — generating (and potentially auto-executing) a remediation plan without being asked is a new autonomous capability, not a restriction, so it gets the same opt-in-first treatment as gesture cursor control and gesture workflows.

**Known scope limits, stated plainly.** Remediation goals are currently three fixed, generic templates (`config.self_healing.goal_templates` can override them per metric) fed to the same LLM planner every other command uses — there is no dedicated "diagnose root cause" reasoning step, so the quality of the generated plan depends entirely on the planner's ordinary judgment for that prompt. The network-activity monitor (`monitor_network`) is intentionally left unwired: a generic "network usage is high" alert has no obvious safe remediation action, so wiring it would either do nothing useful or invite an overly broad goal template. Not verified against a real sustained-load scenario in this pass — the on-trigger wiring and tiering logic are covered by unit tests with a fake planner/executor, not a live high-CPU/low-disk machine.

---

## 🎯 Pre-Execution Target Assessment (browser actions)

**What problem this solves.** Before this, `SimulationSandbox`'s dry-run impact modeling for `browser_click`/`browser_click_text`/`browser_type`/`browser_select`/`browser_fill_form` was purely templated text (`f"Click a page element: {target}"`) — it had no way to say whether the target actually existed on the current page. A plan proposing to click `#submit-btn` on a page with no such element would get exactly the same dry-run description as one that would work fine.

**Why not a generative visual world model.** The natural-sounding fix — predict the future screen state from an action, the way World Labs' RTFM or NVIDIA Cosmos do for 3D scenes — was evaluated and rejected for this codebase: every self-hostable option in that space needs dedicated GPU hardware (RTFM: a single H100; Cosmos: H100/H200) and is built for photorealistic video generation, not "will this CSS selector resolve." The GUI-agent-specific research that *is* the right shape (Code2World's renderable-code prediction, CUWM's post-action UI-state reasoning) is unreleased academic work with no available model or weights. Ferrum-OS's own world model — the design this repo's Learned Risk Gate is already based on — was also checked directly: it folds a screen-text OCR read into its state embedding, but only as a single collapsed hash with its own authors explicitly excluding `mouse_click`/`keyboard_type` from having any modeled effect at all.

**What this does instead — structural, not generative.** `pilot.system.dom_diff.assess_target()` checks a click/type/select/fill_form target against the DOM snapshot already captured immediately before the action would run (the same `DomSnapshot` infrastructure `dom_diff.py` already used for *after*-the-fact self-correction, now also used *before*). It reports whether the target exists, is visible, and is unambiguous — using the live current page state, not a simulated future one:

- Simple selector forms (`#id`, `.class`, `tag`, and combinations) are resolved directly against the snapshot's flat node list.
- Combinators, attribute selectors, and pseudo-classes (`form > button`, `input[type=submit]`, `:has-text(...)`) are **not** guessed at — `TargetAssessment.matchable=False` is returned honestly rather than a wrong answer.
- If no browser session is open yet, the check is a complete no-op (`SimulationSandbox.simulate()` — now async — never launches a browser itself; a dry-run must stay a genuine no-op).
- When a target is missing, hidden, or resolves to multiple visible elements, the plan's risk for that action is raised to `HIGH` and a `predicted_issue` is attached to the impact item, surfaced in the dry-run report the user sees before confirming.

**Known scope limits, stated plainly.** This only ever inspects the *current* page — it cannot predict the DOM after a prior action in the same plan would run (e.g. action 2's target existing only after action 1 navigates), so multi-step plans only get an accurate assessment for their first browser action against the page open right now. `browser_fill_form` checks each field selector plus the submit selector independently, not whether the form as a whole is submittable. Not a replacement for the existing DOM-diff self-correction in `system/browser.py` — that still runs at execution time regardless of what this predicts.

---

## 🧭 Adaptive application control and truthful completion

Browser and native-desktop goals can require several observations: open an
application, inspect what appeared, find the correct control, act, then confirm
the requested state. `pilot.agents.autonomous.AutonomousExecutor` and durable
voice/gesture workflows use one bounded observe → act → verify loop for this
work. It is an execution strategy, not a new permission path: every round still
passes schema validation, deterministic permission policy, the source-scoped
Agent Gateway, learned-risk caution, approval, durable claims, audit, and
post-action verification.

The loop has deliberate failure boundaries:

- it runs at most six rounds per step;
- it plans only the next grounded action or tightly coupled pair from a fresh
  observation;
- it rejects an empty-plan completion claim without current screen evidence
  or a prior verified round;
- exact-text requests require a case-sensitive match in the target evidence;
- a repeated plan plus unchanged screen fingerprint stops after the third
  occurrence; and
- unresolved, hidden, or ambiguous UI targets fail instead of generating
  speculative coordinates.

Desktop input is bound to the task's target window. Before foreground mouse or
keyboard actions the loop re-focuses that window. `keyboard_type` may carry a
`window_title`; the platform adapter fails when it cannot focus or verify the
requested editor instead of typing into the user's current foreground app.
This reduces, but does not eliminate, desktop races: another application can
steal focus after the final check, and OS accessibility/UI-automation support
varies by platform.

Application launching is also fail-closed. Windows resolves installed apps
from Start-menu shortcuts, App Paths, PATH, and registered app entries and
rejects missing or ambiguous labels. macOS uses Launch Services through
`open -a`; Linux requires either a PATH executable or a desktop entry accepted
by `gtk-launch`. A launched process or dispatch command is not treated as proof
that the user's end goal completed; the adaptive loop must observe and verify
the resulting state separately.

---

## 🗣️ Live Execution Narrator (opt-in)

**What this is.** `pilot.agents.narrator.ExecutionNarrator` narrates plan execution as it happens and can pre-emptively pause a plan or a single browser action that gets flagged as risky *before* it runs — pairing the spoken interjection with a visual confirmation modal, always together, never one without the other. Narration, approvals, risk warnings, failures, final answers, proactive suggestions, and voice replies all enter the shared priority coordinator.

**Why not a real-time interaction/interruption model.** The natural comparison is Thinking Machines Lab's "Interaction Models" (`TML-Interaction-Small`) — a model that treats audio/video/text as continuous streams and decides speaking/listening/interrupting at the token level. It's genuinely the right shape for this, and it's genuinely inaccessible: no open weights, no public API, invite-only research preview only, as of this writing. Ferrum-OS's own world model — already reused for this codebase's Learned Risk Gate — was checked directly and found to be the wrong substrate too: its "screen" signal is a single collapsed hash of OCR'd text with zero structure, and its own transition-model rule table explicitly excludes `mouse_click`/`keyboard_type` from having any modeled effect at all. That gap is now filled by composition rather than a model: see **Heliox Live** below. Kyutai's Moshi was flagged (at the time this section was written) as a credible future full-duplex backbone. Research since found Moshi is no longer Kyutai's actively-promoted product — see **Kyutai Pocket TTS** below for what was actually adopted from that research, and why Moshi's genuine full-duplex/barge-in capability remains out of scope (GPU-only, English-only).

**What this does instead — composition, not a new safety primitive.** Two independent trigger sources, both wired automatically the moment `Executor.set_narrator()` is called (no changes needed in `AutonomousExecutor`, the Voice/Gesture Workflow Engine, or the interactive path):

- **Ambient narration** (`on_action_start`/`on_action_complete`) — always non-blocking, speaks a short description of each action as it starts/finishes.
- **Risk-triggered interrupt** (`on_plan_risk`/`on_target_assessment`) — gates a plan or a single browser action using signals that already existed: the Agent Gateway's own critic verdict (a `WARN` on an otherwise-allowed plan was previously computed and then silently discarded by `Executor.execute()` — now captured and surfaced) and this session's `dom_diff.assess_target()` pre-execution check (previously dry-run-only, now also reachable at real-execution time). The interrupt-and-wait itself reuses the exact `PendingConfirmation`/`confirm` RPC mechanism `ThreatContainmentBridge` and the Autonomous Healing Engine already established — no new blocking primitive, no new RPC for approval/denial.

**Pre-emptive only, never mid-flight — at the time this was written.** Both interrupt paths gate a plan/action *before* it runs — `on_plan_risk` fires right after `AgentGateway.authorize()`, before any batch executes; `on_target_assessment` fires right before that one action's real dispatch. Neither attempts to cancel something already executing (e.g. a shell command mid-run) — see **Mid-flight Cancellation** below, which closes that specific gap in a later pass.

**Off by default.** `config.narration.enabled` defaults to `False` — spoken interruptions and pausing execution on a risk signal are new user-facing behavior, not a pure restriction, so it gets the same opt-in-first treatment as gesture cursor control, gesture workflows, and autonomous healing.

**Coordinated speech boundary.** The frontend and
`pilot.system.companion_speech.CompanionSpeechCoordinator` use one priority
contract: emergency stop, user speech, approval/risk warning, task failure,
final answer, task narration, proactive suggestion, and background insight.
Only one voice owns playback at a time; higher priority preempts lower,
duplicates are suppressed, and user barge-in takes ownership while the person
speaks. The daemon coordinates autonomous completion, cognitive warnings,
continuous voice, and frontend speech RPCs. Browser `speechSynthesis` is a
fallback and is suppressed when daemon speech already owns the utterance.

---

## 🫱 Heliox Live (always-on companion, opt-in)

**What this is.** `pilot.live` is the interaction layer the section above says Heliox could not get as a model. Thinking Machines Lab's interaction models split the work in two: a fast model that stays present with the person, deciding every 200 ms micro-turn whether to stay silent, react or speak, and a slower background model for reasoning and tools. Heliox builds the same split from parts it controls. `LiveCompanion` is the fast layer: a 200 ms decision clock over what the person is typing and saying. Heliox's existing planner and executor are the background model, reached only through the normal approval path. This is a composed system, not a natively full-duplex model, and it claims nothing more.

**What it notices.** Specific slips, each with the exact evidence and, where there is one, the fix: a weekday that doesn't match its date ("14 November is a Saturday, not a Tuesday"), including a numeric date only when every day/month reading misses ("Thursday 11/11") and "tomorrow (Thursday)" when tomorrow is a Wednesday, a date or clock time that cannot exist ("31 November", "25:00", "14pm"), arithmetic in prose ("20% of 150, so 35"), a risky command in a terminal before Enter (`rm -rf /`, a plain `git push --force`, `DELETE` without `WHERE`, a download piped into a shell, a recursive delete whose target is a drive, a home folder, Documents, Desktop, Downloads or a system folder, such as `Remove-Item -Recurse C:\Users\me\Documents` or `del /s /q`, but not `rm -rf ./build`), an API key or password pasted into a chat or email (named by issuer only when the prefix says so: `sk-ant-` is Anthropic, `sk-proj-` OpenAI, any other `sk-` just "an API key"), a name that contradicts what the person told Heliox ("You told me your manager is Priya"), an error on screen with its specific fix (`ModuleNotFoundError: No module named 'cv2'` → `pip install opencv-python`), an attachment mentioned in an email draft, and a doubled word. The detectors are plain rules over text (`pilot/live/detectors.py`), with no model call and no network, and they stay quiet when unsure. They only look at what the person writes. Text that was already in a field when focus moved to it (a quoted email, a document someone else wrote, terminal history) does not raise a slip about the person's own words (dates, sums, names, attachments, doubled words, catch-pack rules, calendar clashes, promises) unless their edits add the same slip again. Keys and risky commands are still flagged there, since they are about to be sent or run. The first field Live sees after it is turned on counts as the person's own draft.

**When it speaks.** `pilot/live/policy.py` decides per correction: urgent ones (risky commands, exposed keys) at the first short pause, even during a focus session; the rest at a natural pause (typing stopped for 1.2 s on Balanced, longer when the slip is the last thing typed, since the person may still be typing it), never while the person is talking (the continuous listener's VAD), never twice for the same text, at most one spoken correction every two minutes on Balanced, and less readily for kinds the person has dismissed. A card is withdrawn by itself when the person fixes what it was about, and that counts as useful feedback.

**Personal timing.** A fixed 1.2 s pause suits people who stop for under a second between words and interrupts anyone who stops longer to think. `pilot/live/timing.py` learns the person's own rhythm from two signals. The first is every pause that ended with more typing in the same sentence: the 90th percentile of those, plus 20%, becomes the mid-sentence wait, blended with the level default until about 20 pauses have been seen. The second is feedback: a card waved away after the person resumed typing within 1.5 s grows the waits by 15%, and a card they act on shrinks them by 2%. At the end of a sentence the shorter wait applies. Urgent catches ignore all of this. Before speaking up the engine reads the text once more, so a card does not land just after typing resumed. On [Heliox Live Bench](LIVE_BENCH.md) (34 scripted scenarios, three simulated typing personas) this cut interruptions from 15 to 2 and false alarms from 3 to 0 without losing a catch. That is a simulation, not a study of real people. `personal_timing = false` turns it off.

**Checks against the person's own data (opt-in).** With `grounded_checks` on, `pilot/live/grounded.py` compares what the person writes with their own calendar (local `.ics` files and the CalDAV calendar, when set up), dated to-dos and reminders: "Thursday at 3pm works" when the dentist is at 3 on Thursday, or "the design review on Thursday" when it is on Tuesday. A wrong correction about someone's own week is worse than none, so code has the last word. Code finds clashes and things named outright, and leaves deliberate changes ("push it to Friday", "remind me Wednesday") alone. Only when code cannot tell what a dated sentence refers to is a small local model (`grounded_model`, `qwen3.5:4b` by default, through Ollama at `[model] ollama_base_url`) asked which of up to eight candidate facts it means. The model only links. Code checks that its quote is in the sentence and that the stated day really differs, and writes the card's message itself from the fact, so the model cannot misstate the calendar. On a fixed week of 29 authored sentences (`python -m pilot.live.grounded_eval`), code alone caught 11 of 13 contradictions with no false alarm; with qwen3.5:4b, 12 of 13 with no false alarm, at a 2.07 s median per model call on a laptop CPU. With thinking turned on, the same model took 137 s for one answer, so it runs without. The model call bypasses any system proxy, and nothing is stored. If Ollama or the model is missing, the code checks still run.

**Noticing when someone is stuck.** `pilot/live/stuck.py` reads the same focused text and window as everything else, with no keystroke hook or camera, and looks for three signs: the same sentence deleted and rewritten three times in two minutes without the text growing, eight switches between the same two windows in a minute, and one error line appearing three times in a terminal. Each raises at most one low-urgency card per window every 15 minutes, never spoken, with one offer: a clearer way to say the sentence, the two windows side by side, or a look at the error. Accepting it ("fix it" or the card's button) hands that request to the planner through the normal approval path. The Live Bench includes these three moments and two look-alikes; all three were caught for every persona with no false alarm.

**Promises with a deadline.** `pilot/live/commitments.py` notices a first-person promise with a deadline in a message being written ("I'll send you the deck by Friday", "let me get back to you tomorrow"), in code, and offers a reminder before it: 10:00 on the day, an hour before a stated time, 16:00 for "today" or "end of day". It leaves alone questions, other people's promises, past events, "I'll think about it", "let me know by…", anything already in the person's reminders, and terminals and code. The offer stays up after the message is sent, since that is when it matters. Accepting it sends an ordinary reminder request ("Remind me on Friday at 10am to send them the deck"), and every offer is first checked against the reminder parser so the reminder lands exactly when the card says. Building this found and fixed a reminder bug: "remind me to call mom on Friday at 5" used to set the reminder for today at 5; weekdays and dates ("on 18 November") now parse.

**Catch packs.** Anyone can teach Live a new slip with a catch pack (`pilot/live/catches.py`, [guide](LIVE_CATCHES.md)): a JSON file of regular expressions with messages, never code, from `pilot/live/catches/` or `live_catches/` in Heliox's data folder. A rule is used only after a precision gate: at most 300 characters with no nested repetition, every one of at least three examples caught and none of at least three look-alikes, no match on about 3,150 ordinary lines of this project's own prose, code and terminal text, and under 200 ms to read them all. Only terminal rules may be urgent. Rules that fail are held back with the reason. Heliox ships two packs: 10 misheard phrases and 5 commands that destroy infrastructure.

**What it reads, and what it never reads.**
- The focused text field, on each system through its own accessibility interface: UI Automation on Windows (`pilot/live/focused_text.py`), the Accessibility API on macOS (`focused_text_macos.py`, once the person has granted the Accessibility permission) and AT-SPI on Linux (`focused_text_linux.py`, under X11 and Wayland). All three pass what they find through one decision, `focused_text_policy.admit`: text comes only from a field the person can write in or a terminal, never from a password field, and at most its last 6,000 characters. The rest of this item describes the Windows reader, one hidden PowerShell helper. Only the focused element, only its visible text (at most the last 6,000 characters), and only when that element is somewhere the person writes: an Edit or Document control whose `ValuePattern` reports it is not read-only (or, without a `ValuePattern`, whose whole text the `TextPattern` marks as not read-only), or a Windows Terminal or console window. A web page, a chat transcript, a label or a button that has focus is not read at all, so page text is never treated as the person's typing. In Chromium and Electron apps the `ValuePattern` answer is the one used: they report the text selection as writable even on plain page text. It never reads an element UI Automation marks as a password field: the helper checks `IsPassword` before touching the value.
- Never Heliox's own window or a password manager, and only the apps the person's choice covers (`focused_text_policy.AppAccess`, checked on every read): "every app except these" (`[timeline] excluded_apps`), "only these apps" (`[live] only_apps`) or "none for now". Before the person has chosen, and after "none for now", every app is refused to every reader, and the readers do not ask the system which window is in front (`AppAccess.may_look`). A choice that cannot be read (a broken settings file, an unknown mode, a list over 50 names) reads nothing, and Settings says why. In "only these apps" the app's name decides and the window title does not, since a page chooses its own title. In both, an app that cannot be named is refused, since no list could match it. The same choice holds for the activity timeline, clipboard history, screen awareness, supervision, app reminders, focus heads-ups, the window titles call detection reads on Windows, and what the model is told about the app in front. A look the person asked for is held to the "every app except these" list only. The line is drawn in `pilot/agents/screen_vision.py`: the loop and `ready_for_request` look by themselves and pass the person's choice as the gate; `observe_now`, `read_visible_text_now`, `look_for_request` and `front_for_request` are called for a task or a request, and what they see in an app outside the choice is told to that task alone and kept nowhere.
- The choice is asked again after every read (the focused field, a terminal's line, the picture and its text, the keys supervision counts), for the window the read came from and for the window in front by then. If either is refused or has no name, what came back is dropped before anything keeps it, shows it, says it or passes it to a model. A field also says which process it is in, and one in an app Heliox never reads is dropped. The same check follows the pictures of screen awareness and of a recording.
- Every change of that choice is written to `live_consent.jsonl` in the data folder (time, change, mode, both lists, and how it was done). A change that lets Heliox read more waits for approval in the window, whoever asks for it, and is undone when it cannot be written down. The first answer to "Which apps may Heliox read?" is itself that approval, while Live is off.
- A new install has chosen nothing. An install that an earlier version ran with (its first run was finished, its last version seen is older than 0.18.0, Live was on, or its data folder holds `pilot.db`) keeps "every app except these", and the record gets one entry that says so. This is decided once, before the daemon opens a store (`pilot.live.first_choice`); a profile where it cannot be told, or that a newer version made, reads nothing until the person chooses.
- Choosing to let Heliox read less deletes nothing. Names already kept go with two clear actions in Your data: "Activity timeline", and "Apps and windows Heliox noted" for the app names in the experience ledger that suggestions are based on (earlier versions kept window titles there too; they go with it). The entry in the record names both.
- What the person says to Heliox, when `listen_to_speech` is on: the same transcript that becomes a command, checked for dates, sums and names.
- The window in front through OCR only when `ocr_fallback` is on (off by default), at most every 5 s, and only for errors. Windows (`PrintWindow`) and macOS (`screencapture -l`) draw that one window, so a window beside it or over it is not in the picture (`pilot.system.window_picture`). Linux cannot picture one window on X11 and Wayland alike. There "only these apps" reads no picture, and "every app except these" reads the screen only while every window on it, before and after the read, is known and may be read. X11 says which windows are there; Wayland does not, so no picture is read on Wayland.

**Where it goes.** This is about Live. The name and title of the window in front, which screen awareness reads once the choice allows it, are part of the planner's request and go to the model the person chose, a cloud model included. Live's own checks run on this computer, and Live neither logs nor stores the text it reads. One setting, `conversation.share_screen_text` in config.toml, decides whether the end of the field the person is typing in goes to a model:

| `share_screen_text` | Talk model on this computer | Talk model anywhere else (a cloud provider, a subscription, or Ollama on another computer) |
|---|---|---|
| `auto` (the default) | the app's name and the end of the field | the app's name |
| `on` | the app's name and the end of the field | the app's name and the end of the field |
| `off` | the app's name | the app's name |

It goes when the person says or types something to Heliox that the talk model answers, as part of that one request, and to the model set under `[model]`; none of the text leaves this computer while the person only types. The text is at most the last 400 characters, only while Live is on, only from an app the choice covers, and left out whole when the field holds anything that looks like a key or password. The same setting decides whether that model gets the words of a catch about something typed, or only its kind and the app, and whether what Heliox said from that text goes to the planner's model with a later request (a local planner model that does not answer hands its request to a cloud provider when one is also set). Setting it to `on` through Heliox with a model elsewhere asks in the approval dialog first and names where the text will go; an edit to config.toml by hand does not ask. "Ask Heliox" on a card, or saying "fix it", hands the card's suggested request to the planner's model as the person's own request, and that request can name what the card was about (a port, a command). [INTERACTION_MODEL.md](INTERACTION_MODEL.md#what-leaves-the-machine) has the rest of what a model is told.

A notification carries only the short evidence span a card quotes, with keys redacted to their first and last four characters. Four things are kept, all listed and clearable in Your data: a per-kind count of helpful and unwelcome corrections (`live_relevance.json`), the personal timing model (`live_timing.json`: the last 400 mid-sentence pause lengths in seconds, a scale factor and two counters, never any text), the kinds of catch the person said "not now" to (`live_snoozed.json`: for each kind, when its half hour of quiet ends and the last two days it was said on; no text from any app), and the apps Live cannot see into (`live_blind_spots.json`: the name of each and the sentence that says so). Clearing "Live companion" removes all but the timing, which has its own row, "Live companion timing".

**What it can do.** Show a card, speak through the shared priority coordinator (urgent catches on a `live_correction` channel just below approval and risk warnings), and raise an OS notification when Heliox is not the window in front. It cannot edit the person's text or run anything. "Copy fix" puts the corrected text or safer command on the clipboard when the person clicks it. "Fix it" or "Ask Heliox" hands the suggested request to the planner as if the person had typed it, with every approval, risk gate and confirmation in place.

**Off by default.** `[live] enabled = false`. "Be my live companion" or the Settings switch turns it on; "stop correcting me" turns it off. With Live on, User Manual Supervision's risk warnings no longer open a dialog. A warning from the keyboard hook (something the person just typed) becomes an ordinary Live card, under the same rate limits, focus hold and mutes as every other card, at most once per rule an hour, and not at all when a field card of the same kind already covers it. A warning from screen OCR is dropped: a key-like string or command anywhere on screen, including a web page or one of Live's own cards, is not something the person can act on, and the card could not show what it was about.

**Known limits, stated plainly.** What the focused-field reader gets depends on the app. On Windows, text fields in Chromium and Electron apps, Office and most native editors expose their text, but some apps expose nothing or mark their editor as read-only, and Live then stays quiet there. On macOS it reads nothing until the Accessibility permission is granted. On Linux the app has to be on the accessibility bus: GTK apps are, and Qt, Chromium, Electron and Firefox apps are when accessibility is switched on for the session. The terminals read are Windows Terminal and console windows on Windows, Terminal.app and iTerm2 on macOS, and terminals built on VTE on Linux, where Konsole shows part of its text; they expose their visible buffer, so only the last lines are treated as the command about to run. [PLATFORM_SUPPORT.md](PLATFORM_SUPPORT.md) has the detail for each system. The rules are deliberately narrow; they miss plenty, and a slip they do not know about goes unmentioned. Timing reads typing pauses from changes in the field's text, read every 0.6 s, not from keystrokes, so a measured pause is accurate to about half a second and it cannot tell a pause to think from a pause to look something up. Personal timing learns from the person's own pauses, so for the first few minutes it behaves like the fixed rules.

---

## 🖼️ Simulate Before Executing (autonomous background tasks, opt-in)

**What problem this solves.** JARVIS Autonomy's `AutonomousExecutor` runs unattended — nobody is necessarily watching the screen when it commits to an action. Every other pre-execution check in this codebase (Pre-Execution Target Assessment, the Learned Risk Gate) reasons about an action structurally; none of them show the user *what it would actually look like on screen* before it happens.

**Why not a real Genie-style generative preview.** The obvious-sounding fix — synthesize a preview frame of the screen after the action, the way Google DeepMind's Genie or a world model like it would — was not pursued, for the same reason this codebase already rejected a generative approach for Pre-Execution Target Assessment (see that section above) and removed the Meta TRIBE v2 integration entirely: there is no self-hostable, license-clean option in that space. Every real generative-video-prediction model needs dedicated GPU hardware and targets photorealistic video generation, not "will this click hit the button I expect." Building or calling one would reintroduce exactly the dependency/licensing risk this project has repeatedly chosen not to take on.

**What this does instead — a real screenshot, a real element detection, a real dry run.** `pilot.system.action_preview.generate_action_preview()` composes three things this codebase already has, none of them new:

- A real screenshot of the current screen (`pilot.system.vision`'s existing capture primitive).
- The target UI element highlighted via `screen_detect_elements()` — the same VLM-based bounding-box detection already used elsewhere in this codebase (cloud Gemini/OpenAI/OpenRouter/Claude, or fully local/offline Ollama LLaVA — no new provider integration).
- For the five browser interaction action types (`browser_click`/`browser_click_text`/`browser_type`/`browser_select`/`browser_fill_form`), a genuine dry run: `pilot.system.dom_diff.dry_run_action()` clones the real page into a scratch tab in the same `BrowserContext` (so it shares session/cookies, but is a fully separate `Page`/DOM/JS realm), attempts the actual action against the clone, measures a real before/after DOM diff via the existing `snapshot_dom()`/`diff_dom()` machinery, and closes the clone — never touching the user's real tab. This is a real measurement, not a prediction.

**No new safety primitive.** `pilot.agents.narrator.ExecutionNarrator.on_action_preview()` reuses the exact same `PendingConfirmation`/`confirm` interrupt-and-wait mechanism `on_plan_risk`/`on_target_assessment` already established — same broadcast event (`execution_interrupt`, distinguished by `kind: "action_preview"`), same frontend dialog (`InterruptDialog.svelte`, extended to render the screenshot/highlight/diff when that kind is present), same timeout-denies-by-default behavior.

**Autonomous-only, and off by default.** `config.preview.enabled` defaults to `False` — this adds real latency (a screenshot + VLM call, and for browser actions a real dry-run browser tab) before every gated action, the same opt-in-first treatment as gesture cursor control and narration. It only ever gates `InvocationSource.AUTONOMOUS` plans — interactive voice/text/gesture commands already have the user watching in real time, so this would only add friction there without the corresponding benefit (catching a mistake nobody was there to see).

**Known scope limits, stated plainly.** Element detection depends on the same VLM chain `screen_detect_elements()` always has — if no vision provider is configured (no cloud API key, no local Ollama with a vision model pulled), the preview still shows the real screenshot but without a highlighted target. The dry-run diff is real DOM structure, not a semantic judgment of whether the action's *effect* is correct (a diff showing 3 nodes changed doesn't say whether they're the right 3 nodes) — it's a signal for the human confirming, not an automated pass/fail gate. A failed dry-run attempt (e.g. a selector that doesn't resolve on the clone) surfaces as `change_score: 0.0` — an honest "nothing happened" signal, not a distinguishable error, matching this codebase's existing preference for a clear default over a guess.

---

## 🎙️ Smart Turn and streaming recognition (CPU turn-taking)

**What this is.** Two small local models that make conversation feel two-way on a laptop CPU, the cheap path to what full-duplex interaction models do in one large model.

- **Smart Turn v3.2** (`pilot.system.turn_detector`, Pipecat, BSD-2-Clause, about 8.7 MB, int8 ONNX). After 200 ms of silence the listener asks it whether the sentence sounds finished, from the last 8 seconds of audio (about 50 ms of CPU). Finished ends the turn at once, instead of waiting out `vad_silence_ms`; unfinished keeps listening for up to `turn_hold_ms` (2.5 s), so a pause to think is not cut off, and the UI shows "Still listening". On by default (`voice.turn_detection = "smart_turn"`); `"silence"` restores plain endpointing.
- **Streaming recognition** (`pilot.system.streaming_asr`, sherpa-onnx, Apache-2.0, English streaming Zipformer, int8, about 73 MB). Decodes on one worker thread while the person speaks, so the text is ready the moment the turn ends and a live caption appears as they talk. Opt-in (`voice.transcription_engine = "streaming"`) because the model is English-only; Whisper remains the default and the automatic fallback whenever the streamed text is empty.

**Measured on the development laptop's CPU** (6.6 s of speech, one run, not a benchmark): streaming recognition decoded it in 0.37 s as it played and had the final text 1 ms after the audio ended; Faster-Whisper `small` (CPU, int8) needed about 2.7 s after the audio ended. Smart Turn returned 0.93 "finished" for the full sentence and 0.02 for the same audio cut off mid-sentence.

**Two Faster-Whisper faults fixed on the way.** Faster-Whisper 1.2 decodes a file path through PyAV, and PyAV 19 removed an argument it still passes, so every local transcription failed and silently fell back to the much slower OpenAI Whisper. The listener now decodes the WAV itself and passes samples. And on a machine with an NVIDIA GPU but without the CUDA 12 runtime, CTranslate2 chose CUDA and failed at the first encode; the first such failure now switches Faster-Whisper to the CPU (int8) for the session and retries the utterance.

**Local only.** Both models download once from Hugging Face on first use and then run offline; audio never leaves the machine. If a download or load fails, the listener keeps working with silence endpointing and Whisper.

**Known limits, stated plainly.** This is turn-taking around models, not a token-level full-duplex model: Heliox still cannot speak and listen in the same model step. Smart Turn sometimes reads a natural phrase boundary as the end of a turn (in testing, "After early nightfall" scored as finished). The streaming model understands English only and writes without punctuation.

---

## 🔊 Kokoro and Kyutai Pocket TTS (local daemon-side voices)

**What this is.** `pilot.system.kokoro_tts` is the default engine behind `pilot.system.voice.speak()` (`config.voice.tts_engine`, default `"kokoro_tts"`), with `pilot.system.pocket_tts` available as a selectable alternative. Both replace platform-native TTS (Windows SAPI via PowerShell, macOS `say`, Linux `espeak`) when available, while the platform voice remains the automatic fallback. Pocket TTS came out of the same research that flagged Kyutai's Moshi above: Moshi itself has since been superseded for production use by a cascaded stack (Unmute, Kyutai STT/TTS, Pocket TTS), and — critically — every piece of that stack *except* Pocket TTS requires a 16GB+ VRAM GPU on Linux/WSL, a poor fit for a general Windows/Mac/Linux desktop app. Pocket TTS (100M params) is the one piece that's genuinely CPU-only and cross-platform, reported by Kyutai at ~6x real-time generation using 2 CPU cores.

**Not a token-level full-duplex model.** This is a TTS-quality change only —
it does **not** provide Moshi's simultaneous token-level listening and
generation. Heliox implements product-level duplex coordination around the
models: VAD detects user speech, the shared speech coordinator stops playback,
the active task accepts the utterance as a correction, and the continuous
listener resumes after Heliox finishes speaking. Pocket TTS playback is
cancellable through `sounddevice.stop()` just like the OS-native subprocess
paths; this coordination is application logic, not a capability of the TTS
model itself.

**Free and fully local, by design.** Kyutai's Pocket TTS code is MIT/Apache-2.0 and the model weights are CC-BY-4.0 — no API key, no per-request cost, no cloud inference of any kind. The only network activity is a one-time ~236MB model download from Hugging Face the first time `speak()` is actually called — after that, everything runs offline on the user's own CPU.

**Installed with the Voice part.** `kokoro`, `pocket-tts`, `soundfile`, and `sounddevice` (plus `openai-whisper` for the speech-to-text side of voice) live in `pyproject.toml`'s `voice` extras group, which is part of `all`. First-run setup in the desktop app offers that group as the Voice part (`group_extras` in `tauri-app/src-tauri/src/setup.rs`), and an install with it has both local voice engines. `config.voice.tts_engine` lets the user choose Kokoro, Pocket TTS, or the OS voice. Both neural branches catch import, model-load, synthesis, and playback failures and fall through to OS-native dispatch, so a dev/CI environment without the `voice` extra behaves like the earlier native-voice daemon.

**Known scope limits, stated plainly.** Pocket TTS speaks as a stream: the voice worker makes a sentence in chunks (`pilot.system.pocket_stream`), playback starts on the first one, and a stop takes effect within one chunk. Speech saved to a file is made whole before it is written. Only the default English model/voice set is wired up (`tts_voice`, a handful of built-in presets) — the additional languages Pocket TTS has since added are not surfaced in Settings. The cognitive-load-based speech-rate modulation `_speak_impl` already applies to the OS-native paths does not carry over to Pocket TTS, which has no equivalent integer rate knob. Verified end-to-end against the real model on real hardware (not just the mocked/fallback paths automated tests cover): a real first-use download (~42s), `sample_rate` read at runtime as 24000Hz, real CPU inference, and real audio played through actual speakers. The desktop app installs the parts the person chose, pinned to its own version. The stable v0.18.0 release and matching `pilot-daemon==0.18.0` distribution are published; every future release must pass the same exact-version PyPI and clean-environment smoke gates before publication.

---

## 🧠 Cognitive Engine (attention/stress/intent heuristics)

**What this is.** `pilot.cognitive.cognitive_engine.CognitiveEngine` estimates attention/stress/cognitive-load and backs the Attention-Aware UI, Stress-Aware Task Gating, JARVIS intent disambiguation, and User Manual Supervision's cognitive coaching. It replaced an earlier integration with Meta's TRIBE v2 (`tribev2`, weights from Hugging Face's `facebook/tribev2`).

**Why TRIBE v2 was removed.** Both the `tribev2` code (GitHub) and its `facebook/tribev2` model weights (Hugging Face) are licensed CC-BY-NC-4.0 (non-commercial), which is incompatible with a commercial product — confirmed directly against both the GitHub repo's license file and the Hugging Face model card's license tag, not assumed. There is no comparable open, permissively-licensed model in the "predict brain responses to stimuli" niche — that space is exclusively research-only releases — so a heuristic estimator is the practical lightweight/open/free alternative here, not a stopgap pending a better model.

**No functional regression for real installs.** `TribeEngine` already treated the real model as optional (imported in a try/except with a documented heuristic fallback), and every real end-user install path (`main.rs`'s `setup_venv_in_background()`, this repo's own CI) never had a way to install `tribev2` in the first place — it required a separate manual `pip install git+https://github.com/facebookresearch/tribev2.git` that no shipped install path ever ran. So every real install was already running in heuristic-fallback mode; `CognitiveEngine` simply makes that the sole, permanent, and honestly-named implementation instead of a fallback for a model nobody's install ever actually loaded.

**Signal sources, and a real audit that found several were being silently discarded.** `predict_cognitive_state()` now blends four independent signal streams, each recency-decayed (`exp(-age/tau)`, tau=20s, hard horizon 90s — old samples fade smoothly instead of falling off a hard 30s cliff):
- `record_interaction()` — UI/action event log (frequency, intensity, event-type diversity). Unchanged in shape, but `StressGate.evaluate()`'s call site had a real bug: it fed the engine's own just-computed `stress_level` back in as the next sample's `intensity`, a circular feedback loop rather than an independent signal. Now records the action's own fixed, objective risk tier instead.
- `record_input_dynamics()` — real keystroke/click cadence from `InputSupervisionHook.snapshot()`. This was already computed by `UserSupervisionEngine.tick()` on every tick and then completely discarded; now it reaches `CognitiveEngine` too.
- `record_gaze()` — gaze region/confidence from the frontend's webcam gaze tracking, via `multimodal.fusion.on_gaze_event()`. Previously used only for a small intent-confidence bonus; an off-center gaze now also registers as a mild attention/distraction signal.
- A small auditable keyword table (mirrors `pilot.security.risk_patterns`' "named rule, never persist the source text" contract) applied to whatever `stimulus_description` a caller passes. This parameter existed on the API since the TRIBE v2 days but `_predict_with_heuristics()` never actually read it — every caller building a real stimulus string (OCR snippet + window title in `UserSupervisionEngine`, app/window/VLM description in `screen_vision.py`) was doing that work for nothing. Only two bounded floats are ever derived from the text; the string itself is never stored or logged.

**The stress pause is a cancel window, not a confirmation.** When `StressGate` gates an action, the executor says and shows "Pausing ten seconds before continuing. Say or press Stop to cancel." and continues after ten seconds unless the person stops the task. The pause asks for nothing and records nothing as approved: the action has already passed the permission, gateway and validation checks, an action the person approved in the dialog is not paused at all, and the pause only adds time to stop the task. The earlier wording ("Your focus state is low. Confirming in 10 seconds.") suggested a confirmation that did not exist. Timing and gating are unchanged, because acting on the stress estimate itself would act on a confounded heuristic.

**Confidence now reflects real data richness** (how many signal streams have recent samples) instead of two fixed constants — still capped at 0.6, well below what a real trained model would report, so downstream consumers never mistake this for more certain than it is.

**Known scope limits, stated plainly.** These are frequency/cadence/keyword/threshold heuristics, not a neural cognitive-state model. Intent-affinity scoring uses Jaccard word-overlap (intersection/union) plus a multi-word phrase-containment boost rather than a semantic model — it disambiguates literal wording, not meaning. If a genuinely open, permissively-licensed model in this space becomes available, swapping it in only requires reimplementing `CognitiveEngine`'s method surface (`predict_cognitive_state`/`predict_attention_map`/`predict_intent_affinity`) — every consumer (`AttentionAwareUI`, `StressGate`, `IntentPredictor`, `UserSupervisionEngine`, `screen_vision.py`, `subconscious.py`, `fusion.py`) already treats it as a duck-typed dependency injected at construction time, not tribev2/TRIBE-specific.

---

## 🛑 Mid-flight Cancellation

**What problem this solves.** Both the Live Execution Narrator (above) and the Learned Risk Gate explicitly deferred the same gap: every existing cancellation path — `_handle_abort`'s `cancel_event`, the narrator's pre-emptive interrupt — only ever gates *before* a risky plan/action starts or checks at the next action boundary. None of them could stop something already running (e.g. a shell command mid-execution). This closes that gap for the interactive command path specifically.

**Two mechanisms, because one kill primitive doesn't cover both execution models:**

- **Real task cancellation for subprocess-based actions.** `PilotServer._execute_tracked()` wraps the interactive path's `Executor.execute()` call in a genuine `asyncio.Task` (`self._active_execution_task`). `_handle_abort` now cancels that task directly, and the cancellation propagates all the way down to `platform_detect.py`'s `run_command`, whose existing `except asyncio.CancelledError: proc.kill(); raise` already proves this mechanism works — it's the same pattern `AutonomousExecutor.cancel()` has used for its own jobs all along; this pass just gives the interactive path the same real task handle to cancel.
- **On-demand interrupt for PTY sessions.** `pty_exec` commands run via `PtySession`'s blocking `select()`/`os.read()` loop in a thread-pool thread — `Task.cancel()` on the outer coroutine cannot stop a blocking call already running in a different thread. `PtySession.interrupt()` sets a `threading.Event` that the read loop's existing 100ms-granularity poll checks, making it return early exactly as if it had timed out — landing in `_run_command`'s pre-existing Ctrl+C-and-recover branch rather than duplicating that logic. `PtySessionManager.interrupt_all()` (called unconditionally by `_handle_abort`) interrupts every live session, since the abort path is session-scoped/singular ("stop the current execution"), not correlated to one specific `session_id`.

**Composes with, does not replace, the existing cooperative signal.** `_handle_abort` still sets `cancel_event` first (unchanged boundary-only behavior for the Orchestrator/Executor's own internal batch loop) *and then* cancels the tracked task and interrupts PTY sessions — by the time the resulting `CancelledError` reaches `_handle_execute`, `cancel_event` is already set, so it falls through to the pre-existing "Cancel Token" response path (`{"status": "cancelled", ...}`) rather than needing new response-shaping logic.

Cancellation also resolves an active approval future as denied. This lets an
MCP-owned or interactive task leave `awaiting_approval` immediately instead of
holding a stale confirmation wait until its timeout.

**A denial is reported only for a plan that does not run.** Stop, a live
correction and a denial phrase sent to the running task through `interject`
(typed, or push-to-talk text) all deny a pending approval through one helper
that holds the approval's decision lock. It writes the denial to the
pending object before its first `await`, then turns an approval that a `confirm`
already stored as APPROVED (but that the waiting task has not acted on) into
DENIED in the durable store, then wakes the waiting task. The waiting task removes
the approval from the pending list and reads the decision under the same lock, so
it reads either the approval, before any denial ran (the denial then finds the
approval gone and reports that nothing was denied), or the denial. A `confirm`
that arrives after a denial is refused because the approval is resolved. Because
the durable row says DENIED before the task writes its `APPROVAL_RESOLVED` event,
the ledger and the durable store agree even if the process stops in between, and
after a restart `resume_task` finalizes a corrected or aborted plan as cancelled
("Task approval was denied.") instead of running it. The same locked read is used
by the autonomous approval wait.

If the durable denial write fails (a locked or broken task database), the denial
still takes effect: the waiting task reads it at once, Stop and a correction
still cancel the running step and interrupt live PTY sessions, and the durable
task is marked `cancellation_requested`, so a restart finalizes it as cancelled
instead of resuming a plan whose row may still read APPROVED.

`resume_task` runs a plan only from an APPROVED durable approval and only with
the actions that approval approved: an action that needed approval and is not in
its `approved_indices` is dropped before anything runs. An approval that is not
APPROVED, or that approved none of the actions that needed approval, returns
`cancelled`; an approval whose action indices the plan's checkpoint does not
have is an error, and nothing runs.

The always-on voice listener does not use that helper. Its spoken "no" is sent
as `confirm` with `input_channel: "voice_deny"`, and `confirm` refuses an
approval that is already resolved. If the person clicks Approve and says "no"
before the waiting task has acted on the approval, the spoken denial does not
override it: the plan runs, the durable row and the ledger record the approval,
and the listener replies that the approval was already answered, so nothing was
denied, and points to Stop, which cancels the task.

**Known scope limits, stated plainly.**
- **The main typed and voice interaction path is covered** — voice dispatch now
  enters `PilotServer._handle_execute` rather than maintaining a second
  planner/executor path. Durable voice/gesture workflows and autonomous jobs
  keep their own pause/cancel state. Generic utility handlers and dedicated
  adapters are cancellable only to the extent their underlying operation
  cooperates.
- **Not every `ActionType` is a real cancellable subprocess.** `code_execute`, `download_file`, and other long-running actions are only interruptible to the extent their own underlying implementation is a genuine cancellable subprocess/async call — this pass did not individually audit or guarantee that for every action type.
- **PTY sessions are Unix-only.** Windows has no PTY support in this codebase at all (`PtySessionManager.get_session` raises `RuntimeError` on `win32`); the interrupt mechanism only matters on platforms where `pty_exec` runs in the first place.
- **A narrow interrupt-consumption race.** If `PtySession.interrupt()` is called while no command is actually running, the flag is consumed (cleared) by whatever `_read_until` call happens next — which could, narrowly, cause an unrelated *later* command to bail early instead. This mirrors the same class of un-awaited-cancellation race already present in `AutonomousExecutor.cancel()`'s original form; callers only invoke `interrupt()`/`interrupt_all()` while a command is genuinely known to be in flight, so this wasn't hardened further.

---

## ↩️ Per-task undo

Before Heliox writes, moves, copies or deletes a file, replaces the clipboard, sets an
environment variable, or changes the volume or screen brightness, the undo journal (`daemon/pilot/workflows/undo_journal.py`) keeps what it needs to reverse
that one change. A finished task can then be undone from its preview.

- **Compensations come from code, never from a model.** What is recorded and how it is
  reversed follow from the action type and its parameters. The planner's
  `rollback_action` field is still never executed.
- **Later edits win.** Each entry stores a hash of what Heliox left behind. Undo
  re-checks it right before acting and leaves anything that changed since alone,
  reporting it as a conflict. Undo never overwrites the person's own work.
- **The person approves what undo will do, in Heliox's own dialog.** `undo_task` asks in
  the daemon's approval dialog, one line per change it puts back or removes ("Put back the
  earlier version of notes.txt") and one for what it leaves as it is; a `confirmed` a
  client sends is not the approval. The preview's token stays a freshness check: if the
  disk changed after the preview, nothing is asked or undone and a fresh preview is
  returned. Saying "undo that" brings the same dialog; voice cannot approve it. Undo is
  refused while any task runs.
- **Undo does not act.** It restores recorded copies to recorded paths. It does not
  plan, call a model or pass through the executor, and it refuses any path inside
  Heliox's configuration, runtime or undo folders.
- **What cannot be undone is said up front.** The approval dialog marks each action
  "Can undo" or "Can't undo". Emails, web form submissions, remote commands, MCP tool
  calls, shell commands, package changes and other system changes are never undoable.
- **Local and bounded.** Copies stay under `DATA_DIR/undo`, which actions may not read
  or change. They are pruned after `retention_days` (default 7) and when the total
  passes `max_total_mb` (default 2048 MB). A change larger than `max_task_mb` (default
  512 MB) still runs but is listed as not undoable. Clipboard text and earlier
  environment variable values are kept in memory only and are gone after a restart. A
  persistent variable is restored in the user registry key on Windows (keeping its
  value type) or in the shell profile elsewhere. Volume and brightness go back only if
  the current level still matches what Heliox set; when the level cannot be read, the
  change is listed as unavailable instead of guessed. Settings → Undo turns the journal
  off or clears it.
- Filesystem snapshot rollback (`rollback_plan`) is unchanged and remains the
  "revert everything" fallback where btrfs or Timeshift snapshots exist.

## 🧾 Signed task receipts

After a task that ran at least one action, Heliox writes a receipt
(`daemon/pilot/workflows/task_receipts.py`): the request, each action with its target,
whether you approved it, whether it ran and succeeded, and the task's outcome.

- Parameters and outputs are recorded only as SHA-256 hashes, so a receipt can be
  shared without exposing file contents or messages.
- Receipts are signed with an Ed25519 key that belongs to this computer. The key is
  kept in the OS credential store, or, where none exists, in Heliox's private
  configuration folder. Settings → Task receipts shows its fingerprint.
- Each receipt carries the hash of the previous one, so removing or editing a receipt
  breaks the chain; **Check all** reports where. Receipts live under
  `DATA_DIR/receipts`, which actions may not read or change.
- `python -m pilot.workflows.task_receipts verify receipt.json` checks an exported
  receipt anywhere. A receipt describes what happened; it never grants, approves or
  runs anything. When no key can be stored, receipts are written unsigned and say so.

## 🕰️ Activity timeline (opt-in)

The activity timeline (`daemon/pilot/workflows/activity_timeline.py`) is off by
default. When on, it records which app and window title were in front, and when, so
you can ask "what was I working on yesterday afternoon?" or "when did I last open the
quarterly report?".

- It keeps names and titles only: never pixels, never screen text. Password managers,
  the system's credential stores and private or incognito windows are never recorded, and
  the person's choice of apps (see Heliox Live above) holds here too, in both modes.
- Recording can be paused; data is deleted after `retention_days` (default 7) and can
  be cleared at once. It stays under `DATA_DIR/timeline`, which actions may not read
  or change, so only your own questions reach it.
- Answers are composed in code from the stored spans. Timeline questions typed in chat
  or spoken are answered without the planner or any model, and so is "what did you do
  today?", which is answered from task receipts.

## 🗓️ Today view and daily brief (opt-in brief)

The Today tab and the daily brief (`daemon/pilot/workflows/daily_brief.py`) combine
three local records for one day: task receipts, the activity timeline when it is on, and
the undo journal. The text is composed in code; no model sees these records and nothing
leaves the computer. The brief is off by default; when on, it is sent once a day at the
chosen time (or when the computer is next awake that day), never for a past day, and is
read aloud only if **Read it aloud** is on.

Saying or typing "undo the last two tasks" (up to five) opens each task's undo preview
in turn, newest first. Each task still needs its own Undo press, and Cancel stops the
rest; nothing is undone from the spoken or typed request itself.

## 🔒 Your data: inventory, forgetting, backup

Settings → Your data shows each personal store Heliox keeps on this computer with its
size and item count, and clears any of them after a second click. "Forget my activity
from the last hour" removes that stretch of the activity timeline.

Backups go to the Downloads folder and contain only the personal stores listed above
(the timeline only when you tick it). Configuration, the daemon token, API keys, the
receipt signing key and undo copies are never included. Restoring reads only those
known file names from a `heliox-backup-*.zip` in the Downloads folder, so a crafted zip
cannot write anywhere else, and it never overwrites a receipt already on this computer.

## What a cloud model is told about you

With a language model on this computer, nothing about you leaves it, unless a cloud provider you also set answers in
its place: when the local model does not answer, the planner's request goes to that provider. With a model that is not
on this computer (Claude, OpenAI, Gemini, OpenRouter, Meta, or a subscription), Heliox sends by default:
- your name and your answer style, with every request;
- the parts of your profile that bear on what you ask (a preference, a person you named, a fact about you, your
  home when you ask about nearby things), and goals and habits that share words with it;
- the people you meant ("my manager"), to the planner.

Health, money, secrets and other people's private details are never sent, and never kept. Settings → Cloud API →
"Your profile and the model" turns all of this off (`conversation.share_profile = "off"`). So does saying "don't send
my profile to the cloud". Turning it back on with a cloud model asks in Heliox's own approval dialog, naming where it
goes; with a model on this computer it does not ask. The words of reminders, notes,
to-dos and other answers Heliox gives on this computer never go to a cloud model, whatever this setting says.

**What counts as on this computer.** Ollama (or the local backend, which asks Ollama first) is on this computer only
when `[model] ollama_base_url` names it: a loopback address (`127.0.0.0/8`, `::1`, `::ffff:127.x.x.x`),
`localhost` or a name under `.localhost`, a Unix socket, or a host name that resolves to loopback addresses only.
Any other address is another computer: a home network address such as `192.168.1.20`, `host.docker.internal`, a WSL
or container bridge, a tunnel or overlay address, or a name that resolves elsewhere. A model on another computer is
treated as a cloud model for every rule above and for the text on screen (`share_screen_text`), and Settings says so
at the end of the Model group: "This model runs on another computer: what Heliox sends to it follows the sharing
settings for models that are not on this computer. Change them under Cloud API, Your profile and the model." The
text on screen follows `conversation.share_screen_text` in config.toml. `0.0.0.0` and `::` are not loopback
addresses and count as another computer. There is no setting that makes a model on another computer count as on
this one; the sharing settings above decide what it gets. Live's checks against your calendar, to-dos and reminders ask a model only when Ollama is on this
computer; elsewhere the checks in code still run. A host name is looked up once in the background, the first time it is
needed after Heliox starts or the model settings are saved, never while Heliox waits to answer you; until the answer is in, and when the lookup fails, the
name counts as another computer. Pointing Ollama at another computer asks in the approval dialog first, naming the
host. `pilot.models.model_place` holds the rule; `tests/test_model_place.py` checks each sharing rule against each
kind of address, with a fake resolver.

Two set-ups cannot be seen from Heliox and are your own to judge: a port on this computer that forwards to a server
elsewhere (an SSH tunnel or a proxy), and a hosts file that sends a name somewhere else after Heliox looked it up.

## 📝 Notes, usage nudges and settings by voice

- Notes stay in `DATA_DIR/notes.json`; taking, reading and searching them is handled in
  code.
- Usage nudges read today's totals from the activity timeline (so they need it on),
  speak up at most once a day per nudge, and never block, close or change anything.
- Only everyday settings change by voice: the activity timeline and the daily brief (on,
  off, time, read aloud). Each change goes through the same validation as the Settings
  panel. Security, gateway, approval, model and integration settings cannot be changed
  by voice.

## 🗂️ Workspaces and task history

- A saved workspace is a list of app names, taken from the apps with open windows when
  you save it; window titles and file names are not stored. Opening one becomes an
  ordinary request with the normal planning, gateway and approvals.
- "When did I ask you to …?" and the Today tab's search look only at your task
  receipts on this computer.

## 🎧 Focus sessions

"Focus for 45 minutes" (or the Today tab) holds reminders and the scheduled daily brief
and suppresses proactive and background speech until the session ends. It never holds
approvals, task results, errors or answers to what you ask, so a focus session cannot
hide a decision Heliox needs from you. The end time is kept in `DATA_DIR/focus.json` so
a restart does not end the session early. Pomodoros and quiet hours ("focus every
weekday from 9 to 12") are focus sessions with the same rules.

## ⏰ Reminders, change diffs and "where did you put it?"

- Reminders are stored in `DATA_DIR/reminders.json`, delivered as a notification, a
  chat message and speech, and never plan or run an action. Setting, listing and
  cancelling them by voice or chat is handled in code.
- **Show what changed** in the undo preview compares each file Heliox wrote with the
  copy the undo journal kept, on this computer only.
- "Where did you put my report?" is answered from the moves, copies and saves the undo
  journal recorded; nothing is searched on disk and no model is involved.

## 🔁 Routines, voice shortcuts and "do that again"

- **Routines are least privilege by construction.** "Do that every day at 9" (or **Make
  routine** on a task) proposes a scheduled run whose approved list is exactly the
  action types that task ran successfully, so the routine can never do more than the
  task it came from. Saying it only proposes; the routine is created when you press
  Create, and it then runs under the usual scheduled-run rules.
- **Shortcuts only rename a request.** "When I say start work, open VS Code and Slack"
  saves a phrase; saying it later submits the command as an ordinary request with the
  normal planning, gateway floor and approvals. Phrases that already mean something to
  Heliox (stop, cancel, approve, no, undo, history questions) cannot be shortcuts, and
  a shortcut cannot point at another shortcut. Settings → Voice shortcuts lists them.
- **"Do that again"** resubmits the last task's request as a new request; nothing from
  the earlier approval carries over.

## 📋 Lists, watchers, clipboard and helpers (v0.16.0)

- **Answered in code, never acting.** The to-do list, habits, focus history, snippets,
  quick answers, the file finder, the health check, watchers, app reminders, focus
  heads-ups and good morning / good night are handled without a model and run no
  action. Closing an app, opening a file or anything else that changes the computer is
  an ordinary request with the normal planning, gateway and approvals.
- **Watchers only look.** "Tell me when …" reads process, battery, processor and
  Downloads-folder state every few seconds, lives in memory, says once what happened
  and gives up after a day. App reminders and focus heads-ups compare the front window
  with what you asked for every ten seconds and then forget it, once you have chosen which apps Heliox may read;
  until then they look at nothing, and say so when you set one.
- **Clipboard history is opt-in and memory-only** (`[clipboard] history`, off by
  default): the last 25 copied texts for up to eight hours, never on disk or in a
  backup, forgotten on restart or when turned off. On Windows the clipboard is opened
  only after the system reports a change. It is not opened before you have chosen which apps Heliox may read, nor
  after "none for now", nor while the app in front is refused or has no name; the app is checked again after the
  read. Text copied meanwhile is not kept later either. Nothing is kept while an app or window the
  activity timeline excludes is in front (password managers, private browsing).
- **Secrets are refused.** Text that looks like a password, API key, token, private key
  or card number is never kept in clipboard history, saved as a snippet or read aloud.
  "Generate a password" uses the operating system's secure random source and puts the
  password on the clipboard only: not in the reply, the chat, the disk or clipboard
  history.
- **The file finder reads folder listings only** (Desktop, Documents, Downloads,
  Pictures, Music, Videos, OneDrive), at most four levels deep for three seconds, and
  never inside git repositories, build output or caches. It opens nothing.
- **Built-in phrases do not take over your shortcuts.** A voice shortcut you made before
  a phrase became built-in keeps working, by voice and in chat; new shortcuts cannot
  take a built-in phrase. Phrases that are only sometimes Heliox's ("copy my …", "where
  is my …", "I drank …") answer only when they name a snippet, a kind of file or a habit
  you track.
- To-dos, habits, focus history, snippets, app reminders and focus distractions are
  kept under `DATA_DIR`, listed in Settings → Your data and included in backups.

## 📱 Requests from a paired phone (opt-in)

With **Accept requests from paired phones** on (Air Handoff → off by default), a paired
phone may send a short task request. The request is encrypted and HMAC-signed like
every other Air Handoff call, limited to 500 characters, rate-limited, and capped at
five waiting requests per phone.

- A request waits on the computer until you press **Run** there. It then runs as a
  background job with the normal gateway floor, and every action that needs approval
  asks on the computer. The phone can never approve or deny anything.
- Only if you also turn on **Start status checks right away** does a request start
  without you, and then only with a fixed list of actions (`PHONE_READ_ONLY_ACTIONS`
  in `server.py`): system status, file names and sizes, calendar events and git
  status. File contents, the clipboard, email, the screen, environment variables, the
  registry, and anything that opens or changes something are refused.
- The phone receives only the job's short result, as an encrypted text handoff.
- Turning either switch on waits for your yes in the daemon's own approval dialog, which
  says what the phone may then do; a client cannot turn them on by itself. Turning them
  off is free.

## 🔐 Heliox's own configuration is off-limits to actions

File actions may not read, write, copy into or move into Heliox's configuration
folder (`config.toml`, which stores the daemon auth token, `restrictions.toml`,
`mcp_servers.json`, skills and plugins) or its runtime folder (auth tokens).
This is built into the validator and applies whatever `protected_folders`
says, so a prompt-injected plan cannot read the token or register a program
for Heliox to run.

### Changing settings over IPC

Settings change only through the daemon's settings RPCs, and those are written
to keep the saved safety settings intact:

- **Allow-listed sections.** `update_config` refuses `server` (it holds the
  auth token) and every section that has its own RPC (`narration`,
  `supervision`, `self_healing`, `gateway`, `ssh`, `gesture_workflows`,
  `air_handoff`, `network`), so their validation and runtime side effects
  cannot be skipped. `restrictions` accepts only the three protection lists,
  each bounded and de-duplicated; `sandbox_allowed_commands` cannot be changed
  over IPC. Non-finite numbers are refused, and the calendar and email password
  fields can only name their own vault entry.
- **No silent loss of protections.** If `config.toml` or `restrictions.toml`
  cannot be read at startup, Heliox keeps a copy of the file, runs on defaults
  for the broken part and refuses every settings write until the file is fixed
  or the person resets, so defaults are never saved over their protections.
  `get_config` reports the problem as `load_errors` and the Settings page shows
  it. A reset keeps `restrictions` and the `server` section, and is refused
  while a request or background job is running.
- **One writer at a time.** Writes are serialised under one lock, a failed disk
  write restores the previous values in memory, and a hand edit of
  `config.toml` is reloaded before the next write instead of being overwritten.
  Every successful write is announced to all open windows (`config_updated`) so
  a stale window cannot save an old copy over a newer safety setting. Values
  set only for one run (`--dry-run`, an automatic model fallback) are never
  written to disk.
- **Vault names owned by features.** The generic `store_api_key` and
  `delete_api_key` RPCs refuse `heliox_mesh` and names starting with `ssh:` or
  `air_handoff:`, so a client cannot replace the mesh secret or an SSH key
  through the API-key path.
- **A new place to run commands is asked about.** Saving an SSH host that Heliox could
  not sign in to before (a new alias, or one moved to another address, account or port),
  turning its host key check off, or turning SSH on waits for the person's yes in the
  daemon's approval dialog, which names the account and the computer; nothing is stored
  before it, the key included. A new key for the same host, and turning SSH off, are free.
- **Dry run is fixed per job.** A background job records whether dry run was on
  when it was submitted and keeps that mode until it ends; turning dry run off
  mid-job does not let that job start changing the system.

## Connections: mail, Slack, Discord and GitHub

- **Secrets live in the OS credential store.** The mail app password, Slack and Discord webhook addresses, the Slack
  bot token and the GitHub token are saved through Settings into Windows Credential Manager, macOS Keychain or a
  Secret Service keyring, under the names `email`, `slack_webhook`, `slack_bot_token`, `slack_channel_id`,
  `discord_webhook` and `github_token`. The generic API-key RPCs cannot write or delete them. With no credential
  store nothing is saved to a file instead; environment variables still work.
- **Write-only.** Settings never receives a saved secret back: only whether a connection is set, where from, and
  for a webhook its host and last four characters (`connections_status`). Opening Settings sends nothing.
- **Plans hold no secret.** The senders take the stored connection. A literal token or webhook in an older plan
  still works and is masked wherever the plan is shown or kept. The connected GitHub token is sent to
  `api.github.com` only. Credential headers of `api_request` (`Authorization`, `Proxy-Authorization`,
  `Cookie`, `Set-Cookie`, and names containing token, secret, api-key, apikey, auth or password) are masked
  the same way and kept the same way; the approval card says which host receives a credential.
- **Kept plans.** A saved plan that holds a secret stores it in the credential store as `plan_secret:<plan id>`,
  removed when the plan finishes, is cancelled or turned down, and after seven days at most (the start-up sweep).
  Mesh peers never receive steps that need a secret.
- **Tests ask first.** "Post a test message" posts a real message to the connected Slack or Discord channel only
  after a second click that says so; the GitHub check reads the token's own user; there is no mail test send.

## 🔌 Tools from the person's MCP servers

`pilot.mcp_client` starts only the servers listed in `mcp_servers.json`, each
as a local stdio process with the command, arguments and environment the person
wrote there. `mcp_call_tool` can call only tools those servers listed at the
last refresh. Its permission tier comes from the server's own annotations: a
tool marked `readOnlyHint: true` runs without approval, `destructiveHint: true`
makes it destructive, and every other tool needs approval with its exact
arguments shown. Every non-read-only call is treated as irreversible, because a
local snapshot cannot undo a message sent or a record deleted on another
service. Annotations are the server's claim, so list only servers you trust.

A server process inherits only `PATH` and the few system variables launchers
such as `npx` need, plus the `env` the person wrote for it. Model provider keys
and other secrets in the daemon's environment never reach it.

Tool output is size-capped and labelled as untrusted data before the planner
sees it. Heliox declines server requests for sampling, roots or elicitation, so
a server cannot use Heliox's model or read its files.

## ⏸️ Interrupted background jobs never resume by themselves

Autonomous jobs are saved to `autonomous_jobs.db` as they change state. A job
that was running when the daemon stopped or crashed comes back as
`interrupted`; it waits for the person to resume or dismiss it, so a restarted
daemon never starts moving the mouse on its own. A resumed job keeps its
original scope override, re-observes the screen before acting and goes
through the same approval, gateway and takeover checks. Step outputs are
capped and passed through the same credential redaction as other persisted
records before they are written.

## 🗓️ Scheduled runs are limited to an approved list of actions

A scheduled run starts an autonomous job with the list of action types the
person approved for that schedule. The job's scope override denies every other
action type at the gateway, and the autonomous loop refuses any plan that
contains one before it reaches the executor, so the limit holds even if the
gateway is disabled in `config.toml`. Approval is not bypassed: actions on the
list that normally need confirmation still wait for the person, and the
autonomous source floor (no root, no arbitrary page JavaScript, no registry
writes or shutdown) still applies. A run that came due while Heliox was off is
skipped rather than fired late.

## Who can ask Heliox to do what

**Three kinds of client, three tokens.** The daemon listens only on this computer. Each kind of client signs in with
its own token, which the daemon writes into its runtime folder at every start: the window's (`auth_token`), the neural
sidecar's and the local MCP client's. The files are readable only by the person's account (0600 on Linux and macOS;
on Windows the folder is in their own profile). The sidecar and MCP roles can call only their own short lists of
methods. The window's role can call every settings, data and task method.

**A client's word is never the approval.** A `confirmed`, `authorized` or `consent` flag in a request says what
is being asked for, never that the person agreed. What decides is the person's answer in the daemon's own approval
dialog.

**What the daemon asks about itself, whoever asked.** Before any of these takes effect the daemon asks the person
in its own approval dialog, in words (Heliox's window shows it over any tab; a change asked for by voice with no
window open waits for the next window), and waits for the answer; a no, or no answer, leaves things as they were and
the reply is "cancelled":
- taking a protection away: any shell command, administrator rights, dry run off, no snapshot before destructive
  actions, a weaker sandbox, a protected folder, package or blocked command removed, the risk check off, a higher
  tier or an allowed action for a request source, and a settings reset that would do any of these;
- sending something off this computer: a language model that is not on this computer (one sentence says what goes
  with each request), the web search address, a proxy, mail and calendar servers, the text on the screen and the
  person's profile to a cloud model, and a file's conflicting lines to a cloud model;
- watching or recording the person: Heliox Live's reading, listening and screen reading, clipboard history, the
  activity timeline, supervision of the screen and of every key and click, the camera's gaze tracking, a workflow
  recording (every time it starts), and a folder added to the search index;
- running somewhere else, or letting another device in: a new SSH host or one moved to another address, its host
  key check off, SSH turned on; the phone receiver turned on, every phone pairing, and letting paired phones send
  requests or start status checks without the person; the peer mesh turned on, a new shared secret, plugins from
  connected computers, and their steps running here;
- the person's data and limits: emptying a store, clearing undo history, restoring a backup, undoing a task
  (listing what it puts back), the co-adaptation study's consent (in the consent sheet's own words), deleting this
  month's spending record (which resets the monthly limit), and new planning instructions taking effect;
- every plan step that needs approval, as before, and a plugin tool, which runs only as an approved plan step.
Turning any of these back off, or narrowing a protection, is never asked about and never waits behind a dialog.
Nothing the daemon does by itself at start-up waits on one either.

**Voice can deny, never approve** (next section). A capture the person approved in the window on this computer
(Live's captures, clipboard history, the activity timeline) can later be turned back on by voice without asking
again; Heliox knows it was approved from a receipt signed with this computer's receipt key.

**What the approvals are for.** Mistakes; a model that misunderstood; a web page, message or document that tries
to steer Heliox; a paired phone; speech in the room that was not meant for Heliox or not said by the person; and any
client that merely holds a token and sends a flag. Against all of these the daemon asks the person itself, and a
client's word is never the approval.

**What they are not for.** Another program already running under the person's own account. Such a program can read
what Heliox's window reads and act as the window, its approval dialog included, and on a system without a keyring it
can also reach the key that signs receipts. Heliox does not defend against software the person is already running as
themselves, as most desktop applications do not, and says so here.

**What follows for the person.** Keep your computer account to yourself: anything you run under it can act on Heliox
as you can. On a system without a keyring, Heliox's receipts are evidence of what Heliox did, not proof against
tampering by other software running under your account.

## 🎙️ Voice can deny, never approve

Spoken "no", "deny" or "don't" denies whichever approval is pending, including
background, scheduled and workflow approvals, because denying is always safe.
Spoken "yes" or "approve" never approves: Heliox points to the visible dialog.
A spoken denial is sent as `confirm` with `input_channel: "voice_deny"`, and the
daemon refuses `confirmed: true` on that channel. Because `confirm` refuses an
approval that is already resolved, a spoken denial changes nothing once the
approval was answered in the dialog, even if the task has not acted on it yet;
Heliox then says that nothing was denied and points to Stop.

The same rule covers text sent to a running task, typed or from push-to-talk.
While the task waits for approval, an approval phrase sent through `interject`
returns `approval_requires_dialog` and leaves the approval pending; it is no
longer treated as a correction, which used to deny and replan exactly what the
person tried to approve. A denial phrase denies the approval directly, under the
approval's decision lock, without logging a correction or replanning. Heliox
answers "Okay, I won't run that." only when the denial took effect. If the
approval had already been answered and acted on, the reply says that nothing was
denied and points to Stop, so Heliox never claims to have stopped a plan that is
running. The same rule covers a narrator `execution_interrupt` raised by a step
of the running task: an approval phrase leaves it pending, a denial phrase denies
it, and the reply names the interrupt's `interrupt_...` id as its `plan_id`.
Voice-started workflows run under the same voice permission ceiling as
interactive voice commands (the `voice` source profile is passed as their
scope override), and they arm the human takeover watcher like background jobs.

What a person may ask for by typing they may ask for by speaking at the
computer; only the approval differs. A step of a spoken request (or of a job
started by voice) that the `voice` profile does not allow outright and the
typed ceiling does is not refused: it raises an approval card that always asks.
It is approved by a click or a typed confirmation in the window, or, if you have
turned camera gestures on, by a thumbs-up or a palm pushed forward once the card
has been on screen for a second. The `voice`
profile stays "what a spoken request may do without a card". The gateway's one
rule (`AgentGateway.step_reason`) applies this to the preview before a card and
to the run-time check alike. Still refused for a spoken request, with the
spoken-request sentence: a step that asks for administrator rights, a system
schedule or a write the system runs later, a step to a local address or a
local-only name, a step the voice profile denies by name, a trigger or schedule
whose stored steps the voice ceiling refuses, and whatever the typed ceiling
refuses. Phone requests, jobs nobody started, triggers and schedules keep their
own ceilings.

## Gesture approval needs a visible dialog and a fresh hand

A thumbs-up or palm push approves only the actions checked in the confirmation
dialog of that plan, exactly as the dialog's Approve button would; an unchecked
action is never approved by gesture. The dialog is rebuilt for each plan, so
checkbox state never carries over from an earlier approval, and an empty or
unreported selection sends nothing ("Nothing is checked"). The daemon backs this
up: a `confirm` that names the gesture channel without `approved_indices` is
refused for plan approvals.

Gesture approval also needs the dialog to be on screen: the Command tab is
showing, the confirmation is the active dialog, the window is visible, and it has
been visible for at least one second. After the dialog appears, the hand must
leave the camera view and come back (or no hand be seen for half a second) before
a gesture can approve, and the gesture must start after that re-arm; otherwise
Heliox says "Lower your hand out of view, then raise it to approve by gesture." A hand that was pointing or pinching in the
selection study therefore cannot approve a dialog the person has not seen. Deny
by gesture keeps working once gestures are armed, and the dialog's Deny button
and spoken denial work at once in every case.

When the study's hand-pointer mode ends (a pause, an exit, a modal or an
approval), every discrete gesture waits, approve, deny, navigation and gestures
bound to workflows included: it re-arms only after the hand has left the view
and come back, or after 500 ms without a hand, and a gesture that began before
the re-arm is dropped. A pose held during the study can therefore never start a
bound workflow.

## Manual workflow recording skips the desktop app's window

Manual-input workflow recording (a separate consent on top of recording
consent) ignores input while the Heliox desktop app's window is in the
foreground. The check runs on Windows only and reads the foreground window's
title: it lowercases the title, treats hyphens and underscores as spaces and
skips input only when the whole title is then "heliox os", which is the desktop
app's "Heliox-OS" title. When Windows names the process that owns that window,
the process must also be the Heliox executable. A browser page, editor or folder
whose title only mentions the project is recorded. Before, clicks inside the
desktop app, including selection-study clicks, could be captured. The check does
not cover the UI opened in a browser, whose page is titled "Heliox", and on Linux
and macOS nothing is skipped, so in those cases clicks and keystrokes inside
Heliox's own UI go into the recording.
Independently, the selection study refuses to start or
continue while any recording is active: the daemon re-checks at every block
start, resume and recorded trial, and the study pauses as soon as a
`recorded_workflow_status_changed` notification says a recording started.

## ✋ Human takeover of the desktop

**What this is.** `pilot.security.human_control.HumanControlGate` lets the
person take the desktop back from Heliox at any time, from the app
(`take_control`) or physically. While the person holds control, desktop input
that Heliox starts on its own (autonomous jobs, MCP-submitted work) is refused,
not queued, and autonomous jobs pause for up to 15 minutes before giving up.
The person's own typed, spoken or gestured commands still run.

**Physical-input detection and its privacy boundary.** On Windows, while an
autonomous job is running, low-level keyboard and mouse hooks report only that
a physical key press, button press or wheel turn happened. Input marked by the
OS as injected (`LLKHF_INJECTED`, `LLMHF_INJECTED`), which includes Heliox's
own clicks and keystrokes, is ignored, and pointer moves never count. The hooks
never read key codes, characters or coordinates, store nothing, and are removed
when the last autonomous job ends. On other platforms takeover is explicit only.

**Handback.** `release_control` starts a new generation and discards every
accessibility snapshot, so element refs taken before the takeover are refused
and the agent observes the screen again before its next action.

**Background input.** A single left click on an accessibility ref first tries
UI Automation (Invoke, Toggle, SelectionItem or ExpandCollapse) on the exact
element, found again by its RuntimeId, so the person's cursor does not move.
WinForms buttons and checkboxes, which offer no such pattern, get a posted
`BM_CLICK` on their own button window instead. It is the same `mouse_click`
action with the same permission tier and human takeover check; elements with
neither get a physical click.

**Secrets and walls stay with the person.** `request_human_help` hands the
desktop to the person for sign-ins, passwords, 2FA codes, CAPTCHAs and
payments. `browser_snapshot` never returns field values, flags password, card
and one-time-code fields as sensitive, reports CAPTCHA, bot-wall and sign-in
blockers, and gives CAPTCHA widgets no element ref. Work Heliox starts on its
own (autonomous jobs, MCP) is refused when it tries to type into a sensitive
field; the person's own explicit commands are not.

## 👁️ User Manual Supervision (opt-in)

**What this is.** `pilot.agents.user_supervision.UserSupervisionEngine` watches the user's OWN independent screen/keyboard/mouse activity — never anything Heliox itself executes, that's the Live Execution Narrator's job above — and can offer a spoken cognitive check-in or a risk warning. This is the single biggest privacy surface in this codebase, built and gated with that weight in mind rather than as a routine feature toggle.

**Two independent, advisory-only trigger sources**, evaluated on one periodic tick (`BackgroundTaskManager`, the same precedent the Autonomous Healing Engine uses):

- **Cognitive coaching** — `pilot.cognitive.cognitive_engine.CognitiveEngine.predict_cognitive_state()` is fed a *real* stimulus for the first time here (an OCR screen snippet plus the active window title), instead of the synthetic activity labels every other call site in this codebase uses (window titles alone, notification metadata, static action-type strings, or the frontend's own client-side mouse-activity labels). A sustained stress/cognitive-load threshold crossing triggers a gentle check-in.
- **Risk-pattern detection** — the OCR snippet and a transient keystroke buffer (see below) are matched against `pilot.security.risk_patterns`' small, explicit, hardcoded regex table — the same "auditable rules, never a learned model" philosophy the Learned Risk Gate's `risk_safety.py` already established. A match triggers a direct warning. With the Live companion on, only keystroke matches are shown, as Live cards; OCR matches are dropped (see the Live companion section).

**Advisory only, never a gate.** Unlike the Live Execution Narrator, which pauses a Heliox-issued plan/action *before it runs* via a real blocking confirmation, Heliox has no way to intercept or block the user's own OS-level input — it only observes a copy via the hook described below. Both trigger methods return `None`, not a bool; there is nothing to approve or deny, so the frontend pairs a spoken interjection with a dismiss-only modal, not an approve/deny one.

**Why pattern-matching over an LLM call on raw content.** Correlating raw screen/keystroke content through an LLM — even a local one — would be a strictly bigger leak surface than matching it against a small, explicit, human-readable pattern table entirely in-process. The pattern table lives in `pilot/security/risk_patterns.py`, is short enough to read end to end, and is the only thing standing between "something risky-looking happened" and a warning being shown.

**The privacy contract, stated as code, not just as a design note.** `pilot.system.input_hook.InputSupervisionHook` is the actual boundary:

- Raw keystrokes are buffered *only* in a small, bounded, in-memory deque — purely to be joined into a short-lived local string, pattern-matched, and then immediately discarded, regardless of whether anything matched. That joined string never gets logged, returned, or persisted anywhere — only the matched pattern's *name* (e.g. `"destructive_shell_command"`), or `None`, ever leaves `snapshot()`.
- Mouse clicks are counted, never located — click coordinates are never read, buffered, or stored anywhere in this codebase; only a click-rate number exists.
- The OCR snippet used for both triggers is processed in-memory per tick and never persisted verbatim — only the derived cognitive snapshot and matched-pattern name ever reach a notification or log.

**The person's choice of apps holds here too.** The keyboard and mouse hook is installed only while supervision and its hook are on and the choice lets Heliox read some app by itself. Before a choice, and after "none for now", it is not installed, and a change of the choice installs or removes it at once (`_keep_supervision_hook`, asked again on every tick for an edit of the settings file). Removal waits for the listeners' threads to end, which is when Windows unhooks and the macOS event tap and the X11 record context go. On each tick a front window outside that choice (see Heliox Live above) is not read and the hook's buffer is thrown away unread. In "only these apps" the hook's keys are never examined, since a key arrives with no word of which app it went to, and the screen read follows the rule of Live's screen reader: the front window's own picture on Windows and macOS, and on Linux the screen only on X11, in "every app except these", while every window on it may be read.

**Switched off means nothing is read.** While `config.supervision.enabled` is false, each tick returns at once without running OCR or reading the hook's buffer, even if the hook flag is still set from earlier.

**A tiered opt-in, not one switch.** `config.supervision.enabled` (screen/OCR-based cognitive coaching + risk warnings) and `config.supervision.keyboard_mouse_hook_enabled` (the global keyboard/mouse hook) are deliberately separate flags — a user can turn on the milder capability without ever installing the hook. Both default to `False`. The Settings UI gates the hook toggle further, behind a one-time "I understand" checkbox, since it exceeds every other privacy warning already in this app (including the gesture-cursor-control warning).

**Known scope limits, stated plainly.**
- **UAC/elevation boundary**: a non-elevated hook cannot observe keystrokes delivered to an elevated (Administrator) window — a real blind spot for exactly the kind of destructive command (e.g. an elevated shell) the risk trigger is meant to catch.
- **Antivirus/EDR risk**: a global keyboard hook is a textbook keylogger signature; running this feature carries a real risk of the daemon being flagged or quarantined by antivirus or anti-cheat software on the user's machine.
- **Silent hook death**: Windows silently removes a low-level keyboard/mouse hook whose callback takes too long, with no in-process exception raised. `hook_healthy` (surfaced via the `supervision_status` RPC and the Settings panel) is a best-effort liveness signal, not a guarantee — it can only detect that the listener thread itself died, not that the OS quietly unhooked it.
- **Windows-only verified.** macOS requires an explicit Accessibility/Input Monitoring permission grant outside this codebase's control; Linux/Wayland is likely broken since `pynput`'s hook backend relies on X11/Xlib. Neither was exercised in this pass.
- No per-application context for keystroke or OCR matches — this is flat, content-only pattern matching, false positives included.
- Not verified against a live daemon with the real OS-level hook installed in this pass — the engine's trigger/cooldown logic and the hook's buffer/privacy-boundary behavior are covered by unit tests with fakes (mirroring `test_narrator.py`'s pattern), and the frontend pieces were verified live in-browser (the panel's toggles, the "I understand" gate, and the dismiss-only dialog all render and behave correctly), but the actual `pynput` listener installation and a real risky-keystroke round trip need a real Windows session and weren't exercised end-to-end here.

---

## Neural intent research controls

**Threat model.** Neural acquisition adds an untrusted high-rate sensor and a
decoder whose output can be confidently wrong. The boundary assumes a source
may crash, reorder or replay data, forge confidence, reuse an old session,
inject artifacts, race another modality, or try to convert a decoded label
into broader system authority. Biological signal quality is not treated as an
authentication factor, and repeating a neural choice is never user approval.

**Separate process and credential.** `pilot-neurod` owns acquisition, signal
quality, calibration, decoding, and optional raw recording. The daemon creates
a distinct random sidecar token and derives a domain-separated HMAC key for
intent envelopes. The UI credential is never shared. Only one sidecar may be
connected, and its RPC allow-list contains status/connect, calibration result,
observation, preview submission, disarm, and stimulus-marker read. It cannot
arm, commit, approve, execute, store credentials, change configuration, or
call ordinary Heliox methods. Disconnecting it immediately disarms the active
neural session.

Transport is not accepted as evidence provenance. Every new neural descriptor
also carries `evidence_kind`. Playback is required to identify as recorded EEG,
and both Heliox's generator and BrainFlow board `-1` are required to identify
as synthetic. These constraints prevent a successful simulator, dataset, or
driver test from being surfaced as live brain control.

**Strict, expiring evidence.** `NeuralStreamDescriptorV1` and
`NeuralIntentV1` reject unknown fields, unsupported versions, unbounded values,
NaN/Inf, invalid enums, duplicated artifacts, and inconsistent channel/session
metadata. The gate verifies HMAC, active session, calibration artifact,
pseudonymous subject, state revision, strictly increasing sequence, unique
intent UUID, monotonic evidence window, future skew, freshness, short expiry,
signal quality, artifacts, confidence, class margin, dwell, and armed scope.
Buffers and remembered intent IDs are bounded. Playback timestamps are rebased
to the current monotonic domain; no old recording can retain live authority.

**Independent user authority.** Only the UI role can begin calibration, arm a
scope, write SSVEP stimulus markers, or commit a visible preview. Arming is a
deliberate keyboard/mouse action. Preview and execute are separate APIs with an
800 ms cancellation interval, compare-and-set revision, expiry, and cooldown.
`cancel`, a concurrent voice/gesture cancellation, a stale context, or a
sidecar/source/decoder failure dominates selection. The emergency disarm RPC
is out-of-band so it is not trapped behind a long ordinary request.

**No command strings and no physical authority.** Decoder classes map through
compiled `NeuralGoalRegistry` identifiers. Every safe desktop goal is checked
to be reversible and Tier 0/1; arbitrary targets or parameters never cross the
neural boundary. The `neural` source profile cannot be widened by a caller.
The resolved plan passes world-model assessment before preview and again at
commit, then the ordinary shared executor's schema, deterministic permission,
gateway, durable claim, adapter, audit, and verification layers. Physical
scope always rejects. The sidecar has no destructive approval, root,
filesystem wildcard, process execution, provider secret, or actuator command
authority.

**Concurrency.** One cooperative execution lease covers ordinary effectful
plans from every feature. A neural commit fails closed if an effect already
owns the lease instead of waiting and executing a stale preview. Sensor
acquisition and voice/gesture/gaze cancellation remain responsive. There is no
automatic retry after ambiguous delivery.

**Raw-data privacy.** Raw EEG and feature vectors stay in `neurod` and are not
sent to an LLM or the experience ledger. Recording is disabled unless the user
explicitly grants a bounded purpose, expiry, retention period, and new local
destination. Sample chunks and stimulus markers use independent AES-256-GCM
records; keys live in the OS credential store and recording fails closed when
secure storage is unavailable. Expired files are pruned before another
recording; cleanup failure blocks recording. BIDS/BrainVision export requires
separate consent and never overwrites a destination.

**Audit.** A dedicated append-only HMAC chain links evidence-window metadata,
intent, preview, commit, plan, result, disarm, and stimulus markers. It excludes
raw samples, feature vectors, audio, frames, landmarks, and screen pixels. Its
key is independent of the recording key, UI token, and sidecar token.

**Known limits.** The shipped no-control soak and paired-RPC integration use a
deterministic synthetic source. They do not establish a biological false-
activation rate, cross-session accuracy, comfort, fatigue, or live headset
reliability. Browser/WebView SSVEP markers are daemon-stamped integration
markers, not laboratory-grade hardware triggers. A real OpenBCI/LSL session,
multi-day held-out calibration, human artifact/no-control trials, and physical
keyboard/mouse emergency-disarm exercise are still required before claiming a
physically validated N1-N3 system. N4/N5 physical shadow/pilot authority is not
implemented. See [Neural Intent Research Controls](NEURAL_INTENT.md).

---

## Plugin capability sandbox and marketplace trust

Marketplace approval, package integrity, and runtime authority are separate
checks. A package must be catalog-approved, match every SHA-256 digest, pass
the manifest validator, and verify its local Ed25519 installation signature
before it is eligible to load.

The capability manifest is mandatory and fail-closed. It declares exact
filesystem read/write roots, network domains, process names, credential names,
clipboard directions, camera/microphone access, retention mode/duration, and
destructive authority. Wildcards, traversal, unknown fields, unsafe entry
points, duplicate tool ownership, and installed/catalog capability mismatches
are rejected.

Native Python tools run in one-shot child processes with a scrubbed
environment, only declared credentials, and a 30-second timeout. Default-deny
guards constrain filesystem, network, process, clipboard, and device access.
WASM tools receive path-scoped WASI preopens, explicit environment grants,
bounded memory/runtime, and no network. Native `plugin_call` and reviewed
`wasm_call` remain separate dispatch paths.

A destructive plugin cannot use direct Marketplace execution. It must pass
through the planner, world model, permission checker, source gateway, explicit
approval, durable execution claim, audit, and verification pipeline. The agent
mesh may advertise approved tools as external providers, but never executes
their code directly.

See [Plugin Marketplace](PLUGIN_MARKETPLACE.md) for the publication and
review contract.
