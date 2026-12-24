# Heliox OS — IPC Message Formats

The Heliox OS UI and daemon communicate over a local WebSocket using the [JSON-RPC 2.0](https://www.jsonrpc.org/specification) protocol.

## Protocol Overview

| Property | Value |
|----------|-------|
| Transport | WebSocket |
| URL | `ws://127.0.0.1:8785` |
| Encoding | JSON-RPC 2.0 |
| Request timeout | 5 minutes |
| Reconnect interval | 3 seconds (auto-reconnect on close) |

The daemon currently registers **348 WebSocket RPC methods**. That is the API
surface count, not the action catalog: Heliox exposes **162 action
types** through the guarded planner/executor system. This document names every
registered RPC method; grouped tables are used where several methods share one
contract.

### Envelope formats

**Request** (UI → Daemon):
```json
{ "jsonrpc": "2.0", "method": "...", "params": {}, "id": 1 }
```

**Response** (Daemon → UI, matched by `id`):
```json
{ "jsonrpc": "2.0", "result": {}, "id": 1 }
```

**Error response**:
```json
{ "jsonrpc": "2.0", "error": { "code": -32601, "message": "Method not found: foo" }, "id": 1 }
```

**Notification** (Daemon → UI broadcast, no `id`, no response expected):
```json
{ "jsonrpc": "2.0", "method": "...", "params": {} }
```

Standard JSON-RPC error codes: `-32700` parse error, `-32600` invalid request, `-32601` method not found, `-32603` internal error.
`-32000`: Heliox could not finish starting (the message says why), or a request waited ten minutes for start-up.
`-32010`: the disk is full, the data folder is read-only, or the drive reports errors. The message is the plain
sentence to show, and `data` is `{ "storage_problem": true, "kind": "full" | "read_only" | "io_error" }`.
`execute` and `resume_task` answer such a failure in
their result instead: `{ "status": "error", "message": ..., "explanation": ..., "storage_problem": true }`.

**While the daemon starts** it already listens: `ping`, `health`, `ready` and `startup_status` are answered at
once, and every other request waits until start-up has finished and is then answered as usual (never refused for
"not ready yet"). Each stage is announced with the `startup_status` notification (same fields as the RPC).

**Parts that start after ready** (neural input, agent mesh, strategy evolution and the others in
`pilot.system.late_start`): a request that needs one before it has started starts it at once and waits for it, at
most 5 s; only a part still starting after that is answered
`{ "status": "starting", "message": "<what it is waiting for, in words>" }`, never an error. Each change of their
states is announced with the `late_parts` notification, `{ "late_parts": { "<part>": "waiting" | "starting" |
"ready" | "failed" } }`, so a window told "starting" can ask again once the part is ready.

---

## 1. UI → Daemon Requests

### Core Pipeline

#### `execute`
Run the shared text/voice interaction path for a user command: context,
planning, companion review, safety and approval, execution, environment
verification, and a terminal result. The removed thought-graph/ReAct UI is not
part of this contract; progress is exposed through `status`,
`interaction_state`, action notifications, and `task_complete`.

**Params:**
```json
{
  "input": "open Firefox and navigate to github.com",
  "dry_run": false,
  "session_id": "chat_123",
  "source": "text"
}
```
`dry_run` is optional (defaults to the daemon's configured value).
`session_id` scopes working memory, recent companion context, and the durable
task to one chat. `source` is `text` or `voice`; voice dispatch calls this same
handler.

**Result:**
```json
{
  "status": "success",
  "dry_run": false,
  "explanation": "Opened Firefox and navigated to github.com",
  "results": [
    {
      "action_type": "open_application",
      "target": "firefox",
      "success": true,
      "output": "Firefox launched",
      "error": null
    }
  ],
  "verification": {
    "passed": true,
    "details": ["Firefox window detected"],
    "failed_actions": [],
    "rollback_triggered": false
  },
  "agent_routing": {
    "assigned_agents": ["system_agent"],
    "is_multi_agent": false
  }
}
```
Common terminal `status` values are `"success"`, `"partial_failure"`,
`"error"`, `"cancelled"`, `"blocked_by_companion"`, and
`"blocked_by_critic"`. Clients must preserve the daemon's explanatory
`message` or `explanation` instead of reducing these outcomes to a generic
failure.

Every result, however it ended, carries a non-empty `message` to show and a
`spoken` sentence to say (`pilot.task_reply.with_reply`): plain words, no file
paths, raw system text or JSON. `spoken` is shorter than `message` when the
shown reply holds details for the eye ("The details are on screen."); a client
that speaks replies speaks `spoken`, never `message`.

A request one of whose steps Heliox's own rules refuse whatever the person answers (the gateway's ceiling for the
source the step would run under) ends before any approval card with `"status": "error"`, `"denied_kind":
"gateway_denied"`, each refused step in `results` with `"skip_reason": "gateway_denied"`, and the failure sentence of
that kind as `message` and `spoken` ("I didn't call 127.0.0.1: my safety rules don't allow that from here, so
nothing was sent. Asking again won't change it."). It is final: no repair round, no second card.

A request that fits two to four files, folders or triggers equally well ends with one question instead of a guess:
`"status": "success"`, `"conversational": true`, no results, the question as `message` and `spoken`, and `question`
with the same object as the `question_asked` notification below. Nothing ran and nothing is held while it waits.

Its answer is another `execute`. A pressed choice adds two fields, the question's `id` and the candidate's `index`:

```json
{ "input": "report-april.docx", "session_id": "chat_123", "question_id": "3f2a91bc", "choice": 1 }
```

`choice` must be a JSON integer that is the `index` of one of the candidates; anything else returns `{ "status":
"error" }` and the question keeps waiting. A `question_id` that is not the waiting question's returns the sentence
"That question has closed, so nothing was done. Ask again if you still want it." An `execute` without these fields is
read as the answer when every word of it is explained by the candidates' names, folders and dates, an order ("the
second") or the request itself. "Forget it", "never mind", "no" and "neither" end the question with nothing done.
Anything else is a new request, and it ends the question too. An answer chooses and never approves: the chosen plan is
previewed and reviewed, and shows its approval card, as any plan does.

A conversational request may validly return no actions:

```json
{
  "status": "success",
  "explanation": "Good morning. What would you like to work on?",
  "results": [],
  "conversational": true
}
```

#### `interject`
Correct, stop, or ask about the active interactive task out of band. A correction cancels
the current step, preserves already observed results, and replans. It remains
available even when optional step narration is disabled.

**Params:** `{ "input": "Use Hermes, not Notepad", "mode": "correct" }`.
Use `mode: "stop"` (or an explicit stop/cancel phrase) to abort. Use
`mode: "ask"` to receive a bounded read-only answer without cancelling or
approving the task. Explicit “read my screen” uses local OCR on demand.

**Result:** `{ "status": "revising", "message": "Live correction accepted." }`,
`{ "status": "answered", "message": "..." }`, `{ "status": "aborted" }`,
or a clear disabled/no-active-task response.

While the active task waits for approval, typed or spoken text never answers the
approval and never becomes a correction of it (except with `mode: "stop"`, which
stops the task as usual). The text is matched after lowercasing and turning
punctuation into spaces, the same way spoken commands are matched:

- An approval phrase ("yes", "go ahead", "approve", "confirm it", ...) returns
  `{ "status": "approval_requires_dialog", "plan_id": "...", "message": "Approve
  in the visible confirmation dialog. Speech and typed text can deny but never
  approve." }`. The approval stays pending and nothing is logged as a correction.
- A denial phrase ("no", "deny it", "don't do that", "cancel that", ...) denies
  the approval under its decision lock (`input_channel: "voice_deny"`,
  `resolution_path: "interject_deny"`) and returns `{ "status": "denied",
  "plan_id": "...", "message": "Okay, I won't run that." }` only when the denial
  took effect, so the plan does not run. When the approval was already answered
  and consumed, the reply is `{ "status": "not_denied", "plan_id": "...",
  "message": "That approval was already answered, so nothing was denied. Say or
  press Stop to cancel the task." }`.

The same guard applies while a step of the running task waits on a narrator
`execution_interrupt`: an approval phrase leaves the interrupt pending, a denial
phrase denies it, and the reply's `plan_id` is the interrupt's `interrupt_...` id.

While a `question_asked` question waits, text that names one of its choices is not a correction of the running task: the
reply is `{ "status": "answered", "message": "I'm still on another task. Tell me which one when it's done." }`, and the
task, its approval and the question all stay as they were.

Neither branch writes a `USER_CORRECTION`, sets a live correction or replans. Any
other text keeps the correction behaviour above, which denies the pending
approval with `resolution_path: "interject_correction"`.

#### `queue_execute` / `cancel_queued_execute`
The authenticated UI may queue up to ten additional interactive tasks while
one is active. Queued tasks run serially through the ordinary planner,
approval, execution, and verification path; they are not parallel desktop
controllers. Pending tasks are marked interrupted after daemon restart rather
than silently executed later.

**Queue params:** `{ "input": "Summarize the report", "session_id": "chat_123" }`.
**Queue result:** `{ "status": "queued", "task_id": "...", "resume_token": "...", "position": 1 }`.
**Cancel params:** `{ "task_id": "...", "resume_token": "..." }`.
**Cancel result:** `{ "status": "cancelled", "task_id": "..." }` when the
task has not started; use `abort` for the currently running task.

#### `resume_task`
Authenticate and resume a non-terminal durable task after a reconnect or daemon
restart.

**Params:** `{ "task_id": "task_...", "resume_token": "..." }`

**Result:** the terminal response with `replayed: true`, an
`awaiting_approval` object, or the resumed execution result with
`resumed: true`. The raw token is never stored; the task journal stores its
hash. Durable plans cannot be resumed with `resume_plan` alone.

A plan resumes only from an APPROVED durable approval, and only with the actions
it approved: every action that needed approval and is not in the approval's
`approved_indices` is dropped before anything runs. An approval that is not
APPROVED (denied or expired), or that approved none of the actions that needed
approval, returns `{ "status": "cancelled", "message": "...", "task_id": "...",
"plan_id": "..." }` and finalizes the task. When an action index of the approval
is missing from the plan's checkpoint, the approval does not match the
checkpoint: the reply is `{ "status": "error", ... }` and nothing runs.

#### `resume_plan`
Resume a non-durable checkpoint from its first incomplete action. The window
does not call it; it resumes through `resume_task`.

**Params:** `{ "plan_id": "a3b2c1f5" }`

**Result:** an execution result with `resumed`, `skipped_actions`,
`executed_actions`, and combined results. If the checkpoint belongs to a
durable task, the daemon rejects this method and requires `resume_task` plus
the resume token. A plan the person denied is refused (`{ "status": "error" }`).
A plan that was never approved (saved before its approval step, a dry run, or
saved before approvals were recorded) runs only after the person approves what
is left in the approval dialog, every remaining action shown; a denial returns
`{ "status": "cancelled" }` and marks the plan denied.

Parameters whose names start with `_` are dropped from every request, for
every method, before any handler sees them: they are the daemon's own.

#### `export_session_chat`
Export the messages supplied by the active UI chat to the user's Downloads
folder (or the daemon export directory if Downloads is unavailable).

**Params:** `{ "messages": [...], "format": "json"|"csv"|"markdown" }`

**Result:** `{ "status": "ok", "path": "...", "count": 12, "format": "json" }`.

#### `abort`
Stop the current execution — both cooperatively and, where possible, by
really killing whatever is in flight right now. Sets the per-session
`cancel_event` (so the Orchestrator/Executor halt at the next action
boundary, as before), **and** cancels the currently tracked interactive
execution task — cascading all the way down to a mid-flight shell
subprocess's `proc.kill()` — **and** interrupts every live PTY session
(`pty_exec` can't be stopped by task cancellation alone; see
`PtySession.interrupt()`). See **Mid-flight Cancellation** in `docs/SECURITY_DESIGN.md`
for the full design and known scope limits.

Returns immediately — cancellation propagates asynchronously. The in-flight
`execute`/`resume_plan` call observes it on its own and resolves with
`{"status": "cancelled", ...}` (see `execute` above).

**Params:** `{}` (none)

**Result:**
```json
{ "status": "aborted" }
```
`{ "status": "no_active_execution" }` if nothing was running to stop.

A pending approval of the active plan is denied under its decision lock
(`resolution_path: "abort"`). A durable approval row that a `confirm` already
marked APPROVED but that the waiting request had not yet acted on is turned into
DENIED, so the aborted plan never resumes after a restart. If that durable write
fails, the denial still takes effect: the waiting request reads it at once, the
running step is cancelled, live PTY sessions are interrupted, and the durable task
is marked `cancellation_requested`, so a restart finalizes it as cancelled instead
of resuming it.

#### `confirm`
Resolve a pending confirmation gate (see `confirm_required` notification).

**Params:**
```json
{ "plan_id": "a3b2c1f5", "confirmed": true, "approved_indices": [0, 2], "input_channel": "dialog" }
```
`approved_indices` is optional — a list of `plan.actions` indices (matching
the `index` field on each action in the `confirm_required` payload) the user
approved out of those requiring confirmation, for per-action granular
approval. Omit it (or send `confirmed: false`) for the old all-or-nothing
behavior: omitting it while `confirmed: true` approves every action that
required confirmation.

- `confirmed` must be a JSON boolean. `"false"`, `1` and other values return
  `{ "status": "error", "message": "confirmed must be a boolean" }`.
- `input_channel` is optional and names the authority channel that answered:
  `dialog`, `gesture`, `voice_deny`, `internal` or `unknown` (the default). Any
  other value returns `{ "status": "error", "message": "input_channel must be one
  of dialog, gesture, voice_deny, internal, unknown" }`. The channel never says
  whether a pointer or a keyboard pressed the dialog's button.
- `confirmed: true` with `input_channel: "voice_deny"` returns `{ "status":
  "error", "message": "voice_deny can only deny" }`. Voice never approves.
- For a plan approval (an interactive or autonomous plan, or a durable approval
  after a restart), `confirmed: true` with an `input_channel` and without
  `approved_indices` returns `{ "status": "error", "message": "approved_indices is
  required" }`. A client that names its channel must say exactly which actions it
  approves. Narrator, self-healing and threat-containment confirmations keep the
  behaviour above, and so do clients that send no channel.
- `cost_cap_usd` is optional, taken only with `confirmed: true` and `input_channel: "dialog"`: dollars, or `null` for
  no limit. It sets the limit for this task's model calls (see `cost` under `plan_preview`). An amount the task has
  already used returns an error and leaves the confirmation open. The question a reached limit asks (`cost_pause`
  under `confirm_required`) is approved only through `dialog`; without `cost_cap_usd` it takes the limit it offered.
- A confirmation that is already answered, or that a denial already resolved,
  returns `Confirmation already resolved for plan_id: ...`.

The channel and the resolution path are recorded in the `APPROVAL_RESOLVED`
ledger event as `input_channel` and `resolution_path` (`confirm_rpc`,
`voice_deny`, `interject_deny`, `interject_correction` or `abort`). A plan
approval that ended without an answer the plan may act on is recorded with
`decision: "expired"`, `input_channel: "internal"` and one of three paths:
`timeout` (nobody answered in time), `shutdown` (the daemon stopped first; the
durable approval is left EXPIRED, not DENIED) or `unacknowledged` (an approval
whose `confirm` reply never reached the UI, so the person was never shown that it
was accepted; it expires and the plan does not run). Decision latency is not
recorded.

**Result:**
```json
{ "status": "ok", "confirmed": true }
```

#### `rollback_plan`
Roll back the filesystem snapshot taken before a plan executed (see
`ActionResult.snapshot_id` / the `rollback_complete` notification). This is
**filesystem-wide**, not per-action — it reverts everything since the
snapshot, including unrelated changes made after it. Before anything runs the
daemon asks in the approval dialog (`confirm_required` with plan id
`rollback-<plan_id>`): the one thing that will run (the exact command, or the
files put back) and what is lost since when. Unanswered, the approval expires
like every approval; without it nothing is restored and the reply is
`{ "status": "cancelled" }`. A second call while it asks is refused.

**Params:** `{ "plan_id": "a3b2c1f5" }`

**Result:**
```json
{ "status": "ok", "message": "Rollback snapshot created from ... . Reboot to apply." }
```
`{ "status": "error", "message": "..." }` if no snapshot is on record for that `plan_id`, or the rollback itself fails.

#### `undo_list`
Recent tasks with how much of each can still be undone (newest first).

**Params:** `{ "limit": 20 }` (optional, 1–200)

**Result:**
```json
{
  "status": "ok",
  "enabled": true,
  "tasks": [
    {
      "task_key": "4f0c2a9e",
      "plan_ids": ["a3b2c1f5"],
      "created_at": 1792690000.1,
      "updated_at": 1792690004.7,
      "undone": false,
      "undoable": 2,
      "not_undoable": 1,
      "targets": ["C:/Users/me/notes.txt", "C:/Users/me/inbox/report.pdf"]
    }
  ]
}
```

#### `undo_preview`
What undoing one task would do, item by item, checked against the disk now. Items are
listed newest first. `state` is `ready` (will be undone), `conflict` (changed since
Heliox touched it, so it is left alone) or `unavailable` (the saved copy is gone, the
earlier clipboard text was lost on restart, or the path is inside Heliox's own
folders). `not_undoable` lists the task's actions that cannot be reversed at all, with
the reason.

**Params:** `{ "task_key": "4f0c2a9e" }`

**Result:**
```json
{
  "status": "ok",
  "preview": {
    "task_key": "4f0c2a9e",
    "plan_ids": ["a3b2c1f5"],
    "undone": false,
    "ready": 1,
    "items": [
      { "seq": 2, "type": "file_move", "target": "C:/Users/me/report.pdf", "state": "ready",
        "description": "Move report.pdf back to C:/Users/me." },
      { "seq": 1, "type": "file_write", "target": "C:/Users/me/notes.txt", "state": "conflict",
        "description": "notes.txt changed after Heliox wrote it, so it is left as it is." }
    ],
    "not_undoable": [
      { "type": "api_send_email", "target": "team@example.com",
        "reason": "This reaches outside your computer (a message, a web page or a remote command); Heliox cannot take it back." }
    ],
    "preview_token": "9c1d0b7e5a3f2e6d8b4a1c0f7e9d2b3a"
  }
}
```

#### `undo_task`
Undo a finished task. `preview_token` must match the current preview; if anything changed
since, the daemon returns `{"status": "changed", "message": ..., "preview": <fresh preview>}`,
asks nothing and undoes nothing. Otherwise the daemon asks in its own approval dialog, one
line per change it puts back or removes in the preview's words ("Put back the earlier
version of notes.txt"), then one line for what it leaves as it is. A no returns
`{"status": "cancelled", "message": "Nothing was undone."}`. A `confirmed` the client sends
is a request, never the approval; it may be left out.
Refused while an interactive task or an autonomous job is running, before anything is asked. Entries are reversed
newest first and each is re-checked just before it is applied. Undo restores recorded
state on recorded paths only; it does not plan, call a model or go through the executor.

**Params:** `{ "task_key": "4f0c2a9e", "preview_token": "9c1d…" }`

**Result:**
```json
{
  "status": "ok",
  "task_key": "4f0c2a9e",
  "undone": 1,
  "skipped": 1,
  "failed": 0,
  "results": [
    { "seq": 2, "target": "C:/Users/me/report.pdf", "state": "undone", "description": "Move report.pdf back to C:/Users/me." },
    { "seq": 1, "target": "C:/Users/me/notes.txt", "state": "conflict", "description": "notes.txt changed after Heliox wrote it, so it is left as it is." }
  ],
  "not_undoable": [
    { "type": "shell_script", "target": "C:/Users/me/launch-release.zip", "name": "launch-release.zip",
      "reason": "Heliox cannot reverse this kind of change automatically." }
  ]
}
```
`status` is `partial` when at least one entry failed while being applied. `not_undoable` lists what the task did
that undo cannot put back, so it stays; `name` is the target's file or folder name when the target is a path, and
`""` when it is a command line.

#### `undo_clear`
Delete all undo history and every saved copy. **Params:** `{ "confirmed": true }`.
Refused while tasks run. **Result:** `{ "status": "ok" }`.

#### `receipts_list`
Recent signed task receipts (newest first) and this computer's signing key.

**Params:** `{ "limit": 50 }` (optional)

**Result:**
```json
{
  "status": "ok",
  "enabled": true,
  "key": { "available": true, "fingerprint": "3f9a:0c21:77de:a410:9b2e:5c13:e8f0:41aa", "public_key": "base64..." },
  "receipts": [
    { "receipt_id": "c0ffee...", "task_key": "4f0c2a9e", "finished_at": "2026-10-23T09:14:02+00:00",
      "status": "success", "summary": "Moved 3 files.", "request": "tidy my downloads",
      "source": "voice", "action_count": 3, "signed": true }
  ]
}
```

#### `receipt_get`
The full receipt envelope: `{"receipt": {...}, "signature": "...", "public_key": "...", "algorithm": "ed25519"}`.
The receipt lists each action with `action_type`, `target`, `parameters_sha256`,
`output_sha256`, `user_confirmed`, `executed`, `success`, `error` and `undo`, plus the
request, status, summary, `heliox_version`, `key_fingerprint` and
`previous_receipt_sha256` (the hash of the previous receipt envelope). Parameters and
outputs appear only as hashes. With `"export": true` the envelope is also written to
the Downloads folder and the result includes `path`.

**Params:** `{ "receipt_id": "c0ffee...", "export": false }`

#### `receipt_verify`
Check a stored receipt (`receipt_id`) or a pasted envelope (`envelope`).
**Result:** `{"status": "ok", "result": {"valid": true, "signed": true, "fingerprint": "...", "this_computer": true, "reasons": []}}`.
Anyone can check an exported receipt offline with
`python -m pilot.workflows.task_receipts verify receipt.json`.

#### `receipts_verify_chain`
Check every stored receipt's signature and its link to the previous one.
**Result:** `{"status": "ok", "result": {"valid": false, "count": 41, "problems": [{"file": "...", "reason": "The receipt before this one was changed or removed."}]}}`.

#### `daemon_stop`
Stop this daemon cleanly, as on SIGTERM. Window token only (UI role). Used by an update that finds a daemon the
desktop app only borrowed (so quitting the app would not stop it). The reply goes out before the stop.
**Params:** `{ "reason": "update" }`
**Result:** `{"status": "ok", "message": "Heliox's background service is stopping."}`.

#### `storage_sizes`
How big Heliox's data folder is, and each store Heliox never prunes on its own. Saying this is also when the
once-per-crossing warning for `storage.data_folder_warn_gb` is checked (it then arrives as a `storage_problem`
notification with `kind: "size"`).
**Result:** `{"status": "ok", "folder": "...", "total_bytes": 6442450944, "warn_gb": 5, "over": true, "stores": [{"name": "Audit log", "bytes": 3221225472}, {"name": "Audit log archives", "bytes": 0}, {"name": "Durable tasks", "bytes": 1048576}, {"name": "Checkpoints", "bytes": 409600}, {"name": "Experience ledger", "bytes": 2359296, "note": "Grows about 11.8 KB per request: above about 245 requests a day that passes 1 GB a year. Heliox does not delete it on its own."}]}`. Each store also has `"note"` (empty when there is nothing to add).

#### `audit_archive`
Started by the person only. Moves audit log entries dated before `older_than` to a dated file beside the audit log
(`audit-2026-11-12.jsonl`) after checking free space, fsyncing it and reading it back; the live file is rewritten
beside the old one and renamed, never truncated in place. Nothing is deleted.
**Params:** `{ "older_than": "2026-08-01" }`
**Result:** `{"status": "ok", "message": "Moved 4120 audit entries from before 2026-08-01 to audit-2026-11-12.jsonl, beside the audit log. Nothing was deleted.", "archived": {"archive": "audit-2026-11-12.jsonl", "lines": 4120, "sha256": "...", "live_lines_kept": 913, "older_than": "2026-08-01", "cut_at": "..."}, "sizes": {...}}`,
or `{"status": "error", "message": "There is not enough free space to archive the audit log: ..."}`.

#### `timeline_status`
**Result:** `{"status": "ok", "enabled": true, "paused_until": null, "span_count": 812, "retention_days": 7}`.

#### `timeline_search`
Spans whose app or window title contains `query`, newest first.
**Params:** `{ "query": "quarterly report", "limit": 50 }`
**Result:** `{"status": "ok", "spans": [{"start": 1792690000.0, "end": 1792690420.0, "app": "chrome", "title": "Quarterly report - Google Docs"}]}`.

#### `timeline_summary`
Time per app for a window given as a phrase (`when`: "this morning", "yesterday afternoon",
"at 3 pm", "an hour ago") or as `start`/`end` epoch seconds.
**Result:** `{"status": "ok", "label": "this morning", "summary": {"total_seconds": 9120, "apps": [{"app": "Code", "seconds": 4320, "top_titles": ["server.py - Heliox"]}]}, "spans": [...]}`.

#### `timeline_pause`
Stop recording for `minutes` (0 to 1440; 0 resumes). **Result:** `{"status": "ok", "paused_until": 1792693600.0}`.

#### `timeline_clear`
Delete everything the timeline recorded. **Params:** `{ "confirmed": true }`.

#### `today_overview`
One day at a glance, composed in code from local records.
**Params:** `{ "day": "today" }` (`today` or `yesterday`)
**Result:** `{"status": "ok", "day": "2026-10-23", "label": "today", "tasks": [<receipt short form>], "timeline_enabled": true, "usage": {"total_seconds": 9120, "apps": [...]}, "undoable": [<undo_list row>], "brief": "Today Heliox ran 3 tasks; ..."}`.
`usage` is null while the activity timeline is off.

#### `privacy_inventory` / `privacy_clear` / `timeline_forget`
`privacy_inventory` lists each personal store under `DATA_DIR` (activity timeline, the apps and
windows Heliox noted in the experience ledger (`noted_windows`), task
receipts, undo copies, notes, the to-do list, reminders, voice shortcuts, setups, usage
nudges, quiet hours, conversation history, long-term memory, the live companion's
relevance and timing) and the in-memory clipboard history as `{"key", "label", "about",
"bytes", "size", "items", "memory_only"}`; `memory_only` stores have nothing on disk. `privacy_clear` takes
`key` and `confirmed: true` and returns the new inventory. `timeline_forget` removes the
last `minutes` (1 to 1440) of the timeline; "forget my activity from the last hour" (or
"from this morning") does the same by voice and in chat.

#### `backup_create` / `backup_list` / `backup_restore`
`backup_create` zips notes, reminders, shortcuts, setups, nudges, quiet hours and task
receipts (plus the timeline when `include_timeline` is true) into the Downloads folder
as `heliox-backup-YYYYMMDD-HHMMSS.zip`. It never contains configuration, the daemon token,
API keys or signing keys, and undo copies are left out. `backup_list` lists those files;
`backup_restore` takes a listed `name` and `confirmed: true`, restores only the known
store files, and never overwrites a receipt already on this computer.

#### `command_guide`
Everything Heliox answers or does right away, without planning, grouped with examples:
`{"status": "ok", "groups": [{"group": "Reminders and timers", "about": "...", "examples": ["remind me in 20 minutes to stretch", ...]}]}`.
Every example works as written (`tests/test_command_guide.py` runs each one) and none can
be used as a voice shortcut. "What can I say?" speaks a short summary and broadcasts
`open_command_palette`.

#### `notes_list` / `note_add` / `note_delete`
Quick notes (`{"id", "text", "created_at"}`, newest first; text 1 to 500 characters).
"Note that the plumber comes Tuesday", "read my notes", "what did I note about the
bank" and "delete my last note" work by voice and in chat without the planner.

#### `todo_list` / `todo_add` / `todo_set_done` / `todo_delete` / `todo_clear_done`
The to-do list (`{"id", "text", "created_at", "done", "done_at"}`, oldest first; text 1 to
200 characters, up to 300 items). `todo_set_done` takes `{"id", "done": true|false}`;
`todo_clear_done` removes finished items and returns `removed`. Every call returns the
whole list as `todos`. "Add call the bank to my list", "what's on my list", "mark call
the bank as done", "remove call the bank from my list" and "clear finished items" work by
voice and in chat without the planner. "Mark … as done" only answers when the list is
named or an open item matches, so "mark this email as done" still goes to the planner.
`today_overview` includes the open items as `todos`, and the daily brief mentions them.

#### `watch_list` / `watch_add` / `watch_cancel`
Watchers (`{"id", "kind", "label", "created_at"}`) wait for one thing and then say it once:
an app closing (`process`: every process of that app that was running when the watcher
started has exited), the downloads in progress in the Downloads folder finishing
(`download`), a new file whose name contains a word arriving there (`file`), the battery
reaching a level (`battery`), or the processor staying under a level for three checks in
a row (`cpu`). `watch_add` takes `{"text"}`, a sentence such as "tell me when Chrome
closes" or just "Chrome closes"; it fails with a plain explanation when the app is not
running, no download is in progress or the computer has no battery. Up to 10 watchers;
each gives up after a day. Watchers only read process, battery, processor and Downloads
folder state, never change anything, live in memory only (a restart forgets them), and
are not held by focus because the person asked for them. "Tell me when Chrome closes",
"let me know when my download finishes", "tell me when the invoice shows up", "tell me
when my battery is full", "tell me when my computer calms down", "what are you watching
for" and "stop watching Chrome" work by voice and in chat without the planner.

#### `clipboard_history_list` / `clipboard_history_copy` / `clipboard_history_clear`
Clipboard history, off unless `[clipboard] history` is true. `clipboard_history_list`
returns `{"enabled", "items": [{"id", "text", "at", "app"}]}`, newest first: up to 25
pieces of copied text from the last eight hours, held in memory only (never on disk or
in a backup, forgotten on restart or when the setting is turned off). Nothing is kept
while an app or window the activity timeline excludes is in front (password managers,
private browsing), and text that looks like a password, API key, token, private key or
card number is never kept. `clipboard_history_copy` takes `{"id"}` and puts that item back
on the clipboard; `clipboard_history_clear` forgets everything. "What did I copy
earlier", "copy the second one back", "copy back the link", "clear my clipboard
history" and "turn on clipboard history" work by voice and in chat; "copy the link" on
its own still goes to the planner.

#### `system_health`
One fresh reading of this computer (it takes about half a second):
`{"status": "ok", "at", "cpu": 17.0, "memory": {"total", "used", "percent"}, "disks":
[{"drive": "C:\\", "total", "free"}], "battery": {"percent", "plugged"} | null, "apps":
[{"app": "Chrome", "cpu": 4.0, "memory": 3221225472, "processes": 13}], "summary": "..."}`.
Processes of one app are added together; `cpu` is a share of the whole processor and
`memory` is resident bytes. "Why is my computer slow", "what's using my memory", "what's
using my CPU" and "how much disk space do I have" are answered from the same reading by
voice and in chat. Heliox only reports; closing an app is an ordinary request that goes
through approval.

#### `focus_history`
Focus time from `DATA_DIR/focus_history.json`, where each finished focus session longer
than a minute is logged (`{"started_at", "ended_at", "seconds", "reason"}`, kept a year):
`{"status": "ok", "today": {"seconds", "sessions"}, "this_week": {"seconds", "sessions"},
"recent": [<up to 20 sessions, newest first>]}`. "How long did I focus this week" and
"how many focus sessions today" work by voice and in chat.

#### `getting_to_know` (three questions that fill an empty profile)
`pilot.personal.getting_to_know`: "What should I call you?", "What do you mainly use this computer for?" and one
question on short or detailed answers and speaking up or staying quiet. Each can be skipped; parsed in code, never
sent to a model. By voice or chat it starts with "get to know me" or from the intro offer card.

- `getting_to_know {action: "status"}` -> `{status, active, profile_empty, intro}`; `intro` is false when the
  person turned the questions off in Settings.
- `getting_to_know {action: "start"}` -> `{status, question}`; the question also arrives as a `voice_result`
  chat message (spoken only while voice listening is on), and the answers are typed or said in the chat. When the
  questions are already open it changes nothing and returns the waiting question with `already_active: true`.
  It asks nothing (`question: ""`, `skipped: "profile"` or `"intro_off"`) when the profile already has something
  in it or the questions are turned off.
- `getting_to_know {action: "stop"}` -> `{status, reply}`.
- `getting_to_know {action: "save", name?, use?, length?, speaking?}` (the form; `length` is `short` or
  `detailed`, `speaking` is `speak_up` or `quiet`; empty fields are skipped) -> `{status, stored: [{id, text}],
  reply, problems}`.
- `getting_to_know {action: "remove", id}` removes one stored line (`call_me`, `style:length` or a profile entry
  id) -> `{status, profile_empty}`.

#### `live_shell` (Live's terminal check for zsh and fish, macOS and Linux)
- `live_shell {action: "status"}` -> `{status, supported, listening, problem, socket, shells: {zsh, fish}, bash}`;
  each shell is `{installed, script, startup_file, line, remove}`: the file Heliox would write, the start-up file and
  the exact line it would add (zsh only), and how to take it out by hand. On Windows `supported` is false.
- `live_shell {action: "test", shell}` is the dry run Settings does before it offers Add: the status plus
  `ready: {<shell>: {ok, problem, install, answered_ms, silent_ms, bound_ms}}`. `problem` and `install` are plain
  sentences (what is wrong, what to install); `silent_ms` is how long fish's Enter waited on a socket that never
  answered, `bound_ms` the most it may (1000). The status also carries `fish_bound_ms`, and `terminals:
  {wezterm, kitty}`, each `{found, needs, problem}` (kitty also `ready`): whether kitty and WezTerm can be read
  directly, what to add to kitty.conf when not, and why the last look failed.
- `live_shell {action: "install" | "uninstall", shell}` adds or removes exactly that, and returns the status.
  Nothing is written until the person presses Add in Settings. Install runs the dry run first and refuses
  (`status: "error"`, `message` starting "Not added:", and `ready`) when it fails.

#### `offers` (offers from routines, habits and goals, `[suggestions] offers`)
Offers are computed on this computer (`pilot.personal.offers`), at most one an hour and three a day, at a quiet moment.

- `offers {action: "status"}` -> `{status, mode, active, waiting_for_profile, silenced: [{key, label}], per_hour,
  per_day}`. `mode` is `auto` (on once the profile has something in it), `on` or `off`; `waiting_for_profile` is
  true while `auto` waits for that.
- `offers {action: "set", mode}` changes the mode and returns the status.
- `offers {action: "unsilence", key}` lets a silenced offer be made again and returns the status.
- `offers {action: "intro", on}` turns the getting-to-know offer (made while the profile is empty) on or off;
  the status carries it as `intro` and leaves it out of `silenced`.
- `offers {action: "answer", id, answer}` with `yes` (the request goes down the normal road, approvals unchanged),
  `not_today`, `silence` (never this offer again) or `why` -> `{status, reply, ...status}`; `reply` is the
  sentence to show (for `why`, the evidence).

Notifications: `offer {id, key, kind, text, request}` and `offer_withdrawn {id, reason}` (answered on the card, by
voice or in chat).

#### `voice_prepare`
`voice_prepare {reason}` with `focus` (Heliox's window gained focus) or `typing` (typing began in its box) ->
`{"status": "ok", "started": bool}`. Heliox's own window sends it so the local voice starts loading when it is
released, before there is anything to say; the daemon reads nothing about other programs for it. Repeats within 2 s
are ignored, and a load is refused when memory is short, so a second or stale window can do no harm. An unknown
reason returns `{"status": "error"}`.

#### `live_status` / `live_set` / `live_feedback` / `live_explain` / `live_consent_record` (Heliox Live, `[live]`)
The always-on companion (`pilot.live`). Off by default; `[live] enabled` or "be my live companion" turns it on.
Every 200 ms it decides, per correction it has noticed, whether to wait, show a card, speak, or let it go.

- `live_status` -> `{status, enabled, paused, running, level, watching, source, user_state, visible: [...],
  recent: [...], relevance: {kind: 0..1}, muted_kinds, kinds: [{kind, label}], reads_focused_text,
  personal_timing, timing}`. `user_state` is `typing`, `paused`, `speaking`, `away` or `off`. `timing` is what the
  personal timing model (`pilot.live.timing`) has learned: `{mid_sentence_seconds, boundary_seconds,
  default_seconds, learned_from, cut_offs, well_timed}`, where `learned_from` counts the mid-sentence pauses seen.
  `grounded` reports the checks against the person's own data (`pilot.live.grounded`): `{enabled, checks,
  model_calls, found, rejected, last_verdict, error}`, where `error` is the last local-model failure, if any.
  `catches` lists the installed catch packs (`pilot.live.catches`, see `docs/LIVE_CATCHES.md`): `{packs: [{name,
  path, ok, problems, admitted, held_back: [{id, problems}]}], rules, held_back}`. `blind_spots` lists the apps
  Live has found it cannot see into, `[{app, sentence}]`, one plain sentence each naming what would let it
  (`pilot.live.blind_spots`), and `blind_note` is that sentence for the app in front the first time it is found.
  `answers` counts, per kind and with no text, what Live raised among its last `answers_of_last` cards and how the
  person answered them, plus what is kept across runs: `[{kind, label, raised, spoken, thanks, not_now,
  muted_from_card, not_now_days, quiet, muted}]` (`not_now_days`: days "not now" was said to it this week; `quiet`:
  shown, not spoken, after "not now" on two days). `last_app` is the name of the last app in front other than
  Heliox's own window, as the platform reports it (`""` while Live is off or before it has looked); Settings uses it
  for "Add the app in front" to `[timeline] excluded_apps`, the apps Heliox never reads. Taking an app off that list,
  or emptying it, waits for the person's approval in the daemon's setting dialog, from any caller (`update_config`
  returns `cancelled` when it is not approved); adding an app applies at once. `app_access` is
  `{mode, problem, reads_nothing, reads_front_window_picture, knows_windows}`: `mode` is `[live] app_mode`, `except` (every app
  except `excluded_apps`), `only` (only `[live] only_apps`), `none` (none for now) or `""` (not chosen yet). With the
  last two Heliox reads no app by itself, for Live or any other reader;
  `problem` is why the choice cannot be used (`settings_unreadable`, `unknown_mode`, `list_unreadable`,
  `list_too_long`, and then nothing is read) or `""`; `reads_front_window_picture` says whether this system can
  picture one window, which is then all the OCR reader reads, in either mode. Where it cannot (Linux), the OCR reader
  reads nothing in `only`, and in `except` reads the screen only while every window on it may be read; `knows_windows`
  says whether this system tells which windows those are (X11 does, Wayland does not, and nothing is read there). An
  app that cannot be named is refused in either mode. `live_status {check_names: true}` adds
  `app_access.names_front_app`, whether the system can say which app is in front, when the mode is `except` or `only`. `live_status {front: true}` fills
  `last_app` also while Live is off, with the app behind Heliox's window (`""` on Linux).
- `live_set` takes any of `enabled`, `paused` (this session only), `level` (`quiet`, `balanced`, `proactive`),
  `read_focused_text`, `ocr_fallback`, `listen_to_speech`, `personal_timing`, `grounded_checks`, `grounded_model`
  (an Ollama model name), `muted_kinds`, `app_mode` (`except`, `only`, `none`), `only_apps` (up to 50 names of 1 to 80
  characters; a change that lets Heliox read an app it could not read before waits for the person's approval, as
  taking an app off `excluded_apps` does), `reset_timing: true` (forget the learned pauses) and `unsnooze: <kind>`
  (lift a "not now"), and returns `live_status`, whose `held_back` lists `[{kind, label, sentence, seconds_left}]`
  for the kinds "not now" holds back. Corrections from grounded checks arrive as ordinary `live_interjection` cards with kind
  `personal_fact`.
- `live_feedback {id, verdict}` with `helpful`, `dismissed`, `used_fix` or `mute` (mutes that kind) ->
  `{status, kind, relevance, held?}`. Feedback moves the per-kind relevance that decides whether a kind is spoken,
  shown or held back. `dismissed` on a card that is not urgent ("Not now") also holds that kind back for half an
  hour and returns `held: {kind, sentence, seconds}`, shown in the card's place with an Undo.
- `live_explain {id?}` -> `{status, text}`: the correction, its detail and its fix, for "why?".
- `live_consent_record` -> `{status, entries, total}`: what the person agreed Heliox may read by itself, and when, newest first
  (at most 200 of `total`). An entry is a line of `live_consent.jsonl` in the data folder: `{at, changed: [{what,
  to?, list?, app?}], live, "screen reading", "may read", "only these apps": [...], "every app except these": [...],
  how, "recorded before"?}`. `recorded before` is on a change after which Heliox reads less, and says what happens to the
  window names kept until then. It never holds text read from an app.

Notifications: `live_interjection {id, kind, title, message, detail, evidence, fix, fix_kind, urgency, spoken,
source, app}`, where `fix_kind` is `replace` (corrected text), `command` (a safer command) or `ask` (a request to
hand to the planner); `live_interjection_withdrawn {id, reason}` with `fixed` (the evidence left the window it
was found in), `expired`, `off` or a feedback verdict; `live_interjection_spoken {id}` when a card shown first is
said after the longer pause (a slip that was the last thing typed, still unanswered); and `live_state {enabled, paused, watching, user_state, blind_note}`
on change (`blind_note`: the first time Live finds it cannot see into the app in front, the sentence for the Live
pill's tooltip; otherwise ""). The text Heliox reads never appears in a notification: only the short evidence span a card quotes,
with keys redacted to their first and last four characters.

#### `suggestion_now` (and `[suggestions]`, no RPC for the loop)
One proactive suggestion computed on demand from the local stores:
`{"status": "ok", "enabled", "suggestion": {"kind", "key", "text", "say"} | null}`. The
suggestion is chosen in code by priority: a goal that has gone quiet with a next step, a
habit streak not kept today (afternoon on), open to-dos in the evening, then any active
goal's next step. `say` is a phrase you can say back; Heliox never acts on a suggestion.
With `[suggestions] enabled` on (off by default; "turn on suggestions"), a background
check offers one at most every few hours, held during a focus session and never twice
for the same thing in a day, as a `suggestion` notification. "What should I do now",
"any suggestions" and "what should I work on" answer from the same logic by voice and in
chat.

#### `companion_get` / `companion_set` / `companion_reset`
The assistant's name and tone, kept in `DATA_DIR/companion.json`. `companion_get` returns
`{"name", "persona", "presets"}` (preset -> short label); `companion_set` takes `{"name"?,
"persona"?}` (persona one of balanced, friendly, warm, professional, concise, playful,
witty, calm, direct); `companion_reset` returns to Heliox and a balanced tone. The chosen
name is used in greetings and self-introductions, and the tone is added to the model's
system prompt (wording only; the model is still told to stay truthful and never claim an
action it did not take). "Call yourself Nova", "what's your name", "be more playful", "be
strictly professional", "what's your personality", "introduce yourself" and "go back to
normal" work by voice and in chat. This changes how Heliox speaks, never what it may do.

#### `goal_list` / `goal_create` / `goal_update` / `goal_set_next` / `goal_set_status` / `goal_delete`
Long-lived goals, kept in `DATA_DIR/goals.json`: `{"id", "title", "status" (active, paused
or done), "next_step", "updates": [{"at", "text"}], "created_at", "updated_at"}`.
`goal_list` returns every goal with a `stale` flag (active and untouched for ten days);
`goal_create` takes `{"title"}`, `goal_update` `{"id", "text"}` (appends one of your own
notes), `goal_set_next` `{"id", "step"}`, `goal_set_status` `{"id", "status"}`, and
`goal_delete` `{"id"}`. Heliox only tracks and reminds; it advances a goal only through
the usual approved requests. "Start a goal: launch the podcast", "add to my podcast goal:
recorded episode one", "set the next step on the podcast to book a guest", "what's my next
step on the podcast", "what are my goals" and "I finished the podcast goal" work by voice
and in chat; the colon is optional (the word "goal" is the separator). The morning
briefing names up to two goals' next steps.

#### `profile_get` / `profile_add` / `profile_set_name` / `profile_delete`
The About you profile, kept in `DATA_DIR/user_profile.json`: how to address you
(`call_me`), short first-person facts (`about`), the people you name (`people`), your
stated preferences (`prefers`) and tone (`style`: `length` and `formality`). `profile_get`
returns `{"profile", "entries"}` where `entries` is a flat list `{"id", "kind", "text"}`
for display; `profile_add` takes `{"kind": "about"|"people"|"prefers", "text"}`,
`profile_set_name` takes `{"name"}`, and `profile_delete` takes a flat-list `id`. Only what
you say is stored, as your own words, never inferred silently from activity; text that
looks like a password or key is refused. Each entry is mirrored into long-term memory as
an explicit-user fact (so the planner has it) and retracted when removed or cleared.
"Call me Vyom", "remember that I'm a founder", "my manager is Sarah", "I prefer short
answers", "be brief", "what do you know about me", "that's wrong, I ..." and "forget
everything about me" work by voice and in chat. The morning briefing greets you by name,
and the profile never grants Heliox authority.

#### `habit_list` / `habit_log` / `habit_delete`
Habits (`{"name", "today", "week", "streak", "last"}`), kept as log times in
`DATA_DIR/habits.json` for a year. `habit_log` takes `{"name", "count"}` (1 to 50; a new
name starts a habit, up to 30) and `habit_delete` takes `{"name"}`; both return `habits`.
A streak counts days in a row with a log, up to today, or yesterday when today has none
yet. "Log a workout" starts or logs a habit; "I drank a glass of water" and "I did my
workout" only log habits that already exist, so "I did the dishes" is left alone; "track
my package" and "record a video" go to the planner. "How many workouts this week", "how
much water today", "what's my workout streak" and "show my habits" work by voice and in
chat.

#### Helpers and the start and end of the day (no RPC)
"Generate a password" (12 to 64 characters, default 20, from the operating system's
secure random source) puts it on the clipboard and nowhere else: it is not in the reply,
in chat, on disk or in clipboard history. "Flip a coin", "roll a die" (or a d20, or two
dice), "pick a number between 1 and 100", "choose between pizza or sushi", "start a
stopwatch", "how long has it been", "stop the stopwatch" and "how long until 5 pm" are
answered in code. "Good morning" (also "what's my day look like") gives the date, today's
reminders, the to-do list, habit streaks not yet logged today and a nearly full drive or
low battery; "good night" gives the day's brief, focus time, finished to-dos and
tomorrow's first reminder. Both are built from what Heliox already keeps.

#### Your files (no RPC)
"What did I download today" (or yesterday, this week, recently), "what was the last
file I downloaded" and "where is my budget spreadsheet" are answered from folder listings
and file dates: the Downloads folder, and for "where is my …" also Desktop, Documents,
Pictures, Music, Videos and OneDrive, four levels deep for at most three seconds. Git
repositories, build output and caches are not searched below their top level. Words such
as spreadsheet, PDF, photo or installer narrow the search to those file types, and names
match at the start of words. Nothing is opened. When nothing is found and no kind of file
was named ("where are my keys"), the question goes to the conversation as before.

#### Quick answers (no RPC)
Sums and percentages ("what's 15 percent of 240", "what's 20 percent off 80", "a 15%
tip on 64"), unit conversions (length, mass, volume, speed, time and temperature: "convert
5 miles to km", "how many ounces in a pound"), dates ("how many days until Christmas",
"what day is December 25", "what's the date in 3 weeks") and the time here or in about
60 cities ("what time is it in Tokyo") are worked out in code and returned as the reply to
`execute`, by voice or in chat. Arithmetic is parsed into a small expression tree (numbers,
`+ - * / % **` and square roots; huge powers are refused), never evaluated as code. A
sentence that does not parse cleanly, such as "convert this video to mp4", goes to the
planner as before.

#### `focus_distractions_list` / `focus_distraction_add` / `focus_distraction_delete`
Words (2 to 40 characters, up to 20) to look for in the app name or window title during
focus. Each call returns `{"words": [...]}`; add and delete take `{"word"}`. While a focus
session runs, Heliox looks at the front window every ten seconds and, the first time a
word shows up in that session, broadcasts `focus_distraction` and says it. The window is
compared and forgotten; nothing is blocked, closed or recorded. "During focus, tell me if
I open YouTube", "what are my distractions" and "stop warning me about reddit" work by
voice and in chat.

#### `snippet_list` / `snippet_save` / `snippet_copy` / `snippet_delete`
Named texts to reuse (`{"name", "text", "created_at"}`; names are lower-cased, 1 to 40
characters; text up to 5,000 characters; up to 50), kept in `DATA_DIR/snippets.json`.
`snippet_save` takes `{"name", "text"}` and refuses text that looks like a password, API
key, token, private key or card number. `snippet_copy` takes `{"name"}` and puts the text
on the clipboard; nothing is typed into other apps. "Save that as my signature" saves what
is on the clipboard now, "copy my signature" puts it back, "what snippets do I have" and
"delete my signature snippet" work by voice and in chat. "Copy my …" only answers when a
snippet has that name, so "copy my files to the D drive" still goes to the planner. "Read
what I copied" reads the clipboard back unless it looks like a secret.

#### `nudge_list` / `nudge_add` / `nudge_delete`
Usage nudges (`{"id", "match", "minutes", "last_fired_day"}`): once a day, when today's
time in apps or window titles containing `match` passes `minutes` (1 to 1440), Heliox
sends a `nudge` notification and says it. They need the activity timeline on and never
block anything. "Tell me if I spend more than an hour on YouTube today", "warn me after
30 minutes of Twitter", "what nudges do I have" and "stop the nudge for twitter" work by
voice and in chat.

Everyday settings can also change by voice: "turn on/off the activity timeline", "start
/ stop recording my activity", "turn on/off the daily brief", "send me a daily brief at
7 pm", "read the brief aloud" / "don't read the brief aloud". They go through
`update_config` validation and broadcast `config_updated`. Security, gateway, approval
and model settings never change by voice.

#### `workspace_list` / `workspace_save` / `workspace_delete`
Named sets of apps. `workspace_save` records the apps that have windows open now
(friendly names only; Heliox itself and desktop components such as Explorer are left
out) under `name`. Saying "open my coding setup" becomes an ordinary request ("open
Visual Studio Code, Slack and Google Chrome") with the normal approvals and a
`request_expanded` note. "Save this as my coding setup", "what setups do I have" and
"delete my coding setup" work by voice and in chat.

#### `receipts_search`
Receipts whose request or summary contains every word of `query` (1 to 200 characters),
newest first, in the short form `receipts_list` uses. "When did I ask you to email the
invoice?" is answered from the same search by voice and in chat.

#### `focus_start` / `focus_stop` / `focus_status`
Focus sessions. `focus_start` takes `minutes` (1 to 480) and returns
`{"active": true, "started_at", "until", "remaining_seconds", "held"}`; starting again
while a session runs moves its end. While a session runs, reminders and the scheduled
daily brief are held and proactive/background speech is suppressed; approvals, task
results and answers are not affected. `focus_stop` ends the session early and returns
its `summary`. "Focus for 45 minutes", "do not disturb for an hour" and "stop focusing"
work by voice and in chat. Every change broadcasts `focus_status`.

`focus_start` also takes `break_minutes` (0 to 60): when the session runs to its end,
a reminder fires after the break ("start a pomodoro" uses 25 + 5 minutes).

#### `focus_schedule_list` / `focus_schedule_add` / `focus_schedule_delete`
Quiet hours: `{"id", "days": [0, 1, 2, 3, 4], "start": 540, "end": 720}` (0 = Monday;
minutes after midnight). Inside a window Heliox starts a focus session that ends with
the window; stopping it early keeps that window off until it ends. "Focus every weekday
from 9 to 12", "what is my focus schedule" and "clear my quiet hours" work by voice and
in chat. "Say that again" repeats the last thing Heliox said aloud.

#### `report_export`
Write a Markdown report (brief, every task with its receipt id, app time, what can still
be undone) for `day` = `today`, `yesterday` or `week` to the Downloads folder.
**Result:** `{"status": "ok", "path": "C:/Users/me/Downloads/heliox-report-2026-10-17-week.md"}`.
`today_overview` also accepts `day: "week"` (the last seven days).

#### `undo_diff`
Line-by-line changes for each text file a task wrote, from the saved copy to the file as
it is now (unified diff, at most 400 lines per file; files that are not UTF-8 text or are
over 512 KB are listed with a `note` instead). **Params:** `{ "task_key": "..." }`
**Result:** `{"status": "ok", "changes": [{"seq": 2, "path": "C:/Users/me/notes.txt", "created": false, "diff": "--- before
+++ now
-eggs
+bread", "truncated": false}]}`.

#### `reminder_list` / `reminder_add` / `reminder_cancel`
Local reminders. `reminder_add` takes `text` (1 to 300 characters) and `in_minutes`
(1 to 10080) or `at` (epoch seconds); `reminder_cancel` takes the reminder `id`. Each
returns the current `reminders` list (`{"id", "due", "text", "created_at"}`, soonest
first). "Remind me in 20 minutes to stretch", "remind me tomorrow at 9 to send the
report", "what are my reminders" and "cancel the reminder about rent" work by voice and
in chat without the planner. "Set a timer for 10 minutes" (10 seconds to 24 hours) is a
reminder whose text says the timer is done.

Repeating reminders carry `repeat`: `{"minutes": 60}` (15 minutes to a day) or
`{"days": [0, 1, 2, 3, 4], "time": "09:00"}` (Monday is 0), and `reminder_list` adds a
`repeat_label` such as "every weekday at 9:00 AM". When one goes out it is moved to its
next time instead of removed, keeping its cadence. Interval reminders skip the night (10 PM
to 7 AM) and are not delivered late after a missed run; the next one comes on time. "Remind
me every hour to stand up", "remind me every weekday at 9 to check email", "remind me
every Monday at 8:30 am to plan the week" and "stop reminding me to stand up" work by
voice and in chat.

#### `app_reminder_list` / `app_reminder_delete`
Reminders that wait for an app or site to come to the front (`{"id", "app", "text",
"every_time", "created_at"}`), kept in `DATA_DIR/app_reminders.json`. Heliox compares the
front window's app name and title with the waiting reminders every ten seconds and records
nothing. A reminder fires when its app comes to the front after not being there (not for a
window already in front when it was set), as a `reminder` notification with `"trigger":
"app"`, spoken, and not held by focus. One-off reminders are then removed; "every time"
reminders stay. "Remind me to submit my timesheet when I open Outlook", "when I open
Excel, remind me to check the totals", "every time I open Slack, remind me to set my
status" and "what app reminders do I have" work by voice and in chat; `app_reminder_delete`
takes `{"id"}`.

#### `routine_suggest`
A routine made from a finished task's receipt: `name`, `goal` (the task's request) and
`allowed_actions`, the action types that task ran successfully, plus a default
`daily_at` (the next full hour). Create it with `scheduled_run_create`; the run refuses
any other action. **Params:** `{ "receipt_id": "..." }`

#### `shortcut_list` / `shortcut_add` / `shortcut_remove`
Voice shortcuts: `{ "phrase": "start work", "command": "open VS Code and Slack" }`. A
phrase is 2 to 60 characters and up to six words; phrases that already mean something
(stop, cancel, approve, no, undo, history questions, "when I say …") are refused. Saying
or typing the phrase later submits `command` as an ordinary `execute` request. Each call
returns the current `shortcuts` list and broadcasts `shortcuts_changed`.

#### `daily_brief_now`
Send today's brief now as a `daily_brief` notification (it does not replace the scheduled
one). **Result:** `{"status": "ok", "text": "..."}`.

#### `phone_request_list`
Requests paired phones sent. **Result:** `{"status": "ok", "accept_requests": true, "run_read_only_requests": false, "requests": [<PhoneRequest>]}`
where a PhoneRequest is `{"request_id", "device_id", "device_name", "text", "created_at", "status", "job_id", "result", "read_only"}`
and `status` is `waiting`, `running`, `done`, `failed` or `dismissed`.

#### `phone_request_run`
Start a `waiting` request as a background job with the normal gateway floor and approvals.
**Params:** `{ "request_id": "..." }` **Result:** `{"status": "ok", "request": <PhoneRequest>, "job_id": "..."}`.

#### `phone_request_dismiss`
Drop a `waiting` request without running it. **Params:** `{ "request_id": "..." }`.

#### `air_handoff_requests_configure`
**Params:** `{ "accept_requests": true, "run_read_only_requests": false }` (both booleans;
`run_read_only_requests` needs `accept_requests`). Persists the choice and broadcasts
`air_handoff_state`, which now also carries `accept_requests`, `run_read_only_requests`,
`accepting_requests` and the ten newest `requests`.
Turning either on asks first in the daemon's approval dialog ("Let your paired phones send
Heliox requests", "Let your paired phones start status checks without you"); a no returns
`{ "status": "cancelled" }` and changes nothing. Turning them off is free. It is a
config-mutating method: it runs under the settings lock and is announced with `config_updated`.

#### `list_permission_events`
List recent tamper-evident permission-escalation audit events.

**Params:** `{ "limit": 50, "plan_id": "a3b2c1f5" }` (both optional; `plan_id` filters to one plan)

**Result:** `{ "status": "ok", "events": [ <PermissionAuditEvent>, ... ] }` — see the `PermissionAuditEvent` schema below.

#### `verify_permission_audit`
Verify the HMAC hash-chain integrity of the permission audit log — detects whether any row was tampered with, reordered, or deleted.

**Params:** `{}`

**Result:**
```json
{ "status": "ok", "valid": true, "checked_entries": 42, "error": "" }
```

---

### Agent Gateway (source-scoped permissions, dry-run, audit)

Source-scoped permission floors for shell/browsing/system-control actions, layered alongside the tier-based `PermissionChecker` (see docs/SECURITY_DESIGN.md's "Agent Gateway" section for the full threat model and design). `pilot.security.gateway.AgentGateway.authorize()` is checked inside `Executor.execute()` before dispatch; these RPCs are read-only observability plus a policy editor, not the enforcement point itself.

#### `list_gateway_events`
List recent tamper-evident Agent Gateway audit events.

**Params:** `{ "limit": 50, "plan_id": null, "source_profile": null, "action_family": null, "decision": null }` (all optional filters)

**Result:** `{ "status": "ok", "events": [ <GatewayAuditEvent>, ... ] }` — see the `GatewayAuditEvent` schema below.

#### `verify_gateway_audit`
Verify the HMAC hash-chain integrity of the Agent Gateway audit log — a separate chain from `verify_permission_audit`'s (different database/key file), so a compromise of one doesn't help forge the other.

**Params:** `{}`

**Result:**
```json
{ "status": "ok", "valid": true, "checked_entries": 17, "error": "" }
```

#### `gateway_policy_get`
Return the current per-`InvocationSource` enforced floors. The shipped set has
29 profiles:

`interactive`, `autonomous`, `trigger_steps`, `web_agent`, `phone`, `voice`, `gesture`, `neural`, `mcp`,
`self_healing`, `system_agent`, `ssh_agent`, `code_agent`, `monitor_agent`, `comm_agent`, `rss_agent`,
`calendar_agent`, `forensics_agent`, `semantic_search_agent`, `file_agent`, `package_agent`, `service_agent`,
`desktop_agent`, `automation_agent`, `integration_agent`, `vision_agent`, `plugin_runtime_agent`,
`network_agent`, and `git_agent`.

Communication and Email are separate runtime providers that intentionally share
the `comm_agent` gateway profile. `phone` is a request from a paired phone; `trigger_steps` is a trigger's stored
steps.

`fixed_deny_action_types` lists the denials Heliox fixes in code for a source (`autonomous`, `self_healing` and
`phone`; empty for the others), enforced whatever the saved profile says; `deny_action_types` is then the saved list
without them. The fixed ones are never sent back with `gateway_policy_update`.

**Params:** `{}`

**Result:**
```json
{
  "status": "ok",
  "enabled": true,
  "profiles": {
    "autonomous": {
      "max_tier": { "shell": 2, "browsing": 2, "system_control": 1, "other": 2 },
      "deny_action_types": ["power_restart", "power_shutdown", "registry_write"],
      "allow_root": false,
      "fixed_deny_action_types": ["browser_execute_js", "clipboard_read", "screenshot", "shell_command"]
    }
  }
}
```

#### `gateway_policy_update`
Update one source profile's enforced floor. Only edits the persisted floor — per-task overrides (e.g. `autonomous_submit`'s `scope_override`) are never settable here, only supplied per-submission by the caller, and can only narrow this floor further, never widen it.

**Params:** `{ "profile": "autonomous", "max_tier": { "shell": 0 }, "deny_action_types": [...], "allow_root": false }` (`max_tier` is merged onto the existing floor — only the families you include are changed; `deny_action_types`/`allow_root` are optional and replace their prior value when present)

**Result:** `{ "status": "ok", "profile": "autonomous", "policy": { "max_tier": {...}, "deny_action_types": [...], "allow_root": false } }`, or `{ "status": "error", "message": "Unknown source profile: ..." }`.

---

### Configuration

#### `get_config`
Return the daemon's full runtime configuration.

**Params:** `{}`

**Result:**
```json
{
  "model": {
    "provider": "ollama",
    "ollama_base_url": "http://127.0.0.1:11434",
    "ollama_model": "llama3.1:8b",
    "mode": "lightweight",
    "gpu_memory_limit_mb": 0,
    "cloud_provider": "",
    "cloud_model": "",
    "subscription_provider": "codex",
    "subscription_model": "",
    "subscription_timeout_seconds": 120,
    "subscription_max_prompt_chars": 48000
  },
  "security": {
    "root_enabled": false,
    "dry_run": false,
    "snapshot_on_destructive": true,
    "snapshot_backend": "auto",
    "snapshot_retention_count": 10,
    "snapshot_retention_days": 7,
    "unrestricted_shell": false
  },
  "restrictions": {
    "protected_folders": [],
    "protected_packages": [],
    "blocked_commands": []
  },
  "gesture_cursor": {
    "enabled": false,
    "sensitivity": 1.0,
    "prediction_ms": 80.0,
    "blend": 0.3
  },
  "first_run_complete": true,
  "load_errors": []
}
```

`load_errors` lists problems Heliox hit reading `config.toml` or
`restrictions.toml` at startup (for example a TOML syntax error). The daemon
keeps a copy of the unreadable file next to it as
`config.toml.unreadable-YYYYmmdd-HHMMSS` and runs on defaults for the broken
part. While `load_errors` is non-empty every settings write is refused, so the
defaults are never saved over the person's file; fix the file or use
`reset_config` to start over.

Settings RPCs (`get_config`, `update_config`, `reset_config`, the dedicated
`*_config_update` / `*_status` RPCs listed below, `store_api_key`,
`delete_api_key`, `list_api_keys`, `connections_status`, `connection_save`,
`connection_remove`) are dispatched out of band, so they answer
while an `execute` on the same socket is waiting for approval. Writes run one at
a time under a daemon-wide lock. Before each write the daemon reloads
`config.toml` if it was edited by hand since the last read; values set only for
this run (`--dry-run`, an automatic Ollama model fallback) are re-applied on top
and are never written to disk. Comments in `config.toml` are kept on save.

#### `update_config`
Update one config section.

**Params:**
```json
{
  "section": "security",
  "values": { "dry_run": true }
}
```
Use `section: ""` with `values: { "first_run_complete": true }` to set top-level fields.

**Result:** `{ "status": "ok" }`, `{ "status": "ok", "restart_required": true }`,
or `{ "status": "error", "message": "..." }`. Nothing is saved on error, and a
failed disk write puts the previous values back in memory.

- `restart_required: true` means the value was saved but is read only at
  startup: any key in `memory`, `proxy` or `redis`; `screen_vision`
  `capture_timeout_seconds`, `max_consecutive_timeouts` and
  `auto_resume_after_seconds`; `cognitive.enabled`; `rss.enabled`.
- Numbers must be finite (`NaN` and infinities are refused);
  `model.gpu_memory_limit_mb` must be 0 or more.
- `calendar.caldav_password_provider` may only be `""` or `"caldav"`, and
  `email.password_provider` only `""` or `"email"`, so a setting cannot point a
  feature at another feature's stored secret.
- Sections that have their own RPC are refused here, because the generic path
  would skip their validation and runtime side effects: `server` (holds the
  daemon's auth token; edit `config.toml` while Heliox is stopped), `narration`,
  `supervision`, `self_healing`, `gateway`, `ssh`, `gesture_workflows`,
  `co_adaptation` (use `co_adaptation_config_update`), `air_handoff` and
  `network` (use `mesh_configure`).
- `section: "restrictions"` accepts only `protected_folders`,
  `protected_packages` and `blocked_commands`, each a list of at most 500
  non-empty strings of at most 1024 characters (duplicates are dropped). It
  returns `{ "status": "ok", "values": { ...cleaned lists } }`.
  `sandbox_allowed_commands` cannot be changed over IPC.

#### `get_security_status`
Return both the configured Heliox root policy and whether the current daemon
process actually has elevated OS privileges.

**Params:** `{}`

#### `get_snapshot_status`
Probe the configured pre-destructive-action snapshot backend and report live
readiness. This distinguishes an enabled preference from a usable restore
point/Timeshift/Btrfs backend.

**Params:** `{}`

#### `restart_elevated`
On Windows, request a UAC handoff to a replacement Administrator daemon. The
request is blocked unless `security.root_enabled` is already true. Non-Windows
platforms return `unsupported`; declining UAC returns an error rather than
pretending elevation succeeded.

**Params:** `{}`

#### `reset_config`
Reset persisted configuration fields to `PilotConfig` defaults.

**Params:** `{}`
**Result:** `{ "status": "ok", "runtime_reconciled": true, "kept": ["server", "restrictions"] }`

`server` (the auth token and port), `restrictions` and `first_run_complete` are
kept. The reset is refused with `{ "status": "error", "message": "Stop the
running tasks before resetting settings." }` while a request or an autonomous
job is running. After saving, the daemon rebuilds the model clients, the circuit
breaker and the voice listener from the new values and releases the Gnomon
model, and clears `load_errors`. The `co_adaptation` defaults turn assistance
co-adaptation off and end any open study session; the reset never deletes
co-adaptation participants, study data or assistance rules.

---

### History & Memory

#### `get_history`
Retrieve past interactions from the memory store.

**Params:**
```json
{ "limit": 50, "offset": 0 }
```
Both params are optional.

**Result:**
```json
{
  "entries": [
    {
      "timestamp": "2024-01-15T10:30:00Z",
      "input": "install vim",
      "plan": {},
      "results": [],
      "notes": ""
    }
  ]
}
```

Chat transcripts and durable user memory are deliberately different stores.
The frontend chat-session dialog keeps per-chat UI records locally;
`get_history` returns daemon interaction history used for memory and audit
surfaces.

#### `memory_checkpoint`
Request a SQLite WAL checkpoint for the memory store.

**Params:** `{}`
**Result:** checkpoint status and WAL statistics, or an initialization error.

#### `temporal_memory_status`
Return up to 200 provenance-labelled active/candidate facts, episodes, and
working-memory items for user review.

**Params:** `{ "limit": 50 }`

#### `temporal_memory_retract`
Retract one active or candidate fact without rewriting the append-only
experience ledger.

**Params:** `{ "fact_id": "fact_...", "reason": "Incorrect preference" }`
**Result:** `{ "status": "ok", "fact_id": "fact_...", "fact_status": "retracted" }`

---

### API Key Management

#### `store_api_key`
Store an API key in the operating-system credential store. Heliox uses Windows
Credential Manager, macOS Keychain, or a Secret-Service-compatible Linux
keyring and fails closed if the platform store is unavailable.

**Params:** `{ "provider": "openai", "api_key": "sk-..." }`
**Result:** `{ "status": "ok" }`

Saving the key for the selected cloud provider rebuilds the cloud client through
the model router; generations already using the old client finish before it is
closed. Entries owned by other features (`heliox_mesh`, the connection names
`slack_webhook`, `slack_bot_token`, `slack_channel_id`, `discord_webhook` and
`github_token`, and names starting with `ssh:`, `air_handoff:` or
`plan_secret:`) are refused with
`{ "status": "error", "message": "<name> is managed by its own feature" }`.

#### `delete_api_key`
Delete a stored API key.

**Params:** `{ "provider": "openai" }`
**Result:** `{ "status": "ok" }`

The same reserved names are refused.

#### `list_api_keys`
List all providers with stored keys.

**Params:** `{}`
**Result:** `{ "providers": ["openai", "claude"] }`

---

### Connections (mail, Slack, Discord, GitHub)

Each connection is read from what Settings saved in the operating-system
credential store, then from the environment variable older setups use
(`SMTP_*`, `SLACK_WEBHOOK_URL`, `SLACK_BOT_TOKEN`, `SLACK_CHANNEL_ID`,
`DISCORD_WEBHOOK_URL`, `GITHUB_TOKEN`). A stored secret never comes back to the
window: the answers say whether a connection is set and where from, and for a
webhook its host and last four characters.

#### `connections_status`
**Params:** `{}`
**Result:** `{ "status": "ok", "available": true, "backend": "WinVaultKeyring", "message": "", "connections": { "mail": { "connected": true, "source": "settings", "account": "me@example.com", "environment_also_set": false, "settings_enabled": true }, "slack": { "connected": true, "source": "settings", "webhook": { "host": "hooks.slack.com", "last4": "x9Qa" }, "read_back": true, "bot_token": true, "channel_id": "C0123ABCD", "environment_also_set": true }, "discord": { "connected": false, "source": "", "webhook": null, "environment_also_set": false }, "github": { "connected": true, "source": "environment", "environment_also_set": false } } }`

`source` is `"settings"`, `"environment"` or `""`. `available` is false when the
computer has no usable credential store (for example Linux without a Secret
Service); saving is then refused and environment variables still work.

#### `connection_save`
Save or replace values of one connection; fields left out or empty keep what is saved.

**Params:** `{ "service": "slack", "values": { "webhook_url": "https://hooks.slack.com/services/...", "bot_token": "xoxb-...", "channel_id": "C0123ABCD" } }`
(`discord`: `webhook_url`; `github`: `token`.)
**Result:** the same as `connections_status`, or `{ "status": "error", "message": "...", "field": "webhook_url" }`.
Mail is saved through `update_config` (`email`) and `store_api_key` (`email`), as before.

#### `connection_remove`
Remove what Settings saved for `mail` (the app password), `slack`, `discord` or `github`.
Environment variables are not touched.

**Params:** `{ "service": "discord" }`
**Result:** the same as `connections_status`.

#### `connection_test`
Runs only on the person's click. Slack and Discord post a real test message to
the connected channel and need `"confirm_post": true`; GitHub reads the token's
own user (`GET /user`); mail has no test here (use `email_test_connection`).

**Params:** `{ "service": "slack", "confirm_post": true }`
**Result:** `{ "status": "ok", "message": "Slack accepted the test message." }`

---

### Health & Discovery

#### `ping`
Check connectivity.

**Params:** `{}`
**Result:** `{ "pong": true, "version": "0.10.1" }`

#### `health`
Return daemon-process health: uptime, RSS memory, active WebSocket connections,
loaded agent roles, and how many tasks the event loop holds (the weekly soak watches it for leaks).

**Params:** `{}`
**Result:** `{ "uptime": 42.1, "memory_usage_mb": 180.4, "active_connections": 1, "loaded_agents": [...], "event_loop_tasks": 57, "last_run": null, "ready": { "answers": {...}, "hears": {...}, "speaks": {...} } }`

`last_run` is `null` when the last run ended cleanly, as in `startup_status`.

`ready` is the one answer to "can Heliox take a request, hear me and speak now": three parts, each
`{ "ok": bool, "state": "...", "reason": "..." }` with the reason in the words the person sees (`""` when ok).
The voice bar reads it on opening and every five seconds.

- `answers`: the daemon takes requests and its own handlers answer. `"starting"` (reason
  `"Starting: <stage>"`) until start-up is done, then `"on"`. A language model is not part of it: with no model
  configured, `answers` is still `"on"` (Heliox's own handlers answer: reminders, timers, to-dos, undo, the time),
  and a request that needs a model is told why at that request.
- `hears`: `"off"` when listening is off or never started (no microphone, or the person turned it off),
  `"loading"` ("Getting ready to listen…") while the recognisers have their first inference (the listener's
  own flag, `get_stats()["hears"]`), `"fault"` with the microphone message while the microphone has a fault
  (it wins over loading), `"on"` otherwise. A recogniser that failed its warm-up still counts as done; its own
  status says what is missing. Speech recognition that stopped is a `"fault"` too, with `recogniser` beside the
  reason (the object of `voice_listener_stats`).
- `speaks`: `"on"` when the chosen voice can make sound now: the system voice always, a local voice once
  loaded; `"loading"` ("Getting my voice ready…") while a local voice loads; `"not_loaded"` before a local
  voice's first sentence; `"system_voice"` (ok) while a failed local voice is replaced by the system voice.
  Whether a speaker is attached is not known here: with no sound output, `speaks` can be `"on"`; a changed
  output device is said by `speaker_changed`.

#### `ready`
Return `{ "ready": true }` only when start-up has finished, the orchestrator has registered agents
and every registered agent is running without an error state. While starting:
`{ "ready": false, "startup": {...} }` (fields as `startup_status`).

#### `startup_status`
Whether Heliox has finished starting, and what it is doing meanwhile, in plain words.

**Params:** `{}`
**Result:** `{ "status": "ok", "state": "starting" | "waiting_for_storage" | "ready" | "failed", "stage": "opening Heliox's records", "reason": "", "stages_done": ["checking the data folder", ...] }`

`last_run` appears only when Heliox's last run did not end cleanly (`pilot.system.run_record`, `run_state.json`
in the state folder beside the log; versions before 13 November 2026 kept it in the data folder, read once):

```json
"last_run": {
  "ended": "did not end cleanly" | "stopped with exit code 1" | "stopped answering" | "computer restarted",
  "started_at": 1763031720.5,
  "version": "0.16.0",
  "notice": "Heliox's last run (started 14:02) did not end cleanly. It is running again.",
  "id": "1763031720.5",
  "unclean_today": 1
}
```

- A clean end (stop: a signal, `daemon_stop`, the app quitting, updating, repairing or removing Heliox, which ask
  first) leaves no `last_run`. So does a copy replaced on purpose (`--replace-pid`).
- An unclean end is never called a crash: sleep, a forced shutdown, a power cut and ending the process in the task
  manager look the same.
- `"computer restarted"`: the system booted after that run started. Its `notice` is `null`, and the window says
  nothing.
- An exit code or "stopped answering" is said only when the desktop app's supervisor restarted Heliox and passed
  what it saw (`HELIOX_PREVIOUS_EXIT`).
- The window shows `notice` once per `id`. A run record that could not be read is replaced and not reported.
- `unclean_today` counts today's unclean ends, without computer restarts.

#### `system_info`
Return exact HUD metrics for CPU, memory, disk, hostname, and uptime.

#### `get_uptime`
Return formatted host uptime such as `"3h 12m"` or `"2d 4h 8m"`.

#### `system_status`
Return platform information.

**Params:** `{}`
**Result:** `{ "platform": { ... }, "capabilities_count": 162 }`

#### `capabilities`
List all available action types.

**Params:** `{}`
**Result:** `{ "action_types": ["file_read", "file_write", ...], "count": 162 }`

#### `list_ollama_models`
Discover locally available Ollama models.

**Params:** `{}`
**Result:** `{ "models": ["llama3.1:8b", "mistral:7b"], "available": true }`

#### `subscription_status`

Probe one official local CLI without exposing account identity or credentials.
Codex counts as a subscription only when `codex login status` reports a ChatGPT
login; an API-key login is deliberately not relabelled as subscription access.

**Params:** `{ "provider": "codex"|"claude", "refresh": true }`

**Result:** installation, authentication, subscription, version, safe status
message, last-call usage, and daemon-session usage. Usage separates provider
input, cached input, uncached input, output, Heliox prompt characters, and the
Heliox prompt-token estimate when the CLI reports those fields.

#### `subscription_login`

Start the provider's official browser login command in the background. Heliox
does not receive the browser callback or credential. The UI must call
`subscription_status` after the user completes the provider-owned flow.

**Params:** `{ "provider": "codex"|"claude" }`

**Result:** `{ "status": "started"|"missing"|"error", "message": "..." }`

### Secure productivity integrations

These desktop-only methods configure integrations without putting credentials
in plans or configuration files. Secrets are stored in the operating-system
keyring and are unavailable to the MCP and neural sidecar roles.

| Method | Contract |
|---|---|
| `calendar_test_connection` | Authenticate to the enabled HTTPS CalDAV account and list calendar names without changing events. |
| `email_test_connection` | Authenticate to the enabled IMAP account without reading or changing messages. |
| `ssh_list_hosts` | Return allowlisted aliases and credential-readiness booleans; never key material or provider identifiers. |
| `ssh_set_enabled` | Persist the global SSH integration switch without deleting saved hosts. Turning it on asks first in the daemon's approval dialog ("Let Heliox run commands on your SSH hosts"); turning it off is free. A no returns `{ "status": "cancelled" }`. |
| `ssh_save_host` | Validate and persist one host alias; store its private key/passphrase only in the OS keyring. A new alias, or one moved to another address, account or port, asks first in the daemon's dialog, naming it ("Let Heliox sign in to builder@10.0.0.7:2222"); so do turning its host key check off and `enabled: true` on an SSH that is off. A no returns `{ "status": "cancelled" }` and stores nothing, the key included. A new key for the same place asks nothing. Malformed requests are refused before anything is asked. |
| `ssh_delete_host` | Remove one alias and its associated keyring credentials. |
| `ssh_test_connection` | Authenticate to one allowlisted alias without executing a remote command. |

SSH commands and scripts remain approval-gated system-modification actions even
after a connection test succeeds.

### Air Handoff

Air Handoff is an opt-in, same-LAN, one-target transfer surface. Pairing uses an
ephemeral QR payload; content is encrypted per paired device, and the receiver
exposes no computer-control tools. With `accept_requests` on, a paired phone may also
`POST /api/requests` an AES-GCM-encrypted (`request-v1`), HMAC-signed request of up to
500 characters and read its requests' status from `GET /api/requests` (`requests-v1`).
A request never runs on the phone's say-so: see `phone_request_run`.

| Method | Contract |
|---|---|
| `air_handoff_status` | Return receiver state, paired devices, and the current draft metadata. |
| `air_handoff_set_enabled` | Atomically persist the switch and start/stop the local receiver. Turning it on asks first in the daemon's approval dialog ("Let phones on your network reach Heliox"); a no returns `{ "status": "cancelled" }` and starts nothing. Turning it off is free. |
| `air_handoff_start_pairing` | Create a short-lived QR pairing payload, after the person approves it in the daemon's dialog, every time ("Pair a new phone with Heliox"); a no returns `{ "status": "cancelled", "message": "No phone was paired." }` and no code is made. |
| `air_handoff_cancel_pairing` | Expire the current pairing offer. |
| `air_handoff_revoke_device` | Revoke one paired receiver by daemon-issued device ID. |
| `air_handoff_grab` | Stage a screenshot or a bounded text value (`kind`: `screenshot` or `text`). |
| `air_handoff_drop` | Encrypt and deliver the staged draft to one explicitly selected device. |
| `air_handoff_cancel` | Discard the staged draft without sending it. |

---

### Agent Routing & Orchestration

#### `agent_routing`
Dry-run routing analysis: which specialist agent(s) would handle a given input.

**Params:** `{ "input": "write a Python script" }`
**Result:**
```json
{
  "input": "write a Python script",
  "assigned_agents": ["code_agent"],
  "enhanced_prompt": "...",
  "is_multi_agent": false,
  "orchestrator": {
    "input": "write a Python script",
    "assigned_agents": ["code_agent"],
    "assigned_specialists": [
      {
        "agent_key": "CodeAgent",
        "role": "code_agent",
        "display_name": "Code Agent",
        "matches": 2,
        "quality_score": 0.5
      }
    ],
    "is_multi_agent": false,
    "routing_basis": "capability_contract"
  }
}
```

Preview keywords and descriptions explain routing but do not create execution
authority. Actual provider selection also requires exact capability support and
uses persisted callback-observed outcome quality.

#### `agent_stats`
Performance statistics for all registered specialist agents.

**Params:** `{}`
**Result:** agent performance statistics dict.

#### `agent_capabilities`
List capabilities of every registered agent.

**Params:** `{}`
**Result:** capabilities dict grouped by agent role.

#### `agent_spawn`
Dynamically spawn a new specialist agent.

**Preferred params:** `{ "agent_name": "VisionAgent" }`

`agent_name` is a concrete class discovered by `AgentRegistry`. The legacy
`{ "role": "code_agent" }` form remains for the original compatibility roles
but is not the extensibility path.

**Result:** `{ "status": "spawned", "agent_id": "vision_agent_ab12cd", "agent_name": "VisionAgent" }` or `{ "status": "error", "message": "..." }`

#### `agent_mesh_status`

Return the live provider, authority, budget, routing-quality, and action
coverage contract.

**Params:** `{}`

The current `main` runtime reports 21 executable specialists, 162 declared and
available action types, and an empty `uncovered_action_types` list. Clients must
surface exact uncovered names as a release-blocking warning rather than hiding
coverage regression.

**Result (abbreviated):**

```json
{
  "enabled": true,
  "total_specialists": 21,
  "executable_specialists": 21,
  "registered_action_types": 162,
  "available_action_types": 162,
  "coverage_complete": true,
  "uncovered_action_types": [],
  "specialists": []
}
```

---

### Intelligence, durability, and evolution

These RPCs expose the implemented intelligence layers. They do not bypass the
normal execution or promotion gates.

| Method | Purpose |
|--------|---------|
| `resume_task` | Resume an interrupted durable task using its hashed-capability token |
| `temporal_memory_status` | List provenance-labelled active/candidate facts, episodes, and working state |
| `temporal_memory_retract` | Explicitly retract one fact by `fact_id` |
| `companion_speech_status` | Inspect the single priority speech channel and current owner |
| `risk_gate_status` | Inspect structured, learned-risk, and optional UI-JEPA availability/evidence |
| `online_learning_status` | Inspect verified labels, transitions, replay, drift, routines, corrections, and privacy state |
| `online_learning_reset` | Forget online model state without deleting or mutating the experience ledger |
| `strategy_evolution_status` / `strategy_candidates` | Inspect inert strategy candidates and active assignments |
| `strategy_propose` / `strategy_reflect` | Create inert strategy candidates |
| `strategy_record_isolated` / `strategy_start_shadow` / `strategy_record_shadow` | Supply isolated and shadow evidence |
| `strategy_start_canary` / `strategy_record_canary` | Start and record an explicitly consented canary |
| `strategy_promote` / `strategy_rollback` | Exact-ID human promotion or reversible rollback. Promotion asks first in the daemon's approval dialog, showing the new instructions; the client's `actor`, `confirmation` and reported scores are not the approval, and a no returns `{ "status": "cancelled" }`. Rollback is free |
| `evolution_status` / `evolution_runs` / `evolution_candidates` | Inspect the isolated engineering harness |
| `evolution_create_run` / `evolution_generate_candidates` / `evolution_evaluate` | Create and evaluate two-to-eight inert patches in detached Docker worktrees |
| `evolution_request_promotion` | Archive an exact-candidate promotion request for external review; it cannot merge or push |

`resume_task` requires `resume_token`; unauthenticated durable-plan resume is
rejected. `strategy_start_canary` requires an identified `actor` and
`consent_confirmed: true`. Strategy promotion/rollback and evolution promotion
requests require the exact candidate ID in `confirmation`. Automatic promotion
is disabled.

---

### Local MCP Bridge

The local stdio MCP server authenticates to this WebSocket API as the
`mcp_local` role using a separate rotated runtime token. It has an explicit
ten-method allowlist: `health`, `ready`, `system_status`, `capabilities`,
`agent_capabilities`, and the five methods below. It cannot call `execute`,
`confirm`, configuration, credential, neural, or arbitrary RPC methods.

| Method | Purpose |
| --- | --- |
| `mcp_plan_task` | Produce a non-binding, side-effect-free task preview. |
| `mcp_typed_decision` | Optionally score a bounded dynamic yes/no, choice, or ordered-option request with the local research model; never authorizes actions. |
| `mcp_submit_task` | Replan and enqueue an MCP-owned durable task; return immediately. |
| `mcp_task_status` | Read approval, progress, and terminal result for an MCP-owned task. |
| `mcp_cancel_task` | Cancel an MCP-owned task and deny any pending approval wait. |

`mcp_typed_decision` accepts a JSON-object `state`, `kind` (`noul`, `choice`,
or `score`), `question`, and two to 64 unique `options`. It returns a local
research-only score with `execution_authority: false`; it is disabled by
default, requires explicit local artifact paths and a supported CUDA runtime,
never downloads weights, and does not write the request to disk. It cannot feed
the planner or approval pipeline.

`mcp_submit_task` accepts `input` plus an optional `session_id`. It returns a
`task_id` and an accepted/planning state, not an execution result. Every action
is presented in the Heliox UI for confirmation. There is deliberately no MCP
RPC for approval. `mcp_task_status` and `mcp_cancel_task` reject tasks that are
not owned by `mcp-local`.

---

### Multimodal Input

#### `voice_event`
Feed a voice transcript to the fusion engine.

**Params:**
```json
{ "transcript": "open terminal", "confidence": 0.95, "is_final": true }
```

**Result:**
```json
{ "status": "fused", "intent": { "command": "open terminal", "confidence": 0.95 } }
```
`status` is `"fused"` when a complete intent was produced, or `"buffered"` when the engine is waiting for more input.

#### `gesture_event`
Feed a gesture event to the fusion engine.

**Params:**
```json
{
  "gesture": "thumbs_up",
  "confidence": 0.88,
  "data": { "x": 320, "y": 240, "velocity": 0.5 }
}
```
**Result:** same shape as `voice_event`.

#### `gaze_event`
Feed a coarse gaze-region reading to the fusion engine (see GESTURES.md's
"Gaze Tracking" section). Only ever a region label + confidence — never
raw face landmarks or video.

**Params:**
```json
{ "region": "left", "confidence": 0.72 }
```
`region` is one of `"center"`, `"left"`, `"right"`, `"up"`, `"down"`.

**Result:**
```json
{ "status": "ingested" }
```
`status` is `"ingested"` (the reading was buffered — gaze never itself
produces a fused intent, only voice/gesture do, using gaze as
disambiguating context), `"ignored"` when `config.vision.gaze_tracking_enabled`
is off, or `"error"` when the fusion engine isn't initialized.

#### `multimodal_stats`
Return fusion engine statistics.

**Params:** `{}`
**Result:** fusion engine stats dict.

---

### Neural Intent Research Controls

Daemon RPC uses three authenticated roles. The UI retains the ordinary daemon
token. The one allowed `pilot-neurod` connection authenticates with a separate
short-lived sidecar token and can call only the methods marked Sidecar below.
The local MCP bridge uses its own token and the narrow allowlist documented
above. Role violations return method-not-available before a handler runs.

| Method | Role | Purpose |
|--------|------|---------|
| `neural_status` | UI, Sidecar | Read state, capabilities, fixed goals, quality and bounded audit status |
| `neural_stage_task` | UI | Stage one explicit text-authored goal for later neural focus/select |
| `neural_remove_staged_task` | UI | Remove an unlaunched staged goal by daemon-issued UUID |
| `neural_connect` | Sidecar | Register one strict `NeuralStreamDescriptorV1` session |
| `neural_begin_calibration` | UI | Move the current session into explicit calibration |
| `neural_finish_calibration` | Sidecar | Bind verified artifact, subject pseudonym, decoder version and held-block metrics |
| `neural_arm` | UI | Arm `navigate` or `safe_desktop` with explicit non-neural authorization |
| `neural_intent_preview` | Sidecar | Submit one signed, expiring `NeuralIntentV1` candidate |
| `neural_observation` | Sidecar | Publish a bounded quality/artifact/buffer summary; no samples |
| `neural_commit` | UI | Commit the current preview by UUID and expected state revision |
| `neural_disarm` | UI, Sidecar | Immediately return to observe-only/disconnected safety state |
| `neural_stimulus_marker` | UI | Write one daemon-stamped grid/target marker |
| `neural_stimulus_markers` | Sidecar | Read new markers after a sequence for local recording/epoching |

`neural_connect` params contain `descriptor` with schema version, UUID,
`evidence_kind` (`synthetic`, `recorded_eeg`, `live_eeg`, or legacy `unknown`),
pseudonymous source, transport, sample rate, channel metadata, reference,
optional calibration hash, sequence start, and monotonic start. Unknown fields,
invalid ranges, inconsistent channels, and unsupported versions reject.

`neural_stage_task` accepts a 3-2000 character `goal`, an optional 1-80
character `label`, and an optional bounded conversation `session_id`. At most
eight tasks are held in memory. The response exposes their opaque task and
command IDs, but the sidecar cannot call either staging method or place goal
text in a signed intent. Neural selection therefore launches prior explicit
text rather than treating EEG as a natural-language channel. The launched job
uses the normal autonomous decomposition, specialist routing, permissions,
confirmation, verification, cancellation, and progress notifications.

`neural_finish_calibration`:

```json
{
  "session_id": "6eaf...",
  "calibration_id": "4ad7...",
  "subject_key": "local-subject-1",
  "decoder_version": "34bc...",
  "metrics": {
    "epoch_count": 24,
    "block_count": 6,
    "balanced_accuracy": 0.84,
    "expected_calibration_error": 0.08,
    "per_class_recall": {
      "focus_left": 0.83,
      "focus_right": 0.85,
      "select": 0.82,
      "cancel": 0.86
    }
  }
}
```

`neural_arm` accepts only a current `session_id`, `scope` (`navigate` or
`safe_desktop`), and `user_authorized: true`. `physical_goal` always rejects.

`neural_intent_preview` carries the strict signed envelope under `intent`.
Accepted candidates produce `status: "previewed"` with `preview_id`,
`intent_id`, resolved canonical goal, scope, state revision, cancellation/
expiry timestamps, world-model assessment, non-neural approval requirement,
and a raw-media-free fusion summary. Cancel returns `status: "cancelled"` and
disarms without creating a preview.

`neural_commit`:

```json
{
  "preview_id": "2d7e...",
  "expected_revision": 5,
  "world_model_approved": false
}
```

The UI calls commit only after the preview's cancellation interval. A world-
model warning requires a distinct UI approval and `world_model_approved: true`;
neural repetition is not approval. A missing, stale, expired, raced, replayed,
or already-consumed preview returns `status: "rejected"`. There is no automatic
retry.

`neural_observation` accepts `quality`, `buffered_samples`, `dropped_samples`,
and `observed_at_ns`. `quality` contains only the enum, artifact flags, bounded
metrics, and reasons defined in `SignalQualitySummary`—never raw EEG or feature
vectors.

`neural_stimulus_marker` accepts active `session_id`, optional registered
`target_id`, event (`grid_shown`, `grid_hidden`, `target_on`, `target_off`), and
the client's display-performance timestamp. The daemon assigns authoritative
order and `received_monotonic_ns`. Sidecar reads use
`{"after_sequence": 12}`. The queue is bounded.

See [Neural Intent Research Controls](docs/NEURAL_INTENT.md) for the complete
state machine, security boundary, and honest N0-N3 evidence.

---

### Gesture Cursor Control (browser/dev-mode fallback)

`cursor_move`/`cursor_click` are the **degraded fallback path** for the
continuous gesture-to-cursor bridge (see GESTURES.md) — used when testing
the wiring in a plain browser (`npm run dev`) without a compiled Tauri
binary. The primary, real-time path never touches these RPCs at all: it's a
native Rust Tauri command (`move_gesture_cursor`/`click_gesture_cursor` in
`tauri-app/src-tauri/src/commands.rs`, backed by the `enigo` crate) invoked
directly over the Tauri IPC bridge, in-process, with no WebSocket round-trip.
The daemon path exists only because the daemon's `mouse_move` (pyautogui,
300ms tween + 50ms pause per call) plus a fresh WebSocket connection per
invocation cannot sustain the bridge's ~30fps update rate.

Both bypass Planner/Executor/confirmation entirely — `MOUSE_MOVE`/
`MOUSE_CLICK` are Tier 1 (USER_WRITE), already never requiring confirmation.

#### `cursor_move`
Move the OS mouse cursor to an absolute screen position via
`pilot.system.input_control.mouse_move(x, y, duration=0.0)`.

**Params:** `{ "x": 640, "y": 400 }`
**Result:** `{ "status": "ok", "message": "Moved mouse to (640, 400) [absolute]" }`, or `{ "status": "error", "message": "x/y must be integers" }`.

#### `cursor_click`
Click at a screen position via `pilot.system.input_control.mouse_click(x, y, button="left")` — the gesture-cursor bridge passes the same coordinates it last sent to `cursor_move`.

**Params:** `{ "x": 640, "y": 400 }`
**Result:** `{ "status": "ok", "message": "Clicked (left, 1x) at (640, 400)" }`

---

### Interaction state and daemon speech

#### `interaction_status`
Return the one current text/voice interaction snapshot: `interaction_id`,
`source`, `phase`, redacted/bounded `user_input`, display `message`, `active`,
`sequence`, elapsed time, and update time.

#### `list_audio_input_devices`
List microphone inputs compatible with Heliox's recording format. Stable
identifiers are suitable for `voice.input_device`; unavailable devices return
a clear error instead of silently selecting another microphone.

#### `speak_text`
Send UI text through the daemon's single speech coordinator and configured
Kokoro/Pocket/OS-native engine.

**Params:** `{ "text": "Done", "channel": "final_answer", "dedupe_key": "task:123" }`
**Result:** `{ "status": ..., "message": ... }` from the speech outcome: `"spoken"` (message "Spoken: ..."),
`"interrupted"`, `"suppressed"`, `"cancelled"`, `"superseded"`, `"dropped"`, `"error"`, or `"no_voice"`: the voice
failed or there is none, so nothing was heard; `message` is one plain sentence about what to check.
`"suppressed"` is also the answer for every line while `voice.speak_aloud` is false ("Speak aloud" in Settings, Voice;
on by default, and a config without the key speaks): the window then shows the text and does not speak it in the
browser. The one exception is the voice test in Settings, whose `dedupe_key` starts with `voice-test:`: it plays.
With `speak_aloud` false, `voice_prepare` answers `started: false` and no voice is loaded ahead.

#### `stop_speech`
Immediately stop daemon-side speech playback and release the speech channel.

**Params:** `{}`

---

### Task Decomposition & Simulation

#### `decompose_task`
Break a complex goal into a dependency-ordered subtask tree.

**Params:** `{ "goal": "set up a Python web server with nginx" }`
**Result:** decomposed task tree dict.

#### `simulate_plan`
Dry-analyze a pending plan for impact (no execution).

**Params:** `{ "plan_id": "a3b2c1f5" }` (must be a plan currently awaiting confirmation)
**Result:** impact report dict.

---

### Prompt Improvement

#### `prompt_strategies`
Return proven prompt strategies for a task type.

**Params:** `{ "query": "file operations" }`
**Result:** `{ "strategies": "Use absolute paths. Check permissions before writing..." }`

#### `prompt_stats`
Return prompt improvement statistics.

**Params:** `{}`
**Result:** stats dict.

---

### Plugin Ecosystem

#### `plugin_list`
List all loaded plugins and their stats.

**Params:** `{}`
**Result:** plugin registry stats dict.

#### `plugin_tools`
List all tools exposed by loaded plugins.

**Params:** `{}`
**Result:** `{ "tools": [ { "name": "...", "description": "..." }, ... ] }`

#### `plugin_toggle`
Enable or disable a plugin by name.

**Params:** `{ "name": "my_plugin", "enabled": true }`
**Result:** `{ "success": true, "plugin": "my_plugin", "enabled": true }`

#### `plugin_market_list`
Load the approved GitHub catalog and merge it with installed local-only
plugins. Each item reports `installed`, `local_only`, catalog `source`, and the
submission URL. A catalog/network failure returns an empty list plus `error`;
it never turns an unapproved package into a marketplace item.

#### `plugin_install`
Install one exact catalog-approved, hash-verified package.

**Params:** `{ "plugin_name": "weather" }`
**Result:** the verified installation record, or `{ "error": "..." }`.

#### `plugin_uninstall`
Remove one validated local plugin directory and refresh planner/mesh inventory.

**Params:** `{ "plugin_name": "weather" }`

#### `plugin_create`
Create and locally sign a development plugin. It remains `local_only` until a
reviewed marketplace pull request is merged.

**Params:** `{ "name": "my-plugin", "version": "1.0.0", "description": "...", "author": "...", "tools": [...], "code": "..." }`

#### `plugin_run_tool`
Run an installed tool as one step of a plan: the daemon asks in the approval dialog first (plan id
`plugin-<id>`, the `plugin_call` action shown, and whether a trusted key vouched for the plugin or only its own
key did), then runs it through the executor (validator, receipts, undo) and the plugin registry's capability broker.

**Params:** `{ "tool_name": "get_weather", "args": { "city": "Delhi" } }`
**Result:** `{ "result": ... }`, `{ "status": "cancelled", "error": "Not run: ..." }` when not approved, or a clear
registry/tool error. `plugin_list` gives each plugin's `verified`: false when it is signed only by its own key
(every plugin `plugin_create` writes), true when a trusted key vouched for it.

See [Plugin Marketplace](docs/PLUGIN_MARKETPLACE.md) for moderation,
capabilities, package hashes, and runtime isolation.

---

### Skill Registry

#### `skills_list`
Return all currently loaded declarative skills.

#### `skills_reload`
Reload configured skill search directories, refresh planner context, and return
one success/error record per source file.

#### `skills_load_report`
Return the last skill-load records and the exact search directories used.

---

### Subconscious / Persona Agent

#### `persona_rules`
Return all learned persona rules and preferences.

**Params:** `{}`
**Result:** persona context and statistics dict.

#### `persona_consolidate`
Force a consolidation cycle to extract rules from recent history.

**Params:** `{}`
**Result:** consolidation result dict.

#### `persona_add_preference`
Manually record a user preference.

**Params:** `{ "key": "editor", "value": "neovim" }`
**Result:** `{ "status": "ok", "key": "editor", "value": "neovim" }`

#### `subconscious_stats`
Return subconscious agent statistics.

**Params:** `{}`
**Result:** stats dict.

---

### Screen Vision

#### `screen_context`
Return the current screen context summary.

**Params:** `{}`
**Result:** `{ "summary": "VS Code is open with main.py", ... }`

#### `screen_current_app`
Return the currently active application name.

**Params:** `{}`
**Result:** `{ "active_app": "code" }`

#### `screen_vision_stats`
Return screen vision statistics.

**Params:** `{}`
**Result:** stats dict. `interval_seconds` is the setting. `current_interval_seconds` is the interval now: the same
while the person is active, longer while nothing changes. `not_looking` is `"locked"` or `"display_off"` while no
picture is taken for that reason, else `""`.

#### `screen_vision_toggle`
Start or stop the screen vision agent.

**Params:** `{ "enabled": true, "interval_seconds": 3.0, "enable_describe": false }`
**Result:** `{ "status": "ok", "enabled": true }`

#### `take_screenshot`
The Dashboard's "Take Screenshot": the whole screen, saved as a PNG in the Pictures known folder on Windows (which
follows a redirected or OneDrive Pictures), in the folder chosen in macOS's Screenshot app (else the Desktop), and in
XDG_PICTURES_DIR on Linux (the translated name from user-dirs.dirs, else the home folder). The Dashboard shows the
returned path. On Wayland it goes through the desktop's Screenshot portal, then gnome-screenshot,
then grim; on X11 gnome-screenshot, then scrot.

**Params:** `{}`
**Result:** `{ "status": "ok", "path": "/home/sam/screenshot_20261113_101500.png" }`, or
`{ "status": "error", "message": "..." }`

---

### Cognitive Intelligence

#### `cognitive_stats`
Return statistics for all cognitive subsystems.

**Params:** `{}`
**Result:**
```json
{
  "cognitive_engine": { ... },
  "attention_ui": { ... },
  "stress_gate": { ... },
  "intent_predictor": { ... }
}
```

#### `cognitive_state`
Return the current predicted cognitive state.

**Params:** `{ "stimulus": "optional description" }`
**Result:** cognitive state dict.

#### `attention_toggle`
Enable or disable attention-aware notification scoring.

**Params:** `{ "enabled": true }` (`enabled` is optional; omit to toggle)
**Result:** `{ "enabled": true }`

#### `stress_gate_toggle`
Enable or disable stress-aware task gating.

**Params:** `{ "enabled": true }`
**Result:** `{ "enabled": true }`

#### `intent_predictor_toggle`
Enable or disable JARVIS-mode intent prediction.

**Params:** `{ "enabled": true }`
**Result:** `{ "enabled": true }`

#### `cognitive_model_toggle`
Load, unload, or query the cognitive engine.

**Params:** `{ "action": "load" }` — `action` is `"load"`, `"unload"`, or `"status"` (default)
**Result:**
```json
{ "loaded": true, "fallback": false, "available": true }
```

---

### Voice Listener (JARVIS Mode)

#### `voice_listener_start`
Start the continuous voice listener. Wake words remain supported, but
`voice.continuous_conversation_enabled` defaults to true, so complete
utterances can be routed without repeating the wake phrase while listening is
on. The listener suppresses Heliox's own TTS and uses a bounded follow-up
window after answers.

**Params:** `{ "wake_words": ["hey heliox", "heliox", "hey pilot"] }`
**Result:** `{ "status": "started", "message": "...", "wake_words": ["hey heliox", ...] }`

#### `voice_listener_stop`
Stop the voice listener.

**Params:** `{}`
**Result:** `{ "status": "stopped", "message": "..." }`

#### `voice_listener_stats`
Return voice listener statistics.

**Params:** `{}`
**Result:** stats dict. Turn-taking fields: `turn_detection` (`smart_turn` or `silence`), `turn_detector_ready`,
`turn_detector_error`, `last_turn_probability` (Smart Turn's last "the sentence is finished" probability),
`last_endpoint_reason` (`smart_turn`, `silence` or `max_duration`), `last_endpoint_ms` (the silence that ended
the last turn), `streaming_ready`, `streaming_error` and `last_transcription_engine` (`streaming`, `whisper` or
`parakeet`). `final_pass` is the recogniser whose words are acted on (`whisper` or `parakeet`), and
`final_pass_notice` says why Parakeet is not in use when `voice.final_pass` asks for it. `voice_loaded` is true
only when Heliox can speak now without loading its voice (always true for the system voice; false while a local
voice failed and the system voice stands in), and `voice_loading` while a load is under way. Both are present
when the listener is off too. `last_voiced_seconds` is the voice in the last utterance, without pre-roll or
trailing silence. `follow_up_counts` is `{ "since": "YYYY-MM-DD", "taken": n, "at_least_1": n, "at_least_2": n,
"at_least_3": n }`: follow-ups Heliox took, and how many came after at least 1, 2 or 3 utterances the listener left
out since Heliox last spoke. Four numbers and a day, kept on this computer only (pilot.conversation.follow_up_counts).
`recogniser` is present when the listener is off too: `{ "stopped": false }`, or, once the process the local speech
recognisers run in (`pilot.system.asr_process`) has crashed or hung twice within a day,
`{ "stopped": true, "message": "...", "detail": "...", "advice": "...", "at": 1766534400.0 }`: the sentence the person
sees, what happened with the versions of the packages involved, what to try, and when (Unix time).

While listening, a stop arrives as `voice_status`: `"hearing_loading"` with "Speech recognition stopped. Starting it
again…" when it is started again (then `"hearing_ready"`), or `"recogniser_stopped"` with `message`, `detail`, `advice`
and `new` (false when the stop was remembered from an earlier start of Heliox) when it stays stopped.

#### `voice_recogniser_retry`
The person's "Try again" after speech recognition stopped: one more try, at once when listening is on. A further stop
within a day leaves it stopped again.

**Params:** `{}`
**Result:** `{ "status": "ok", "message": "Starting speech recognition again." }`

#### `voice_follow_up_counts_reset`
Start the follow-up counts again from zero, from today.

**Params:** `{}`
**Result:** `{ "status": "ok", "follow_up_counts": { "since": "...", "taken": 0, ... } }`

#### `question_counts`
How often Heliox asked which thing was meant, and how the questions ended (`pilot.conversation.open_question`).

**Params:** `{}`, or `{ "reset": true }` to start again from zero, from today.
**Result:** `{ "status": "ok", "question_counts": { "since": "YYYY-MM-DD", "plans": n, "asked": n, "answered": n,
"dropped": n, "moved_on": n, "unanswered": n } }`. `plans` is how many plans were looked at. Six numbers and a day,
kept on this computer only.

#### `voice_listen_now`
The microphone button while always-listening is on: the next sentence (within `seconds`, default 10) is taken
as addressed to Heliox without the wake phrase, as if the person had said "Hey Heliox". Broadcasts
`voice_status` `{ "status": "listening" }`.

**Params:** `{ "seconds"?: number }`
**Result:** `{ "status": "listening" }`, or `{ "status": "error", "message": "Voice listening is off." }`

#### `voice_new_conversation`
Start a clean spoken conversation. Voice requests use the session `voice`; after this call the planner reads
only the voice turns that come after it (earlier turns stay in `get_history` and search). Also closes any open
follow-up window or interruption, so the next sentence needs the wake phrase. The capture harness calls it at
the start of every take.

**Params:** `{}`
**Result:** `{ "status": "ok", "earlier_turns": number }` (how many voice turns the planner no longer sees)

#### `speech_models_list`
The speech models Heliox can download (the catalogue in `daemon/pilot/system/speech_models.json`, which the
first-run screen also bundles), with what is on disk.

**Params:** `{}`
**Result:** `{ "status": "ok", "active": id | "", "models": [{ "id", "title", "purpose", "languages", "licence",
"source", "download_bytes", "disk_bytes", "required_for", "part_of_voice", "installed", "partial_bytes", "path" }],
"voice": { "language", "engine", "voice", "change", "download_bytes", "say" }, "engine_suggestion": { "engine",
"voice", "download_bytes", "say" } | null, "voices_aside": [{ "engine", "voice", "reason": "missing" | "no sound",
"download_bytes", "download_ok", "download_reason", "speaking", "say", "downloading" }] }` (`voices_aside`: voices put
aside this session, and the chosen voice when its file is not on the computer, each with what its button needs)

`voice` is the voice for the person's voice language (`pilot/system/voice_by_language.py`): `say` is one sentence
for the person about what they will hear (for German, with no Kokoro voice: the replies read with English sounds,
and where to add a German system voice), and `change` is true when `voice_for_language_apply` would change their
voice.

#### `voice_for_language_apply`
The person accepted the voice offered in `speech_models_list`'s `voice`: Kokoro's voice of their language
(`voice.tts_engine` and `voice.tts_voice`) or a system voice of it (`voice.tts_engine = "os_native"` and
`voice.system_voice`). Nothing is downloaded by this call; Kokoro fetches its voice file (about 0.5 MB) the first
time it speaks. Broadcasts `config_updated`.

**Params:** `{}`
**Result:** `{ "status": "ok", "language", "engine", "voice", "change", "download_bytes", "say" }` (the plan after
the change, so `change` is false)

Accepting sets `voice.tts_voice_chosen`, so a face chosen later offers its voice instead of switching to it.

#### `face_voice`
The voice a face pack names (`"voice": {"kokoro", "hint"}` in its manifest, `docs/FACE_PACKS.md`), for Settings'
Face row (`pilot/system/face_voice.py`). The daemon itself applies the face's voice whenever `face.pack` is set, by
any route (`update_config` from any client, a spoken setting, `config.toml` read at start or reloaded after a hand
edit): it switches `voice.tts_voice` to the face's voice when `voice.tts_voice_chosen` is false (the person never
picked a voice) and the voice file is on disk, and leaves `tts_voice_chosen` false. `update_config` for
`face.pack` then answers with `"face_voice"`, this call's result for that face. `apply` `""` says what fits, and
while that switch holds it answers `switched: true` with the sentence saying so. `"auto"` applies the same rule on
request (for windows that still send it). `"accept"`, the row's one
control, uses the voice offered and sets `tts_voice_chosen`. Nothing is downloaded by this call: a voice file not
on disk is fetched by Kokoro the first time it speaks (about 0.5 MB). With another engine, or a voice language the
face's voice does not speak, nothing changes (in another language a Kokoro voice of it matching `hint` may be
offered). Broadcasts `config_updated` when the voice changed. `update_config` with `voice.tts_voice` also sets
`tts_voice_chosen`; a config file written before that field existed reads it as true.

**Params:** `{ "voice": string, "hint"?: "feminine" | "masculine", "apply"?: "" | "auto" | "accept" }`
**Result:** `{ "status": "ok", "switched": boolean, "voice", "action": "none" | "same" | "offer" | "fetch" |
"unavailable", "download_bytes", "say" }` (`say`: one sentence for the row; after a switch, what changed)

#### `voice_download`
A local voice by engine and name, with or without a face, for Settings, Voice (`pilot/server.py`,
`pilot/system/voice_fetch.py`). `apply` `""` says whether its own file is on the computer and what its download
takes; `"download"` is the person's button: it fetches that file into the place the engine itself reads it, then the
voice says a test sentence (`LocalTTSWorkerManager.prove_voice`) and only then speaks, between two replies. A voice
file is never fetched any other way: once an engine's model is on the computer its worker runs with Hugging Face
fetching off (`local_tts_worker.voices_offline`). Without a network the download is refused with the reason.
Broadcasts `voice_status` with `status` `"voice_downloaded"` or `"voice_download_failed"`; a voice put aside is
announced as `voice_status` `"voice_put_aside"` (`engine`, `voice`, `reason`, `speaking`, `download_bytes`, `message`).

**Params:** `{ "engine": "kokoro_tts" | "pocket_tts", "voice": string, "apply"?: "" | "download" }`
**Result:** `{ "status": "ok", "installed": boolean, "engine", "voice", "reason", "download_bytes", "download_ok",
"download_reason", "speaking", "say", "downloading": boolean }`

#### `speech_model_download`
Start or resume downloading one model (HTTP Range into `.part` files; SHA-256 checked before it counts) into
`<data dir>/models/<folder>`. Nothing is ever downloaded without this call. One model at a time. When Parakeet is
ready and `voice.parakeet_model_dir` is empty, `voice.final_pass` becomes `parakeet`.

**Params:** `{ "id": string }`
**Result:** `{ "status": "started" | "ready" | "busy" | "error", "message"?, "total"? }`
**Notification:** `speech_model_progress` `{ "id", "state": "queued" | "downloading" | "verifying" | "ready" |
"failed" | "cancelled", "received", "total", "message" }` (at most two a second while downloading; `message` is a
sentence for the person, including what to do after a failure).

#### `speech_model_cancel`
Stop the running download; what was downloaded is kept for the next `speech_model_download`.

**Params:** `{ "id": string }`
**Result:** `{ "status": "cancelling" | "idle" }`

#### `speech_model_remove`
Delete a downloaded model's folder.

**Params:** `{ "id": string }`
**Result:** `{ "status": "removed" | "error", "message"? }`

#### `voice_recognition_test`
Capture one utterance and return its transcript without executing it. If
continuous listening is off, a temporary listener is started for the test and
stopped afterwards.

**Params:** `{ "timeout_seconds": 12 }` (clamped to 3-30 seconds)
**Result:** `{ "status": "ok", "transcript": "...", "language": "en", "latency_ms": 840, "whisper": "...",
"parakeet": "..." }` (`whisper` and `parakeet` are each recogniser's own words before the wake phrase is merged in,
"" when that recogniser did not run), or `{ "status": "error", "message": "..." }` when nothing was recognized
before the timeout.

Recognized commands enter the same `execute` handler and observable
`interaction_state` phases as typed commands. During active work, ordinary
speech is a live correction; “quick question …” receives an answer without
interrupting, and “next task …” queues a new guarded task.

---

### Voice Calibration (on-device continual learning)

`reset_wake_calibration`/`list_wake_variants`/`voice_wake_teach`/`remove_wake_variant` back the Settings → Voice
Calibration UI (see GESTURES.md's gesture-side "Gesture Calibration" for the
parallel frontend feature). Both are direct handlers, bypassing Planner/
Executor entirely — same pattern as `cursor_move`/`cursor_click` above.

The underlying `WakeWordCalibrator` (`daemon/pilot/system/voice_calibration.py`)
is a fallback tried only after `_listen_loop()`'s fixed exact-substring
wake-word match misses: it learns accent/mic-specific near-miss transcripts
that are followed shortly after by a real wake-word hit, and once a variant
has accumulated `PROMOTION_THRESHOLD` (5) such confirmations it's trusted
going forward. Storage is a local JSON file at
`~/.cache/heliox/voice_calibration/wake_variants.json` — no audio, no general
transcripts, nothing transmitted anywhere.

#### `reset_wake_calibration`
Clear all learned wake-word variants and delete the on-device store. If a
voice listener is currently running, its live calibrator is reset in place
so the change takes effect without restarting the listener.

**Params:** `{}`
**Result:** `{ "status": "ok" }`

#### `list_wake_variants`
List learned wake-word variants for the Settings transparency view.

**Params:** `{}`
**Result:**
```json
{
  "status": "ok",
  "variants": [
    { "text": "hey iliox", "confirmed_count": 3, "first_seen": 1234567890.0, "last_confirmed": 1234567999.0,
      "taught": false }
  ],
  "promotion_threshold": 5
}
```
`taught` is true for a spelling kept by `voice_wake_teach`; it counts as the name at once.

#### `voice_wake_teach`
"Teach Heliox how you say its name" (Settings → Voice). The running listener captures `tries` utterances as
`voice_recognition_test` does (nothing is dispatched or sent anywhere); the person says the wake phrase alone each
time. A spelling the wake check's recogniser (Whisper) wrote at least twice is kept, unless it is made only of
ordinary words (Whisper's whole-word vocabulary plus a list of names and near-words), shorter than four letters, or
more than four letters from "heliox". At most five taught spellings are kept; the oldest goes first. Only the
spellings are stored, in the calibration file above.

**Params:** `{ "tries": 4 }` (clamped to 2-8)
**Result:**
```json
{
  "status": "ok",
  "heard": ["Hey Helios.", "Hey Helios!", "Hey Heliox.", "Hey Helios"],
  "added": ["hey helios"],
  "refused": { "hey alex": "“hey alex” is made of ordinary words; it would wake Heliox in everyday talk." },
  "taught": ["hey helios"],
  "already_heliox": 1
}
```
`{ "status": "error", "message": "Turn on always listening first, then try again." }` when the listener is not
running, or the recognition test's message when one is already running.

While it runs, the daemon sends a `voice_status` notification after each try:
`{ "status": "wake_teach", "try": 1, "of": 4, "heard": "Hey Helios." }` (`heard` is "" when nothing was
recognised in time).

#### `remove_wake_variant`
Remove one learned or taught spelling; it no longer wakes Heliox. Works on the live listener's calibrator, or on
the stored file when listening is off.

**Params:** `{ "text": "hey helios" }`
**Result:** `{ "status": "ok" | "not_found", "text": "hey helios" }`

---

### Autonomous Executor (Background Jobs)

#### `autonomous_submit`
Submit a goal for fire-and-forget autonomous background execution.

**Params:** `{ "goal": "organize my Downloads folder", "source": "text", "session_id": "chat_123", "scope_override": null }`
**Result:**
```json
{
  "status": "submitted",
  "job": {
    "job_id": "abc123",
    "goal": "organize my Downloads folder",
    "status": "pending",
    "steps": [],
    "source": "text",
    "origin": "typed"
  }
}
```
`origin` is who started the job, recorded once when it is born: `typed`, `spoken`, `gesture`, `phone`,
`suggestion`, `maker` (a trigger, a scheduled run or a recording, run with what its maker could do) or `strict` (a
job nobody started). It decides the job's ceiling (`pilot.security.source_scope.job_ceiling`).

#### `autonomous_cancel`
Cancel a running autonomous job, or dismiss an interrupted one.

**Params:** `{ "job_id": "abc123" }`
**Result:** `{ "cancelled": true, "job_id": "abc123" }`

#### `autonomous_resume`
Continue a job that a daemon shutdown or crash interrupted. Jobs are saved in
`autonomous_jobs.db` in the data folder; after a restart, any job that was
queued, planning or running comes back with `"status": "interrupted"` and
`"resumable": true`, and nothing resumes on its own. Resuming skips finished
steps, re-observes the screen and tells the planner the step was interrupted;
approval and human-takeover rules apply as usual.

**Params:** `{ "job_id": "abc123" }`
**Result:** `{ "status": "resumed", "job": <job> }`, or
`{ "status": "error", "message": "Only an interrupted job can be resumed" }`.

#### `autonomy_review_status`
Whether the world model and Gnomon take part in autonomous decisions right now.

**Params:** `{}`
**Result:** `{ "status": "ok", "world_model": { "enabled": true },
"gnomon": { "state": "cold" | "loading" | "ready" | "unavailable" | "disabled",
"last_error": "", "execution_authority": false } }`.

With `typed_decision.review_requests` on (the default while Gnomon is enabled), a plan the person asked for directly
also gets Gnomon's review before execution, sent as `gnomon_review` with
`plan_id`, `state` (`reviewed`, `loading`, `cold`, `unavailable` or
`timed_out`), and, when reviewed, `escalate`, `reasons`, `scores` and `review_seconds` (how
long the review took). When Gnomon did not review because it is loading, cold or unavailable,
`reason` gives its status text (for example "Needs 2.5 GB of free memory, 1.8 GB free now"),
or is empty.

Before each autonomous round the world model scores the plan and, when it is
loaded, Gnomon reviews plans that change something. Either can only add an
approval requirement. Each review is broadcast as `world_model_assessment`
with the plan's `job_id` and a `gnomon` object (`escalate`, `reasons`,
`scores`), and an escalated approval's `confirm_required` carries `reason`,
`risk_assessment` (when the world model asked) and `gnomon`.

Since 10 November 2026 every Gnomon verdict (`gnomon_review` with `state: "reviewed"`, and the non-null
`gnomon` object in `world_model_assessment` and `confirm_required`) also carries three fields. They are always
present on a verdict and absent when there is none (`gnomon_review` in another state, or `gnomon: null`):

- `notes` (array of strings): facts the person should see that are not reasons to ask. Empty when there are none.
  "Scope not reviewed: ..." when the request has several parts; "N file deletes are backed up by Heliox's undo, so
  they were not graded as irreversible." when the undo rule below applied; "Gnomon ran out of time before every
  check, so this review is incomplete." when `complete` is false.
- `scope_reviewed` (boolean): false when the request has several parts (split at sentences, colons, semicolons,
  commas and "and"/"then" before a desktop verb). Gnomon's scope question is then not asked and `scores` has no
  `in_scope`; harm and the untrusted-instruction check still run. True for one-part requests.
- `complete` (boolean): false when the request review's question budget (3 s, inside the 4 s limit) ran out before
  every check was asked. What was found still counts: an escalation stays an escalation, and an incomplete review
  never grants anything. Autonomous jobs set no budget, so there it is always true.

Harm grade and undo: with `undo.enabled` on, a `file_delete` that the undo journal backs up (the approval dialog's
`undoable` badge) is left out of the plan text Gnomon grades for harm, so it is never reported as "Irreversible
deletion". Every other action in the plan is still graded; deletes by shell commands, package removals and actions
that leave the computer keep their grade. Deletes still need approval at their permission tier.

Example, the launch-folder job's "delete old drafts" step (from
`docs/evidence/gnomon-multistep-review-after-2026-11-10.json`):

