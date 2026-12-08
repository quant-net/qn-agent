"""Unit tests for Register heartbeat resilience and startup ordering in QuantnetAgent."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

from quantnet_agent.service.agent import QuantnetAgent
from quantnet_agent.service.register import Register


def test_heartbeat_survives_transient_publish_error():
    """Register._heartbeat must survive transient publish errors and keep seq=1 until published."""
    published = []
    attempts = 0

    async def fake_publish(topic, payload):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise AttributeError("'NoneType' object has no attribute 'publish'")
        published.append((topic, payload))

    msgclient = MagicMock()
    msgclient.publish = AsyncMock(side_effect=fake_publish)

    reg = Register("UCB-Q", "dummy.json", "localhost", 1883, msgclient)
    reg.started = True

    sleep_count = 0

    async def fake_sleep(_interval):
        nonlocal sleep_count
        sleep_count += 1
        if sleep_count >= 2:
            reg.started = False

    with patch("quantnet_agent.service.register.asyncio.sleep", side_effect=fake_sleep):
        asyncio.run(reg._heartbeat())

    assert attempts == 2
    assert len(published) == 1
    topic, payload = published[0]
    assert topic == "monitor"
    assert payload["rid"] == "UCB-Q"
    assert payload["eventType"] == "agentHeartbeat"
    assert payload["value"] == 1


def test_startup_starts_scheduler_and_node_before_register(tmp_path):
    """QuantnetAgent.startup awaits scheduler and node start before starting Register."""
    node_file = tmp_path / "node.json"
    node_file.write_text(json.dumps({"systemSettings": {"type": "QNode", "ID": "UCB-Q"}}))

    config = MagicMock()
    config.schema_path = None
    config.node_file = str(node_file)
    config.cid = "UCB-Q"
    config.mq_broker_host = "localhost"
    config.mq_broker_port = 1883
    config.link_hello_interval = 5
    config.link_hold_time = 15
    config.no_repl = True
    config.threads = 2

    events = []

    fake_node = MagicMock()
    fake_node.hal = MagicMock()
    fake_node.status = MagicMock()
    fake_node._msgclient = MagicMock()

    async def node_start():
        events.append("node.start")

    fake_node.start = AsyncMock(side_effect=node_start)

    fake_scheduler = MagicMock()

    async def sched_start():
        events.append("scheduler.start")

    fake_scheduler.start = AsyncMock(side_effect=sched_start)

    async def _run():
        with (
            patch("quantnet_agent.service.agent.MsgClient"),
            patch("quantnet_agent.service.agent.AgentScheduler", return_value=fake_scheduler),
            patch.object(QuantnetAgent, "get_node", return_value=fake_node),
            patch("quantnet_agent.service.agent.Schema", return_value=""),
            patch("quantnet_agent.service.agent.LinkAdjacencyManager") as mock_link_cls,
            patch("quantnet_agent.service.agent.Register") as mock_reg_cls,
        ):
            mock_link_mgr = MagicMock()

            async def link_start():
                events.append("link_mgr.start")

            mock_link_mgr.start = AsyncMock(side_effect=link_start)
            mock_link_cls.return_value = mock_link_mgr

            mock_reg = MagicMock()
            mock_reg.registered = True

            async def reg_start():
                events.append("register.start")

            mock_reg.start = AsyncMock(side_effect=reg_start)
            mock_reg_cls.return_value = mock_reg

            agent = QuantnetAgent(config)
            await agent.startup()
            await asyncio.sleep(0)

        assert events.index("scheduler.start") < events.index("register.start")
        assert events.index("node.start") < events.index("register.start")
        assert events.index("scheduler.start") < events.index("link_mgr.start")
        assert events.index("node.start") < events.index("link_mgr.start")

    asyncio.run(_run())
