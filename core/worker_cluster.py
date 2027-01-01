import json
import time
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
            conn.execute("BEGIN IMMEDIATE")
            # Reclaim abandoned social leases older than 15 minutes
            now_ts = int(time.time())
            stale_rows = conn.execute(
                "SELECT id, error_message FROM social_outreach WHERE status = 'leased' AND COALESCE(error_message, '') LIKE 'leased:%'"
            ).fetchall()
            stale_ids = []
            for sr in stale_rows:
                msg_s = str(sr["error_message"] or "")
                if "@" in msg_s:
                    try:
                        if (now_ts - int(msg_s.rsplit("@", 1)[1])) >= 900:
                            stale_ids.append(int(sr["id"]))
                    except ValueError:
                        pass
            if stale_ids:
                ph_s = ",".join("?" for _ in stale_ids)
                conn.execute(
                    f"UPDATE social_outreach SET status = 'queued_assisted', error_message = 'lease_expired' WHERE id IN ({ph_s}) AND status = 'leased'",
                    tuple(stale_ids),
                )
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
                cur_u = conn.execute(
                    f"UPDATE social_outreach SET status = 'leased', error_message = ? WHERE id IN ({ph}) AND status = 'queued_assisted'",
                    (f"leased:{worker_id}@{now_ts}", *ids),
                )
                leased_n = max(0, int(cur_u.rowcount or len(jobs)))
                conn.execute(
                    "UPDATE outreach_workers SET leased_count = leased_count + ? WHERE worker_id = ?",
                    (leased_n, worker_id),
                )
            conn.commit()
            return jobs
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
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

    def lease_email_jobs(self, worker_id: str, limit: int = 50, campaign_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Atomically leases Touch 1 drafted email jobs to horizontal remote SMTP worker nodes."""
        self.register_or_heartbeat(worker_id, platforms=["email"])
        cap = max(1, min(200, int(limit or 50)))
        conn = get_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            # Reclaim abandoned email leases older than 15 minutes
            now_ts = int(time.time())
            stale_rows = conn.execute(
                "SELECT id, action_taken FROM outreach WHERE status = 'leased' AND COALESCE(action_taken, '') LIKE 'leased:%'"
            ).fetchall()
            stale_ids = []
            for sr in stale_rows:
                act_s = str(sr["action_taken"] or "")
                if "@" in act_s:
                    try:
                        if (now_ts - int(act_s.rsplit("@", 1)[1])) >= 900:
                            stale_ids.append(int(sr["id"]))
                    except ValueError:
                        pass
            if stale_ids:
                ph_s = ",".join("?" for _ in stale_ids)
                conn.execute(
                    f"UPDATE outreach SET status = 'drafted', action_taken = 'lease_expired' WHERE id IN ({ph_s}) AND status = 'leased'",
                    tuple(stale_ids),
                )
            c_filter = "AND l.campaign_id = ?" if campaign_id is not None else ""
            params = [int(campaign_id), cap] if campaign_id is not None else [cap]
            rows = conn.execute(
                f"""
                SELECT o.id AS outreach_id, o.lead_id, o.sequence_step, o.subject, o.body,
                       l.email AS to_email, l.company_name, l.location, l.campaign_id,
                       COALESCE(l.cc_emails, '[]') AS cc_emails,
                       c.strategy_json
                FROM outreach o
                JOIN leads l ON l.id = o.lead_id
                JOIN campaigns c ON c.id = l.campaign_id
                WHERE o.status = 'drafted'
                  AND o.sequence_step = 1
                  AND c.status = 'active'
                  AND COALESCE(l.human_handoff, 0) = 0
                  AND LOWER(TRIM(l.email)) NOT IN (SELECT LOWER(TRIM(email)) FROM suppression_list)
                  {c_filter}
                ORDER BY l.lead_score DESC, o.id ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            jobs = [dict(r) for r in rows]
            if jobs:
                ids = [int(j["outreach_id"]) for j in jobs]
                ph = ",".join("?" for _ in ids)
                cur_u = conn.execute(
                    f"UPDATE outreach SET status = 'leased', action_taken = ? WHERE id IN ({ph}) AND status = 'drafted'",
                    (f"leased:{worker_id}@{now_ts}", *ids),
                )
                leased_n = max(0, int(cur_u.rowcount or len(jobs)))
                conn.execute(
                    "UPDATE outreach_workers SET leased_count = leased_count + ? WHERE worker_id = ?",
                    (leased_n, worker_id),
                )
            conn.commit()
            return jobs
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def report_email_job_result(
        self,
        outreach_id: int,
        success: bool,
        account_id: Optional[int] = None,
        message_id: str = "",
        error_message: str = "",
    ) -> Dict[str, Any]:
        """Records horizontal remote SMTP worker delivery result cleanly back into SQLite."""
        conn = get_connection()
        try:
            row = conn.execute("SELECT lead_id, sequence_step FROM outreach WHERE id = ?", (int(outreach_id),)).fetchone()
            if not row:
                return {"ok": False, "error": "outreach_id not found"}
            lead_id = int(row["lead_id"])
            if success:
                conn.execute(
                    "UPDATE outreach SET status = 'sent', account_id = COALESCE(?, account_id), message_id = COALESCE(NULLIF(?, ''), message_id), sent_at = CURRENT_TIMESTAMP, action_taken = 'worker_sent' WHERE id = ?",
                    (account_id, message_id or "", int(outreach_id)),
                )
                conn.execute(
                    "UPDATE leads SET status = 'contacted', assigned_account_id = COALESCE(?, assigned_account_id) WHERE id = ? AND status IN ('ready_for_outreach', 'audited', 'discovered')",
                    (account_id, lead_id),
                )
                if account_id:
                    conn.execute("UPDATE email_accounts SET last_sent_at = CURRENT_TIMESTAMP WHERE id = ?", (int(account_id),))
            else:
                conn.execute(
                    "UPDATE outreach SET status = 'drafted', error_message = ?, action_taken = 'worker_retry' WHERE id = ?",
                    (error_message[:220], int(outreach_id)),
                )
            conn.commit()
            return {"ok": True, "outreach_id": outreach_id, "status": "sent" if success else "drafted"}
        finally:
            conn.close()

    def get_cluster_status(self) -> Dict[str, Any]:
        conn = get_connection()
        try:
            rows = [dict(r) for r in conn.execute("SELECT * FROM outreach_workers ORDER BY last_heartbeat_at DESC").fetchall()]
            leased_pending = int(conn.execute("SELECT COUNT(*) FROM social_outreach WHERE status = 'leased'").fetchone()[0])
            email_leased_pending = int(conn.execute("SELECT COUNT(*) FROM outreach WHERE status = 'leased'").fetchone()[0])
        finally:
            conn.close()
        return {
            "workers": rows,
            "online_count": len(rows),
            "online_workers": len(rows),
            "leased_pending": leased_pending,
            "email_leased_pending": email_leased_pending,
        }


worker_cluster = WorkerClusterManager()
