from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from .anomaly_watchdog import Alert
from .watchdog_config import WatchdogConfig

LOGGER = logging.getLogger("greenhouse_bridge.watchdog.firebase")

_APP_NAME = "greenhouse_watchdog"


class WatchdogFirebaseWriter:
    """Writes only to greenhouses/watchdog/* paths.

    Uses its own firebase_admin app name ("greenhouse_watchdog") so it never
    collides with the main bridge's "greenhouse_bridge" app instance, even
    if both processes run on the same host against the same project. This
    keeps the watchdog fully decoupled from greenhouse_bridge/firebase_sync.py
    -- nothing in that file is imported or modified.
    """

    def __init__(self, cfg: WatchdogConfig) -> None:
        self.cfg = cfg
        self.enabled = False
        self._status_ref: Any = None
        self._current_ref: Any = None
        self._history_ref: Any = None

        if not cfg.firebase_enabled:
            LOGGER.info("Watchdog Firebase sync disabled by config (firebase_enabled=False).")
            return

        if not cfg.firebase_database_url or not cfg.firebase_service_account_json:
            LOGGER.warning(
                "Watchdog Firebase sync disabled: database URL or service account path missing."
            )
            return

        service_account_path = Path(cfg.firebase_service_account_json)
        if not service_account_path.is_file():
            LOGGER.warning(
                "Watchdog Firebase sync disabled: service account JSON not found at %s",
                service_account_path,
            )
            return

        try:
            import firebase_admin
            from firebase_admin import credentials, db
        except ImportError:
            LOGGER.warning(
                "Watchdog Firebase sync disabled: firebase_admin is not installed."
            )
            return

        try:
            app = firebase_admin.get_app(_APP_NAME)
        except ValueError:
            app = firebase_admin.initialize_app(
                credentials.Certificate(str(service_account_path)),
                {"databaseURL": cfg.firebase_database_url},
                name=_APP_NAME,
            )

        self._status_ref = db.reference(cfg.firebase_status_path, app=app)
        self._current_ref = db.reference(cfg.firebase_current_path, app=app)
        self._history_ref = db.reference(cfg.firebase_history_path, app=app)
        self.enabled = True
        LOGGER.info(
            "Watchdog Firebase sync enabled: status=%s current=%s history=%s",
            cfg.firebase_status_path,
            cfg.firebase_current_path,
            cfg.firebase_history_path,
        )

    def publish_status(self, *, mqtt_connected: bool, active_alerts_count: int, updated_at: str) -> None:
        if not self.enabled:
            return
        self._status_ref.set(
            {
                "online": True,
                "updated_at": updated_at,
                "source": self.cfg.firebase_source,
                "mqtt_connected": mqtt_connected,
                "active_alerts_count": active_alerts_count,
            }
        )

    def publish_current_alerts(self, alerts: list[Alert]) -> None:
        """Overwrites the whole `current` node with the latest active set.

        A full overwrite (rather than per-id child writes) keeps this
        simple and avoids leaking stale alert ids if the watchdog process
        restarts with different in-memory state. Volume is tiny (a handful
        of alerts), so this is cheap. Operator acknowledgement is preserved
        from the existing Firebase value before writing the new payload.
        """

        if not self.enabled:
            return
        existing = self._current_ref.get() or {}
        payload = {alert.id: alert.to_dict() for alert in alerts}
        if isinstance(existing, dict):
            for alert_id, alert_payload in payload.items():
                existing_alert = existing.get(alert_id)
                if isinstance(existing_alert, dict) and existing_alert.get("ack") is True:
                    alert_payload["ack"] = True
        self._current_ref.set(payload)

    def append_history(self, alerts: list[Alert]) -> None:
        if not self.enabled or not alerts:
            return
        for alert in alerts:
            self._history_ref.push(alert.to_dict())
