from __future__ import annotations

import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import datetime, timezone
from time import sleep

from .anomaly_watchdog import AlertTracker, evaluate
from .watchdog_config import WatchdogConfig
from .watchdog_firebase import WatchdogFirebaseWriter
from .watchdog_mqtt import WatchdogMqttListener
from .watchdog_overrides import WatchdogOverrides
from .local_runtime import record_local_watchdog

LOGGER = logging.getLogger("greenhouse_bridge.watchdog.main")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run(cfg: WatchdogConfig) -> int:
    if not cfg.enabled:
        LOGGER.info("Watchdog disabled via GREENHOUSE_WATCHDOG_ENABLED=0. Exiting.")
        return 0

    LOGGER.info(
        "Starting greenhouse anomaly watchdog (dry_run=%s, mqtt=%s:%s, interval=%ss)",
        cfg.dry_run,
        cfg.mqtt_host,
        cfg.mqtt_port,
        cfg.check_interval_sec,
    )

    listener = WatchdogMqttListener(cfg)
    listener.start()

    firebase_writer: WatchdogFirebaseWriter | None = None
    if not cfg.dry_run:
        firebase_writer = WatchdogFirebaseWriter(cfg)
        if not firebase_writer.enabled:
            LOGGER.warning(
                "Firebase write requested (dry_run=0) but writer is disabled; "
                "watchdog will keep running and only log locally."
            )
    else:
        LOGGER.info("DRY RUN: Firebase writes are disabled. Alerts will only be logged.")

    tracker = AlertTracker()
    local_path = None
    if os.getenv("GREENHOUSE_BRIDGE_LOCAL_ACCESS_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}:
        local_path = Path(os.getenv("GREENHOUSE_BRIDGE_LOCAL_DATABASE_PATH", "local-data/greenhouse.sqlite3")).expanduser()
    publisher = ThreadPoolExecutor(max_workers=1) if local_path else None
    publication = None

    try:
        while True:
            try:
                payload, current, newly_resolved = _run_one_cycle(
                    cfg, listener, tracker, firebase_writer if local_path is None else None
                )
                if local_path is not None:
                    record_local_watchdog(local_path, {
                        "watchdog": {
                            "online": True, "updated_at": payload["ts"], "source": cfg.firebase_source,
                            "mqtt_connected": payload["mqtt_connected"],
                            "active_alerts_count": payload["active_alerts_count"],
                        },
                        "watchdog_alerts": {alert.id: alert.to_dict() for alert in current},
                    })
                if publisher is not None and (publication is None or publication.done()):
                    publication = publisher.submit(_publish_cloud, firebase_writer, payload, current, newly_resolved)
            except Exception:  # pragma: no cover - defensive, must never crash the loop
                LOGGER.exception("Watchdog cycle failed; will retry next interval")
            sleep(cfg.check_interval_sec)
    finally:
        listener.stop()
        if publisher is not None:
            publisher.shutdown(wait=False, cancel_futures=True)

    return 0  # pragma: no cover - unreachable, loop runs forever


def _run_one_cycle(
    cfg: WatchdogConfig,
    listener: WatchdogMqttListener,
    tracker: AlertTracker,
    firebase_writer: WatchdogFirebaseWriter | None,
):
    snap = listener.snapshot()
    overrides = WatchdogOverrides.load(cfg.overrides_path)
    alerts = evaluate(cfg, snap, overrides=overrides)
    current, newly_resolved = tracker.update(alerts, snap.now_monotonic)

    payload = {
        "ts": _now_iso(),
        "mqtt_connected": listener.is_connected,
        "active_alerts_count": tracker.active_count,
        "current_alerts": [alert.to_dict() for alert in current],
        "newly_resolved": [alert.to_dict() for alert in newly_resolved],
    }
    LOGGER.info("Watchdog cycle: %s", json.dumps(payload, ensure_ascii=False))

    if cfg.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _publish_cloud(firebase_writer, payload, current, newly_resolved)
    return payload, current, newly_resolved


def _publish_cloud(firebase_writer, payload, current, newly_resolved):
    if firebase_writer is None or not firebase_writer.enabled:
        return

    try:
        firebase_writer.publish_status(
            mqtt_connected=payload["mqtt_connected"],
            active_alerts_count=payload["active_alerts_count"],
            updated_at=payload["ts"],
        )
        firebase_writer.publish_current_alerts(current)
        firebase_writer.append_history(newly_resolved)
    except Exception:  # pragma: no cover - depends on live Firebase/runtime state
        LOGGER.exception("Failed to publish watchdog state to Firebase")


def main() -> int:
    cfg = WatchdogConfig.from_env()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    return run(cfg)


if __name__ == "__main__":
    raise SystemExit(main())
