"""Authenticated LAN API and offline history for the Raspberry bridge."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
import logging
import re
from time import monotonic, time
from typing import TYPE_CHECKING, Any

from .g1_history import bucket_epoch_ms, build_g1_history_payload, has_temperature_measurement, is_fresh_g1_state, parse_utc
from .crypto import CryptoBox
from .local_runtime import LOCAL_PRIORITY_SEC, LocalRuntime
from .models import CommandRequest
from .tuya_bridge import TuyaBridge
from .tuya_devices import DEVICE_ID, TuyaDevices

if TYPE_CHECKING:
    from .main import GreenhouseBridgeApp


LOGGER = logging.getLogger(__name__)
DAY_MS = 86_400_000
IDENTIFIER = re.compile(r"[a-zA-Z0-9_-]{1,100}")


class LocalBridge:
    def __init__(self, app: GreenhouseBridgeApp) -> None:
        self.app = app
        config = app.config
        if not config.local_app_to_pi_key_b64 or config.local_app_to_pi_key_b64 == config.local_pi_to_app_key_b64:
            raise ValueError("LAN access requires two distinct installation-specific keys")
        self.crypto = CryptoBox(config.local_pi_to_app_key_b64, config.local_app_to_pi_key_b64, default_ttl_sec=30)
        self.store = LocalRuntime(Path(app.config.local_database_path).expanduser(), app.guard)
        devices = TuyaDevices.configured()
        self.tuya = TuyaBridge(app, devices, self.crypto) if devices is not None else None

    def handle(self, packet: str) -> dict[str, str]:
        try:
            request = self.crypto.open_local_request(packet)
        except Exception as exc:
            raise ValueError("Could not authenticate LAN request") from exc
        challenge = request.get("challenge")
        if not isinstance(challenge, str) or not IDENTIFIER.fullmatch(challenge):
            raise ValueError("Invalid challenge")
        operation = request.get("operation")
        if operation == "snapshot":
            response = self.snapshot()
        elif operation in {"tuya_snapshot", "tuya_command", "tuya_result"}:
            if self.tuya is None:
                response = {"available": False, "devices": {}}
            elif operation == "tuya_snapshot":
                response = self.tuya.snapshot()
            elif operation == "tuya_command":
                response = self.tuya.execute(request.get("command"), "local")
            else:
                cmd_id = request.get("command_id")
                if not isinstance(cmd_id, str) or not DEVICE_ID.fullmatch(cmd_id):
                    raise ValueError("Invalid Tuya command ID")
                response = {"command": self.tuya.store.result(cmd_id)}
        elif operation == "history":
            since_ms = int(request.get("since_ms", 0))
            response = {"points": self.store.history(max(since_ms, int(time() * 1000) - 35 * DAY_MS))}
        elif operation == "command":
            data = request.get("command")
            if not isinstance(data, dict):
                raise ValueError("Missing command")
            command = self.app._build_firebase_command_request(data)
            if not IDENTIFIER.fullmatch(command.cmd_id):
                raise ValueError("Invalid command ID")
            if self.app.config.local_read_only:
                response = {
                    "ok": False, "cmd_id": command.cmd_id, "target": command.target,
                    "action": command.action, "status": "rejected",
                    "detail": "Локальний режим відкритий лише для перегляду",
                }
            else:
                response = self.execute(command, "local")
        elif operation == "command_result":
            cmd_id = request.get("command_id")
            if not isinstance(cmd_id, str) or not IDENTIFIER.fullmatch(cmd_id):
                raise ValueError("Invalid command ID")
            response = {"command": self.store.result(cmd_id)}
        else:
            raise ValueError("Unknown local operation")
        return {"packet": self.crypto.seal_command_status({
            "type": "local_response", "challenge": challenge, "data": response,
        })}

    def snapshot(self) -> dict[str, Any]:
        app = self.app
        with app._runtime_lock:
            telemetry = {key: asdict(state) for key, state in (
                ("g1", app.state_store.g1),
                ("g2", app.state_store.g2),
                ("t3", app.state_store.t3),
            )}
        for state in telemetry.values():
            state["updated_at"] = state["ts"]
            state["last_seen"] = state["ts"]
            state["stale_after_sec"] = app.config.firebase_stale_state_sec
        cache = self.store.system_cache()
        watchdog = cache.pop("watchdog_live", None)
        if watchdog is not None:
            status = cache.setdefault("system", {})
            timestamp = parse_utc(watchdog["watchdog"]["updated_at"])
            if timestamp and (datetime.now(timezone.utc) - timestamp).total_seconds() > 180:
                watchdog["watchdog"]["online"] = False
            status.update(watchdog)
        return {"telemetry": telemetry, "read_only": app.config.local_read_only, **cache}

    def execute(self, command: CommandRequest, source: str) -> dict[str, Any]:
        app = self.app
        result = self.store.execute(command, source, self._dispatch, self._precedence_duration(command))
        if result.get("ok"):
            app._start_background_snapshot(reason=f"{source}_command")
        return result

    def _precedence_duration(self, command: CommandRequest) -> float:
        field = {
            "step_open": "moveMs", "step_close": "moveMs",
            "full_open": "fullTravelMs", "full_close": "fullTravelMs",
            "extra_close": "extraCloseMs", "aux_open": "serviceMotorMs", "aux_close": "serviceMotorMs",
        }.get(command.action)
        if field is None:
            return LOCAL_PRIORITY_SEC
        key = self.app._greenhouse_key_for_target(command.target)
        settings = self.store.system_cache().get(f"{key}_settings", {})
        stamp = parse_utc(settings.get("updated_at"))
        if stamp is None or (datetime.now(timezone.utc) - stamp).total_seconds() > settings.get("stale_after_sec", 180):
            return LOCAL_PRIORITY_SEC
        group = "serviceMotor" if field == "serviceMotorMs" else "general"
        seconds = settings.get("values", {}).get(group, {}).get(field)
        if not isinstance(seconds, (float, int)) or not 0 < seconds <= 600:
            return LOCAL_PRIORITY_SEC
        return max(LOCAL_PRIORITY_SEC, seconds)

    def _dispatch(self, command: CommandRequest) -> dict[str, Any]:
        app = self.app
        stages: list[dict[str, Any]] = []
        result = {
            "cmd_id": command.cmd_id, "target": command.target, "action": command.action,
            "history": stages,
        }

        def record(status: str, detail: str) -> dict[str, Any]:
            stamp = app._now_iso()
            stages.append({"status": status, "ts": stamp, "detail": detail})
            return {**result, "status": status, "detail": detail, "updated_at": stamp}

        if command.target == "bridge" and command.action == "refresh_configs":
            updated = []
            for key in ("g1", "g2"):
                try:
                    app._cache_local_settings(key)
                    updated.append(key.upper())
                except Exception:
                    LOGGER.warning("Settings refresh unavailable for %s", key)
            detail = f"Оновлено з ESP: {', '.join(updated)}" if updated else "Контролери недоступні"
            return {**record("done" if updated else "error", detail), "ok": bool(updated)}

        if app.config.dry_run:
            return {**record("error", "Симуляція. Команду на ESP не відправлено."), "ok": False}
        controller = app.state_store.g1 if command.target.startswith("g1") else app.state_store.g2
        last_seen = parse_utc(controller.ts)
        if not controller.router_url or (command.action not in {"stop", "aux_stop"} and (
            last_seen is None or (datetime.now(timezone.utc) - last_seen).total_seconds() > 60
        )):
            return {**record("error", "Raspberry не має актуального зв’язку з ESP"), "ok": False}
        record("sent_to_esp", "Raspberry передає запит ESP")
        try:
            receipt = app.controller_http.dispatch(command)
        except Exception:
            LOGGER.exception("ESP dispatch outcome unknown for %s", command.cmd_id)
            return {**record("unknown", "Відповідь ESP відсутня. Перевірте стан контролера."), "ok": False}
        record("esp_ack", "ESP прийняла запит")
        result["device_state"] = {
            "target": command.target, "firmware_cmd": receipt.firmware_cmd, "http_status": receipt.http_status,
        }
        if command.action == "update_config":
            try:
                verified = app._verify_settings_update(command)
                result["device_state"]["settings_readback_verified"] = True
                result["device_state"]["effective_settings"] = verified
                try:
                    app._cache_local_settings(app._greenhouse_key_for_target(command.target))
                except Exception:
                    LOGGER.warning("Verified setting applied; local snapshot will refresh on its next interval")
            except Exception:
                LOGGER.exception("Settings read-back not confirmed for %s", command.cmd_id)
                return {**record("error", "ESP не підтвердила запитані значення."), "ok": False}
            return {**record("done", "Значення з ESP збігаються із запитаними"), "ok": True}
        return {**record("done", "ESP підтвердила прийом команди"), "ok": True}

    def collect_history(self) -> None:
        app = self.app
        next_cleanup = 0.0
        while not app._stop_event.is_set():
            try:
                now = datetime.now(timezone.utc)
                now_ms = int(now.timestamp() * 1000)
                with app._runtime_lock:
                    state = deepcopy(app.state_store.g1)
                interval = max(60, app.config.g1_history_interval_sec)
                if is_fresh_g1_state(state, now=now, max_age_sec=app.config.g1_history_source_stale_sec):
                    payload = build_g1_history_payload(
                        state, sampled_at=now.isoformat(), sampled_at_epoch_ms=now_ms,
                        bucket_start_epoch_ms=bucket_epoch_ms(now_ms, interval),
                        source=app.config.firebase_processing_by,
                    )
                    if has_temperature_measurement(payload):
                        self.store.add_history(payload)
                if monotonic() >= next_cleanup:
                    self.store.cleanup_history(now_ms - app.config.g1_history_retention_days * DAY_MS)
                    next_cleanup = monotonic() + 3600
            except Exception:
                LOGGER.exception("Local history collection failed")
            app._stop_event.wait(10)

    def sync_cloud(self) -> None:
        app = self.app
        cloud = app.firebase_sync
        if cloud is None or not cloud.enabled:
            return
        imported = False
        next_system_cache = 0.0
        while not app._stop_event.is_set():
            try:
                if not app.config.local_read_only:
                    for result in self.store.pending_results():
                        if cloud.mirror_local_result(app._greenhouse_key_for_target(result["target"]), result):
                            self.store.mark_mirrored(result)
                if app.config.g1_history_enabled:
                    if not app.config.local_read_only:
                        batch = self.store.pending_history()
                        if batch and cloud.sync_g1_history(batch):
                            self.store.mark_history_synced(batch)
                    if not imported:
                        cutoff = int(time() * 1000) - app.config.g1_history_retention_days * DAY_MS
                        for key, payload in cloud.read_g1_history_since(cutoff).items():
                            if key.isdigit() and isinstance(payload, dict) and int(key) >= cutoff:
                                self.store.add_history({**payload, "bucket_start_epoch_ms": int(key)}, synced=True)
                        imported = True
                    if not app.config.local_read_only and monotonic() >= next_system_cache:
                        cloud.delete_g1_history_before(int(time() * 1000) - app.config.g1_history_retention_days * DAY_MS)
                if monotonic() >= next_system_cache:
                    status = cloud.read_cached_system_status()
                    if status:
                        self.store.cache_system("system", {**status, "cached_at": app._now_iso()})
                    next_system_cache = monotonic() + 300
            except Exception:
                LOGGER.warning("Local data retained. Firebase replication will retry.", exc_info=True)
            app._stop_event.wait(30)
