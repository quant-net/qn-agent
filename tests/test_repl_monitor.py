"""Tests for AgentREPL and RemoteREPL link monitor and show rendering of inbound channels."""

import asyncio
from datetime import datetime, timedelta
import json
import readline
from unittest.mock import AsyncMock, MagicMock, patch

from quantnet_agent.hal.interpreter.link import LinkInterpreter
from quantnet_agent.hal.link_state_table import (
    LINK_CONTROL_UP,
    LINK_DOWN,
    LINK_QUANTUM_UP,
    LinkEntry,
    LinkStateTable,
)
from quantnet_agent.service.remote_repl import RemoteREPL
from quantnet_agent.service.repl import COMMANDS, AgentREPL, _make_completer


def _make_entry(
    state: str,
    neighbor_cid: str,
    channel_id: str,
    neighbor_channel_id: str,
    direction: str,
    is_quantum: bool,
    last_hello_received: datetime | None = None,
    hold_time: int = 15,
    history: list | None = None,
) -> LinkEntry:
    """Create a LinkEntry for REPL monitor tests."""
    return LinkEntry(
        state=state,
        last_hello_sent=datetime.utcnow() if direction == "out" else None,
        last_hello_received=last_hello_received,
        hold_time=hold_time,
        neighbor_cid=neighbor_cid,
        channel_id=channel_id,
        neighbor_channel_id=neighbor_channel_id,
        switch_in_path=False,
        switch_cid=None,
        is_quantum=is_quantum,
        direction=direction,
        history=history or [],
    )


def _build_lbnl_q_table(now: datetime) -> LinkStateTable:
    """Build the 4-channel LBNL-Q link table matching live LBNL-Q <-> LBNL-SWITCH."""
    table = LinkStateTable()
    table.add(
        "LBNL-SWITCH:1",
        _make_entry(
            LINK_QUANTUM_UP, "LBNL-SWITCH", "1", "1", "out", True,
            history=[(now, LINK_QUANTUM_UP)],
        ),
    )
    table.add(
        "LBNL-SWITCH:2",
        _make_entry(
            LINK_DOWN, "LBNL-SWITCH", "2", "2", "in", False,
            last_hello_received=now - timedelta(seconds=2),
        ),
    )
    table.add(
        "LBNL-SWITCH:3",
        _make_entry(
            LINK_DOWN, "LBNL-SWITCH", "3", "3", "in", False,
            last_hello_received=now - timedelta(seconds=2),
        ),
    )
    table.add(
        "LBNL-SWITCH:4",
        _make_entry(
            LINK_CONTROL_UP, "LBNL-SWITCH", "4", "4", "out", False,
            history=[(now, LINK_CONTROL_UP)],
        ),
    )
    return table


def _build_lbnl_switch_table(now: datetime) -> LinkStateTable:
    """Build the LBNL-SWITCH link table entries facing LBNL-Q."""
    table = LinkStateTable()
    table.add(
        "LBNL-Q:1",
        _make_entry(
            LINK_DOWN, "LBNL-Q", "1", "1", "in", True,
            last_hello_received=now - timedelta(seconds=1),
        ),
    )
    table.add(
        "LBNL-Q:2",
        _make_entry(
            LINK_CONTROL_UP, "LBNL-Q", "2", "2", "out", False,
            history=[(now, LINK_CONTROL_UP)],
        ),
    )
    table.add(
        "LBNL-Q:3",
        _make_entry(
            LINK_CONTROL_UP, "LBNL-Q", "3", "3", "out", False,
            history=[(now, LINK_CONTROL_UP)],
        ),
    )
    table.add(
        "LBNL-Q:4",
        _make_entry(
            LINK_DOWN, "LBNL-Q", "4", "4", "in", False,
            last_hello_received=now - timedelta(seconds=1),
        ),
    )
    return table


def _make_mock_stdscr(rows: int = 30, cols: int = 120):
    """Create a mock curses window capturing addstr calls and quitting on frame 2."""
    stdscr = MagicMock()
    stdscr.getmaxyx.return_value = (rows, cols)
    stdscr.getch.side_effect = [-1, ord("q")]
    return stdscr


def _run_monitor_frame(repl: AgentREPL, stdscr) -> list[tuple[int, int, str, int]]:
    """Run one frame of AgentREPL._monitor_dashboard and return captured addstr calls."""
    captured: list[tuple[int, int, str, int]] = []

    def record_addstr(y, x, text, attr=0):
        captured.append((y, x, text, attr))

    stdscr.addstr.side_effect = record_addstr

    with (
        patch("quantnet_agent.service.repl.curses.curs_set"),
        patch("quantnet_agent.service.repl.curses.start_color"),
        patch("quantnet_agent.service.repl.curses.init_pair"),
        patch("quantnet_agent.service.repl.curses.color_pair", side_effect=lambda idx: idx * 100),
        patch("quantnet_agent.service.repl.time.sleep"),
    ):
        repl._monitor_dashboard(stdscr, initial_mode="link")

    return captured


