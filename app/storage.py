from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app.models import AlertRecord, LeadItem, RawLead, ScoringProfile
from app.scorer import compute_url_hash, score_lead_deterministic


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class LeadStore:
    """SQLite persistence layer with URL-hash deduplication, settings, and alert outbox."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS leads (
                    id TEXT PRIMARY KEY,
                    url_hash TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    source TEXT NOT NULL,
                    url TEXT NOT NULL,
                    published_at TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    budget_hint TEXT NOT NULL,
                    matched_tags TEXT NOT NULL,
                    score INTEGER NOT NULL,
                    priority TEXT NOT NULL,
                    pitch_angle TEXT NOT NULL,
                    first_seen_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lead_id TEXT NOT NULL,
                    lead_title TEXT NOT NULL,
                    score INTEGER NOT NULL,
                    channel TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_preview TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            now = _utc_now_iso()
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                ("scoring_profile", ScoringProfile().model_dump_json(), now),
            )
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                (
                    "pipeline_metrics",
                    json.dumps(
                        {
                            "duplicates_filtered": 0,
                            "total_scans": 0,
                            "last_scan_at": None,
                        }
                    ),
                    now,
                ),
            )

    @staticmethod
    def _row_to_lead(row: sqlite3.Row) -> LeadItem:
        return LeadItem(
            id=row["id"],
            title=row["title"],
            source=row["source"],
            url=row["url"],
            published_at=row["published_at"],
            summary=row["summary"],
            budget_hint=row["budget_hint"],
            matched_tags=json.loads(row["matched_tags"]),
            score=int(row["score"]),
            priority=row["priority"],
            pitch_angle=row["pitch_angle"],
            first_seen_at=row["first_seen_at"],
        )

    @staticmethod
    def _row_to_alert(row: sqlite3.Row) -> AlertRecord:
        return AlertRecord(
            id=int(row["id"]),
            lead_id=row["lead_id"],
            lead_title=row["lead_title"],
            score=int(row["score"]),
            channel=row["channel"],
            mode=row["mode"],
            status=row["status"],
            payload_preview=row["payload_preview"],
            created_at=row["created_at"],
        )

    def get_profile(self) -> ScoringProfile:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'scoring_profile'"
            ).fetchone()
        if not row:
            return ScoringProfile()
        return ScoringProfile.model_validate_json(row["value"])

    def save_profile(self, profile: ScoringProfile) -> ScoringProfile:
        cleaned = ScoringProfile(
            target_keywords=list(
                dict.fromkeys(k.strip().lower() for k in profile.target_keywords if k.strip())
            ),
            negative_keywords=list(
                dict.fromkeys(k.strip().lower() for k in profile.negative_keywords if k.strip())
            ),
            min_alert_score=profile.min_alert_score,
        )
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES ('scoring_profile', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (cleaned.model_dump_json(), now),
            )
        return cleaned

    def upsert_leads(self, leads: list[LeadItem]) -> tuple[list[LeadItem], int]:
        """Insert unseen leads deduplicated by canonical URL SHA-256 hash.

        Returns (newly_inserted_leads, duplicate_count).
        """
        inserted: list[LeadItem] = []
        duplicate_count = 0

        with self._connect() as conn:
            for lead in leads:
                url_hash = compute_url_hash(lead.url)
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO leads (
                        id, url_hash, title, source, url, published_at, summary,
                        budget_hint, matched_tags, score, priority, pitch_angle, first_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        lead.id,
                        url_hash,
                        lead.title,
                        lead.source,
                        lead.url,
                        lead.published_at,
                        lead.summary,
                        lead.budget_hint,
                        json.dumps(lead.matched_tags),
                        lead.score,
                        lead.priority,
                        lead.pitch_angle,
                        lead.first_seen_at,
                    ),
                )
                if cursor.rowcount == 1:
                    inserted.append(lead)
                else:
                    duplicate_count += 1

            # Update scan metrics atomically
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'pipeline_metrics'"
            ).fetchone()
            metrics = json.loads(row["value"]) if row else {
                "duplicates_filtered": 0,
                "total_scans": 0,
                "last_scan_at": None,
            }
            metrics["duplicates_filtered"] = int(metrics.get("duplicates_filtered", 0)) + duplicate_count
            metrics["total_scans"] = int(metrics.get("total_scans", 0)) + 1
            metrics["last_scan_at"] = _utc_now_iso()
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES ('pipeline_metrics', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (json.dumps(metrics), _utc_now_iso()),
            )

        return inserted, duplicate_count

    def list_leads(
        self,
        priority: str | None = None,
        query: str | None = None,
    ) -> list[LeadItem]:
        clauses: list[str] = []
        params: list[str] = []

        if priority and priority.upper() in {"HIGH", "MEDIUM", "LOW"}:
            clauses.append("priority = ?")
            params.append(priority.upper())

        if query and query.strip():
            like = f"%{query.strip().lower()}%"
            clauses.append(
                "(LOWER(title) LIKE ? OR LOWER(summary) LIKE ? OR LOWER(source) LIKE ? OR LOWER(matched_tags) LIKE ?)"
            )
            params.extend([like, like, like, like])

        sql = "SELECT * FROM leads"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY score DESC, published_at DESC, first_seen_at DESC"

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_lead(row) for row in rows]

    def get_lead(self, lead_id: str) -> LeadItem | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return self._row_to_lead(row) if row else None

    def update_lead_scoring(self, lead: LeadItem) -> None:
        """Persist updated score, priority, and pitch angle after LLM enrichment."""
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE leads
                SET score = ?, priority = ?, pitch_angle = ?
                WHERE id = ?
                """,
                (lead.score, lead.priority, lead.pitch_angle, lead.id),
            )

    def rescore_all(self, profile: ScoringProfile | None = None) -> list[LeadItem]:
        active_profile = profile or self.get_profile()
        existing = self.list_leads()
        rescored: list[LeadItem] = []

        with self._connect() as conn:
            for item in existing:
                raw = RawLead(
                    title=item.title,
                    source=item.source,
                    url=item.url,
                    published_at=item.published_at,
                    summary=item.summary,
                    budget_hint=item.budget_hint,
                )
                updated = score_lead_deterministic(
                    raw,
                    active_profile,
                    first_seen_at=item.first_seen_at,
                )
                conn.execute(
                    """
                    UPDATE leads
                    SET matched_tags = ?, score = ?, priority = ?, pitch_angle = ?
                    WHERE id = ?
                    """,
                    (
                        json.dumps(updated.matched_tags),
                        updated.score,
                        updated.priority,
                        updated.pitch_angle,
                        item.id,
                    ),
                )
                rescored.append(updated)

        rescored.sort(key=lambda x: (x.score, x.published_at), reverse=True)
        return rescored

    def record_alert(
        self,
        lead_id: str,
        lead_title: str,
        score: int,
        channel: str,
        mode: str,
        status: str,
        payload_preview: str,
    ) -> AlertRecord:
        created_at = _utc_now_iso()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO alerts (lead_id, lead_title, score, channel, mode, status, payload_preview, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (lead_id, lead_title, score, channel, mode, status, payload_preview, created_at),
            )
            alert_id = int(cursor.lastrowid)

        return AlertRecord(
            id=alert_id,
            lead_id=lead_id,
            lead_title=lead_title,
            score=score,
            channel=channel,
            mode=mode,
            status=status,
            payload_preview=payload_preview,
            created_at=created_at,
        )

    def list_alerts(self, limit: int = 30) -> list[AlertRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM alerts ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_alert(row) for row in rows]

    def get_stats(self) -> dict:
        with self._connect() as conn:
            counts = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN priority = 'HIGH' THEN 1 ELSE 0 END) AS high_cnt,
                    SUM(CASE WHEN priority = 'MEDIUM' THEN 1 ELSE 0 END) AS med_cnt,
                    SUM(CASE WHEN priority = 'LOW' THEN 1 ELSE 0 END) AS low_cnt
                FROM leads
                """
            ).fetchone()
            alert_row = conn.execute("SELECT COUNT(*) AS cnt FROM alerts").fetchone()
            metrics_row = conn.execute(
                "SELECT value FROM settings WHERE key = 'pipeline_metrics'"
            ).fetchone()

        metrics = json.loads(metrics_row["value"]) if metrics_row else {}
        return {
            "total_leads": int(counts["total"] or 0),
            "high_priority_count": int(counts["high_cnt"] or 0),
            "medium_priority_count": int(counts["med_cnt"] or 0),
            "low_priority_count": int(counts["low_cnt"] or 0),
            "duplicates_filtered": int(metrics.get("duplicates_filtered", 0)),
            "alerts_count": int(alert_row["cnt"] or 0),
            "total_scans": int(metrics.get("total_scans", 0)),
            "last_scan_at": metrics.get("last_scan_at"),
        }
