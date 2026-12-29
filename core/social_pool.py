import random
from datetime import datetime, date, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.account_pool import get_pacific_day_start_utc_str
from database import get_connection


PLATFORM_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "instagram": {
        "dm_limit": 18,
        "engage_limit": 40,
        "hourly_cap": 6,
        "min_gap_s": 240,
        "max_gap_s": 540,
        "burst_n": 6,
        "break_mins": (15, 30),
        "daily_window_hours": 3.0,
        "one_msg_before_accept": True,
    },
    "linkedin": {
        "dm_limit": 20,
        "engage_limit": 35,
        "hourly_cap": 6,
        "min_gap_s": 240,
        "max_gap_s": 540,
        "burst_n": 5,
        "break_mins": (20, 40),
        "daily_window_hours": 3.5,
        "one_msg_before_accept": False,
    },
    "twitter": {
        "dm_limit": 18,
        "engage_limit": 40,
        "hourly_cap": 8,
        "min_gap_s": 210,
        "max_gap_s": 480,
        "burst_n": 7,
        "break_mins": (15, 28),
        "daily_window_hours": 3.5,
        "one_msg_before_accept": False,
    },
    "facebook_page": {
        # Meta Pages forbid unsolicited cold DMs: 0 cold DMs, warm comment/inbound replies only
        "dm_limit": 0,
        "engage_limit": 35,
        "hourly_cap": 12,
        "min_gap_s": 120,
        "max_gap_s": 260,
        "burst_n": 8,
        "break_mins": (10, 22),
        "daily_window_hours": 5.0,
        "one_msg_before_accept": True,
    },
    "reddit": {
        "dm_limit": 15,
        "engage_limit": 25,
        "hourly_cap": 5,
        "min_gap_s": 240,
        "max_gap_s": 540,
        "burst_n": 5,
        "break_mins": (20, 40),
        "daily_window_hours": 3.0,
        "one_msg_before_accept": False,
    },
    "skool": {
        "dm_limit": 12,
        "engage_limit": 20,
        "hourly_cap": 5,
        "min_gap_s": 240,
        "max_gap_s": 540,
        "burst_n": 5,
        "break_mins": (20, 40),
        "daily_window_hours": 3.0,
        "one_msg_before_accept": False,
    },
    "tiktok": {
        "dm_limit": 10,
        "engage_limit": 30,
        "hourly_cap": 6,
        "min_gap_s": 240,
        "max_gap_s": 540,
        "burst_n": 5,
        "break_mins": (20, 40),
        "daily_window_hours": 3.0,
        "one_msg_before_accept": True,
    },
    "youtube_shorts": {
        "dm_limit": 0,
        "engage_limit": 25,
        "hourly_cap": 6,
        "min_gap_s": 180,
        "max_gap_s": 420,
        "burst_n": 6,
        "break_mins": (15, 30),
        "daily_window_hours": 4.0,
        "one_msg_before_accept": False,
    },
}


def normalize_platform(platform: str) -> str:
    p = (platform or "").strip().lower()
    if p == "x":
        return "twitter"
    if p in ("fb", "facebook"):
        return "facebook_page"
    if p in ("yt", "youtube", "shorts", "youtube_short"):
        return "youtube_shorts"
    if p in ("tt", "tik_tok"):
        return "tiktok"
    return p


