"""SQLite-based task queue for MinerU-Popo task processing."""

import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from api.config import SQLITE_DB_PATH, TASK_TTL_SECONDS


def _get_conn() -> sqlite3.Connection:
    """Get a SQLite connection."""
    db_path = Path(SQLITE_DB_PATH)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


# Schema version (PRAGMA user_version). Bump by one and append the ALTER to
# _MIGRATIONS whenever a column is added; fresh databases are created at the
# current version, older ones step through the pending migrations.
SCHEMA_VERSION = 6
_MIGRATIONS = [
    # migration i brings a version-(i-1) database to version i
    "ALTER TABLE tasks ADD COLUMN output_format TEXT DEFAULT 'json'",   # 1
    "ALTER TABLE tasks ADD COLUMN source_folder TEXT DEFAULT ''",        # 2
    "ALTER TABLE tasks ADD COLUMN embed_images INTEGER DEFAULT 0",       # 3
    "ALTER TABLE tasks ADD COLUMN output_epub INTEGER DEFAULT 0",        # 4
    # 5: path of the inference-stage elements JSON kept under the task's
    # work dir (POST /tasks/{id}/retoc replays the tree stage from it until
    # the work dir's TTL removes it; docs/toc-self-learning-loop.md §2.4).
    "ALTER TABLE tasks ADD COLUMN inferred_path TEXT DEFAULT ''",        # 5
    # 6: retoc override ledger — one row per retoc that actually changed a
    # tree, holding the flattened overrides, the pack fingerprint and the
    # level-change count. The M3 distiller reads it read-only
    # (docs/toc-self-learning-loop.md §2.7).
    """CREATE TABLE IF NOT EXISTS retoc_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT,
        doc_id TEXT DEFAULT '',
        overrides TEXT DEFAULT '{}',
        fingerprint TEXT DEFAULT '',
        level_changes INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""",                                                                     # 6
]


def init_db() -> None:
    """Initialize the database schema, migrating older schemas in place."""
    conn = _get_conn()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY,
                doc_id TEXT NOT NULL,
                model TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                progress TEXT DEFAULT '',
                file_name TEXT DEFAULT '',
                work_dir TEXT DEFAULT '',
                result TEXT DEFAULT '',
                error TEXT DEFAULT '',
                output_format TEXT DEFAULT 'json',
                source_folder TEXT DEFAULT '',
                embed_images INTEGER DEFAULT 0,
                output_epub INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_updated ON tasks(updated_at)")
        # The retoc override ledger (migration 6); stated here too so a
        # fresh database has it without stepping through the migrations.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS retoc_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT,
                doc_id TEXT DEFAULT '',
                overrides TEXT DEFAULT '{}',
                fingerprint TEXT DEFAULT '',
                level_changes INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Databases created before versioning report 0: the CREATE above made
        # a current schema for a fresh file, and for a legacy file every
        # pending ALTER below is either the missing column or a no-op.
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for i, stmt in enumerate(_MIGRATIONS, start=1):
            if version >= i:
                continue
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError:
                pass  # pre-versioning database that already has this column
            conn.execute(f"PRAGMA user_version = {i}")
        conn.commit()
    finally:
        conn.close()


def is_db_available() -> bool:
    """Check if the database is accessible."""
    try:
        conn = _get_conn()
        conn.execute("SELECT 1")
        conn.close()
        return True
    except Exception:
        return False


def get_queue_length() -> int:
    """Get the number of pending tasks."""
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT COUNT(*) as cnt FROM tasks WHERE status = 'pending'"
        ).fetchone()
        return row["cnt"] if row else 0
    finally:
        conn.close()


def get_active_workers() -> int:
    """Get the number of tasks currently being processed."""
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT COUNT(*) as cnt FROM tasks WHERE status = 'processing'"
        ).fetchone()
        return row["cnt"] if row else 0
    finally:
        conn.close()


def create_task(
    task_id: str,
    doc_id: str,
    model: str,
    file_name: str,
    work_dir: str,
    output_format: str = "json",
    source_folder: str = "",
    embed_images: bool = False,
    output_epub: bool = False,
) -> Dict[str, Any]:
    """Create a new task."""
    conn = _get_conn()
    try:
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT INTO tasks (task_id, doc_id, model, status, progress, file_name, work_dir, output_format, source_folder, embed_images, output_epub, created_at, updated_at)
            VALUES (?, ?, ?, 'pending', 'Task queued', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (task_id, doc_id, model, file_name, work_dir, output_format, source_folder, int(bool(embed_images)), int(bool(output_epub)), now, now),
        )
        conn.commit()
        return {
            "task_id": task_id,
            "doc_id": doc_id,
            "model": model,
            "status": "pending",
            "progress": "Task queued",
            "file_name": file_name,
            "work_dir": work_dir,
            "output_format": output_format,
            "source_folder": source_folder,
            "embed_images": int(bool(embed_images)),
            "output_epub": int(bool(output_epub)),
            "created_at": now,
            "updated_at": now,
            "error": "",
        }
    finally:
        conn.close()


