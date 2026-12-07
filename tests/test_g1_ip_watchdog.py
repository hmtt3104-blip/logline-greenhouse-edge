from __future__ import annotations

import importlib.util
from pathlib import Path


SCRIPT = Path(__file__).parents[1] / "scripts" / "g1_ip_watchdog.py"
SPEC = importlib.util.spec_from_file_location("g1_ip_watchdog", SCRIPT)
assert SPEC and SPEC.loader
watchdog = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(watchdog)


def test_normalize_mac() -> None:
    assert watchdog.normalize_mac("B8-F8-62-D0-97-CC") == "b8:f8:62:d0:97:cc"


def test_g1_status_requires_two_zone_settings_signature() -> None:
    valid = {
        "z1State": "PAUSE",
        "z2State": "PAUSE",
        "cfgMoveMs": 10000,
        "cfgFullTravelMs": 120000,
        "settingsSchemaVersion": 1,
    }
    assert watchdog.is_g1_status(valid)
    assert not watchdog.is_g1_status({"state": "PAUSE", "temp": 20.0})


def test_replace_existing_env_value_preserves_other_lines() -> None:
    source = "KEEP=secret\nGREENHOUSE_BRIDGE_GREENHOUSE1_BASE_URL=http://192.168.0.126\nOTHER=yes\n"
    result, changed = watchdog.replace_env_value(
        source,
        watchdog.BRIDGE_KEY,
        "http://192.168.0.107",
    )
    assert changed
    assert "KEEP=secret" in result
    assert "OTHER=yes" in result
    assert "GREENHOUSE_BRIDGE_GREENHOUSE1_BASE_URL=http://192.168.0.107" in result
    assert "192.168.0.126" not in result


def test_replace_missing_env_value_appends_it() -> None:
    result, changed = watchdog.replace_env_value("KEEP=yes", watchdog.LOGGER_KEY, "http://192.168.0.107")
    assert changed
    assert result == "KEEP=yes\nDUALZONE_LOGGER_BASE_URL=http://192.168.0.107\n"


def test_ip_from_url_accepts_only_literal_http_ipv4() -> None:
    assert watchdog.ip_from_url("http://192.168.0.107") == "192.168.0.107"
    assert watchdog.ip_from_url("https://192.168.0.107:443/") == "192.168.0.107"
    assert watchdog.ip_from_url("http://greenhouse.local") is None
