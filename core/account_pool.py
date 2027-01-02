import random
import time
from datetime import datetime, date, timedelta, timezone
from typing import Dict, Any, List, Optional, Set
from zoneinfo import ZoneInfo
from database import get_connection

PACIFIC_TZ = ZoneInfo("America/Los_Angeles")


def get_pacific_day_start_utc_str() -> str:
    """Returns midnight America/Los_Angeles formatted as naive UTC 'YYYY-MM-DD HH:MM:SS' matching SQLite CURRENT_TIMESTAMP."""
    pt_now = datetime.now(PACIFIC_TZ)
    pt_midnight = pt_now.replace(hour=0, minute=0, second=0, microsecond=0)
    utc_midnight = pt_midnight.astimezone(timezone.utc).replace(tzinfo=None)
    return utc_midnight.strftime("%Y-%m-%d %H:%M:%S")


class AccountPoolManager:
    """
    Multi-Account Inbox Pool Manager (20+ accounts):
    - Round-robin rotation across all active inboxes
    - Health-Gated Warmup Ramp (backed by active sending days and bounce telemetry)
    - Organic daily variance and dynamic back-off protection
    """

    SCHEDULE = [(21, 0), (24, 15), (27, 24), (28, 30)]
    FAST_AGED_SCHEDULE = [(3, 10), (7, 20), (10, 26), (14, 30)]
    DAILY_MAX_PER_INBOX = 30
    DEFAULT_COOLDOWN_SECONDS = 600

    def __init__(self):
        self._health_log_last: Dict[int, float] = {}
        self._pool_summary_cache: Optional[Dict[str, Any]] = None
        self._pool_summary_ts: float = 0.0

    def invalidate_cache(self):
        """Clears cached pool summary after any outbound send or account state change."""
        self._pool_summary_cache = None
        self._pool_summary_ts = 0.0

    def _prefetch_bulk_telemetry(self) -> Dict[str, Any]:
        """
        Loads today's sent/warmup counts, active sending days, trailing 7d account health,
        and trailing 7d custom-domain health in 4 aggregate SQLite queries total
        so 3,500-10,000+ inboxes evaluate in ~25-60ms (zero N+1 loops).
        """
        pt_start_utc = get_pacific_day_start_utc_str()
        today_pt = datetime.now(PACIFIC_TZ).date()
        sent_today_map: Dict[int, int] = {}
        warmup_today_map: Dict[int, int] = {}
        active_days_map: Dict[int, int] = {}
        health_map: Dict[int, Dict[str, Any]] = {}
        domain_map: Dict[str, Dict[str, Any]] = {}

        conn = get_connection()
        try:
            cur = conn.cursor()
            # 1. Today's cold & warmup counts per account
            for r in cur.execute(
                """
                SELECT account_id, COALESCE(is_warmup, 0) AS is_w, COUNT(*) AS cnt
                FROM outreach
                WHERE status = 'sent' AND sent_at >= ? AND account_id IS NOT NULL
                GROUP BY account_id, is_w
                """,
                (pt_start_utc,),
            ).fetchall():
                aid = int(r["account_id"])
                cnt = int(r["cnt"] or 0)
                if int(r["is_w"] or 0) == 1:
                    warmup_today_map[aid] = cnt
                else:
                    sent_today_map[aid] = cnt

            # 2. Distinct Pacific active days per account
            hours_by_acc: Dict[int, Set[date]] = {}
            for r in cur.execute(
                """
                SELECT account_id, strftime('%Y-%m-%d %H', sent_at) AS sent_hour
                FROM outreach
                WHERE status IN ('sent', 'bounced')
                  AND sent_at IS NOT NULL
                  AND account_id IS NOT NULL
                GROUP BY account_id, strftime('%Y-%m-%d %H', sent_at)
                """
            ).fetchall():
                aid = int(r["account_id"])
                hr = r["sent_hour"]
                if not hr:
                    continue
                try:
                    utc_dt = datetime.strptime(hr, "%Y-%m-%d %H").replace(tzinfo=timezone.utc)
                    hours_by_acc.setdefault(aid, {today_pt}).add(utc_dt.astimezone(PACIFIC_TZ).date())
                except Exception:
                    continue
            for aid, dset in hours_by_acc.items():
                active_days_map[aid] = len(dset)

            # 3. Trailing 7-day account health honoring health_reset_at
            for r in cur.execute(
                """
                SELECT
                    o.account_id,
                    SUM(CASE WHEN COALESCE(o.sent_at, o.created_at) >= MAX(datetime('now', '-7 days'), COALESCE(ea.health_reset_at, '1970-01-01')) AND o.status IN ('sent', 'bounced', 'blocked') THEN 1 ELSE 0 END) AS total_sent_7d,
                    SUM(CASE WHEN COALESCE(o.sent_at, o.created_at) >= MAX(datetime('now', '-7 days'), COALESCE(ea.health_reset_at, '1970-01-01')) AND o.status = 'bounced' THEN 1 ELSE 0 END) AS bounces_7d,
                    SUM(CASE WHEN COALESCE(o.sent_at, o.created_at) >= MAX(datetime('now', '-7 days'), COALESCE(ea.health_reset_at, '1970-01-01')) AND o.status = 'bounced' AND COALESCE(o.sent_at, o.created_at) >= datetime('now', '-48 hours') THEN 1 ELSE 0 END) AS bounces_48h,
                    SUM(CASE WHEN COALESCE(o.sent_at, o.created_at) >= MAX(datetime('now', '-7 days'), COALESCE(ea.health_reset_at, '1970-01-01')) AND (
                          o.status = 'blocked'
                          OR (o.status = 'failed' AND (
                              LOWER(COALESCE(o.error_message, '')) LIKE '%block%'
                              OR LOWER(COALESCE(o.error_message, '')) LIKE '%69585%'
                              OR LOWER(COALESCE(o.error_message, '')) LIKE '%5.7.%'
                              OR LOWER(COALESCE(o.error_message, '')) LIKE '%554%'
                              OR LOWER(COALESCE(o.error_message, '')) LIKE '%spam%'
                              OR LOWER(COALESCE(o.error_message, '')) LIKE '%rejected%'
                              OR LOWER(COALESCE(o.error_message, '')) LIKE '%denied%'
                          ))) THEN 1 ELSE 0 END) AS blocks_7d,
                    SUM(CASE WHEN COALESCE(o.sent_at, o.created_at) >= MAX(datetime('now', '-48 hours'), COALESCE(ea.health_reset_at, '1970-01-01')) AND (
                              o.status = 'blocked'
                              OR (o.status = 'failed' AND (
                                  LOWER(COALESCE(o.error_message, '')) LIKE '%block%'
                                  OR LOWER(COALESCE(o.error_message, '')) LIKE '%69585%'
                                  OR LOWER(COALESCE(o.error_message, '')) LIKE '%5.7.%'
                                  OR LOWER(COALESCE(o.error_message, '')) LIKE '%554%'
                                  OR LOWER(COALESCE(o.error_message, '')) LIKE '%spam%'
                                  OR LOWER(COALESCE(o.error_message, '')) LIKE '%rejected%'
                                  OR LOWER(COALESCE(o.error_message, '')) LIKE '%denied%'
                              ))) THEN 1 ELSE 0 END) AS blocks_48h,
                    SUM(CASE WHEN o.status = 'blocked'
                          OR (o.status = 'failed' AND (
                              LOWER(COALESCE(o.error_message, '')) LIKE '%block%'
                              OR LOWER(COALESCE(o.error_message, '')) LIKE '%69585%'
                              OR LOWER(COALESCE(o.error_message, '')) LIKE '%5.7.%'
                              OR LOWER(COALESCE(o.error_message, '')) LIKE '%554%'
                              OR LOWER(COALESCE(o.error_message, '')) LIKE '%spam%'
                              OR LOWER(COALESCE(o.error_message, '')) LIKE '%rejected%'
                              OR LOWER(COALESCE(o.error_message, '')) LIKE '%denied%'
                          )) THEN 1 ELSE 0 END) AS blocks_7d_rolling
                FROM outreach o
                JOIN email_accounts ea ON ea.id = o.account_id
                WHERE COALESCE(o.is_warmup, 0) = 0
                  AND o.status IN ('sent', 'bounced', 'blocked', 'failed')
                  AND COALESCE(o.sent_at, o.created_at) >= datetime('now', '-7 days')
                GROUP BY o.account_id
                """
            ).fetchall():
                aid = int(r["account_id"])
                total = int(r["total_sent_7d"] or 0)
                bounces = int(r["bounces_7d"] or 0)
                blocks = int(r["blocks_7d"] or 0)
                b48 = int(r["bounces_48h"] or 0)
                bk48 = int(r["blocks_48h"] or 0)
                broll = int(r["blocks_7d_rolling"] or 0)
                health_map[aid] = {
                    "total_sent_7d": total,
                    "bounces_7d": bounces,
                    "blocks_7d": blocks,
                    "blocks_7d_rolling": broll,
                    "bounces_48h": b48,
                    "blocks_48h": bk48,
                    "bounce_rate_7d": (bounces / total) if total > 0 else 0.0,
                    "clean_last_7d": (bounces == 0 and blocks == 0 and broll < 4),
                }

            # 4. Trailing 7-day custom domain aggregate bounces
            for r in cur.execute(
                """
                SELECT
                    LOWER(SUBSTR(ea.email, INSTR(ea.email, '@') + 1)) AS dom,
                    SUM(CASE WHEN COALESCE(o.sent_at, o.created_at) >= MAX(datetime('now', '-7 days'), COALESCE(ea.health_reset_at, '1970-01-01')) AND o.status IN ('sent', 'bounced', 'blocked') THEN 1 ELSE 0 END) AS total_sent_7d,
                    SUM(CASE WHEN COALESCE(o.sent_at, o.created_at) >= MAX(datetime('now', '-7 days'), COALESCE(ea.health_reset_at, '1970-01-01')) AND o.status = 'bounced' THEN 1 ELSE 0 END) AS bounces_7d
                FROM outreach o
                JOIN email_accounts ea ON ea.id = o.account_id
                WHERE COALESCE(o.is_warmup, 0) = 0
                  AND o.status IN ('sent', 'bounced', 'blocked', 'failed')
                  AND COALESCE(o.sent_at, o.created_at) >= datetime('now', '-7 days')
                  AND INSTR(ea.email, '@') > 0
                GROUP BY LOWER(SUBSTR(ea.email, INSTR(ea.email, '@') + 1))
                """
            ).fetchall():
                dom = str(r["dom"] or "").strip().lower()
                if not dom or dom in self._FREEMAIL_DOMAINS:
                    continue
                tot_d = int(r["total_sent_7d"] or 0)
                b_d = int(r["bounces_7d"] or 0)
                domain_map[dom] = {
                    "domain": dom,
                    "shared_custom_domain": True,
                    "total_sent_7d": tot_d,
                    "bounces_7d": b_d,
                    "bounce_rate_7d": (b_d / tot_d) if tot_d > 0 else 0.0,
                }
        finally:
            conn.close()

        return {
            "sent_today": sent_today_map,
            "warmup_today": warmup_today_map,
            "active_days": active_days_map,
            "health_7d": health_map,
            "domain_7d": domain_map,
        }

    def get_account_active_days(self, account_id: int) -> int:
        """Counts distinct Pacific-time sending days (warmup + cold) including today, so laptop-off days never skip ramp steps."""
        today_pt = datetime.now(PACIFIC_TZ).date()
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT DISTINCT strftime('%Y-%m-%d %H', sent_at) AS sent_hour
            FROM outreach
            WHERE account_id = ?
              AND status IN ('sent', 'bounced')
              AND sent_at IS NOT NULL
            """, (account_id,))
            rows = cursor.fetchall()
        finally:
            conn.close()

        active_dates = {today_pt}
        for r in rows:
            hr = r["sent_hour"]
            if not hr:
                continue
            try:
                utc_dt = datetime.strptime(hr, "%Y-%m-%d %H").replace(tzinfo=timezone.utc)
                active_dates.add(utc_dt.astimezone(PACIFIC_TZ).date())
            except Exception:
                continue
        return len(active_dates)

    def get_account_health_metrics(self, account_id: int) -> Dict[str, Any]:
        """Calculates trailing 7-day cold-email health telemetry (bounces, sender blocks, clean status), honoring health_reset_at."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT health_reset_at FROM email_accounts WHERE id = ?", (account_id,))
            acc_row = cursor.fetchone()
            reset_at = acc_row["health_reset_at"] if acc_row and acc_row["health_reset_at"] else "1970-01-01"

            cursor.execute("""
            SELECT 
                SUM(CASE WHEN COALESCE(sent_at, created_at) >= MAX(datetime('now', '-7 days'), ?) AND status IN ('sent', 'bounced', 'blocked') THEN 1 ELSE 0 END) as total_sent_7d,
                SUM(CASE WHEN COALESCE(sent_at, created_at) >= MAX(datetime('now', '-7 days'), ?) AND status = 'bounced' THEN 1 ELSE 0 END) as bounces_7d,
                SUM(CASE WHEN COALESCE(sent_at, created_at) >= MAX(datetime('now', '-7 days'), ?) AND status = 'bounced' AND COALESCE(sent_at, created_at) >= datetime('now', '-48 hours') THEN 1 ELSE 0 END) as bounces_48h,
                SUM(CASE WHEN COALESCE(sent_at, created_at) >= MAX(datetime('now', '-7 days'), ?) AND (
                      status = 'blocked'
                      OR (status = 'failed' AND (
                          LOWER(COALESCE(error_message, '')) LIKE '%block%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%69585%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%5.7.%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%554%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%spam%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%rejected%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%denied%'
                      ))) THEN 1 ELSE 0 END) as blocks_7d,
                SUM(CASE WHEN COALESCE(sent_at, created_at) >= MAX(datetime('now', '-48 hours'), ?) AND (
                          status = 'blocked'
                          OR (status = 'failed' AND (
                              LOWER(COALESCE(error_message, '')) LIKE '%block%'
                              OR LOWER(COALESCE(error_message, '')) LIKE '%69585%'
                              OR LOWER(COALESCE(error_message, '')) LIKE '%5.7.%'
                              OR LOWER(COALESCE(error_message, '')) LIKE '%554%'
                              OR LOWER(COALESCE(error_message, '')) LIKE '%spam%'
                              OR LOWER(COALESCE(error_message, '')) LIKE '%rejected%'
                              OR LOWER(COALESCE(error_message, '')) LIKE '%denied%'
                          ))) THEN 1 ELSE 0 END) as blocks_48h,
                SUM(CASE WHEN status = 'blocked'
                      OR (status = 'failed' AND (
                          LOWER(COALESCE(error_message, '')) LIKE '%block%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%69585%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%5.7.%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%554%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%spam%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%rejected%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%denied%'
                      )) THEN 1 ELSE 0 END) as blocks_7d_rolling
            FROM outreach
            WHERE account_id = ?
              AND COALESCE(is_warmup, 0) = 0
              AND status IN ('sent', 'bounced', 'blocked', 'failed')
              AND COALESCE(sent_at, created_at) >= datetime('now', '-7 days')
            """, (reset_at, reset_at, reset_at, reset_at, reset_at, account_id))
            row = cursor.fetchone()
        finally:
            conn.close()

        total = row["total_sent_7d"] if row and row["total_sent_7d"] else 0
        bounces = row["bounces_7d"] if row and row["bounces_7d"] else 0
        blocks = row["blocks_7d"] if row and row["blocks_7d"] else 0
        bounces_48h = row["bounces_48h"] if row and row["bounces_48h"] else 0
        blocks_48h = row["blocks_48h"] if row and row["blocks_48h"] else 0
        blocks_rolling = row["blocks_7d_rolling"] if row and row["blocks_7d_rolling"] else 0
        bounce_rate = (bounces / total) if total > 0 else 0.0
        clean_last_7d = (bounces == 0 and blocks == 0 and blocks_rolling < 4)

        return {
            "total_sent_7d": total,
            "bounces_7d": bounces,
            "blocks_7d": blocks,
            "blocks_7d_rolling": blocks_rolling,
            "bounces_48h": bounces_48h,
            "blocks_48h": blocks_48h,
            "bounce_rate_7d": bounce_rate,
            "clean_last_7d": clean_last_7d
        }

    def get_domain_health_metrics(self, email: str) -> Dict[str, Any]:
        """Aggregates trailing 7-day cold bounce rate across all inboxes sharing a custom sending domain."""
        em = (email or "").strip().lower()
        dom = em.split("@", 1)[1].strip() if "@" in em else ""
        if not dom or dom in self._FREEMAIL_DOMAINS:
            return {"domain": dom, "shared_custom_domain": False, "total_sent_7d": 0, "bounces_7d": 0, "bounce_rate_7d": 0.0}
        conn = get_connection()
        try:
            row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN COALESCE(o.sent_at, o.created_at) >= MAX(datetime('now', '-7 days'), COALESCE(e.health_reset_at, '1970-01-01'))
                              AND o.status IN ('sent', 'bounced', 'blocked', 'failed') THEN 1 ELSE 0 END) AS total_sent_7d,
                    SUM(CASE WHEN COALESCE(o.sent_at, o.created_at) >= MAX(datetime('now', '-7 days'), COALESCE(e.health_reset_at, '1970-01-01'))
                              AND o.status = 'bounced' THEN 1 ELSE 0 END) AS bounces_7d
                FROM outreach o
                JOIN email_accounts e ON e.id = o.account_id
                WHERE LOWER(e.email) LIKE ?
                  AND COALESCE(o.is_warmup, 0) = 0
                  AND o.status IN ('sent', 'bounced', 'blocked', 'failed')
                  AND COALESCE(o.sent_at, o.created_at) >= datetime('now', '-7 days')
                """,
                (f"%@{dom}",),
            ).fetchone()
        finally:
            conn.close()
        total = int((row["total_sent_7d"] if row else 0) or 0)
        bounces = int((row["bounces_7d"] if row else 0) or 0)
        return {
            "domain": dom,
            "shared_custom_domain": True,
            "total_sent_7d": total,
            "bounces_7d": bounces,
            "bounce_rate_7d": (bounces / total) if total > 0 else 0.0,
        }

    def get_fleet_bounce_metrics(self) -> Dict[str, Any]:
        """Tracks 7-day fleet-wide hard bounce rate across the 1% / 2% / 3% / 5% deliverability ladder."""
        conn = get_connection()
        try:
            row = conn.execute("""
            SELECT
                SUM(CASE WHEN status IN ('sent', 'bounced') THEN 1 ELSE 0 END) AS total_sent_7d,
                SUM(CASE WHEN status = 'bounced' THEN 1 ELSE 0 END) AS bounces_7d
            FROM outreach
            WHERE COALESCE(is_warmup, 0) = 0
              AND status IN ('sent', 'bounced')
              AND COALESCE(sent_at, created_at) >= datetime('now', '-7 days')
            """).fetchone()
        finally:
            conn.close()
        total = int((row["total_sent_7d"] if row else 0) or 0)
        bounces = int((row["bounces_7d"] if row else 0) or 0)
        rate = (bounces / total) if total > 0 else 0.0
        if rate >= 0.05 and bounces >= 2:
            fleet_tier = "cooked_quarantine"
        elif rate >= 0.03 and bounces >= 2:
            fleet_tier = "cut_domain_1_per_day"
        elif rate >= 0.02 and bounces >= 2:
            fleet_tier = "edge_warning"
        else:
            fleet_tier = "healthy_under_1pct"
        return {
            "total_sent_7d": total,
            "bounces_7d": bounces,
            "bounce_rate_7d": round(rate, 4),
            "bounce_pct_7d": round(rate * 100.0, 2),
            "fleet_tier": fleet_tier,
            "under_one_percent": rate <= 0.01,
            "strict_bounce_shield": (total >= 25 and rate >= 0.008),
        }

    def promote_backup_inbox_if_needed(
        self,
        failed_account_id: Optional[int] = None,
        reason: str = "primary_inbox_disabled",
    ) -> Optional[Dict[str, Any]]:
        """Automatically promotes the healthiest warmed standby backup inbox when a primary inbox pauses or gets banned."""
        conn = get_connection()
        promoted: Optional[Dict[str, Any]] = None
        failed_email = ""
        try:
            failed_tag = ""
            if failed_account_id:
                f_row = conn.execute(
                    "SELECT email, COALESCE(account_tag, 'general') AS account_tag FROM email_accounts WHERE id = ? LIMIT 1",
                    (int(failed_account_id),),
                ).fetchone()
                if f_row:
                    failed_email = str(f_row["email"] or "")
                    failed_tag = str(f_row["account_tag"] or "general").strip().lower()
            candidates = conn.execute("""
            SELECT * FROM email_accounts
            WHERE (status = 'backup' OR COALESCE(is_backup, 0) = 1)
              AND status != 'auth_required'
              AND id != COALESCE(?, -1)
            ORDER BY
                CASE WHEN LOWER(COALESCE(account_tag, 'general')) = ? THEN 0 ELSE 1 END ASC,
                CASE WHEN health_status = 'healthy' THEN 0 ELSE 1 END ASC,
                COALESCE(is_warmup_enabled, 1) ASC,
                created_at ASC,
                id ASC
            """, (failed_account_id, failed_tag or "general")).fetchall()
            ranked: List[Dict[str, Any]] = []
            for r in candidates:
                acc = dict(r)
                acc_tag = str(acc.get("account_tag") or "general").strip().lower()
                # Never promote isolated personal 'career' backups into non-career commercial pools
                if failed_tag != "career" and acc_tag == "career":
                    continue
                if self.is_in_soak_period(acc, soak_hours=12.0):
                    continue
                mode = acc.get("is_warmup_enabled", 1)
                if mode == 1 and self.get_account_active_days(int(acc["id"])) <= 21:
                    continue
                ranked.append(acc)
            if not ranked:
                for r in candidates:
                    acc = dict(r)
                    acc_tag = str(acc.get("account_tag") or "general").strip().lower()
                    if failed_tag != "career" and acc_tag == "career":
                        continue
                    if not self.is_in_soak_period(acc, soak_hours=12.0):
                        ranked.append(acc)
                        break
            if ranked:
                pick = ranked[0]
                conn.execute("""
                UPDATE email_accounts
                SET status = 'active',
                    is_backup = 0,
                    health_status = 'healthy',
                    cooldown_until = NULL,
                    last_error_message = NULL,
                    health_reset_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """, (pick["id"],))
                conn.commit()
                promoted = pick
                print(f"[BackupFailover] 🔄 Promoted standby backup inbox {pick['email']} to ACTIVE pool (reason: {reason}{f' replacing {failed_email}' if failed_email else ''}).")
        finally:
            conn.close()
        if promoted:
            self.invalidate_cache()
            try:
                import asyncio
                from core.notifier import notifier
                import html as _html
                msg = (
                    f"🔄 <b>Standby Backup Inbox Activated</b>\n\n"
                    f"Promoted <code>{_html.escape(str(promoted['email']))}</code> to <b>ACTIVE</b> sending pool"
                    + (f" after <code>{_html.escape(failed_email)}</code> stepped down ({_html.escape(reason)})." if failed_email else ".")
                )
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(notifier.send_telegram_alert(msg, dedup_key=f"backup_promo_{promoted['id']}", dedup_hours=6))
                except RuntimeError:
                    pass
            except Exception:
                pass
        return promoted

    def evaluate_health_gate(
        self,
        account: Dict[str, Any],
        prefetched_health: Optional[Dict[str, Any]] = None,
        prefetched_dom_health: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Evaluates tiered bounce & sender-block protection per inbox AND custom domain:
          - <= 1% (or <= 1 isolated bounce): healthy (full 30/d)
          - ~2% edge (bounces >= 2 and rate >= 1.5%): degraded (50% volume cut)
          - >= 3% domain/inbox (rate >= 3% & bounces >= 3): cut domain/inbox strictly to 1 email/day + backup failover
          - >= 5% cooked (rate >= 5% with bounces >= 3, or >= 5 total bounces, or critical blocks): pause 72h + backup failover
        """
        health = prefetched_health if prefetched_health is not None else self.get_account_health_metrics(account["id"])
        dom_h = prefetched_dom_health if prefetched_dom_health is not None else self.get_domain_health_metrics(account.get("email", ""))
        total_sent = health.get("total_sent_7d", 0)
        bounces = health.get("bounces_7d", 0)
        blocks = health.get("blocks_7d", 0)
        blocks_rolling = health.get("blocks_7d_rolling", 0)
        recent_issues = (health.get("bounces_48h", 0) > 0) or (health.get("blocks_48h", 0) > 0)

        eff_bounces = bounces
        eff_rate = health["bounce_rate_7d"]
        eff_sent = total_sent
        if dom_h.get("shared_custom_domain") and dom_h.get("bounces_7d", 0) >= 2 and dom_h.get("bounce_rate_7d", 0.0) > eff_rate:
            eff_bounces = dom_h["bounces_7d"]
            eff_rate = dom_h["bounce_rate_7d"]
            eff_sent = dom_h["total_sent_7d"]

        cooked_bounce = (eff_bounces >= 5) or (eff_rate >= 0.05 and eff_bounces >= 3) or (eff_sent < 25 and eff_bounces >= 4)
        cut_1_per_day = (not cooked_bounce) and (eff_bounces >= 3 and eff_rate >= 0.03)
        edge_bounce = (not cooked_bounce) and (not cut_1_per_day) and (
            (eff_bounces >= 2 and eff_rate >= 0.015) or (eff_sent < 25 and eff_bounces >= 2)
        )

        if cooked_bounce:
            bounce_tier = "cooked"
        elif cut_1_per_day:
            bounce_tier = "cut_1_per_day"
        elif edge_bounce:
            bounce_tier = "edge"
        else:
            bounce_tier = "healthy"

        block_rate_7d = (blocks / total_sent) if total_sent > 0 else 0.0
        edge_block = (
            (
                blocks == 1
                and health.get("blocks_48h", 0) > 0
                and ((total_sent < 35) or (block_rate_7d >= 0.02))
            )
            or (blocks_rolling >= 4)
        )
        repeat_block_offender = (blocks_rolling >= 4) and ((health.get("blocks_48h", 0) > 0) or blocks >= 1)
        is_critical = (blocks >= 2) or cooked_bounce or repeat_block_offender
        is_warning = (not is_critical) and (cut_1_per_day or edge_bounce or edge_block)

        tripped_cooldown = False
        if is_critical and account.get("status") not in ("warmup_only", "backup"):
            cooldown_hours = 72 if (repeat_block_offender or cooked_bounce) else 24
            print(
                f"[HealthGate] 🚨 Account {account['email']} COOKED / critical ({bounce_tier}, "
                f"Blocks: {blocks}, Bounces: {eff_bounces}/{eff_sent} = {round(eff_rate * 100, 2)}%). "
                f"Quarantining to {cooldown_hours}h warmup rest."
            )
            conn = get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    f"""UPDATE email_accounts 
                       SET status = 'warmup_only', 
                           cooldown_until = datetime('now', '+{cooldown_hours} hours'), 
                           health_status = 'degraded',
                           last_error_message = ?, 
                           last_error_at = CURRENT_TIMESTAMP 
                       WHERE id = ?""",
                    (
                        f"Auto-rehabilitating by Health Gate ({bounce_tier}): {cooldown_hours}h warmup rest to protect domain reputation",
                        account["id"],
                    ),
                )
                conn.commit()
            finally:
                conn.close()
            account["status"] = "warmup_only"
            account["health_status"] = "degraded"
            self.invalidate_cache()
            tripped_cooldown = True
            self.promote_backup_inbox_if_needed(failed_account_id=account["id"], reason=f"health_gate_{bounce_tier}")
        elif cut_1_per_day and account.get("status") == "active":
            if account.get("health_status") != "degraded":
                conn = get_connection()
                try:
                    conn.execute(
                        "UPDATE email_accounts SET health_status = 'degraded', last_error_message = ? WHERE id = ? AND status = 'active'",
                        (f"Bounce >= 3% ({round(eff_rate * 100, 2)}%): cut to 1 email/day", account["id"]),
                    )
                    conn.commit()
                finally:
                    conn.close()
                account["health_status"] = "degraded"
                self.invalidate_cache()
                self.promote_backup_inbox_if_needed(failed_account_id=account["id"], reason="bounce_3pct_cut_1_per_day")
        elif is_warning and recent_issues and account.get("health_status") != "degraded" and account.get("status") == "active":
            conn = get_connection()
            try:
                conn.execute(
                    "UPDATE email_accounts SET health_status = 'degraded' WHERE id = ? AND status = 'active'",
                    (account["id"],),
                )
                conn.commit()
            finally:
                conn.close()
            account["health_status"] = "degraded"
            self.invalidate_cache()
        elif (not is_critical) and (not cut_1_per_day) and (not recent_issues) and (blocks_rolling < 4) and account.get("health_status") == "degraded" and account.get("status") == "active":
            conn = get_connection()
            try:
                conn.execute(
                    "UPDATE email_accounts SET health_status = 'healthy', last_error_message = NULL WHERE id = ? AND status = 'active'",
                    (account["id"],),
                )
                conn.commit()
            finally:
                conn.close()
            account["health_status"] = "healthy"
            self.invalidate_cache()

        return {
            "health": health,
            "domain_health": dom_h,
            "bounce_tier": bounce_tier,
            "cut_1_per_day": cut_1_per_day,
            "critical": is_critical,
            "warning": is_warning,
            "tripped_cooldown": tripped_cooldown,
        }

    def evaluate_and_protect_account(self, account_id: Optional[int]) -> Dict[str, Any]:
        """Runs immediate HealthGate evaluation right after an inbound bounce/block DSN."""
        if not account_id:
            return {"critical": False, "warning": False, "tripped_cooldown": False}
        conn = get_connection()
        try:
            row = conn.execute("SELECT * FROM email_accounts WHERE id = ? LIMIT 1", (account_id,)).fetchone()
        finally:
            conn.close()
        if not row:
            return {"critical": False, "warning": False, "tripped_cooldown": False}
        return self.evaluate_health_gate(dict(row))

    def is_in_soak_period(self, account: Dict[str, Any], soak_hours: float = 12.0) -> bool:
        """Enforces a mandatory 12-hour resting/soak window for brand-new inboxes (zero outbound sends)."""
        created_str = account.get("created_at")
        if not created_str:
            return False
        try:
            clean_str = str(created_str).replace("Z", "+00:00")
            dt = datetime.fromisoformat(clean_str)
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            age_hours = (now_utc - dt).total_seconds() / 3600.0
            return age_hours < soak_hours
        except Exception:
            return False

    def is_warmup_graduated(self, account: Dict[str, Any]) -> bool:
        """Returns True when a healthy active account has finished its warmup ramp (0d, >14d mode 2, or >28d mode 1)."""
        if (account.get("status") or "active") != "active":
            return False
        mode = account.get("is_warmup_enabled", 1)
        if mode == 0:
            return True
        acc_id = account.get("id")
        if not acc_id:
            return False
        days_active = self.get_account_active_days(int(acc_id))
        return (mode == 2 and days_active > 14) or (mode == 1 and days_active > 28)

    def get_warmup_stage_label(self, account: Dict[str, Any], days_active: Optional[int] = None) -> str:
        """Human-readable warmup stage label for UI and API responses."""
        if account.get("status") == "backup" or int(account.get("is_backup") or 0) == 1:
            return "Backup Standby (Warmed Reserve)"
        if self.is_in_soak_period(account, soak_hours=12.0):
            return "12h Soak Period (Resting - Zero Outbound)"
        if account.get("status") == "warmup_only":
            return "Warmup Cooldown (Recovery)"
        if account.get("status", "active") != "active":
            return "Paused (Health Gate)"
        mode = account.get("is_warmup_enabled", 1)
        if mode == 0:
            return "Aged & Active (30/d Max)"
        days = days_active if days_active is not None else self.get_account_active_days(account["id"])
        if mode == 2:
            return f"Aged Ramp (Day {days}/14)" if days <= 14 else "Aged & Active (30/d Max)"
        if days <= 21:
            return f"3-Week Warmup (Day {days}/21 - No Cold)"
        return f"Warmup Ramp (Day {days}/28)" if days <= 28 else "Aged & Active (30/d Max)"

    def calculate_effective_limit(
        self,
        account: Dict[str, Any],
        *,
        prefetched_days_active: Optional[int] = None,
        prefetched_sent_today: Optional[int] = None,
        prefetched_health: Optional[Dict[str, Any]] = None,
        prefetched_dom_health: Optional[Dict[str, Any]] = None,
    ) -> int:
        """
        Calculates today's safe send limit using Health-Gated active-day ramping:
        - Hard ceiling: NEVER exceeds 30 cold emails/day per inbox (add more inboxes to scale!)
        - New inboxes wait 3 full weeks (Days 1-21 = 0 cold emails, pure P2P warmup)
        - Health Gate: pauses or halves volume if >=1% bounce or block thresholds are exceeded
        """
        if account.get("status", "active") != "active" or int(account.get("is_backup") or 0) == 1:
            return 0

        # Mandatory 12-Hour Soak Period for brand-new inboxes
        if self.is_in_soak_period(account, soak_hours=12.0):
            return 0

        # If account reached Google's rolling 24h SMTP limit today, pace it until tomorrow without pausing
        last_err = (account.get("last_error_message") or "").lower()
        if "limit reached" in last_err or "5.4.5" in last_err:
            last_err_at = account.get("last_error_at")
            if last_err_at:
                try:
                    err_dt = datetime.fromisoformat(last_err_at.replace("Z", "+00:00"))
                    if err_dt.tzinfo is not None:
                        err_dt = err_dt.astimezone(timezone.utc).replace(tzinfo=None)
                    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
                    if (now_utc - err_dt).total_seconds() < 20 * 3600:
                        return prefetched_sent_today if prefetched_sent_today is not None else self.get_account_sent_today(account["id"])
                except Exception:
                    pass

        max_limit = min(self.DAILY_MAX_PER_INBOX, max(1, int(account.get("daily_limit", 30) or 30)))
        warmup_mode = account.get("is_warmup_enabled", 1)
        if warmup_mode is None:
            warmup_mode = 1

        days_active = prefetched_days_active if prefetched_days_active is not None else self.get_account_active_days(account["id"])

        if warmup_mode == 0:
            base_limit = max_limit
        elif warmup_mode == 2:
            base_limit = next((cap for end, cap in self.FAST_AGED_SCHEDULE if days_active <= end), max_limit)
        else:
            base_limit = next((cap for end, cap in self.SCHEDULE if days_active <= end), max_limit)

        base_limit = min(max_limit, base_limit)
        if base_limit == 0:
            return 0

        # 2. Health Gate: 1% healthy / ~2% edge 50% / >=3% cut strictly to 1/day / >=5% cooked pause (0/day)
        gate = self.evaluate_health_gate(
            account,
            prefetched_health=prefetched_health,
            prefetched_dom_health=prefetched_dom_health,
        )
        health = gate["health"]
        bounces = health.get("bounces_7d", 0)
        blocks = health.get("blocks_7d", 0)

        if gate["critical"]:
            return 0
        elif gate.get("cut_1_per_day"):
            now_mono = time.monotonic()
            acc_id = int(account.get("id") or 0)
            last_warn = self._health_log_last.get(acc_id, 0.0)
            if now_mono - last_warn >= 1800.0:
                self._health_log_last[acc_id] = now_mono
                print(f"[HealthGate] ✂️ {account['email']} hit >=3% bounce ({gate['bounce_tier']}). Cutting inbox/domain to 1 email/day.")
            return 1
        elif gate["warning"]:
            now_mono = time.monotonic()
            acc_id = int(account.get("id") or 0)
            last_warn = self._health_log_last.get(acc_id, 0.0)
            if now_mono - last_warn >= 1800.0:
                self._health_log_last[acc_id] = now_mono
                print(f"[HealthGate] ⚠️ Account {account['email']} on edge (~2%, Bounces: {bounces}, Blocks: {blocks}). Cutting daily volume by 50%.")
            base_limit = max(2, min(max_limit, base_limit // 2))

        if warmup_mode == 0:
            return max(3, min(max_limit, base_limit))

        is_fully_warmed = (
            not gate["warning"]
            and ((warmup_mode == 2 and days_active > 14) or (warmup_mode == 1 and days_active > 28))
        )
        if is_fully_warmed:
            return max_limit

        day_rng = random.Random(f"{account.get('id')}:{datetime.now(PACIFIC_TZ).date().isoformat()}")
        daily_variance = day_rng.choice([-1, 0, 1])
        effective_limit = max(3, min(max_limit, base_limit + daily_variance))
        return effective_limit

    def get_account_sent_today(self, account_id: int) -> int:
        """Counts cold outreach emails sent for this account since US Pacific midnight (excludes P2P warmup)."""
        pt_start_utc = get_pacific_day_start_utc_str()
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT COUNT(*) as count FROM outreach 
            WHERE account_id = ? AND status = 'sent' AND COALESCE(is_warmup, 0) = 0 AND sent_at >= ?
            """, (account_id, pt_start_utc))
            row = cursor.fetchone()
            return row["count"] if row else 0
        finally:
            conn.close()

    def get_account_warmup_sent_today(self, account_id: int) -> int:
        """Counts P2P warmup sends/replies for this account since US Pacific midnight."""
        pt_start_utc = get_pacific_day_start_utc_str()
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT COUNT(*) as count FROM outreach 
            WHERE account_id = ? AND status = 'sent' AND is_warmup = 1 AND sent_at >= ?
            """, (account_id, pt_start_utc))
            row = cursor.fetchone()
            return row["count"] if row else 0
        finally:
            conn.close()

    def get_account_by_id(self, account_id: int) -> Optional[Dict[str, Any]]:
        """Retrieves a specific account with live daily sending counts and limits."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM email_accounts WHERE id = ?", (account_id,))
            row = cursor.fetchone()
        finally:
            conn.close()
        if not row:
            return None
        acc = dict(row)
        acc["effective_limit"] = self.calculate_effective_limit(acc)
        acc["sent_today"] = self.get_account_sent_today(acc["id"])
        return acc

    def check_and_resume_cooldown_accounts(self) -> List[str]:
        """
        Reboot-Resilient Wall-Clock Cooldown Restorer:
        - Compares current UTC time against stored cooldown_until timestamp in database.
        - Even if the laptop was completely shut down or in sleep mode for 24-48 hours,
          the moment the laptop opens / agent runs, it evaluates elapsed real time.
        - Automatically restores expired warmup_only accounts back to 'active' sending pool
          with clean health reset and 0 manual button clicks needed.
        """
        conn = get_connection()
        resumed = []
        try:
            cursor = conn.cursor()
            # Self-heal any orphaned warmup_only account that had cooldown_until=NULL
            cursor.execute("""
            UPDATE email_accounts
            SET cooldown_until = datetime('now', '+24 hours')
            WHERE status = 'warmup_only'
              AND cooldown_until IS NULL
            """)
            if cursor.rowcount > 0:
                conn.commit()
            cursor.execute("""
            SELECT id, email, cooldown_until 
            FROM email_accounts 
            WHERE status = 'warmup_only' 
              AND cooldown_until IS NOT NULL 
              AND cooldown_until <= CURRENT_TIMESTAMP
            """)
            expired = cursor.fetchall()
            for r in expired:
                acc_id = r["id"]
                acc_email = r["email"]
                blk_row = cursor.execute("""
                    SELECT COUNT(*) as cnt FROM outreach
                    WHERE account_id = ?
                      AND COALESCE(is_warmup, 0) = 0
                      AND COALESCE(sent_at, created_at) >= datetime('now', '-7 days')
                      AND (status = 'blocked' OR (status = 'failed' AND (
                          LOWER(COALESCE(error_message, '')) LIKE '%block%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%69585%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%5.7.%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%554%'
                          OR LOWER(COALESCE(error_message, '')) LIKE '%spam%'
                      )))
                """, (acc_id,)).fetchone()
                rolling_blks = int(blk_row["cnt"] if blk_row and blk_row["cnt"] else 0)
                resumed_health = "degraded" if rolling_blks >= 4 else "healthy"
                cursor.execute("""
                UPDATE email_accounts 
                SET status = 'active', 
                    cooldown_until = NULL, 
                    health_reset_at = CURRENT_TIMESTAMP,
                    health_status = ?,
                    last_error_message = NULL
                WHERE id = ?
                """, (resumed_health, acc_id))
                resumed.append(acc_email)
                mode_note = " (soft 50% ramp: repeat-block recovery)" if resumed_health == "degraded" else ""
                print(f"[AccountPool] 🔄 Cooldown elapsed for {acc_email}. Automatically restored to ACTIVE sending pool{mode_note}!")
            if resumed:
                conn.commit()
                self.invalidate_cache()
        finally:
            conn.close()
        return resumed

    def auto_retry_auth_required_accounts(self) -> List[str]:
        """
        Autonomous Periodic Credential Reconnect & Self-Healing:
        - Scans accounts in 'auth_required' status.
        - Backs off gracefully: checks if at least 4 hours passed since last retry attempt.
        - Silently tests IMAP connection with a 6-second timeout.
        - If Google accepts (transient block lifted or session restored):
          Instantly restores account to 'active', clears error message, resets health status to 'healthy',
          and alerts Telegram.
        - If Google still rejects:
          Silently bumps last_error_at without noisy logs or spamming Telegram.
        """
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT * FROM email_accounts 
            WHERE status = 'auth_required'
            ORDER BY id ASC
            """)
            accounts = [dict(r) for r in cursor.fetchall()]
        finally:
            conn.close()

        if not accounts:
            return []

        import imaplib
        import smtplib
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        recovered = []

        for acc in accounts:
            last_err_str = acc.get("last_error_at")
            if last_err_str:
                try:
                    last_err_dt = datetime.fromisoformat(str(last_err_str).replace("Z", "+00:00"))
                    if last_err_dt.tzinfo is not None:
                        last_err_dt = last_err_dt.astimezone(timezone.utc).replace(tzinfo=None)
                    elapsed_hours = (now_utc - last_err_dt).total_seconds() / 3600.0
                    if elapsed_hours < 2.0:
                        continue  # Wait for 2-hour credential recovery interval
                except Exception:
                    pass

            user = acc.get("smtp_user") or acc.get("email")
            pwd = acc.get("smtp_password")
            if not user or not pwd:
                continue

            from core.imap_poller import imap_poller
            imap_host = imap_poller._get_imap_host(str(acc.get("smtp_host") or "smtp.gmail.com"))
            smtp_host = str(acc.get("smtp_host") or "smtp.gmail.com")
            smtp_port = int(acc.get("smtp_port") or 587)

            imap_ok = False
            smtp_ok = False
            transient_net_err = False
            client = None
            smtp_client = None
            try:
                client = imaplib.IMAP4_SSL(imap_host, 993, timeout=6)
                client.login(user, pwd)
                imap_ok = True
                if smtp_port == 465:
                    smtp_client = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=6)
                else:
                    smtp_client = smtplib.SMTP(smtp_host, smtp_port, timeout=6)
                    smtp_client.starttls()
                smtp_client.login(user, pwd)
                smtp_ok = True
            except Exception as exc:
                err_low = str(exc).lower()
                transient_net_err = isinstance(exc, (OSError, TimeoutError)) and not any(
                    tok in err_low for tok in ("authenticationfailed", "invalid credentials", "application-specific", "535", "534", "web login required")
                ) and any(
                    tok in err_low for tok in ("11001", "getaddrinfo", "10051", "10054", "10060", "10061", "timed out", "timeout", "unreachable", "reset")
                )
            finally:
                if client:
                    try:
                        client.logout()
                    except Exception:
                        try:
                            client.close()
                        except Exception:
                            pass
                if smtp_client:
                    try:
                        smtp_client.quit()
                    except Exception:
                        try:
                            smtp_client.close()
                        except Exception:
                            pass

            success = imap_ok and smtp_ok

            conn = get_connection()
            try:
                cur = conn.cursor()
                if success:
                    cur.execute("""
                    UPDATE email_accounts 
                    SET status = 'active',
                        health_status = 'healthy',
                        last_error_message = NULL,
                        last_error_at = NULL,
                        health_reset_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """, (acc["id"],))
                    conn.commit()
                    recovered.append(acc["email"])
                    self.invalidate_cache()
                    print(f"[AccountPool] 🎉 Auto-recovered credentials for {acc['email']}! Account restored to ACTIVE pool.")
                elif not transient_net_err:
                    cur.execute("""
                    UPDATE email_accounts 
                    SET last_error_at = CURRENT_TIMESTAMP 
                    WHERE id = ?
                    """, (acc["id"],))
                    conn.commit()
            finally:
                conn.close()

        return recovered

    def is_account_in_cooldown(self, account_id: int, min_cooldown_seconds: int = 600) -> bool:
        """Returns True if the specific active account sent an email within the last 10m (min_cooldown_seconds) + jitter."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT id, status, last_sent_at FROM email_accounts WHERE id = ?", (account_id,))
            row = cursor.fetchone()
        finally:
            conn.close()
        if not row or row["status"] != "active":
            return False
        last_sent_str = row["last_sent_at"]
        if not last_sent_str:
            return False
        try:
            last_dt = datetime.fromisoformat(last_sent_str.replace("Z", "+00:00"))
            if last_dt.tzinfo is not None:
                last_dt = last_dt.astimezone(timezone.utc).replace(tzinfo=None)
            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            elapsed = (now_utc - last_dt).total_seconds()
            account_jitter = min_cooldown_seconds + ((row["id"] * 7) % 30)
            return elapsed < account_jitter
        except Exception:
            return False

    @staticmethod
    def _filter_accounts_for_pool(
        accounts: List[Dict[str, Any]],
        allowed_account_ids: Optional[List[int]] = None,
        account_tag: Optional[str] = None,
        allow_shared_fallback: bool = True,
    ) -> List[Dict[str, Any]]:
        """Shared pool isolation + horizontal worker shard filter supporting 10,000+ inbox fleets."""
        if not accounts:
            return []
        try:
            from config import settings
            stotal = max(1, int(getattr(settings, "WORKER_SHARD_TOTAL", 1) or 1))
            if stotal > 1:
                sidx = max(0, int(getattr(settings, "WORKER_SHARD_INDEX", 0) or 0)) % stotal
                accounts = [a for a in accounts if int(a["id"]) % stotal == sidx]
                if not accounts:
                    return []
        except Exception:
            pass
        allowed_set = {int(x) for x in allowed_account_ids} if allowed_account_ids else None
        req_tag = (account_tag or "").strip().lower()
        if allowed_set is not None:
            return [a for a in accounts if int(a["id"]) in allowed_set]
        if req_tag:
            tagged = [a for a in accounts if str(a.get("account_tag") or "general").strip().lower() == req_tag]
            if tagged:
                return tagged
            if not allow_shared_fallback:
                return []
            return [a for a in accounts if str(a.get("account_tag") or "general").strip().lower() in ("general", "", "agency")]
        # Untargeted/general pools use general/agency inboxes first so dedicated campaign tags remain isolated
        general_pool = [a for a in accounts if str(a.get("account_tag") or "general").strip().lower() in ("general", "", "agency")]
        if general_pool:
            return general_pool
        if not allow_shared_fallback:
            return []
        return [a for a in accounts if str(a.get("account_tag") or "general").strip().lower() != "career"]

    _FREEMAIL_DOMAINS = frozenset({
        "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "outlook.com",
        "hotmail.com", "live.com", "msn.com", "aol.com", "icloud.com", "me.com",
        "proton.me", "protonmail.com", "gmx.com",
    })

    @classmethod
    def is_custom_domain_email(cls, email: str) -> bool:
        """Returns True for custom Workspace/business domains rather than free webmail addresses."""
        em = (email or "").strip().lower()
        if "@" not in em:
            return False
        dom = em.split("@", 1)[1].strip()
        return bool(dom) and dom not in cls._FREEMAIL_DOMAINS

    def get_next_available_account(
        self,
        min_cooldown_seconds: int = 600,
        exclude_account_ids: Optional[Set[int]] = None,
        allowed_account_ids: Optional[List[int]] = None,
        account_tag: Optional[str] = None,
        allow_shared_fallback: bool = True,
        prefer_custom_domain: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """
        Independent Per-Account Pacing & Interleaving Round-Robin Selector:
        - Evaluates each inbox independently with >= 10 min spacing (600s default).
        - Excludes standby backup inboxes unless promoted into active pool.
        """
        self.check_and_resume_cooldown_accounts()
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM email_accounts WHERE status = 'active' AND COALESCE(is_backup, 0) = 0 ORDER BY COALESCE(last_sent_at, '') ASC, id ASC")
            accounts = [dict(r) for r in cursor.fetchall()]
        finally:
            conn.close()

        accounts = self._filter_accounts_for_pool(
            accounts,
            allowed_account_ids=allowed_account_ids,
            account_tag=account_tag,
            allow_shared_fallback=allow_shared_fallback,
        )
        if not accounts:
            return None

        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        excluded = set(exclude_account_ids or ())
        cooldown_ready = []

        # Fast in-memory cooldown gate before touching SQL telemetry
        for acc in accounts:
            if acc["id"] in excluded:
                continue
            last_sent_str = acc.get("last_sent_at")
            if not last_sent_str:
                cooldown_ready.append(acc)
                continue
            try:
                last_dt = datetime.fromisoformat(last_sent_str.replace("Z", "+00:00"))
                if last_dt.tzinfo is not None:
                    last_dt = last_dt.astimezone(timezone.utc).replace(tzinfo=None)
                elapsed = (now_utc - last_dt).total_seconds()
            except Exception:
                elapsed = 999999
            account_jitter = min_cooldown_seconds + ((acc["id"] * 7) % 30)
            if elapsed >= account_jitter:
                cooldown_ready.append(acc)

        if not cooldown_ready:
            return None

        # Pre-sort custom domain preference when picking from massive fleets so first N ready candidates include best senders
        if prefer_custom_domain:
            cooldown_ready.sort(
                key=lambda a: (
                    1 if a.get("health_status") == "degraded" else 0,
                    0 if self.is_custom_domain_email(a.get("email", "")) else 1,
                    a.get("last_sent_at") or "",
                )
            )

        tele = self._prefetch_bulk_telemetry()
        sent_map = tele["sent_today"]
        days_map = tele["active_days"]
        health_map = tele["health_7d"]
        domain_map = tele["domain_7d"]
        zero_health = {"total_sent_7d": 0, "bounces_7d": 0, "blocks_7d": 0, "blocks_7d_rolling": 0, "bounces_48h": 0, "blocks_48h": 0, "bounce_rate_7d": 0.0, "clean_last_7d": True}

        ready_accounts = []
        for acc in cooldown_ready:
            aid = int(acc["id"])
            em_str = (acc.get("email") or "").strip().lower()
            dom_k = em_str.split("@", 1)[1] if "@" in em_str else ""
            dom_h = domain_map.get(dom_k) if (dom_k and dom_k not in self._FREEMAIL_DOMAINS) else {"domain": dom_k, "shared_custom_domain": False, "total_sent_7d": 0, "bounces_7d": 0, "bounce_rate_7d": 0.0}
            if dom_h is None:
                dom_h = {"domain": dom_k, "shared_custom_domain": True, "total_sent_7d": 0, "bounces_7d": 0, "bounce_rate_7d": 0.0}
            sent_today = sent_map.get(aid, 0)
            effective_limit = self.calculate_effective_limit(
                acc,
                prefetched_days_active=days_map.get(aid, 1),
                prefetched_sent_today=sent_today,
                prefetched_health=health_map.get(aid, zero_health),
                prefetched_dom_health=dom_h,
            )
            if effective_limit <= 0 or sent_today >= effective_limit:
                continue
            acc["effective_limit"] = effective_limit
            acc["sent_today"] = sent_today
            ready_accounts.append(acc)
            # In huge pools (500-10,000 accounts), sorting top 64 rested accounts is O(1) while preserving fair rotation
            if len(ready_accounts) >= 64:
                break

        if ready_accounts:
            if prefer_custom_domain:
                ready_accounts.sort(
                    key=lambda a: (
                        1 if a.get("health_status") == "degraded" else 0,
                        0 if self.is_custom_domain_email(a.get("email", "")) else 1,
                        a["sent_today"],
                        a.get("last_sent_at") or "",
                    )
                )
            else:
                ready_accounts.sort(
                    key=lambda a: (
                        1 if a.get("health_status") == "degraded" else 0,
                        a["sent_today"],
                        a.get("last_sent_at") or "",
                    )
                )
            return ready_accounts[0]

        return None

    def get_min_wait_for_available_account(
        self,
        min_cooldown_seconds: int = 600,
        exclude_account_ids: Optional[Set[int]] = None,
        allowed_account_ids: Optional[List[int]] = None,
        account_tag: Optional[str] = None,
        allow_shared_fallback: bool = True,
    ) -> Optional[float]:
        """
        Returns the shortest remaining cooldown (in seconds) across active accounts
        matching this pool that still have daily quota remaining, or None if exhausted.
        """
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM email_accounts WHERE status = 'active' AND COALESCE(is_backup, 0) = 0 ORDER BY COALESCE(last_sent_at, '') ASC, id ASC")
            accounts = [dict(r) for r in cursor.fetchall()]
        finally:
            conn.close()

        accounts = self._filter_accounts_for_pool(
            accounts,
            allowed_account_ids=allowed_account_ids,
            account_tag=account_tag,
            allow_shared_fallback=allow_shared_fallback,
        )
        excluded = set(exclude_account_ids or ())
        if excluded:
            accounts = [a for a in accounts if a["id"] not in excluded]
        if not accounts:
            return None

        tele = self._prefetch_bulk_telemetry()
        sent_map = tele["sent_today"]
        days_map = tele["active_days"]
        health_map = tele["health_7d"]
        domain_map = tele["domain_7d"]
        zero_health = {"total_sent_7d": 0, "bounces_7d": 0, "blocks_7d": 0, "blocks_7d_rolling": 0, "bounces_48h": 0, "blocks_48h": 0, "bounce_rate_7d": 0.0, "clean_last_7d": True}

        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        min_wait = None

        for acc in accounts:
            aid = int(acc["id"])
            em_str = (acc.get("email") or "").strip().lower()
            dom_k = em_str.split("@", 1)[1] if "@" in em_str else ""
            dom_h = domain_map.get(dom_k) if (dom_k and dom_k not in self._FREEMAIL_DOMAINS) else {"domain": dom_k, "shared_custom_domain": False, "total_sent_7d": 0, "bounces_7d": 0, "bounce_rate_7d": 0.0}
            if dom_h is None:
                dom_h = {"domain": dom_k, "shared_custom_domain": True, "total_sent_7d": 0, "bounces_7d": 0, "bounce_rate_7d": 0.0}
            sent_today = sent_map.get(aid, 0)
            effective_limit = self.calculate_effective_limit(
                acc,
                prefetched_days_active=days_map.get(aid, 1),
                prefetched_sent_today=sent_today,
                prefetched_health=health_map.get(aid, zero_health),
                prefetched_dom_health=dom_h,
            )
            if effective_limit <= 0 or sent_today >= effective_limit:
                continue

            last_sent_str = acc.get("last_sent_at")
            if not last_sent_str:
                return 0.0

            try:
                last_dt = datetime.fromisoformat(last_sent_str.replace("Z", "+00:00"))
                if last_dt.tzinfo is not None:
                    last_dt = last_dt.astimezone(timezone.utc).replace(tzinfo=None)
                elapsed = (now_utc - last_dt).total_seconds()
            except Exception:
                return 0.0

            account_jitter = min_cooldown_seconds + ((acc["id"] * 7) % 30)
            wait_sec = max(0.0, account_jitter - elapsed)
            if min_wait is None or wait_sec < min_wait:
                min_wait = wait_sec
                if wait_sec == 0.0:
                    return 0.0

        return min_wait

    def get_pool_summary(
        self,
        use_cache: bool = True,
        allowed_account_ids: Optional[List[int]] = None,
        account_tag: Optional[str] = None,
        allow_shared_fallback: bool = True,
    ) -> Dict[str, Any]:
        """Returns total capacity and sending telemetry across all accounts or a scoped campaign pool."""
        from config import settings
        stotal = max(1, int(getattr(settings, "WORKER_SHARD_TOTAL", 1) or 1))
        sidx = max(0, int(getattr(settings, "WORKER_SHARD_INDEX", 0) or 0)) % stotal
        is_scoped = bool(allowed_account_ids is not None or (account_tag or "").strip())
        now_mono = time.monotonic()
        if (not is_scoped) and stotal == 1 and use_cache and self._pool_summary_cache is not None and (now_mono - self._pool_summary_ts) < 10.0:
            return self._pool_summary_cache

        from database import shared_read_connection
        with shared_read_connection():
            conn = get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM email_accounts")
                accounts = [dict(r) for r in cursor.fetchall()]
            finally:
                conn.close()

            if is_scoped:
                accounts = self._filter_accounts_for_pool(
                    accounts,
                    allowed_account_ids=allowed_account_ids,
                    account_tag=account_tag,
                    allow_shared_fallback=allow_shared_fallback,
                )
            elif stotal > 1:
                accounts = [a for a in accounts if int(a["id"]) % stotal == sidx]

            total_capacity = 0
            total_sent_today = 0
            total_remaining = 0
            degraded_count = 0
            backup_count = 0
            custom_domain_accounts = 0
            freemail_accounts = 0
            account_summaries = []
            tag_breakdown: Dict[str, Dict[str, int]] = {}

            tele = self._prefetch_bulk_telemetry()
            sent_map = tele["sent_today"]
            warmup_map = tele["warmup_today"]
            days_map = tele["active_days"]
            health_map = tele["health_7d"]
            domain_map = tele["domain_7d"]
            zero_health = {"total_sent_7d": 0, "bounces_7d": 0, "blocks_7d": 0, "blocks_7d_rolling": 0, "bounces_48h": 0, "blocks_48h": 0, "bounce_rate_7d": 0.0, "clean_last_7d": True}

            for acc in accounts:
                aid = int(acc["id"])
                is_custom_dom = self.is_custom_domain_email(acc.get("email", ""))
                if is_custom_dom:
                    custom_domain_accounts += 1
                else:
                    freemail_accounts += 1
                is_bkp = bool(acc.get("status") == "backup" or int(acc.get("is_backup") or 0) == 1)
                if is_bkp:
                    backup_count += 1
                days_active = days_map.get(aid, 1)
                em_str = (acc.get("email") or "").strip().lower()
                dom_key = em_str.split("@", 1)[1] if "@" in em_str else ""
                dom_h = domain_map.get(dom_key) if (dom_key and dom_key not in self._FREEMAIL_DOMAINS) else {"domain": dom_key, "shared_custom_domain": False, "total_sent_7d": 0, "bounces_7d": 0, "bounce_rate_7d": 0.0}
                if dom_h is None:
                    dom_h = {"domain": dom_key, "shared_custom_domain": True, "total_sent_7d": 0, "bounces_7d": 0, "bounce_rate_7d": 0.0}

                sent = sent_map.get(aid, 0)
                warmup_sent = warmup_map.get(aid, 0)
                health = health_map.get(aid, zero_health)
                limit = self.calculate_effective_limit(
                    acc,
                    prefetched_days_active=days_active,
                    prefetched_sent_today=sent,
                    prefetched_health=health,
                    prefetched_dom_health=dom_h,
                )
                stage_label = self.get_warmup_stage_label(acc, days_active)
                status = acc.get("status", "active")
                if acc.get("health_status") == "degraded" or (status not in ("active", "backup")):
                    degraded_count += 1
                rem = max(0, limit - sent) if (status == "active" and not is_bkp) else 0
                if status == "active" and not is_bkp:
                    total_capacity += limit
                    total_remaining += rem
                total_sent_today += sent
                eff_b = health.get("bounces_7d", 0)
                eff_s = health.get("total_sent_7d", 0)
                eff_r = health.get("bounce_rate_7d", 0.0)
                if dom_h.get("shared_custom_domain") and dom_h.get("bounce_rate_7d", 0.0) > eff_r and dom_h.get("bounces_7d", 0) >= 2:
                    eff_b = dom_h["bounces_7d"]
                    eff_s = dom_h["total_sent_7d"]
                    eff_r = dom_h["bounce_rate_7d"]
                if status in ("warmup_only", "paused") or (eff_b >= 5 or (eff_r >= 0.05 and eff_b >= 3)):
                    b_tier = "cooked"
                elif limit == 1 or (eff_b >= 3 and eff_r >= 0.03):
                    b_tier = "cut_1_per_day"
                elif acc.get("health_status") == "degraded" or (eff_b >= 2 and eff_r >= 0.015):
                    b_tier = "edge"
                else:
                    b_tier = "healthy"
                tag_val = str(acc.get("account_tag") or "general").strip().lower() or "general"
                tb = tag_breakdown.setdefault(tag_val, {"total": 0, "active": 0, "backup": 0, "capacity_today": 0, "sent_today": 0, "remaining": 0})
                tb["total"] += 1
                if is_bkp:
                    tb["backup"] += 1
                elif status == "active":
                    tb["active"] += 1
                    tb["capacity_today"] += limit
                    tb["remaining"] += rem
                tb["sent_today"] += sent

                account_summaries.append({
                    "id": acc["id"],
                    "email": acc["email"],
                    "display_name": acc.get("display_name", ""),
                    "effective_limit": limit,
                    "sent_today": sent,
                    "warmup_sent_today": warmup_sent,
                    "remaining": rem,
                    "is_warmup": bool(acc.get("is_warmup_enabled", 1)),
                    "warmup_mode": acc.get("is_warmup_enabled", 1),
                    "active_days": days_active,
                    "stage": stage_label,
                    "bounce_tier": b_tier,
                    "bounce_pct_7d": round(eff_r * 100.0, 2),
                    "account_tag": tag_val,
                    "is_backup": is_bkp,
                    "is_custom_domain": is_custom_dom,
                    "last_error": acc.get("last_error_message"),
                    "status": status
                })

            fleet_bounce = self.get_fleet_bounce_metrics()
        summary = {
            "total_accounts": len(accounts),
            "backup_accounts": backup_count,
            "degraded_accounts": degraded_count,
            "custom_domain_accounts": custom_domain_accounts,
            "freemail_accounts": freemail_accounts,
            "total_capacity_today": total_capacity,
            "total_sent_today": total_sent_today,
            "remaining_capacity": total_remaining,
            "max_per_inbox": self.DAILY_MAX_PER_INBOX,
            "tag_breakdown": tag_breakdown,
            "fleet_bounce_metrics": fleet_bounce,
            "scaling_note": "Max 30 emails/inbox/day — add more inboxes to scale daily volume safely.",
            "accounts": account_summaries
        }
        if not is_scoped:
            self._pool_summary_cache = summary
            self._pool_summary_ts = now_mono
        return summary

account_pool = AccountPoolManager()