def test_monitor_link_lbnl_q_and_switch_inbound_not_down():
    """Inbound LBNL-Q ch2/ch3 and LBNL-SWITCH ch1/ch4 render '—', '←', age, and green color."""
    now = datetime.utcnow()

    for node_id, table, out_expectations, in_keys in [
        (
            "LBNL-Q",
            _build_lbnl_q_table(now),
            {
                "LBNL-SWITCH:1": ("QUANTUM_UP", "ch1→ch1"),
                "LBNL-SWITCH:4": ("CONTROL_UP", "ch4→ch4"),
            },
            ("LBNL-SWITCH:2", "LBNL-SWITCH:3"),
        ),
        (
            "LBNL-SWITCH",
            _build_lbnl_switch_table(now),
            {
                "LBNL-Q:2": ("CONTROL_UP", "ch2→ch2"),
                "LBNL-Q:3": ("CONTROL_UP", "ch3→ch3"),
            },
            ("LBNL-Q:1", "LBNL-Q:4"),
        ),
    ]:
        link_mgr = MagicMock()
        repl = AgentREPL(node_id, link_mgr, table)
        stdscr = _make_mock_stdscr()
        calls = _run_monitor_frame(repl, stdscr)

        header_rows = [text for y, _, text, _ in calls if y == 2]
        assert header_rows
        for col in ("Link", "State", "Type", "Direction", "Last RX"):
            assert col in header_rows[0]

        for link_id, (exp_state, exp_dir) in out_expectations.items():
            matched = [(text, attr) for _, _, text, attr in calls if text.startswith(link_id)]
            assert len(matched) == 1, f"Expected single row for {link_id}, got {matched}"
            text, _ = matched[0]
            assert exp_state in text
            assert exp_dir in text
            assert "DOWN" not in text

        for link_id in in_keys:
            matched = [(text, attr) for _, _, text, attr in calls if text.startswith(link_id)]
            assert len(matched) == 1, f"Expected single row for {link_id}, got {matched}"
            text, attr = matched[0]
            assert "—" in text
            assert "←" in text
            assert "s ago" in text
            assert "DOWN" not in text
            assert attr == 100  # color_pair(1): fresh inbound RX <= hold_time


def test_monitor_link_inbound_freshness_colors():
    """Inbound rows use cyan when last_hello_received is None and red when expired, never DOWN."""
    now = datetime.utcnow()
    table = LinkStateTable()
    table.add(
        "LBNL-SWITCH:2",
        _make_entry(LINK_DOWN, "LBNL-SWITCH", "2", "2", "in", False, last_hello_received=None, hold_time=15),
    )
    table.add(
        "LBNL-SWITCH:3",
        _make_entry(
            LINK_DOWN, "LBNL-SWITCH", "3", "3", "in", False,
            last_hello_received=now - timedelta(seconds=30),
            hold_time=15,
        ),
    )

    repl = AgentREPL("LBNL-Q", MagicMock(), table)
    stdscr = _make_mock_stdscr()
    calls = _run_monitor_frame(repl, stdscr)

    never_rows = [(text, attr) for _, _, text, attr in calls if text.startswith("LBNL-SWITCH:2")]
    stale_rows = [(text, attr) for _, _, text, attr in calls if text.startswith("LBNL-SWITCH:3")]
    assert len(never_rows) == 1
    assert len(stale_rows) == 1

    never_text, never_attr = never_rows[0]
    assert "—" in never_text
    assert "never" in never_text
    assert "DOWN" not in never_text
    assert never_attr == 400  # color_pair(4): cyan

    stale_text, stale_attr = stale_rows[0]
    assert "—" in stale_text
    assert "s ago" in stale_text
    assert "DOWN" not in stale_text
    assert stale_attr == 300  # color_pair(3): red


def test_monitor_link_dispatch_and_tab_completion():
    """'monitor link' dispatches to mode='link' and tab-completion includes both 'link' and 'probe'."""
    assert "monitor link" in COMMANDS
    table = LinkStateTable()
    repl = AgentREPL("LBNL-Q", MagicMock(), table)

    with patch.object(repl, "_cmd_link_monitor") as mock_mon:
        repl._dispatch("monitor")
        mock_mon.assert_called_with(mode="link")
        repl._dispatch("monitor link")
        mock_mon.assert_called_with(mode="link")
        repl._dispatch("monitor probe")
        mock_mon.assert_called_with(mode="probe")

    completer = _make_completer(table)
    with patch.object(readline, "get_line_buffer", return_value="monitor "):
        matches = [completer("", i) for i in range(5)]
    candidates = [m for m in matches if m is not None]
    assert "link" in candidates
    assert "probe" in candidates


