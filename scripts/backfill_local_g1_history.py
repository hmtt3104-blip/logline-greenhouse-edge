#!/usr/bin/env python3
"""Fill missing local graph buckets from recorded G1 status snapshots."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import sqlite3


STAMP = re.compile(r'^\s*\{\s*"loggedAt"\s*:\s*"([^"]+)"')
METRIC = re.compile(r'^\s*([-+]?\d+(?:[.,]\d+)?)\s*(%|°C)?\s*$')


def metric(value, minimum, maximum, *, unit=None):
    if isinstance(value, str):
        match = METRIC.fullmatch(value)
        if not match or match[2] not in {None, unit}:
            return None
        value = float(match[1].replace(",", "."))
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and minimum <= value <= maximum else None


def zone(record, prefix):
    temperature = metric(record.get(prefix + "TempRaw"), -100, 150)
    if temperature is None:
        temperature = metric(record.get(prefix + "Temp"), -100, 150, unit="°C")
    return {
        key: value for key, value in {
            "temperature_c": temperature,
            "humidity_pct": metric(record.get(prefix + "Hum"), 0, 100, unit="%"),
            "state": record.get(prefix + "State"),
        }.items() if value is not None
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--log-dir", required=True, type=Path)
    parser.add_argument("--days", type=int, default=30, choices=range(1, 36), metavar="1–35")
    parser.add_argument("--interval-sec", type=int, default=300)
    args = parser.parse_args()
    if not args.database.is_file() or not args.log_dir.is_dir() or not 60 <= args.interval_sec <= 3600:
        parser.error("An existing history database, logger directory, and valid interval are required")

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=args.days)
    cutoff_ms = int(cutoff.timestamp() * 1000)
    now_ms = int(now.timestamp() * 1000)
    interval_ms = args.interval_sec * 1000
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=rw", uri=True, timeout=5)) as db:
        known = {row[0] for row in db.execute("SELECT bucket FROM history WHERE bucket>=?", (cutoff_ms,))}
        rows = []
        for path in sorted(args.log_dir.glob("status-????-??-??.ndjson")):
            try:
                day = datetime.strptime(path.stem.removeprefix("status-"), "%Y-%m-%d").date()
            except ValueError:
                continue
            if day < cutoff.date() - timedelta(days=1) or day > now.date() + timedelta(days=1):
                continue
            # Log lines begin with loggedAt. Parse complete JSON only for a
            # bucket that needs a real measurement.
            last_time = -1
            with path.open(encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    match = STAMP.match(line)
                    if not match:
                        continue
                    try:
                        stamp = datetime.fromisoformat(match[1].replace("Z", "+00:00"))
                        if stamp.tzinfo is None:
                            continue
                        epoch_ms = int(stamp.timestamp() * 1000)
                    except (ValueError, OverflowError):
                        continue
                    bucket = epoch_ms - (epoch_ms % interval_ms)
                    if bucket == last_time or bucket in known or not cutoff_ms <= bucket <= now_ms:
                        continue
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if "z1State" not in record or "z2State" not in record:
                        continue
                    zone1, zone2 = zone(record, "z1"), zone(record, "z2")
                    if "temperature_c" not in zone1 and "temperature_c" not in zone2:
                        continue
                    payload = {
                        "schema_version": 1, "greenhouse_id": "g1",
                        "source": "raspberry_dualzone_logger",
                        "sampled_at": stamp.astimezone(timezone.utc).isoformat(),
                        "sampled_at_epoch_ms": epoch_ms, "bucket_start_epoch_ms": bucket,
                        "zone1": zone1, "zone2": zone2,
                    }
                    rows.append((bucket, json.dumps(payload, ensure_ascii=False)))
                    known.add(bucket)
                    last_time = bucket
        with db:
            before = db.total_changes
            db.executemany("INSERT OR IGNORE INTO history(bucket,payload,synced) VALUES (?,?,1)", rows)
            added = db.total_changes - before
        print(f"Added {added} recorded samples to local G1 history")


if __name__ == "__main__":
    main()
