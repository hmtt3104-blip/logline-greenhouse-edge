from __future__ import annotations

import json
from typing import Any

from .advisor_config import AdvisorConfig

NO_CRITICAL_RISK_SUMMARY = "Критичних кліматичних ризиків не виявлено."


def _normalize_openai_text(parsed: dict[str, Any]) -> None:
    summary = parsed.get("summary")
    if isinstance(summary, str):
        parsed["summary"] = summary.replace(
            "Критичних кліматичних ризиків за правилами V1 не виявлено.",
            NO_CRITICAL_RISK_SUMMARY,
        )


def maybe_generate_openai_report(
    config: AdvisorConfig,
    snapshot: dict[str, Any],
    fallback_report: dict[str, Any],
) -> dict[str, Any]:
    report = dict(fallback_report)
    report["openai_enabled"] = bool(config.openai_enabled)
    if not config.openai_enabled:
        return report

    try:
        from openai import OpenAI
    except Exception as exc:  # noqa: BLE001 - optional dependency.
        report["openai_enabled"] = False
        report["openai_error"] = f"openai_unavailable:{type(exc).__name__}"
        return report

    try:
        client = OpenAI()
        response = client.responses.create(
            model=config.openai_model,
            input=[
                {
                    "role": "system",
                    "content": (
                        "Ти кліматичний радник для теплиці з огірками. "
                        "Відповідай українською мовою. Пиши коротко, практично "
                        "і тільки за наданими даними. Не вигадуй показники. "
                        "Не давай команд керування ESP, OPEN або CLOSE; лише "
                        "пояснюй ризики та радь оператору, що перевірити. "
                        "Якщо критичних ризиків немає, напиши: "
                        f"{NO_CRITICAL_RISK_SUMMARY} "
                        "Не копіюй у OpenAI-звіт формулювання 'за правилами V1'; "
                        "це тільки fallback для rule-based режиму. "
                        "Поверни компактний JSON з severity, summary, findings, "
                        "warnings і recommendations. Усі людські тексти мають "
                        "бути українською."
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {"snapshot": snapshot, "rules": fallback_report},
                        ensure_ascii=True,
                        sort_keys=True,
                    ),
                },
            ],
            text={
                "format": {
                    "type": "json_schema",
                    "name": "greenhouse_climate_advice",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "severity": {"type": "string"},
                            "summary": {"type": "string"},
                            "findings": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "warnings": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "recommendations": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                        },
                        "required": [
                            "severity",
                            "summary",
                            "findings",
                            "warnings",
                            "recommendations",
                        ],
                    },
                }
            },
        )
        parsed = json.loads(response.output_text)
    except Exception as exc:  # noqa: BLE001 - report short operational error only.
        report["openai_error"] = type(exc).__name__
        return report

    if isinstance(parsed, dict):
        _normalize_openai_text(parsed)
        parsed["source"] = "openai"
        parsed["openai_enabled"] = True
        parsed["openai_model"] = config.openai_model
        parsed["weather_available"] = fallback_report.get("weather_available", False)
        parsed["greenhouse_state_available"] = fallback_report.get(
            "greenhouse_state_available", False
        )
        return parsed
    report["openai_error"] = "invalid_response"
    return report
