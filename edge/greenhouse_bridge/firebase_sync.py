from __future__ import annotations

import copy
import logging
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import BridgeConfig
from .g1_history import (
    bucket_epoch_ms,
    build_g1_history_payload,
    has_temperature_measurement,
)
from .models import (
    Greenhouse1ConfigState,
    Greenhouse1State,
    Greenhouse2ConfigState,
    TelemetrySnapshot,
)


LOGGER = logging.getLogger("greenhouse_bridge.firebase")


def build_g1_settings_payload(
    config_state: Greenhouse1ConfigState,
    *,
    source: str,
    updated_at: str,
    router_url: str,
    stale_after_sec: int,
    capabilities: dict[str, bool],
) -> dict[str, Any]:
    """Build the versioned Android snapshot; web-form timer values stay seconds."""
    return {
        "schema_version": 1,
        "greenhouse_id": "g1",
        "source": source,
        "updated_at": updated_at,
        "stale_after_sec": stale_after_sec,
        "controller": {
            "identity": "g1",
            "hardware": "waveshare_s3_relay6ch",
            "router_url": router_url,
        },
        "units": {
            "temperature": "celsius",
            "timers": "seconds",
            "wind_threshold": "raw_adc",
            "rain_threshold": "raw_adc",
        },
        "supported": {
            "zone1": True,
            "zone2": True,
            "general": True,
            "serviceMotor": True,
            "wind": bool(capabilities.get("windControl", False)),
            "rain": bool(capabilities.get("rainControl", False)),
            "water": bool(capabilities.get("waterControl", False)),
        },
        "values": {
            "zone1": {
                "openStartTemp": config_state.zone1.temp_open,
                "tempStep": config_state.zone1.temp_step,
                "closeHysteresis": config_state.zone1.hyst_close,
                "maxTemp": config_state.zone1.max_temp_cap,
            },
            "zone2": {
                "openStartTemp": config_state.zone2.temp_open,
                "tempStep": config_state.zone2.temp_step,
                "closeHysteresis": config_state.zone2.hyst_close,
                "maxTemp": config_state.zone2.max_temp_cap,
            },
            "general": {
                "dhtReadMs": config_state.system.sensor_sec,
                "moveMs": config_state.system.move_sec,
                "pauseMs": config_state.system.pause_sec,
                "startupCloseMs": config_state.system.init_close_sec,
                "switchMs": config_state.system.switch_sec,
                "extraCloseMs": config_state.system.extra_close_sec,
                "fullTravelMs": config_state.system.full_travel_sec,
            },
            "serviceMotor": {"serviceMotorMs": config_state.service_motor_sec},
            "hardware": {
                "wind": {
                    "enabled": config_state.system.wind_enabled,
                    "threshold": config_state.system.wind_alarm_threshold_adc,
                },
                "rain": {
                    "enabled": config_state.system.rain_enabled,
                    "threshold": config_state.system.rain_alarm_threshold_adc,
                },
                "water": {"enabled": config_state.system.water_enabled},
            },
        },
    }


def build_g2_settings_payload(
    config_state: Greenhouse2ConfigState,
    *,
    source: str,
    updated_at: str,
    router_url: str,
    stale_after_sec: int,
) -> dict[str, Any]:
    """Build the real single-zone G2 contract; web-form timer values stay seconds."""
    return {
        "schema_version": 1,
        "greenhouse_id": "g2",
        "source": source,
        "updated_at": updated_at,
        "stale_after_sec": stale_after_sec,
        "controller": {
            "identity": "g2",
            "hardware": "esp32_single_zone_vents",
            "router_url": router_url,
        },
        "units": {"temperature": "celsius", "timers": "seconds"},
        "supported": {"zone": True, "general": True, "persistent": True},
        "values": {
            "zone": {
                "tempOpen": config_state.temp_open,
                "tempStep": config_state.temp_step,
                "hystClose": config_state.hyst_close,
                "maxTempCap": config_state.max_temp_cap,
            },
            "general": {
                "sensorMs": config_state.sensor_sec,
                "moveMs": config_state.move_sec,
                "pauseMs": config_state.pause_sec,
                "initCloseMs": config_state.init_close_sec,
                "switchMs": config_state.switch_sec,
                "extraCloseMs": config_state.extra_close_sec,
            },
        },
    }


