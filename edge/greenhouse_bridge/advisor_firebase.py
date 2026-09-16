from __future__ import annotations

from typing import Any

from .advisor_config import AdvisorConfig


def _load_firebase():
    import firebase_admin
    from firebase_admin import credentials, db

    return firebase_admin, credentials, db


def _ensure_app(config: AdvisorConfig):
    firebase_admin, credentials, _db = _load_firebase()
    if firebase_admin._apps:
        return
    cred = credentials.Certificate(config.firebase_service_account_json)
    firebase_admin.initialize_app(cred, {"databaseURL": config.firebase_database_url})


def _read_path(db: Any, path: str) -> Any:
    if not path:
        return None
    return db.reference(path).get()


def _advisor_write_paths(config: AdvisorConfig) -> tuple[str, str, str]:
    reports_root = (config.firebase_reports_path or "greenhouses/advisor/reports").strip("/")
    if reports_root.endswith("/history"):
        reports_root = reports_root.removesuffix("/history")
    if reports_root.endswith("/current"):
        reports_root = reports_root.removesuffix("/current")
    if reports_root.endswith("/reports"):
        advisor_root = reports_root.removesuffix("/reports")
    else:
        advisor_root = reports_root.rsplit("/", 1)[0] if "/" in reports_root else reports_root
    return (
        f"{advisor_root}/status",
        f"{reports_root}/current",
        f"{reports_root}/history",
    )


def read_greenhouse_state(config: AdvisorConfig) -> tuple[dict[str, Any] | None, str | None]:
    if not config.firebase_read_ready:
        return None, "firebase_env_missing"
    try:
        _ensure_app(config)
        _firebase_admin, _credentials, db = _load_firebase()
        return (
            {
                "g1": _read_path(db, config.firebase_g1_state_path),
                "g2": _read_path(db, config.firebase_g2_state_path),
                "t3": _read_path(db, config.firebase_t3_state_path),
            },
            None,
        )
    except Exception as exc:  # noqa: BLE001 - avoid exposing credential details.
        return None, type(exc).__name__


def write_advisor_report(
    config: AdvisorConfig,
    report: dict[str, Any],
) -> tuple[bool, str | None]:
    if not config.firebase_write_enabled:
        return False, "disabled_or_dry_run"
    if not config.firebase_read_ready:
        return False, "firebase_env_missing"
    try:
        _ensure_app(config)
        _firebase_admin, _credentials, db = _load_firebase()
        status_path, current_path, history_path = _advisor_write_paths(config)
        if any("/commands/" in f"/{path}/" for path in (status_path, current_path, history_path)):
            return False, "unsafe_commands_path"
        status = {
            "last_source": report.get("source"),
            "last_severity": report.get("severity"),
            "openai_enabled": bool(report.get("openai_enabled", False)),
        }
        db.reference(status_path).set(status)
        db.reference(current_path).set(report)
        db.reference(history_path).push(report)
        return True, None
    except Exception as exc:  # noqa: BLE001
        return False, type(exc).__name__
