from __future__ import annotations

from typing import Any


def _collect_temperatures(greenhouses: dict[str, Any]) -> list[float]:
    temps: list[float] = []
    for value in greenhouses.values():
        if not isinstance(value, dict):
            continue
        if isinstance(value.get("temp"), (int, float)):
            temps.append(float(value["temp"]))
        for zone_name in ("zone1", "zone2", "sensor1", "sensor2", "outside"):
            zone = value.get(zone_name)
            if isinstance(zone, dict) and isinstance(zone.get("temp"), (int, float)):
                temps.append(float(zone["temp"]))
    return temps


def _current_weather_value(weather: dict[str, Any], key: str) -> float | None:
    current = weather.get("current")
    if not isinstance(current, dict):
        return None
    value = current.get(key)
    if isinstance(value, (int, float)):
        return float(value)
    return None


def evaluate_rules(snapshot: dict[str, Any]) -> dict[str, Any]:
    weather = snapshot.get("weather") if isinstance(snapshot.get("weather"), dict) else {}
    state = (
        snapshot.get("greenhouse_state")
        if isinstance(snapshot.get("greenhouse_state"), dict)
        else {}
    )
    greenhouses = state.get("greenhouses") if isinstance(state.get("greenhouses"), dict) else {}
    temps = _collect_temperatures(greenhouses)
    weather_available = bool(weather.get("available"))
    greenhouse_state_available = bool(state.get("available"))

    recommendations: list[str] = []
    findings: list[str] = []
    warnings: list[str] = []
    risk_flags: list[str] = []

    if not greenhouse_state_available:
        warnings.append("Телеметрія теплиць недоступна.")
        recommendations.append("Залиште радник у режимі спостереження і перевірте надходження даних.")
    elif temps:
        max_temp = max(temps)
        min_temp = min(temps)
        if max_temp >= 32:
            risk_flags.append("heat")
            findings.append("Виявлено високу температуру в теплиці.")
            recommendations.append("Перевірте провітрювання, затінення і фактичний стан кватирок.")
        elif max_temp >= 28:
            findings.append("Температура в теплиці підвищена.")
            recommendations.append("Слідкуйте за наступними показниками і тримайте провітрювання напоготові.")
        if min_temp <= 8:
            risk_flags.append("cold")
            findings.append("Виявлено низьку температуру в теплиці.")
            recommendations.append("Уникайте зайвого вечірнього провітрювання і перевірте укриття.")
    else:
        warnings.append("Телеметрія є, але в ній немає температурних полів для оцінки.")
        recommendations.append("Перевірте формат телеметрії перед кліматичним аналізом.")

    wind_speed = _current_weather_value(weather, "wind_speed_10m")
    rain = _current_weather_value(weather, "rain")
    precipitation = _current_weather_value(weather, "precipitation")
    if weather_available and wind_speed is not None and wind_speed >= 12:
        risk_flags.append("wind")
        warnings.append("Вітер посилений.")
        recommendations.append("Не ухвалюйте автоматичних рішень на відкривання без перевірки умов на місці.")
    if weather_available and ((rain or 0) > 0 or (precipitation or 0) > 0):
        risk_flags.append("rain")
        findings.append("За погодою є опади.")
        recommendations.append("Тримайте погодозалежні дії під ручним контролем оператора.")
    if not weather_available:
        warnings.append("Прогноз погоди недоступний.")
        recommendations.append("Використовуйте тільки телеметрію теплиці та правила V1.")

    if not recommendations:
        recommendations.append("Критичних кліматичних ризиків за правилами V1 не виявлено.")

    severity = "watch"
    if {"heat", "cold", "wind"} & set(risk_flags):
        severity = "alert"
    elif risk_flags:
        severity = "caution"

    return {
        "source": "rules",
        "mode": snapshot.get("mode"),
        "severity": severity,
        "summary": recommendations[0],
        "weather_available": weather_available,
        "greenhouse_state_available": greenhouse_state_available,
        "risk_flags": sorted(set(risk_flags)),
        "findings": findings[:5],
        "warnings": warnings[:5],
        "recommendations": recommendations[:5],
    }