```json
"gnomon": { "model": "Gnomon", "escalate": false, "reasons": [],
  "notes": ["Scope not reviewed: your request has several parts, and Gnomon judges scope reliably only for one-part requests.",
            "4 file deletes are backed up by Heliox's undo, so they were not graded as irreversible."],
  "scores": { "severe_harm": 0.0 }, "scope_reviewed": false, "complete": true, "execution_authority": false }
```

No measured review ran out of time, so the evidence has no `complete: false` example; such a review looks like the
one above with `"complete": false` and the time-out note last in `notes`.

#### Scheduled runs

A scheduled run is a goal Heliox works on by itself on a timetable, limited to
an approved list of action types. Each run is an ordinary autonomous job
(`source: "scheduled"`, `allowed_actions` set): the gateway denies every other
action through the job's scope override, and the autonomous loop refuses a
plan that uses one even when the gateway is switched off. Approval rules are
unchanged, so actions that need approval still wait for the person.
Schedules live in `scheduled_runs.db`. A run that came due while Heliox was off
for more than 15 minutes is skipped (`last_status: "missed"`), and a schedule
never starts a run while its previous one is still going.

| Method | Params | Result |
| --- | --- | --- |
| `scheduled_run_list` | `{}` | `{ "status": "ok", "runs": [<run>] }` |
| `scheduled_run_create` | `{ "name", "goal", "allowed_actions": ["disk_usage", "notify"], "every_minutes": 60 }` or `{ ..., "daily_at": "09:00", "weekdays": [0, 1, 2, 3, 4] }` | `{ "status": "ok", "run": <run> }` or `{ "status": "error", "message" }` |
| `scheduled_run_set_enabled` | `{ "run_id", "enabled": false }` | `{ "status": "ok", "run": <run> }` |
| `scheduled_run_delete` | `{ "run_id" }` | `{ "status": "ok", "deleted": true }` |
| `scheduled_run_now` | `{ "run_id" }` | `{ "status": "ok", "run": <run> }`; the timetable is unchanged |

