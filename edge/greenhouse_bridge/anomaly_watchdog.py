from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .watchdog_config import DeviceSpec, WatchdogConfig
from .watchdog_overrides import WatchdogOverrides

LOGGER = logging.getLogger("greenhouse_bridge.watchdog")

ALLOWED_STATES: frozenset[str] = frozenset(
    {
        "ПАУЗА",
        "ВІДКРИТТЯ",
        "ЗАКРИТТЯ",
        "ВІДКРИТО",
        "ЗАКРИТО",
        "ДОТЯЖКА",
        "PAUSE",
        "OPENING",
        "CLOSING",
        "OPEN",
        "CLOSED",
    }
)
AUTO_MODES: frozenset[str] = frozenset({"АВТО", "AUTO"})
INVALID_TEMP_SENTINELS: frozenset[float] = frozenset({-127.0, 85.0})


@dataclass(slots=True)
class Alert:
    id: str
    device: str
    zone: str
    severity: str
    code: str
    title: str
    message: str
    value: Any = None
    threshold: Any = None
    status: str = "active"
    ack: bool = False
    source: str = "raspberry_greenhouse_watchdog"
    ts: str = ""
    first_seen: str = ""
    last_seen: str = ""
    resolved_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ts": self.ts,
            "device": self.device,
            "zone": self.zone,
            "severity": self.severity,
            "code": self.code,
            "title": self.title,
            "message": self.message,
            "value": self.value,
            "threshold": self.threshold,
            "status": self.status,
            "ack": self.ack,
            "source": self.source,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "resolved_at": self.resolved_at,
        }


@dataclass(slots=True)
class TopicSample:
    value: Any = None
    last_seen_monotonic: float | None = None


@dataclass(slots=True)
class DeviceSnapshot:
    key: str
    label: str
    prefix: str
    now_monotonic: float = 0.0
    status: TopicSample = field(default_factory=TopicSample)
    any_telemetry_seen: float | None = None
    temp: TopicSample = field(default_factory=TopicSample)
    state: TopicSample = field(default_factory=TopicSample)
    mode: TopicSample = field(default_factory=TopicSample)
    wifi_rssi: TopicSample = field(default_factory=TopicSample)
    sensor_errors: TopicSample = field(default_factory=TopicSample)
    reset_reason: TopicSample = field(default_factory=TopicSample)
    zone1_temp: TopicSample = field(default_factory=TopicSample)
    zone1_state: TopicSample = field(default_factory=TopicSample)
    zone2_temp: TopicSample = field(default_factory=TopicSample)
    zone2_state: TopicSample = field(default_factory=TopicSample)


@dataclass(slots=True)
class WatchdogSnapshot:
    now_monotonic: float
    started_monotonic: float
    devices: dict[str, DeviceSnapshot] = field(default_factory=dict)

    @property
    def uptime_sec(self) -> float:
        return max(0.0, self.now_monotonic - self.started_monotonic)

    def device(self, key: str) -> DeviceSnapshot:
        return self.devices[key]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _is_temp_invalid(value: Any) -> bool:
    if value is None:
        return True
    try:
        temp = float(value)
    except (TypeError, ValueError):
        return True
    if temp != temp:
        return True
    return any(abs(temp - sentinel) < 0.001 for sentinel in INVALID_TEMP_SENTINELS)


def _maybe_temp_invalid(value: Any) -> bool:
    return value is not None and _is_temp_invalid(value)


def evaluate(
    cfg: WatchdogConfig,
    snap: WatchdogSnapshot,
    overrides: WatchdogOverrides | None = None,
) -> list[Alert]:
    alerts: list[Alert] = []
    ts = _now_iso()
    in_grace = snap.uptime_sec < cfg.startup_grace_sec

    def add(
        device: str,
        zone: str,
        severity: str,
        code: str,
        title: str,
        message: str,
        value: Any = None,
        threshold: Any = None,
    ) -> None:
        alert_id = f"{device}_{code}_{zone}"
        alerts.append(
            Alert(
                id=alert_id,
                device=device,
                zone=zone,
                severity=severity,
                code=code,
                title=title,
                message=message,
                value=value,
                threshold=threshold,
                ts=ts,
            )
        )

    for spec in cfg.device_specs():
        if overrides and overrides.suppress_alerts_for(spec.key):
            continue
        device = snap.devices.get(spec.key)
        if device is None:
            device = DeviceSnapshot(key=spec.key, label=spec.label, prefix=spec.prefix)
        _evaluate_device(cfg, device, add, in_grace)

    return alerts


