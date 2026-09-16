from __future__ import annotations

import os
from dataclasses import dataclass


def _bool_env(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "y"}


def _float_env(name: str) -> float | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    return float(raw)


@dataclass(frozen=True, slots=True)
class AdvisorConfig:
    dry_run: bool
    firebase_enabled: bool
    openai_enabled: bool
    latitude: float | None
    longitude: float | None
    weather_timeout_sec: float
    firebase_database_url: str
    firebase_service_account_json: str
    firebase_g1_state_path: str
    firebase_g2_state_path: str
    firebase_t3_state_path: str
    firebase_reports_path: str
    openai_model: str

    @classmethod
    def from_env(cls, prefix: str = "GREENHOUSE_ADVISOR_") -> "AdvisorConfig":
        return cls(
            dry_run=_bool_env(os.getenv(f"{prefix}DRY_RUN"), default=True),
            firebase_enabled=_bool_env(os.getenv(f"{prefix}FIREBASE_ENABLED"), default=False),
            openai_enabled=_bool_env(os.getenv(f"{prefix}OPENAI_ENABLED"), default=False),
            latitude=_float_env(f"{prefix}LATITUDE"),
            longitude=_float_env(f"{prefix}LONGITUDE"),
            weather_timeout_sec=float(os.getenv(f"{prefix}WEATHER_TIMEOUT_SEC", "8")),
            firebase_database_url=os.getenv(f"{prefix}FIREBASE_DATABASE_URL", "").strip(),
            firebase_service_account_json=os.getenv(
                f"{prefix}FIREBASE_SERVICE_ACCOUNT_JSON", ""
            ).strip(),
            firebase_g1_state_path=os.getenv(
                f"{prefix}FIREBASE_G1_STATE_PATH", "greenhouses/g1/state"
            ).strip(),
            firebase_g2_state_path=os.getenv(
                f"{prefix}FIREBASE_G2_STATE_PATH", "greenhouses/g2/state"
            ).strip(),
            firebase_t3_state_path=os.getenv(
                f"{prefix}FIREBASE_T3_STATE_PATH", "greenhouses/t3/state"
            ).strip(),
            firebase_reports_path=os.getenv(
                f"{prefix}FIREBASE_REPORTS_PATH", "greenhouses/advisor/reports"
            ).strip(),
            openai_model=os.getenv(f"{prefix}OPENAI_MODEL", "gpt-4.1-mini").strip(),
        )

    @property
    def has_coordinates(self) -> bool:
        return self.latitude is not None and self.longitude is not None

    @property
    def firebase_read_ready(self) -> bool:
        return bool(self.firebase_database_url and self.firebase_service_account_json)

    @property
    def firebase_write_enabled(self) -> bool:
        return self.firebase_enabled and not self.dry_run
