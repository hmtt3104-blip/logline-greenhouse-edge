from __future__ import annotations

import json
from unittest.mock import call, patch
from urllib.error import URLError

from greenhouse_bridge.crypto import CryptoBox
from greenhouse_bridge.greenhouse1_http import Greenhouse1HttpClient
from greenhouse_bridge.models import Greenhouse1State, ZoneState
from greenhouse_bridge.state_store import StateStore


class _Response:
    def __init__(self, payload: dict[str, object]) -> None:
        self._body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def test_http_refresh_reads_persistent_zone_last_actions() -> None:
    client = Greenhouse1HttpClient("http://greenhouse.local", timeout_sec=1.0)
    payload = {
        "z1State": "ПАУЗА",
        "z1Event": "Крок відкривання завершено",
        "z2State": "ПАУЗА",
        "z2Event": "Дотяжка завершена",
        "routerConnected": True,
    }

    with patch(
        "greenhouse_bridge.greenhouse1_http.urlopen",
        return_value=_Response(payload),
    ):
        refreshed = client.refresh(Greenhouse1State(), "2026-09-14T20:00:00Z")

    assert refreshed.zone1.last_action == "Крок відкривання завершено"
    assert refreshed.zone2.last_action == "Дотяжка завершена"


def test_http_refresh_keeps_last_action_when_partial_payload_omits_it() -> None:
    client = Greenhouse1HttpClient("http://greenhouse.local", timeout_sec=1.0)
    previous = Greenhouse1State(
        zone1=ZoneState(last_action="Повне закриття завершено"),
        zone2=ZoneState(last_action="Крок закривання завершено"),
    )

    with patch(
        "greenhouse_bridge.greenhouse1_http.urlopen",
        return_value=_Response({"routerConnected": True}),
    ):
        refreshed = client.refresh(previous, "2026-09-14T20:01:00Z")

    assert refreshed.zone1.last_action == "Повне закриття завершено"
    assert refreshed.zone2.last_action == "Крок закривання завершено"


def test_http_refresh_recovers_when_previous_router_address_is_unreachable() -> None:
    client = Greenhouse1HttpClient("http://192.0.2.107", timeout_sec=1.0)
    previous = Greenhouse1State(router_url="http://192.0.2.126")
    response = _Response({
        "z1State": "PAUSE",
        "z2State": "PAUSE",
        "z1TempRaw": 8.6,
        "z2TempRaw": 8.8,
        "routerUrl": previous.router_url,
    })

    with patch(
        "greenhouse_bridge.greenhouse1_http.urlopen",
        side_effect=[URLError("No route to host"), response],
    ) as request:
        refreshed = client.refresh(previous, "2026-11-24T14:18:30Z")

    assert request.call_args_list == [
        call("http://192.0.2.126/status", timeout=1.0),
        call("http://192.0.2.107/status", timeout=1.0),
    ]
    assert refreshed.router_url == "http://192.0.2.107"
    assert refreshed.zone1.temp == 8.6
    assert refreshed.zone2.temp == 8.8


def test_compact_zone_carries_last_action() -> None:
    compact = CryptoBox._compact_zone(
        ZoneState(
            temp=18.2,
            humidity=91.0,
            state="ПАУЗА",
            last_action="Крок закривання завершено",
        )
    )

    assert compact == [18.2, 91.0, "ПАУЗА", "Крок закривання завершено"]


def test_mqtt_zone_last_action_updates_active_state() -> None:
    store = StateStore()

    assert store.update_from_topic(
        "greenhouse/example/telemetry/greenhouse1/zone2/last_action",
        "Крок закривання завершено",
    )
    assert store.g1.zone2.last_action == "Крок закривання завершено"