def _evaluate_device(cfg: WatchdogConfig, device: DeviceSnapshot, add, in_grace: bool) -> None:
    age = None if device.any_telemetry_seen is None else max(
        0.0, device.now_monotonic - device.any_telemetry_seen
    )
    telemetry_alive = age is not None and age <= cfg.stale_critical_sec
    mqtt_health_disabled = device.key in cfg.mqtt_health_disabled_device_keys()

    if not in_grace and not mqtt_health_disabled:
        if age is None or age > cfg.stale_critical_sec:
            add(
                device.key,
                "device",
                "CRITICAL",
                "MQTT_STALE",
                f"Немає даних від {device.label}",
                "Телеметрія не оновлювалась ніколи."
                if age is None
                else f"Телеметрія не оновлювалась {age:.0f} с.",
                value=age,
                threshold=cfg.stale_critical_sec,
            )
        elif age > cfg.stale_warning_sec:
            add(
                device.key,
                "device",
                "WARNING",
                "MQTT_STALE",
                f"Затримка даних {device.label}",
                f"Телеметрія не оновлювалась {age:.0f} с.",
                value=age,
                threshold=cfg.stale_warning_sec,
            )

    status_value = _text(device.status.value).lower()
    if status_value == "offline" and not mqtt_health_disabled:
        add(
            device.key,
            "device",
            "WARNING" if telemetry_alive else "CRITICAL",
            "STATUS_OFFLINE_BUT_TELEMETRY_ALIVE" if telemetry_alive else "ESP_OFFLINE",
            f"{device.label} offline",
            "Контролер репортує offline, але телеметрія ще свіжа."
            if telemetry_alive
            else "Контролер offline і телеметрія застаріла.",
            value=status_value,
        )

    _evaluate_rssi(cfg, device, device.wifi_rssi.value, add)

    if device.key == "g1":
        _evaluate_zone_temp(device, "zone1", device.zone1_temp.value, add, in_grace)
        _evaluate_zone_temp(device, "zone2", device.zone2_temp.value, add, in_grace)
        _evaluate_state(device, "zone1", device.zone1_state.value, add, in_grace)
        _evaluate_state(device, "zone2", device.zone2_state.value, add, in_grace)
    else:
        _evaluate_zone_temp(device, "main", device.temp.value, add, in_grace)
        _evaluate_state(device, "main", device.state.value, add, in_grace)

    _evaluate_mode(device, device.mode.value, add)
    _evaluate_sensor_errors(device, device.sensor_errors.value, add)
    _evaluate_reset_reason(device, device.reset_reason.value, add)


def _evaluate_zone_temp(device: DeviceSnapshot, zone: str, value: Any, add, in_grace: bool) -> None:
    if in_grace and value is None:
        return
    if _maybe_temp_invalid(value) or (not in_grace and value is None):
        add(
            device.key,
            zone,
            "CRITICAL",
            "TEMP_INVALID",
            f"Невалідна температура {device.label}/{zone}",
            f"Значення температури: {value!r}.",
            value=value,
        )


def _evaluate_mode(device: DeviceSnapshot, mode_value: Any, add) -> None:
    if mode_value is None:
        return
    if _text(mode_value).upper() not in AUTO_MODES:
        add(
            device.key,
            "device",
            "WARNING",
            "MODE_NOT_AUTO",
            f"{device.label} не в авто-режимі",
            f"Поточний режим: {mode_value!r}.",
            value=mode_value,
        )