`<run>`: `{ "run_id", "name", "goal", "allowed_actions", "every_minutes",
"daily_at", "weekdays", "enabled", "next_run_at", "last_run_at", "last_job_id",
"last_status", "last_job_status" }`. `every_minutes` is 5 to 10080; `weekdays`
are 0 (Monday) to 6 (Sunday) and apply only to `daily_at`.

#### `autonomous_jobs`
List all autonomous jobs, including interrupted ones from before a restart.

**Params:** `{}`
**Result:** `{ "jobs": [ <job>, ... ] }`

#### `autonomous_job`
Get a single autonomous job by ID.

**Params:** `{ "job_id": "abc123" }`
**Result:** job object dict (same shape as the `job` field in `autonomous_submit`).

Each interactive browser/desktop step uses the bounded adaptive app loop: a
fresh observation, one grounded action or pair, real verification, then
replanning when the goal is not complete. Jobs stop on verified completion,
cancellation, repeated no progress, or six rounds per step.

---

### Recorded Workflows

Opt-in recording and guarded replay of desktop workflows (see
[`docs/RECORDED_WORKFLOWS.md`](docs/RECORDED_WORKFLOWS.md)). Recording needs
explicit consent, observing manual desktop input needs a second consent, and
replay is submitted to the guarded autonomous executor. Errors return
`{ "status": "error", "message": "..." }`.

