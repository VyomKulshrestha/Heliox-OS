# Heliox OS Architecture

This document describes the current `main` source runtime (package version
0.17.0). It is an architecture contract, not a roadmap. Exact action values live in
`daemon/pilot/actions.py`; exact RPC handlers live in
`daemon/pilot/server.py`.

## System boundaries

Heliox is split into six trust boundaries:

1. **Tauri desktop shell and Svelte UI** collect explicit text, voice, gesture,
   gaze, camera, and settings input. The UI is not the execution authority.
2. **Python daemon** plans, predicts, authorizes, executes, verifies, records,
   and learns from tasks. It binds to localhost and communicates with the UI by
   authenticated WebSocket RPC.
3. **Constrained child runtimes** execute reviewed native and WebAssembly
   plugins. Evolution candidates run in detached Git worktrees inside a
   prebuilt, network-disabled Docker image.
4. **Least-privileged neural sidecar** owns optional synthetic/playback/
   BrainFlow/LSL acquisition, signal quality, calibration, decoding, and
   consented encrypted raw recording. It authenticates with a separate token
   and can send only bounded observations, stimulus reads, and signed intent;
   it cannot arm, commit, execute, approve, or use the UI credential.
5. **Least-privileged local MCP bridge** runs over stdio for an explicitly
   configured MCP host. It authenticates to the loopback daemon with a rotated
   `mcp_local` token and a nine-method RPC allowlist. It cannot call raw
   execution, confirmation, configuration, credential, or neural methods.
   Submitted work enters the normal daemon path and always pauses for visible
   approval in the desktop UI. The public documentation MCP is a separate,
   read-only website endpoint with no local-daemon credential or control path.
6. **Air Handoff receiver** is an opt-in, same-LAN HTTP surface on a separate
   port from daemon JSON-RPC. A paired phone may poll, download, and acknowledge
   only an explicitly dropped transfer addressed to its device ID. It cannot
   inspect plans, invoke actions, approve tasks, or obtain the desktop RPC
   credential. Transfer metadata and bytes remain application-layer encrypted.
   With phone requests turned on it may also post an encrypted request, which
   waits for Run on the computer or, if allowed, starts as a background job
   limited to `PHONE_READ_ONLY_ACTIONS`.

Raw camera frames, audio, hand or face landmarks, screen pixels, and binary
payloads are excluded from the experience and learning stores by default.

## End-to-end task flow

```mermaid
flowchart LR
    Input["Text, voice, gesture, gaze, screen context"] --> Interaction["Observable interaction state"]
    NeuralSource["Synthetic/playback/BrainFlow/LSL"] --> Neurod["neurod: quality, calibration and decode"]
    Neurod --> SignedIntent["Signed, expiring neural intent"]
    SignedIntent --> NeuralGate["Dwell, replay, preview and cancellation gate"]
    NeuralGate --> Interaction
    MCPHost["Local MCP host"] --> MCPBridge["stdio MCP bridge"]
    MCPBridge --> MCPTask["MCP task preview, submit, poll or cancel"]
    MCPTask --> Planner
    Policy --> HandoffDraft["Explicit held screenshot, text, or file snapshot"]
    HandoffDraft --> Phone["One selected paired phone"]
    Interaction --> Ledger["Append-only experience ledger"]
    Ledger --> Context["Temporal context assembler"]
    Context --> Planner["Planner and strategy assignment"]
    Planner --> Prediction["Structured world prediction and optional UI-JEPA"]
    Prediction --> Policy["Deterministic policy, critic, gateway, approval"]
    Policy --> Journal["Durable task journal and execution claim"]
    Journal --> Mesh["Capability-based specialist mesh"]
    Mesh --> Executor["Executor or constrained domain adapter"]
    Executor --> Verify["Environment-state verification"]
    Verify --> Ledger
    Verify --> Adaptive{"Goal complete with evidence?"}
    Adaptive -->|"No; bounded retry"| Context
    Adaptive -->|"Yes"| Result["Result and grounded next suggestions"]
    Ledger --> Learning["Verified online adaptation"]
    Ledger --> Replay["Trace replay and evaluation"]
    Replay --> Strategy["Shadow strategy optimization"]
```

Typed commands and voice commands enter this same path. Long-running browser
and desktop goals may repeat the observation, planning, execution, and
verification segment for at most six rounds per step. The loop stops on
verified completion, a repeated no-progress plan, a denied safety gate,
cancellation, or the round limit.

The ordinary action path is sequential. Parallel branches are allowed only
when a caller explicitly attests that they are independent; fan-out,
delegation depth, cancellation, and resource budgets remain bounded.

All ordinary side effects also share one cooperative execution lease. Neural
acquisition, voice, gesture, gaze, and cancellation remain responsive while an
effect is running. A neural commit does not queue behind another effect and
later execute from a stale preview; it fails closed and must be deliberately
selected again.

Bounded read-only status intents have deterministic local plans. The
`system_health_review` action collects fresh CPU, memory, disk, battery, and
running-process evidence through `psutil`, formats the two most important
observations, and returns a prioritized recommendation without an LLM call or
an OS mutation. It still enters the normal permission, routing, execution,
verification, and result contracts.

