from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from math import isclose
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import urlopen
from uuid import uuid4
from zoneinfo import ZoneInfo

from .config import BridgeConfig
from .controller_http import HttpController
from .device_config_http import DeviceConfigHttpClient
from .models import CommandRequest
from .state_store import StateStore


LOGGER = logging.getLogger("greenhouse_bridge.g1_schedule")


@dataclass(slots=True)
class _ScheduleState:
    slot_key: str | None = None
    controller_uptime_ms: int | None = None


class G1SettingsScheduleManager:
    """Apply time-slot G1 settings without ever dispatching a motion command."""

    def __init__(
        self,
        config: BridgeConfig,
        state_store: StateStore,
        controller_http: HttpController,
        device_config_http: DeviceConfigHttpClient,
    ) -> None:
        self.config = config
        self.state_store = state_store
        self.controller_http = controller_http
        self.device_config_http = device_config_http
        self.timezone = ZoneInfo(config.g1_schedule_timezone)
        self.state_path = Path(config.g1_schedule_state_file).expanduser()

    def reconcile(self, now: datetime | None = None) -> bool:
        if not self.config.g1_schedule_enabled:
            return False
        router_url = self.state_store.g1.router_url
        if not router_url:
            raise ValueError("G1 schedule requires live router_url")

        local_now = (now or datetime.now(self.timezone)).astimezone(self.timezone)
        slot_key, desired_temp = self._current_slot(local_now)
        state = self._load_state()
        uptime_ms = self._fetch_uptime_ms(router_url)
        controller_restarted = (
            uptime_ms is not None
            and state.controller_uptime_ms is not None
            and uptime_ms + 5_000 < state.controller_uptime_ms
        )
        slot_due = state.slot_key != slot_key
        snapshot = self.device_config_http.fetch_g1()
        changed = False

        if self.config.g1_schedule_temperature_enabled and (
            slot_due or controller_restarted
        ):
            for target, effective in (
                ("g1.zone1", snapshot.zone1.temp_open),
                ("g1.zone2", snapshot.zone2.temp_open),
            ):
                if not self._matches(effective, desired_temp):
                    self._apply_setting(target, {"openStartTemp": desired_temp}, local_now)
                    changed = True
            state.slot_key = slot_key
            LOGGER.info(
                "G1 temperature schedule reconciled slot=%s temp=%.1f restarted=%s",
                slot_key,
                desired_temp,
                controller_restarted,
            )
        elif not self.config.g1_schedule_temperature_enabled and state.slot_key is not None:
            LOGGER.info("G1 temperature schedule paused; tighten enforcement remains active")
            state.slot_key = None

        desired_tighten = self.config.g1_schedule_tighten_sec
        if not self._matches(snapshot.system.extra_close_sec, desired_tighten):
            self._apply_setting(
                "g1.system",
                {"extraCloseMs": desired_tighten},
                local_now,
            )
            changed = True
            LOGGER.info("G1 tighten duration restored to %.1f seconds", desired_tighten)

        state.controller_uptime_ms = uptime_ms
        self._save_state(state)
        return changed

    def _current_slot(self, local_now: datetime) -> tuple[str, float]:
        morning = time(self.config.g1_schedule_morning_hour, 0)
        afternoon = time(self.config.g1_schedule_afternoon_hour, 0)
        current_time = local_now.timetz().replace(tzinfo=None)
        if morning <= current_time < afternoon:
            return (
                f"{local_now.date().isoformat()}:morning",
                self.config.g1_schedule_morning_temp,
            )
        slot_date = local_now.date()
        if current_time < morning:
            slot_date -= timedelta(days=1)
        return (
            f"{slot_date.isoformat()}:afternoon",
            self.config.g1_schedule_afternoon_temp,
        )

    def _apply_setting(
        self,
        target: str,
        params: dict[str, object],
        local_now: datetime,
    ) -> None:
        command = CommandRequest(
            cmd_id=f"g1-schedule-{uuid4().hex}",
            seq=0,
            ts=local_now.isoformat(timespec="seconds"),
            ttl_sec=120,
            target=target,
            action="update_config",
            params=params,
        )
        receipt = self.controller_http.dispatch(command)
        verified = self.device_config_http.verify_g1_update(target, params)
        LOGGER.info(
            "G1 scheduled settings applied target=%s params=%s verified=%s http=%s",
            target,
            params,
            verified,
            receipt.http_status,
        )

    def _fetch_uptime_ms(self, router_url: str) -> int | None:
        base_url = router_url.strip()
        if not base_url.endswith("/"):
            base_url += "/"
        with urlopen(
            urljoin(base_url, "status"),
            timeout=self.config.greenhouse_control_timeout_sec,
        ) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
        raw = payload.get("uptimeMs") if isinstance(payload, dict) else None
        try:
            return int(raw) if raw is not None else None
        except (TypeError, ValueError):
            return None

    def _load_state(self) -> _ScheduleState:
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
            return _ScheduleState(
                slot_key=payload.get("slot_key"),
                controller_uptime_ms=payload.get("controller_uptime_ms"),
            )
        except (FileNotFoundError, OSError, ValueError, TypeError):
            return _ScheduleState()

    def _save_state(self, state: _ScheduleState) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "slot_key": state.slot_key,
                    "controller_uptime_ms": state.controller_uptime_ms,
                },
                ensure_ascii=False,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        temporary.replace(self.state_path)

    @staticmethod
    def _matches(actual: float | None, expected: float) -> bool:
        return actual is not None and isclose(actual, expected, rel_tol=1e-6, abs_tol=1e-3)
