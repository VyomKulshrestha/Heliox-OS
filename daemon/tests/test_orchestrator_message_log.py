"""The orchestrator keeps only the newest routed messages and still counts every one."""

from pilot.agents.base_agent import AgentMessage
from pilot.agents.orchestrator import MESSAGE_LOG_LIMIT, AgentOrchestrator


async def test_message_log_keeps_the_newest_thousand_and_counts_all() -> None:
    orchestrator = AgentOrchestrator(model_router=None)

    for number in range(1500):
        await orchestrator.route_message(
            AgentMessage(sender="planner", recipient="*", msg_type="event", action=f"step-{number}")
        )

    assert MESSAGE_LOG_LIMIT == 1000
    assert len(orchestrator._message_log) == 1000
    assert orchestrator._message_log[0].action == "step-500"
    assert orchestrator._message_log[-1].action == "step-1499"
    assert orchestrator.get_all_stats()["message_count"] == 1500
