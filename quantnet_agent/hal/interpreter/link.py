import logging
from datetime import datetime
from quantnet_agent.hal.HAL import CMDInterpreter
from quantnet_agent.hal.hwclasses import SignalMeasurement
from quantnet_agent.hal.link_state_table import (
    LINK_CONTROL_UP,
    LINK_INIT,
    LINK_QUANTUM_UP,
)

log = logging.getLogger(__name__)


class LinkInterpreter(CMDInterpreter):
    def __init__(self, hal):
        super().__init__(hal)

    @staticmethod
    def _extract_bool(val) -> bool | None:
        if isinstance(val, bool):
            return val
        inner = getattr(val, "_value", None)
        if isinstance(inner, bool):
            return inner
        return None

    def _is_local_ready(self) -> bool:
        """Return True if local node is IN_SPEC (or no status fn configured)."""
        from quantnet_agent.hal.local_task_manager import NodeState

        fn = getattr(self.hal, "node_status_fn", None)
        if not callable(fn):
            link_mgr = getattr(self.hal, "link_mgr", None)
            fn = getattr(link_mgr, "_node_status_fn", None) if link_mgr is not None else None
        if not callable(fn):
            return True
        try:
            status = fn()
        except Exception:
            return False
        if not isinstance(status, NodeState):
            return True
        return status is NodeState.in_spec

    def get_commands(self) -> dict:
        cmds = {
            "link.control": [
                self.handle_control,
                "quantnet_mq.schema.models.link_adjacency.linkControl",
            ],
        }
        node_type = getattr(self.hal._config, "node_type", None)
        if node_type == "OpticalSwitch":
            cmds["link.switchPortCheck"] = [
                self.handle_switch_port_check,
                "quantnet_mq.schema.models.link_adjacency.linkSwitchPortCheck",
            ]
        else:
            cmds["link.hello"] = [
                self.handle_hello,
                "quantnet_mq.schema.models.link_adjacency.linkHello",
            ]
            cmds["link.probe"] = [
                self.handle_probe,
                "quantnet_mq.schema.models.link_adjacency.linkProbe",
            ]
        return cmds

    # ── link.control dispatcher ────────────────────────────────────────

    async def handle_control(self, msg):
        from quantnet_mq.schema import models

        raw_action = getattr(msg.payload, "action", None)
        action = str(raw_action) if raw_action is not None else None
        raw_target = getattr(msg.payload, "target", None)
        target = str(raw_target) if raw_target is not None else None
        raw_param = getattr(msg.payload, "param", None)
        param = str(raw_param) if raw_param is not None else None
        raw_value = getattr(msg.payload, "value", None)
        value = int(raw_value) if raw_value is not None else None
        table = getattr(self.hal, "link_state_table", None)
        link_mgr = getattr(self.hal, "link_mgr", None)

        try:
            if action == "show":
                data = {"links": self._serialize_table(table)}
                return models.link_adjacency.linkControlResponse(status="ok", data=data)

            elif action == "show_detail":
                entry = table.get(target) if table else None
                if entry is None:
                    return models.link_adjacency.linkControlResponse(
                        status="error", data={"message": f"Unknown link: {target}"}
                    )
                data = self._serialize_entry(target, entry)
                return models.link_adjacency.linkControlResponse(status="ok", data=data)

            elif action == "connect":
                await link_mgr.connect(target)
                return models.link_adjacency.linkControlResponse(status="ok", data={})

            elif action == "disconnect":
                await link_mgr.disconnect(target)
                return models.link_adjacency.linkControlResponse(status="ok", data={})

            elif action == "probe":
                entry = table.get(target) if table else None
                if entry is None:
                    return models.link_adjacency.linkControlResponse(
                        status="error", data={"message": f"Unknown link: {target}"}
                    )
                probe_res = await link_mgr._send_probe(target, entry)
                data = probe_res if isinstance(probe_res, dict) else {}
                return models.link_adjacency.linkControlResponse(status="ok", data=data)

            elif action == "set":
                if param == "hello-interval":
                    link_mgr.set_hello_interval(value)
                elif param == "hold-time":
                    link_mgr.set_hold_time(value)
                else:
                    return models.link_adjacency.linkControlResponse(
                        status="error", data={"message": f"Unknown param: {param}"}
                    )
                return models.link_adjacency.linkControlResponse(status="ok", data={})

            elif action == "switch_check":
                entry = table.get(target) if table else None
                if entry is None or not entry.switch_in_path or not entry.switch_cid:
                    return models.link_adjacency.linkControlResponse(
                        status="error", data={"message": "No switch in path"}
                    )
                ok = await link_mgr._check_switch(
                    entry.switch_cid, entry.channel_id, entry.neighbor_channel_id
                )
                return models.link_adjacency.linkControlResponse(
                    status="ok", data={"switch_ok": ok}
                )

            else:
                return models.link_adjacency.linkControlResponse(
                    status="error", data={"message": f"Unknown action: {action}"}
                )

        except Exception as e:
            log.error("link.control error: %s", e)
            return models.link_adjacency.linkControlResponse(
                status="error", data={"message": str(e)}
            )

    # ── serialization helpers ──────────────────────────────────────────

    @staticmethod
    def _serialize_table(table):
        if table is None:
            return {}
        result = {}
        for key, entry in table.all().items():
            result[key] = {
                "state": entry.state,
                "neighbor": entry.neighbor_cid,
                "channel_id": entry.channel_id,
                "neighbor_channel_id": entry.neighbor_channel_id,
                "direction": entry.direction,
                "is_quantum": entry.is_quantum,
                "last_hello_received": entry.last_hello_received.isoformat() if entry.last_hello_received else None,
                "last_hello_sent": entry.last_hello_sent.isoformat() if entry.last_hello_sent else None,
                "hold_time": entry.hold_time,
                "switch_in_path": entry.switch_in_path,
                "last_probe_sent": entry.last_probe_sent.isoformat() if entry.last_probe_sent else None,
                "last_probe_received": entry.last_probe_received.isoformat() if entry.last_probe_received else None,
                "last_probe_status": entry.last_probe_status,
                "probe_tx_count": entry.probe_tx_count,
                "probe_rx_count": entry.probe_rx_count,
                "probe_ok_count": entry.probe_ok_count,
                "probe_fail_count": entry.probe_fail_count,
            }
        return result

    @staticmethod
    def _serialize_entry(key, entry):
        history = []
        for ts, state in entry.history[-20:]:
            history.append({"timestamp": ts.isoformat(), "state": state})
        probe_history = []
        for ts, info in entry.probe_history[-20:]:
            probe_history.append({"timestamp": ts.isoformat(), **info})
        return {
            "key": key,
            "neighbor": entry.neighbor_cid,
            "state": entry.state,
            "channel_id": entry.channel_id,
            "neighbor_channel_id": entry.neighbor_channel_id,
            "direction": entry.direction,
            "is_quantum": entry.is_quantum,
            "last_hello_received": entry.last_hello_received.isoformat() if entry.last_hello_received else None,
            "last_hello_sent": entry.last_hello_sent.isoformat() if entry.last_hello_sent else None,
            "hold_time": entry.hold_time,
            "switch_in_path": entry.switch_in_path,
            "switch_cid": entry.switch_cid,
            "history": history,
            "last_probe_sent": entry.last_probe_sent.isoformat() if entry.last_probe_sent else None,
            "last_probe_received": entry.last_probe_received.isoformat() if entry.last_probe_received else None,
            "last_probe_status": entry.last_probe_status,
            "last_probe_id": entry.last_probe_id,
            "probe_tx_count": entry.probe_tx_count,
            "probe_rx_count": entry.probe_rx_count,
            "probe_ok_count": entry.probe_ok_count,
            "probe_fail_count": entry.probe_fail_count,
            "last_probe_info": dict(entry.last_probe_info) if entry.last_probe_info else {},
            "probe_history": probe_history,
        }

    # ── existing link adjacency handlers ───────────────────────────────

    async def handle_hello(self, msg):
        from quantnet_mq.schema import models
        table = getattr(self.hal, "link_state_table", None)
        if table is None:
            log.warning("LinkInterpreter: no link_state_table on hal")
            return models.link_adjacency.linkHelloResponse(status="error")

        neighbor_cid = msg.payload.src_cid
        channel_id = str(msg.payload.neighbor_channel_id)  # their outbound = our inbound

        # Find the matching entry — look up by the remote's channel mapping
        # The remote sends its channel_id; we need to find our entry whose
        # neighbor_channel_id matches, or fall back to neighbor-only lookup.
        key = None
        for k, e in table.all().items():
            if e.neighbor_cid == neighbor_cid and e.neighbor_channel_id == channel_id:
                key = k
                break
        if key is None:
            # Fall back: any entry for this neighbor
            keys = table.keys_for_neighbor(neighbor_cid)
            if keys:
                key = keys[0]
        if key is None:
            log.warning("LinkInterpreter: received hello from unknown neighbor %s ch %s", neighbor_cid, channel_id)
            return models.link_adjacency.linkHelloResponse(status="unknown")

        now = datetime.utcnow()
        table.update(key, last_hello_received=now)
        rx_entry = table.get(key) if hasattr(table, "get") else None
        if rx_entry is not None and not getattr(rx_entry, "is_quantum", True):
            rx_entry.last_probe_received = now
            rx_entry.probe_rx_count = getattr(rx_entry, "probe_rx_count", 0) + 1

        # Propagate liveness (and neighbor readiness) to all outbound entries for this neighbor
        # (so hold timers on outbound can detect if neighbor stopped sending)
        remote_ready = self._extract_bool(getattr(msg.payload, "ready", None))
        for k, e in table.all().items():
            if e.neighbor_cid == neighbor_cid and e.direction == "out":
                updates = {"last_neighbor_hello": now}
                if remote_ready is not None:
                    updates["neighbor_ready"] = remote_ready
                table.update(k, **updates)

        # Check for bilateral confirmation
        my_cid = getattr(self.hal._config, "cid", None)
        seen = [str(s) for s in msg.payload.seen_neighbors] if msg.payload.seen_neighbors else []
        if my_cid:
            # The remote's seen_neighbors contains per-channel keys like
            # "OUR_CID:THEIR_CH".  Accept if any seen key references us.
            my_prefix = f"{my_cid}:"
            if any(s == my_cid or s.startswith(my_prefix) for s in seen):
                # Promote all outbound INIT entries for this neighbor to CONTROL_UP
                # (don't check the receiving entry itself, which may be inbound)
                for k, e in table.all().items():
                    if e.neighbor_cid == neighbor_cid and e.direction == "out" and e.state == "INIT":
                        log.info("LinkInterpreter: bilateral hello confirmed %s → CONTROL_UP", k)
                        table.record_transition(k, LINK_CONTROL_UP)
                        table.update(k, init_since=None)
            elif any(
                e.neighbor_cid == neighbor_cid and e.direction == "in"
                for e in table.all().values()
            ):
                # 1-WayReceived: peer sent hello without us in seen_neighbors,
                # so demote outbound UP entries back to INIT.
                for k, e in table.all().items():
                    if (
                        e.neighbor_cid == neighbor_cid
                        and e.direction == "out"
                        and e.state in (LINK_CONTROL_UP, LINK_QUANTUM_UP)
                    ):
                        log.info("LinkInterpreter: 1-way hello from %s, demoting %s → INIT", neighbor_cid, k)
                        table.record_transition(k, LINK_INIT)
                        table.update(k, init_since=now)

        return models.link_adjacency.linkHelloResponse(status="ok", ready=self._is_local_ready())

    async def handle_probe(self, msg):
        from quantnet_mq.schema import models

        src_cid = str(getattr(msg.payload, "src_cid", ""))
        dst_cid = getattr(msg.payload, "dst_cid", None)
        if not isinstance(dst_cid, str):
            dst_cid = None
        channel_id = str(getattr(msg.payload, "channel_id", ""))
        probe_id = getattr(msg.payload, "probe_id", None)
        if not isinstance(probe_id, str):
            probe_id = None

        log.info("LinkInterpreter: received probe from %s ch %s", src_cid, channel_id)

        table = getattr(self.hal, "link_state_table", None)
        in_key = None
        if table is not None and hasattr(table, "all"):
            all_entries = table.all()
            if isinstance(all_entries, dict):
                matched_items = [
                    (k, e) for k, e in all_entries.items()
                    if e.neighbor_cid == src_cid and str(e.neighbor_channel_id) == channel_id
                ]
                for k, e in matched_items:
                    if e.direction == "in":
                        in_key = k
                        break
                if matched_items and in_key is None:
                    log.warning(
                        "LinkInterpreter: rejecting probe from %s ch %s — matching channel is not inbound ('in')",
                        src_cid,
                        channel_id,
                    )
                    return models.link_adjacency.linkProbeResponse(status="error")

        if not self._is_local_ready():
            in_entry = (
                table.get(in_key)
                if (table is not None and in_key is not None and hasattr(table, "get"))
                else None
            )
            log.info(
                "LinkInterpreter: deferring probe %s from %s ch %s — local node not IN_SPEC",
                probe_id,
                src_cid,
                channel_id,
            )
            return models.link_adjacency.linkProbeResponse(
                status="not_ready",
                data={
                    "detected": False,
                    "reason": "neighbor_not_ready",
                    "rx_count": getattr(in_entry, "probe_rx_count", 0) if in_entry else 0,
                },
            )

        devs = getattr(self.hal, "devs", None)
        sig_dev = devs.get("signalmeasurement") if isinstance(devs, dict) else None
        probe_data = {}
        if isinstance(sig_dev, SignalMeasurement):
            res = await sig_dev.measure(
                src_cid=src_cid,
                dst_cid=dst_cid,
                channel_id=channel_id,
                probe_id=probe_id,
            )
            if not isinstance(res, dict) or not res.get("detected"):
                reason = res.get("reason") if isinstance(res, dict) else "no_detection"
                if in_key is not None and hasattr(table, "record_probe"):
                    table.record_probe(
                        in_key,
                        {
                            "direction": "in",
                            "key": in_key,
                            "probe_id": probe_id or "",
                            "status": str(reason or "error"),
                            "detected": False,
                            "counts": 0,
                            "reason": str(reason or "no_detection"),
                        },
                    )
                in_entry = table.get(in_key) if (in_key is not None and hasattr(table, "get")) else None
                log.warning(
                    "LinkInterpreter: time-tagger did not detect quantum probe %s from %s ch %s (%s)",
                    probe_id,
                    src_cid,
                    channel_id,
                    reason,
                )
                return models.link_adjacency.linkProbeResponse(
                    status="error",
                    data={
                        "detected": False,
                        "reason": str(reason or "no_detection"),
                        "rx_count": getattr(in_entry, "probe_rx_count", 0) if in_entry else 0,
                    },
                )

            if in_key is not None and hasattr(table, "record_probe"):
                table.record_probe(
                    in_key,
                    {
                        "direction": "in",
                        "key": in_key,
                        "probe_id": probe_id or str(res.get("probe_id", "")),
                        "status": "ok",
                        "detected": True,
                        "counts": res.get("counts", 1),
                        "tof": res.get("tof", 0.0),
                        "wavelength": res.get("wavelength"),
                        "power": res.get("power"),
                        "vlink": res.get("vlink", ""),
                    },
                )
            in_entry = table.get(in_key) if (in_key is not None and hasattr(table, "get")) else None
            probe_data = {
                "detected": True,
                "counts": res.get("counts", 1),
                "tof": res.get("tof", 0.0),
                "vlink": res.get("vlink", ""),
                "rx_count": getattr(in_entry, "probe_rx_count", 1) if in_entry else 1,
            }
        elif in_key is not None and hasattr(table, "record_probe"):
            table.record_probe(
                in_key,
                {
                    "direction": "in",
                    "key": in_key,
                    "probe_id": probe_id or "",
                    "status": "ok",
                    "detected": True,
                    "counts": 1,
                },
            )
            in_entry = table.get(in_key) if hasattr(table, "get") else None
            probe_data = {
                "detected": True,
                "counts": 1,
                "rx_count": getattr(in_entry, "probe_rx_count", 1) if in_entry else 1,
            }

        return models.link_adjacency.linkProbeResponse(status="ok", data=probe_data)

    async def handle_switch_port_check(self, msg):
        from quantnet_mq.schema import models
        log.info(
            "LinkInterpreter: switch port check src=%s dst=%s",
            msg.payload.src_channel, msg.payload.dst_channel,
        )
        # Query hal.devs for switch routing state if available
        # Default to ok for simulation/dummy environments
        status = "ok"
        try:
            switch_dev = self.hal.devs.get("optical_switch")
            if switch_dev:
                status = switch_dev.check_port(msg.payload.src_channel, msg.payload.dst_channel)
        except Exception as e:
            log.warning("LinkInterpreter: switch port check failed: %s", e)
            status = "port_down"
        return models.link_adjacency.linkSwitchPortCheckResponse(status=status)
