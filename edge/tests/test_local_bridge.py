import base64
from datetime import datetime, timedelta, timezone
import json
from threading import Lock
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from greenhouse_bridge.command_guard import CommandGuard
from greenhouse_bridge.crypto import CryptoBox
from greenhouse_bridge.direct_command_http import DirectCommandHttpServer
from greenhouse_bridge.local_bridge import LocalBridge
from greenhouse_bridge.local_runtime import LocalRuntime
from greenhouse_bridge.main import GreenhouseBridgeApp
from greenhouse_bridge.models import CommandRequest, HttpDispatchReceipt
from greenhouse_bridge.state_store import StateStore


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def command(cmd_id: str, action: str = "step_open", target: str = "g1.zone1", ts: str | None = None):
    return CommandRequest(cmd_id=cmd_id, seq=1, ts=ts or timestamp(), ttl_sec=20, target=target, action=action)


def test_command_identity_survives_restart(tmp_path):
    path = tmp_path / "local.sqlite3"
    calls = []

    def dispatch(item):
        calls.append(item.cmd_id)
        return {"cmd_id": item.cmd_id, "ok": True, "status": "done"}

    issued = command("same")
    local = LocalRuntime(path, CommandGuard())
    receipt = local.execute(issued, "local", dispatch)
    restarted = LocalRuntime(path, CommandGuard())
    assert restarted.execute(issued, "firebase", dispatch) == receipt
    assert calls == ["same"]


def test_uncertain_command_is_never_replayed(tmp_path):
    store = LocalRuntime(tmp_path / "local.sqlite3", CommandGuard())
    issued = command("uncertain")

    def crash(_item):
        raise RuntimeError("Lost connection after dispatch")

    with pytest.raises(RuntimeError):
        store.execute(issued, "local", crash)
    assert store.execute(issued, "firebase", crash)["status"] == "unknown"


def test_stop_blocks_older_queued_motion_and_other_zone_is_independent(tmp_path):
    store = LocalRuntime(tmp_path / "local.sqlite3", CommandGuard())
    calls = []

    def dispatch(item):
        calls.append(item.cmd_id)
        return {"ok": True, "status": "done", "cmd_id": item.cmd_id}

    old = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
    assert store.execute(command("local"), "local", dispatch)["ok"]
    assert store.execute(command("conflict", "step_close"), "firebase", dispatch)["status"] == "busy"
    assert store.execute(command("other", target="g1.zone2"), "firebase", dispatch)["ok"]
    assert store.execute(command("stop", "stop", "g1"), "firebase", dispatch)["ok"]
    result = store.execute(command("queued", ts=old), "firebase", dispatch)
    assert result["status"] == "expired"
    assert calls == ["local", "other", "stop"]


def test_offline_history_can_be_read_and_synced_once(tmp_path):
    path = tmp_path / "local.sqlite3"
    store = LocalRuntime(path, CommandGuard())
    sample = {"bucket_start_epoch_ms": 123, "zone1": {"temperature_c": 21.2}}
    store.add_history(sample)
    store.add_history({**sample, "zone1": {"temperature_c": 99}})
    restarted = LocalRuntime(path, CommandGuard())
    assert restarted.history(123) == [sample]
    pending = restarted.pending_history()
    assert pending == {"123": sample}
    restarted.mark_history_synced(pending)
    assert restarted.history(123) == [sample]
    assert restarted.pending_history() == {}


def test_authenticated_lan_http_uses_the_same_receipt_as_cloud(tmp_path):
    incoming = base64.urlsafe_b64encode(b"a" * 32).decode()
    outgoing = base64.urlsafe_b64encode(b"b" * 32).decode()
    app = SimpleNamespace(
        config=SimpleNamespace(
            local_database_path=str(tmp_path / "local.sqlite3"),
            local_app_to_pi_key_b64=incoming, local_pi_to_app_key_b64=outgoing,
            firebase_stale_state_sec=45, firebase_command_expire_sec=90,
            greenhouse_id="g1", dry_run=False, local_read_only=False,
        ),
        state_store=StateStore(), guard=CommandGuard(), _runtime_lock=Lock(),
        _now_iso=timestamp, _start_background_snapshot=lambda **_: None,
        _greenhouse_key_for_target=GreenhouseBridgeApp._greenhouse_key_for_target,
    )
    app.state_store.g1.ts = timestamp()
    app.state_store.g1.router_url = "http://192.0.2.1"
    app.state_store.g1.zone1.temp = 23.4
    app._build_firebase_command_request = GreenhouseBridgeApp._build_firebase_command_request.__get__(app)
    calls = []

    def dispatch(item):
        calls.append(item.cmd_id)
        return HttpDispatchReceipt("http://192.0.2.1/control", "z1_open", 200)

    app.controller_http = SimpleNamespace(dispatch=dispatch)
    bridge = LocalBridge(app)
    app.local_bridge = bridge
    client = CryptoBox(outgoing, incoming)
    server = DirectCommandHttpServer("127.0.0.1", 0, lambda _: {}, bridge.handle, "127.0.0.0/8")
    server.start()
    try:
        host, port = server._server.server_address
        endpoint = f"http://{host}:{port}/api/local"

        def call(operation, **fields):
            packet = client._seal_payload(
                {"type": "local_request", "challenge": "test", "operation": operation, **fields},
                "app_to_pi", 30,
            )
            body = Request(endpoint, data=json.dumps({"packet": packet}).encode(), method="POST")
            with urlopen(body, timeout=3) as response:
                reply = client._open_payload(json.load(response)["packet"], "pi_to_app", check_replay=False)
            assert reply["challenge"] == "test"
            return reply["data"]

        assert call("snapshot")["telemetry"]["g1"]["zone1"]["temp"] == 23.4
        with pytest.raises(HTTPError) as error:
            urlopen(Request(endpoint, data=b'{"packet":"invalid"}', method="POST"), timeout=3)
        assert error.value.code == 400
        body = {"command_id": "lan-1", "target": "g1.zone1", "action": "step_open", "created_at": timestamp()}
        result = call("command", command=body)
        assert result["status"] == "done"
        assert "esp_ack" in [step["status"] for step in result["history"]]
        assert call("command_result", command_id="lan-1")["command"] == result
        assert bridge.execute(app._build_firebase_command_request(body), "firebase") == result
        assert calls == ["lan-1"]
        app.config.local_read_only = True
        assert call("snapshot")["read_only"] is True
        assert call("command", command={**body, "command_id": "read-only"})["status"] == "rejected"
        assert calls == ["lan-1"]
    finally:
        server.stop()
