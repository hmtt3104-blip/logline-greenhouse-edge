from __future__ import annotations

from typing import Final


G1_ZONE_FIELD_ALIASES: Final[dict[str, str]] = {
    "openStartTemp": "openStartTemp",
    "tempOpen": "openStartTemp",
    "tempStep": "tempStep",
    "closeHysteresis": "closeHysteresis",
    "hystClose": "closeHysteresis",
    "maxTemp": "maxTemp",
    "maxTempCap": "maxTemp",
}

G1_SYSTEM_FIELD_ALIASES: Final[dict[str, str]] = {
    "dhtReadMs": "dhtReadMs",
    "sensorMs": "dhtReadMs",
    "moveMs": "moveMs",
    "pauseMs": "pauseMs",
    "startupCloseMs": "startupCloseMs",
    "initCloseMs": "startupCloseMs",
    "switchMs": "switchMs",
    "extraCloseMs": "extraCloseMs",
    "fullTravelMs": "fullTravelMs",
    "enableWindAlarm": "enableWindAlarm",
    "enableWind": "enableWindAlarm",
    "windAlarmThreshold": "windAlarmThreshold",
    "enableRainAlarm": "enableRainAlarm",
    "enableRain": "enableRainAlarm",
    "rainAlarmThreshold": "rainAlarmThreshold",
    "enableWaterMonitor": "enableWaterMonitor",
    "enableWater": "enableWaterMonitor",
}

G1_SERVICE_FIELD_ALIASES: Final[dict[str, str]] = {
    "serviceMotorMs": "serviceMotorMs",
}

G1_BOOLEAN_FIELDS: Final[frozenset[str]] = frozenset(
    {"enableWindAlarm", "enableRainAlarm", "enableWaterMonitor"}
)
G1_INTEGER_FIELDS: Final[frozenset[str]] = frozenset(
    {"windAlarmThreshold", "rainAlarmThreshold"}
)
G1_REQUEST_METADATA_FIELDS: Final[frozenset[str]] = frozenset({"android_action"})

# The active Waveshare S3 firmware compiles these sensor inputs out.
G1_CAPABILITIES: Final[dict[str, bool]] = {
    "windControl": False,
    "rainControl": False,
    "waterControl": False,
}


def g1_scope_and_aliases(target: str) -> tuple[str, dict[str, str]]:
    if target == "g1.zone1":
        return "z1", G1_ZONE_FIELD_ALIASES
    if target == "g1.zone2":
        return "z2", G1_ZONE_FIELD_ALIASES
    if target == "g1.system":
        return "global", G1_SYSTEM_FIELD_ALIASES
    if target == "g1.service_motor":
        return "serviceMotor", G1_SERVICE_FIELD_ALIASES
    raise ValueError(f"Unsupported G1 settings target: {target}")


def map_g1_params_to_wire(target: str, params: dict[str, object]) -> tuple[str, dict[str, object]]:
    scope, aliases = g1_scope_and_aliases(target)
    unsupported = sorted(
        key
        for key, value in params.items()
        if value is not None and key not in aliases and key not in G1_REQUEST_METADATA_FIELDS
    )
    if unsupported:
        raise ValueError(f"Unsupported G1 config params for {target}: {','.join(unsupported)}")

    wire_params: dict[str, object] = {}
    for key, value in params.items():
        if value is None or key in G1_REQUEST_METADATA_FIELDS:
            continue
        wire_key = aliases[key]
        if wire_key in wire_params and wire_params[wire_key] != value:
            raise ValueError(f"Conflicting G1 config aliases for {wire_key}")
        wire_params[wire_key] = value

    if not wire_params:
        raise ValueError(f"No supported config params for {target}")
    return scope, wire_params
