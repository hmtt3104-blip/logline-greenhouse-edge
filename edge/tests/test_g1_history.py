from __future__ import annotations

from datetime import datetime, timedelta, timezone

from greenhouse_bridge.config import BridgeConfig
from greenhouse_bridge.firebase_sync import FirebaseSync
from greenhouse_bridge.g1_history import (
    bucket_epoch_ms,
    build_g1_history_payload,
    has_temperature_measurement,
    is_fresh_g1_state,
)
from greenhouse_bridge.models import Greenhouse1State, ZoneState


def _config() -> BridgeConfig:
    return BridgeConfig(
        telegram_bot_token="test",
        telegram_chat_id="test",
        mqtt_host="localhost",
        mqtt_port=1883,
        firebase_enabled=True,
        g1_history_enabled=True,
        g1_history_interval_sec=300,
        g1_history_retention_days=35,
    )


def test_build_g1_history_payload_contains_real_two_zone_values() -> None:
    state = Greenhouse1State(
        ts="2026-09-24T05:00:00+00:00",
        mode="AUTO",
        alarm="NORMAL",
        zone1=ZoneState(temp=21.4, humidity=73.2, level=18.0, state="PAUSE"),
        zone2=ZoneState(temp=20.8, humidity=75.1, level=12.0, state="PAUSE"),
    )

    payload = build_g1_history_payload(
        state,
        sampled_at="2026-09-24T05:00:02+00:00",
        sampled_at_epoch_ms=1_790_226_002_000,
        bucket_start_epoch_ms=1_790_226_000_000,
        source="bridge-test",
    )

    assert payload["greenhouse_id"] == "g1"
    assert payload["zone1"] == {
        "temperature_c": 21.4,
        "humidity_pct": 73.2,
        "level_pct": 18.0,
        "state": "PAUSE",
    }
    assert payload["zone2"]["temperature_c"] == 20.8
    assert payload["mode"] == "AUTO"
    assert has_temperature_measurement(payload)


def test_history_payload_omits_invalid_numbers() -> None:
    payload = build_g1_history_payload(
        Greenhouse1State(
            zone1=ZoneState(temp=float("nan"), humidity=float("inf")),
            zone2=ZoneState(temp=None),
        ),
        sampled_at="2026-09-24T05:00:00+00:00",
        sampled_at_epoch_ms=1_790_226_000_000,
        bucket_start_epoch_ms=1_790_226_000_000,
        source="bridge-test",
    )

    assert payload["zone1"] == {}
    assert payload["zone2"] == {}
    assert not has_temperature_measurement(payload)


def test_freshness_requires_recent_controller_timestamp() -> None:
    now = datetime(2026, 9, 24, 5, 1, tzinfo=timezone.utc)
    fresh = Greenhouse1State(ts=(now - timedelta(seconds=20)).isoformat())
    stale = Greenhouse1State(ts=(now - timedelta(seconds=61)).isoformat())

    assert is_fresh_g1_state(fresh, now=now, max_age_sec=60)
    assert not is_fresh_g1_state(stale, now=now, max_age_sec=60)
    assert not is_fresh_g1_state(Greenhouse1State(), now=now, max_age_sec=60)


def test_bucket_epoch_ms_aligns_to_five_minutes() -> None:
    assert bucket_epoch_ms(1_790_226_179_999, 300) == 1_790_226_000_000


class _FakeChild:
    def __init__(self, storage: dict[str, object], key: str) -> None:
        self.storage = storage
        self.key = key

    def set(self, value: object) -> None:
        self.storage[self.key] = value


class _FakeQuery:
    def __init__(self, storage: dict[str, object]) -> None:
        self.storage = storage
        self.last_key = ""

    def end_at(self, key: str) -> "_FakeQuery":
        self.last_key = key
        return self

    def get(self) -> dict[str, object]:
        return {key: value for key, value in self.storage.items() if key <= self.last_key}


class _FakeReference:
    def __init__(self) -> None:
        self.storage: dict[str, object] = {}

    def child(self, key: str) -> _FakeChild:
        return _FakeChild(self.storage, key)

    def order_by_key(self) -> _FakeQuery:
        return _FakeQuery(self.storage)

    def update(self, values: dict[str, object]) -> None:
        for key, value in values.items():
            if value is None:
                self.storage.pop(key, None)
            else:
                self.storage[key] = value


def _sync_with_fake_reference(reference: _FakeReference) -> FirebaseSync:
    sync = FirebaseSync.__new__(FirebaseSync)
    sync.config = _config()
    sync.enabled = True
    sync._g1_history_ref = reference
    return sync


def test_firebase_history_writer_uses_stable_bucket_key() -> None:
    reference = _FakeReference()
    sync = _sync_with_fake_reference(reference)

    key = sync.publish_g1_history_sample(
        Greenhouse1State(zone1=ZoneState(temp=19.5)),
        sampled_at="2026-09-24T05:02:59+00:00",
        sampled_at_epoch_ms=1_790_226_179_999,
    )

    assert key == "1790226000000"
    assert reference.storage[key]["zone1"]["temperature_c"] == 19.5


def test_cleanup_removes_only_expired_numeric_sample_keys() -> None:
    reference = _FakeReference()
    reference.storage.update(
        {
            "0000000001000": {"value": "old"},
            "0000000002000": {"value": "keep"},
            "metadata": {"value": "keep"},
        }
    )
    sync = _sync_with_fake_reference(reference)

    deleted = sync.delete_g1_history_before(2_000)

    assert deleted == 1
    assert "0000000001000" not in reference.storage
    assert "0000000002000" in reference.storage
    assert "metadata" in reference.storage
