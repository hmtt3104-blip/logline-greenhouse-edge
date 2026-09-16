from __future__ import annotations

import argparse
import json
from typing import Any

from .advisor_config import AdvisorConfig
from .advisor_firebase import read_greenhouse_state, write_advisor_report
from .advisor_rules import evaluate_rules
from .advisor_snapshot import build_snapshot
from .openai_advisor import maybe_generate_openai_report
from .weather_client import fetch_weather


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Кліматичний радник теплиці V1")
    parser.add_argument("--mode", default="evening", choices=("morning", "noon", "evening"))
    parser.add_argument("--once", action="store_true", help="Запустити один цикл радника")
    return parser


def run_once(mode: str) -> dict[str, Any]:
    config = AdvisorConfig.from_env()
    weather = fetch_weather(
        config.latitude,
        config.longitude,
        timeout_sec=config.weather_timeout_sec,
    ).as_dict()
    greenhouse_state, firebase_read_error = read_greenhouse_state(config)
    snapshot = build_snapshot(
        mode=mode,
        weather=weather,
        greenhouse_state=greenhouse_state,
    )
    rules_report = evaluate_rules(snapshot)
    report = maybe_generate_openai_report(config, snapshot, rules_report)
    firebase_written, firebase_write_error = write_advisor_report(config, report)

    summary: dict[str, Any] = {
        "mode": mode,
        "dry_run": config.dry_run,
        "firebase_written": firebase_written,
        "openai_enabled": bool(report.get("openai_enabled", config.openai_enabled)),
        "report": {
            "source": report.get("source"),
            "severity": report.get("severity"),
        },
        "weather_available": bool(report.get("weather_available")),
        "greenhouse_state_available": bool(report.get("greenhouse_state_available")),
    }
    if weather.get("error"):
        summary["weather_error"] = weather["error"]
    if firebase_read_error:
        summary["firebase_read_error"] = firebase_read_error
    if firebase_write_error:
        summary["firebase_write_status"] = firebase_write_error
    if report.get("openai_error"):
        summary["openai_error"] = report["openai_error"]
    return summary


def main() -> int:
    args = _parser().parse_args()
    summary = run_once(args.mode)
    print(json.dumps(summary, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