def test_remote_repl_end_to_end_inbound_display(capsys):
    """LinkInterpreter serialization through RemoteREPL show/detail/monitor never renders inbound DOWN."""
    now = datetime.utcnow()
    table = _build_lbnl_q_table(now)

    hal = MagicMock()
    hal._config.node_type = "QNode"
    hal._config.cid = "LBNL-Q"
    hal.link_state_table = table
    hal.link_mgr = MagicMock()
    interp = LinkInterpreter(hal)

    def make_ctrl_msg(action: str, target: str | None = None):
        msg = MagicMock()
        msg.payload.action = action
        msg.payload.target = target
        msg.payload.param = None
        msg.payload.value = None
        return msg

    show_payload = asyncio.run(interp.handle_control(make_ctrl_msg("show"))).as_dict()
    detail_in_payload = asyncio.run(
        interp.handle_control(make_ctrl_msg("show_detail", target="LBNL-SWITCH:2"))
    ).as_dict()
    detail_out_payload = asyncio.run(
        interp.handle_control(make_ctrl_msg("show_detail", target="LBNL-SWITCH:1"))
    ).as_dict()

    remote = RemoteREPL("LBNL-Q", "localhost", 1883)

    async def fake_call_control(action, target=None, param=None, value=None):
        if action == "show":
            return json.loads(json.dumps(show_payload))
        if action == "show_detail" and target == "LBNL-SWITCH:2":
            return json.loads(json.dumps(detail_in_payload))
        if action == "show_detail" and target == "LBNL-SWITCH:1":
            return json.loads(json.dumps(detail_out_payload))
        return {"status": "error", "data": {"message": f"unexpected {action} {target}"}}

    remote._call_control = AsyncMock(side_effect=fake_call_control)

    # 1. Verify 'show link' output
    asyncio.run(remote._cmd_show())
    show_out = capsys.readouterr().out
    assert "State" in show_out and "Direction" in show_out and "Last RX" in show_out
    lines_by_key = {
        line.split()[0]: line
        for line in show_out.splitlines()
        if line.strip().startswith("LBNL-SWITCH:")
    }
    assert "QUANTUM_UP" in lines_by_key["LBNL-SWITCH:1"]
    assert "ch1→ch1" in lines_by_key["LBNL-SWITCH:1"]
    assert "CONTROL_UP" in lines_by_key["LBNL-SWITCH:4"]
    assert "ch4→ch4" in lines_by_key["LBNL-SWITCH:4"]
    for in_key in ("LBNL-SWITCH:2", "LBNL-SWITCH:3"):
        assert "—" in lines_by_key[in_key]
        assert "←" in lines_by_key[in_key]
        assert "DOWN" not in lines_by_key[in_key]

    # 2. Verify 'show link <target>' output for inbound vs outbound
    asyncio.run(remote._cmd_show_detail("LBNL-SWITCH:2"))
    detail_in_out = capsys.readouterr().out
    assert "Direction:           ch 2 (RX) ← ch 2 (TX)" in detail_in_out
    assert "State:" not in detail_in_out
    assert "DOWN" not in detail_in_out

    asyncio.run(remote._cmd_show_detail("LBNL-SWITCH:1"))
    detail_out_text = capsys.readouterr().out
    assert "State:               QUANTUM_UP" in detail_out_text
    assert "Direction:           ch 1 (TX) → ch 1 (RX)" in detail_out_text

    # 3. Verify RemoteREPL._monitor_loop curses output
    stdscr = _make_mock_stdscr()
    captured: list[tuple[int, int, str, int]] = []
    stdscr.addstr.side_effect = lambda y, x, text, attr=0: captured.append((y, x, text, attr))

    async def fake_sleep(_):
        return None

    with (
        patch("quantnet_agent.service.remote_repl.curses.curs_set"),
        patch("quantnet_agent.service.remote_repl.curses.start_color"),
        patch("quantnet_agent.service.remote_repl.curses.init_pair"),
        patch("quantnet_agent.service.remote_repl.curses.color_pair", side_effect=lambda idx: idx * 100),
        patch("quantnet_agent.service.remote_repl.asyncio.sleep", side_effect=fake_sleep),
    ):
        asyncio.run(remote._monitor_loop(stdscr))

    for in_key in ("LBNL-SWITCH:2", "LBNL-SWITCH:3"):
        matched = [(text, attr) for _, _, text, attr in captured if text.startswith(in_key)]
        assert len(matched) == 1
        text, attr = matched[0]
        assert "—" in text
        assert "←" in text
        assert "DOWN" not in text
        assert attr == 100