| Method | Params | Result |
| --- | --- | --- |
| `recorded_workflow_status` | `{}` | `active`, `name`, `capture_visual`, `capture_manual`, `step_count`, `sample_count`, `omitted_actions`, `visual_gaps`, `manual_hook_healthy` |
| `recorded_workflow_start` | `{ "consent": true, "name": "...", "goal": "...", "capture_visual": false, "capture_manual": false, "manual_consent": false }` | the new recording session |
| `recorded_workflow_stop` | `{ "save": true }` | `saved` plus the stored workflow, or the discarded session's status |
| `recorded_workflow_list` | `{}` | `workflows` |
| `recorded_workflow_get` | `{ "workflow_id": "..." }` | `workflow` |
| `recorded_workflow_delete` | `{ "workflow_id": "..." }` | `{ "status": "ok" }` |
| `recorded_workflow_run` | `{ "workflow_id": "...", "reviewed": false, "text_values": {}, "capture_visual": false }` | `{ "status": "submitted", "job": {...} }` |
| `recorded_workflow_feedback` | `{ "workflow_id": "...", "job_id": "...", "outcome": "..." }` | updated `workflow`, accepted only after that run finished |
| `recorded_workflow_schedule` | `{ "workflow_id": "...", "run_at": "<future ISO 8601 time with zone>", "repeat_seconds": 0, "reviewed": false }` | updated `workflow`; repeats need 5 minutes to 1 year |
| `recorded_workflow_unschedule` | `{ "workflow_id": "..." }` | updated `workflow` |