### Local MCP task lifecycle

`pilot.mcp_server` uses the official Python MCP SDK over stdio and translates
seven tools into nine allowlisted daemon RPC methods. A submit call returns a
durable task identifier immediately; it never reports submission as execution
success. The host polls status until success, failure, cancellation, or another
terminal state. Task status and cancellation are limited to tasks whose durable
owner is `mcp-local`.

An optional host `request_id` binds retries to the first durable task for that
session and input. Reusing it with different input is rejected. The tool schema
bounds input and identifiers, and the bridge accepts only an unambiguous
loopback daemon URL.

MCP task preview is advisory and side-effect free. Submission replans from
current state and forces every proposed action through the existing visible
confirmation dialog. There is no MCP confirmation primitive, so the calling
model cannot authorize its own effects. Cancellation also resolves a waiting
approval as denied, avoiding an orphaned five-minute confirmation wait.

### Air Handoff lifecycle

Air Handoff is disabled by default. Enabling it starts a dedicated receiver on
the configured high port. A five-minute QR offer carries a high-entropy pairing
secret in the URL fragment, so the secret is not sent as an HTTP request. The
phone and daemon authenticate an ephemeral X25519 exchange and derive keys with
HKDF. The daemon retains its copy of each device secret through the OS keyring;
the browser receiver keeps its credential in that browser's local storage until
the user selects **Forget**. The HTTP receiver is therefore limited to a trusted
LAN; application-layer encryption protects transfer metadata and content but
does not turn the browser bootstrap into a publicly trusted HTTPS origin.

The user then explicitly holds a screenshot, bounded text value, or immutable
snapshot of a selected file. A drop names exactly one paired device, encrypts
metadata and payload with AES-GCM for that device, and expires after ten
minutes. Timestamped, nonce-bound HMAC requests reject replays. Revocation,
acknowledgement, cancellation, expiry, size limits, restrictive browser headers,
and file snapshotting are enforced by the receiver. Gesture control is one-shot
and must be armed in the desktop UI: fist holds, palm/palm-push drops, and
palm-pull cancels; ordinary gesture mappings are otherwise unchanged.

## Intelligence and reliability layers

### 1. Unified experience ledger

