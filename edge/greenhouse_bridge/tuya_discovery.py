"""Find enrolled Tuya devices after their DHCP address changes."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import socket
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic, sleep

LOGGER = logging.getLogger(__name__)
PROBE_INTERVAL = 25


def linux_ip(*args):
    result = subprocess.run(
        ["ip", "-j", "-4", *args], check=True, capture_output=True, text=True, timeout=2,
    )
    return json.loads(result.stdout)


class AddressDiscovery:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.last_probe: dict[tuple[str, str], float] = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.cache = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            self.cache = {}

    def last_address(self, device_id: str, mac: str | None, default: str) -> str:
        entry = self.cache.get(device_id)
        if not mac or not isinstance(entry, dict) or entry.get("mac") != mac:
            return default
        try:
            address = ipaddress.IPv4Address(entry["address"])
            if address.is_private:
                return str(address)
        except (KeyError, ValueError):
            pass
        return default

    def remember(self, device_id: str, mac: str, address: str) -> None:
        self.cache[device_id] = {"mac": mac, "address": address}
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.path.parent, prefix=".tuya-addresses-", delete=False,
                                    mode="w", encoding="utf-8") as stream:
                temporary = Path(stream.name)
                json.dump(self.cache, stream)
            os.replace(temporary, self.path)
        except OSError:
            LOGGER.warning("Could not persist Tuya address cache")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @staticmethod
    def _lan(seed: str) -> tuple[str, str, ipaddress.IPv4Network] | None:
        route, *_ = linux_ip("route", "get", seed)
        if route.get("gateway") or not route.get("dev") or not route.get("prefsrc"):
            return None
        source = route["prefsrc"]
        board_ip = ipaddress.IPv4Address(source)
        if not board_ip.is_private:
            return None
        for interface in linux_ip("addr", "show", "dev", route["dev"]):
            for address in interface.get("addr_info", []):
                if address.get("local") != source or address.get("family") != "inet":
                    continue
                network = ipaddress.IPv4Network((source, address["prefixlen"]), strict=False)
                if ipaddress.IPv4Address(seed) in network:
                    return route["dev"], source, network
        return None

    @staticmethod
    def _neighbors(interface: str, network: ipaddress.IPv4Network, mac: str, exclude: str):
        return [
            row["dst"]
            for row in linux_ip("neigh", "show", "dev", interface)
            if row.get("lladdr", "").lower() == mac and row.get("dst") != exclude
            and ipaddress.IPv4Address(row["dst"]) in network
            and not set(row.get("state", ())) & {"FAILED", "INCOMPLETE"}
        ]

    def candidates(self, seed: str, mac: str) -> list[str]:
        try:
            lan = self._lan(seed)
            if lan is None:
                return []
            interface, source, network = lan
            addresses = self._neighbors(interface, network, mac, seed)
            if addresses:
                return addresses

            # Populate the kernel's neighbor cache on this directly connected LAN.
            # One sweep is shared by all missing devices. Larger subnets only
            # probe the last known /24 rather than enumerating the wider network.
            probe = network if network.prefixlen >= 24 else ipaddress.IPv4Network(f"{seed}/24", strict=False)
            probe_key = (interface, str(probe))
            now = monotonic()
            if now - self.last_probe.get(probe_key, float("-inf")) < PROBE_INTERVAL:
                return []
            self.last_probe[probe_key] = now
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as query:
                query.bind((source, 0))
                query.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, 1)
                for address in probe.hosts():
                    host = str(address)
                    if host != source:
                        try:
                            query.sendto(b"", (host, 9))
                        except OSError:
                            continue
            for _ in range(3):
                sleep(0.5)
                addresses = self._neighbors(interface, network, mac, seed)
                if addresses:
                    return addresses
        except (OSError, ValueError, subprocess.SubprocessError):
            LOGGER.debug("Tuya LAN address discovery unavailable")
        return []

