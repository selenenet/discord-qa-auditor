from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _author_display_name(author: dict[str, Any] | None) -> str:
    if not author:
        return "Unknown"
    return (
        author.get("global_name")
        or author.get("username")
        or str(author.get("id", "Unknown"))
    )


class AuditDB:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    username TEXT,
                    global_name TEXT,
                    avatar TEXT,
                    clan_tag TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS channels (
                    channel_id TEXT PRIMARY KEY,
                    name TEXT,
                    parent_id TEXT,
                    channel_type INTEGER,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    id_int INTEGER NOT NULL,
                    channel_id TEXT NOT NULL,
                    parent_channel_id TEXT,
                    author_id TEXT NOT NULL,
                    author_name TEXT,
                    content TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    edited_timestamp TEXT,
                    msg_type INTEGER NOT NULL DEFAULT 0,
                    reply_to_message_id TEXT,
                    reply_to_channel_id TEXT,
                    reply_to_author_id TEXT,
                    mentions_json TEXT NOT NULL DEFAULT '[]',
                    attachments_json TEXT NOT NULL DEFAULT '[]',
                    embeds_count INTEGER NOT NULL DEFAULT 0,
                    reactions_count INTEGER NOT NULL DEFAULT 0,
                    reactions_json TEXT NOT NULL DEFAULT '[]',
                    is_context_only INTEGER NOT NULL DEFAULT 0,
                    raw_json TEXT,
                    fetched_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_messages_author_id_int
                    ON messages(author_id, id_int DESC);
                CREATE INDEX IF NOT EXISTS idx_messages_channel_id_int
                    ON messages(channel_id, id_int DESC);
                CREATE INDEX IF NOT EXISTS idx_messages_reply_to
                    ON messages(reply_to_message_id);

                CREATE TABLE IF NOT EXISTS context_links (
                    target_message_id TEXT PRIMARY KEY,
                    channel_id TEXT NOT NULL,
                    referenced_message_id TEXT,
                    around_ids_json TEXT NOT NULL DEFAULT '[]',
                    hydrated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS fetch_jobs (
                    job_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    requested INTEGER NOT NULL,
                    retrieved INTEGER NOT NULL DEFAULT 0,
                    total_results INTEGER,
                    eta_seconds INTEGER,
                    partial INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT,
                    channels_json TEXT NOT NULL DEFAULT '[]',
                    min_id TEXT,
                    max_id TEXT,
                    note TEXT,
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    finished_at TEXT
                );

                CREATE TABLE IF NOT EXISTS audit_reports (
                    report_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    applicant_name TEXT,
                    verdict TEXT,
                    overall_score REAL,
                    report_path TEXT,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS classification_schemas (
                    user_id TEXT PRIMARY KEY,
                    categories_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ai_message_labels (
                    user_id TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    category_code TEXT NOT NULL,
                    is_auto_emoji INTEGER NOT NULL DEFAULT 0,
                    note TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, message_id)
                );

                CREATE INDEX IF NOT EXISTS idx_ai_labels_user_cat
                    ON ai_message_labels(user_id, category_code);

                CREATE TABLE IF NOT EXISTS classification_sessions (
                    session_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    batch_size INTEGER NOT NULL DEFAULT 200,
                    categories_json TEXT NOT NULL,
                    all_ids_json TEXT NOT NULL,
                    pending_ids_json TEXT NOT NULL,
                    auto_emoji_count INTEGER NOT NULL DEFAULT 0,
                    scope_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                """
            )
            # Trigram FTS5 enables fast Chinese/CJK substring matching
            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts
                    USING fts5(id UNINDEXED, author_id UNINDEXED, content, tokenize='trigram');
                    """
                )
            except sqlite3.OperationalError:
                # Fallback if SQLite build lacks trigram tokenizer
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts
                    USING fts5(id UNINDEXED, author_id UNINDEXED, content);
                    """
                )

    def upsert_channels(self, channels: Iterable[dict[str, Any]]) -> None:
        now = _utc_now_iso()
        rows = []
        for ch in channels:
            cid = str(ch.get("id") or ch.get("channel_id") or "")
            if not cid:
                continue
            rows.append(
                (
                    cid,
                    ch.get("name"),
                    str(ch["parent_id"]) if ch.get("parent_id") else None,
                    ch.get("type"),
                    now,
                )
            )
        if not rows:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO channels(channel_id, name, parent_id, channel_type, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET
                    name = COALESCE(excluded.name, channels.name),
                    parent_id = COALESCE(excluded.parent_id, channels.parent_id),
                    channel_type = COALESCE(excluded.channel_type, channels.channel_type),
                    updated_at = excluded.updated_at
                """,
                rows,
            )

    def get_channel_map(self) -> dict[str, dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM channels").fetchall()
        return {r["channel_id"]: dict(r) for r in rows}

    def upsert_messages(
        self,
        raw_messages: Iterable[dict[str, Any]],
        *,
        is_context_only: bool = False,
        thread_parent_map: dict[str, str] | None = None,
    ) -> int:
        now = _utc_now_iso()
        thread_parent_map = thread_parent_map or {}
        user_rows: dict[str, tuple[Any, ...]] = {}
        msg_rows: list[tuple[Any, ...]] = []
        fts_rows: list[tuple[str, str, str]] = []

        for m in raw_messages:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            mid = str(m["id"])
            try:
                mid_int = int(mid)
            except ValueError:
                continue

            cid = str(m.get("channel_id", ""))
            parent_cid = thread_parent_map.get(cid)
            author = m.get("author") or {}
            author_id = str(author.get("id", ""))
            author_name = _author_display_name(author)

            if author_id:
                clan = author.get("clan") or author.get("primary_guild") or {}
                user_rows[author_id] = (
                    author_id,
                    author.get("username"),
                    author.get("global_name"),
                    author.get("avatar"),
                    clan.get("tag") if isinstance(clan, dict) else None,
                    now,
                )

            ref = m.get("message_reference") or {}
            reply_to_mid = str(ref["message_id"]) if ref.get("message_id") else None
            reply_to_cid = str(ref["channel_id"]) if ref.get("channel_id") else None

            reply_to_author_id: str | None = None
            ref_msg = m.get("referenced_message")
            if isinstance(ref_msg, dict) and ref_msg.get("author"):
                reply_to_author_id = str(ref_msg["author"].get("id", "")) or None

            mentions_raw = m.get("mentions") or []
            mentions_clean = []
            for u in mentions_raw:
                if isinstance(u, dict) and u.get("id"):
                    uid = str(u["id"])
                    mentions_clean.append(
                        {
                            "id": uid,
                            "username": u.get("username"),
                            "global_name": u.get("global_name"),
                        }
                    )
                    if uid not in user_rows:
                        u_clan = u.get("clan") or u.get("primary_guild") or {}
                        user_rows[uid] = (
                            uid,
                            u.get("username"),
                            u.get("global_name"),
                            u.get("avatar"),
                            u_clan.get("tag") if isinstance(u_clan, dict) else None,
                            now,
                        )

            # In Discord replies (type 19), the first mention is typically the replied-to user
            if not reply_to_author_id and m.get("type") == 19 and mentions_clean:
                reply_to_author_id = mentions_clean[0]["id"]

            attachments_raw = m.get("attachments") or []
            attachments_clean = [
                {
                    "id": str(a.get("id", "")),
                    "filename": a.get("filename", ""),
                    "content_type": a.get("content_type", ""),
                    "size": a.get("size", 0),
                    "url": a.get("url", ""),
                }
                for a in attachments_raw
                if isinstance(a, dict)
            ]

            reactions_raw = m.get("reactions") or []
            reactions_clean = []
            reactions_count = 0
            for r in reactions_raw:
                if isinstance(r, dict):
                    cnt = int(r.get("count", 0) or 0)
                    reactions_count += cnt
                    emoji = r.get("emoji") or {}
                    reactions_clean.append(
                        {"name": emoji.get("name", ""), "count": cnt}
                    )

            content = m.get("content") or ""
            msg_rows.append(
                (
                    mid,
                    mid_int,
                    cid,
                    parent_cid,
                    author_id,
                    author_name,
                    content,
                    m.get("timestamp") or "",
                    m.get("edited_timestamp"),
                    int(m.get("type", 0) or 0),
                    reply_to_mid,
                    reply_to_cid,
                    reply_to_author_id,
                    json.dumps(mentions_clean, ensure_ascii=False),
                    json.dumps(attachments_clean, ensure_ascii=False),
                    len(m.get("embeds") or []),
                    reactions_count,
                    json.dumps(reactions_clean, ensure_ascii=False),
                    1 if is_context_only else 0,
                    json.dumps(m, ensure_ascii=False),
                    now,
                )
            )
            fts_rows.append((mid, author_id, content))

        if not msg_rows:
            return 0

        with self._connect() as conn:
            if user_rows:
                conn.executemany(
                    """
                    INSERT INTO users(user_id, username, global_name, avatar, clan_tag, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        username = COALESCE(excluded.username, users.username),
                        global_name = COALESCE(excluded.global_name, users.global_name),
                        avatar = COALESCE(excluded.avatar, users.avatar),
                        clan_tag = COALESCE(excluded.clan_tag, users.clan_tag),
                        updated_at = excluded.updated_at
                    """,
                    list(user_rows.values()),
                )

            # Note: if a message was previously stored as context_only=1 and is now fetched as
            # primary applicant history (is_context_only=0), upgrade is_context_only to 0.
            conn.executemany(
                """
                INSERT INTO messages(
                    id, id_int, channel_id, parent_channel_id, author_id, author_name,
                    content, timestamp, edited_timestamp, msg_type,
                    reply_to_message_id, reply_to_channel_id, reply_to_author_id,
                    mentions_json, attachments_json, embeds_count,
                    reactions_count, reactions_json, is_context_only, raw_json, fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    parent_channel_id = COALESCE(excluded.parent_channel_id, messages.parent_channel_id),
                    author_name = COALESCE(excluded.author_name, messages.author_name),
                    content = excluded.content,
                    edited_timestamp = excluded.edited_timestamp,
                    reply_to_author_id = COALESCE(excluded.reply_to_author_id, messages.reply_to_author_id),
                    reactions_count = MAX(excluded.reactions_count, messages.reactions_count),
                    reactions_json = CASE
                        WHEN excluded.reactions_count >= messages.reactions_count
                        THEN excluded.reactions_json ELSE messages.reactions_json END,
                    is_context_only = MIN(messages.is_context_only, excluded.is_context_only),
                    raw_json = excluded.raw_json,
                    fetched_at = excluded.fetched_at
                """,
                msg_rows,
            )

            # Keep FTS synchronized (delete & re-insert updated IDs)
            ids = [(r[0],) for r in fts_rows]
            conn.executemany("DELETE FROM messages_fts WHERE id = ?", ids)
            conn.executemany(
                "INSERT INTO messages_fts(id, author_id, content) VALUES (?, ?, ?)",
                fts_rows,
            )

        return len(msg_rows)

    def get_user_info(self, user_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (str(user_id),)
            ).fetchone()
        return dict(row) if row else None

    def get_user_cache_summary(
        self,
        user_id: str,
        *,
        channel_ids: list[str] | None = None,
        min_id: str | None = None,
        max_id: str | None = None,
    ) -> dict[str, Any]:
        clauses = ["m.author_id = ?", "m.is_context_only = 0"]
        params: list[Any] = [str(user_id)]
        if channel_ids:
            ph = ",".join("?" for _ in channel_ids)
            clauses.append(f"(m.channel_id IN ({ph}) OR m.parent_channel_id IN ({ph}))")
            params.extend(channel_ids)
            params.extend(channel_ids)
        if min_id:
            clauses.append("m.id_int >= ?")
            params.append(int(min_id))
        if max_id:
            clauses.append("m.id_int <= ?")
            params.append(int(max_id))
        where_sql = " AND ".join(clauses)
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS cached_count,
                    MIN(m.id_int) AS oldest_id_int,
                    MAX(m.id_int) AS newest_id_int,
                    MIN(m.timestamp) AS oldest_ts,
                    MAX(m.timestamp) AS newest_ts
                FROM messages m
                WHERE {where_sql}
                """,
                params,
            ).fetchone()
            hydrated_row = conn.execute(
                f"""
                SELECT COUNT(*) AS hydrated_count
                FROM context_links cl
                JOIN messages m ON m.id = cl.target_message_id
                WHERE {where_sql}
                """,
                params,
            ).fetchone()
        return {
            "cached_count": int(row["cached_count"] or 0),
            "oldest_id": str(row["oldest_id_int"]) if row["oldest_id_int"] else None,
            "newest_id": str(row["newest_id_int"]) if row["newest_id_int"] else None,
            "oldest_timestamp": row["oldest_ts"],
            "newest_timestamp": row["newest_ts"],
            "hydrated_context_count": int(hydrated_row["hydrated_count"] or 0),
        }

    def get_user_messages(
        self,
        user_id: str,
        *,
        channel_ids: list[str] | None = None,
        min_id: str | None = None,
        max_id: str | None = None,
        keyword: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["author_id = ?", "is_context_only = 0"]
        params: list[Any] = [str(user_id)]
        if channel_ids:
            ph = ",".join("?" for _ in channel_ids)
            clauses.append(f"(channel_id IN ({ph}) OR parent_channel_id IN ({ph}))")
            params.extend(channel_ids)
            params.extend(channel_ids)
        if min_id:
            clauses.append("id_int >= ?")
            params.append(int(min_id))
        if max_id:
            clauses.append("id_int <= ?")
            params.append(int(max_id))
        if keyword and keyword.strip():
            kw = keyword.strip()
            if len(kw) >= 3:
                clauses.append(
                    "id IN (SELECT id FROM messages_fts WHERE author_id = ? AND messages_fts MATCH ?)"
                )
                # Escape quotes for FTS5 phrase match
                escaped = '"' + kw.replace('"', '""') + '"'
                params.extend([str(user_id), escaped])
            else:
                clauses.append("INSTR(LOWER(content), LOWER(?)) > 0")
                params.append(kw)

        where_sql = " AND ".join(clauses)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    id, id_int, channel_id, parent_channel_id, author_id, author_name,
                    content, timestamp, edited_timestamp, msg_type,
                    reply_to_message_id, reply_to_channel_id, reply_to_author_id,
                    mentions_json, attachments_json, embeds_count,
                    reactions_count, reactions_json
                FROM messages
                WHERE {where_sql}
                ORDER BY id_int DESC
                """,
                params,
            ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["mentions"] = json.loads(d.pop("mentions_json") or "[]")
            d["attachments"] = json.loads(d.pop("attachments_json") or "[]")
            d["reactions"] = json.loads(d.pop("reactions_json") or "[]")
            result.append(d)
        return result

    def get_messages_by_ids(self, message_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        ids = [str(mid) for mid in message_ids if mid]
        if not ids:
            return {}
        ph = ",".join("?" for _ in ids)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    id, id_int, channel_id, parent_channel_id, author_id, author_name,
                    content, timestamp, edited_timestamp, msg_type,
                    reply_to_message_id, reply_to_channel_id, reply_to_author_id,
                    mentions_json, attachments_json, embeds_count,
                    reactions_count, reactions_json
                FROM messages
                WHERE id IN ({ph})
                """,
                ids,
            ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            d["mentions"] = json.loads(d.pop("mentions_json") or "[]")
            d["attachments"] = json.loads(d.pop("attachments_json") or "[]")
            d["reactions"] = json.loads(d.pop("reactions_json") or "[]")
            out[d["id"]] = d
        return out

    def save_context_link(
        self,
        target_message_id: str,
        channel_id: str,
        referenced_message_id: str | None,
        around_ids: list[str],
    ) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO context_links(
                    target_message_id, channel_id, referenced_message_id, around_ids_json, hydrated_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(target_message_id) DO UPDATE SET
                    referenced_message_id = COALESCE(excluded.referenced_message_id, context_links.referenced_message_id),
                    around_ids_json = excluded.around_ids_json,
                    hydrated_at = excluded.hydrated_at
                """,
                (
                    str(target_message_id),
                    str(channel_id),
                    str(referenced_message_id) if referenced_message_id else None,
                    json.dumps(around_ids),
                    now,
                ),
            )

    def get_context_link(self, target_message_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM context_links WHERE target_message_id = ?",
                (str(target_message_id),),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["around_ids"] = json.loads(d.pop("around_ids_json") or "[]")
        return d

    def get_hydrated_context_bundle(self, target_message_id: str) -> dict[str, Any] | None:
        link = self.get_context_link(target_message_id)
        if not link:
            return None
        needed_ids = set(link["around_ids"])
        needed_ids.add(str(target_message_id))
        if link.get("referenced_message_id"):
            needed_ids.add(str(link["referenced_message_id"]))
        msgs = self.get_messages_by_ids(needed_ids)
        target = msgs.get(str(target_message_id))
        if not target:
            return None
        ref_msg = (
            msgs.get(str(link["referenced_message_id"]))
            if link.get("referenced_message_id")
            else None
        )
        around_msgs = [msgs[mid] for mid in link["around_ids"] if mid in msgs]
        around_msgs.sort(key=lambda x: x["id_int"])
        return {
            "target": target,
            "referenced_message": ref_msg,
            "around_messages": around_msgs,
            "hydrated_at": link["hydrated_at"],
        }

    # --- Fetch Jobs ---
    def save_fetch_job(self, job: dict[str, Any]) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO fetch_jobs(
                    job_id, user_id, status, requested, retrieved, total_results,
                    eta_seconds, partial, error_code, channels_json, min_id, max_id,
                    note, started_at, updated_at, finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    status = excluded.status,
                    retrieved = excluded.retrieved,
                    total_results = COALESCE(excluded.total_results, fetch_jobs.total_results),
                    eta_seconds = excluded.eta_seconds,
                    partial = excluded.partial,
                    error_code = excluded.error_code,
                    note = excluded.note,
                    updated_at = excluded.updated_at,
                    finished_at = excluded.finished_at
                """,
                (
                    job["job_id"],
                    job["user_id"],
                    job["status"],
                    int(job.get("requested", 0)),
                    int(job.get("retrieved", 0)),
                    job.get("total_results"),
                    job.get("eta_seconds"),
                    1 if job.get("partial") else 0,
                    job.get("error_code"),
                    json.dumps(job.get("channels") or []),
                    job.get("min_id"),
                    job.get("max_id"),
                    job.get("note"),
                    job.get("started_at") or now,
                    now,
                    job.get("finished_at"),
                ),
            )

    def get_fetch_job(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM fetch_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["channels"] = json.loads(d.pop("channels_json") or "[]")
        d["partial"] = bool(d["partial"])
        return d

    def list_recent_jobs(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM fetch_jobs ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["channels"] = json.loads(d.pop("channels_json") or "[]")
            d["partial"] = bool(d["partial"])
            out.append(d)
        return out

    # --- Saved Reports ---
    def save_audit_report(
        self,
        report_id: str,
        user_id: str,
        applicant_name: str,
        verdict: str,
        overall_score: float,
        report_path: str,
        payload: dict[str, Any],
    ) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_reports(
                    report_id, user_id, applicant_name, verdict, overall_score,
                    report_path, payload_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(report_id) DO UPDATE SET
                    applicant_name = excluded.applicant_name,
                    verdict = excluded.verdict,
                    overall_score = excluded.overall_score,
                    report_path = excluded.report_path,
                    payload_json = excluded.payload_json
                """,
                (
                    report_id,
                    str(user_id),
                    applicant_name,
                    verdict,
                    float(overall_score),
                    report_path,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                ),
            )

    def list_audit_reports(self, user_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if user_id:
                rows = conn.execute(
                    """
                    SELECT report_id, user_id, applicant_name, verdict, overall_score, report_path, created_at
                    FROM audit_reports WHERE user_id = ? ORDER BY created_at DESC LIMIT ?
                    """,
                    (str(user_id), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT report_id, user_id, applicant_name, verdict, overall_score, report_path, created_at
                    FROM audit_reports ORDER BY created_at DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_audit_report_payload(self, report_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM audit_reports WHERE report_id = ?",
                (report_id,),
            ).fetchone()
        if not row:
            return None
        return json.loads(row["payload_json"])

    # --- AI Semantic Classification ---
    def save_classification_schema(
        self, user_id: str, categories: list[dict[str, Any]]
    ) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO classification_schemas(user_id, categories_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    categories_json = excluded.categories_json,
                    updated_at = excluded.updated_at
                """,
                (str(user_id), json.dumps(categories, ensure_ascii=False), now),
            )

    def get_classification_schema(self, user_id: str) -> list[dict[str, Any]] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT categories_json FROM classification_schemas WHERE user_id = ?",
                (str(user_id),),
            ).fetchone()
        return json.loads(row["categories_json"]) if row else None

    def clear_ai_labels(
        self, user_id: str, message_ids: list[str] | None = None
    ) -> None:
        with self._connect() as conn:
            if message_ids is None:
                conn.execute(
                    "DELETE FROM ai_message_labels WHERE user_id = ?", (str(user_id),)
                )
            elif message_ids:
                ph = ",".join("?" for _ in message_ids)
                conn.execute(
                    f"DELETE FROM ai_message_labels WHERE user_id = ? AND message_id IN ({ph})",
                    [str(user_id), *message_ids],
                )

    def upsert_ai_labels(
        self,
        user_id: str,
        items: list[tuple[str, str, bool, str | None]],
    ) -> int:
        """Upsert (message_id, category_code, is_auto_emoji, note) rows."""
        if not items:
            return 0
        now = _utc_now_iso()
        uid = str(user_id)
        rows = [
            (uid, str(mid), str(code), 1 if is_auto else 0, note, now)
            for mid, code, is_auto, note in items
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO ai_message_labels(
                    user_id, message_id, category_code, is_auto_emoji, note, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, message_id) DO UPDATE SET
                    category_code = excluded.category_code,
                    is_auto_emoji = excluded.is_auto_emoji,
                    note = COALESCE(excluded.note, ai_message_labels.note),
                    updated_at = excluded.updated_at
                """,
                rows,
            )
        return len(rows)

    def get_ai_labels_map(
        self, user_id: str, message_ids: Iterable[str] | None = None
    ) -> dict[str, dict[str, Any]]:
        uid = str(user_id)
        with self._connect() as conn:
            if message_ids is not None:
                ids = [str(m) for m in message_ids]
                if not ids:
                    return {}
                ph = ",".join("?" for _ in ids)
                rows = conn.execute(
                    f"""
                    SELECT message_id, category_code, is_auto_emoji, note, updated_at
                    FROM ai_message_labels
                    WHERE user_id = ? AND message_id IN ({ph})
                    """,
                    [uid, *ids],
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT message_id, category_code, is_auto_emoji, note, updated_at
                    FROM ai_message_labels
                    WHERE user_id = ?
                    """,
                    (uid,),
                ).fetchall()
        return {
            r["message_id"]: {
                "code": r["category_code"],
                "is_auto_emoji": bool(r["is_auto_emoji"]),
                "note": r["note"],
            }
            for r in rows
        }

    def save_classification_session(
        self,
        *,
        session_id: str,
        user_id: str,
        batch_size: int,
        categories: list[dict[str, Any]],
        all_ids: list[str],
        pending_ids: list[str],
        auto_emoji_count: int,
        scope: dict[str, Any],
    ) -> None:
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO classification_sessions(
                    session_id, user_id, batch_size, categories_json,
                    all_ids_json, pending_ids_json, auto_emoji_count, scope_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    batch_size = excluded.batch_size,
                    categories_json = excluded.categories_json,
                    all_ids_json = excluded.all_ids_json,
                    pending_ids_json = excluded.pending_ids_json,
                    auto_emoji_count = excluded.auto_emoji_count,
                    scope_json = excluded.scope_json
                """,
                (
                    session_id,
                    str(user_id),
                    int(batch_size),
                    json.dumps(categories, ensure_ascii=False),
                    json.dumps(all_ids),
                    json.dumps(pending_ids),
                    int(auto_emoji_count),
                    json.dumps(scope, ensure_ascii=False),
                    now,
                ),
            )

    def get_classification_session(self, session_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM classification_sessions WHERE session_id = ?",
                (str(session_id),),
            ).fetchone()
        if not row:
            return None
        return {
            "session_id": row["session_id"],
            "user_id": row["user_id"],
            "batch_size": int(row["batch_size"]),
            "categories": json.loads(row["categories_json"]),
            "all_ids": json.loads(row["all_ids_json"]),
            "pending_ids": json.loads(row["pending_ids_json"]),
            "auto_emoji_count": int(row["auto_emoji_count"]),
            "scope": json.loads(row["scope_json"] or "{}"),
            "created_at": row["created_at"],
        }
