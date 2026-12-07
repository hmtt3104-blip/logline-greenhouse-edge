"""Native timer and telemetry support for locally enrolled Tuya devices."""

from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import logging
import os
import re
import struct
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Lock
from time import time
from typing import Any

from .tuya_discovery import AddressDiscovery

LOGGER = logging.getLogger(__name__)
DEVICE_ID = re.compile(r"[a-z0-9_-]{1,40}")
ACTIONS = frozenset({"relay_set", "countdown_set", "cycle_set", "cycle_stop"})
CYCLE_ENTRY = struct.Struct(">BBHHHH")
MAC_ADDRESS = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")
OFFLINE_GRACE_MS = 18_000


@dataclass(frozen=True)
class Device:
    alias: str
    name: str
    address: str
    device_id: str
    local_key: str
    version: float
    kind: str
    mac: str | None = None
    sensor_dps: tuple[tuple[str, int], tuple[str, int]] | None = None


def sensor_dp(values: dict[str, Any], name: str) -> tuple[str, int]:
    mapping = values[name]
    if not isinstance(mapping, dict):
        raise ValueError(f"Invalid Tuya sensor mapping for {name}")
    dp = number(mapping, "dp", 1, 255)
    scale = number(mapping, "scale", 0, 4)
    return str(dp), 10 ** scale


@dataclass(frozen=True)
class Cycle:
    enabled: bool
    days: int
    start_minute: int
    end_minute: int
    on_minutes: int
    off_minutes: int


def decode_cycles(value: Any) -> list[tuple[int, Cycle]]:
    if not isinstance(value, str):
        raise ValueError("Розетка не повернула розклад")
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Невідомий формат розкладу розетки") from exc
    if len(raw) % CYCLE_ENTRY.size or len(raw) > 10 * CYCLE_ENTRY.size:
        raise ValueError("Невідомий формат розкладу розетки")
    return [
        (flag >> 1, Cycle(bool(flag & 1), days, start, end, on, off))
        for flag, days, start, end, on, off in CYCLE_ENTRY.iter_unpack(raw)
    ]


def encode_cycles(cycles: list[tuple[int, Cycle]]) -> str:
    return base64.b64encode(b"".join(
        CYCLE_ENTRY.pack((channel << 1) | cycle.enabled, cycle.days, cycle.start_minute,
                         cycle.end_minute, cycle.on_minutes, cycle.off_minutes)
        for channel, cycle in cycles
    )).decode("ascii")


def number(params: dict[str, Any], key: str, minimum: int, maximum: int) -> int:
    value = params.get(key)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"Некоректне значення {key}")
    return value


def cycle_from_params(params: dict[str, Any]) -> Cycle:
    cycle = Cycle(
        True, number(params, "days", 0, 127),
        number(params, "start_minute", 0, 1439), number(params, "end_minute", 0, 1439),
        number(params, "on_minutes", 1, 1440), number(params, "off_minutes", 1, 1440),
    )
    if (cycle.end_minute - cycle.start_minute) % 1440 < 2:
        raise ValueError("Проміжок роботи має тривати щонайменше 2 хвилини")
    if cycle.days == 0 and cycle.end_minute < cycle.start_minute:
        raise ValueError("Для циклу через північ виберіть дні повторення")
    return cycle


def other_timer_active(value: Any, record_size: int) -> bool:
    if value is None:
        return False
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError, binascii.Error):
        return True
    return len(raw) % record_size != 0 or any(flag & 1 for flag in raw[::record_size])