class FirebaseSync:
    """Realtime Database sync for greenhouse state and commands."""

    ACTIVE_STATUSES = {"pending", "processing", "sent_to_esp", "esp_ack"}
    TERMINAL_STATUSES = {"done", "error", "expired"}

    def __init__(self, config: BridgeConfig) -> None:
        self.config = config
        self.enabled = False
        self._state_refs: dict[str, Any] = {}
        self._pending_refs: dict[str, Any] = {}
        self._history_refs: dict[str, Any] = {}
        self._g1_settings_ref: Any | None = None
        self._g2_settings_ref: Any | None = None
        self._g1_history_ref: Any | None = None
        self._system_refs: dict[str, Any] = {}
        self.tuya_ref: Any | None = None

        if not config.firebase_enabled:
            return

        if not config.firebase_database_url or not config.firebase_service_account_json:
            LOGGER.warning(
                "Firebase sync disabled: database URL or service account path is missing."
            )
            return

        service_account_path = Path(config.firebase_service_account_json).expanduser()
        if not service_account_path.is_file():
            LOGGER.warning(
                "Firebase sync disabled: service account JSON not found at %s",
                service_account_path,
            )
            return

        try:
            import firebase_admin
            from firebase_admin import credentials, db
        except ImportError:
            LOGGER.warning(
                "Firebase sync disabled: firebase_admin is not installed. "
                "Install raspberry/requirements.txt on the target host."
            )
            return

        app_name = "greenhouse_bridge"
        try:
            app = firebase_admin.get_app(app_name)
        except ValueError:
            app = firebase_admin.initialize_app(
                credentials.Certificate(str(service_account_path)),
                {"databaseURL": config.firebase_database_url},
                name=app_name,
            )

        self.tuya_ref = db.reference("greenhouses/tuya", app=app)
        self._state_refs = {
            "g1": db.reference(config.firebase_g1_state_path, app=app),
            "g2": db.reference(config.firebase_g2_state_path, app=app),
            "t3": db.reference(config.firebase_t3_state_path, app=app),
        }
        self._g1_settings_ref = db.reference(config.firebase_g1_settings_path, app=app)
        self._g2_settings_ref = db.reference(config.firebase_g2_settings_path, app=app)
        if config.g1_history_enabled:
            self._g1_history_ref = db.reference(config.firebase_g1_history_path, app=app)
        self._pending_refs = {
            "g1": db.reference(config.firebase_g1_commands_pending_path, app=app),
            "g2": db.reference(config.firebase_g2_commands_pending_path, app=app),
        }
        self._history_refs = {
            "g1": db.reference(config.firebase_g1_commands_history_path, app=app),
            "g2": db.reference(config.firebase_g2_commands_history_path, app=app),
        }
        self._system_refs = {
            key: db.reference(path, app=app)
            for key, path in (
                ("watchdog", "greenhouses/watchdog/status"),
                ("watchdog_alerts", "greenhouses/watchdog/alerts/current"),
                ("advisor", "greenhouses/advisor/status"),
                ("advisor_report", "greenhouses/advisor/reports/current"),
            )
        }
        self.enabled = True
        LOGGER.info(
            "Firebase sync enabled: g1(state=%s settings=%s samples=%s pending=%s command_history=%s) g2(state=%s settings=%s pending=%s command_history=%s) t3(state=%s)",
            config.firebase_g1_state_path,
            config.firebase_g1_settings_path,
            config.firebase_g1_history_path if config.g1_history_enabled else "<disabled>",
            config.firebase_g1_commands_pending_path,
            config.firebase_g1_commands_history_path,
            config.firebase_g2_state_path,
            config.firebase_g2_settings_path,
            config.firebase_g2_commands_pending_path,
            config.firebase_g2_commands_history_path,
            config.firebase_t3_state_path,
        )

    def publish_g1_settings(
        self,
        config_state: Greenhouse1ConfigState,
        *,
        updated_at: str,
        router_url: str,
        capabilities: dict[str, bool],
    ) -> None:
        if not self.enabled or self._g1_settings_ref is None:
            return
        payload = build_g1_settings_payload(
            config_state,
            source=self.config.firebase_processing_by,
            updated_at=updated_at,
            router_url=router_url,
            stale_after_sec=self.config.firebase_g1_settings_stale_sec,
            capabilities=capabilities,
        )
        self._g1_settings_ref.set(payload)
        LOGGER.info(
            "Published G1 settings snapshot path=%s router_url=%s",
            self.config.firebase_g1_settings_path,
            router_url,
        )

    def publish_g1_history_sample(
        self,
        state: Greenhouse1State,
        *,
        sampled_at: str,
        sampled_at_epoch_ms: int,
    ) -> str | None:
        if (
            not self.enabled
            or not self.config.g1_history_enabled
            or self._g1_history_ref is None
        ):
            return None

        bucket_start = bucket_epoch_ms(
            sampled_at_epoch_ms,
            self.config.g1_history_interval_sec,
        )
        payload = build_g1_history_payload(
            state,
            sampled_at=sampled_at,
            sampled_at_epoch_ms=sampled_at_epoch_ms,
            bucket_start_epoch_ms=bucket_start,
            source=self.config.firebase_processing_by,
        )
        if not has_temperature_measurement(payload):
            LOGGER.warning("Skipped G1 history sample without a valid temperature")
            return None

        sample_key = str(bucket_start)
        self._g1_history_ref.child(sample_key).set(payload)
        LOGGER.info(
            "Published G1 history sample key=%s path=%s",
            sample_key,
            self.config.firebase_g1_history_path,
        )
        return sample_key

    def delete_g1_history_before(self, cutoff_epoch_ms: int) -> int:
        if (
            not self.enabled
            or not self.config.g1_history_enabled
            or self._g1_history_ref is None
        ):
            return 0

        last_expired_key = str(max(0, int(cutoff_epoch_ms) - 1))
        raw = self._g1_history_ref.order_by_key().end_at(last_expired_key).get() or {}
        if not isinstance(raw, dict):
            return 0

        expired_keys = {
            str(key): None
            for key in raw
            if str(key).isdigit() and int(str(key)) < int(cutoff_epoch_ms)
        }
        if not expired_keys:
            return 0

        self._g1_history_ref.update(expired_keys)
        LOGGER.info(
            "Deleted %s expired G1 history samples before %s",
            len(expired_keys),
            cutoff_epoch_ms,
        )
        return len(expired_keys)

    def read_g1_history_since(self, cutoff_ms: int) -> dict[str, Any]:
        if not self.enabled or self._g1_history_ref is None:
            return {}
        data = self._g1_history_ref.order_by_key().start_at(str(cutoff_ms)).get()
        return data if isinstance(data, dict) else {}

    def sync_g1_history(self, samples: dict[str, Any]) -> bool:
        if not self.enabled or self._g1_history_ref is None:
            return False
        self._g1_history_ref.update(samples)
        return True

    def sync_local_settings(self, greenhouse_key: str, payload: dict[str, Any]) -> None:
        reference = self._g1_settings_ref if greenhouse_key == "g1" else self._g2_settings_ref
        if self.enabled and reference is not None:
            reference.set(payload)

    def mirror_local_result(self, greenhouse_key: str, result: dict[str, Any]) -> bool:
        history_ref = self._history_ref_for(greenhouse_key)
        if not self.enabled or history_ref is None:
            return False
        document = dict(result)
        document["command_id"] = document.pop("cmd_id")
        document["source"] = "android_local"
        history_ref.child(document["command_id"]).set(document)
        return True

    def read_cached_system_status(self) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        return {key: reference.get() for key, reference in self._system_refs.items()}

    def publish_g2_settings(
        self,
        config_state: Greenhouse2ConfigState,
        *,
        updated_at: str,
        router_url: str,
    ) -> None:
        if not self.enabled or self._g2_settings_ref is None:
            return
        payload = build_g2_settings_payload(
            config_state,
            source=self.config.firebase_processing_by,
            updated_at=updated_at,
            router_url=router_url,
            stale_after_sec=self.config.firebase_g2_settings_stale_sec,
        )
        self._g2_settings_ref.set(payload)
        LOGGER.info(
            "Published G2 settings snapshot path=%s router_url=%s",
            self.config.firebase_g2_settings_path,
            router_url,
        )

    def publish_g1_snapshot(self, snapshot: TelemetrySnapshot, reason: str) -> None:
        self._publish_snapshot(
            greenhouse_key="g1",
            payload=asdict(snapshot.g1),
            alerts=[alert for alert in snapshot.alerts if alert.startswith("g1")],
            router_status=snapshot.g1.router_status,
            snapshot=snapshot,
            reason=reason,
        )

    def publish_g2_snapshot(self, snapshot: TelemetrySnapshot, reason: str) -> None:
        self._publish_snapshot(
            greenhouse_key="g2",
            payload=asdict(snapshot.g2),
            alerts=[alert for alert in snapshot.alerts if alert.startswith("g2")],
            router_status=snapshot.g2.router_status,
            snapshot=snapshot,
            reason=reason,
        )

    def publish_t3_snapshot(self, snapshot: TelemetrySnapshot, reason: str) -> None:
        self._publish_snapshot(
            greenhouse_key="t3",
            payload=asdict(snapshot.temperature_node),
            alerts=[alert for alert in snapshot.alerts if alert.startswith("t3")],
            router_status=snapshot.temperature_node.router_status,
            snapshot=snapshot,
            reason=reason,
        )

    def _publish_snapshot(
        self,
        *,
        greenhouse_key: str,
        payload: dict[str, Any],
        alerts: list[str],
        router_status: str | None,
        snapshot: TelemetrySnapshot,
        reason: str,
    ) -> None:
        if not self.enabled:
            return
        state_ref = self._state_ref_for(greenhouse_key)
        if state_ref is None:
            return

        payload["updated_at"] = snapshot.ts
        payload["last_seen"] = snapshot.ts
        payload["source"] = self.config.firebase_processing_by
        payload["online"] = self._is_online_status(router_status)
        payload["greenhouse_id"] = greenhouse_key
        payload["bridge_seq"] = snapshot.seq
        payload["bridge_reason"] = reason
        payload["stale_after_sec"] = self.config.firebase_stale_state_sec
        payload["alerts"] = alerts

        state_ref.set(payload)

    def claim_next_command(
        self,
        greenhouse_key: str,
        processing_by: str,
        now_iso: str,
        default_expire_sec: int,
    ) -> dict[str, Any] | None:
        pending_ref = self._pending_ref_for(greenhouse_key)
        history_ref = self._history_ref_for(greenhouse_key)
        if not self.enabled or pending_ref is None or history_ref is None:
            return None

        raw_pending = pending_ref.get() or {}
        if not isinstance(raw_pending, dict):
            return None

        ordered = sorted(
            raw_pending.items(),
            key=lambda item: (
                0 if self.config.local_access_enabled and isinstance(item[1], dict)
                and item[1].get("action") in ("stop", "aux_stop") else 1,
                self._command_sort_key(item[0], item[1]),
            ),
        )
        for command_id, raw_command in ordered:
            if not isinstance(raw_command, dict):
                continue
            command = self._normalized_command(command_id, raw_command, greenhouse_key)
            if history_ref.child(command_id).get() is not None:
                LOGGER.warning(
                    "Dropping duplicate pending Firebase command %s from active %s queue",
                    command_id,
                    greenhouse_key,
                )
                pending_ref.child(command_id).delete()
                continue

            status = str(command.get("status") or "pending").strip()
            if status == "pending":
                if self._is_expired(command, now_iso, default_expire_sec):
                    self.complete_command(
                        greenhouse_key=greenhouse_key,
                        command_id=command_id,
                        status="expired",
                        now_iso=now_iso,
                        detail="Command expired before Raspberry execution.",
                    )
                    continue
                claimed = self._claim_command(
                    greenhouse_key=greenhouse_key,
                    command_id=command_id,
                    processing_by=processing_by,
                    now_iso=now_iso,
                )
                if claimed is not None:
                    LOGGER.info(
                        "Claimed Firebase %s command %s action=%s",
                        greenhouse_key,
                        command_id,
                        claimed.get("action"),
                    )
                    return claimed
            elif status in {"processing", "sent_to_esp", "esp_ack"}:
                if self._is_processing_stale(command, now_iso, default_expire_sec):
                    self.complete_command(
                        greenhouse_key=greenhouse_key,
                        command_id=command_id,
                        status="error",
                        now_iso=now_iso,
                        detail="Command was stuck in processing and was closed by Raspberry.",
                        error_message="stale_processing_marker",
                    )

        return None

    def update_active_command(
        self,
        greenhouse_key: str,
        command_id: str,
        status: str,
        now_iso: str,
        detail: str | None = None,
        extra_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        pending_ref = self._pending_ref_for(greenhouse_key)
        if not self.enabled or pending_ref is None:
            return None

        ref = pending_ref.child(command_id)

        def transaction_update(current: Any) -> Any:
            if not isinstance(current, dict):
                return current
            updated = self._normalized_command(command_id, current, greenhouse_key)
            updated["status"] = status
            updated["updated_at"] = now_iso
            if detail is not None:
                updated["detail"] = detail
            if extra_fields:
                updated.update(extra_fields)
            updated["history"] = self._append_history(
                updated.get("history"),
                status=status,
                detail=detail,
                ts=now_iso,
            )
            return updated

        updated = ref.transaction(transaction_update)
        if not isinstance(updated, dict):
            return None
        return self._normalized_command(command_id, updated, greenhouse_key)

    def complete_command(
        self,
        greenhouse_key: str,
        command_id: str,
        status: str,
        now_iso: str,
        detail: str | None = None,
        device_state: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> dict[str, Any] | None:
        pending_ref = self._pending_ref_for(greenhouse_key)
        history_ref = self._history_ref_for(greenhouse_key)
        if not self.enabled or pending_ref is None or history_ref is None:
            return None

        current = pending_ref.child(command_id).get()
        if not isinstance(current, dict):
            current = history_ref.child(command_id).get()
            if not isinstance(current, dict):
                return None

        final_doc = self._normalized_command(command_id, current, greenhouse_key)
        final_doc["status"] = status
        final_doc["updated_at"] = now_iso
        if detail is not None:
            final_doc["detail"] = detail
        if error_message is not None:
            final_doc["error_message"] = error_message
        if device_state is not None:
            final_doc["device_state"] = device_state
        if status == "done":
            final_doc["executed_at"] = now_iso
        elif status == "error":
            final_doc["failed_at"] = now_iso
        elif status == "expired":
            final_doc["expired_at"] = now_iso
        final_doc["history"] = self._append_history(
            final_doc.get("history"),
            status=status,
            detail=detail,
            ts=now_iso,
        )

        history_ref.child(command_id).set(final_doc)
        pending_ref.child(command_id).delete()
        LOGGER.info(
            "Moved Firebase %s command %s to history with status=%s",
            greenhouse_key,
            command_id,
            status,
        )
        return final_doc

    def _claim_command(
        self,
        greenhouse_key: str,
        command_id: str,
        processing_by: str,
        now_iso: str,
    ) -> dict[str, Any] | None:
        pending_ref = self._pending_ref_for(greenhouse_key)
        if pending_ref is None:
            return None

        ref = pending_ref.child(command_id)

        def transaction_update(current: Any) -> Any:
            if not isinstance(current, dict):
                return current
            updated = self._normalized_command(command_id, current, greenhouse_key)
            if str(updated.get("status") or "pending").strip() != "pending":
                return updated
            updated["status"] = "processing"
            updated["processing_by"] = processing_by
            updated["processing_at"] = now_iso
            updated["updated_at"] = now_iso
            updated["history"] = self._append_history(
                updated.get("history"),
                status="processing",
                detail=f"Claimed by {processing_by}",
                ts=now_iso,
            )
            return updated

        claimed = ref.transaction(transaction_update)
        if not isinstance(claimed, dict):
            return None
        command = self._normalized_command(command_id, claimed, greenhouse_key)
        if (
            command.get("status") == "processing"
            and command.get("processing_by") == processing_by
            and command.get("processing_at") == now_iso
        ):
            return command
        return None

    def _normalized_command(
        self,
        command_id: str,
        raw: dict[str, Any],
        greenhouse_key: str,
    ) -> dict[str, Any]:
        normalized = copy.deepcopy(raw)
        normalized["command_id"] = str(normalized.get("command_id") or command_id)
        normalized["target"] = str(normalized.get("target") or greenhouse_key)
        normalized["status"] = str(normalized.get("status") or "pending")
        return normalized

    def _append_history(
        self,
        current_history: Any,
        *,
        status: str,
        detail: str | None,
        ts: str,
    ) -> list[dict[str, Any]]:
        history: list[dict[str, Any]] = []
        if isinstance(current_history, list):
            for item in current_history:
                if isinstance(item, dict):
                    history.append(copy.deepcopy(item))

        if history:
            last = history[-1]
            if last.get("status") == status and last.get("detail") == detail:
                last["ts"] = ts
                return history

        history.append({"status": status, "detail": detail, "ts": ts})
        return history

    def _is_expired(
        self,
        command: dict[str, Any],
        now_iso: str,
        default_expire_sec: int,
    ) -> bool:
        expires_at = self._parse_iso(command.get("expires_at"))
        if expires_at is None:
            created_at = self._parse_iso(command.get("created_at")) or self._parse_iso(now_iso)
            if created_at is None:
                return True
            expires_at = created_at + timedelta(seconds=default_expire_sec)
        now_dt = self._parse_iso(now_iso) or datetime.now(timezone.utc)
        return now_dt >= expires_at

    def _is_processing_stale(
        self,
        command: dict[str, Any],
        now_iso: str,
        default_expire_sec: int,
    ) -> bool:
        processing_at = self._parse_iso(command.get("processing_at")) or self._parse_iso(
            command.get("updated_at")
        )
        if processing_at is None:
            return self._is_expired(command, now_iso, default_expire_sec)
        now_dt = self._parse_iso(now_iso) or datetime.now(timezone.utc)
        max_age_sec = max(default_expire_sec, 30)
        return now_dt >= processing_at + timedelta(seconds=max_age_sec)

    def _command_sort_key(self, command_id: str, raw: Any) -> tuple[str, str]:
        if not isinstance(raw, dict):
            return ("9999-12-31T23:59:59+00:00", command_id)
        created_at = str(raw.get("created_at") or raw.get("updated_at") or "")
        return (created_at, command_id)

    @staticmethod
    def _is_online_status(status: str | None) -> bool:
        normalized = (status or "").strip().lower()
        return normalized in {
            "ok",
            "connected",
            "connected to router",
            "online",
            "wi-fi ok",
            "wifi ok",
            "підключено",
        }

    def _state_ref_for(self, greenhouse_key: str) -> Any | None:
        return self._state_refs.get(greenhouse_key)

    def _pending_ref_for(self, greenhouse_key: str) -> Any | None:
        return self._pending_refs.get(greenhouse_key)

    def _history_ref_for(self, greenhouse_key: str) -> Any | None:
        return self._history_refs.get(greenhouse_key)

    @staticmethod
    def _parse_iso(value: Any) -> datetime | None:
        if not isinstance(value, str) or not value.strip():
            return None
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