def _evaluate_state(device: DeviceSnapshot, zone: str, state_value: Any, add, in_grace: bool) -> None:
    text = _text(state_value)
    if not text:
        if not in_grace:
            add(
                device.key,
                zone,
                "WARNING",
                "STATE_UNKNOWN",
                f"Невідомий стан {device.label}/{zone}",
                "Поле state відсутнє або порожнє.",
                value=state_value,
            )
        return
    if text.upper() not in ALLOWED_STATES:
        add(
            device.key,
            zone,
            "WARNING",
            "STATE_UNKNOWN",
            f"Невідомий стан {device.label}/{zone}",
            f"Неочікуване значення state: {state_value!r}.",
            value=state_value,
        )


def _evaluate_rssi(cfg: WatchdogConfig, device: DeviceSnapshot, rssi: Any, add) -> None:
    if rssi is None:
        return
    try:
        rssi_value = int(rssi)
    except (TypeError, ValueError):
        return
    if rssi_value <= cfg.rssi_critical:
        add(
            device.key,
            "device",
            "CRITICAL",
            "WIFI_RSSI_CRITICAL",
            f"Слабкий Wi-Fi {device.label}",
            f"RSSI {rssi_value} dBm. Можливий відвал ESP.",
            value=rssi_value,
            threshold=cfg.rssi_critical,
        )
    else:
        warning_trip = cfg.rssi_warning - max(0, cfg.rssi_warning_hysteresis_db)
        if rssi_value > warning_trip:
            return
        add(
            device.key,
            "device",
            "WARNING",
            "WIFI_RSSI_WARNING",
            f"Слабкий Wi-Fi {device.label}",
            f"RSSI {rssi_value} dBm.",
            value=rssi_value,
            threshold=warning_trip,
        )


def _evaluate_sensor_errors(device: DeviceSnapshot, sensor_errors: Any, add) -> None:
    try:
        count = int(sensor_errors) if sensor_errors is not None else 0
    except (TypeError, ValueError):
        count = 0
    if count > 0:
        add(
            device.key,
            "device",
            "CRITICAL",
            "SENSOR_ERROR",
            f"Помилки датчиків {device.label}",
            f"sensor_errors={count}.",
            value=count,
        )


def _evaluate_reset_reason(device: DeviceSnapshot, reset_reason: Any, add) -> None:
    if reset_reason and "watchdog" in _text(reset_reason).lower():
        add(
            device.key,
            "device",
            "WARNING",
            "WATCHDOG_RESET",
            f"{device.label} перезавантажився через watchdog",
            f"reset_reason={reset_reason!r}.",
            value=reset_reason,
        )


@dataclass(slots=True)
class AlertTracker:
    resolved_ttl_sec: float = 60.0
    _active: dict[str, Alert] = field(default_factory=dict)
    _resolved_pending: dict[str, tuple[Alert, float]] = field(default_factory=dict)

    def update(
        self, alerts: list[Alert], now_monotonic: float
    ) -> tuple[list[Alert], list[Alert]]:
        incoming_ids = {alert.id for alert in alerts}
        newly_resolved: list[Alert] = []

        for alert in alerts:
            existing = self._active.get(alert.id)
            if existing is None:
                alert.first_seen = alert.ts
                alert.last_seen = alert.ts
                self._active[alert.id] = alert
                LOGGER.info("New alert: %s (%s)", alert.id, alert.severity)
            else:
                existing.last_seen = alert.ts
                existing.value = alert.value
                existing.threshold = alert.threshold
                existing.message = alert.message
                existing.severity = alert.severity
                existing.ts = alert.ts

        for alert_id in list(self._active.keys()):
            if alert_id in incoming_ids:
                continue
            resolved_alert = self._active.pop(alert_id)
            resolved_alert.status = "resolved"
            resolved_alert.resolved_at = _now_iso()
            newly_resolved.append(resolved_alert)
            self._resolved_pending[alert_id] = (resolved_alert, now_monotonic)
            LOGGER.info("Resolved alert: %s", alert_id)

        expired = [
            alert_id
            for alert_id, (_alert, resolved_at_monotonic) in self._resolved_pending.items()
            if now_monotonic - resolved_at_monotonic > self.resolved_ttl_sec
        ]
        for alert_id in expired:
            del self._resolved_pending[alert_id]

        current = list(self._active.values())
        current += [alert for alert, _mono in self._resolved_pending.values()]
        return current, newly_resolved

    @property
    def active_count(self) -> int:
        return len(self._active)
