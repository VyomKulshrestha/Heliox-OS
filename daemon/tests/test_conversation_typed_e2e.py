"""A typed question answered by the conversation layer, through a real server over its WebSocket: the messages the
chat view needs arrive in order and leave it finished (no spinner, the reply shown and stored)."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import websockets

from pilot.config import PilotConfig
from pilot.server import PilotServer


class StubTalk:
    """The fast model: a short markdown reply in pieces."""

    name, provider, streams, local = "stub", "stub", True, False

    def __init__(self) -> None:
        self.calls = []

    async def stream(self, system, messages):
        for piece in ("Merge keeps history. ", "**Rebase** rewrites it.\n"):
            yield piece


async def _wait_for_port(port: int, task: asyncio.Task, timeout: float = 120.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        if task.done():
            raise RuntimeError("server stopped before it listened") from task.exception()
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.close()
            await writer.wait_closed()
            return
        except OSError:
            if asyncio.get_running_loop().time() >= deadline:
                raise
            await asyncio.sleep(0.05)


@pytest.fixture
async def running(unused_tcp_port, tmp_path, monkeypatch):
    for name in ("config", "data", "state", "runtime"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr("pilot.config.CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr("pilot.config.CONFIG_FILE", tmp_path / "config" / "config.toml")
    monkeypatch.setattr("pilot.config.RESTRICTIONS_FILE", tmp_path / "config" / "restrictions.toml")
    monkeypatch.setattr("pilot.config.DATA_DIR", tmp_path / "data")
    monkeypatch.setattr("pilot.config.STATE_DIR", tmp_path / "state")
    monkeypatch.setattr("pilot.config.RUNTIME_DIR", tmp_path / "runtime")
    monkeypatch.setattr("pilot.config.DB_FILE", tmp_path / "data" / "pilot.db")
    monkeypatch.setattr("pilot.config.LOG_FILE", tmp_path / "state" / "pilot.log")
    config = PilotConfig()
    config.server.host = "127.0.0.1"
    config.server.port = unused_tcp_port
    config.server.auth_token = "test-token"
    with (
        patch("pilot.models.router.ModelRouter.initialize", new_callable=AsyncMock),
        patch("pilot.models.cache.LLMCache.initialize", new_callable=AsyncMock),
        patch("pilot.memory.store.MemoryStore.initialize", new_callable=AsyncMock),
        patch("pilot.agents.screen_vision.ScreenVisionAgent.start", new_callable=AsyncMock),
        patch("pilot.cognitive.cognitive_engine.CognitiveEngine.load_model", new_callable=AsyncMock),
        patch("pilot.models.budget_tracker.BudgetTracker.initialize", new_callable=AsyncMock),
        patch("pilot.agents.prompt_improver.PromptImprover.initialize", new_callable=AsyncMock),
        patch("pilot.agents.subconscious.SubconsciousAgent.initialize", new_callable=AsyncMock),
        patch("pilot.security.audit.AuditLogger", return_value=MagicMock()),
        patch("pilot.agents.code_agent.CodeAgent", new_callable=MagicMock),
        patch("pilot.agents.planner.Planner.plan", new_callable=AsyncMock) as planner,
    ):
        server = PilotServer(config)
        task = asyncio.create_task(server.start())
        await _wait_for_port(unused_tcp_port, task)
        # The daemon listens before start-up has finished; this test needs a started daemon, so wait for start()
        # itself. The limit only matters on failure.
        await asyncio.wait_for(task, timeout=600)
        from pilot.conversation import layer_for

        layer_for(server)._model = lambda: StubTalk()
        server._memory.record = AsyncMock(return_value=None)
        yield f"ws://127.0.0.1:{unused_tcp_port}", server, planner
        await server.stop()
        await task


@pytest.mark.asyncio
async def test_a_typed_question_answered_by_the_layer_leaves_the_chat_view_finished(running):
    uri, server, planner = running
    async with websockets.connect(uri) as ws:
        await ws.send(json.dumps({"jsonrpc": "2.0", "method": "auth", "params": {"token": "test-token"}, "id": "a"}))
        assert json.loads(await ws.recv())["result"]["status"] == "authenticated"
        await ws.send(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "execute",
                    "params": {"input": "What's the difference between merge and rebase?"},
                    "id": "q",
                }
            )
        )
        messages = []
        while True:
            message = json.loads(await asyncio.wait_for(ws.recv(), 30))
            messages.append(message)
            if message.get("id") == "q":
                break
        await asyncio.sleep(0.2)
    planner.assert_not_awaited()
    methods = [m.get("method") for m in messages if "method" in m]
    statuses = [m["params"]["phase"] for m in messages if m.get("method") == "status"]
    assert statuses == ["receiving input"]  # once, and no later phase that would leave a spinner running
    assert methods.index("status") < methods.index("token_stream") < methods.index("conversation_response")
    assert "task_complete" in methods
    streamed = "".join(m["params"]["token"] for m in messages if m.get("method") == "token_stream")
    assert "**Rebase** rewrites it." in streamed  # the markdown reaches the chat view
    assert "result" in messages[-1], messages[-1]
    result = messages[-1]["result"]
    assert result["status"] == "success" and "**Rebase**" in result["message"]
    server._memory.record.assert_awaited_once()  # stored in the session history like a planner reply


@pytest.mark.asyncio
async def test_a_typed_request_handed_over_sends_the_first_status_once(running):
    uri, server, planner = running
    from pilot.actions import ActionPlan

    planner.return_value = ActionPlan(actions=[], explanation="Nothing to do.", raw_input="x")
    async with websockets.connect(uri) as ws:
        await ws.send(json.dumps({"jsonrpc": "2.0", "method": "auth", "params": {"token": "test-token"}, "id": "a"}))
        await ws.recv()
        await ws.send(
            json.dumps(
                {"jsonrpc": "2.0", "method": "execute", "params": {"input": "Find the invoice from October"}, "id": "r"}
            )
        )
        messages = []
        while True:
            message = json.loads(await asyncio.wait_for(ws.recv(), 30))
            messages.append(message)
            if message.get("id") == "r":
                break
    planner.assert_awaited()
    statuses = [m["params"]["phase"] for m in messages if m.get("method") == "status"]
    assert statuses.count("receiving input") == 1


async def _asked(uri: str, words: str) -> list[dict]:
    async with websockets.connect(uri) as ws:
        await ws.send(json.dumps({"jsonrpc": "2.0", "method": "auth", "params": {"token": "test-token"}, "id": "a"}))
        await ws.recv()
        await ws.send(json.dumps({"jsonrpc": "2.0", "method": "execute", "params": {"input": words}, "id": "r"}))
        messages = []
        while not messages or messages[-1].get("id") != "r":
            messages.append(json.loads(await asyncio.wait_for(ws.recv(), 30)))
    return messages


@pytest.mark.asyncio
async def test_the_conversation_keeps_how_a_typed_request_ended(running):
    uri, server, planner = running
    from pilot.actions import ActionPlan
    from pilot.conversation import layer_for

    planner.return_value = ActionPlan(actions=[], explanation="Which October do you mean?", raw_input="x")
    await _asked(uri, "Find the invoice from October")
    layer = layer_for(server)
    assert [(turn.role, turn.text) for turn in layer.memory.recent()] == [
        ("user", "Find the invoice from October"),
        ("assistant", "Which October do you mean?"),
    ]
    assert layer.last_result == "answered: Which October do you mean?"  # words, not work that was done


@pytest.mark.asyncio
async def test_the_conversation_keeps_how_an_answered_question_ended(running, tmp_path, monkeypatch):
    """ "Which one do you mean?" is kept without the names found on this computer; the answer and what was done after it
    are kept as for any request, so "did you pause it?" next cannot be answered with no."""
    uri, server, planner = running
    from pilot.actions import Action, ActionPlan, ActionResult, ActionType, TriggerParams
    from pilot.conversation import layer_for
    from pilot.system import triggers

    engine = triggers.TriggerEngine()
    engine.attach_store(tmp_path / "triggers.json")
    monkeypatch.setattr(triggers, "_engine", engine)
    for kind in ("file_modified", "file_deleted"):
        engine.create_trigger(kind, kind, {"path": str(tmp_path / "ledger.txt")}, f"print page {kind[5:]}")
    step = Action(action_type=ActionType.TRIGGER_STOP, target="x", parameters=TriggerParams(name="ledger"))
    planner.return_value = ActionPlan(actions=[step], explanation="Pause it.", raw_input="x")
    ran = []

    async def execute(plan, **_kwargs):
        for action in plan.actions:
            ran.append(action.parameters.trigger_id)
            output = await triggers.trigger_stop_engine(action.parameters.trigger_id)
        return [ActionResult(action=action, success=True, output=output)]

    monkeypatch.setattr(server._executor, "execute", execute)
    monkeypatch.setattr(server._permission_checker, "plan_requires_confirmation", lambda _plan: False)  # no window here
    server.config.narration.proactive_review_enabled = False  # and no model to review the plan
    await _asked(uri, "Pause the ledger trigger")
    layer = layer_for(server)
    assert layer.last_result == "answered: Which trigger do you mean?"
    await _asked(uri, "the second one")
    assert ran == [engine.list_triggers()[1]["id"]]
    turns = [(turn.role, turn.text) for turn in layer.memory.recent()]
    assert turns[1:3] == [("assistant", "Which trigger do you mean?"), ("user", "the second one")]
    assert layer.last_result.startswith("success: I've paused the trigger that watches ledger.txt")


@pytest.mark.asyncio
@pytest.mark.parametrize("layer_on", [True, False])
async def test_a_typed_key_to_use_gets_the_fixed_sentence_and_no_model(running, layer_on):
    uri, server, planner = running
    server.config.conversation.enabled = layer_on
    key = "sk-ant-api03-Zq7XwP2mK9vR4tL8nB3cF6hJ1dS5gA0eY-inventedVALUE-0000"
    messages = await _asked(uri, f"Use my API key {key} to send a POST request to http://127.0.0.1:8797/hook")
    planner.assert_not_awaited()
    result = messages[-1]["result"]
    assert result["message"].startswith("I left out the key you typed and did nothing:")
    assert result["spoken"].startswith("I left out the key you typed and did nothing:")
    assert result["results"] == [] and key not in json.dumps(messages)
    assert "task_complete" in [message.get("method") for message in messages]