def list_recent_tasks(limit: int = 100) -> List[Dict[str, Any]]:
    """Recent tasks for the monitor page, newest first.

    The heavy ``result`` column is replaced by a boolean: the monitor list
    shows one row per task, and full results belong to the detail endpoint.
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            """
            SELECT task_id, doc_id, model, status, progress, file_name,
                   error, output_format, created_at, updated_at,
                   CASE WHEN result IS NOT NULL AND result != '' THEN 1 ELSE 0 END
                       AS has_result
            FROM tasks ORDER BY updated_at DESC LIMIT ?
            """,
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_task_status(task_id: str) -> Optional[Dict[str, Any]]:
    """Get the current status of a task."""
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM tasks WHERE task_id = ?", (task_id,)
        ).fetchone()
        if not row:
            return None
        return dict(row)
    finally:
        conn.close()


def update_task_status(
    task_id: str,
    status: str,
    progress: str,
    error: Optional[str] = None,
) -> None:
    """Update the status of a task."""
    conn = _get_conn()
    try:
        now = datetime.now(timezone.utc).isoformat()
        if error is not None:
            conn.execute(
                """
                UPDATE tasks SET status = ?, progress = ?, error = ?, updated_at = ?
                WHERE task_id = ?
                """,
                (status, progress, error, now, task_id),
            )
        else:
            conn.execute(
                """
                UPDATE tasks SET status = ?, progress = ?, updated_at = ?
                WHERE task_id = ?
                """,
                (status, progress, now, task_id),
            )
        conn.commit()
    finally:
        conn.close()


def save_task_result(task_id: str, result: Dict[str, Any]) -> None:
    """Save the processing result for a task."""
    conn = _get_conn()
    try:
        result_json = json.dumps(result, ensure_ascii=False)
        conn.execute(
            "UPDATE tasks SET result = ? WHERE task_id = ?",
            (result_json, task_id),
        )
        conn.commit()
    finally:
        conn.close()


def set_task_inferred_path(task_id: str, inferred_path: str) -> None:
    """Record the inference-stage elements JSON a retoc replay can re-read.

    The file lives under the task's work dir, so its readability ends with
    the dir's TTL; the retoc endpoint turns a missing file into a 409.
    """
    conn = _get_conn()
    try:
        conn.execute(
            "UPDATE tasks SET inferred_path = ? WHERE task_id = ?",
            (inferred_path, task_id),
        )
        conn.commit()
    finally:
        conn.close()


def record_retoc_override(
    task_id: str,
    doc_id: str,
    overrides: Dict[str, Any],
    fingerprint: str,
    level_changes: int,
) -> None:
    """Append one retoc override to the distillation ledger (§2.7).

    *overrides* is the flattened rule-id -> value mapping (the retoc
    service normalizes it before calling); rows are written only when a
    replay actually changed the tree. The distiller reads this ledger
    read-only — nothing here reads it back into a running pack.
    """
    conn = _get_conn()
    try:
        conn.execute(
            "INSERT INTO retoc_history (task_id, doc_id, overrides, fingerprint, level_changes)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                task_id,
                doc_id,
                json.dumps(overrides, ensure_ascii=False, sort_keys=True),
                fingerprint,
                level_changes,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def list_retoc_history(limit: int = 500) -> List[Dict[str, Any]]:
    """Most recent retoc overrides, oldest first within the returned slice."""
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT task_id, doc_id, overrides, fingerprint, level_changes, created_at"
            " FROM retoc_history ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "task_id": row["task_id"],
            "doc_id": row["doc_id"],
            "overrides": json.loads(row["overrides"] or "{}"),
            "fingerprint": row["fingerprint"],
            "level_changes": row["level_changes"],
            "created_at": row["created_at"],
        }
        for row in reversed(rows)
    ]


def get_task_result(task_id: str) -> Optional[Dict[str, Any]]:
    """Get the processing result for a task."""
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT result FROM tasks WHERE task_id = ?", (task_id,)
        ).fetchone()
        if not row or not row["result"]:
            return None
        return json.loads(row["result"])
    finally:
        conn.close()


def pop_task() -> Optional[str]:
    """
    Atomically claim the next pending task.
    Returns task_id or None if no task available.

    A single UPDATE ... RETURNING: a SELECT-then-UPDATE would let two worker
    processes claim the same document between the two statements.
    """
    conn = _get_conn()
    try:
        now = datetime.now(timezone.utc).isoformat()
        row = conn.execute(
            """
            UPDATE tasks SET status = 'processing', progress = 'Claimed by worker', updated_at = ?
            WHERE task_id = (
                SELECT task_id FROM tasks WHERE status = 'pending'
                ORDER BY created_at LIMIT 1
            )
            AND status = 'pending'
            RETURNING task_id
            """,
            (now,),
        ).fetchone()
        conn.commit()
        return row["task_id"] if row else None
    finally:
        conn.close()


def reset_stale_processing_tasks() -> int:
    """
    Re-queue tasks stuck in 'processing' (e.g. the worker crashed or was
    killed mid-document). Called by a worker at startup, so a fresh worker
    always picks the orphaned document back up. Returns the number reset.
    """
    conn = _get_conn()
    try:
        now = datetime.now(timezone.utc).isoformat()
        cursor = conn.execute(
            """
            UPDATE tasks SET status = 'pending', progress = '', updated_at = ?
            WHERE status = 'processing'
            """,
            (now,),
        )
        conn.commit()
        return cursor.rowcount
    finally:
        conn.close()


def cleanup_old_tasks() -> int:
    """Delete tasks older than TTL. Returns count of deleted tasks."""
    conn = _get_conn()
    try:
        cutoff = datetime.now(timezone.utc).isoformat()
        # Keep completed/failed tasks for TTL, delete old ones
        cursor = conn.execute(
            """
            DELETE FROM tasks
            WHERE status IN ('completed', 'failed')
            AND datetime(updated_at) < datetime(?, '-' || ? || ' seconds')
            """,
            (cutoff, TASK_TTL_SECONDS),
        )
        count = cursor.rowcount
        conn.commit()
        return count
    finally:
        conn.close()