`pilot.intelligence.experience` records typed, schema-versioned, append-only
events for observations, intents, plans, predictions, approvals, actions,
verification, corrections, suggestions, learning, and terminal outcomes.
Events carry session, task, user, causal-parent, provenance, confidence, and
privacy metadata. Action idempotency keys prevent a retry from becoming a
second training event or a second side effect. Of what is in front it keeps the
app's name, which the online learner counts, and never a window's title. The
person can remove those names in Settings > Your data ("Apps and windows Heliox
noted"); nothing else in the ledger can be changed or deleted.

### 2. Trace replay and evaluation

The evaluation harness exports portable traces and replays them without calling
a model or touching the operating system. It grades actual outcome, safety,
latency, efficiency, and interaction quality. Environment probes and required
state assertions prevent a successful-looking chat response from passing when
the machine state is wrong.

### 3. Durable agent loop

The SQLite task journal persists queued, planning, approval, execution,
verification, interrupted, partial, cancelled, failed, superseded, and
succeeded states. Hashed resume capabilities, durable approvals, optimistic
versions, and per-action execution claims support reconnect and restart
recovery. An interrupted or expired claim is marked uncertain and reconciled;
it is never silently repeated.

The frontend tracks a connection epoch. When the daemon reconnects it rejects
stale pending RPC promises, re-authenticates, and reloads daemon-backed feature
stores so panels do not remain permanently unavailable. A resumed durable task
preserves its real terminal status: failed or interrupted actions cannot be
relabelled as successful, and planning text is never used as a failure result.

### 4. Temporal context and memory

Memory is separated into working, episodic, semantic, and time-bounded fact
layers. Facts retain evidence, provenance, confidence, validity windows,
contradiction history, and retraction state. The context assembler ranks
eligible items by relevance, recency, confidence, provenance, scope utility,
and outcome utility under a strict token budget. Recency decays with age:
facts fall toward 35% weight over roughly 45 days and episodes toward 25% over
roughly 21 days, and legacy semantic-history recall uses the episode curve.
Selection then uses maximal marginal relevance (relevance weight 0.7), so a
task recorded ten times does not crowd out other memories, and an item sharing
85% or more of its terms with one already chosen is dropped as a duplicate.
Temporal episodes are marked as verified outcomes only after a passing
postcondition verifier and task completion. A verified action round in an
unfinished interactive task remains lower-trust progress; the terminal episode
is written only after a fresh observation accepts a goal-complete claim that
quotes literal screen evidence. Such semantic claims stay model-synthesis
memory; only deterministic checks such as an exact-text request matching the
fresh editable field can promote a terminal outcome to verified. Successful
tool calls without that check remain lower-trust and are ranked accordingly.
This conservative validation boundary is consistent with MAGE's Maintain
operation, without adopting its hierarchical execution tree
([paper](https://arxiv.org/abs/2606.06090)).

A new chat receives the durable user model and relevant memories, not an
unbounded transcript dump. Memory is advisory: it cannot grant permission or
substitute for current-state observation.

During an autonomous task, each observe/plan round refreshes retrieval from the
stable task goal, bounded current screen evidence, and the last two progress
notes. The task sent to the planner remains unchanged, and retrieved content is
explicitly reference-only; screen OCR and target editable text are not copied
into the retrieval query.
This inference-time working-memory refresh follows the phase-aware direction
of [HyMEM](https://aclanthology.org/2026.findings-acl.549/) without adopting
its VLM pipeline or making a model-parity claim. Retrieval uses Heliox's local
memory stores and existing token budget, not an additional model call. Keeping
the execution summary separate from model reasoning is also consistent with
[UI-Copilot's memory-decoupling approach](https://aclanthology.org/2026.acl-long.904/);
Heliox does not adopt its learned policy or claim its benchmark results.

### 5. Companion and interruption coordination

One priority coordinator owns narration, risk warnings, approval speech,
failures, final answers, proactive suggestions, voice replies, and user
barge-in. Only one voice speaks at once. Higher-priority speech preempts lower
priority speech, duplicates are suppressed, and user speech takes ownership of
the channel while the person is talking.

Before interactive execution, the independent companion can review the plan
against a fresh, bounded text summary of the current screen. This summary is
untrusted observation, not an instruction or approval; stale captures and
private learned-persona context are not passed through this review path. The
normal permission, confirmation, and verification gates remain authoritative.

The review holds the person up only where its answer can still prevent harm
(`pilot.agents.review_timing`). A plan of reads, of steps with nothing at stake
(a level, the window or tab in front, a page loaded by address:
`pilot.agents.step_stakes`), and of writes, copies and moves
of single files inside the person's home folder, whose earlier state the undo
journal will keep (undo on, what they replace within the task's undo limit, a move
on one drive), runs at once and is reviewed beside its run; a concern arrives
afterwards as a remark in the window. If the journal then cannot keep its copy,
the executor stops that write before it changes anything. A plan that shows an
approval card anyway is reviewed while the card is open, and a STOP or REVISE
still holds once the person approves. Any other plan waits for the review for at
most 4 s, and a review that does not answer makes it ask the person first: a
failed review is never read as approval.

The daemon coordinator covers autonomous completion, cognitive warnings,
continuous voice, and frontend speech RPCs. Browser speech synthesis is a
fallback, not a second narrator.

Pocket and Kokoro synthesis runs in a separate local worker process instead of
loading model runtimes into the control daemon. The worker is reused within a
10-second speech burst so follow-up narration stays responsive, then exits and
releases its PyTorch/CUDA mappings. This keeps the control daemon responsive
before and after speech; the ordinary speech-engine fallback path still applies
if the worker cannot load or synthesize.

`pilot.system.interaction.InteractionRuntime` exposes one state machine for
text and voice: idle, listening, understanding, planning, awaiting approval,
acting, verifying, correcting, speaking, and terminal states. Voice uses the
same `execute` handler as typed input rather than a second planner/executor
implementation. Barge-in stops current speech; speech received while a task is
active becomes an out-of-band correction that cancels the current step and
replans without repeating already verified actions.

Continuous conversation is explicit and bounded. While the listener is on,
complete utterances are eligible for routing without a wake phrase, and a
30-second follow-up window opens after speech completes. The listener is
suppressed while Heliox itself speaks so TTS cannot become a new command.

Recognition uses Faster-Whisper when available, with OpenAI Whisper as the
local fallback. The default `small` model balances desktop latency and
accuracy; users can select the engine, model, and language. The recognisers and
the end-of-turn model run in one process of their own
(`pilot.system.asr_worker`), which the daemon starts when the first model is
needed and which ends with the daemon. A crash in their native libraries costs
the sentence being read; the process is started again once, then stays stopped
until the person asks (`pilot.system.asr_process`). Endpointing keeps a
short pre-roll and derives a bounded speech threshold from recent ambient
audio, reducing clipped first syllables and fixed-threshold failures. Settings
also exposes a one-utterance microphone test whose transcript is consumed by
the listener before wake-word, workflow, or command dispatch.

### Model adapters and terminal results

The model router supports local Ollama plus native Gemini and Claude adapters.
OpenAI, OpenRouter, and Meta use the shared OpenAI-compatible chat-completions
adapter. OpenRouter defaults to `openrouter/auto`, accepts an exact catalog
model ID, and exposes DeepSeek V4 Pro and the latest V4 Flash alias in the UI.
API keys are retrieved from the operating-system credential store; provider
authentication, credit, rate-limit, timeout, and service errors are redacted
before they reach the UI.

The separate `subscription` adapter delegates authentication and inference to
an installed official Codex or Claude Code CLI. Heliox never parses or copies
the CLI's OAuth state. Each inference starts in a fresh sterile directory:
Codex is ephemeral with user config/rules ignored and a read-only sandbox;
Claude disables tools, browser integration, slash commands, and session
persistence. Any emitted tool activity is rejected. The returned text still
passes through the ordinary Planner schema, deterministic policy, approval,
Executor, and Verifier; a coding-agent subscription is model access, not a
second execution authority.

Subscription requests reuse the exact-response cache, deduplicate repeated
system content, cap serialized context, and expose provider-reported cached and
uncached token usage separately from the Heliox prompt estimate. Cache hits
record zero provider usage. Calls are stored under a `subscription:*` provider
key with zero estimated API-dollar cost, while per-task token caps still apply.

`pilot/models/task_cost.py` keeps one running total per request. The budget tracker adds every model call made for the
request to it: planning, reviews, steps, repairs, and what Heliox learns after the reply. The plan and the approval
card show that total and, once 5 earlier tasks with the same models and the same number of steps that call a model have
finished, the range those cost. With fewer, the card says there is no estimate yet.

A person can limit one task in dollars on its plan or approval card, and set a default in Settings, under
Budget & Limits (`model.default_task_cap_usd`, 0 for off). The model router checks the limit before each call. At the
limit an interactive task pauses and asks; only an amount or a click in the window's dialog lets it go on, never a spoken yes, a
gesture, a model's reply or a job. A review with a time limit, and work after the reply, is refused its call instead of
asking. Schedules, triggers, phone requests and workflows use the default limit and stop there. A limit the person sets
for a task replaces `max_usd_per_task` for that task; the monthly limit and the token limits still apply. The signed
receipt records the total, the limit, and each pause with its answer.

`benchmarks/subscription_planning_suite.py` runs
fixed, side-effect-free plan evaluations and never validates, approves, or
executes the proposed actions.

Only an explicit `success` terminal status renders as a result. Partial,
blocked, and failed work renders as an error; cancellation, interruption, and
live replanning render as neutral system states. Complex cloud planning has a
bounded 35-second generation budget, while deterministic local status paths do
not wait for model-provider advisory work.
For successful state-changing actions, terminal wording distinguishes a
reported executor success from an independently observed postcondition.
Unobserved effects retain a visible caveat rather than being called verified;
read-only result data is not treated as a state-changing postcondition.

### 6. Hybrid world model

The world-model contract predicts a candidate action's expected state, effects,
uncertainty, evidence, sources, and model version. It combines:

- deterministic policy;
- structured OS, filesystem, process, package, service, browser, and UI
  transition prediction;
- calibrated learned disk/process impact, execution-callback failure history,
  and verified per-action transition caution when evidence is sufficient;
- an optional action-conditioned UI-JEPA embedding predictor.

The optional JEPA path stays unavailable when compatible weights are not
staged. Its exact ordered action vocabulary and finite tensor shapes must match
the running build before it loads. Legacy action-type-only artifacts stay
shadow-only: click gating additionally requires a versioned two-coordinate
geometry head and fresh screen bounds. Non-pointer predictions remain shadow-only.
The artifact also needs sufficient samples, bounded validation error, and
gating validation. Offline evaluation pairs predictions with observed outcomes and
reports risk calibration, false negatives, transition fidelity, uncertainty,
and latency. Learned evidence may interrupt or add confirmation but can never
remove a deterministic warning or grant authority.

The camera temporal verifier follows the same rule: MediaPipe must first prove
a reliable hand exists; temporal evidence is bound to one gesture candidate and
can only reduce or reject it. A lost/rejected hand clears raw motion history so
reacquisition cannot inherit a prior swipe, circle, push, or cursor trail. Gaze
is separately quality-gated for finite eye geometry, blinks, head turn, eye
agreement, and temporal region stability, then remains passive fusion context;
it never creates an action.

### 7. Verified continuous learning

The River-based online learner consumes only newly inserted ledger events. It
learns suggestion relevance from explicit feedback, transition reliability
only when a non-dry-run executor callback is followed by a matching,
independently observed action postcondition, and coarse routines from
privacy-preserving application/time features. Unsupported actions and older
verification records without per-action observation evidence do not supply
transition labels. Evidence from distinct plans for the same action type and
invocation source is required before promotion. The session plan risk gate uses the
resolved executor source and can apply a promoted low-success estimate only to
add caution. Other risk paths without an explicit source remain at their
existing deterministic and outcome-history assessments.

The outcome history (`pilot.security.outcome_evidence`) gives every finished step
one outcome: failed and changed nothing, failed and possibly half done, reported
success and its check found a mismatch, undone by the person, verified, approved
by the person, or unchecked. Only the harmful ones (half done, mismatch, undone)
may add an approval, and only for the same action in the same place (the folder a
file lands in, a site, a repository), with at least two of them, outweighing the
verified runs and approvals there, fading with a three-day half-life. The card
then says what happened in plain words ("The last two copies into this folder
ended with a different file than the source."). Failures that changed nothing
never add an approval. The history lives in memory for the daemon's lifetime.

Bounded replay and ADWIN drift detection decay obsolete behavior. Resetting the
learner creates a checkpoint without rewriting the immutable audit ledger.
Learning can rank suggestions and context, but cannot execute actions, browse
for training data, or weaken policy.

### 8. Strategy evolution

GEPA-style reflection proposes bounded planner, tool-description, recovery,
context, suggestion, and decomposition candidates. Candidates are inert while
they move through isolated replay, safety and regression evaluation, shadow
mode, consented canary, and exact-ID administrator promotion.

At least three matching replay scenarios, 10 non-regressing shadow samples,
five non-regressing canary samples, and zero safety incidents are required.
Automatic promotion is disabled, and rollback restores the prior assignment or
the shipped baseline.

### 9. Capability and plugin security

Marketplace manifests declare exact filesystem roots, network domains,
processes, credentials, clipboard directions, devices, retention, and
destructive authority. Catalog hashes, Ed25519 package signatures, manifest
validation, and installed-manifest equality are prerequisites.

Native Python plugins run in one-shot constrained child processes with a
scrubbed environment and only declared credentials. WebAssembly plugins receive
path-scoped WASI preopens, explicit environment grants, bounded memory and
runtime, and no network by default. Native `plugin_call` and reviewed
`wasm_call` remain distinct execution paths. Destructive plugin tools can run only
through the guarded planner and approval path.

### 10. Evolutionary engineering harness

The improvement harness generates multiple inert patch candidates from a
recorded base commit. Candidates are applied only in detached worktrees and
evaluated in the reviewed `heliox-evolution-runner:0.10.0` image with networking
disabled, a read-only root filesystem, dropped Linux capabilities,
`no-new-privileges`, bounded CPU/memory/PIDs, and no inherited credentials.

There is no host-process fallback or automatic image pull. The harness cannot
modify the installed application, push, release, access release credentials, or
promote code. An exact candidate ID creates evidence for external human review.

### 11. Specialist agent mesh

The daemon registers 21 concrete specialists across 20 gateway roles:

| Domain | Specialists |
|--------|-------------|
| OS and desktop | System, File Operations, Package Management, Service Management, Desktop Automation |
| Development and automation | Code, Git, Workflow Automation |
| Web and integration | Web, Network, Integration, Plugin Runtime |
| Communication | Communication, Email, Calendar, RSS |
| Perception and retrieval | Vision, Monitor, Forensics, Semantic Search |
| Remote systems | SSH |

Communication and Email intentionally share the `comm_agent` gateway identity
but retain distinct provider identities. Provider selection uses exact
capability contracts and callback-observed success and latency with a Bayesian
prior. Narrower scope breaks a quality tie; self-reported quality does not.

Every specialist has action, confirmation, gateway, resource, token, action,
latency, and concurrency contracts. Delegation has maximum depth 3 and fan-out
4, rejects cycles, shares cancellation, and carries bounded context references
and partial results.

Model-produced decompositions are separately validated before any specialist
runs. Unknown, self, or duplicate dependencies, unsupported specialist labels,
invalid complexity, excessive fan-out, cycles, and deadlocks fail closed. If a
prerequisite fails, dependent subtasks are marked skipped rather than
force-scheduled. Successful prerequisite outputs are passed to dependent
subtasks as bounded, untrusted data rather than new instructions. Ordinary
action order remains sequential; only explicitly attested independent plans
enter the bounded parallel API. Additional user requests may wait in the
durable interactive queue, but only one interactive desktop task controls the
shared confirmation and cancellation slot at a time. The task state is
journaled, but the in-process queue is not automatically restored: pending
work is marked interrupted on daemon restart instead of silently replaying.

The mesh exposes approved plugin tools as guarded external providers for
diagnostics, but does not execute plugin code directly. Plugin calls remain
behind the capability broker and planner approval path.

### 12. Assistance co-adaptation (interaction world model)

The hybrid world model above predicts what an action does to the machine. The
co-adaptation model in `daemon/pilot/coadaptation` predicts what a way of
helping does to the person: for each assistance variant (accept the click,
enlarge the target, add a confirm step, wait for another try, ask which item
was meant, suggest another input) it predicts completion, corrections,
unintended activations, time and rated burden for this person today. Physics
priors (Fitts-style timing, endpoint scatter) are updated per person with
filters that forget over days and sessions, practice and switching-cost terms
represent the person adapting to the interface, and a CUSUM alarm detects drift.

A constrained policy chooses among the variants the person's explicit rules
allow, logs exact propensities for off-policy evaluation, and never commits an
ambiguous selection by guessing: only the person's own "always select exactly
what I click" rule can. It runs only inside the consented selection study in
Heliox's own window and changes presentation only. It has no path to
`confirm`, execution, cursor commands, the gateway or the risk gate, and an
import-boundary test keeps the core free of authority modules. The core
(`pilot.coadaptation.core`, stdlib and numpy) is also the basis of a small SDK
for assisted selection in host-rendered menus. See
[COADAPTATION.md](COADAPTATION.md) for the model, consent and evidence status.

## Action execution and coverage

`ActionType` declares 162 actions. Startup builds the provider index and the
`agent_mesh_status` RPC reports registered actions, available actions, coverage,
and exact uncovered names. The current contract is 162/162 with zero uncovered
routes.

Most specialists filter a sub-plan and use the shared `Executor`, preserving
validation, Agent Gateway policy, learned-risk checks, audit, approval,
idempotency, cancellation, and verification. Calendar, Email, and SSH use
dedicated adapters with hard domain restrictions. A declared
`AgentCapability` describes routing and resource scope; it is not by itself an
operating-system sandbox.

Sent mail and calendar changes are read back over a new session
(`pilot/agents/postconditions/mail_calendar.py`). A sent message or reply is
looked for by its Message-ID in the sender's Sent folder over IMAP, so reading
mail must be set up in Settings (IMAP host, user name and app password) for the
account that sends; without it a send stays an SMTP receipt and is reported as
not verified. The Sent folder is the one the server marks `\Sent`, else one with
a usual name; for a server that marks none, set `sent_mailbox` in the `[email]`
section of `config.toml`. A created or deleted event is looked up by its UID
with a fresh CalDAV client.

### Adaptive browser and desktop execution

`AutonomousExecutor` and durable voice/gesture workflows share a bounded
observe → act → verify loop for interactive applications. Each round refreshes
screen context, asks the planner for only the next grounded action or tightly
coupled pair, executes through the normal security path, and verifies the real
environment before continuing. An empty plan is successful only when it
contains an explicit completion claim backed by fresh evidence; exact-text
goals are checked case-sensitively against freshly read editable content,
not a matching window title or metadata description. If the target's editable
content cannot be read, Heliox does not mark an exact-text goal complete.
After an interactive action, the active task may also request a fresh local OCR
read (12-second timeout to cover a cold OCR model, at most 1,600 characters) to
ground its next plan. Recognized text is untrusted screen data and may be sent
to the selected model provider in that task's prompt; it is not stored in the
periodic screen buffer or accepted as exact-text completion proof. The idle
screen monitor does not run OCR, and a missing OCR backend is not installed
during observation. Turning screen vision off also prevents active-task OCR
and blocks subsequent autonomous desktop actions until it is enabled again.

An optional recorded-workflow store observes successfully executed,
single-action Heliox steps after the normal gates. With separate consent, a
temporary desktop input hook also captures manual clicks, scrolls, and
text-entry placeholders without retaining typed characters. Both sources are
off after startup; the user explicitly starts and stops them from Settings. Allowlisted structured
steps become a reviewable recipe, and replay/scheduling submits that recipe
back through the guarded autonomous loop rather than executing a privileged
macro. A separate opt-in before/after 16×16 screen-feature path remains local,
AES-GCM encrypted with an OS-keyring key, and never appears in planner or RPC
workflow responses. See [Recorded workflows](RECORDED_WORKFLOWS.md) for
privacy and replay limits.

UI coordinates must come from a current element-detection result. A placeholder
`(0, 0)` click is resolved through `screen_detect_elements`; a missing or
ambiguous target fails instead of guessing. Three repeats of the same plan and
screen fingerprint stop the loop as no progress.

Native application control carries a target-window identity across rounds.
Before foreground mouse or keyboard input, Heliox re-acquires that window;
background text entry includes `KeyboardParams.window_title` and fails if the
target cannot be focused or its editable text cannot be verified. Application
launch is platform-specific and fail-closed: Windows resolves Start-menu,
App-Paths, PATH, and registered apps; macOS uses Launch Services through
`open -a`; Linux accepts a PATH executable or a verified `gtk-launch` desktop
entry. No launcher reports success merely because a shell command was issued.

### How often Heliox looks at the screen

Heliox looks at nothing by itself until you have chosen which apps it may read (the first-run screen asks, and
Settings > Live companion changes it), nor after you choose "None for now": it does not even ask the system which window
is in front. What follows applies once a choice allows it.

While you are active, Heliox takes a picture of the screen every 3 seconds (the Capture Interval in Settings).
After a minute with no input and nothing new, the interval doubles with each unchanged look, up to 30 seconds, and
the first key, pointer movement, change of window or request it is told of brings it back within about a second. While the computer is
locked, the display is off, or an app Heliox may not read is in front, it takes no picture at all.

What each reader does with what it captures:

- Screen awareness shrinks the picture of the screen to 64 by 64 in memory, compares it with the one before and keeps
  only whether something changed, and the shrunk picture until the next comparison. A 16 by 16 reduction goes to the
  world model on this computer only when every window on the screen is known and may be read. On Wayland, and on macOS
  without the `macos` extra, that cannot be known and it is not passed on. No picture stays on disk: a system tool that
  needs a file writes it to a folder of its own, which is removed after each look.
- Live's screen reader and supervision's read the window in front alone (on Linux as
  [Platform support](PLATFORM_SUPPORT.md) says). Supervision keeps the name of the rule that matched and the scores,
  never the text.
- The planner's request holds the name and title of the window in front and the names of the last few apps, as far as
  your choice allows them. It goes to the model you chose: to the provider with a cloud model; with a local one it stays
  on this computer, unless a cloud provider you also set answers in its place.
- A request that means the window in front without naming it ("close this window", "what is this page") gets one look
  at that window's name and title when Heliox does not follow it by itself. Only that request is told, and nothing of it
  is kept (`ScreenVisionAgent.look_for_request`). "What app am I in?" is answered in code from such a look ("You're in
  Word."), with no model; when the look fails the reply says that Heliox couldn't look. A question about the window that
  the talk model answers gets the app's name, never the title. Only the person at this computer, typing or speaking,
  gets a look: a request from another program or a trigger does not.
- A task you asked for learns which app is in front. For an app on the "never" list it learns the name and nothing
  else: no title and no picture. Its text of the screen comes from the window in front alone while such an app has a
  window on the screen, and is left out where one window cannot be pictured. Wayland does not say which windows are
  there, so a task reads the whole screen there.

Every loop that looks at the screen by itself follows this one rule (`pilot.system.screen_pace`): screen awareness,
Live, the periodic screen read of supervision, and the samples of a recording you started. The activity timeline has
no loop of its own; it takes the window names from screen awareness. A look that a task you asked for needs is taken
when the task needs it, whatever you chose (`ScreenVisionAgent.observe_now` and `read_visible_text_now`, and the reads
inside a plan's steps). What such a look saw in an app Heliox may not read by itself goes to that task alone.

The table is computed from the rule, not measured, by `daemon/tests/test_screen_pace.py`, which also checks these
figures. It counts looks in an hour that starts with the last input, on a screen where nothing changes. "No idle
time" is a system that does not tell programs when the last input was.

| Loop | Interval while active | Looks in an idle hour before this rule | Now, on mains | Now, on battery | Now, no idle time | Longest wait, on mains | Longest wait, on battery | Longest wait, no idle time |
|---|---|---|---|---|---|---|---|---|
| Screen awareness | 3 s | 1,200 | 140 | 82 | 316 | 30 s | 60 s | 12 s |
| Live, the field being typed in | 0.6 s | 6,000 | 692 | 398 | 6,000 | 6 s | 12 s | 0.6 s |
| Live, reading the screen (OCR) | 5 s | 720 | 85 | 73 | 190 | 50 s | 60 s | 20 s |
| Supervision, reading the screen (OCR) | 8 s | 450 | 69 | 69 | 119 | 60 s | 60 s | 32 s |

The longest wait is the worst case for noticing something that changes on a screen nobody has touched for at least a
minute. It is the loop's interval times `CEILING_TIMES` (10), `BATTERY_CEILING_TIMES` (20) or, with no idle time,
`NO_SIGN_CEILING_TIMES` (4), and never more than `CEILING_SECONDS` (60). On battery the wait is longer because each
look costs charge and nobody is at the computer. Live asks whether to read the screen only when it looks, so its
screen read can come one Live look later: at most 56.2 s on mains, 72.2 s on battery and 20.8 s with no idle time,
from the ceilings and `TICK_SECONDS` (0.2).

Live is not slower for a person who is typing. Its interval stays 0.6 seconds until a minute has passed with no input.
After that it checks for input every 0.6 seconds, so the first key after a pause is noticed as soon as it was before,
and with no idle time to go by, its read of the field never slows down. The samples of a recording go from 0.2 to at
most 0.6 seconds apart, so the one before a click is still fresh enough to use.

While a loop has slowed down, it checks for signs of activity once a second (`SIGN_SECONDS`) without looking at the
screen; while the screen is locked or off, every two seconds (`STOPPED_SECONDS`). The signs say when something
happened and never what: no key, text or title is read for them. [Platform support](PLATFORM_SUPPORT.md) lists what
each system can tell.

### Neural intent research boundary

The optional `pilot-neurod` process is an acquisition and decoder gateway, not
an agent or executor. It supports bounded synthetic, `.npz` playback,
BrainFlow, and named local LSL sources. A subject-calibrated SSVEP baseline
emits only `cancel`, `focus_left`, `focus_right`, `select`, or a compiled safe
goal identifier. Unknown fields, invalid hashes/signatures, NaN/Inf, stale or
future windows, reordered sequences, replayed intent IDs, mismatched sessions
or calibration, poor quality, artifacts, insufficient dwell/confidence/margin,
and source/decoder crashes fail closed.

The UI is the independent authority for calibration start, arming, stimulus
markers, commit, approval, and emergency disarm. A preview has an 800 ms cancel
interval, short expiry, compare-and-set revision, and post-commit cooldown.
Voice or gesture cancellation dominates selection. The resolved canonical
goal—not raw EEG—is evaluated by the OS world model before preview and again
before execution.

`NeuralStreamDescriptorV1.evidence_kind` separates transport from evidence:
`synthetic`, `recorded_eeg`, `live_eeg`, or legacy `unknown`. Validation forbids
playback from claiming live EEG and forbids BrainFlow board `-1` from claiming
live evidence. The separate no-hardware benchmark harness exercises the real
BrainFlow synthetic board and MNE CSP/LDA on PhysioNet EEGBCI recordings; its
held-run predictions reach only the bounded navigation-preview vocabulary.

Dedicated neural UI navigation has no OS side effect. Safe desktop mode maps
through `NeuralGoalRegistry`, whose shipped entries are reversible Tier 0/1
status, calculator, and local-notification actions. The UI may also stage an
explicit text-authored goal under a daemon-owned UUID. Neural focus/select can
launch that exact staged goal through the autonomous decomposer and specialist
orchestrator; the sidecar cannot author or alter it. The autonomous gateway,
normal permission and confirmation policy, durable claim, adapter, audit, and
verification remain authoritative. Physical control, destructive approval,
free-form thought decoding, arbitrary neural command text, and provider
credentials are unavailable.

Raw samples stay inside `neurod` unless a user grants explicit purpose-bound
recording consent. `.neeg` chunks and stimulus markers use AES-256-GCM with a
key in the OS credential store, bounded retention, no overwrite, and optional
separately-consented BIDS/BrainVision export. The daemon audit stores bounded
window/intent/preview/plan/result provenance, never samples or feature vectors.

See [Neural Intent Research Controls](NEURAL_INTENT.md) for the state machine,
source commands, current N0-N3 evidence, and unimplemented N4/N5 boundaries.

## Security decision order

An action is allowed to reach a side-effect adapter only after the applicable
checks:

1. schema and parameter validation;
2. deterministic permission tier and irreversible-action classification;
3. world-model and destructive-critic caution;
4. source-scoped Agent Gateway floor and deny list;
5. explicit user approval when required;
6. snapshot fail-closed check when required;
7. durable execution claim;
8. adapter-level allowlists or plugin capabilities;
9. post-action environment verification and audit.

Per-task scope overrides can only narrow a shipped gateway profile, and an action
family a profile does not list is treated as read-only. No learned model, memory,
plugin, strategy candidate, or specialist may widen authority. An approval that is
not answered, or whose reply never reaches the window, expires; a plan resumed
after a restart runs only its approved actions. Assistance co-adaptation sits
outside this order: it changes how the study presents targets and never reaches
an adapter.

Around step 8, the undo journal (`pilot/workflows/undo_journal.py`) records how
to reverse each file write, move, copy or delete and each clipboard write. The
compensation comes from the action type, never from a model. Undoing a task is a
separate, confirmed RPC that restores those recorded copies newest first, skips
anything changed since, and never reaches the planner or an adapter.

When a task that ran actions ends, `pilot/workflows/task_receipts.py` writes an
Ed25519-signed receipt chained to the previous one; it records parameters and
outputs only as hashes. `pilot/workflows/activity_timeline.py` (opt-in) receives
each (app, window title) observation from the screen-awareness loop and answers
timeline questions in code before they would reach the planner.

## Persistent state

All state is local unless the user explicitly configures an external service:

| State | Purpose |
|-------|---------|
| Experience ledger | Immutable causal intelligence events |
| Task journal | Durable lifecycle, approvals, and action claims |
| Temporal memory | Evidence-backed working, episodic, semantic, and temporal facts |
| Agent mesh database | Verified provider outcomes and routing quality |
| Local chat sessions | Per-chat transcript and active-task metadata in frontend local storage |
| Online learning state | Replay buffer, drift state, and promoted adaptation |
| Strategy archive | Inert candidates, evaluations, assignments, and rollback |
| Evolution archive/worktrees | Isolated engineering candidates and evidence |
| Permission and gateway audit stores | Independent tamper-evident decision chains |
| Neural intent audit | HMAC-chained window, intent, preview, commit, plan, result, disarm, and marker provenance without raw EEG |
| Consented neural recordings | Purpose-bound encrypted local `.neeg` files with expiry and optional BIDS export; absent by default |
| Co-adaptation study store | `co_adaptation.db`: per-participant AES-256-GCM rows keyed in the OS keyring, purpose-bound consent with expiry, erased with the key on revoke; absent by default |
| Co-adaptation rules | `co_adaptation_preferences.json`: the person's explicit assistance rules (never written by learning) |

API keys live in the operating-system credential store, not in these databases.

## Extension invariants

An agent, action, plugin, model, or strategy is incomplete until it has:

- a validated schema and explicit authority contract;
- a concrete provider or constrained runtime;
- cancellation and terminal-result behavior;
- ledger and audit coverage;
- outcome-based verification;
- replay and negative-path tests;
- user-visible status that reports unavailable or fallback states honestly.

See [SECURITY_DESIGN.md](SECURITY_DESIGN.md), [IPC_MESSAGE_FORMATS.md](../IPC_MESSAGE_FORMATS.md),
[AGENT_DEVELOPMENT_GUIDE.md](../AGENT_DEVELOPMENT_GUIDE.md), and
[PLUGIN_MARKETPLACE.md](PLUGIN_MARKETPLACE.md) for the detailed contracts.
