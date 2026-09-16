from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import requests


OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"


@dataclass(frozen=True, slots=True)
class WeatherResult:
    available: bool
    source: str
    current: dict[str, Any]
    daily: dict[str, Any]
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "source": self.source,
            "current": self.current,
            "daily": self.daily,
            "error": self.error,
        }


def fetch_weather(
    latitude: float | None,
    longitude: float | None,
    timeout_sec: float = 8.0,
) -> WeatherResult:
    if latitude is None or longitude is None:
        return WeatherResult(
            available=False,
            source="none",
            current={},
            daily={},
            error="coordinates_missing",
        )

    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": "temperature_2m,relative_humidity_2m,precipitation,rain,wind_speed_10m",
        "daily": "temperature_2m_min,temperature_2m_max,precipitation_sum,wind_speed_10m_max",
        "timezone": "auto",
        "forecast_days": 2,
    }
    try:
        response = requests.get(OPEN_METEO_URL, params=params, timeout=timeout_sec)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001 - external HTTP errors are summarized.
        return WeatherResult(
            available=False,
            source="open-meteo",
            current={},
            daily={},
            error=type(exc).__name__,
        )

    current = payload.get("current") or {}
    daily = payload.get("daily") or {}
    return WeatherResult(
        available=bool(current or daily),
        source="open-meteo",
        current=current if isinstance(current, dict) else {},
        daily=daily if isinstance(daily, dict) else {},
    )