class TuyaDevices:
    def __init__(self, path: Path) -> None:
        import tinytuya

        raw = json.loads(path.read_text(encoding="utf-8"))
        self.devices: dict[str, Device] = {}
        for alias, values in raw["devices"].items():
            if not DEVICE_ID.fullmatch(alias):
                raise ValueError("Invalid Tuya device alias")
            address = ipaddress.IPv4Address(values["address"])
            local_key = values["local_key"]
            kind = values.get("kind", "outlet")
            mac = values.get("mac", "").lower().replace("-", ":") or None
            if mac is not None and not MAC_ADDRESS.fullmatch(mac):
                raise ValueError(f"Invalid MAC for Tuya device {alias}")
            if (not address.is_private or len(local_key.encode("utf-8")) != 16
                    or kind not in ("outlet", "temperature_humidity")):
                raise ValueError(f"Invalid enrollment for Tuya device {alias}")
            sensor_dps = None
            if kind == "temperature_humidity":
                temperature = sensor_dp(values, "temperature")
                humidity = sensor_dp(values, "humidity")
                if temperature[0] == humidity[0]:
                    raise ValueError(f"Duplicate sensor datapoint for Tuya device {alias}")
                sensor_dps = temperature, humidity
            self.devices[alias] = Device(
                alias, values["name"], str(address), values["device_id"], local_key,
                float(values.get("version", 3.5)), kind, mac, sensor_dps,
            )
        self.driver = tinytuya
        self.discovery = AddressDiscovery(path.with_name("address-cache.json"))
        self.addresses = {
            alias: self.discovery.last_address(item.device_id, item.mac, item.address)
            for alias, item in self.devices.items()
        }
        self.state_lock = Lock()
        self.device_locks = {alias: Lock() for alias in self.devices}
        self.states = {
            alias: {"name": item.name, "kind": item.kind, "online": False}
            for alias, item in self.devices.items()
        }

    @classmethod
    def configured(cls) -> TuyaDevices | None:
        config_file = os.environ.get("GREENHOUSE_TUYA_DEVICE_FILE")
        if not config_file:
            return None
        try:
            return cls(Path(config_file).expanduser())
        except (OSError, ValueError, TypeError, KeyError, ImportError) as exc:
            LOGGER.error("Could not initialize Tuya devices (%s)", type(exc).__name__)
            return None

    def _open(self, device: Device, address: str | None = None):
        is_outlet = device.kind == "outlet"
        driver = self.driver.OutletDevice if is_outlet else self.driver.Device
        plug = driver(
            device.device_id, address or self.addresses[device.alias], device.local_key, version=device.version,
            connection_timeout=2 if is_outlet else 4, connection_retry_limit=1, connection_retry_delay=0.25,
        )
        if is_outlet:
            plug.set_sendRetryLimit(0)
        return plug

    @staticmethod
    def _read(device: Device, plug: Any) -> dict[str, Any]:
        reply = plug.status()
        dps = reply.get("dps") if isinstance(reply, dict) else None
        if not isinstance(dps, dict):
            raise ConnectionError("Tuya did not return datapoints")
        if device.sensor_dps is not None:
            (temp_dp, _), (humidity_dp, humidity_divisor) = device.sensor_dps
            if (type(dps.get(temp_dp)) is not int or type(dps.get(humidity_dp)) is not int
                    or not 0 <= dps[humidity_dp] <= 100 * humidity_divisor):
                raise ConnectionError("Tuya did not return verified sensor readings")
        elif type(dps.get("1")) is not bool:
            raise ConnectionError("Tuya did not return a verified relay state")
        return dps

    def _track(self, alias: str, dps: dict[str, Any]) -> dict[str, Any]:
        device = self.devices[alias]
        result = {
            "name": device.name, "kind": device.kind, "online": True,
            "updated_at_ms": int(time() * 1000),
        }
        if device.sensor_dps is not None:
            (temp_dp, temp_divisor), (humidity_dp, humidity_divisor) = device.sensor_dps
            result["temperature_c"] = dps[temp_dp] / temp_divisor
            result["humidity_pct"] = dps[humidity_dp] / humidity_divisor
        else:
            result.update(self._outlet_state(dps))
        with self.state_lock:
            self.states[alias] = result
        return result

    @staticmethod
    def _outlet_state(dps: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {"relay": dps["1"], "can_relay": True}
        for dp, field, scale in (
            ("9", "countdown_seconds", 1), ("18", "current_ma", 1),
            ("19", "power_w", 10), ("20", "voltage_v", 10),
        ):
            if type(dps.get(dp)) is int and dps[dp] >= 0:
                result[field] = dps[dp] if scale == 1 else dps[dp] / scale
        try:
            result["cycles"] = [asdict(cycle) for _, cycle in decode_cycles(dps.get("41"))]
            result["can_cycle"] = True
        except ValueError:
            result["can_cycle"] = False
        result["can_countdown"] = "countdown_seconds" in result
        return result

    def _offline(self, alias: str) -> None:
        with self.state_lock:
            current = self.states[alias]
            if int(time() * 1000) - current.get("updated_at_ms", 0) >= OFFLINE_GRACE_MS:
                self.states[alias] = {**current, "online": False}

    def snapshot(self) -> dict[str, Any]:
        with self.state_lock:
            return {"updated_at_ms": int(time() * 1000), "devices": dict(self.states)}

    def poll(self) -> None:
        for alias, device in self.devices.items():
            with self.device_locks[alias]:
                try:
                    with closing(self._open(device)) as plug:
                        dps = self._read(device, plug)
                except Exception:
                    dps = self._rediscover(device)
                if dps is None:
                    self._offline(alias)
                else:
                    self._track(alias, dps)

    def _rediscover(self, device: Device) -> dict[str, Any] | None:
        if device.mac is None:
            return None
        for candidate in self.discovery.candidates(self.addresses[device.alias], device.mac):
            try:
                with closing(self._open(device, candidate)) as plug:
                    dps = self._read(device, plug)
            except Exception:
                continue
            self.addresses[device.alias] = candidate
            self.discovery.remember(device.device_id, device.mac, candidate)
            LOGGER.info("Recovered Tuya address for %s", device.alias)
            return dps
        return None

    def dispatch(self, alias: str, action: str, params: dict[str, Any]) -> tuple[str, str, dict[str, Any] | None]:
        device = self.devices[alias]
        if device.kind != "outlet":
            return "rejected", "Датчик Туя підтримує лише зчитування", None
        with self.device_locks[alias], closing(self._open(device)) as plug:
            try:
                plug.set_socketPersistent(True)
                initial = self._read(device, plug)
                self._track(alias, initial)
            except Exception:
                self._offline(alias)
                return "error", "Raspberry не бачить розетку в локальній мережі", None

            try:
                expected = self._changes(action, params, initial)
            except ValueError as exc:
                return "error", str(exc), None

            try:
                # Verify device state even when the command acknowledgement was lost.
                for dp, value in expected.items():
                    if initial.get(dp) != value:
                        plug.set_value(int(dp), value)
                verified = self._read(device, plug)
                state = self._track(alias, verified)
            except Exception:
                self._offline(alias)
                return "unknown", "Не вдалося перевірити відповідь розетки", None

            for dp, value in expected.items():
                actual = verified.get(dp)
                if dp == "9" and value > 0 and type(actual) is int and 0 < actual <= value:
                    continue
                if actual != value:
                    return "error", "Розетка не підтвердила зміну", state
            return "done", "Розетка підтвердила зміну", state

    @staticmethod
    def _changes(action: str, params: dict[str, Any], dps: dict[str, Any]) -> dict[str, Any]:
        cycles = decode_cycles(dps["41"]) if "41" in dps else []
        cycle_active = any(cycle.enabled for _, cycle in cycles)
        if action == "cycle_stop":
            if "41" not in dps:
                raise ValueError("Розетка не підтримує цикли")
            stopped = [(channel, Cycle(False, cycle.days, cycle.start_minute,
                                       cycle.end_minute, cycle.on_minutes, cycle.off_minutes))
                       for channel, cycle in cycles]
            return {"41": encode_cycles(stopped), "1": False}
        if action == "cycle_set":
            if "41" not in dps:
                raise ValueError("Розетка не підтримує цикли")
            if dps.get("9", 0) or other_timer_active(dps.get("42"), 6) or other_timer_active(dps.get("43"), 3):
                raise ValueError("Зупиніть інший таймер перед запуском циклу")
            slot = number(params, "slot", 0, min(len(cycles), 9))
            if any(cycle.enabled for i, (_, cycle) in enumerate(cycles) if i != slot):
                raise ValueError("Зупиніть чинний цикл перед запуском іншого")
            channel = cycles[slot][0] if slot < len(cycles) else 0
            cycles[slot:slot + 1] = [(channel, cycle_from_params(params))]
            return {"41": encode_cycles(cycles)}
        if action == "countdown_set":
            if "9" not in dps:
                raise ValueError("Розетка не підтримує відлік")
            seconds = number(params, "seconds", 0, 86400)
            if seconds and (cycle_active or other_timer_active(dps.get("42"), 6)
                            or other_timer_active(dps.get("43"), 3)):
                raise ValueError("Зупиніть чинний таймер перед запуском відліку")
            return {"9": seconds}
        if action != "relay_set" or type(params.get("on")) is not bool:
            raise ValueError("Некоректна команда реле")
        if cycle_active or dps.get("9", 0):
            raise ValueError("Зупиніть цикл або відлік перед ручним перемиканням")
        return {"1": params["on"]}

