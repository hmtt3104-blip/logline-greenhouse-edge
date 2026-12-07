from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from .models import Greenhouse1State, ZoneState


def bucket_epoch_ms(epoch_ms: int, interval_sec: int) -> int:
    interval_ms = max(1, int(interval_sec)) * 1000
    return int(epoch_ms) - (int(epoch_ms) % interval_ms)


def parse_utc(value: str | None) -> datetime | None:
    if not value or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def is_fresh_g1_state(
    state: Greenhouse1State,
    *,
    now: datetime,
    max_age_sec: int,
) -> bool:
    updated_at = parse_utc(state.ts)
    if updated_at is None:
        return False
    now_utc = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    age_sec = (now_utc.astimezone(timezone.utc) - updated_at).total_seconds()
    return -5.0 <= age_sec <= max(1, int(max_age_sec))


def build_g1_history_payload(
    state: Greenhouse1State,
    *,
    sampled_at: str,
    sampled_at_epoch_ms: int,
    bucket_start_epoch_ms: int,
    source: str,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "greenhouse_id": "g1",
        "source": source,
        "sampled_at": sampled_at,
        "sampled_at_epoch_ms": int(sampled_at_epoch_ms),
        "bucket_start_epoch_ms": int(bucket_start_epoch_ms),
        "zone1": _zone_payload(state.zone1),
        "zone2": _zone_payload(state.zone2),
    }
    _put_text(payload, "mode", state.mode)
    _put_text(payload, "alarm", state.alarm)
    return payload


def has_temperature_measurement(payload: dict[str, Any]) -> bool:
    for zone_name in ("zone1", "zone2"):
        zone = payload.get(zone_name)
        if isinstance(zone, dict) and "temperature_c" in zone:
            return True
    return False


def _zone_payload(zone: ZoneState) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    _put_number(payload, "temperature_c", zone.temp)
    _put_number(payload, "humidity_pct", zone.humidity)
    _put_number(payload, "level_pct", zone.level)
    _put_text(payload, "state", zone.state)
    return payload


def _put_number(payload: dict[str, Any], key: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return
    number = float(value)
    if math.isfinite(number):
        payload[key] = number


def _put_text(payload: dict[str, Any], key: str, value: object) -> None:
    if value is None:
        return
    text = str(value).strip()
    if text:
        payload[key] = text
