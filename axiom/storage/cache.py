"""Thread-safe SQLite snapshot cache isolated by auth scope and run ID."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any


@dataclass(frozen=True)
class CachedSnapshot:
    snapshot_id: str
    url: str
    final_url: str
    auth_scope: str
    run_id: str
    render_mode: str
    status_code: int
    content_hash: str
    fetched_at: float
    published_date: str | None
    raw_html: str | bytes
    document_json: dict[str, Any]
    warnings: list[dict[str, str]]


def compute_content_hash(source: str | bytes) -> str:
    raw = source if isinstance(source, bytes) else source.encode("utf-8", errors="replace")
    return hashlib.sha256(raw).hexdigest()


def make_snapshot_id(url: str, auth_scope: str, run_id: str, content_hash: str) -> str:
    raw = f"{run_id}\x00{auth_scope}\x00{url}\x00{content_hash}"
    return "snap_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class SnapshotCache:
    """Stores rendered pages, parsed document trees, and slice indexes in SQLite.

    Every row is strictly partitioned by (normalized_url, auth_scope, run_id) so
    authenticated content can never leak across accounts or stale benchmark runs.
    """

    def __init__(self, path: str = ":memory:", *, ttl_seconds: int = 300, max_snapshots: int = 48):
        self.path = path
        self.ttl_seconds = ttl_seconds
        self.max_snapshots = max(1, max_snapshots)
        self._lock = threading.Lock()
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            if self.path == ":memory:":
                self._conn.execute("PRAGMA temp_store=MEMORY;")
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS snapshots (
                    url TEXT NOT NULL,
                    auth_scope TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    snapshot_id TEXT NOT NULL,
                    final_url TEXT NOT NULL,
                    render_mode TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    content_hash TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    published_date TEXT,
                    raw_html TEXT NOT NULL,
                    document_json TEXT NOT NULL,
                    warnings_json TEXT NOT NULL,
                    PRIMARY KEY (url, auth_scope, run_id)
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS meta_cache (
                    namespace TEXT NOT NULL,
                    cache_key TEXT NOT NULL,
                    auth_scope TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (namespace, cache_key, auth_scope, run_id)
                )
                """
            )
            self._conn.commit()

    def get(
        self,
        url: str,
        *,
        auth_scope: str,
        run_id: str,
        max_age_seconds: int | None = None,
    ) -> CachedSnapshot | None:
        ttl = self.ttl_seconds if max_age_seconds is None else max_age_seconds
        if ttl <= 0:
            return None
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM snapshots
                WHERE url = ? AND auth_scope = ? AND run_id = ?
                """,
                (url, auth_scope, run_id),
            ).fetchone()
        if row is None:
            return None
        if (time.time() - float(row["fetched_at"])) > ttl:
            return None
        return CachedSnapshot(
            snapshot_id=row["snapshot_id"],
            url=row["url"],
            final_url=row["final_url"],
            auth_scope=row["auth_scope"],
            run_id=row["run_id"],
            render_mode=row["render_mode"],
            status_code=row["status_code"],
            content_hash=row["content_hash"],
            fetched_at=float(row["fetched_at"]),
            published_date=row["published_date"],
            raw_html=row["raw_html"],
            document_json=json.loads(row["document_json"]),
            warnings=json.loads(row["warnings_json"]),
        )

    def put(
        self,
        *,
        url: str,
        final_url: str,
        auth_scope: str,
        run_id: str,
        render_mode: str,
        status_code: int,
        raw_html: str | bytes,
        published_date: str | None,
        document_json: dict[str, Any],
        warnings: list[dict[str, str]],
        fetched_at: float | None = None,
    ) -> CachedSnapshot:
        content_hash = compute_content_hash(raw_html)
        snapshot_id = make_snapshot_id(final_url, auth_scope, run_id, content_hash)
        ts = time.time() if fetched_at is None else fetched_at
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO snapshots (
                    url, auth_scope, run_id, snapshot_id, final_url, render_mode,
                    status_code, content_hash, fetched_at, published_date,
                    raw_html, document_json, warnings_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url, auth_scope, run_id) DO UPDATE SET
                    snapshot_id = excluded.snapshot_id,
                    final_url = excluded.final_url,
                    render_mode = excluded.render_mode,
                    status_code = excluded.status_code,
                    content_hash = excluded.content_hash,
                    fetched_at = excluded.fetched_at,
                    published_date = excluded.published_date,
                    raw_html = excluded.raw_html,
                    document_json = excluded.document_json,
                    warnings_json = excluded.warnings_json
                """,
                (
                    url,
                    auth_scope,
                    run_id,
                    snapshot_id,
                    final_url,
                    render_mode,
                    status_code,
                    content_hash,
                    ts,
                    published_date,
                    raw_html,
                    json.dumps(document_json, ensure_ascii=False),
                    json.dumps(warnings, ensure_ascii=False),
                ),
            )
            self._conn.execute(
                """DELETE FROM snapshots
                   WHERE rowid IN (
                       SELECT rowid FROM snapshots ORDER BY fetched_at DESC, rowid DESC
                       LIMIT -1 OFFSET ?
                   )""",
                (self.max_snapshots,),
            )
            self._conn.commit()
        return CachedSnapshot(
            snapshot_id=snapshot_id,
            url=url,
            final_url=final_url,
            auth_scope=auth_scope,
            run_id=run_id,
            render_mode=render_mode,
            status_code=status_code,
            content_hash=content_hash,
            fetched_at=ts,
            published_date=published_date,
            raw_html=raw_html,
            document_json=document_json,
            warnings=warnings,
        )

    def invalidate(self, url: str, *, auth_scope: str | None = None, run_id: str | None = None) -> int:
        clauses = ["url = ?"]
        params: list[Any] = [url]
        if auth_scope is not None:
            clauses.append("auth_scope = ?")
            params.append(auth_scope)
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        with self._lock:
            cur = self._conn.execute(
                f"DELETE FROM snapshots WHERE {' AND '.join(clauses)}", params
            )
            self._conn.commit()
            return cur.rowcount

    def put_meta(
        self, namespace: str, cache_key: str, value: Any, *, auth_scope: str, run_id: str
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO meta_cache (namespace, cache_key, auth_scope, run_id, value_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(namespace, cache_key, auth_scope, run_id) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (namespace, cache_key, auth_scope, run_id, json.dumps(value), time.time()),
            )
            self._conn.commit()

    def get_meta(
        self, namespace: str, cache_key: str, *, auth_scope: str, run_id: str
    ) -> Any | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT value_json FROM meta_cache
                WHERE namespace = ? AND cache_key = ? AND auth_scope = ? AND run_id = ?
                """,
                (namespace, cache_key, auth_scope, run_id),
            ).fetchone()
        return json.loads(row["value_json"]) if row is not None else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()