class SocialAccountPool:
    """
    Independent Multi-Platform Social Reachout Pool Manager:
    - Decoupled completely from Gmail's 30/inbox/day ceiling
    - Stops early BEFORE triggering platform blocks / shadow-filtering
    - Enforces unaged 21-day ramp vs. aged immediate ramp, 2.5-4h daytime windows,
      randomized cooldown gaps, and periodic human break timeouts
    - Pauses and notifies Telegram immediately on CAPTCHA / 2FA / verification prompts
    """

    def get_active_days(self, account: Dict[str, Any]) -> int:
        ref = account.get("first_active_date") or str(account.get("created_at") or "")[:10]
        if not ref:
            return 1
        try:
            start_d = date.fromisoformat(ref[:10])
            return max(1, (date.today() - start_d).days + 1)
        except Exception:
            return 1

    def calculate_effective_dm_limit(self, account: Dict[str, Any]) -> int:
        status = (account.get("status") or "active").lower()
        if status != "active" or int(account.get("is_backup") or 0) == 1:
            return 0
        plat = normalize_platform(account.get("platform") or "")
        cfg = PLATFORM_DEFAULTS.get(plat, PLATFORM_DEFAULTS["twitter"])
        if plat == "facebook_page" or cfg["dm_limit"] == 0:
            return 0

        raw_cap = max(0, int(account.get("daily_dm_limit") or cfg["dm_limit"]))
        days = self.get_active_days(account)
        is_aged = bool(int(account.get("is_aged") or 0) == 1)

        if is_aged:
            ratio = 0.65 if days <= 2 else 1.0
        else:
            if days <= 4:
                ratio = 0.0  # First 4 days: natural browsing & post likes only
            elif days <= 10:
                ratio = 0.30
            elif days <= 20:
                ratio = 0.65
            else:
                ratio = 1.0

        eff = int(round(raw_cap * ratio))
        if ratio > 0 and eff == 0 and raw_cap > 0:
            eff = 3
        return eff

    def calculate_effective_engage_limit(self, account: Dict[str, Any]) -> int:
        status = (account.get("status") or "active").lower()
        if status not in ("active", "warmup_only") or int(account.get("is_backup") or 0) == 1:
            return 0
        plat = normalize_platform(account.get("platform") or "")
        cfg = PLATFORM_DEFAULTS.get(plat, PLATFORM_DEFAULTS["twitter"])
        return max(1, int(account.get("daily_engage_limit") or cfg["engage_limit"]))

    def get_sent_counts_today(self, account_id: int) -> Dict[str, int]:
        pt_start = get_pacific_day_start_utc_str()
        hour_ago = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
        conn = get_connection()
        try:
            row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN action_type IN ('dm', 'connect_note') THEN 1 ELSE 0 END) AS dm_today,
                    SUM(CASE WHEN action_type IN ('profile_visit', 'like_post', 'post_reply') THEN 1 ELSE 0 END) AS engage_today,
                    SUM(CASE WHEN sent_at >= ? THEN 1 ELSE 0 END) AS actions_last_hour
                FROM social_outreach
                WHERE social_account_id = ? AND status = 'sent' AND sent_at >= ?
                """,
                (hour_ago, account_id, pt_start),
            ).fetchone()
        finally:
            conn.close()
        return {
            "dm_today": int((row["dm_today"] if row else 0) or 0),
            "engage_today": int((row["engage_today"] if row else 0) or 0),
            "actions_last_hour": int((row["actions_last_hour"] if row else 0) or 0),
        }

    def is_within_daily_session_window(self, account: Dict[str, Any], now_utc: Optional[datetime] = None) -> bool:
        """Prevents 24/7 bot behavior by gating cold DM sessions to a <= daily_window_hours span per day."""
        plat = normalize_platform(account.get("platform") or "")
        cfg = PLATFORM_DEFAULTS.get(plat, PLATFORM_DEFAULTS["twitter"])
        max_hours = float(cfg.get("daily_window_hours") or 3.5)
        win_start_str = (account.get("window_start_utc") or "").strip()
        if not win_start_str:
            return True
        now = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)
        try:
            ws = datetime.fromisoformat(win_start_str.replace("Z", "+00:00"))
            if ws.tzinfo is not None:
                ws = ws.astimezone(timezone.utc).replace(tzinfo=None)
            # New Pacific day resets session window cleanly
            pt_start = datetime.fromisoformat(get_pacific_day_start_utc_str())
            if ws < pt_start:
                return True
            elapsed_hours = (now - ws).total_seconds() / 3600.0
            return elapsed_hours <= max_hours
        except Exception:
            return True

    def is_account_ready_now(
        self,
        account: Dict[str, Any],
        action_category: str = "dm",
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Checks status, cooldown_until, break_until, hourly burst cap, daily ceiling, and zero-sleep window."""
        now = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)
        status = (account.get("status") or "active").lower()
        if int(account.get("is_backup") or 0) == 1 or status != "active":
            return {"ready": False, "reason": f"status_{status}"}

        for field, label in (("break_until", "human_break"), ("cooldown_until", "cooldown")):
            raw_ts = (account.get(field) or "").strip()
            if raw_ts:
                try:
                    dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                    if dt.tzinfo is not None:
                        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
                    if dt > now:
                        wait_s = int((dt - now).total_seconds())
                        return {"ready": False, "reason": label, "wait_seconds": wait_s}
                except Exception:
                    pass

        if action_category == "dm" and not self.is_within_daily_session_window(account, now_utc=now):
            return {"ready": False, "reason": "daily_window_elapsed"}

        counts = self.get_sent_counts_today(account["id"])
        plat = normalize_platform(account.get("platform") or "")
        cfg = PLATFORM_DEFAULTS.get(plat, PLATFORM_DEFAULTS["twitter"])
        hr_cap = max(1, int(account.get("hourly_action_limit") or cfg["hourly_cap"]))
        if counts["actions_last_hour"] >= hr_cap:
            return {"ready": False, "reason": "hourly_cap"}

        if action_category == "dm":
            eff_dm = self.calculate_effective_dm_limit(account)
            if counts["dm_today"] >= eff_dm:
                return {"ready": False, "reason": "daily_dm_cap_reached"}
        else:
            eff_eng = self.calculate_effective_engage_limit(account)
            if counts["engage_today"] >= eff_eng:
                return {"ready": False, "reason": "daily_engage_cap_reached"}

        return {"ready": True, "counts": counts}

    def get_next_available_account(
        self,
        platform: str,
        action_category: str = "dm",
        execution_mode: Optional[str] = None,
        account_tag: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        plat = normalize_platform(platform)
        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT * FROM social_accounts WHERE platform = ? AND status = 'active' AND COALESCE(is_backup, 0) = 0",
                (plat,),
            ).fetchall()
        finally:
            conn.close()

        candidates: List[Dict[str, Any]] = []
        for r in rows:
            acc = dict(r)
            if execution_mode and acc.get("execution_mode") != execution_mode:
                continue
            if account_tag and (acc.get("account_tag") or "general") != account_tag:
                continue
            chk = self.is_account_ready_now(acc, action_category=action_category)
            if chk.get("ready"):
                acc["_counts"] = chk.get("counts", {})
                candidates.append(acc)

        if not candidates:
            return None

        # Prefer accounts with lowest usage today and oldest last action
        candidates.sort(key=lambda a: (a["_counts"].get("dm_today", 0) + a["_counts"].get("engage_today", 0), a["id"]))
        return candidates[0]

    def record_action_and_schedule_timeout(self, account_id: int) -> Dict[str, Any]:
        """Updates burst counters, sets randomized cooldown_until, and triggers break_until timeouts cleanly."""
        conn = get_connection()
        try:
            row = conn.execute("SELECT * FROM social_accounts WHERE id = ? LIMIT 1", (account_id,)).fetchone()
            if not row:
                return {}
            acc = dict(row)
            plat = normalize_platform(acc.get("platform") or "")
            cfg = PLATFORM_DEFAULTS.get(plat, PLATFORM_DEFAULTS["twitter"])

            now = datetime.now(timezone.utc).replace(tzinfo=None)
            pt_start = datetime.fromisoformat(get_pacific_day_start_utc_str())
            ws_str = (acc.get("window_start_utc") or "").strip()
            new_ws = ws_str
            try:
                ws_dt = datetime.fromisoformat(ws_str.replace("Z", "+00:00")).replace(tzinfo=None) if ws_str else None
            except Exception:
                ws_dt = None
            if not ws_dt or ws_dt < pt_start:
                new_ws = now.isoformat()

            gap_secs = random.randint(int(cfg["min_gap_s"]), int(cfg["max_gap_s"]))
            cooldown_dt = now + timedelta(seconds=gap_secs)

            burst = int(acc.get("actions_in_burst") or 0) + 1
            break_dt = None
            break_reason = ""
            if burst >= int(cfg["burst_n"]):
                b_lo, b_hi = cfg["break_mins"]
                break_mins = random.randint(int(b_lo), int(b_hi))
                break_dt = now + timedelta(minutes=break_mins)
                burst = 0
                break_reason = f"Human rest timeout ({break_mins}m after {cfg['burst_n']} actions)"

            conn.execute(
                """
                UPDATE social_accounts
                SET last_action_at = ?,
                    window_start_utc = ?,
                    cooldown_until = ?,
                    actions_in_burst = ?,
                    break_until = COALESCE(?, break_until),
                    cooldown_reason = CASE WHEN ? != '' THEN ? ELSE cooldown_reason END
                WHERE id = ?
                """,
                (
                    now.isoformat(),
                    new_ws,
                    cooldown_dt.isoformat(),
                    burst,
                    break_dt.isoformat() if break_dt else None,
                    break_reason,
                    break_reason,
                    account_id,
                ),
            )
            conn.commit()
            return {
                "cooldown_seconds": gap_secs,
                "break_minutes": int((break_dt - now).total_seconds() // 60) if break_dt else 0,
            }
        finally:
            conn.close()

    def promote_backup_social_account(self, platform: str, reason: str = "primary_needs_attention") -> Optional[Dict[str, Any]]:
        """Promotes the healthiest standby backup social account on matching platform."""
        plat = normalize_platform(platform)
        conn = get_connection()
        try:
            pick = conn.execute(
                """
                SELECT * FROM social_accounts
                WHERE platform = ? AND (status = 'backup' OR COALESCE(is_backup, 0) = 1)
                ORDER BY is_aged DESC, id ASC
                LIMIT 1
                """,
                (plat,),
            ).fetchone()
            if not pick:
                return None
            pick_d = dict(pick)
            conn.execute(
                """
                UPDATE social_accounts
                SET status = 'active', is_backup = 0, cooldown_reason = ?
                WHERE id = ?
                """,
                (f"Promoted from backup: {reason}"[:180], pick_d["id"]),
            )
            conn.commit()
            return pick_d
        finally:
            conn.close()

    def flag_account_needs_attention(
        self,
        account_id: int,
        reason: str,
        soft_cooldown_hours: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Immediately halts automation on login/2FA/CAPTCHA/restriction and promotes backup if available."""
        conn = get_connection()
        plat = ""
        handle = ""
        try:
            row = conn.execute("SELECT platform, handle FROM social_accounts WHERE id = ? LIMIT 1", (account_id,)).fetchone()
            if row:
                plat = row["platform"]
                handle = row["handle"]
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            if soft_cooldown_hours:
                cu = (now + timedelta(hours=soft_cooldown_hours)).isoformat()
                conn.execute(
                    """
                    UPDATE social_accounts
                    SET status = 'cooldown_paused', cooldown_until = ?, cooldown_reason = ?,
                        last_error_at = ?, last_error_message = ?
                    WHERE id = ?
                    """,
                    (cu, reason[:200], now.isoformat(), reason[:220], account_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE social_accounts
                    SET status = 'needs_attention', cooldown_reason = ?,
                        last_error_at = ?, last_error_message = ?
                    WHERE id = ?
                    """,
                    (reason[:200], now.isoformat(), reason[:220], account_id),
                )
            conn.commit()
        finally:
            conn.close()

        promoted = self.promote_backup_social_account(plat, reason=reason) if plat else None
        try:
            import asyncio
            from core.notifier import notifier
            msg = (
                f"⚠️ <b>[Social Account Paused: {plat} @{handle}]</b>\n"
                f"Reason: {reason}\n"
                f"Queued messages moved to Assisted /social cockpit. "
                + (f"Backup @{promoted['handle']} promoted." if promoted else "Open Login Browser on /social when ready.")
            )
            loop = asyncio.get_running_loop()
            loop.create_task(notifier.send_telegram_alert(msg))
        except Exception:
            pass
        return {"paused": True, "platform": plat, "handle": handle, "promoted_backup": promoted}

    def get_pool_summary(self) -> Dict[str, Any]:
        conn = get_connection()
        try:
            rows = conn.execute("SELECT * FROM social_accounts ORDER BY platform ASC, id ASC").fetchall()
        finally:
            conn.close()

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        accounts_out: List[Dict[str, Any]] = []
        by_platform: Dict[str, Dict[str, int]] = {}
        total_dm_cap = 0
        total_dm_sent = 0
        active_count = 0
        backup_count = 0
        attention_count = 0

        for r in rows:
            acc = dict(r)
            plat = acc["platform"]
            eff_dm = self.calculate_effective_dm_limit(acc)
            eff_eng = self.calculate_effective_engage_limit(acc)
            counts = self.get_sent_counts_today(acc["id"])
            chk = self.is_account_ready_now(acc, action_category="dm", now_utc=now)
            st = acc.get("status", "active")
            if st == "active" and not int(acc.get("is_backup") or 0):
                active_count += 1
                total_dm_cap += eff_dm
            if st == "backup" or int(acc.get("is_backup") or 0):
                backup_count += 1
            if st in ("needs_attention", "cooldown_paused"):
                attention_count += 1
            total_dm_sent += counts["dm_today"]

            by_platform.setdefault(plat, {"accounts": 0, "dm_cap": 0, "dm_sent": 0, "engage_sent": 0})
            by_platform[plat]["accounts"] += 1
            by_platform[plat]["dm_cap"] += eff_dm
            by_platform[plat]["dm_sent"] += counts["dm_today"]
            by_platform[plat]["engage_sent"] += counts["engage_today"]

            accounts_out.append({
                **acc,
                "effective_dm_limit": eff_dm,
                "effective_engage_limit": eff_eng,
                "dm_sent_today": counts["dm_today"],
                "engage_sent_today": counts["engage_today"],
                "actions_last_hour": counts["actions_last_hour"],
                "ready_state": chk.get("reason") if not chk.get("ready") else "ready",
                "wait_seconds": chk.get("wait_seconds", 0),
                "active_days": self.get_active_days(acc),
            })

        return {
            "total_accounts": len(rows),
            "active_accounts": active_count,
            "backup_accounts": backup_count,
            "attention_accounts": attention_count,
            "total_dm_capacity_today": total_dm_cap,
            "total_dm_sent_today": total_dm_sent,
            "remaining_dm_capacity": max(0, total_dm_cap - total_dm_sent),
            "by_platform": by_platform,
            "accounts": accounts_out,
        }


social_pool = SocialAccountPool()
