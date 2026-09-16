from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger("greenhouse_bridge.watchdog.overrides")


@dataclass(slots=True)
class DeviceOverride:
    enabled: bool = True
    mute_until: str | None = None
    reason: str = ""
    updated_at: str = ""
    updated_by: str = ""

    @property
    def is_disabled(self) -> bool:
        return self.enabled is False

    def is_muted(self, now: datetime | None = None) -> bool:
        if not self.mute_until:
            return False
        now = now or datetime.now(timezone.utc)
        try:
            raw = self.mute_until.replace("Z", "+00:00")
            until = datetime.fromisoformat(raw)
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
        except ValueError:
            return False
        return until > now

    def suppress_alerts(self, now: datetime | None = None) -> bool:
        return self.is_disabled or self.is_muted(now)


class WatchdogOverrides:
    def __init__(self, devices: dict[str, DeviceOverride] | None = None) -> None:
        self.devices = devices or {}

    @classmethod
    def empty(cls) -> "WatchdogOverrides":
        return cls()

    @classmethod
    def load(cls, path: str | Path) -> "WatchdogOverrides":
        override_path = Path(path)
        if not override_path.is_file():
            return cls.empty()
        try:
            raw = json.loads(override_path.read_text(encoding="utf-8"))
        except Exception as exc:
            LOGGER.warning("Failed to read watchdog overrides from %s: %s", override_path, exc)
            return cls.empty()

        raw_devices = raw.get("devices", raw) if isinstance(raw, dict) else {}
        devices: dict[str, DeviceOverride] = {}
        if isinstance(raw_devices, dict):
            for key, value in raw_devices.items():
                if not isinstance(value, dict):
                    continue
                devices[str(key)] = DeviceOverride(
                    enabled=bool(value.get("enabled", True)),
                    mute_until=value.get("mute_until"),
                    reason=str(value.get("reason", "")),
                    updated_at=str(value.get("updated_at", "")),
                    updated_by=str(value.get("updated_by", "")),
                )
        return cls(devices)

    def suppress_alerts_for(self, device_key: str, now: datetime | None = None) -> bool:
        override = self.devices.get(device_key)
        return override.suppress_alerts(now) if override else False
