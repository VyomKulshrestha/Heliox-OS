# Extending Heliox

How to add each kind of extension without reading the daemon's source. For each: what exists today, where the file
goes, a minimal example, and what still needs a code change.

Heliox keeps its files in two folders in your home folder, on Windows, macOS and Linux alike (`pilot/config.py`):

- the **config folder**, `~/.config/heliox-os` (`%USERPROFILE%\.config\heliox-os` on Windows; `$XDG_CONFIG_HOME/heliox-os` when that is set);
- the **data folder**, `~/.local/share/heliox-os` (`$XDG_DATA_HOME/heliox-os` when that is set).

Actions cannot write Heliox's own config folder, so a plan cannot install an extension for you.

| Extension | Runs code? | Where it goes | Review before it runs | Needs a code change? |
| --- | --- | --- | --- | --- |
| [Catch pack](#catch-pack-what-heliox-live-notices) | No, data only | `live_catches/` in the data folder | A precision gate, automatically | No |
| [Skill](#skill) | Yes, inside the daemon | `skills/` in the config folder | You approve its code on a card | No |
| [Plugin](#plugin) | Yes, in a capability broker | Made in the app, or `plugins/` in this repository | Signature; a pull request for the marketplace | No |
| [Trigger or schedule](#trigger-routine-or-schedule) | Runs steps you approved | Asked for in words | An approval card when it is made | New kinds of trigger: yes |
| [MCP server](#mcp-server) | Yes, as its own process | `mcp_servers.json` in the config folder | Every tool not marked read-only asks | No |
| [Voice](#voice) | | | | Yes |
| [Face](#face) | No, images and JSON | `tauri-app/ui/public/faces/` in a source checkout | Code review of the pull request | An app build (no code) |
| [Model provider](#model-provider) | | | | A provider outside the list: yes |

## Catch pack (what Heliox Live notices)

The strongest extension point: a JSON file of rules, each a regular expression with a message, that Live uses while
you type. Nothing in a pack can run. Full reference: [LIVE_CATCHES.md](LIVE_CATCHES.md).

**Where:** `live_catches/` in the data folder. Heliox picks a new or changed file up within 30 seconds.

**Example** (`live_catches/my-idioms.json`):

```json
{
  "name": "my-idioms",
  "title": "Words I keep getting wrong",
  "author": "you",
  "license": "MIT",
  "rules": [
    {
      "id": "irregardless",
      "where": ["prose"],
      "pattern": "\\birregardless\\b",
      "flags": "i",
      "title": "\"regardless\"",
      "message": "\"Irregardless\" reads as a mistake to many people; \"regardless\" says the same.",
      "fix": "regardless",
      "urgency": "low",
      "positives": ["Irregardless of the cost, we ship.", "We go ahead irregardless.", "It works irregardless of the setting."],
      "decoys": ["Regardless of the cost, we ship.", "We go ahead regardless.", "Irregular verbs are hard to learn."]
    }
  ]
}
```

**Check it before you share it** (from a source checkout):

```bash
cd daemon
python -m pilot.live.catches check my-idioms.json
```

A rule is used only if it catches all its positives, none of its decoys, and none of about 3,000 ordinary lines of
text, code and commands, in under 200 ms. A rule that fails is held back with the reason; the rest of the pack loads.
Settings → Live companion → "Catches from catch packs" turns every pack off.

**To ship a pack with Heliox:** add it to `daemon/pilot/live/catches/` in a pull request.

## Skill

A skill is a Python class the planner can call by its id (the `skill_run` action). It runs inside the daemon, with
the daemon's access to your files, keys and the network, so its code is shown to you before it first runs.

**Where:** a `.py` file in `skills/` in the config folder (files starting with `_` are skipped). Restart Heliox
after adding or changing one.

**Example** (`skills/word_count.py`), the same shape as the shipped `daemon/pilot/skills/bundled/example_echo.py`:

```python
from typing import Any

from pilot.skills.base import Skill, SkillContext


class WordCountSkill(Skill):
    @property
    def skill_id(self) -> str:
        return "you.word_count"

    @property
    def name(self) -> str:
        return "Word count"

    @property
    def description(self) -> str:
        return "Counts the words in parameters['text'] (string) and returns the number."

    async def run(self, params: dict[str, Any], ctx: SkillContext) -> str:
        return str(len(str(params.get("text", "")).split()))
```

**What happens** (`pilot/skills/approval.py`): a skill file you have not approved is not imported. A step that runs
it asks every time, and its card shows the code (or, for a changed file, what changed). Running it records the
approval by the file's SHA-256, so the same file then loads at start; any later change asks again. Background jobs
do not run skills.

**Not yet:** there is no way to share skills through the marketplace; share the file, and the person who receives it
sees its code before it runs.

## Plugin

A plugin is a folder with `manifest.json` and `plugin.py` (or a WebAssembly module) whose tools Heliox can call. Its
manifest declares every capability it uses: files, network domains, processes, credentials, clipboard, camera and
microphone, what it keeps, and whether it is destructive. Undeclared use is refused. Full contract:
[PLUGIN_MARKETPLACE.md](PLUGIN_MARKETPLACE.md).

**On your own computer:** in the app, Plugin Marketplace → **Create Local Plugin**. The app writes the plugin into
`plugins/` in the config folder and signs it. A folder copied there by hand without a valid Ed25519 signature is
refused (`pilot/plugins/__init__.py`).

**For everyone:** a pull request adding `plugins/<name>/` and its entry in `plugins/registry.json`, with the hashes
written by `python scripts/validate_marketplace.py --write`. The smallest working example is
[`plugins/weather`](../plugins/weather): two tools, one network domain, no credentials. Python plugins export:

```python
def handle_tool(tool_name: str, params: dict) -> dict:
    ...
```

A maintainer reviews and merges; merging publishes it, with no app release needed. Python marketplace plugins may
import only the standard library.

## Trigger, routine or schedule

Triggers watch for something and then tell you or run steps. They are made by asking Heliox, never by editing a
file:

- "Tell me when Chrome closes", "tell me when my download finishes" (a notice only; nothing runs);
- "Do that every day at 9" (the last task becomes a routine that may use only the actions that task used);
- "When I say start work, open VS Code and Slack" (a voice shortcut).

Making a trigger that runs steps shows an approval card for those exact steps (at most five), and a fire runs those
and nothing else (`TriggerParams` in `pilot/actions.py`). The kinds of trigger are fixed in
`pilot/system/triggers.py` (files created, changed or deleted; processor, memory or disk above a level; battery low;
a program started or stopped; a time interval; a condition on those numbers).

**Not yet:** a new kind of trigger (a calendar event, a message from another app) needs a code change in
`pilot/system/triggers.py`.

## MCP server

Heliox can use the tools of any MCP server that runs as a local process. Full reference: [MCP.md](MCP.md).

**Where:** `mcp_servers.json` in the config folder, in the common format:

```json
{
  "mcpServers": {
    "files": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/home/you/projects"]
    }
  }
}
```

`env` passes variables to the server; the daemon's own keys are not passed unless you list them. A tool the server
marks `readOnlyHint: true` runs at once; every other tool asks, with its arguments shown, and counts as not undoable.
Restart Heliox after editing the file (or send the daemon's `mcp_client_refresh` request).

Heliox is also an MCP server for other hosts (`heliox-mcp`, or `uvx pilot-daemon mcp` from the published package); every
task it is given waits for your approval in the window ([MCP.md](MCP.md)).

## Voice

**Today:** two local voices, Kokoro and Pocket TTS, plus the system voice. Which one a computer gets, and every
voice's size, licence and source, come from one table, `daemon/pilot/system/speech_models.json`, inside the daemon
package. A Pocket voice can be chosen only if its terms in that table allow any use.

**Not yet without a code change:** a new voice engine needs a daemon change (the engines are wired in
`pilot/system/voice.py` and `pilot/system/local_tts_worker.py`), and a new voice for an existing engine needs a line in `speech_models.json`, which ships
with the daemon. Either goes in as a pull request.

## Face

A face is a folder of images and a `manifest.json` that the window animates while Heliox speaks. Full reference,
including the mouth shapes and how to make a realistic pack: [FACE_PACKS.md](FACE_PACKS.md).

**Where:** `tauri-app/ui/public/faces/<your-pack>/`, plus its name in `tauri-app/ui/public/faces/packs.json`, in a
source checkout. No code changes; a face that names a voice also adds one line to the daemon's table of pack voices
(FACE_PACKS.md, "The face's voice").

**Not yet:** faces are part of the app bundle, so a new face needs the app built from source (or a pull request and
a release). An installed app cannot load a face from a folder of yours.

## Model provider

**Today** (`pilot/models/cloud.py`, `PROVIDER_ENDPOINTS`; `pilot/config.py`):

- cloud, with your own key in the system's credential store: OpenAI, Gemini, Claude, OpenRouter (which reaches many
  hosted models with one key) and Meta;
- an existing Codex or Claude subscription, through the provider's own command-line tool;
- local: Ollama at `ollama_base_url` (any Ollama server you can reach, `http://127.0.0.1:11434` by default), or the
  built-in llama.cpp runner for GGUF models.

**Not yet without a code change:** any other endpoint, including other OpenAI-compatible servers (LM Studio, vLLM, a
company gateway), needs an entry in `PROVIDER_ENDPOINTS` and in the config's provider list.

## Before you open a pull request

[CONTRIBUTING.md](../CONTRIBUTING.md) has the ten-minute path to a passing test run. Data-only extensions (catch
packs, faces) are the quickest to review; code extensions (skills, plugins) get read line by line.
