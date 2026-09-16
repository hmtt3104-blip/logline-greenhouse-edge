from greenhouse_bridge.advisor_config import AdvisorConfig
from greenhouse_bridge.advisor_firebase import write_advisor_report
from greenhouse_bridge.advisor_rules import evaluate_rules
from greenhouse_bridge.advisor_snapshot import build_snapshot


def test_rules_handle_empty_snapshot():
    snapshot = build_snapshot(mode="evening", weather={"available": False}, greenhouse_state=None)
    report = evaluate_rules(snapshot)
    assert report["source"] == "rules"
    assert report["weather_available"] is False
    assert report["greenhouse_state_available"] is False


def test_rules_detect_hot_greenhouse():
    snapshot = build_snapshot(
        mode="evening",
        weather={"available": True, "current": {"wind_speed_10m": 2}},
        greenhouse_state={"g2": {"temp": 33.2, "humidity": 55}},
    )
    report = evaluate_rules(snapshot)
    assert report["severity"] == "alert"
    assert "heat" in report["risk_flags"]


def test_firebase_write_is_guarded_in_dry_run():
    config = AdvisorConfig(
        dry_run=True,
        firebase_enabled=True,
        openai_enabled=False,
        latitude=None,
        longitude=None,
        weather_timeout_sec=1,
        firebase_database_url="https://example.invalid",
        firebase_service_account_json="/tmp/missing.json",
        firebase_g1_state_path="greenhouses/g1/state",
        firebase_g2_state_path="greenhouses/g2/state",
        firebase_t3_state_path="greenhouses/t3/state",
        firebase_reports_path="greenhouses/advisor/reports",
        openai_model="gpt-4.1-mini",
    )
    written, reason = write_advisor_report(config, {"source": "rules"})
    assert written is False
    assert reason == "disabled_or_dry_run"
