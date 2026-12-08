from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3

DEFAULT_DB_PATH = Path(os.environ.get("PIPELINE_DB_PATH", "data/pipeline.db"))


def get_connection(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db(db_path: Path = DEFAULT_DB_PATH) -> None:
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS seen_tools (
                url_hash TEXT PRIMARY KEY,
                canonical_url TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                source TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('selected', 'benchmarked', 'published', 'rejected', 'failed')),
                first_seen_at TEXT NOT NULL,
                last_updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_seen_tools_updated
            ON seen_tools (last_updated_at);

            CREATE TABLE IF NOT EXISTS pipeline_runs (
                thread_id TEXT PRIMARY KEY,
                url_hash TEXT NOT NULL,
                stage TEXT NOT NULL CHECK (
                    stage IN (
                        'selected',
                        'benchmarking',
                        'awaiting_approval',
                        'publishing',
                        'published',
                        'rejected',
                        'failed'
                    )
                ),
                revision_count INTEGER NOT NULL DEFAULT 0,
                candidate_json TEXT NOT NULL,
                result_json TEXT,
                draft_json TEXT,
                linkedin_image_urn TEXT,
                linkedin_post_urn TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (url_hash) REFERENCES seen_tools(url_hash)
            );
            """
        )


def is_recently_processed(
    url_hash: str, cooldown_days: int = 30, db_path: Path = DEFAULT_DB_PATH
) -> bool:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=cooldown_days)).isoformat()
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT 1 FROM seen_tools
            WHERE url_hash = ?
              AND status IN ('benchmarked', 'published', 'rejected')
              AND last_updated_at >= ?
            """,
            (url_hash, cutoff),
        ).fetchone()
    return row is not None


def record_tool_status(
    url_hash: str,
    canonical_url: str,
    tool_name: str,
    source: str,
    status: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO seen_tools (url_hash, canonical_url, tool_name, source, status, first_seen_at, last_updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url_hash) DO UPDATE SET
                status = excluded.status,
                tool_name = excluded.tool_name,
                last_updated_at = excluded.last_updated_at
            """,
            (url_hash, canonical_url, tool_name, source, status, now, now),
        )


def save_pipeline_run(
    thread_id: str,
    url_hash: str,
    stage: str,
    candidate_json: str,
    result_json: str | None = None,
    draft_json: str | None = None,
    revision_count: int = 0,
    db_path: Path = DEFAULT_DB_PATH,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO pipeline_runs (
                thread_id, url_hash, stage, revision_count, candidate_json,
                result_json, draft_json, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(thread_id) DO UPDATE SET
                stage = excluded.stage,
                revision_count = excluded.revision_count,
                result_json = COALESCE(excluded.result_json, pipeline_runs.result_json),
                draft_json = COALESCE(excluded.draft_json, pipeline_runs.draft_json),
                updated_at = excluded.updated_at
            """,
            (
                thread_id,
                url_hash,
                stage,
                revision_count,
                candidate_json,
                result_json,
                draft_json,
                now,
                now,
            ),
        )


def transition_run_stage(
    thread_id: str,
    expected_stage: str,
    next_stage: str,
    db_path: Path = DEFAULT_DB_PATH,
) -> bool:
    """Atomic compare-and-swap guard to prevent duplicate Telegram button executions."""
    now = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        cur = conn.execute(
            """
            UPDATE pipeline_runs
            SET stage = ?, updated_at = ?
            WHERE thread_id = ? AND stage = ?
            """,
            (next_stage, now, thread_id, expected_stage),
        )
    return cur.rowcount == 1


def get_pipeline_run(thread_id: str, db_path: Path = DEFAULT_DB_PATH) -> dict | None:
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM pipeline_runs WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
    return dict(row) if row else None


if __name__ == "__main__":
    init_db()
    print(f"Initialized SQLite database at {DEFAULT_DB_PATH.resolve()}")