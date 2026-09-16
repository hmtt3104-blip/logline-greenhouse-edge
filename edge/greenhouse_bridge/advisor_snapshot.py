from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pick_number(mapping: dict[str, Any], *names: str) -> float | None:
    for name in names:
        parsed = _number(mapping.get(name))
        if parsed is not None:
            return parsed
    return None


def _compact_zone(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    compact: dict[str, Any] = {}
    temp = _pick_number(raw, "temp", "temperature", "temperature_c")
    humidity = _pick_number(raw, "humidity", "relative_humidity")
    level = _pick_number(raw, "level", "open_level", "position")
    if temp is not None:
        compact["temp"] = temp
    if humidity is not None:
        compact["humidity"] = humidity
    if level is not None:
        compact["level"] = level
    for key in ("state", "mode", "alarm", "water", "shade_state", "status"):
        if raw.get(key) is not None:
            compact[key] = str(raw[key])
    return compact


def normalize_greenhouse_state(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not raw:
        return {"available": False, "source": "none", "greenhouses": {}}

    greenhouses: dict[str, Any] = {}
    for key in ("g1", "g2", "t3", "temperature_node"):
        value = raw.get(key)
        if not isinstance(value, dict):
            continue
        if key == "g1":
            greenhouses[key] = {
                "ts": value.get("ts"),
                "mode": value.get("mode"),
                "alarm": value.get("alarm"),
                "water": value.get("water"),
                "zone1": _compact_zone(value.get("zone1")),
                "zone2": _compact_zone(value.get("zone2")),
            }
        elif key == "g2":
            greenhouses[key] = _compact_zone(value) | {"ts": value.get("ts")}
        else:
            greenhouses[key] = {
                name: _compact_zone(sensor)
                for name, sensor in value.items()
                if isinstance(sensor, dict)
            }

    return {
        "available": bool(greenhouses),
        "source": "firebase",
        "greenhouses": greenhouses,
    }


def build_snapshot(
    *,
    mode: str,
    weather: dict[str, Any],
    greenhouse_state: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "generated_at": utc_now_iso(),
        "mode": mode,
        "weather": weather,
        "greenhouse_state": normalize_greenhouse_state(greenhouse_state),
    }