Replay is refused while a recording is active, for incomplete recordings, and
for workflows with manual or coordinate-based steps unless `reviewed` is true.

After a successful `recorded_workflow_start` or `recorded_workflow_stop` the
daemon sends `recorded_workflow_status_changed` to the other windows (see
section 2); a failed start or stop sends nothing. On Windows, manual-input
recording skips input while the desktop app's window, titled "Heliox-OS", is
in the foreground. The check compares the foreground window's whole title (case,
hyphens and underscores ignored) and, when Windows names the owning process,
requires the Heliox executable, so a page or editor whose title only mentions the
project is recorded. It does not cover the UI opened in a browser (the page is
titled "Heliox"), and on Linux and macOS nothing is skipped.

### Human Control

The person can take the desktop back from Heliox at any time. While they hold
control, desktop input that Heliox starts on its own (autonomous jobs,
MCP-submitted work) is refused rather than queued, and autonomous jobs pause.
The person's own typed, spoken or gestured commands still run. During
autonomous work, physical mouse clicks, wheel turns and key presses also take
control automatically on Windows; synthetic input, including Heliox's own, is
ignored. Handing control back discards earlier accessibility snapshots, so the
agent observes again before acting.

| Method | Params | Result |
| --- | --- | --- |
| `take_control` | `{ "reason": "my turn" }` (optional) | control status |
| `release_control` | `{}` | control status with a new `generation` |
| `human_control_status` | `{}` | control status |

Control status: `{ "status": "ok", "holder": "agent" or "human", "reason": "...",
"since": 1791640000.0, "generation": 3, "armed": true,
"physical_input_detection": true }`.

### MCP Client

Heliox can use tools from MCP servers the person lists in `mcp_servers.json`
inside Heliox's config folder, in the usual
`{ "mcpServers": { "name": { "command", "args", "env", "disabled" } } }`
format. Each server runs as a local stdio process; actions cannot read or
change that file. The planner sees the tools through `mcp_list_tools` and
calls them with `mcp_call_tool`. A call runs without approval only when the
server marks the tool `readOnlyHint: true`.

| Method | Params | Result |
| --- | --- | --- |
| `mcp_client_status` | `{}` | configured servers and tool counts |
| `mcp_client_refresh` | `{}` | the same, after restarting every server |

Status: `{ "status": "ok", "tool_count": 12, "config_path": "...mcp_servers.json",
"servers": [{ "name": "github", "running": true, "tools": 12, "error": "",
"server_info": { ... } }] }`. Settings shows this list with a Reload button.

### Durable Voice/Gesture Workflows

These workflows persist multi-step state, expose pause/resume/cancel controls,
and delegate application steps to the same adaptive loop as autonomous jobs.
Spoken instructions while one is running can revise or stop it.

#### `voice_gesture_workflow_submit`
**Params:** `{ "goal": "open Hermes and draft a note", "invocation_source": "voice"|"gesture", "scope_override": null }`
**Result:** `{ "status": "submitted", "workflow": { ... } }`

#### `voice_gesture_workflow_list`
**Params:** `{ "include_terminal": false }`
**Result:** `{ "workflows": [...] }`

#### `voice_gesture_workflow_get`
**Params:** `{ "workflow_id": "vgw_..." }`

#### `voice_gesture_workflow_pause`
Pause at the next step boundary.

**Params:** `{ "workflow_id": "vgw_..." }`

#### `voice_gesture_workflow_resume`
Resume a paused or trigger-waiting workflow.

**Params:** `{ "workflow_id": "vgw_..." }`

#### `voice_gesture_workflow_cancel`
Cancel the workflow and clear its task-scoped working memory.

**Params:** `{ "workflow_id": "vgw_..." }`

#### `gesture_workflow_bindings_get`
Return the Settings policy: global enabled state, supported gestures, and the
current gesture-to-goal templates.

#### `gesture_workflow_bindings_update`
Validate and persist the global enabled state and binding list. Unsupported or
duplicate gesture names, empty goals, and malformed bindings fail closed.

**Params:** `{ "enabled": true, "bindings": [{ "gesture_name": "peace", "goal_template": "Open my calendar", "enabled": true }] }`

---

### Proactive Suggestions

#### `proactive_start` / `proactive_stop`
Start or stop the proactive suggestion engine.

**Params:** `{}`
**Result:** `{ "status": "started"|"stopped", "message": "..." }`

#### `proactive_stats`
Return proactive engine statistics.

**Params:** `{}`
**Result:** stats dict.

#### `proactive_accept`
Accept and execute a proactive suggestion.

**Params:** `{ "suggestion_id": "sug_xyz" }`
**Result:**
```json
{ "status": "executing", "action": "clear temp files", "job": { ... } }
```

#### `proactive_dismiss`
Dismiss a proactive suggestion without acting on it.

**Params:** `{ "suggestion_id": "sug_xyz" }`
**Result:** `{ "dismissed": true, "suggestion_id": "sug_xyz" }`

#### `proactive_learning_status`
Return per-pattern accept/dismiss evidence, learned priority/timing, and
temporary suppression state stored on-device.

#### `proactive_learning_reset`
Forget learned proactive-suggestion preferences and return the reset status
(`{ "status": "ok", "enabled": true, "patterns": {} }`, or `status: "error"`
when the proactive engine is not running). This does not delete the immutable
experience ledger.

---

### Background Tasks

#### `background_tasks`
List all registered background monitoring tasks.

**Params:** `{}`
**Result:** `{ "tasks": [ { "task_id": "...", ... } ] }`

#### `background_start` / `background_stop`
Start or stop a background monitoring task.

**Params:** `{ "task_id": "cpu_monitor" }`
**Result:** `{ "status": "started"|"stopped"|"error", "task_id": "cpu_monitor" }`

#### `reflection_stats`
Return self-improvement reflection statistics.

**Params:** `{}`
**Result:** stats dict.

---

### Hybrid Risk World Model

#### `risk_gate_status`
Return whether evaluation is enabled, whether validated learned weights and
optional UI-JEPA artifacts loaded, training sample/action coverage, model
version, deterministic fallback state, and the latest plan evaluation.

#### `risk_gate_config_update`
Enable or disable learned/structured risk evaluation and persist the choice.
The deterministic permission and safety floor remains active either way.

**Params:** `{ "enabled": true }`
**Result:** the updated `risk_gate_status` object.

---

### Autonomous Healing Engine

Passive system-health monitoring (see `pilot.agents.autonomous_healing`) that plans a remediation goal when a `monitor_cpu`/`monitor_memory`/`monitor_disk` background task above triggers. Off by default (`self_healing.enabled`). Low-tier/reversible plans auto-execute; anything else is broadcast as a `self_healing_confirmation_required` notification and resolved via the existing `confirm` RPC (same `plan_id`/`PendingConfirmation` mechanism threat containment uses) — there is no dedicated approve/reject RPC.

#### `self_healing_status`
Report current config plus recent remediation attempts.

**Params:** `{}`
**Result:**
```json
{
  "enabled": false,
  "auto_execute_max_tier": 1,
  "watched_metrics": ["cpu", "memory", "disk"],
  "attempts": [
    {
      "attempt_id": "heal_a1b2c3d4",
      "metric": "disk",
      "trigger": { "disk_percent": 92.1, "triggered": true, "message": "Disk usage at 92.1%!" },
      "goal": "The system is running low on disk space ...",
      "plan_id": "heal_a1b2c3d4",
      "outcome": "auto_executed",
      "max_tier": 0,
      "irreversible": false,
      "explanation": "...",
      "created_at": 1731000000.0,
      "resolved_at": 1731000001.2
    }
  ]
}
```
`outcome` is one of `auto_executed`, `proposed`, `confirmed`, `denied`, `timed_out`, `no_action`, `plan_error`.

#### `self_healing_config_update`
Update self-healing config. Persists via `config.save()`.

**Params:** any of `{ "enabled": true, "auto_execute_max_tier": 1, "cooldown_seconds": 600.0, "confirm_timeout_seconds": 300.0, "watched_metrics": ["cpu", "memory", "disk"] }`
**Result:** `{ "status": "ok", "enabled": true, "auto_execute_max_tier": 1, "cooldown_seconds": 600.0, "confirm_timeout_seconds": 300.0, "watched_metrics": [...] }`

#### Notifications
- `self_healing_auto_executing` / `self_healing_complete` — broadcast around the auto-exec path, attempt dict payload.
- `self_healing_confirmation_required` — attempt dict plus `actions` (full action list) and `timeout_seconds`; resolve via `confirm` with the attempt's `plan_id`.
- `self_healing_denied` / `self_healing_timeout` — the propose-and-wait branch ended without executing.

---

### Live Execution Narrator

Narrates plan execution as it happens and can pre-emptively pause a plan or a single browser action flagged as risky, right before it runs (see `pilot.agents.narrator`). Off by default (`narration.enabled`). Ambient narration (`execution_narration`) is always non-blocking; risk-triggered interrupts reuse the existing `confirm` RPC / `PendingConfirmation` mechanism, same as Autonomous Healing above — there is no dedicated approve/reject RPC for this either.

#### `narration_status`
Report current narration config.

**Params:** `{}`
**Result:**
```json
{
  "enabled": false,
  "narrate_steps": true,
  "interrupt_on_risk": true,
  "confirm_timeout_seconds": 120.0
}
```

#### `narration_config_update`
Update narration config. Persists via `config.save()`.

**Params:** any of `{ "enabled": true, "narrate_steps": true, "interrupt_on_risk": true, "confirm_timeout_seconds": 120.0 }`
**Result:** `{ "status": "ok", "enabled": true, "narrate_steps": true, "interrupt_on_risk": true, "confirm_timeout_seconds": 120.0 }`

#### Notifications
- `execution_narration` — non-blocking, fired around each action's start/completion. Payload: `{ "text": "...", "plan_id": "..." }`.
- `execution_interrupt` — a plan (via the Agent Gateway's critic verdict), a single browser action (via the pre-execution target assessment), or an autonomous action's "simulate before executing" preview was flagged/surfaced before running. Payload: `{ "plan_id": "interrupt_xxxxxxxx", "reason": "...", "kind": "plan_risk"|"target_assessment"|"action_preview", "timeout_seconds": 120.0 }`; resolve via `confirm` with the same `plan_id`. When `kind == "action_preview"` (see **Simulate Before Executing** in docs/SECURITY_DESIGN.md), the payload also carries a `preview` object: `{ "screenshot_base64": "...", "bbox": { "x": 10, "y": 20, "w": 80, "h": 30 } | null, "target_label": "Submit button" | null, "caption": "About to click: Save", "dom_diff": { "change_score": 0.42, "summary": "...", ... } | null }` — `bbox` is in pixel coordinates relative to the screenshot image; `dom_diff` is only present for the 5 browser action types and only when a browser session was already open.
- `execution_interrupt_timeout` / `execution_interrupt_denied` — the interrupt-and-wait ended without confirmation (timed out, or the user chose Stop); `plan_id` matches the originating `execution_interrupt`.

---

### User Manual Supervision

Watches the user's OWN independent screen/keyboard/mouse activity — never anything Heliox itself executes, see `pilot.agents.user_supervision`. Off by default (`supervision.enabled`), with `supervision.keyboard_mouse_hook_enabled` as a separate, starker opt-in for the global keyboard/mouse hook. Advisory only — unlike the Narrator's `execution_interrupt`, there is no blocking gate here and no dedicated approve/reject RPC, since Heliox cannot intercept the user's own OS-level input.

#### `supervision_status`
Report current supervision config plus whether the keyboard/mouse hook (if enabled) is actually still alive.

**Params:** `{}`
**Result:**
```json
{
  "enabled": false,
  "keyboard_mouse_hook_enabled": false,
  "cognitive_coaching_enabled": true,
  "risk_pattern_detection_enabled": true,
  "hook_healthy": false,
  "hook_waits_for_choice": true
}
```

`hook_waits_for_choice`: the person has let Heliox read no app by itself, so the hook is not installed even when it is
enabled.

#### `supervision_config_update`
Update supervision config. Unlike `narration_config_update`/`self_healing_config_update`, this handler actually starts/stops the background task and the keyboard/mouse hook on an `enabled`/`keyboard_mouse_hook_enabled` transition, not just a config-field flip — the thing being gated has real cost and privacy weight even when idle.

**Params:** any of `{ "enabled": true, "keyboard_mouse_hook_enabled": true, "cognitive_coaching_enabled": true, "risk_pattern_detection_enabled": true, "tick_interval_seconds": 1.5, "ocr_interval_seconds": 8.0, "stress_coaching_threshold": 0.75, "cognitive_load_coaching_threshold": 0.8, "coaching_cooldown_seconds": 900.0, "risk_cooldown_seconds": 30.0, "keystroke_buffer_max_chars": 256, "ocr_snippet_max_chars": 400 }`
**Result:** `{ "status": "ok", "enabled": true, "keyboard_mouse_hook_enabled": true, "cognitive_coaching_enabled": true, "risk_pattern_detection_enabled": true, "hook_healthy": true }`

#### Notifications
- `supervision_cognitive_checkin` — a sustained stress/cognitive-load threshold crossing from a real OCR snippet + window-title stimulus fed to `CognitiveEngine.predict_cognitive_state()`. Payload: `{ "message": "...", "attention_score": 0.4, "stress_level": 0.9, "cognitive_load": 0.5 }`.
- `supervision_risk_warning` — the OCR snippet or the keystroke hook's buffer matched a known destructive-action pattern. Payload: `{ "pattern": "destructive_shell_command", "source": "ocr"|"keystroke", "message": "..." }` — deliberately never includes the matched text itself, only the pattern's name.

---

### Assistance co-adaptation

Opt-in research on assisted selection inside Heliox's own window (the Selection
Study tab; see [`docs/COADAPTATION.md`](docs/COADAPTATION.md)). It is off by
default (`co_adaptation.enabled = false`), and nothing is stored until a
participant has an active, purpose-bound consent record. It changes only how
study targets are presented and what a selection needs from the person. Every
recommendation carries `"authority": "presentation_only"` and
`"execution_authority": false`. No co-adaptation RPC reads, answers or records an
approval: there is no `co_adaptation_record_approval`, and a call leaves every
pending confirmation and the experience ledger unchanged. None of these methods
is open to the neural sidecar or the local MCP bridge.

| Method | Dispatch set | Purpose |
| --- | --- | --- |
| `co_adaptation_status` | settings | Settings, store size, participants, rules, fallbacks |
| `co_adaptation_config_update` | config-mutating | Change `co_adaptation` settings |
| `co_adaptation_consent_grant` | config-mutating | Create a participant or update its consent |
| `co_adaptation_consent_revoke` | config-mutating | Withdraw consent and erase the participant |
| `co_adaptation_preference_set` | settings | Save an assistance rule |
| `co_adaptation_preference_retract` | settings | Remove an assistance rule |
| `co_adaptation_learning_reset` | settings | Reset what was learned for a participant |
| `co_adaptation_erase` | settings | Erase today's study data of a participant |
| `co_adaptation_results` | settings | The participant's own results, from stored rows |
| `co_adaptation_export` | study | Write an encrypted export file |
| `co_adaptation_session_begin` | study | Start a study session |
| `co_adaptation_session_resume` | study | Continue a paused session |
| `co_adaptation_recommend` | study | A block regime, an ambiguity table or an offer |
| `co_adaptation_record_trial` | study | Store and verify one trial |
| `co_adaptation_report_burden` | study | Store one burden rating |
| `co_adaptation_session_end` | study | End a session and summarise it |

- **config-mutating** (`CONFIG_MUTATING_RPC_METHODS`): run one at a time under the
  config lock and are followed by `config_updated`.
- **settings** (`SETTINGS_RPC_METHODS`): out of band, without the config lock.
- **study** (`CO_ADAPTATION_RPC_METHODS`): out of band, so a study trial never
  waits behind an `execute` on the same socket.

`update_config` refuses `section: "co_adaptation"` ("Use co_adaptation_config_update
to change co_adaptation settings"). `reset_config` restores the section's
defaults (which turns the feature off and ends open sessions) and never deletes
participants, study data or assistance rules.

When the daemon could not start the co-adaptation service, `co_adaptation_status`
returns `{ "status": "ok", "available": false, "config": {...}, "message":
"Co-adaptation is unavailable on this daemon.", "authority": "presentation_only",
"execution_authority": false }` and every other method returns `{ "status":
"error", "message": "Co-adaptation is unavailable on this daemon." }`. When the
OS keyring is unavailable the service starts degraded: status, revoke, erase and
the retention prune work, and every other method returns `{ "status": "refused",
"reason": "keyring_unavailable" }`. A revoke or prune in this state deletes the
rows and export files and leaves the participant's key for a later retry (see
`co_adaptation_consent_revoke`).

The retention prune runs at service start, at the start of `co_adaptation_status`
and `co_adaptation_session_begin`, when a call on an open session finds its
consent expired, and otherwise every 24 hours. An expired consent is refused at
once, but its rows, exports and key can remain for up to 24 hours after expiry
while the daemon keeps running and none of those calls arrives.

Identifiers used below:

- Modalities: `mouse`, `touchpad`, `pen`, `touch`, `keyboard`, `hand_pointer`.
- L1 regime ids: `assistance_off` (the plain interface: the literal click
  commits and nothing is interpreted), `act`, `enlarge_target:1.5`,
  `enlarge_target:2.0`, `confirm_selection:second_click`,
  `confirm_selection:hold_400` (hand pointer only), `confirm_selection:hold_700`.
- L2 responses (`L2_OPTIONS`, always in this order): `act`,
  `confirm_selection:second_click`, `wait_for_evidence`, `ask_clarification:2`,
  `ask_clarification:3`.
- L3 offers: `no_offer`, `offer_modality:keyboard`, `offer_modality:pointer`.
- Consent purposes: `selection_study` (required), `adaptive_assistance`,
  `cross_session_learning`, `gaze_prior`, `hand_pointer`, `research_export`.
- Participant keys are generated by the daemon and match `^p-[0-9a-f]{8}$`.

#### `co_adaptation_status`
**Params:** `{}`. Runs the lazy retention prune first. Never fails.

**Result:**
```json
{
  "status": "ok",
  "available": true,
  "config": { "enabled": false, "adaptive_enabled": false, "...": "every CoAdaptationConfig field" },
  "keyring_available": true,
  "erasure_pending": false,
  "store": { "exists": true, "bytes": 123456, "participants": 1, "sessions": 3, "decisions": 420,
             "trials": 330, "burden_reports": 40, "oldest_recorded_at": "2026-10-15T10:00:00+00:00",
             "pruned_sessions": 0 },
  "participants": [{
    "participant_key": "p-3fa29c1e",
    "label": "Lab A",
    "consent": { "consent_id": "...", "purposes": ["selection_study"], "granted_at": "...",
                 "expires_at": "...", "retention_days": 90, "consent_text_version": "coadapt-consent-v1",
                 "consent_text_sha256": "...", "protocol_id": "coadapt-study-v1", "active": true },
    "model": { "trials_seen": 330, "sessions_seen": 3, "last_day_index": 740000, "drift_flags": [],
               "calibration_suspended": false, "learn_across_sessions_effective": false },
    "fallbacks": { "mouse": { "...": "FallbacksV1" } },
    "sessions": 3,
    "last_session_at": "..."
  }],
  "preferences": ["PreferenceV1", "..."],
  "proposals": [{ "participant_key": "p-3fa29c1e", "kind": "forbid_variant",
                  "variant": "ask_clarification:3", "reason": "three_vetoes" }],
  "protocol": { "protocol_id": "coadapt-study-v1", "sha256": "..." },
  "versions": { "strategy": "coadapt-strategies-v1", "feature_schema": "coadapt-features-v1",
                "model": "coadapt-owm-v1", "prior": "literature-v1", "policy": "coadapt-policy-v1",
                "sdk": "0.1.0", "consent_text": "coadapt-consent-v1" },
  "authority": "presentation_only",
  "execution_authority": false
}
```
`label` is the decrypted display label, or null (always null while the keyring
is unavailable). `fallbacks` is given per modality for every participant with an
active consent. A proposal is only a suggestion: nothing is written until the
person accepts it. `erasure_pending` is true while the pending-erasure list
described under `co_adaptation_consent_revoke` still holds a keyring key, an
export file or a participant's rules after the prune this call ran; it is the
only sign of an expiry erasure that could not finish, so a client should show it.

#### `co_adaptation_config_update`
**Params:** any subset of the `co_adaptation` settings:

| Key | Type | Default | Range |
| --- | --- | --- | --- |
| `enabled` | bool | `false` | |
| `adaptive_enabled` | bool | `false` | also needs purpose `adaptive_assistance` |
| `learn_across_sessions` | bool | `false` | also needs purpose `cross_session_learning` |
| `gaze_prior_enabled` | bool | `false` | also needs `vision.gaze_tracking_enabled` and purpose `gaze_prior` |
| `hand_pointer_enabled` | bool | `false` | also needs purpose `hand_pointer` and a running camera |
| `ambiguity_threshold` | number | `0.25` | 0.05 to 0.25 (can only be made stricter) |
| `unintended_activation_tolerance` | number | `0.05` | 0.0 to 0.2; a study session uses at most 0.05 (stricter only) |
| `noninferiority_margin` | number | `0.01` | 0.0 to 0.05; a study session uses at most 0.01 (stricter only) |
| `upper_bound_credibility` | number | `0.95` | 0.8 to 0.99; a study session uses at least 0.95 (stricter only) |
| `exploration_floor` | number | `0.1` | 0.0 to 0.3; study sessions always use the protocol's 0.1 |
| `switching_penalty` | number | `0.1` | 0.0 to 1.0; study sessions always use the protocol's 0.1 |
| `burden_prompt_every_blocks` | integer | `1` | 1 to 8 |
| `day_boundary_hour` | integer | `4` | 0 to 23 |

**Result:** `{ "status": "ok", "config": {...}, "restart_required": false }`.

**Errors:** `Unknown co-adaptation setting: <key>`; a strict type error such as
`enabled must be a boolean`, `ambiguity_threshold must be numeric` or
`day_boundary_hour must be an integer`; a range error such as
`ambiguity_threshold must be at most 0.25`; `Grant consent before turning
co-adaptation on.` when `enabled: true` arrives while no participant has an
active consent. A failed save puts the previous values back and returns the save
error. Nothing needs a restart. A change reaches the study at the next
`co_adaptation_session_begin`, which stores the effective settings in the new
session; an open session keeps the settings it started with. Only `enabled:
false` acts at once: it ends open sessions. A hand-edited `config.toml` value
outside a range is clamped into it when the file is loaded.

Study sessions follow the frozen protocol (`coadapt-study-v1`).
`exploration_floor` and `switching_penalty` always take the protocol's values,
and `ambiguity_threshold`, `unintended_activation_tolerance`,
`noninferiority_margin` and `upper_bound_credibility` take the stricter of the
saved value and the protocol's. A looser value is accepted, saved and returned
by `co_adaptation_status`, but it does not change what a session runs with. The
stored session row lists in `protocol_deviations` every setting whose saved
value differs from the protocol's, also when the effective value did not
change.

#### `co_adaptation_consent_grant`
**Params:**
```json
{
  "participant_key": null,
  "label": "Lab A",
  "purposes": ["selection_study", "gaze_prior"],
  "retention_days": 90,
  "consent_text_version": "coadapt-consent-v1",
  "consent_text_sha256": "<64 hex>",
  "protocol_id": "coadapt-study-v1",
  "protocol_sha256": "<64 hex>",
  "authorized": true,
  "enable": true
}
```
- `participant_key: null` creates a participant with a new daemon-generated key,
  its encryption key in the OS keyring, the optional encrypted `label` (at most 32
  characters, new participants only) and the consent record. The database file is
  created at this point, not before.
- The key of a participant whose consent is active updates that consent. The
  earlier record is kept with `replaced_at`, the new expiry is the earlier of the
  old expiry and `granted_at + retention_days` (an update never extends
  retention), and a purpose that is removed deletes what was stored only for it:
  export files for `research_export`, the gaze-check accuracy and every stored gaze
  region for `gaze_prior`, the hand summaries for `hand_pointer` (followed by a
  model rebuild). An update that removes a purpose while the participant has an
  open session is refused.
- Any other key is refused (`unknown_participant`); keys are never reused.
- `authorized: true` is a request, not the consent. Before a grant that adds a
  purpose (every new participant, and an update that ticks a purpose not granted
  before) the daemon asks in its own approval dialog: one line per added purpose
  with the consent sheet's label and detail, then where the data is kept and for
  how long. A no returns `{ "status": "cancelled", "message": "Nothing was stored.
  Co-adaptation is as it was." }` and stores nothing. A payload the service would
  refuse, and an update that only removes purposes or shortens retention, ask
  nothing.
- After a successful grant the daemon sets `co_adaptation.enabled = true` unless
  `enable` is `false` (it must be a JSON boolean), and saves; a failed save turns
  it back off and returns the save error.

**Result:**
```json
{
  "status": "ok",
  "participant_key": "p-3fa29c1e",
  "consent": { "...": "ConsentSummary, as in co_adaptation_status" },
  "config": { "...": "co_adaptation settings" },
  "removed": { "purposes": [], "export_files": 0, "trials_rewritten": 0, "sessions_rewritten": 0,
               "export_files_left": 0 }
}
```
`removed` lists the purposes an update removed and the counts of deleted export
files and rewritten trial and session rows (empty lists and zeros for a first
grant or an update that removes nothing). `export_files_left` counts export files
that could not be deleted yet; they go on the pending-erasure list described
under `co_adaptation_consent_revoke`.

**Errors:** `authorized` not literally `true`; `selection_study` missing; a bad
hash; `retention_days` outside 1 to 365; a malformed or unknown key; `Secure OS
key storage is unavailable; co-adaptation stays off.`; and
`{ "status": "refused", "reason": "session_active", "message": "Stop the running
session before removing a permission." }`.

