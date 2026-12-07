from __future__ import annotations

import json
import re
from urllib.parse import urljoin
from urllib.request import urlopen

from .models import Greenhouse1State, ZoneState


class Greenhouse1HttpClient:
    """Fetch live two-zone greenhouse state from ESP32 `/status`."""

    _NUMBER_RE = re.compile(r"-?\d+(?:[.,]\d+)?")

    def __init__(self, base_url: str, timeout_sec: float) -> None:
        self.base_url = base_url.strip()
        self.timeout_sec = timeout_sec

    @property
    def enabled(self) -> bool:
        return bool(self.base_url)

    def refresh(self, previous: Greenhouse1State, now_iso: str) -> Greenhouse1State:
        endpoint = self._normalize_base_url(previous.router_url or self.base_url)
        try:
            payload = self._fetch_status(endpoint)
            router_url = self._as_text(payload.get("routerUrl")) or endpoint.rstrip("/")
        except (OSError, ValueError, RuntimeError):
            configured_endpoint = self._normalize_base_url(self.base_url) if self.base_url else None
            if configured_endpoint is None or configured_endpoint == endpoint:
                raise
            # The IP watchdog keeps the configured address current. Confirm the
            # two-zone status before replacing a stale address from telemetry.
            payload = self._fetch_status(configured_endpoint)
            if not {"z1State", "z2State"}.issubset(payload):
                raise RuntimeError("Configured endpoint did not return G1 status")
            router_url = configured_endpoint.rstrip("/")

        router_status = self._as_text(payload.get("routerBanner"))
        if router_status is None:
            router_status = "Wi-Fi OK" if self._as_bool(payload.get("routerConnected")) else "offline"

        return Greenhouse1State(
            ts=now_iso,
            mode=self._as_text(payload.get("mode")),
            alarm=self._as_text(payload.get("alarm")),
            water=self._as_text(payload.get("water")),
            shade_state=self._as_text(payload.get("auxState")) or self._as_text(payload.get("shadeState")),
            router_status=router_status,
            router_url=router_url,
            wifi_rssi=self._as_int(payload.get("wifiRssi")),
            reset_reason=self._as_text(payload.get("resetReason")),
            wifi_disconnect_reason=self._as_text(payload.get("wifiLastDisconnect")),
            wind=self._as_scalar(payload.get("wind")),
            rain=self._as_scalar(payload.get("rain")),
            zone1=self._parse_zone(payload, prefix="z1", previous=previous.zone1),
            zone2=self._parse_zone(payload, prefix="z2", previous=previous.zone2),
        )

    def _fetch_status(self, endpoint: str) -> dict[str, object]:
        with urlopen(urljoin(endpoint, "status"), timeout=self.timeout_sec) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
        if not isinstance(payload, dict):
            raise RuntimeError("Unexpected /status payload")
        return payload

    def _parse_zone(
        self,
        payload: dict[str, object],
        prefix: str,
        previous: ZoneState,
    ) -> ZoneState:
        temp_raw = payload.get(f"{prefix}TempRaw")
        return ZoneState(
            temp=self._as_float(temp_raw if temp_raw not in (None, "") else payload.get(f"{prefix}Temp")),
            humidity=self._as_float(payload.get(f"{prefix}Hum")),
            level=self._as_float(payload.get(f"{prefix}Level")),
            close_threshold=self._as_float(payload.get(f"{prefix}Close")),
            state=self._as_text(payload.get(f"{prefix}State")),
            # The controller keeps this value until a newer action replaces it.
            # Preserve the previous bridge value if one partial response omits it.
            last_action=self._as_text(payload.get(f"{prefix}Event")) or previous.last_action,
        )

    @classmethod
    def _as_text(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        if not text or text == "--":
            return None
        return text

    @classmethod
    def _as_float(cls, value: object) -> float | None:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        text = str(value).strip()
        if not text or text == "--":
            return None
        match = cls._NUMBER_RE.search(text.replace(",", "."))
        if match is None:
            return None
        try:
            return float(match.group(0).replace(",", "."))
        except ValueError:
            return None

    @classmethod
    def _as_int(cls, value: object) -> int | None:
        parsed = cls._as_float(value)
        if parsed is None:
            return None
        return int(parsed)

    @staticmethod
    def _as_bool(value: object) -> bool:
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    @classmethod
    def _as_scalar(cls, value: object) -> str | int | float | bool | None:
        text = cls._as_text(value)
        if text is None:
            return None
        lowered = text.lower()
        if lowered in {"true", "on", "yes"}:
            return True
        if lowered in {"false", "off", "no"}:
            return False
        try:
            if "." in text or "," in text:
                return float(text.replace(",", "."))
            return int(text)
        except ValueError:
            return text

    @staticmethod
    def _normalize_base_url(value: str | None) -> str:
        if not value:
            raise ValueError("Missing greenhouse1 base URL")
        base_url = value.strip()
        if not base_url.startswith(("http://", "https://")):
            base_url = f"http://{base_url}"
        if not base_url.endswith("/"):
            base_url = f"{base_url}/"
        return base_url
