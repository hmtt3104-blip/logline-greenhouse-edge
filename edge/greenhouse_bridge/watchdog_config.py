from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(slots=True)
class DeviceSpec:
    """MQTT topic prefix for one read-only observed device."""

    key: str
    prefix: str
    label: str


@dataclass(slots=True)
class WatchdogConfig:
    """Standalone configuration for the read-only anomaly watchdog."""

    enabled: bool = True
    dry_run: bool = True

    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1883

    check_interval_sec: float = 20.0
    startup_grace_sec: float = 120.0

    stale_warning_sec: float = 90.0
    stale_critical_sec: float = 300.0

    rssi_warning: int = -80
    rssi_critical: int = -90
    rssi_warning_hysteresis_db: int = 3
    mqtt_health_disabled_devices: str = ""

    extra_device_prefixes: str = "g3=farm/greenhouse3"
    overrides_path: str = "/home/fenchakvv/greenhouse-observer-overrides.json"

    firebase_enabled: bool = False
    firebase_database_url: str = ""
    firebase_service_account_json: str = ""
    firebase_status_path: str = "greenhouses/watchdog/status"
    firebase_current_path: str = "greenhouses/watchdog/alerts/current"
    firebase_history_path: str = "greenhouses/watchdog/alerts/history"
    firebase_source: str = "raspberry_greenhouse_watchdog"

    log_level: str = "INFO"

    @classmethod
    def from_env(cls, prefix: str = "GREENHOUSE_WATCHDOG_") -> "WatchdogConfig":
        return cls(
            enabled=cls._bool_env(os.getenv(f"{prefix}ENABLED"), True),
            dry_run=cls._bool_env(os.getenv(f"{prefix}DRY_RUN"), True),
            mqtt_host=cls._str_env(f"{prefix}MQTT_HOST", "127.0.0.1"),
            mqtt_port=cls._int_env(f"{prefix}MQTT_PORT", 1883),
            check_interval_sec=cls._float_env(f"{prefix}CHECK_INTERVAL_SEC", 20.0),
            startup_grace_sec=cls._float_env(f"{prefix}STARTUP_GRACE_SEC", 120.0),
            stale_warning_sec=cls._float_env(f"{prefix}STALE_WARNING_SEC", 90.0),
            stale_critical_sec=cls._float_env(f"{prefix}STALE_CRITICAL_SEC", 300.0),
            rssi_warning=cls._int_env(f"{prefix}RSSI_WARNING", -80),
            rssi_critical=cls._int_env(f"{prefix}RSSI_CRITICAL", -90),
            rssi_warning_hysteresis_db=cls._int_env(
                f"{prefix}RSSI_WARNING_HYSTERESIS_DB", 3
            ),
            mqtt_health_disabled_devices=cls._str_env(
                f"{prefix}MQTT_HEALTH_DISABLED_DEVICES", ""
            ),
            extra_device_prefixes=cls._str_env(
                f"{prefix}EXTRA_DEVICE_PREFIXES", "g3=farm/greenhouse3"
            ),
            overrides_path=cls._str_env(
                f"{prefix}OVERRIDES_PATH", "/home/fenchakvv/greenhouse-observer-overrides.json"
            ),
            firebase_enabled=cls._bool_env(os.getenv(f"{prefix}FIREBASE_ENABLED"), False),
            firebase_database_url=cls._str_env(f"{prefix}FIREBASE_DATABASE_URL", ""),
            firebase_service_account_json=cls._str_env(
                f"{prefix}FIREBASE_SERVICE_ACCOUNT_JSON", ""
            ),
            firebase_status_path=cls._str_env(
                f"{prefix}FIREBASE_STATUS_PATH", "greenhouses/watchdog/status"
            ),
            firebase_current_path=cls._str_env(
                f"{prefix}FIREBASE_CURRENT_PATH", "greenhouses/watchdog/alerts/current"
            ),
            firebase_history_path=cls._str_env(
                f"{prefix}FIREBASE_HISTORY_PATH", "greenhouses/watchdog/alerts/history"
            ),
            firebase_source=cls._str_env(
                f"{prefix}FIREBASE_SOURCE", "raspberry_greenhouse_watchdog"
            ),
            log_level=cls._str_env(f"{prefix}LOG_LEVEL", "INFO"),
        )

    def device_specs(self) -> tuple[DeviceSpec, ...]:
        specs = [
            DeviceSpec("g1", "farm/greenhouse1", "Greenhouse 1"),
            DeviceSpec("g2", "farm/greenhouse2", "Greenhouse 2"),
        ]

        for raw_part in self.extra_device_prefixes.split(","):
            part = raw_part.strip()
            if not part:
                continue
            if "=" in part:
                key, topic_prefix = [piece.strip() for piece in part.split("=", 1)]
            else:
                key = part.strip().replace("/", "_")
                topic_prefix = part.strip()
            if not key or not topic_prefix:
                continue
            specs.append(DeviceSpec(key=key, prefix=topic_prefix.rstrip("/"), label=key.upper()))

        seen: set[str] = set()
        unique: list[DeviceSpec] = []
        for spec in specs:
            if spec.key in seen:
                continue
            seen.add(spec.key)
            unique.append(spec)
        return tuple(unique)

    def mqtt_health_disabled_device_keys(self) -> frozenset[str]:
        return frozenset(
            part.strip()
            for part in self.mqtt_health_disabled_devices.split(",")
            if part.strip()
        )

    @staticmethod
    def _str_env(name: str, default: str) -> str:
        raw = os.getenv(name)
        if raw is None:
            return default
        return raw.strip() or default

    @staticmethod
    def _bool_env(raw: str | None, default: bool) -> bool:
        if raw is None or raw.strip() == "":
            return default
        return raw.strip().lower() not in {"0", "false", "no", "off"}

    @staticmethod
    def _int_env(name: str, default: int) -> int:
        raw = os.getenv(name)
        if raw is None or raw.strip() == "":
            return default
        try:
            return int(raw.strip())
        except ValueError:
            return default

    @staticmethod
    def _float_env(name: str, default: float) -> float:
        raw = os.getenv(name)
        if raw is None or raw.strip() == "":
            return default
        try:
            return float(raw.strip())
        except ValueError:
            return default