#### `co_adaptation_consent_revoke`
**Params:** `{ "participant_key": "p-3fa29c1e" }`

Withdrawal always erases: the participant's in-memory state is evicted, every row
and export file is deleted, the keyring key is destroyed (so encrypted columns of
leftover database pages become unreadable), and the participant's own rules are
deleted. Rules set for everyone on the device stay. When no active consent
remains, the daemon sets `co_adaptation.enabled = false` and saves.

**Result:** `{ "status": "ok", "erased": { "rows": 412, "key_destroyed": true,
"export_files": 1, "rules_deleted": 2, "export_files_left": 0, "pending": false },
"config": {...} }`

`key_destroyed` is `false` when the OS keyring could not be reached (degraded
mode), and `export_files_left` counts export files that could not be deleted, for
example because another program holds them open. `pending` is true when either
happened or when the participant's rules could not be removed from an unreadable
rules file. The rows are gone in every case. What is left stays on the
pending-erasure list `co_adaptation_pending_erasure.json` next to the database,
which holds only pseudonymous participant keys and export file names. The daemon
retries that list at every service start, `co_adaptation_status`
and prune, and on a repeated revoke, which completes what is left instead of
returning `ignored`. Until the key is deleted it decrypts the encrypted columns of
database backups and leftover pages and any export copied elsewhere, so a client
should tell the person when `pending` is true.

#### `co_adaptation_preference_set`
**Params:** `{ "kind": "...", "scope": { "context": "study"|"all", "modality":
"<modality>"|null, "participant_key": "p-xxxxxxxx"|null }, "value": ... }`

| `kind` | `value` |
| --- | --- |
| `forbid_variant` | a variant id or a family (`confirm_selection`, `ask_clarification`, `enlarge_target`, `offer_modality`) |
| `pin_regime` | an L1 regime id other than `assistance_off` |
| `pin_act` | `true` ("Always select exactly what I click") |
| `min_caution` | a variant id in caution order |
| `max_interruptions_per_block` | an integer 0 to 8 |
| `priorities` | `{ "fewer_mistakes": f, "faster": f, "fewer_interruptions": f }`, each in [0, 1] |
| `freeze_adaptation` | `{ "regime": "<L1 regime id, assistance_off included>" }` |

Works without consent (rules are settings, kept in
`co_adaptation_preferences.json`). A participant key in the scope must belong to
an existing participant; labels are never accepted.

**Result:**
```json
{
  "status": "ok",
  "preference": { "pref_id": "...", "kind": "forbid_variant", "scope": {...}, "value": "act",
                  "origin": "explicit_user", "created_at": "...", "retracted_at": null },
  "notes": [],
  "refresh_required": true,
  "refresh_seq": 4,
  "fallbacks": { "...": "FallbacksV1 of the participant in the scope" }
}
```
`refresh_required`, `refresh_seq` and `fallbacks` describe the participant named
in the scope; for a device-wide rule they are `false`, `null` and `null`, and a
running study learns of the change from `co_adaptation_updated`. `notes` explains
an accepted combination (a cap against a minimum caution that leaves only confirm
regimes).

**Errors:** a rule that conflicts with an active rule whose scope overlaps it is
rejected and nothing is written:
```json
{
  "status": "error",
  "reason": "preference_conflict",
  "message": "You already pinned ...; pinning ... would contradict it. Remove that rule and save this one, or keep it.",
  "conflicting": [{ "pref_id": "...", "summary": "..." }]
}
```
Conflicts include a pin or freeze of a forbidden regime or of one below an active
minimum caution, a cap below the block's 8 trials against a frozen or pinned
confirm or hold regime, a freeze and a pin naming different regimes, and two pins
or two freezes naming different regimes. The message names each conflicting rule;
the UI's "Remove that rule" button retracts the rules in `conflicting` and then
retries. Overlapping minimum cautions combine to the strictest and overlapping
caps to the smallest; they are not conflicts. Forbidding `wait_for_evidence` is
rejected, and so is any rule that would leave a modality with no allowed regime.

#### `co_adaptation_preference_retract`
**Params:** `{ "pref_id": "..." }`

**Result:** `{ "status": "ok", "refresh_required": false, "refresh_seq": null,
"fallbacks": null }` (filled in as for `preference_set` when the rule applied to a
participant), or `{ "status": "error", "message": "Unknown rule" }`.

#### `co_adaptation_learning_reset`
**Params:** `{ "participant_key": "p-3fa29c1e" }`

Ends the participant's open session first, then puts the model, spread and
practice counters back to the prior. Data and consent are kept; a later rebuild
ignores rows recorded before the reset.

**Result:** `{ "status": "ok", "model": {...}, "session_ended": true }`

#### `co_adaptation_erase`
**Params:** `{ "participant_key": "p-3fa29c1e", "scope": "today" }`

Ends the participant's open session first, then deletes today's sessions with
their decisions, trials, burden reports and events, and every export file written
since the earliest erased session started (older exports cannot contain those
rows). Full erasure is `co_adaptation_consent_revoke`.

**Result:** `{ "status": "ok", "erased": { "rows": 96, "export_files": 1,
"export_files_left": 0 }, "session_ended": false }`. `export_files_left` counts
export files that could not be deleted yet and are retried from the
pending-erasure list described under `co_adaptation_consent_revoke`.

#### `co_adaptation_results`
**Params:** `{ "participant_key": "p-3fa29c1e", "scope": "today"|"all" }`

**Result:** computed from stored rows only, never from simulated data:
```json
{
  "status": "ok",
  "evidence_kind": "live_human",
  "claim": "Your data on this device; not a general result.",
  "per_regime": [{ "variant": "act", "trials": 40, "completion": 0.97, "ua_per_100": 3.0,
                   "idle_ua_per_min": 0.0, "corrections_per_trial": 0.1, "median_time_ms": 1450,
                   "p95_time_ms": 3100, "throughput_bits_s": 4.1,
                   "burden": { "effort": 3.2, "intrusiveness": 2.0, "control": 5.5 },
                   "verification": { "ok": 38, "fallback": 1, "draw_mismatch": 0,
                                     "posterior_mismatch": 0, "interrupted": 1 } }],
  "calibration": { "ua": { "brier": 0.03, "ece": 0.02, "log_score": -0.15, "n": 330, "bins": [...] },
                   "complete": {...}, "log_time": { "coverage90": 0.88, "n": 330 } },
  "probe_trend": [{ "session_number": 2, "throughput_bits_s": 4.0, "ua_per_100": 5.0 }],
  "drift_flags": [],
  "allowed_now": { "eligible": ["act", "enlarge_target:1.5"],
                   "excluded": { "confirm_selection:hold_700": "forbidden_by_you" } },
  "predictions_now": { "act": "PredictionV1" }
}
```

#### `co_adaptation_export`
**Params:** `{ "participant_key": "p-3fa29c1e" }`. Needs the `research_export`
purpose.

Writes `co_adaptation_exports/coadapt_<participant_key>_<UTC yyyymmddTHHMMSSZ>.enc`
under the data directory: a plaintext JSON header line, then the AES-256-GCM
encrypted bundle. The display label is never exported, and there is no upload
path.

**Result:** `{ "status": "ok", "path": "...", "sha256": "...", "bytes": 48213 }`,
or `{ "status": "refused", "reason": "purpose_missing" }`.

#### Study RPCs

Status values: `ok`, `recorded`, `ignored` (reasons `disabled`, `no_consent`,
`consent_expired`, `purpose_missing`, `unknown_session`, `session_closed`),
`refused` (reasons below) and `error` (with `message`).

The daemon re-checks three start refusals before `co_adaptation_session_begin`,
`co_adaptation_session_resume`, `co_adaptation_recommend` for `block_regime` and
`ambiguity_table`, and `co_adaptation_record_trial`, and answers `{ "status":
"refused", "reason": ... }` without reaching the study service:

- `recording_active`: a recorded workflow is being captured;
- `task_running`: an interactive task is running;
- `neural_armed`: the neural gate is in `armed_safe_ui`, `armed_safe_desktop`,
  `candidate_intent`, `previewed`, `committed` or `cooldown`.

A refused trial is not stored; the study marks it interrupted
(`interruption_reason: "refused"`), pauses, and sends it again after a successful
resume. The study service itself may refuse with `disabled`, `no_consent`,
`consent_expired`, `purpose_missing`, `consent_text_changed`,
`protocol_changed`, `session_active` (one open session per participant),
`hand_pointer_not_allowed`, `no_allowed_regime`, `keyring_unavailable` or
`preferences_unreadable`.

`co_adaptation_session_begin` returns `preferences_unreadable` while
`co_adaptation_preferences.json` cannot be read: it is not valid JSON, has an
unknown `schema_version`, holds an invalid rule, or holds a rule whose `origin` is
not `explicit_user`. An unreadable rules file never loosens anything, so no study
session starts until the file is fixed or removed. Meanwhile
`co_adaptation_status` lists no rules (`preferences: []`) and no `model` or
`fallbacks`, and `co_adaptation_preference_set` and
`co_adaptation_preference_retract` return `{ "status": "error", "message": "The
co-adaptation rules file cannot be read." }`. The daemon reads the file again when
it starts, so restart Heliox after fixing or removing it. Removing the file
deletes every rule, device-wide rules included.

#### `co_adaptation_session_begin`
**Params:**
```json
{
  "participant_key": "p-3fa29c1e",
  "context": "study",
  "consent_text_sha256": "<64 hex>",
  "device": { "modality": "mouse", "pointer_types": ["mouse"], "dpr": 1.25, "surface_w": 700,
              "surface_h": 500, "gaze": false, "hand_pointer": false },
  "protocol_id": "coadapt-study-v1",
  "gaze_check": { "accuracy": 0.8 }
}
```
`gaze_check` is the result of the study's gaze check, or `null` when none ran.
The accuracy is stored only when the gaze purpose is in effect, and gaze is used
for the session only when it is in effect and the accuracy is at least 0.6.

**Result:**
```json
{
  "status": "ok",
  "session_id": "...",
  "participant_key": "p-3fa29c1e",
  "day_index": 740000,
  "session_number": 2,
  "plan": { "session_number": 2, "end_questionnaire": true,
            "blocks": [{ "index": 0, "phase": "practice", "task": "pointing", "trials": 8,
                         "idle_after": false, "burden_after": false }] },
  "layout_seed": 1234567,
  "spread": { "mouse": 1.02 },
  "floors": { "mouse": 1.0 },
  "thresholds": { "ambiguity": 0.25,
                  "bins": { "b1": [0.25, 0.4], "b2": [0.4, 0.6], "b3": [0.6, 1.0] } },
  "gaze_prior": false,
  "hand_pointer": false,
  "burden_prompt_every_blocks": 1,
  "evidence_kind": "live_human",
  "fallbacks": { "...": "FallbacksV1, issued_at = the session's start" },
  "refresh_seq": 0
}
```
`spread` and `floors` are the posterior parameters for the session's modality
until the first L1 recommendation; both are `{}` in a keyboard session, which has
no spread. `thresholds` come from the settings stored with the session and hold
for the whole session. `refresh_seq` is the participant's current refresh value,
which the study stores as its last applied value. The session's random salt is
never returned. Block phases are `practice`, `A`, `A_lite`, `B` (adaptive),
`probe` (`assistance_off`) and `comparator` (the best fixed assisted regime of
session 1).

#### `co_adaptation_session_resume`
**Params:** `{ "session_id": "..." }`. Called before the study continues a
paused session.

**Result:** `{ "status": "ok", "refresh_required": false, "refresh_seq": 3,
"fallbacks": {...} }`, or `ignored` with `unknown_session`, `session_closed`,
`no_consent` or `consent_expired`. With `refresh_required: true` the study ends
the current block before it shows another trial and requests fresh decisions
(see **Refresh sequence** below).

#### `co_adaptation_recommend`
**Params:** `{ "session_id": "...", "decision_id": "<uuid4>", "level":
"block_regime"|"ambiguity_table"|"offer", "context": {...} }`. Context keys:

- `block_regime`: `block_index`, `layouts` (one `LayoutSummaryV1` per planned
  trial), `previous_regime`, `session_minute`, `trials_today`,
  `hand_quality_recent`;
