"""Shared execution and storage for the local and Firebase channels."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Lock
from time import time
from typing import Any, Callable

from .command_guard import CommandGuard
from .g1_history import parse_utc
from .models import CommandRequest


STOP = {"stop", "aux_stop", "cycle_stop"}
CONTROL_TTL = 20
LOCAL_PRIORITY_SEC = 15


def command_scopes(target: str) -> tuple[str, ...]:
    if target == "g1":
        return ("g1.zone1", "g1.zone2")
    if target == "g1.system":
        return ("g1.zone1", "g1.zone2", "g1.aux")
    if target == "g1.service_motor":
        return ("g1.aux",)
    return (target,)


class LocalRuntime:
    def __init__(self, path: Path, guard: CommandGuard) -> None:
        self.path = path
        self.guard = guard
        self.control_lock = Lock()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS commands (
                    id TEXT PRIMARY KEY, target TEXT NOT NULL, action TEXT NOT NULL,
                    source TEXT NOT NULL, received REAL NOT NULL, result TEXT NOT NULL,
                    mirrored INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS controls (
                    scope TEXT PRIMARY KEY, stopped REAL NOT NULL DEFAULT 0,
                    local_until REAL NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS history (
                    bucket INTEGER PRIMARY KEY, payload TEXT NOT NULL,
                    synced INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS system_cache (
                    key TEXT PRIMARY KEY, payload TEXT NOT NULL
                );
            """)

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            yield db

    def result(self, command_id: str) -> dict[str, Any] | None:
        with self._db() as db:
            row = db.execute("SELECT result FROM commands WHERE id = ?", (command_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def execute(
        self,
        command: CommandRequest,
        source: str,
        dispatch: Callable[[CommandRequest], dict[str, Any]],
        precedence_sec: float = LOCAL_PRIORITY_SEC,
    ) -> dict[str, Any]:
        def response(status: str, detail: str) -> dict[str, Any]:
            return {
                "ok": False, "cmd_id": command.cmd_id, "target": command.target,
                "action": command.action, "status": status, "detail": detail,
            }

        previous = self.result(command.cmd_id)
        if previous is not None:
            return previous
        is_stop = command.action in STOP
        if not self.control_lock.acquire(blocking=is_stop):
            return self.result(command.cmd_id) or response("busy", "Raspberry виконує іншу команду")
        try:
            previous = self.result(command.cmd_id)
            if previous is not None:
                return previous
            now = time()
            issued = parse_utc(command.ts)
            ttl = min(command.ttl_sec, CONTROL_TTL if command.action != "update_config" else 90)
            if issued is None or not 0 < ttl or not -10 <= now - issued.timestamp() < ttl:
                return response("expired", "Строк дії команди минув або годинник не синхронізовано")
            allowed, reason = self.guard.validate(command)
            if not allowed:
                return response("error", reason or "Команду відхилено")

            scopes = command_scopes(command.target)
            watermark = now
            unknown = response("unknown", "Команда могла дійти до ESP. Перевірте стан контролера.")
            with self._db() as db:
                for scope in scopes:
                    row = db.execute(
                        "SELECT stopped, local_until FROM controls WHERE scope = ?", (scope,)
                    ).fetchone()
                    if row and not is_stop:
                        stopped, local_until = row
                        if command.action != "update_config" and issued.timestamp() < stopped:
                            return response("expired", "Раніше надіслану команду скасовано командою Стоп")
                        if source == "firebase" and (now < local_until or issued.timestamp() < local_until):
                            return response("busy", "На цьому механізмі пріоритет має локальна команда")
                # Reserve the ID before physical I/O. A crash or lost ESP reply is
                # deliberately recorded as unknown, so the next request cannot repeat it.
                db.execute(
                    "INSERT INTO commands(id,target,action,source,received,result) VALUES (?,?,?,?,?,?)",
                    (command.cmd_id, command.target, command.action, source, now, json.dumps(unknown)),
                )
                for scope in scopes:
                    db.execute(
                        """INSERT INTO controls(scope,stopped,local_until) VALUES (?,?,?)
                           ON CONFLICT(scope) DO UPDATE SET
                           stopped=max(stopped,excluded.stopped),
                           local_until=CASE WHEN excluded.stopped > 0 THEN excluded.local_until
                                            ELSE max(local_until,excluded.local_until) END""",
                        (scope, watermark if is_stop else 0,
                         watermark + precedence_sec if source == "local" else 0),
                    )
            result = dispatch(command)
            with self._db() as db:
                db.execute("UPDATE commands SET result=?,mirrored=0 WHERE id=?", (json.dumps(result), command.cmd_id))
            return result
        finally:
            self.control_lock.release()

    def pending_results(self) -> list[dict[str, Any]]:
        with self._db() as db:
            rows = db.execute(
                """SELECT result FROM commands WHERE source='local' AND mirrored=0
                   ORDER BY received LIMIT 30"""
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def mark_mirrored(self, result: dict[str, Any]) -> None:
        with self._db() as db:
            db.execute("UPDATE commands SET mirrored=1 WHERE id=? AND result=?", (
                result["cmd_id"], json.dumps(result),
            ))

    def add_history(self, payload: dict[str, Any], *, synced: bool = False) -> None:
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO history VALUES (?,?,?)", (
                int(payload["bucket_start_epoch_ms"]), json.dumps(payload), int(synced),
            ))

    def history(self, since_ms: int) -> list[dict[str, Any]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT payload FROM history WHERE bucket>=? ORDER BY bucket LIMIT 12000", (since_ms,)
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def pending_history(self) -> dict[str, Any]:
        with self._db() as db:
            rows = db.execute(
                "SELECT bucket,payload FROM history WHERE synced=0 ORDER BY bucket LIMIT 100"
            ).fetchall()
        return {str(row[0]): json.loads(row[1]) for row in rows}

    def mark_history_synced(self, keys) -> None:
        with self._db() as db:
            db.executemany("UPDATE history SET synced=1 WHERE bucket=?", ((int(key),) for key in keys))

    def cleanup_history(self, cutoff_ms: int) -> None:
        with self._db() as db:
            db.execute("DELETE FROM history WHERE bucket<?", (cutoff_ms,))

    def cache_system(self, key: str, payload: dict[str, Any]) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO system_cache VALUES (?,?)", (key, json.dumps(payload)))

    def system_cache(self) -> dict[str, Any]:
        with self._db() as db:
            return {key: json.loads(value) for key, value in db.execute("SELECT key,payload FROM system_cache")}


def record_local_watchdog(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS system_cache (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        db.execute("INSERT OR REPLACE INTO system_cache VALUES (?,?)", ("watchdog_live", json.dumps(payload)))
