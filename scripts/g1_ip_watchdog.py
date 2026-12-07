#!/usr/bin/env python3
"""Keep the Raspberry services pointed at the two-zone G1 ESP.

The watchdog never writes to the ESP.  It accepts a discovered address only
when both the G1 /status schema and the configured Wi-Fi MAC match.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

try:
    import fcntl
except ImportError:  # pragma: no cover - Linux deployment has fcntl.
    fcntl = None  # type: ignore[assignment]


DEFAULT_TARGET_MAC = "b8:f8:62:d0:97:cc"
DEFAULT_BRIDGE_ENV = Path("/home/fenchakvv/greenhouses-telegram-bridge/raspberry/.env")
DEFAULT_LOGGER_ENV = Path("/home/fenchakvv/dualzone-web-logger/.env")
BRIDGE_KEY = "GREENHOUSE_BRIDGE_GREENHOUSE1_BASE_URL"
LOGGER_KEY = "DUALZONE_LOGGER_BASE_URL"
DEFAULT_SERVICES = ("greenhouse-bridge.service", "dualzone-web-logger.service")
MAC_RE = re.compile(r"\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b", re.IGNORECASE)
ENV_LINE_RE_TEMPLATE = r"^(?P<prefix>\s*{key}\s*=\s*).*$"


def log(event: str, **fields: Any) -> None:
    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "event": event,
        **fields,
    }
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def normalize_mac(value: str) -> str:
    compact = re.sub(r"[^0-9a-fA-F]", "", value)
    if len(compact) != 12 or not re.fullmatch(r"[0-9a-fA-F]{12}", compact):
        raise ValueError(f"Invalid MAC address: {value!r}")
    return ":".join(compact[index : index + 2] for index in range(0, 12, 2)).lower()


def is_g1_status(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    required = {
        "z1State",
        "z2State",
        "cfgMoveMs",
        "cfgFullTravelMs",
        "settingsSchemaVersion",
    }
    return required.issubset(payload)


def fetch_status(ip: str, timeout: float) -> dict[str, Any] | None:
    request = Request(f"http://{ip}/status", headers={"Accept": "application/json"}, method="GET")
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def neighbor_mac(ip: str) -> str | None:
    try:
        proc = subprocess.run(
            ["ip", "neigh", "show", "to", ip],
            capture_output=True,
            text=True,
            check=False,
            timeout=2,
        )
    except Exception:
        return None
    match = MAC_RE.search(proc.stdout)
    return normalize_mac(match.group(0)) if match else None


def read_env_value(path: Path, key: str) -> str | None:
    if not path.exists():
        return None
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        current_key, value = line.split("=", 1)
        if current_key.strip() == key:
            return value.strip().strip('"').strip("'")
    return None


def ip_from_url(value: str | None) -> str | None:
    if not value:
        return None
    match = re.match(r"^https?://(\d{1,3}(?:\.\d{1,3}){3})(?::\d+)?/?$", value.strip())
    if not match:
        return None
    try:
        return str(ipaddress.ip_address(match.group(1)))
    except ValueError:
        return None


def replace_env_value(text: str, key: str, value: str) -> tuple[str, bool]:
    pattern = re.compile(ENV_LINE_RE_TEMPLATE.format(key=re.escape(key)), re.MULTILINE)
    match = pattern.search(text)
    if match:
        old_line = match.group(0)
        new_line = f"{match.group('prefix')}{value}"
        return pattern.sub(lambda _: new_line, text, count=1), old_line != new_line
    suffix = "" if not text or text.endswith("\n") else "\n"
    return f"{text}{suffix}{key}={value}\n", True


def atomic_update_env(path: Path, key: str, value: str, backup_suffix: str = ".bak_g1_ip_auto") -> bool:
    original = path.read_text(encoding="utf-8")
    updated, changed = replace_env_value(original, key, value)
    if not changed:
        return False

    backup = path.with_name(path.name + backup_suffix)
    shutil.copy2(path, backup)
    file_stat = path.stat()
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent), text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_name, stat.S_IMODE(file_stat.st_mode))
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)
    return True


def linked_network() -> ipaddress.IPv4Network:
    proc = subprocess.run(
        ["ip", "-4", "route", "show", "scope", "link"],
        capture_output=True,
        text=True,
        check=False,
        timeout=3,
    )
    candidates: list[ipaddress.IPv4Network] = []
    for line in proc.stdout.splitlines():
        first = line.split(maxsplit=1)[0] if line.strip() else ""
        try:
            network = ipaddress.ip_network(first, strict=False)
        except ValueError:
            continue
        if isinstance(network, ipaddress.IPv4Network) and not network.is_loopback:
            candidates.append(network)
    if not candidates:
        raise RuntimeError("No directly connected IPv4 network found")
    network = min(candidates, key=lambda item: item.num_addresses)
    if network.num_addresses > 1024:
        raise RuntimeError(f"Refusing to scan unexpectedly large network {network}")
    return network


def verify_ip(ip: str, target_mac: str, timeout: float) -> bool:
    payload = fetch_status(ip, timeout)
    if not is_g1_status(payload):
        return False
    return neighbor_mac(ip) == target_mac


def discover_g1(network: ipaddress.IPv4Network, target_mac: str, timeout: float, workers: int) -> str | None:
    hosts = [str(host) for host in network.hosts()]
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(fetch_status, ip, timeout): ip for ip in hosts}
        for future in as_completed(futures):
            ip = futures[future]
            try:
                payload = future.result()
            except Exception:
                continue
            if is_g1_status(payload) and neighbor_mac(ip) == target_mac:
                for pending in futures:
                    pending.cancel()
                return ip
    return None


def restart_services(services: tuple[str, ...]) -> None:
    subprocess.run(["systemctl", "--user", "restart", *services], check=True, timeout=30)
    for service in services:
        subprocess.run(["systemctl", "--user", "is-active", "--quiet", service], check=True, timeout=10)


def run_once(args: argparse.Namespace) -> bool:
    target_mac = normalize_mac(args.target_mac)
    bridge_ip = ip_from_url(read_env_value(args.bridge_env, BRIDGE_KEY))
    logger_ip = ip_from_url(read_env_value(args.logger_env, LOGGER_KEY))

    if bridge_ip and bridge_ip == logger_ip and verify_ip(bridge_ip, target_mac, args.probe_timeout):
        log("g1_address_valid", ip=bridge_ip, mac=target_mac)
        return True

    log("g1_discovery_started", configured_bridge_ip=bridge_ip, configured_logger_ip=logger_ip, mac=target_mac)
    network = linked_network()
    found_ip = discover_g1(network, target_mac, args.scan_timeout, args.workers)
    if not found_ip:
        log("g1_not_found", network=str(network), mac=target_mac)
        return False

    new_url = f"http://{found_ip}"
    log("g1_discovered", ip=found_ip, mac=target_mac, network=str(network))
    if args.dry_run:
        log("dry_run_update", bridge_env=str(args.bridge_env), logger_env=str(args.logger_env), value=new_url)
        return True

    changed_paths: list[str] = []
    for path, key in ((args.bridge_env, BRIDGE_KEY), (args.logger_env, LOGGER_KEY)):
        if not path.exists():
            raise FileNotFoundError(f"Required environment file is missing: {path}")
        if atomic_update_env(path, key, new_url):
            changed_paths.append(str(path))

    if changed_paths and not args.no_restart:
        restart_services(tuple(args.services))
    log(
        "g1_address_updated" if changed_paths else "g1_address_already_current",
        ip=found_ip,
        changed_paths=changed_paths,
        services_restarted=bool(changed_paths and not args.no_restart),
    )
    return True


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-mac", default=DEFAULT_TARGET_MAC)
    parser.add_argument("--bridge-env", type=Path, default=DEFAULT_BRIDGE_ENV)
    parser.add_argument("--logger-env", type=Path, default=DEFAULT_LOGGER_ENV)
    parser.add_argument("--service", dest="services", action="append", default=[])
    parser.add_argument("--interval", type=float, default=30.0)
    parser.add_argument("--probe-timeout", type=float, default=1.5)
    parser.add_argument("--scan-timeout", type=float, default=0.45)
    parser.add_argument("--workers", type=int, default=48)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-restart", action="store_true")
    args = parser.parse_args(argv)
    if not args.services:
        args.services = list(DEFAULT_SERVICES)
    if args.interval < 5:
        parser.error("--interval must be at least 5 seconds")
    if args.workers < 1 or args.workers > 128:
        parser.error("--workers must be between 1 and 128")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    if fcntl is None:
        log("watchdog_error", error="fcntl is unavailable; this watchdog requires Linux")
        return 1
    lock_path = Path("/tmp/greenhouse-g1-ip-watchdog.lock")
    with lock_path.open("w", encoding="utf-8") as lock_handle:
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("watchdog_already_running")
            return 0

        while True:
            try:
                ok = run_once(args)
            except Exception as exc:
                ok = False
                log("watchdog_error", error=f"{type(exc).__name__}: {exc}")
            if args.once:
                return 0 if ok else 1
            time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