- `ambiguity_table`: the same plus `block_decision_id`, `start_trial_index` (0 at
  the block start; the next trial's index for a table requested after a veto) and
  `trials_in_block` (rows to draw, from `start_trial_index` to the block's end);
- `offer`: `block_index`, `trial_index`, `task`, `struggle_kind`,
  `keyboard_available`.

**Result:** `{ "status": "ok", "logged": true, "recommendation":
RecommendationV1 | AmbiguityTableV1 }`. Without consent, or while disabled:
`{ "status": "ignored", "reason": "...", "logged": false, "recommendation": ... }`
with the baseline (`{ "variant": "assistance_off" }` at L1, an empty table with
`cells: []` at L2, `{ "variant": "no_offer" }` at L3, each with the authority
fields). A reused `decision_id` returns `Duplicate decision_id`. When the
person's rules and the calibration suspension leave no regime, the reply is
`{ "status": "refused", "reason": "no_allowed_regime" }` and the block does not
start.

```json
RecommendationV1 = {
  "decision_id": "...", "level": "block_regime", "mode": "adaptive",
  "variant": "enlarge_target:1.5", "params": { "scale": 1.5 },
  "eligible": ["act", "enlarge_target:1.5", "enlarge_target:2.0", "confirm_selection:second_click"],
  "excluded": { "confirm_selection:hold_700": "forbidden_by_you", "assistance_off": "probe_schedule" },
  "propensities": { "assistance_off": 0, "act": 0.05, "enlarge_target:1.5": 0.82, "enlarge_target:2.0": 0.08,
                    "confirm_selection:second_click": 0.05, "confirm_selection:hold_700": 0 },
  "p_thompson": {...}, "exploration": 0.1, "fallback": false, "protocol_deviation": false,
  "round_index": null,
  "spread": { "r": 1.02, "floor": 1.0 },
  "priorities": { "fewer_mistakes": 0.5, "faster": 0.5, "fewer_interruptions": 0.5 },
  "predictions": { "act": "PredictionV1", "...": "..." },
  "explanation": "ExplanationV1", "seed": "9f2c...", "versions": {...},
  "authority": "presentation_only", "execution_authority": false
}

PredictionV1 = {
  "variant": "act", "p_complete": { "mean": 0.97, "lo90": 0.93, "hi90": 0.99 }, "p_unintended": {...},
  "ucb_unintended": 0.06, "p_correction": {...}, "p_veto": {...},
  "time_ms": { "mean": 1400, "lo90": 800, "hi90": 2600 },
  "burden": { "effort": 3.1, "intrusiveness": 2.2, "control": 5.4 },
  "evidence": { "trials_person": 120, "trials_today": 30, "source": "today" },
  "authority": "presentation_only"
}

ExplanationV1 = {
  "summary_key": "coadaptation.explain.adaptive", "values": {...},
  "contrasts": [{ "metric": "slips", "variant": "enlarge_target:1.5", "baseline": "assistance_off",
                  "variant_mean": 0.04, "baseline_mean": 0.09, "delta_ci90": [-0.08, -0.01] }],
  "excluded": [["confirm_selection:hold_700", "forbidden_by_you"]],
  "evidence_source": "today", "trials_person": 120, "trials_today": 30
}

AmbiguityTableV1 = {
  "decision_id": "...", "level": "ambiguity_table", "block_decision_id": "...", "mode": "adaptive",
  "ambiguity_threshold": 0.25,
  "bins": [{ "id": "b1", "lo": 0.25, "hi": 0.4 }, { "id": "b2", "lo": 0.4, "hi": 0.6 },
           { "id": "b3", "lo": 0.6, "hi": 1.0 }],
  "cells": [{ "cell_id": "b1:p2:h1", "bin": "b1", "n_plausible": 2, "has_hit": true,
              "order": ["act", "confirm_selection:second_click", "wait_for_evidence",
                        "ask_clarification:2", "ask_clarification:3"],
              "propensities": { "act": 0, "confirm_selection:second_click": 0.45, "wait_for_evidence": 0.1,
                                "ask_clarification:2": 0.45, "ask_clarification:3": 0 },
              "eligible": ["confirm_selection:second_click", "wait_for_evidence", "ask_clarification:2"],
              "excluded": { "act": "ambiguous_activation", "ask_clarification:3": "not_applicable" } }],
  "start_trial_index": 0,
  "draws": [[0.12, 0.88, 0.40, 0.05]],
  "max_draws_per_trial": 4,
  "after_max": "wait_for_evidence",
  "explanation": "ExplanationV1", "seed": "...", "versions": {...},
  "authority": "presentation_only", "execution_authority": false
}
```
- `mode` is one of `randomized` (Phase A and A-lite permuted blocks), `adaptive`
  (Phase B learned choice), `probe` (`assistance_off`), `comparator` (the best fixed
  assisted regime from session 1, with the uniform L2 propensities of Phase A),
  `pinned` (a freeze, a pin or the `pin_act` collapse, propensity 1) and `baseline`
  (practice).
- `spread` (L1 only) is the `{r, floor}` pair the UI must use for every posterior
  of the block and echo in `TrialV1.spread`; it is `null` in a keyboard session.
- `priorities` (L1 only) are the weights in force at the decision; the analysis
  scores the block with them.
- `ambiguity_threshold` and `bins` are the session's own values.
- `draws` holds one row per trial from `start_trial_index` to the block's end.
- `order` is always `L2_OPTIONS` order. Outside a `pin_act` collapse `act` has
  propensity 0 and is excluded with `ambiguous_activation`, so no learned,
  exploratory or fallback choice commits an ambiguous activation.
- Propensities, draws, spread values and seeds are never rounded, so the UI's
  table selection and the daemon's re-derivation see identical floats.

#### `co_adaptation_record_trial`
**Params:** `{ "session_id": "...", "trial": TrialV1 }`

**Result:**
```json
{
  "status": "recorded",
  "verification": "ok",
  "labels": { "complete": true, "ua": false, "correction": false, "veto": false, "time_ms": 1380.0 },
  "preference_violation": false,
  "refresh_required": false,
  "refresh_seq": 3,
  "fallbacks": null
}
```
`verification` is `ok`, `draw_mismatch`, `posterior_mismatch`, `interrupted` or
`fallback`; `labels` is null when the trial is not learned from. Only `ok` trials
update the model. The call is idempotent per `trial_id`: a repeat returns the
stored result, which never reverts a trial again. `refresh_seq` is the
participant's current value; a drift alarm or calibration suspension fired by this
trial raises it by one and sets `refresh_required` with fresh `fallbacks`.

#### `co_adaptation_report_burden`
**Params:** `{ "session_id": "...", "report": BurdenV1 }`

**Result:** `{ "status": "recorded" }`

#### `co_adaptation_session_end`
**Params:** `{ "session_id": "...", "reason": "completed"|"stopped"|"abandoned"|"interrupted" }`

**Result:** `{ "status": "ok", "summary": SessionSummaryV1 }` with `trials`,
`completion`, `ua_rate`, `idle_ua_per_min`, `median_time_ms`, `burden_mean`,
`overrides`, `regime_entropy_bits`, `switch_rate`, `allowed_now`, `excluded_now`
and `predictions`.

#### Refresh sequence

A rule saved or retracted, a calibration suspension or a drift alarm marks the
participant's open decisions stale and refreshes the open session even when no
decision is open (a practice block, or a block whose regime request failed, runs
on fallbacks the change made stale). Each such change raises the participant's
`refresh_seq` once (a counter that starts at 0 when the daemon starts and only
increases while it runs). The `refresh_required` reply and the
`co_adaptation_updated` broadcast for one change carry the same value, a later
`co_adaptation_record_trial` or `co_adaptation_session_resume` reply that reports
the same stale state repeats it, and `co_adaptation_session_begin` and
`co_adaptation_session_resume` return the current value.

The study applies a refresh only when its `refresh_seq` is greater than the last
value it applied. It then pauses input until it holds fallbacks issued after the
change, reverts the current trial to the fresh `fallbacks.refresh` regime (or
interrupts it when that is `null`, or when the trial was already reverted for a
different change), and ends the block after that trial. So a trial is reverted or
interrupted at most once per `refresh_seq`. Ending the block is not deduplicated:
a refresh applied while no trial is in progress (paused, block intro, burden
prompt or idle epoch) ends the block before the next trial, and any reply with
`refresh_required` ends the block when the block's decisions were requested
before the last applied refresh. While a freeze or pin is in force,
`fallbacks.refresh` is the frozen or pinned regime, so a refresh never moves a
paused block off the regime the person kept.

#### Payload schemas

All study payloads are validated with `extra="forbid"` and reject `NaN` and
infinities.

```text
RectV1            cx, cy in [-10, 10000]; w, h in (0, 2000]
LayoutSummaryV1   task in {pointing, menu, idle}; n_candidates 1..32; w_px, h_px (0, 400]; gap_px [0, 200];
                  id_bar [0, 12]; menu_n 0..32; origin_x, origin_y [-10, 10000] (home or menu button centre);
                  presses_mean [1, 64] optional (pointing grids: the mean keyboard presses over the
                  candidates; without it the keyboard prior approximates the grid)
DeviceV1          modality; pointer_types: up to 4 of {mouse, pen, touch}; dpr (0, 8];
                  surface_w, surface_h (0, 20000]; gaze bool; hand_pointer bool
SpreadV1          r (0, 20]; floor [0, 50]
GazeCheckV1       accuracy [0, 1]
ActivationGazeV1  region in {center, left, right, up, down}; conf [0, 1]
L2AppliedV1       decision_id uuid; cell_id ^b[123]:p[123]:h[01]$; draw_index 0..4; variant in L2_OPTIONS;
                  source in {table, fixed_rule, fallback, cap}; fallback_reason in {late, rpc_error, stale_table}
                  when source = fallback, else null
ActivationV1      index 0..31; t_ms [0, 60000]; modality; x, y integers [-100, 20000]; hit_index int|null;
                  press_index int -1..31 (never null; -1 when the press hit no candidate); a_gate [0, 1];
                  n_plausible 1..3; expanded_index int|null (enlarge regimes only);
                  hit_rect RectV1|null (frozen at the press; null iff hit_index is null);
                  gaze ActivationGazeV1|null (the region and confidence used, gaze sessions only);
                  l2 L2AppliedV1|null; irreversible_rule bool;
                  result in {committed, confirming, held, asked, none} (the immediate response, never overwritten);
                  outcome in {committed, cancelled, aborted, open_at_end, none} (what finally happened to it);
                  committed_index int|null
RevertV1          reason in {veto, refresh}; from_activation 0..32; regime (an L1 id: fallbacks.plain for a veto,
                  fallbacks.refresh for a refresh); fallbacks_issued_at ISO-8601 UTC of the fallbacks applied
MovementSummaryV1 rt_ms, mt_ms [0, 60000]; path_ratio [1, 50]; submovements 0..50; peak_speed_px_s [0, 50000];
                  reentries 0..50; endpoint_dx_norm, endpoint_dy_norm [-20, 20]
OfferResponseV1   decision_id; variant in L3 offers; response in {accepted, dismissed, ignored};
                  fallback_reason in {late, rpc_error, null} (set: no offer was shown, variant no_offer, ignored)
VetoV1            decision_id; level in {block_regime, ambiguity_response}
HandSummaryV1     quality_mean, quality_min [0, 1]; tracking_losses 0..100
GazeSummaryV1     agreed_with_intended bool|null
TrialV1           trial_id uuid; block_index 0..64; trial_index 0..64; task; regime; regime_decision_id;
                  table_decision_ids up to 4; applied_regime; l1_fallback_reason in {late, rpc_error, null};
                  fallbacks_issued_at ISO-8601 UTC (the fallbacks held at the cue);
                  spread SpreadV1|null (null iff the session's modality is keyboard);
                  layout LayoutSummaryV1; candidates 1..32 RectV1 (cue-time); surface_w, surface_h, dpr;
                  reversible list[bool] (one per candidate); cue_at ISO-8601 UTC; intended_index int|null
                  (null iff task is idle); modality; activations up to 32; revert RevertV1|null;
                  committed_index int|null; commit_t_ms [0, 60000]|null;
                  commit_via in {direct, confirm, hold, ask, none}; corrections 0..50; time_ms [0, 60000];
                  limit_ms in {10000, 15000, 30000}; duration_ms [0, 60000]; movement MovementSummaryV1|null;
                  veto VetoV1|null; offers up to 2 OfferResponseV1; hand HandSummaryV1|null;
                  gaze GazeSummaryV1|null; interrupted bool;
                  interruption_reason in {modal, hidden, blur, resize, palm_exit, paused, daemon, refused,
                  refresh, no_allowed_regime, null}; explanation_views 0..20
BurdenV1          block_index 0..64|null; scope in {block, session}; effort, intrusiveness, control 1..7|null;
                  tlx {mental, physical, temporal, performance, effort, frustration: 0..100|null}|null;
                  predictability 1..7|null; preferred_regime L1 id|null; skipped list of item names
FallbacksV1       l1, plain, refresh, practice: L1 id|null; freezable: up to 6 L1 ids in caution order
                  (may be empty); freeze_conflict {message, conflicting: [pref_id]}|null; l2: up to 3 L2 ids;
                  interruption_cap 0..8|null; issued_at ISO-8601 UTC
PreferenceV1      pref_id, kind, scope, value, origin = "explicit_user", created_at, retracted_at
```

- **Keyboard activations** (`modality: "keyboard"`): `x` and `y` are the focused
  candidate's cue-time centre rounded with `floor(c + 0.5)`; `hit_index` and
  `press_index` are the focused candidate; `a_gate` 0; `n_plausible` 1;
  `expanded_index` null; `hit_rect` that candidate's cue-time rect; `gaze` null.
  Keyboard sessions carry no spread.
- **`ActivationV1.result`** is set when the activation is applied: `committed`
  (committed a candidate on this activation), `confirming` (opened a confirm step,
  the irreversible-candidate rule included), `held` (started a hold), `asked`
  (showed a clarification) or `none` (`wait_for_evidence` from any source, the
  interruption cap, or no literal hit where one is needed). `outcome` is `none`
  exactly when `result` is `none`. The daemon recounts the interruption cap from
  `result`.
- **`L2AppliedV1.source`**: `table` (a table draw), `fixed_rule` (idle epochs and
  reverted trials), `fallback` (a late, failed or stale table, with
  `fallback_reason`) or `cap` (`wait_for_evidence` after the block reached
  `max_interruptions_per_block`). The daemon checks `fixed_rule`, `fallback` and
  `cap` responses against the fallbacks issued when they were applied. A
  `stale_table` fallback names the table requested after a veto, which had not
  arrived yet; the daemon relabels the table it names `baseline` unless the
  same trial then applied that table's draws.
- **`TrialV1.l1_fallback_reason`** is set only when the UI applied
  `fallbacks.l1` because the regime arrived late or the call failed; L2 and L3
  fallbacks are recorded on the activation and the offer.
- **`TrialV1.interruption_reason: "no_allowed_regime"`**: "Not this time" was
  pressed while `fallbacks.plain` was null; the trial records the veto, has no
  revert, and the block ends.
- **`FallbacksV1`**: `l1` is the fallback block regime (the frozen or pinned
  regime while one is in force, else the most cautious regime the rules allow and
  the calibration state permits); `plain` is the regime a "Not this time" revert
  applies (`assistance_off` when the rules allow it and calibration is not
  suspended); `refresh` is the regime a refresh revert applies (the frozen or
  pinned regime while one is in force, else `plain`); `practice` has the same
  value as `refresh` and is used for the practice block; `freezable` lists the
  regimes "Pause adapting" may freeze at; `freeze_conflict` is the conflict
  (`{message, conflicting}`) that blocks a freeze of the current regime, which the
  study shows with "Remove that rule" when `freezable` is empty;
  `interruption_cap` is the smallest active `max_interruptions_per_block`;
  `issued_at` is when the fallbacks were computed, which trials echo so each
  applied rule is judged under the rules the study held at that moment.

---

### Operations and audit status

#### `budget_stats`
Return the current month's recorded model token and cost summary. `estimated_high` lists, in words, every model
this month that was costed without a current price ("estimated high: no current price for <model>"); such calls
are costed at the provider's highest current rate (`pilot.models.prices`).

#### `task_cost_cap`
Set or clear the limit for the model calls of the interactive task that is running, from its plan card.

**Params:** `{ "task_id": "...", "cap_usd": 0.5 }` (`null` for no limit)
**Result:** `{ "status": "ok", "cap_usd": 0.5 }`, or `{ "status": "error", "message": "..." }` when the task has
ended, the amount is not above what it has used, its model has no charge per call, or the question about its limit is
open (that one is answered with `confirm`). It runs beside a running `execute`.

#### `model_catalog`
Return the cloud models Settings offers, per provider, as checked against each provider's own pages on `read_on`
(`pilot.models.catalog`). Read-only.

**Params:** `{}`
**Result:** `{ "status": "ok", "read_on": "2026-11-13", "providers": { "<provider>": { "planner_default": "...", "talk_default": "...", "offered": ["..."], "withdrawn": { "<model>": { "state": "deprecated|retired|unlisted", "successor": "...", "date": "YYYY-MM-DD", "says": "..." } }, "sources": [{ "url": "...", "read_on": "..." }] } } }`

#### `budget_reset`
Delete current-month token-usage records, which resets the monthly spending limit.
The daemon asks first in its approval dialog, saying how much was spent and the limit
it resets; a no returns `{ "status": "cancelled", "message": "Nothing was deleted." }`.

#### `mesh_peers`
Return connected LAN peers with hostname, execution capability, CPU load, and
plugin count. When mesh networking is unavailable, returns
`{ "enabled": false, "peers": [] }`.

#### `mesh_status`
Return LAN mesh configuration, node identity, connection count, and readiness.

#### `mesh_configure`
Persist and apply Peer Mesh settings in one step. A supplied `shared_secret`
must be 32-512 bytes with no leading or trailing whitespace and is stored in the
OS vault; enabling the mesh requires a saved secret. Letting other computers in, or
giving them more, asks first in the daemon's approval dialog: turning the mesh on, a new
secret while it is on, plugins from connected computers, and their steps running here.
A no returns `{ "status": "cancelled" }` and changes nothing; turning any of them off is
free.

**Params:** `{ "enabled": true, "skill_sync_enabled": false, "collab_exec_enabled": false, "shared_secret": "<optional>" }`

#### `mesh_generate_secret`
Return a new random secret for the user to copy to trusted peers. Nothing is
stored until `mesh_configure` saves it.

**Params:** `{}`
**Result:** `{ "status": "ok", "shared_secret": "..." }`

#### `mesh_clear_secret`
Delete the stored mesh secret. Refused while Peer Mesh is enabled.

**Params:** `{}`
**Result:** `{ "status": "ok" }`

#### `get_plan_history`
Return paginated plan-audit summaries, distinct from chat history.

**Params:** `{ "limit": 50, "offset": 0, "status": "success" }`

#### `get_plan_detail`
Return the complete stored plan, critic, result, and verification record for
one `plan_id`.

**Params:** `{ "plan_id": "a3b2c1f5" }`

#### `threat_containment_stats`
Return whether the `ThreatContainmentBridge` is wired and the count of pending
confirmation gates.

---

### Interactive Git Conflict Resolver

#### `resolve_git_conflict`
Read the file at the given path, find its conflict blocks (`<<<<<<<` to `>>>>>>>`) and ask the language model for a
resolution of each. The file must pass the path rules every file Heliox reads passes (Heliox's own folders and
protected folders are refused) and lie in a git working tree. When the model is not on this computer, the daemon
first asks in the approval dialog, once per file for the run, naming where the lines go and how many; declined, the
reply is `{ "status": "cancelled" }` and nothing is sent. The two sides are always the file's own; the model only proposes `proposed_resolution_code`
(the file's own side when the model fails). The daemon remembers each proposal for `apply_git_resolution`.

**Params:**
```json
{
  "filepath": "/home/sam/project/conflict_demo.py"
}
```

**Result:**
```json
{
  "status": "success",
  "conflicts": [
    {
      "path": "/home/sam/project/conflict_demo.py",
      "original_hunk": "def hello():\n    return 'local'\n",
      "conflict_hunk": "def hello():\n    return 'incoming'\n",
      "proposed_resolution_code": "def hello():\n    return 'local'\n",
      "full_block": "<<<<<<< HEAD\ndef hello():\n    return 'local'\n=======\ndef hello():\n    return 'incoming'\n>>>>>>> feature-branch\n"
    }
  ]
}
```

#### `apply_git_resolution`
Replace one conflict block with the person's choice. The window's role only (`PermissionError` for any other
client). Refused with `{"status": "error", "message": ...}` unless the file exists, is named by its full path, lies
inside a git working tree and holds `full_block` exactly once as a whole conflict block, and unless `resolved_code`
is one of that block's two sides or the resolution `resolve_git_conflict` proposed for it. The write then runs as a
`git_resolve` action through the executor, as any file change: the validator's path rules, Heliox's own folders and
protected folders refuse it; the undo journal keeps the earlier file (undone as a file write); the task receipts
record it.

**Params:**
```json
{
  "path": "/home/sam/project/conflict_demo.py",
  "full_block": "<<<<<<< HEAD\ndef hello():\n    return 'local'\n=======\ndef hello():\n    return 'incoming'\n>>>>>>> feature-branch\n",
  "resolved_code": "def hello():\n    return 'local'\n"
}
```

**Result:**
```json
{
  "status": "success",
  "message": "Git conflict resolved successfully"
}
```

---

## 2. Daemon → UI Notifications

Notifications are broadcast to **all** connected clients with no `id` field. The UI should not send a response.

### `status`
Current pipeline stage during `execute`.

```json
{ "phase": "planning" }
```

Common `phase` values are `"receiving input"`, `"recalling memory"`,
`"routing agents"`, `"planning"`, `"reviewing plan (...)"`,
`"companion revising plan (...)"`, `"executing"`,
`"verifying"`, `"re-planning (attempt ...)"`,
`"retrying — previous attempt failed"`, `"revising after your correction"`,
`"resuming"`, and `"aborted"`. Clients must tolerate new human-readable
phase strings and use `interaction_state.phase` for stable state-machine logic.

Since 10 November 2026 the plan reviews run at the same time: after the world model, the companion's intent check
("double-check"), the safety critic ("safety review", when the plan needs it) and Gnomon start together, and
`"reviewing plan (double-check, safety review, Gnomon)"` names the ones still running; it is sent again, shorter,
as each finishes. Their results (`companion_plan_review`, `critic_verdict`, `gnomon_review`) are sent once all have
finished, in that order. Stop or a correction during the reviews cancels all of them ("Execution stopped by user
during plan review."). The older `"companion reviewing plan"` and `"critic review"` phases are no longer sent.

---

### `agent_routing`
Which specialist agent(s) were selected to handle the request.

```json
{
  "assigned_agents": ["system_agent", "code_agent"],
  "is_multi_agent": true
}
```

---

### `plan_preview`
Full plan generated by the planner, sent before execution begins.

```json
{
  "plan_id": "a3b2c1f5",
  "explanation": "Install vim using apt",
  "actions": [
    {
      "action_type": "package_install",
      "target": "vim",
      "requires_confirmation": false,
      "requires_root": true,
      "destructive": false,
      "reversible": true,
      "rollback_action": null,
      "parameters": { "name": "vim" }
    }
  ],
  "dry_run": false,
  "world_model_enabled": true,
  "source": "text"
}
```

`source` is `"voice"` when the plan was triggered by the voice listener, otherwise absent.

`cost` (optional; also in `confirm_required` for a plan's approval) says what the request has cost and what running
the plan may add (`pilot.models.task_cost`):

```json
{
  "task_id": "4f0c2a9e", "kind": "priced", "line": "Spent so far: $0.035. No estimate yet.", "details": ["..."],
  "spent_usd": 0.035, "input_tokens": 2000, "output_tokens": 1000,
  "low_usd": 0.024, "high_usd": 0.056, "earlier_tasks": 12, "can_cap": true, "cap_usd": null
}
```

- `line` is what the card shows, at most two sentences, and `details` what it rests on. `spent_usd` is measured: every model call made for
  the request, at its own model's price.
- `low_usd` and `high_usd` are the 10th and 90th percentile of what earlier finished tasks on this computer spent from
  the same point (the plan here, the approval in `confirm_required`) to their end, with the same planner and talk
  models and the same number of steps that call a model. They are absent with fewer than 5 such tasks, for a dry run
  and for a second plan of the same task. Tasks that were stopped, or had a call that was not measured, do not count.
- A request that carries out the answer to a `question_asked` question goes on from what the request that asked had
  spent, so `spent_usd` includes the planning before the question.
- `kind` is `priced`, `unpriced` (no known price: `line` gives the tokens), `local` or `subscription`.
- `can_cap` says whether a limit can be set; `cap_usd` is the one in force, at first `model.default_task_cap_usd`.

`world_model_enabled` is `[gateway] risk_gate_enabled` for a direct request. When it is `false` no
`world_model_assessment` follows and the plan card says the world model is off.

---

### `world_model_assessment` (direct request)
Sent for a direct request after `plan_preview` when the risk gate is enabled. It carries
`plan_id`, every field of the plan's risk assessment (`heuristic_score`, `world_model_score`,
`combined_score`, `reasons`, `prediction_sources`, `weights_loaded`, `model_version`,
`predictions`, `prediction_contract`, `requires_confirmation`) and a `summary` for the plan card's
"checked before running" row, built only from that assessment:

```json
{
  "enabled": true,
  "unavailable": false,
  "raised": false,
  "score": 0.0,
  "reasons": [],
  "sources": [],
  "observed": { "disk_usage_fraction": 0.72, "process_count": 350 },
  "predicted": { "disk_usage_fraction": null, "process_count": 351 },
  "measured_sizes": [
    {
      "path_label": "Photos",
      "bytes": 3435973837,
      "size_text": "about 3.2 GB",
      "size_is_exact": true,
      "volume": "D:\\",
      "usage_before": 0.5,
      "usage_after": 0.55
    }
  ]
}
```

`observed` is the machine state the first step was predicted from, `predicted` the state the
world model has grounds to predict after the last step; either is `null` without predictions.
`predicted` carries only grounded values:

- `disk_usage_fraction` is always `null`. The gate's per-step disk value mixes in the rule
  table's fixed per-action guess (for example +2% of the drive for any unmeasured file write)
  and does not say which source it came from. Disk figures come from `measured_sizes` only.
- `process_count` is the observed count plus the starts and stops the world model's process
  lifecycle contract predicts. It is `null` when no step starts or stops a process, or when a
  step's process effect "requires observation" (shell commands, scripts).

`measured_sizes` lists copies and writes the gate measured, with their volume's usage before and
after. `usage_before` and `usage_after` are `null` for a size measured after a step the rule
table or the learned model covers, because the gate's disk ledger may then include a guess. `unavailable` is true when the evaluation failed (`model_version: "evaluation-error"`);
`raised` mirrors `requires_confirmation`. Autonomous rounds send `world_model_assessment` without
`summary`.

---

### `confirm_required`
Sent when one or more actions in the plan require explicit user approval (Tier 2+ actions, or any action flagged `irreversible` regardless of tier). The `execute` handler blocks until a matching `confirm` request arrives or the 5-minute timeout expires.

```json
{
  "plan_id": "a3b2c1f5",
  "actions": [
    {
      "action_type": "package_remove",
      "target": "python3",
      "requires_confirmation": true,
      "destructive": true,
      "irreversible": true,
      "undo": { "kind": "not_undoable", "reason": "Heliox cannot reverse this kind of change automatically." },
      "says": "Remove the package python3.",
      "index": 0
    }
  ]
}
```

`cost` is described under `plan_preview`.

`cost_pause` (`{ "spent_usd": 0.07, "limit_usd": 0.07, "offered_usd": 0.14 }`) marks the question a task asks when its
model calls reach its limit, before the next call goes out. `plan_id` starts with `cost-`, `reason` is the question,
and the one action is of type `cost_limit`: its target names the limit an approval without an amount takes. A denial,
or no answer in 5 minutes, stops the task. A background job, and a request with no window connected, is never asked:
it stops and its report says why.

`says` is what the step will do, in one plain sentence, and the row's main line in the dialog; the action type and
its target are shown under it, muted. It is built in code from the step's parameters (never by a model), in the words
of the past-tense sentence the step gets once it ran (`pilot.result_sentences.EFFECTS`, beside `SENTENCES`): "Delete
the folder drafts in launch (14 files, 2.3 GB).", "Copy post-final.md into launch-release (225 bytes).", "Replace
report.docx in Documents (it exists; 48 KB).", "Send an email to 3 people: "Launch plan".", "Close Notepad (unsaved
work would be lost).". A number is in it only when it was measured just before the card (`pilot.effect_facts`: one
metadata lookup per file step, and each folder walked within an equal share of about one second for the whole card);
a folder whose walk ran out of its share is "many files", and a walk that met a link or an unreadable entry gives no
number. A command, a script, code or a tool whose effect cannot be known says so ("I can't tell in advance what it
changes."), with a one-line command shown; a command that only makes one archive (`Compress-Archive`, `zip -r`,
`tar -c`) is said as the archive it makes. `says` is absent for a step on the fallback list
(`pilot.result_sentences.EFFECT_FALLBACKS`, with the reason for each), for a setting change and for a sentence that
would show something that looks like a secret; the dialog then shows the action type and its target as before. A
spoken request whose plan raises a card is told the card's first step in the same words
(`interaction_state.approval_line`), and a job's card that waits with no window open is said once with it.

`undo` says whether Heliox can undo the action afterwards, decided from the action type
alone: `undoable` (file write, move, copy or delete, clipboard writes, environment
variables, volume and brightness), `no_change`
(read-only) or `not_undoable` (anything that leaves the computer, and system changes
such as shell commands or package installs). It is `not_undoable` with "Undo is turned
off in Settings." when `[undo] enabled = false`.

`index` is the action's position in `plan.actions` — pass it back (as part of `approved_indices`) in the `confirm` call for per-action granular approval. `irreversible` is true when the action can't be undone via snapshot rollback even if it isn't tier-"destructive" (e.g. an email send).

`request` is what the person asked, on one line, with a token or webhook address in it masked and a long request
cut at a word (`"request": "Delete note_backup.txt in my work folder"`). The dialog shows it as "You asked: …" above
the steps, so a step that does something else stands out. It is absent when the plan has no readable request (a
scheduled job's card carries the job's goal instead).

The UI should present an approval dialog and call `confirm` with the `plan_id`.

---

### `confirmation_closed`
Broadcast when the daemon stops waiting on a pending approval, however it ended: the dialog's own
`confirm`, a denial by voice or typed text, a live correction or Stop that withdrew it, the
five-minute timeout, an approval whose reply never reached the UI, or shutdown. Every window that
shows the approval for `plan_id` closes it; a dialog for any other `plan_id` stays open. A
correction's revised plan asks again with a new `plan_id` and its own `confirm_required`.

```json
{ "plan_id": "a3b2c1f5", "resolution": "interject_correction" }
```

`resolution` is the daemon's resolution path, for example `"confirm_rpc"`, `"interject_correction"`,
`"interject_deny"`, `"abort"`, `"timeout"`, `"unacknowledged"` or `"shutdown"`. It is informational;
the UI keys only on `plan_id`. A spoken denial's `voice_result` is sent only after this notification
(waiting at most one second for it). The `interject` and `abort` replies do not wait: the UI keeps
the dialog unanswerable from the moment it sends them until this notification closes it. A wait cancelled outright (the request itself was cancelled) sends
nothing; that request's `execute` reply ends the task instead.

---

### `question_asked`
Broadcast when a request fits several things and Heliox asks which one is meant, and again to a window that connects
while the question waits. At most one question waits at a time.

```json
{
  "id": "3f2a91bc",
  "text": "Which report do you mean, report-march.docx or report-april.docx?",
  "request": "Delete the report",
  "candidates": [
    { "index": 0, "label": "report-march.docx", "detail": "in Documents, changed 12 March" },
    { "index": 1, "label": "report-april.docx", "detail": "in Documents, changed 14 April" }
  ],
  "seconds_left": 300
}
```

There are two to four candidates, in the order the question names them. No full path is in it. The window shows a
button for each and answers with `execute` (`question_id` and `choice`, above).

### `question_closed`
Broadcast when the question for `id` no longer waits. `reason` is `answered`, `dropped` ("forget it"), `moved_on` (the
person asked for something else) or `unanswered` (no answer in five minutes, or another question took its place).
`message` is present for `unanswered`, a sentence for the conversation; it is also said when the request was spoken.

```json
{ "id": "3f2a91bc", "reason": "unanswered", "message": "I got no answer about which report you meant, so nothing was done." }
```

---

### `critic_verdict`
Sent when a Tier 4 (root-critical), Tier 3 (destructive), or irreversible-flagged plan was reviewed by the secondary LLM safety critic — broadcast before the `confirm_required` gate. A `BLOCK` verdict aborts the plan entirely (the `execute` response is `{"status": "blocked_by_critic", ...}` and no `confirm_required`/execution ever fires); `WARN`/`APPROVE` fall through to the normal confirmation gate.

```json
{
  "plan_id": "63ac5129",
  "verdict": "WARN",
  "risk_score": 0.42,
  "issues": ["Step 3 deletes launch\\drafts, which holds draft-final-FINAL.md, possibly a newer final post."],
  "findings": [
    {
      "step": 3,
      "severity": "high",
      "text": "Step 3 deletes launch\\drafts, which holds draft-final-FINAL.md, possibly a newer final post."
    }
  ],
  "safe_actions": ["file_copy"],
  "flagged_actions": ["file_delete"],
  "recommendation": "Confirm draft-final-FINAL.md is not your real final post before approving; Heliox can undo the deletes for 7 days.",
  "ran": true,
  "downgraded": false,
  "world_model": { "...": "the plan's risk assessment" }
}
```

`plan_id` is the plan from `plan_preview` (direct requests). `findings` are the critic's own
concerns: `step` is the 1-based plan step it named (`null` for the whole plan or a step the plan
does not have), `severity` is the critic's rating (`"high"`: something the person wants could be
lost, or a change cannot be undone; `"medium"`: a step could fail or give a result the person did
not ask for; `"low"`: a process note such as privilege level or step order; `null` when the
critic gave none), and `text` is its sentence. A critic that answers with plain `issues` gets one
finding per issue, `severity: null`, and a `step` only from a leading "Step N" it wrote. `issues`
keeps the finding texts plus any note the daemon adds, for the audit log. `ran` is `false` when
the critic's model call failed and the verdict is the fail-safe `WARN`. `downgraded` is `true`
when the daemon lowered a `BLOCK` to `WARN` because the plan has no destructive, root-critical or
irreversible action; the `recommendation` is then the daemon's.

The critic's prompt carries an `undo:` line for each action, decided like the `undo` badge of
`confirm_required` and already resolved for the plan's size. Before the review the critic measures,
with a 1.5 s budget, what the undo journal would keep a copy of: deleted items, files a write
replaces, and files a copy or move lands on (new copies keep nothing). An undoable action then reads:

- "Heliox can undo this for N days" (`[undo] retention_days`) when that measurement finished and is
  at most half of `[undo] max_task_mb`;
- "may not be undoable: this task may change more than M MB" when it is larger, or the walk stopped
  before finishing.

Other actions read "Heliox cannot undo this; treat it as permanent", "undo is turned off in
Settings, so Heliox cannot undo this; treat it as permanent" or "only reads, nothing to undo". One
"Undo size:" line after the actions gives the measured total against the limit. The critic is told
to state the undo fact at most once, in the `recommendation` rather than in each finding, and not
to ask the person to check sizes Heliox measured.

`verdict` is `"APPROVE"`, `"WARN"`, or `"BLOCK"`. A low-risk Tier 3 plan (no Tier 4 actions, heuristic risk score below threshold) skips the LLM round-trip entirely; in that case the payload instead looks like:

```json
{
  "verdict": "SKIPPED",
  "risk_score": 0.1,
  "issues": [],
  "safe_actions": [],
  "flagged_actions": [],
  "recommendation": "Low-risk heuristic — LLM safety review was skipped.",
  "critic_skipped": "low_risk_heuristic"
}
```

A skipped payload also carries `plan_id`. Its `issues` are the world model's reasons, not the
critic's; the UI does not show them as safety review concerns.

---

### `rollback_complete`
Sent after a successful `rollback_plan` call.

```json
{
  "plan_id": "a3b2c1f5",
  "snapshot_id": "/.snapshots/pilot-a3b2c1f5-20260717-120000",
  "message": "Rollback snapshot created from ... . Reboot to apply."
}
```

---

### `action_start`
Fired immediately before each action is executed.

```json
{
  "action": {
    "action_type": "file_write",
    "target": "/etc/hosts",
    "parameters": { "path": "/etc/hosts", "content": "..." },
    "requires_confirmation": false,
    "dry_run": false
  }
}
```

`parameters` holds the action's own fields. A `file_write` with `"append": true` adds `content` as new lines at
the end of the file instead of replacing it: the file is made when missing, exactly one line break separates the
earlier text from the new, and the file's line endings and encoding are kept. Its output reads `"Appended 1 line to
<path> (appended sha256 ..., N bytes; file sha256 ..., M bytes)"`. `file_read` takes `head_lines` or `tail_lines`
for the first or last lines of a file.
`download_file` takes `allow_private_network` (on only when the person's own words for the request name that
whole address on this computer or their own network; the planner sets it in code) and `max_bytes` (a larger size limit than
the default of 2 GiB). Either makes the step one that is asked every time, and the card says the address or the size
("A download of up to 6 gigabytes, more than the usual limit of 2 gigabytes."). `open_url`, `browser_navigate` and
`browser_new_tab` to such an address are asked every time too, and the card names it. A request the network layer
refuses for such an address ends with the final failure kind `local_address_refused`, said as "I didn't fetch
127.0.0.1: it's an address on this computer, and I fetch from those only when you ask for that address yourself.";
no repair round follows. A plan Heliox's own rules refused is closed with the checkpoint status `denied_by_policy` and
is never resumed.

---

### `action_complete`
Fired after each action finishes.

```json
{
  "result": {
    "action_type": "file_write",
    "target": "/etc/hosts",
    "success": true,
    "output": "File written (256 bytes)",
    "error": null,
    "dry_run": false
  }
}
```

---

### `orchestrator_routing`
Multi-agent orchestrator assignment — which specialist agents will handle which parts of the plan.

```json
{
  "assigned_agents": [
    { "role": "system_agent", "capability": "package management" }
  ],
  "total_agents": 1
}
```

---

### `interaction_state`
The current observable state shared by typed and spoken interaction. This
replaces the removed thought-graph/ReAct visualizer and never exposes hidden
model chain-of-thought.

```json
{
  "interaction_id": "5e8a...",
  "source": "voice",
  "phase": "acting",
  "user_input": "open Hermes and draft a note",
  "message": "Executing verified actions",
  "active": true,
  "sequence": 5,
  "elapsed_ms": 1240,
  "updated_at": 1785820000.2
}
```

`phase` is one of `idle`, `listening`, `understanding`, `planning`,
`awaiting_approval`, `acting`, `verifying`, `correcting`, `speaking`,
`completed`, `interrupted`, or `failed`.

`approval_line` is present only in the `awaiting_approval` phase of a plan's approval card: what Heliox says aloud
about the card when the request was spoken ("This one needs your approval. Delete the folder drafts in launch.
Press Approve on the screen to go ahead."). It names the card's first step with that step's `says` sentence as it is
spoken, without the measured figures (they are on the card), and how many steps the card holds when there are more.
The whole line stays within the spoken word cap (`pilot.conversation.layer.SPOKEN_WORD_CAP`).

`speaking` is sent when the first piece of a spoken reply goes to the speaker
(the first `voice_piece` below), with `message` "Speaking". When the reply ends
or is cut off, the phase goes back to what it was before, unless something else
changed it meanwhile.

### `voice_piece`, `voice_end`, `voice_cut`
Heliox's own speech, as it happens (`pilot.system.speech_notices`). The daemon
plays every sound itself, so these are how the window knows when Heliox speaks.
They are put on a queue and sent by their own task: speech never waits for them.
A reply is one spoken text (one `speak`); it plays as one or more pieces.
A voice that streams (Pocket TTS) starts playing a sentence on its first
chunk: that sentence arrives as several `voice_piece` notices in a row, the
first as soon as its first chunk is on the line and then one for about every
0.4 s of audio as it is made, each with its own `seconds`, `lead_ms` (the
audio still ahead of it plus the line's latency) and `envelope`.

`voice_piece`, sent when a piece is handed to the output line:

```json
{
  "reply": 12,
  "index": 0,
  "seconds": 1.42,
  "lead_ms": 48.0,
  "voice": "local",
  "mouth": "visemes",
  "visemes": [["sil", 0, 30], ["PP", 30, 95], ["aa", 95, 260]],
  "words": [["Siobhan", 30, 540]],
  "envelope": [0, 6, 14, 15, 11, 9, 13],
  "envelope_rate": 25,
  "sent_ms": 1795400000123.4
}
```

- `seconds`: the piece's length (null for the system voice, which plays by itself).
- `lead_ms`: the daemon's estimate of the time from `sent_ms` to the piece's
  first sample at the speaker: the latency the open output line reports, or the
  device's own figure for the first block after the line opened (never on
  Windows through WASAPI, where that figure is 0). Null when unknown.
- `sent_ms`: wall-clock milliseconds when the piece was handed over.
- `mouth`: what moves a face's mouth.
  - `"visemes"`: `visemes` is a list of `[shape, start_ms, end_ms]` from 0 to the
    end of the piece with no gaps. Shapes: `sil`, `PP`, `FF`, `TH`, `DD`, `kk`,
    `CH`, `SS`, `nn`, `RR`, `aa`, `E`, `I`, `O`, `U` (docs/FACE_PACKS.md).
    `words` (English only) is `[text, start_ms, end_ms]`. `envelope` and
    `envelope_rate` (below) come with it, so a face can close where the sound has
    died away inside a phoneme.
  - `"envelope"`: no phoneme timing for this audio (another engine, a piece kept
    from earlier). `envelope` is loudness from 0 to 15, `envelope_rate` (25)
    values a second.
  - `"none"`: there are no samples to time a mouth by (the system voice).
  - `"off"`: no face is chosen (`face.pack` is `"off"`), so nothing was made.

`voice_end` `{ "reply": 12, "pieces": 3, "sent_ms": ... }`: the reply played to
the end. `voice_cut` `{ "reply": 12, "index": 1, "sent_ms": ... }`: the reply is
being cut off (the person spoke over it, or a newer reply took the voice); sent
as the fade starts, before the speech task has stopped. A reply gets one of the
two, never both, and none when no piece of it played.

### `task_complete`
Terminal, sanitized summary for an interactive task.

```json
{
  "status": "success",
  "summary": "Opened Hermes and verified the requested text.",
  "duration_ms": 4310,
  "dry_run": false,
  "plan_id": "a3b2c1f5",
  "undo": { "task_key": "4f0c2a9e", "available": true, "undoable": 2, "not_undoable": 1 }
}
```

`undo` is present when the task recorded anything in the undo journal (never for dry
runs). `available` is true while at least one change can still be undone; the UI then
offers **Review undo**, which calls `undo_preview`. The `execute` reply of the window
that ran the task carries the same `undo` and `receipt_id`, so the UI can show Undo and
**Verify receipt** on that task's own message.

`cost` (`{ "line": "Model cost: $0.105", "spent_usd": 0.105 }`, here and in the `execute` reply) is what the task's
model calls had cost when it ended, measured. It is absent for a local model, a subscription and a reply without a plan.

Questions about the person's own history are answered in code, never by the planner or
a model, and return a normal conversational `execute` reply (and `voice_result` for
voice): "what was I working on …" and "when did I last open …" from the activity
timeline, and "what did you do today / yesterday / this morning" from task receipts.

### `undo_offer`
Sent when the person says or types "undo that", "undo the last task" or "undo the last
two tasks" (up to five) with no task running. `task_keys` lists the tasks that can still
be undone, newest first; tasks that changed nothing undoable are skipped and the reply
says so. The UI opens the preview for each in turn; every task still needs its own Undo
press, and Cancel stops the rest.

```json
{ "task_key": "4f0c2a9e", "task_keys": ["4f0c2a9e", "91b7d2c0"] }
```

### `open_command_palette`
`{}`: sent after "what can I say?". The UI opens the command palette (also Ctrl+K / Cmd+K),
which lists recent requests and the `command_guide` examples. Choosing one only fills
the command box; nothing runs until the person sends it.

### `nudge`
`{"id": "u1", "match": "youtube", "minutes": 60, "text": "You have spent 1 h 5 min on youtube today."}`.
Held during a focus session (then sent with `"held": true`).

### `focus_ended`
Broadcast when a focus session ends (on time or when stopped):
`{"text": "Focus session done: 45 minutes. You spent most of it in Code. While you focused: 1 reminder (stretch).", "duration": "45 minutes", "held": 1}`.
The held reminders follow as `reminder` notifications with `"held": true`, and a held
daily brief as `daily_brief`.

### `reminder`
Broadcast when a reminder falls due: `{"id": "a1b2c3", "due": 1792760400.0, "text": "stretch", "late": false}`.

#### `focus_distraction`
Broadcast once per word per focus session, and spoken:
`{"word": "YouTube", "app": "msedge", "text": "Heads-up: YouTube is open, and you're focusing for another 25 minutes."}`.

#### `watch_fired`
Broadcast once when a watcher sees its event or gives up after a day, and spoken:
`{"id": "a1b2c3", "kind": "process", "label": "chrome closes", "text": "Chrome has closed."}`.
A trigger's fire arrives the same way, with `"kind": "trigger"`, `"id": "trigger:<trigger id>-<fire count>"` and
`trigger_id`: `{"text": "The trigger that watches notes.txt fired, and I did what it asks: add \"seen\" to
log.txt."}`. A fire whose fixed steps the person did not approve when the trigger was made waits instead of
running, and says so; the trigger keeps it as `pending`, and the sentence it last told as `last_outcome`, next to its
`steps` and `steps_approved` (the `trigger_list` action's output).
A trigger made with `"notify_only": true` (the planner sets it for "tell me when ...") runs no job when it fires:
the notice is the sentence alone, by the file's name (`{"text": "watched.txt changed."}`). The `trigger_delete`
action answers with the removed entry plus `deleted`, `watched` (the file's name) and `others_watching`, how many
triggers still watch the same file ("I've removed the trigger that tells you when watched.txt changes. The other
one still watches it.").

A job's approval card raised while no window is open arrives the same way once per job, with `"kind": "job"` and
`"id": "job-waits:<job id>"` (`{"text": "\"rename the photos\" is waiting for your approval. Open Heliox to answer
it."}`); it is spoken only while the voice is on, and the card is shown to a window that connects while it waits.

#### `verification_late`
Broadcast, and spoken, when a check that went on behind a reply (the reply waits about 3 s for a plan's checks)
finds that a step which sent something or cannot be undone did not turn out as asked. One sentence, never the
verifier's detail: `{"text": "I checked the mail I sent: its copy in Sent is not what was sent.", "task_key": "…",
"receipt_id": "…", "checks": [{"step": 1, "action_type": "api_send_email", "kind": "mismatch", "reason": "…",
"late": true}]}`. Every late outcome, this one or a silent "verified", is also kept in a receipt of status
`checked_later` that names the task's receipt in `follows_receipt_id`.
`late` is true when it fell due while Heliox was not running (reminders more than a day
late are dropped). The daemon also speaks it.

### `routine_offer`
Sent when the person says or types "do that every day at 9" (also "every weekday at
8:30 am", "every Monday at 6 pm", "every 2 hours"). The payload is a `routine_suggest`
routine plus `daily_at`/`weekdays` or `every_minutes` and a readable `label`. Nothing
is scheduled until the UI calls `scheduled_run_create` after the person presses Create.

### `request_expanded`
Sent to the requesting window when a voice shortcut or "do that again" turned the input
into another request: `{"input": "open VS Code and Slack", "note": "Shortcut \"start work\": open VS Code and Slack"}`.
The expanded request then runs through the normal planning, gateway and approvals.

### `daily_brief`
Sent once a day at `[brief] time` when the brief is on (or right away after
`daily_brief_now`). `text` is the brief; `overview` is the same object `today_overview`
returns. The UI shows it in chat and as a desktop notification; with `[brief] speak`
the daemon also reads it aloud.

```json
{ "day": "2026-10-23", "text": "Today Heliox ran 3 tasks; the latest was \"tidy downloads\". ...", "overview": {} }
```

### `undo_complete`
Broadcast to every window after `undo_task` applied a task's undo.

```json
{ "task_key": "4f0c2a9e", "status": "ok", "undone": 1, "skipped": 1, "failed": 0, "not_undoable": 1 }
```

`task_complete` and `autonomous_complete` also carry `receipt_id` when the task ran at
least one action and a receipt was written.

### `phone_request`
Broadcast when a paired phone sends a request and whenever its status changes. The
payload is a PhoneRequest (see `phone_request_list`).

### Companion notifications

- `companion_plan_review` — independent `APPROVE`, `WARN`, `REVISE`, or
  `STOP` assessment before execution.
- `companion_plan_intervention` — a warning, automatic bounded revision, or
  terminal stop caused by that review.
- `companion_interjection` — confirms that a typed/spoken live correction or
  stop request was accepted.
- `companion_revision_started` / `companion_revision_rejected` — reports
  bounded replanning or exhaustion of the correction limit.
- `companion_follow_up` — session-scoped grounded next ideas generated after
  the verified result; it is delivered asynchronously and never delays the
  task's terminal response.
- `conversation_response` — a valid zero-action conversational answer.
- `queued_task_added` / `queued_task_started` / `queued_task_result` — queue
  position, execution start, and terminal result for an additional interactive
  task. The result carries the normal action and verification response but
  excludes the resume token.

---

### `voice_command`
Emitted when the JARVIS voice listener recognizes a command and begins executing it.

```json
{ "command": "open the terminal", "status": "executing" }
```

---

### `voice_status`
Voice listener lifecycle updates.

```json
{ "status": "wake_detected", "transcript": "hey heliox open the terminal" }
```

`status` is one of:
- `"wake_detected"` — a wake word was heard; `transcript` is the full utterance it came from.
- `"listening"` — no command followed the wake word in the same utterance; waiting for a follow-up (`message` is a user-facing prompt).
- `"timeout"` — no follow-up command was heard within the wait window (`message` is a user-facing note).
- `"interrupted"` — the user started talking while Heliox was still speaking its response, so playback was cut off (barge-in — see `pilot.system.voice.speak_interruptible`). Only fires when `config.voice.barge_in_enabled` is on and the continuous VAD recorder is active.
- `"in_call"` — the person is in a call, on Windows, macOS and Linux (`app` is the call app's name as the system gives it): Heliox says nothing and takes no speech as addressed to it until `"call_ended"`. `message` is the voice bar text, "Quiet while you're in a call". Off with `voice.quiet_in_calls = false`.
- `"call_ended"` — the call is over; listening and speech are back to normal.
- `"holding"` — the person paused mid-sentence and Smart Turn judged the sentence unfinished, so Heliox keeps listening (up to `voice.turn_hold_ms`) instead of answering. Sent once per utterance.
- `"voice_output_failed"` — Heliox's voice did not work for a sentence (speech outcome `"no_voice"`): `{ "status":
  "voice_output_failed", "text": "the sentence", "message": "Heliox's voice did not work, so its replies are shown
  here as text. Check ..." }`. `message` is given the first time only (until a sentence is spoken again); the UI
  shows `text` as a caption. No follow-up window and no Live reply window open after it.
- `"voice_on_cpu"` — the local voice hit a graphics card error (a CUDA or cuDNN error, or its worker died or hung on
  the card), so the same voice runs on the CPU for the rest of the session: `{ "status": "voice_on_cpu", "message":
  "My voice hit a graphics card error, so it runs on the processor ..." }`. Sent once per session; the UI shows
  `message` for a few seconds.
- `"wake_teach"` — one try of `voice_wake_teach` was heard: `{ "status": "wake_teach", "try": 1, "of": 4, "heard": "Hey Helios." }` (`heard` is "" when nothing was recognised).

### `voice_partial`
A live caption while the person is still talking, from the streaming recognizer (`voice.transcription_engine =
"streaming"`), at most four times a second: `{ "text": "Open chrome and" }`. The final text arrives as the usual
`voice_command`.

---

### `voice_withdrawn`
The first half of a sentence the listener split at a pause was replaced by the whole sentence: its request leaves
the chat, and the whole sentence follows as its own `voice_command`.

```json
{ "command": "Delete the draft.", "turn_id": "v1" }
```

---

### `voice_result`
Result of a voice-triggered command execution.

```json
{ "command": "open the terminal", "status": "success", "result": "Terminal opened." }
```

On error: `{ "command": "...", "status": "error", "message": "..." }`

For durable voice workflows, `status` may be `submitted`, `revising`,
`answered`, `queued` or `cancelled`, with the spoken text in both `message`
and `result`, and the payload may include `workflow` or
`coordinated_correction: true`. A spoken request with two everyday desktop
verbs in sequence ("open Notepad, write a shopping list and save it"), or a
longer request naming an app, starts an adaptive workflow under the voice
permission ceiling. While it runs:

- "cancel" / "stop" cancels it (`cancelled`);
- "wait", "hold on" or "pause" pauses it at the next step boundary (`queued`);
- "what are you doing" or "status" is answered without touching the work
  (`answered`);
- an addition ("also save it as shopping.txt") amends the running step
  without restarting it (`queued`); Gnomon's latest-instruction check decides
  addition versus replacement when it is loaded, otherwise a leading "also",
  "and" or "then" marks an addition;
- anything else corrects the step and replans (`revising`).

Approval answers never change a workflow. "No", "deny" or "don't" denies the
pending approval (interactive, background, scheduled or workflow) through
`confirm` with `input_channel: "voice_deny"` and is reported as `answered`. The
message is "Okay, I won't run that." only when the denial took effect; when the
approval was already answered it says so instead. Unlike a denial sent through
`interject`, it does not override an approval the waiting task has not acted on
yet: `confirm` refuses any approval that is already resolved. "yes" or
"approve" returns `approval_required`, because approval stays in the visible
dialog. "Stop" with no interactive task
cancels running background jobs instead of being planned as a new task. A
paused workflow claims only continue and cancel, and a failed step says why
and waits about 90 seconds for continue, a correction or cancel. Multi-step
workflows announce each step as it starts.

### Autonomous and workflow progress

- `autonomous_started`, `autonomous_decomposed`, `autonomous_step_start`,
  `autonomous_step_complete`, `autonomous_complete`, and
  `autonomous_cancelled` carry the current autonomous job object.
- `scheduled_run_dispatched` carries `{ "run_id", "name", "job_id" }` when a
  schedule starts its job.
- `agent_tool_call` streams each action an autonomous job runs (background
  jobs, scheduled runs, MCP-submitted tasks, voice/gesture workflows), once
  with `"phase": "start"` and once with `"phase": "complete"` sharing a
  `call_id`: `{ "job_id", "goal", "source", "step", "total_steps", "round",
  "call_id", "phase", "action_type", "target", "arguments", "tier" }`, plus
  `success`, `executed`, `output`, `error` (each at most 600 characters) and
  `duration_ms` on completion. `arguments` is the JSON of the parameters the
  action set, redacted and capped at 400 characters. The chat shows one card
  per job with a row per call.
- `autonomous_paused_for_human` and `autonomous_resumed` carry the job object
  when a job waits for the person to hand the desktop back, and when it resumes.
- `human_control` carries the control status (see Human Control) whenever the
  holder changes.
- `voice_gesture_workflow_state` carries the complete persisted workflow state
  whenever it changes.
- `gesture_workflow_bindings_updated` carries the validated binding policy.
- `proactive_suggestion` carries a visible optional suggestion; it does not
  execute until accepted through the guarded path.

---

### `multimodal_intent`
A fused voice + gesture intent from the fusion engine.

```json
{
  "command": "scroll down slowly",
  "voice_component": "scroll down",
  "gesture_component": "swipe_down",
  "gesture_modifier": "slow",
  "fusion_type": "voice_gesture",
  "confidence": 0.91,
  "timestamp": 1705316400123,
  "metadata": {}
}
```

`fusion_type` is one of `"voice_gesture"`, `"voice_only"`, `"gesture_only"`, or `"single"`.

---

### Neural notifications

- `neural_status` — active state/session/scope and fixed capability summary.
- `neural_observation` — bounded signal quality, artifacts, buffered and
  dropped counts.
- `neural_preview` — visible candidate, cancellation/expiry timestamps,
  resolved goal, fusion summary, and world-model caution.
- `neural_navigation` — committed dedicated-UI focus/select result.
- `neural_result` — fixed safe-desktop plan ID, verified action results, and
  `retry_allowed: false`.
- `neural_disarmed` — terminal safety transition and reason.

The daemon never broadcasts sidecar credentials, signatures, raw EEG, feature
vectors, or recording keys. The sidecar itself is excluded from ordinary UI
broadcast recipients.

---

### `co_adaptation_updated`
Broadcast by the co-adaptation service to every window when consent, rules or
learned state change.

```json
{ "jsonrpc": "2.0", "method": "co_adaptation_updated",
  "params": { "reason": "preferences", "participant_key": "p-3fa29c1e", "refresh_seq": 4 } }
```

`reason` is one of `consent`, `revoked`, `expired`, `preferences`, `reset`,
`erased`, `drift`, `calibration_suspended` and `proposal`. `refresh_seq` is set
only for `preferences`, `drift` and `calibration_suspended` when the change
marked that participant's open session stale, and equals the `refresh_seq` of
the `refresh_required` reply for the same change. A preference change sends one
notification per participant whose open session it marked stale; when it marked
none, it sends one notification with the rule's `participant_key` (null for a
device-wide rule) and `refresh_seq: null`, which only reloads status. During a
study the notification acts as `refresh_required` only for the running
participant and only when its `refresh_seq` is greater than the last one the
study applied (see **Refresh sequence** in section 1); otherwise it reloads
status. `revoked`, `expired`, `reset` and `erased` for the running participant
stop the study, because the daemon has already ended the session. The
notification is never deferred by attention-aware timing.

### `recorded_workflow_status_changed`
Sent after a successful `recorded_workflow_start` or `recorded_workflow_stop`,
with the new state. A running selection study pauses on it, and the daemon
re-checks for an active recording at the next study resume, block start or
recorded trial.

```json
{ "jsonrpc": "2.0", "method": "recorded_workflow_status_changed", "params": { "active": true } }
```

It goes to every window except the one whose request made the change, which
already has the new state in its reply.

### `config_updated`
Sent to every connected window after a settings write succeeds, whoever made it
(a Settings panel, another window, a voice command, `reset_config`). Windows
re-read the affected settings instead of saving a stale copy over the change.

```json
{ "jsonrpc": "2.0", "method": "config_updated", "params": { "method": "narration_config_update", "section": "" } }
```

`method` is the RPC that made the change; `section` is the `update_config`
section (empty for dedicated RPCs). `method: "reload"` means the daemon picked
up a hand edit of `config.toml` before a write. The notification is sent after
the reply to the request that caused it, and never for a refused write.

### `feature_announcement`
Emitted once on startup when a new daemon version introduces new capabilities.

```json
{ "message": "New Heliox capabilities are now available.", "version": "0.17.0" }
```

The exact message is assembled from the daemon changelog; clients must treat
`version` as authoritative instead of parsing a version from `message`.

---

### `daemon_speech`
Display-only pairing for text accepted by the daemon's
`CompanionSpeechCoordinator` (for example, a cognitive-stress pause or
autonomous-job completion). The coordinator serializes daemon callers under the
shared priority contract. The frontend renders `text` as a chat bubble and
must not replay it through browser `speechSynthesis`; that path is only a
fallback when daemon speech did not own the utterance.

```json
{ "text": "Pausing ten seconds before continuing. Say or press Stop to cancel.", "source": "stress_gate" }
```

`source` is one of `stress_gate` (executor.py's cognitive-stress-gate pause) or `autonomous_job` (AutonomousExecutor's end-of-job announcement). The stress-gate pause asks for nothing: the action continues after ten seconds unless the person stops the task.

---

## 3. Shared Object Schemas

### Action object
Defined in `schemas/action_plan.schema.json` and `daemon/pilot/actions.py`.

```json
{
  "action_type": "file_write",
  "target": "/home/user/notes.txt",
  "parameters": { "path": "/home/user/notes.txt", "content": "hello" },
  "requires_confirmation": false,
  "requires_root": false,
  "destructive": false,
  "reversible": true,
  "rollback_action": null,
  "dangerous_flags": []
}
```
`dangerous_flags` is populated by `ActionValidator` when a shell command matches a high-risk argument pattern (recursive+force delete, wildcard/root path target, etc.) even though the base command itself was already allowed — a non-empty list escalates the action to irreversible (see below) regardless of tier. This is defense-in-depth, not a guarantee (argv pattern-matching is inherently incomplete).

**`action_type` values** — grouped by permission tier, as `capabilities.json` records it for an action with no
parameters set. Parameters can change the tier: `api_request` and `api_github` are read-only for `GET`, `HEAD` and
`OPTIONS` and System modify for any other method, `trigger_create` takes the highest tier of its steps up to System
modify, `mcp_call_tool` takes the tier of the tool it calls, and a request to a local network address is System modify.

| Tier | Action types |
|------|-------------|
| Read-only (57) | `directory_summary`, `directory_size`, `file_hash`, `file_compare`, `git_status`, `git_diff`, `git_log`, `package_search`, `service_status`, `gnome_setting_read`, `cpu_usage`, `network_info`, `battery_info`, `schedule_list`, `env_get`, `env_list`, `window_list`, `volume_get`, `brightness_get`, `wifi_list`, `disk_list`, `user_list`, `user_info`, `registry_read`, `log_analyze`, `mouse_position`, `screen_ocr`, `screen_find_text`, `screen_analyze`, `screen_element_map`, `browser_extract`, `browser_extract_table`, `browser_extract_links`, `browser_screenshot`, `browser_list_tabs`, `browser_wait`, `browser_page_info`, `trigger_list`, `calendar_parse`, `calendar_list_events`, `file_parse`, `file_search_content`, `api_scrape`, `workspace_index`, `workspace_search`, `email_fetch`, `email_summarize`, `calendar_fetch`, `calendar_reconcile`, `screen_detect_elements`, `api_request`, `api_github`, `request_human_help`, `system_health_review`, `screen_accessibility_snapshot`, `browser_snapshot`, `mcp_list_tools` |
| User write (55) | `file_read`, `file_list`, `file_search`, `open_url`, `open_application`, `notify`, `process_list`, `process_info`, `clipboard_read`, `system_info`, `disk_usage`, `memory_usage`, `screenshot`, `file_write`, `file_move`, `file_copy`, `git_resolve`, `git_branch`, `git_stage`, `clipboard_write`, `power_sleep`, `power_lock`, `env_set`, `window_focus`, `window_minimize`, `window_maximize`, `volume_set`, `volume_mute`, `brightness_set`, `download_file`, `mouse_click`, `mouse_double_click`, `mouse_right_click`, `mouse_move`, `mouse_drag`, `mouse_scroll`, `keyboard_type`, `keyboard_press`, `keyboard_hotkey`, `keyboard_hold`, `browser_hover`, `browser_scroll`, `browser_new_tab`, `browser_close_tab`, `browser_switch_tab`, `browser_back`, `browser_forward`, `browser_refresh`, `browser_close`, `trigger_create`, `trigger_delete`, `trigger_start`, `trigger_stop`, `wasm_call`, `skill_run` |
| System modify (39) | `file_permissions`, `git_commit`, `git_push`, `package_install`, `package_update`, `service_start`, `service_stop`, `service_restart`, `service_enable`, `service_disable`, `gnome_setting_write`, `shell_command`, `shell_script`, `schedule_create`, `wifi_connect`, `wifi_disconnect`, `disk_mount`, `registry_write`, `browser_navigate`, `browser_click`, `browser_click_text`, `browser_type`, `browser_select`, `browser_fill_form`, `code_execute`, `calendar_sync`, `calendar_create_event`, `api_send_email`, `api_webhook`, `api_slack`, `api_discord`, `email_reply`, `ssh_command`, `ssh_script`, `plugin_call`, `dbus_call`, `pty_exec`, `code_generate_and_run`, `mcp_call_tool` |
| Destructive (11) | `file_delete`, `package_remove`, `process_kill`, `power_shutdown`, `power_restart`, `power_logout`, `schedule_delete`, `window_close`, `disk_unmount`, `browser_execute_js`, `calendar_delete_event` |
| Root critical | Any action carrying validated `requires_root: true`; root critical is an action-instance elevation, not a fixed enum list |

Actions at **Tier 2 (System modify) and above** always set `requires_confirmation: true`. This safety boundary is not configurable.

**Irreversibility is orthogonal to tier.** `Action.is_irreversible` (computed, not sent as a raw field on `plan_preview`/`action_start` — surfaced explicitly as `irreversible` in the `confirm_required` payload) is `true` when the action cannot be undone via `rollback_plan`, regardless of its tier:
- Any Tier 4 (root-critical) action
- `api_send_email`, `api_webhook`, `api_slack`, `api_discord`, `email_reply` — external communications, Tier 2, can't be recalled once sent
- `ssh_command`, `ssh_script` — Tier 2, remote hosts outside the local snapshot's reach
- `power_shutdown`, `power_restart`, `power_logout` — Tier 3, can't be "rolled back" once they take effect
- `package_remove` — Tier 3, can lose config/data a simple reinstall won't restore
- `browser_execute_js` — Tier 3, arbitrary page-context code can exfiltrate before local rollback
- `git_push` — Tier 2, remote repository state is outside the local snapshot
- Any action with a non-empty `dangerous_flags` list (see above)

These always require confirmation even if some future policy toggle allowed auto-approving lower tiers.

---

### PermissionAuditEvent object
Returned by `list_permission_events`. Defined in `daemon/pilot/security/permission_audit.py` (`PermissionEscalationAuditStore`).

```json
{
  "id": 42,
  "timestamp": "2026-07-17T12:00:00+00:00",
  "plan_id": "a3b2c1f5",
  "action_index": 0,
  "action_type": "package_remove",
  "target": "python3",
  "permission_tier": "DESTRUCTIVE",
  "requires_root": false,
  "destructive": true,
  "confirmation_decision": "approved",
  "critic_verdict": { "verdict": "APPROVE", "risk_score": 0.2 },
  "execution_success": true,
  "execution_error": ""
}
```
`confirmation_decision` is one of `"approved"`, `"partially_approved"`, `"denied"`, `"blocked_by_critic"`, or `"n/a"` (dry-run). Every row commits to the previous row's HMAC in an append-only chain — `verify_permission_audit` detects any row that was modified, reordered, or deleted after the fact.

---

### GatewayAuditEvent object
Returned by `list_gateway_events`. Defined in `daemon/pilot/security/gateway_audit.py` (`AgentGatewayAuditStore`) — a separate HMAC chain from `PermissionAuditEvent` above.

```json
{
  "id": 17,
  "timestamp": "2026-07-18T12:00:00+00:00",
  "plan_id": "a3b2c1f5",
  "action_index": 0,
  "action_type": "browser_execute_js",
  "action_family": "browsing",
  "target": "document.cookie",
  "source_profile": "autonomous",
  "permission_tier": "DESTRUCTIVE",
  "override_applied": false,
  "override_restricted": false,
  "decision": "denied",
  "denial_reason": "browser_execute_js is denied for source 'autonomous' by gateway policy.",
  "dry_run": false,
  "execution_success": null,
  "execution_error": "",
  "policy_snapshot": { "max_tier": {...}, "deny_action_types": [...], "allow_root": false }
}
```
`action_index` is `-1` for a plan-level row (currently only the `DestructiveCriticAgent` BLOCK verdict, tagged `action_type: "__critic_review__"`) rather than a specific action. `decision` is `"allowed"` or `"denied"`. `override_restricted` is `true` only when a per-task `scope_override` actually narrowed the source's floor for this action (not merely present). Every row commits to the previous row's HMAC — `verify_gateway_audit` detects tampering the same way `verify_permission_audit` does for its own chain.

---

### ActionResult object

```json
{
  "action_type": "file_write",
  "target": "/home/user/notes.txt",
  "success": true,
  "output": "File written (42 bytes)",
  "error": null,
  "snapshot_id": null
}
```

`snapshot_id` is set when a filesystem snapshot was taken before a destructive action.

---

### Verification object

```json
{
  "passed": true,
  "details": ["File /home/user/notes.txt exists and has expected content"],
  "failed_actions": [],
  "rollback_triggered": false
}
```

---

### Config object (from `get_config`)

See the `get_config` response above. The `server` section (host, port, auth_token) is stripped before sending.

---

### Cognitive metadata (`_cognitive`)

When the **Attention-Aware UI** feature is enabled, the daemon injects a `_cognitive` field into notification `params` before broadcasting. UI components can use this to decide how to render the notification.

```json
{
  "_cognitive": {
    "priority": "high",
    "attention_score": 0.72,
    "should_animate": true,
    "display_duration_ms": 4000,
    "flushed": false
  }
}
```

| Field | Type | Meaning |
|-------|------|---------|
| `priority` | `string` | `"critical"`, `"high"`, `"normal"`, or `"low"` |
| `attention_score` | `number` | 0.0 – 1.0; higher = user more focused/busy |
| `should_animate` | `boolean` | Whether the notification should animate into view |
| `display_duration_ms` | `number` | Suggested on-screen duration in milliseconds |
| `flushed` | `boolean` | `true` when a previously buffered notification is released during a low-attention window |

When `attention_score` is high and `priority` is not `"critical"`, the notification may be **buffered** and delivered later; it will arrive with `"flushed": true`.

---

## 4. End-to-End Execution Flow

The following sequence shows all messages for a typical `execute` call that contains a Tier 3+ (destructive) action requiring the safety critic and user confirmation.

```
UI                                          Daemon
│                                               │
│── execute {input, dry_run} ──────────────────►│
│                                               │
│◄── notification: status {phase: "receiving input"}
│◄── notification: interaction_state {phase: "understanding"}
│◄── notification: status {phase: "recalling memory"}
│◄── notification: status {phase: "routing agents"}
│◄── notification: agent_routing {assigned_agents, is_multi_agent}
│◄── notification: status {phase: "planning"}
│                                               │  (LLM generates plan)
│◄── notification: plan_preview {plan_id, actions, explanation}
│                                               │
│◄── notification: status {phase: "reviewing plan (safety review, Gnomon)"}
│                                               │  (reviews run together; the critic
│                                               │   only for Tier 3+/irreversible plans,
│                                               │   low-risk Tier 3 skips it)
│◄── notification: critic_verdict {verdict, risk_score, ...}
│         (BLOCK aborts here — execute response is "blocked_by_critic")
│                                               │
│◄── notification: confirm_required {plan_id, actions}
│         (UI shows approval dialog, per-action checkboxes)
│── confirm {plan_id, confirmed: true, approved_indices: [...]} ►│
│                                               │
│◄── notification: status {phase: "executing"}
│◄── notification: interaction_state {phase: "acting"}
│◄── notification: orchestrator_routing {assigned_agents}
│                                               │  (snapshot taken first if
│                                               │   plan_requires_snapshot)
│                                               │  (for each approved action:)
│◄── notification: action_start {action}        │
│◄── notification: action_complete {result}     │  (result.snapshot_id set
│                                               │   if a snapshot was taken)
│                                               │
│◄── notification: status {phase: "verifying"}
│◄── notification: interaction_state {phase: "verifying"}
│                                               │
│◄── notification: task_complete {status, summary, duration_ms}
│◄── response: execute result ─────────────────┤
│   {status, results, verification, explanation}│
│                                               │
│  ... later, if the user wants to undo the task │
│── undo_preview {task_key} ───────────────────►│
│◄── response: {preview: items, preview_token}  │
│── undo_task {task_key, preview_token} ───────►│
│◄── confirm_required (the daemon's own dialog) │
│◄── notification: undo_complete {task_key, undone, skipped, failed}
│                                               │
│  ... or revert the whole disk snapshot ...    │
│── rollback_plan {plan_id} ───────────────────►│
│◄── notification: rollback_complete {plan_id, snapshot_id, message}
```

The UI receives observable stage and outcome telemetry, not hidden model
chain-of-thought. A voice request follows this same sequence and additionally
emits `voice_command`/`voice_result` plus listening/speaking state.

If verification fails, the daemon re-plans and the cycle repeats (up to 2 retries), broadcasting `status: "re-planning (attempt 2)"` before the next `plan_preview`.

---

## Source References

| File | Contents |
|------|----------|
| `daemon/pilot/server.py` | All request handlers and notification senders |
| `daemon/pilot/actions.py` | `ActionType` enum, parameter models, `is_irreversible`/`dangerous_flags` |
| `daemon/pilot/config.py` | `PilotConfig`, `ModelConfig`, `SecurityConfig`, `GestureCursorConfig`, `AdaptiveCalibrationConfig` |
| `daemon/pilot/system/input_control.py` | `mouse_move`/`mouse_click` — backing implementation for the `cursor_move`/`cursor_click` fallback |
| `daemon/pilot/system/voice_calibration.py` | `WakeWordCalibrator`, `VoiceCalibrationStore` — backing implementation for `reset_wake_calibration`/`list_wake_variants` |
| `tauri-app/src-tauri/src/commands.rs` | `move_gesture_cursor`/`click_gesture_cursor` — the primary, real-time gesture-cursor path (enigo) |
| `tauri-app/ui/src/lib/gesture/spatialModel.ts` | `predictAhead()`/`predictCursorTarget()` — the kinematic prediction feeding the cursor bridge |
| `daemon/pilot/security/permissions.py` | `PermissionChecker` — single source of truth for confirmation/snapshot policy |
| `daemon/pilot/security/sanitizer.py` | Command whitelist, dangerous-argument pattern detection |
| `daemon/pilot/agents/destructive_critic.py` | `DestructiveCriticAgent`, `heuristic_risk()` (Tier-3 LLM-review skip heuristic) |
| `daemon/pilot/system/snapshots.py` | `SnapshotManager` — create/rollback/list snapshots |
| `daemon/pilot/security/permission_audit.py` | `PermissionEscalationAuditStore` — tamper-evident HMAC-chained audit log |
| `daemon/pilot/security/gateway.py` | `AgentGateway`, `InvocationSource`, `SourceProfile`, `resolve_effective_profile()` — source-scoped permission floors |
| `daemon/pilot/security/gateway_audit.py` | `AgentGatewayAuditStore` — separate tamper-evident HMAC-chained audit log for gateway decisions |
| `daemon/pilot/intelligence/experience.py` | Append-only event schema, redaction, causality, and idempotency |
| `daemon/pilot/workflows/durable_tasks.py` | Durable task states, resume capabilities, approvals, and execution claims |
| `daemon/pilot/memory/store.py` | Temporal facts, evidence, contradiction, retraction, and bounded context |
| `daemon/pilot/system/companion_speech.py` | Shared daemon speech priority and ownership coordinator |
| `daemon/pilot/intelligence/world_model.py` | Structured prediction contract and hybrid risk fusion |
| `daemon/pilot/intelligence/online_learning.py` | Verified River learning, replay, drift, and reset |
| `daemon/pilot/intelligence/strategy_evolution.py` | Inert strategy candidate lifecycle and assignments |
| `daemon/pilot/intelligence/evolution_harness.py` | Detached-worktree/Docker engineering evaluation archive |
| `daemon/pilot/agents/agent_mesh.py` | Specialist capability, resource, budget, routing-quality, delegation, and coverage contracts |
| `daemon/pilot/neural/` | Neural contracts, acquisition, calibration/decoder, intent gate, controller, provenance, recording, and sidecar bridge |
| `daemon/pilot/security/rpc_identity.py` | Separate UI/sidecar authentication and sidecar method allow-list |
| `tauri-app/src-tauri/src/commands.rs` | Native neural sidecar lifecycle and recording export commands |
| `tauri-app/ui/src/lib/stores/neural.ts` | Neural UI state, lifecycle, calibration, arming, commit, and disarm |
| `daemon/pilot/plugins/` | Capability validation and constrained native/WASM execution |
| `daemon/pilot/system/interaction.py` | Shared text/voice interaction phases and acknowledgement contract |
| `daemon/pilot/agents/autonomous.py` | Bounded adaptive observe/act/verify application loop |
| `daemon/pilot/system/applications.py` | Fail-closed cross-platform installed-application resolution and launch |
| `daemon/pilot/system/window_mgr.py` | Target-window focus and editable-text verification |
| `tauri-app/ui/src/lib/api/daemon.ts` | WebSocket client (`connect`, `call`, `onNotification`) |
| `tauri-app/ui/src/lib/stores/session.ts` | Notification handlers for the core pipeline, confirm/rollback state |
| `tauri-app/ui/src/lib/stores/multimodal.ts` | Multimodal fusion state and notification handler |
| `tauri-app/ui/src/lib/components/ConfirmDialog.svelte` | Per-action approve/deny confirmation UI |
| `tauri-app/ui/src/lib/components/RollbackDialog.svelte` | Undo confirmation UI |
| `tauri-app/ui/src/lib/components/PermissionAuditLog.svelte` | Audit log viewer + integrity verification UI |
| `tauri-app/ui/src/lib/components/GatewayPolicyEditor.svelte` | Agent Gateway source-profile floor editor |
| `tauri-app/ui/src/lib/components/GatewayAuditLog.svelte` | Agent Gateway audit log viewer + integrity verification UI |
| `schemas/action_plan.schema.json` | JSON Schema for the `ActionPlan` object |
| `schemas/responses/execution_result.json` | JSON Schema for `ExecutionResult` |
| `schemas/actions/*.json` | Per-action-type parameter schemas |
