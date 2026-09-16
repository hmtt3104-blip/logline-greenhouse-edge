from __future__ import annotations

import re
from math import isclose
from urllib.parse import urljoin
from urllib.request import urlopen

from .config import BridgeConfig
from .g1_settings_contract import (
    G1_BOOLEAN_FIELDS,
    G1_CAPABILITIES,
    G1_INTEGER_FIELDS,
    map_g1_params_to_wire,
)
from .models import (
    DeviceConfigSnapshot,
    Greenhouse1ConfigState,
    Greenhouse1SystemConfigState,
    Greenhouse2ConfigState,
    ZoneConfigState,
)
from .state_store import StateStore


G2_REQUEST_METADATA_FIELDS = frozenset({"android_action"})


class DeviceConfigHttpClient:
    """Fetch current editable config values from the ESP32 web UI."""

    _FORM_RE = re.compile(
        r"<form[^>]+method='POST'[^>]+action='/config'[^>]*>(?P<body>.*?)</form>",
        re.IGNORECASE | re.DOTALL,
    )
    _INPUT_RE = re.compile(
        r"<input[^>]+name='(?P<name>[^']+)'[^>]+value='(?P<value>[^']*)'[^>]*>",
        re.IGNORECASE | re.DOTALL,
    )
    _SCOPE_RE = re.compile(
        r"<input[^>]+type='hidden'[^>]+name='scope'[^>]+value='(?P<scope>[^']+)'[^>]*>",
        re.IGNORECASE | re.DOTALL,
    )
    _SELECT_RE = re.compile(
        r"<select[^>]+name='(?P<name>[^']+)'[^>]*>(?P<body>.*?)</select>",
        re.IGNORECASE | re.DOTALL,
    )
    _SELECTED_OPTION_RE = re.compile(
        r"<option[^>]+value='(?P<value>[^']*)'[^>]*selected[^>]*>",
        re.IGNORECASE | re.DOTALL,
    )

    def __init__(self, config: BridgeConfig, state_store: StateStore, timeout_sec: float) -> None:
        self.config = config
        self.state_store = state_store
        self.timeout_sec = timeout_sec

    def fetch_snapshot(self, now_iso: str) -> DeviceConfigSnapshot:
        return DeviceConfigSnapshot(
            ts=now_iso,
            g1=self._fetch_g1(),
            g2=self._fetch_g2(),
        )

    def fetch_g1(self) -> Greenhouse1ConfigState:
        """Read G1 settings from the currently discovered live router only."""
        return self._fetch_g1()

    def fetch_g2(self) -> Greenhouse2ConfigState:
        """Read G2 settings from the currently discovered live router only."""
        return self._fetch_g2()

    def _fetch_g1(self) -> Greenhouse1ConfigState:
        html = self._fetch_root_html(self._require_live_g1_router_url())
        forms = self._extract_forms(html)
        return self._parse_g1_forms(forms)

    def _parse_g1_forms(self, forms: dict[str, dict[str, str]]) -> Greenhouse1ConfigState:
        return Greenhouse1ConfigState(
            zone1=self._parse_zone_config(forms.get("z1", {})),
            zone2=self._parse_zone_config(forms.get("z2", {})),
            system=self._parse_g1_system_config(forms.get("global", {})),
            service_motor_sec=self._as_float(forms.get("serviceMotor", {}).get("serviceMotorMs")),
        )

    def _fetch_g2(self) -> Greenhouse2ConfigState:
        html = self._fetch_root_html(self._require_live_g2_router_url())
        return self._parse_g2_html(html)

    def _parse_g2_html(self, html: str) -> Greenhouse2ConfigState:
        fields = next(iter(self._extract_forms(html).values()), {})
        return Greenhouse2ConfigState(
            temp_open=self._as_float(fields.get("tempOpen")),
            temp_step=self._as_float(fields.get("tempStep")),
            hyst_close=self._as_float(fields.get("hystClose")),
            max_temp_cap=self._as_float(fields.get("maxTempCap")),
            sensor_sec=self._as_float(fields.get("sensorMs")),
            move_sec=self._as_float(fields.get("moveMs")),
            pause_sec=self._as_float(fields.get("pauseMs")),
            init_close_sec=self._as_float(fields.get("initCloseMs")),
            switch_sec=self._as_float(fields.get("switchMs")),
            extra_close_sec=self._as_float(fields.get("extraCloseMs")),
        )

    def _fetch_root_html(self, base_url: str | None) -> str:
        root_url = urljoin(self._normalize_base_url(base_url), "")
        with urlopen(root_url, timeout=self.timeout_sec) as response:
            return response.read().decode("utf-8", errors="replace")

    def _extract_forms(self, html: str) -> dict[str, dict[str, str]]:
        result: dict[str, dict[str, str]] = {}
        forms = list(self._FORM_RE.finditer(html))
        for index, match in enumerate(forms):
            body = match.group("body")
            scope_match = self._SCOPE_RE.search(body)
            scope = scope_match.group("scope") if scope_match else f"form_{index}"
            fields = {
                input_match.group("name"): input_match.group("value")
                for input_match in self._INPUT_RE.finditer(body)
                if input_match.group("name") != "scope"
            }
            for select_match in self._SELECT_RE.finditer(body):
                selected_match = self._SELECTED_OPTION_RE.search(select_match.group("body"))
                if selected_match:
                    fields[select_match.group("name")] = selected_match.group("value")
            result[scope] = fields
        return result

    def _parse_zone_config(self, fields: dict[str, str]) -> ZoneConfigState:
        return ZoneConfigState(
            temp_open=self._as_float(fields.get("openStartTemp")),
            temp_step=self._as_float(fields.get("tempStep")),
            hyst_close=self._as_float(fields.get("closeHysteresis")),
            max_temp_cap=self._as_float(fields.get("maxTemp")),
        )

    def _parse_g1_system_config(self, fields: dict[str, str]) -> Greenhouse1SystemConfigState:
        return Greenhouse1SystemConfigState(
            sensor_sec=self._as_float(fields.get("dhtReadMs")),
            move_sec=self._as_float(fields.get("moveMs")),
            pause_sec=self._as_float(fields.get("pauseMs")),
            init_close_sec=self._as_float(fields.get("startupCloseMs")),
            switch_sec=self._as_float(fields.get("switchMs")),
            extra_close_sec=self._as_float(fields.get("extraCloseMs")),
            full_travel_sec=self._as_float(fields.get("fullTravelMs")),
            wind_enabled=self._as_bool(fields.get("enableWindAlarm")),
            wind_alarm_threshold_adc=self._as_int(fields.get("windAlarmThreshold")),
            rain_enabled=self._as_bool(fields.get("enableRainAlarm")),
            rain_alarm_threshold_adc=self._as_int(fields.get("rainAlarmThreshold")),
            water_enabled=self._as_bool(fields.get("enableWaterMonitor")),
        )

    def verify_g1_update(self, target: str, params: dict[str, object]) -> dict[str, object]:
        scope, expected = map_g1_params_to_wire(target, params)
        html = self._fetch_root_html(self._require_live_g1_router_url())
        fields = self._extract_forms(html).get(scope)
        if fields is None:
            raise ValueError(f"G1 settings read-back missing scope: {scope}")

        verified: dict[str, object] = {}
        mismatches: list[str] = []
        for field, requested in expected.items():
            actual_raw = fields.get(field)
            if actual_raw is None:
                mismatches.append(f"{field}=missing")
                continue
            if field in G1_BOOLEAN_FIELDS:
                requested_value = self._as_requested_bool(requested)
                actual_value: object = self._as_bool(actual_raw)
                matches = actual_value == requested_value
            elif field in G1_INTEGER_FIELDS:
                requested_value = int(float(str(requested).replace(",", ".")))
                actual_value = self._as_int(actual_raw)
                matches = actual_value == requested_value
            else:
                requested_value = float(str(requested).replace(",", "."))
                actual_value = self._as_float(actual_raw)
                matches = actual_value is not None and isclose(
                    actual_value,
                    requested_value,
                    rel_tol=1e-6,
                    abs_tol=1e-3,
                )
            if not matches:
                mismatches.append(f"{field}:requested={requested_value},effective={actual_value}")
            else:
                verified[field] = actual_value

        if mismatches:
            raise ValueError(f"G1 settings read-back mismatch: {';'.join(mismatches)}")
        return verified

    def verify_g2_update(self, params: dict[str, object]) -> dict[str, object]:
        allowed = {
            "tempOpen",
            "tempStep",
            "hystClose",
            "maxTempCap",
            "sensorMs",
            "moveMs",
            "pauseMs",
            "initCloseMs",
            "switchMs",
            "extraCloseMs",
        }
        requested = {key: value for key, value in params.items() if key in allowed and value is not None}
        unsupported = sorted(
            key
            for key, value in params.items()
            if value is not None
            and key not in allowed
            and key not in G2_REQUEST_METADATA_FIELDS
        )
        if unsupported:
            raise ValueError(f"Unsupported G2 config params: {','.join(unsupported)}")
        if not requested:
            raise ValueError("No supported G2 config params")

        effective = self._fetch_g2()
        values = {
            "tempOpen": effective.temp_open,
            "tempStep": effective.temp_step,
            "hystClose": effective.hyst_close,
            "maxTempCap": effective.max_temp_cap,
            "sensorMs": effective.sensor_sec,
            "moveMs": effective.move_sec,
            "pauseMs": effective.pause_sec,
            "initCloseMs": effective.init_close_sec,
            "switchMs": effective.switch_sec,
            "extraCloseMs": effective.extra_close_sec,
        }
        verified: dict[str, object] = {}
        mismatches: list[str] = []
        for key, requested_raw in requested.items():
            requested_value = float(str(requested_raw).replace(",", "."))
            actual_value = values[key]
            if actual_value is None or not isclose(
                actual_value,
                requested_value,
                rel_tol=1e-6,
                abs_tol=1e-3,
            ):
                mismatches.append(
                    f"{key}:requested={requested_value},effective={actual_value}"
                )
            else:
                verified[key] = actual_value
        if mismatches:
            raise ValueError(f"G2 settings read-back mismatch: {';'.join(mismatches)}")
        return verified

    @staticmethod
    def g1_capabilities() -> dict[str, bool]:
        return dict(G1_CAPABILITIES)

    def _require_live_g1_router_url(self) -> str:
        router_url = self.state_store.g1.router_url
        if not router_url:
            raise ValueError("G1 settings require live router_url; configured fallback is disabled")
        return router_url

    def _require_live_g2_router_url(self) -> str:
        router_url = self.state_store.g2.router_url
        if not router_url:
            raise ValueError("G2 settings require live router_url; configured fallback is disabled")
        return router_url

    @staticmethod
    def _normalize_base_url(value: str | None) -> str:
        if not value:
            raise ValueError("Missing greenhouse base URL for config fetch")
        base_url = value.strip()
        if not base_url.startswith(("http://", "https://")):
            base_url = f"http://{base_url}"
        if not base_url.endswith("/"):
            base_url = f"{base_url}/"
        return base_url

    @staticmethod
    def _as_float(value: str | None) -> float | None:
        if value is None or value == "":
            return None
        try:
            return float(value.replace(",", "."))
        except ValueError:
            return None

    @staticmethod
    def _as_int(value: str | None) -> int | None:
        if value is None or value == "":
            return None
        try:
            return int(value)
        except ValueError:
            return None

    @staticmethod
    def _as_bool(value: str | None) -> bool | None:
        if value is None:
            return None
        return value in {"1", "true", "True", "yes", "on"}

    @staticmethod
    def _as_requested_bool(value: object) -> bool:
        if isinstance(value, bool):
            return value
        return str(value) in {"1", "true", "True", "yes", "on"}
