"""Expose Tuya devices over the paired LAN and Firebase transports."""

from __future__ import annotations

import base64
import hmac
import logging
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread
from time import monotonic, time
from typing import Any

from .command_guard import CommandGuard
from .g1_history import parse_utc
from .local_runtime import LocalRuntime
from .models import CommandRequest
from .tuya_devices import ACTIONS, DEVICE_ID, TuyaDevices

LOGGER = logging.getLogger(__name__)


def firebase_channel(pairing_key: str) -> str:
    padded = pairing_key + "=" * (-len(pairing_key) % 4)
    key = base64.urlsafe_b64decode(padded)
    return hmac.digest(key, b"greenhouse/tuya/firebase/v1", "sha256").hex()


class TuyaBridge:
    def __init__(self, app: Any, devices: TuyaDevices, crypto: Any) -> None:
        self.app = app
        self.devices = devices
        self.crypto = crypto
        self.outlet_targets = {
            f"tuya.{alias}" for alias, device in devices.devices.items() if device.kind == "outlet"
        }
        store_path = Path(app.config.local_database_path).expanduser().with_name("tuya-local.sqlite3")
        self.store = LocalRuntime(
            store_path,
            CommandGuard({target: ACTIONS for target in self.outlet_targets}),
        )

    def snapshot(self, *, local: bool = True) -> dict[str, Any]:
        read_only = self.app.config.dry_run or (local and self.app.config.local_read_only)
        return {**self.devices.snapshot(), "read_only": read_only}

    def start(self) -> None:
        Thread(target=self._poll, daemon=True, name="tuya-lan").start()
        if self.app.firebase_sync is not None and self.app.firebase_sync.tuya_ref is not None:
            Thread(target=self._sync_cloud, daemon=True, name="tuya-firebase").start()

    def _poll(self) -> None:
        while not self.app._stop_event.is_set():
            self.devices.poll()
            for alias, state in self.devices.snapshot()["devices"].items():
                self.app.mqtt_bridge.publish_tuya_state(alias, state)
            self.app._stop_event.wait(6)

    def execute(self, payload: Any, source: str) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("Missing Tuya command")
        command_id = payload.get("command_id")
        target = payload.get("target")
        action = payload.get("action")
        params = payload.get("params")
        if (not isinstance(command_id, str) or not DEVICE_ID.fullmatch(command_id)
                or not isinstance(target, str) or target not in self.outlet_targets
                or not isinstance(action, str) or action not in ACTIONS or not isinstance(params, dict)):
            raise ValueError("Invalid Tuya command")
        created_at = payload.get("created_at")
        expires_at = payload.get("expires_at")
        if not isinstance(created_at, str) or not isinstance(expires_at, str):
            raise ValueError("Invalid Tuya command deadline")
        issued = parse_utc(created_at)
        expires = parse_utc(expires_at)
        if issued is None or expires is None:
            raise ValueError("Invalid Tuya command deadline")
        command = CommandRequest(
            cmd_id=command_id, seq=0, ts=issued.isoformat(),
            ttl_sec=int((expires - issued).total_seconds()), target=target, action=action, params=params,
        )
        if self.app.config.dry_run or (source == "local" and self.app.config.local_read_only):
            return self._response(command, "rejected", "Керування Туя недоступне в режимі перегляду")
        result = self.store.execute(command, source, self._dispatch)
        if result["status"] == "unknown":
            return {**result, "detail": "Не вдалося перевірити виконання. Перевірте стан розетки."}
        return result

    def _dispatch(self, command: CommandRequest) -> dict[str, Any]:
        status, detail, state = self.devices.dispatch(command.target[5:], command.action, command.params)
        return {**self._response(command, status, detail), "device_state": state}

    @staticmethod
    def _response(command: CommandRequest, status: str, detail: str) -> dict[str, Any]:
        return {
            "ok": status == "done", "cmd_id": command.cmd_id, "target": command.target,
            "action": command.action, "status": status, "detail": detail,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    def _sync_cloud(self) -> None:
        root = self.app.firebase_sync.tuya_ref
        channel = firebase_channel(self.app.config.local_app_to_pi_key_b64)
        ref = root.child("channels").child(channel)
        access_ready = False
        next_snapshot = next_cleanup = 0.0
        wait_sec = 1
        while not self.app._stop_event.is_set():
            try:
                if not access_ready:
                    root.child("channel_id").set(channel)
                    access_ready = True
                now = monotonic()
                pending = ref.child("pending").order_by_key().limit_to_first(20).get() or {}
                if not isinstance(pending, dict):
                    raise ValueError("Invalid Tuya queue")
                for command_id, packet in pending.items():
                    result = self._cloud_command(command_id, packet)
                    changes = {f"pending/{command_id}": None}
                    if result is not None:
                        changes[f"results/{command_id}"] = {
                            "finished_ms": int(time() * 1000),
                            "packet": self.crypto.seal_command_status({"type": "tuya_result", "data": result}),
                        }
                    ref.update(changes)
                    next_snapshot = 0
                if now >= next_snapshot:
                    ref.child("snapshot").set(self.crypto.seal_command_status(
                        {"type": "tuya_snapshot", "data": self.snapshot(local=False)},
                    ))
                    next_snapshot = now + 6
                if now >= next_cleanup:
                    old_results = ref.child("results").order_by_child("finished_ms").end_at(
                        int(time() * 1000) - 3_600_000,
                    ).limit_to_first(200).get() or {}
                    if old_results:
                        ref.child("results").update({key: None for key in old_results})
                    next_cleanup = now + 300
                wait_sec = 1
            except Exception as exc:
                LOGGER.warning("Tuya Firebase sync unavailable (%s)", type(exc).__name__)
                wait_sec = min(wait_sec * 2, 16)
            self.app._stop_event.wait(wait_sec)

    def _cloud_command(self, command_id: str, packet: Any) -> dict[str, Any] | None:
        if not DEVICE_ID.fullmatch(command_id) or not isinstance(packet, str) or len(packet) > 4000:
            return None
        try:
            decoded = self.crypto.open_local_request(packet)
            if decoded.get("operation") != "tuya_command":
                return None
            payload = decoded.get("command")
            if not isinstance(payload, dict) or payload.get("command_id") != command_id:
                return None
        except Exception:
            return None
        try:
            return self.execute(payload, "firebase")
        except ValueError:
            return {"cmd_id": command_id, "status": "error", "detail": "Некоректна команда Туя"}

