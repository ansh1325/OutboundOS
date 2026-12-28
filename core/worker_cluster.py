import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.social_pool import normalize_platform
from database import get_connection


class WorkerClusterManager:
    """
    Distributed Outreach Worker Coordinator:
    Allows local and remote worker nodes (e.g. Oracle Always Free ARM / VPS workers)
    to lease social & email execution batches cleanly via HTTP/JSON without SQLite locks,
    supporting horizontal cluster scaling from 1 laptop toward 5,000-10,000 touches/day.
    """

    def register_or_heartbeat(
        self,
        worker_id: str,
        hostname: str = "",
        platforms: Optional[List[str]] = None,
        max_concurrency: int = 2,
    ) -> Dict[str, Any]:
        wid = (worker_id or "").strip()[:64]
        if not wid:
            raise ValueError("worker_id required")
        plats_csv = ",".join(normalize_platform(p) for p in (platforms or ["twitter", "instagram", "linkedin", "email"]))
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO outreach_workers (worker_id, hostname, platforms_csv, max_concurrency, status, last_heartbeat_at)
                VALUES (?, ?, ?, ?, 'online', CURRENT_TIMESTAMP)
                ON CONFLICT(worker_id) DO UPDATE SET
                    hostname = excluded.hostname,
                    platforms_csv = excluded.platforms_csv,
                    max_concurrency = excluded.max_concurrency,
                    status = 'online',
                    last_heartbeat_at = CURRENT_TIMESTAMP
                """,
                (wid, (hostname or wid)[:120], plats_csv, max(1, int(max_concurrency))),
            )
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "worker_id": wid, "platforms": plats_csv}

    def lease_social_jobs(self, worker_id: str, platforms: Optional[List[str]] = None, limit: int = 10) -> List[Dict[str, Any]]:
        """Atomically leases queued_assisted or remote-capable social jobs to a registered worker."""
        self.register_or_heartbeat(worker_id, platforms=platforms)
        plats = [normalize_platform(p) for p in (platforms or ["twitter", "instagram", "linkedin"])]
        conn = get_connection()
        try:
            placeholders = ",".join("?" for _ in plats)
            rows = conn.execute(
                f"""
                SELECT so.*, sl.handle, sl.profile_url, sl.website, sl.company_name, sl.display_name
                FROM social_outreach so
                JOIN social_leads sl ON sl.id = so.social_lead_id
                WHERE so.status = 'queued_assisted'
                  AND so.platform IN ({placeholders})
                ORDER BY sl.lead_score DESC, so.id ASC
                LIMIT ?
                """,
                (*plats, int(limit)),
            ).fetchall()
            jobs = [dict(r) for r in rows]
            if jobs:
                ids = [j["id"] for j in jobs]
                ph = ",".join("?" for _ in ids)
                conn.execute(
                    f"UPDATE social_outreach SET status = 'leased', error_message = ? WHERE id IN ({ph})",
                    (f"leased:{worker_id}", *ids),
                )
                conn.execute(
                    "UPDATE outreach_workers SET leased_count = leased_count + ? WHERE worker_id = ?",
                    (len(jobs), worker_id),
                )
                conn.commit()
            return jobs
        finally:
            conn.close()

    def report_job_result(self, outreach_id: int, success: bool, error_message: str = "") -> Dict[str, Any]:
        conn = get_connection()
        try:
            new_st = "sent" if success else "queued_assisted"
            sent_sql = "CURRENT_TIMESTAMP" if success else "NULL"
            conn.execute(
                f"UPDATE social_outreach SET status = ?, error_message = ?, sent_at = {sent_sql} WHERE id = ?",
                (new_st, error_message[:220], int(outreach_id)),
            )
            conn.commit()
            return {"ok": True, "outreach_id": outreach_id, "status": new_st}
        finally:
            conn.close()

    def get_cluster_status(self) -> Dict[str, Any]:
        conn = get_connection()
        try:
            rows = [dict(r) for r in conn.execute("SELECT * FROM outreach_workers ORDER BY last_heartbeat_at DESC").fetchall()]
            leased_pending = int(conn.execute("SELECT COUNT(*) FROM social_outreach WHERE status = 'leased'").fetchone()[0])
        finally:
            conn.close()
        return {
            "workers": rows,
            "online_count": len(rows),
            "online_workers": len(rows),
            "leased_pending": leased_pending,
        }


worker_cluster = WorkerClusterManager()
