import asyncio
import hashlib
import time as _time
import httpx
from typing import Dict, Any, Optional, List
from config import settings
from database import get_connection

_DISPATCHED_DEDUP_KEYS: set = set()
_RECENT_TG_HASHES: Dict[str, float] = {}

class RemoteNotifier:
    """
    Multi-Channel Instant Alert Engine ($0 Budget):
    Alerts you instantly wherever you are (even when away from terminal/laptop):
    1. Direct Personal Email Alert (Pushes to your phone's Gmail/Apple Mail app)
    2. Telegram Bot (Instant push notification to phone lockscreen)
    3. ntfy.sh (100% free open-source push notification, zero signup)
    4. Discord Webhook (Push to your private #deals Discord channel)
    5. High-visibility Terminal Banner
    """

    def clear_dedup_prefix(self, prefix: str) -> None:
        """Clears cached & persisted alert dedup keys matching `prefix` when a fresh conversation turn starts."""
        pref = (prefix or "").strip()
        if not pref:
            return
        for k in [key for key in list(_DISPATCHED_DEDUP_KEYS) if str(key).startswith(pref)]:
            _DISPATCHED_DEDUP_KEYS.discard(k)
        try:
            conn = get_connection()
            try:
                conn.execute("DELETE FROM system_notifications WHERE dedup_key LIKE ?", (f"{pref}%",))
                conn.commit()
            finally:
                conn.close()
        except Exception:
            pass

    async def send_personal_email_alert(self, subject: str, body: str) -> bool:
        """Sends an urgent email directly to your personal phone email address."""
        if not settings.ALERT_EMAIL:
            return False

        try:
            from core.safe_mailer import safe_mailer
            res = await safe_mailer.send_plain_email(
                to_email=settings.ALERT_EMAIL,
                subject=f"🔥 [GTM ALERT] {subject}",
                body=body,
                is_reply=True,
            )
            return res.get("success", False)
        except Exception as e:
            print(f"[Notifier] Email alert error: {e}")
            return False

    async def send_telegram_alert(
        self,
        text: str,
        dedup_key: Optional[str] = None,
        dedup_hours: float = 4.0,
    ) -> bool:
        """Sends an instant push notification to your Telegram on phone/desktop."""
        import re as _re
        if not settings.TELEGRAM_BOT_TOKEN or not settings.TELEGRAM_CHAT_ID:
            return False

        url = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage"
        safe_text = (text or "").strip()
        if not safe_text:
            return False
        if len(safe_text) > 4000:
            safe_text = safe_text[:3980] + "\n...[truncated]"

        # Suppress duplicate Telegram messages within dedup_hours (default 4h, 12h for auth_required alerts)
        ttl_secs = max(0.0, float(4.0 if dedup_hours is None else dedup_hours)) * 3600.0
        clean_dkey = (dedup_key or "").strip()
        msg_hash = (
            f"tgkey:{clean_dkey}"
            if clean_dkey
            else hashlib.sha256(_re.sub(r"\s+", " ", safe_text).encode("utf-8", errors="ignore")).hexdigest()
        )
        now_mono = _time.monotonic()
        last_mono = _RECENT_TG_HASHES.get(msg_hash)
        if last_mono is not None and ttl_secs > 0 and (now_mono - last_mono) < ttl_secs:
            return False
        purge_after = max(ttl_secs, 86400.0)
        for k in [hk for hk, ts in _RECENT_TG_HASHES.items() if (now_mono - ts) > purge_after]:
            _RECENT_TG_HASHES.pop(k, None)

        payload = {
            "chat_id": settings.TELEGRAM_CHAT_ID,
            "text": safe_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        last_err: Optional[Exception] = None
        for attempt in range(1, 4):
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    resp = await client.post(url, json=payload)
                    if resp.status_code == 200:
                        _RECENT_TG_HASHES[msg_hash] = now_mono
                        return True
                    print(f"[Notifier] Telegram HTML alert HTTP {resp.status_code}: {resp.text[:200]}")
                    # Fallback cleanly to plain text so malformed tags never silently drop alerts
                    if resp.status_code == 400:
                        plain_text = _re.sub(r"<[^>]+>", "", safe_text)[:4000]
                        fallback_resp = await client.post(
                            url,
                            json={
                                "chat_id": settings.TELEGRAM_CHAT_ID,
                                "text": plain_text,
                                "disable_web_page_preview": True,
                            },
                        )
                        if fallback_resp.status_code == 200:
                            _RECENT_TG_HASHES[msg_hash] = now_mono
                            return True
                        print(f"[Notifier] Telegram plain fallback HTTP {fallback_resp.status_code}: {fallback_resp.text[:200]}")
                        return False
                    if resp.status_code >= 500 or resp.status_code == 429:
                        if attempt < 3:
                            await asyncio.sleep(2.5 * attempt)
                            continue
                    return False
            except Exception as e:
                last_err = e
                err_low = str(e).lower()
                is_transient = isinstance(e, (httpx.RequestError, OSError)) or any(
                    tok in err_low for tok in ("getaddrinfo", "11001", "timed out", "timeout", "connect", "eof", "reset")
                )
                if is_transient and attempt < 3:
                    await asyncio.sleep(2.5 * attempt)
                    continue
                print(f"[Notifier] Telegram alert error: {e}")
                return False
        if last_err:
            print(f"[Notifier] Telegram alert error: {last_err}")
        return False

    async def send_daily_digest(self, summary: dict) -> bool:
        """Pushes the 6-hour autonomous GTM work & email progress report to Telegram."""
        import html as _html

        window_h = int(summary.get("window_hours", 6) or 6)
        sent_win = int(summary.get("emails_sent_window", 0) or 0)
        new_win = int(summary.get("new_leads_sent_window", 0) or 0)
        fu_win = int(summary.get("followups_sent_window", 0) or 0)
        replies_win = int(summary.get("replies_sent_window", 0) or 0)
        warmups_win = int(summary.get("warmups_window", 0) or 0)
        leads_win = int(summary.get("leads_added_window", 0) or 0)
        bounces_win = int(summary.get("bounces_window", 0) or 0)
        rerouted_win = int(summary.get("rerouted_window", 0) or 0)
        rescued_win = int(summary.get("rescued_window", 0) or 0)
        inbox_rows = summary.get("per_inbox_summary") or []

        sent_today = int(summary.get("sent_today", 0) or 0)
        new_today = int(summary.get("new_leads_sent_today", 0) or 0)
        fu_today = int(summary.get("followups_sent_today", 0) or 0)
        total_cap = int(summary.get("total_capacity_today", 0) or 0)
        followups_sent = int(summary.get("followups_sent", 0) or 0)
        total_contacted = int(summary.get("total_contacted", 0) or 0)
        replied = int(summary.get("total_replied", 0) or 0)
        meetings = int(summary.get("meeting_booked", 0) or 0)
        won_deals = int(summary.get("won_deals", 0) or 0)
        active_handoffs = int(summary.get("active_handoffs", 0) or 0)
        rep_pct = round((replied / total_contacted) * 100.0, 2) if total_contacted else 0.0
        warmups_today = int(summary.get("warmups_today", 0) or 0)
        discovered_ready = int(summary.get("discovered_ready", 0) or 0)
        active_accounts = int(summary.get("active_accounts", 0) or 0)
        auth_retrying = int(summary.get("auth_retrying_inboxes", 0) or 0)
        degraded = summary.get("degraded_accounts") or []

        lines = [
            f"<b>⏱️ GTM Agent — {window_h}-Hour Check-In</b>",
            "",
            f"<b>Work Done (Last {window_h} Hours):</b>",
            f"• <b>Cold Emails Sent ({window_h}h):</b> {sent_win} ({new_win} new + {fu_win} follow-ups)",
            f"• <b>Autonomous Replies Sent:</b> {replies_win}",
            f"• <b>New Leads Added:</b> +{leads_win}",
            f"• <b>P2P Warmup Emails:</b> {warmups_win}",
            f"• <b>Bounces Caught:</b> {bounces_win}",
        ]
        if rerouted_win or rescued_win:
            lines.append(
                f"• <b>Delivery Recovery ({window_h}h):</b> {rerouted_win} re-routed | {rescued_win} alt emails rescued"
            )
        lines.extend([
            "",
            "<b>Today's Pipeline &amp; Verified Totals:</b>",
            f"• <b>Cold Sent Today (PT):</b> {sent_today}" + (f" / {total_cap} cap" if total_cap else "") + f" ({new_today} new + {fu_today} follow-ups)",
            f"• <b>Lifetime Cold Follow-Ups Sent:</b> {followups_sent}",
            f"• <b>Total Contacted Leads:</b> {total_contacted}",
            f"• <b>Ready Lead Buffer:</b> {discovered_ready}",
            f"• <b>Engaged Replies:</b> {replied} ({rep_pct}%) | <b>Human Conversations:</b> {active_handoffs} | <b>Calendly Booked:</b> {meetings} | <b>Won:</b> {won_deals}",
            f"• <b>Warmups Today:</b> {warmups_today} | <b>Active Inboxes:</b> {active_accounts}" + (f" | <b>Paused (Auth Needed):</b> {auth_retrying}" if auth_retrying else ""),
        ])

        hot_leads = summary.get("hot_pipeline_leads") or []
        if hot_leads:
            lines.append("")
            lines.append("<b>💬 Active Warm &amp; Human Conversations:</b>")
            for hl in hot_leads[:6]:
                co = _html.escape(str(hl.get("company_name") or "Lead"))
                st_raw = str(hl.get("status") or "")
                st_lbl = _html.escape("calendly_booked" if hl.get("calendly_confirmed") else st_raw)
                loc = _html.escape(str(hl.get("location") or ""))
                em = _html.escape(str(hl.get("reply_sender_email") or hl.get("email") or ""))
                web = _html.escape(str(hl.get("website") or ""))
                inb = _html.escape(str(hl.get("assigned_inbox") or ""))
                raw_ph = str(hl.get("phone") or "").strip()
                digits_only = "".join(ch for ch in raw_ph if ch.isdigit())
                # Filter out legacy scraped Unix timestamps (e.g. 1795898435)
                valid_ph = raw_ph if (raw_ph and not digits_only.startswith(("16", "17", "18")) and any(sep in raw_ph for sep in ("-", "(", "+", " "))) else ""
                snip_raw = self._clean_reply_preview(str(hl.get("latest_reply") or ""), limit=125)
                detail_bits = [f"<code>{em}</code>"]
                if valid_ph:
                    detail_bits.append(_html.escape(valid_ph))
                if web:
                    detail_bits.append(web)
                if inb:
                    detail_bits.append(f"via {inb}")
                lines.append(f"  • <b>{co}</b> [{st_lbl}]" + (f" ({loc})" if loc else "") + ": " + " | ".join(detail_bits))
                if snip_raw:
                    lines.append(f"    <i>\"{_html.escape(snip_raw)}\"</i>")

        if inbox_rows:
            cnt_active = sum(1 for r in inbox_rows if r.get("status") == "active")
            cnt_warm = sum(1 for r in inbox_rows if r.get("status") == "warmup_only")
            cnt_auth = sum(1 for r in inbox_rows if r.get("status") == "auth_required")
            lines.append("")
            lines.append(
                f"<b>Inbox Fleet:</b> {cnt_active} active | {cnt_warm} warmup rest | {cnt_auth} auth needed"
            )

        auto_rehab = summary.get("auto_rehab_accounts") or []
        if auto_rehab:
            lines.append("")
            lines.append("<b>🌱 Autonomous Self-Healing Active (0 action needed):</b>")
            for acc in auto_rehab[:5]:
                email = _html.escape(str(acc.get("email", "")))
                cu = acc.get("cooldown_until")
                if cu:
                    time_str = str(cu)[11:16] + " UTC"
                    lines.append(f"  • {email}: Domain resting in warmup (auto-resumes at {time_str})")
                else:
                    lines.append(f"  • {email}: Domain resting in peer warmup (auto-graduates)")

        auth_accounts = summary.get("auth_required_accounts") or []
        if degraded or auth_accounts:
            lines.append("")
            lines.append("<b>⚠️ Inbox Attention Needed:</b>")
            for acc in degraded[:5]:
                email = _html.escape(str(acc.get("email", "")))
                err = _html.escape(str(acc.get("last_error_message") or "check credentials")[:120])
                lines.append(f"  - {email}: {err}")
            for acc in auth_accounts[:6]:
                email = _html.escape(str(acc.get("email", "")))
                err = _html.escape(str(acc.get("last_error_message") or "re-auth required")[:90])
                lines.append(f"  - {email} [auth]: {err}")
        else:
            lines.append("")
            lines.append("✅ Agent alive 24/7 — inbox reply listener active every 2.5 min.")

        return await self.send_telegram_alert("\n".join(lines))

    @staticmethod
    def _clean_reply_preview(raw_reply: str, limit: int = 125) -> str:
        """Extracts meaningful body lines rather than stopping on 'Hi Ansh,' greetings or quoted email headers."""
        import re as _re
        if not raw_reply:
            return ""
        meaningful: List[str] = []
        for ln in str(raw_reply).splitlines():
            s = ln.strip()
            if not s or s.startswith(">"):
                continue
            if _re.match(r"^on\s+.+\s+wrote\s*:$", s, _re.IGNORECASE) or s.lower().startswith("from:"):
                break
            if _re.match(r"^(hi|hey|hello|dear)\b[^.?!]{0,30},?\s*$", s, _re.IGNORECASE):
                continue
            meaningful.append(s)
        joined = _re.sub(r"\s+", " ", " ".join(meaningful)).strip()
        if not joined:
            joined = _re.sub(r"\s+", " ", str(raw_reply)).strip()
        return joined[:limit] + ("..." if len(joined) > limit else "")

    def build_warmup_report_summary(self, window_hours: int = 24) -> dict:
        """
        Collects 24h warmup volume and exact sending days remaining for accounts still warming.
        Excludes already-aged (warmup_mode=0), already-warmed (days_left == 0), and
        non-warming (auth_required/paused/disabled) accounts so warmed inboxes are never
        mentioned again in Telegram warmup reports.
        """
        from database import get_connection, get_system_state, set_system_state
        from core.account_pool import account_pool

        announced_raw = get_system_state("warmup_graduated_account_ids", "") or ""
        already_announced = {int(x) for x in announced_raw.split(",") if x.strip().isdigit()}

        win_modifier = f"-{int(window_hours)} hours"
        conn = get_connection()
        try:
            cur = conn.cursor()
            rows = cur.execute("SELECT * FROM email_accounts ORDER BY id ASC").fetchall()
            inboxes = []
            newly_graduated_ids = []
            warmup_24h_total = 0
            warmup_lifetime_total = 0

            for r in rows:
                acc = dict(r)
                acc_id = acc["id"]
                status = str(acc.get("status") or "active").lower()
                if status not in ("active", "warmup_only"):
                    continue

                mode = acc.get("is_warmup_enabled", 1)
                if mode is None:
                    mode = 1
                # Already-aged accounts never appear in warmup reports
                if mode == 0:
                    continue

                days_active = account_pool.get_account_active_days(acc_id)
                if mode == 2:
                    # FAST_AGED_SCHEDULE unlocks 30/day after active day 14 (on Day 15)
                    days_left = max(0, 15 - days_active)
                    ramp_label = f"Aged Ramp Day {days_active}/14"
                else:
                    # SCHEDULE unlocks 30/day after active day 28 (on Day 29)
                    days_left = max(0, 29 - days_active)
                    ramp_label = f"New Warmup Day {days_active}/28"

                if days_left == 0:
                    # Once warmed, silently track completion and never mention in Telegram
                    if acc_id not in already_announced:
                        already_announced.add(acc_id)
                        set_system_state(
                            "warmup_graduated_account_ids",
                            ",".join(str(x) for x in sorted(already_announced)),
                        )
                    continue

                target_daily = int(acc.get("daily_limit") or 30)
                eff_limit = account_pool.calculate_effective_limit(acc) if status == "active" else 0

                w24 = cur.execute(
                    """
                    SELECT COUNT(*) as cnt FROM outreach
                    WHERE account_id = ? AND status = 'sent'
                      AND COALESCE(is_warmup, 0) = 1
                      AND sent_at >= datetime('now', ?)
                    """,
                    (acc_id, win_modifier),
                ).fetchone()["cnt"]
                wtot = cur.execute(
                    """
                    SELECT COUNT(*) as cnt FROM outreach
                    WHERE account_id = ? AND status = 'sent'
                      AND COALESCE(is_warmup, 0) = 1
                    """,
                    (acc_id,),
                ).fetchone()["cnt"]

                warmup_24h_total += int(w24 or 0)
                warmup_lifetime_total += int(wtot or 0)

                inboxes.append({
                    "id": acc_id,
                    "email": acc.get("email", ""),
                    "status": status,
                    "warmup_mode": mode,
                    "ramp_label": ramp_label,
                    "days_active": days_active,
                    "days_left_to_30": days_left,
                    "graduated_today": False,
                    "current_limit": eff_limit,
                    "target_limit": target_daily,
                    "warmup_24h": int(w24 or 0),
                    "warmup_total": int(wtot or 0),
                })

            return {
                "window_hours": window_hours,
                "warmup_24h_total": warmup_24h_total,
                "warmup_lifetime_total": warmup_lifetime_total,
                "inboxes": inboxes,
                "newly_graduated_ids": newly_graduated_ids,
            }
        finally:
            conn.close()

    async def send_warmup_daily_report(self, summary: dict) -> bool:
        """Pushes the 24h Warmup Progress report ONLY while accounts are still warming."""
        import html as _html

        win_h = int(summary.get("window_hours", 24) or 24)
        w24_total = int(summary.get("warmup_24h_total", 0) or 0)
        wlife_total = int(summary.get("warmup_lifetime_total", 0) or 0)
        inboxes = [
            box for box in (summary.get("inboxes") or [])
            if int(box.get("days_left_to_30", 0) or 0) > 0
            and not box.get("graduated_today")
            and str(box.get("status", "active")).lower() in ("active", "warmup_only")
        ]
        if not inboxes:
            return False

        lines = [
            f"<b>🔥 GTM Daily Warmup Report ({win_h}h)</b>",
            "",
            f"• <b>Warmup Emails Exchanged (Last {win_h}h):</b> {w24_total}",
            f"• <b>Warming Inboxes Lifetime Warmups:</b> {wlife_total}",
            "",
            "<b>Warming Inboxes (Target: 30/day):</b>",
        ]
        for box in inboxes:
            em = _html.escape(str(box.get("email", "")))
            st = str(box.get("status", "active")).lower()
            ramp = _html.escape(str(box.get("ramp_label", "")))
            w24 = int(box.get("warmup_24h", 0) or 0)
            wtot = int(box.get("warmup_total", 0) or 0)
            cur_lim = int(box.get("current_limit", 0) or 0)
            tgt = int(box.get("target_limit", 30) or 30)
            d_left = int(box.get("days_left_to_30", 0) or 0)

            if st != "active":
                readiness = "🌱 Auto-Rehabilitating (resumes autonomously)"
            else:
                readiness = f"⏳ {d_left} sending days left → {tgt}/day (now {cur_lim}/day)"

            lines.append(
                f"• <code>{em}</code> ({ramp})\n"
                f"   Warmups: {w24} in {win_h}h / {wtot} total | {readiness}"
            )

        lines.extend(["", "✅ Agent alive 24/7 — autonomous warmup & outreach running."])
        return await self.send_telegram_alert("\n".join(lines))

    def build_daily_digest_summary(self, window_hours: int = 6) -> dict:
        """Collects last-N-hours work + daily outreach, reply, pipeline, and inbox health telemetry."""
        from database import get_connection
        from core.account_pool import account_pool, get_pacific_day_start_utc_str

        pt_start_utc = get_pacific_day_start_utc_str()
        win_modifier = f"-{int(window_hours)} hours"
        conn = get_connection()
        try:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT
                    SUM(CASE WHEN sequence_step = 1 THEN 1 ELSE 0 END) as new_cnt,
                    SUM(CASE WHEN sequence_step BETWEEN 2 AND 5 THEN 1 ELSE 0 END) as fu_cnt
                FROM outreach
                WHERE status = 'sent' AND COALESCE(is_warmup, 0) = 0
                  AND sequence_step BETWEEN 1 AND 5 AND sent_at >= datetime('now', ?)
                """,
                (win_modifier,),
            )
            win_row = cur.fetchone()
            new_leads_sent_window = int(win_row["new_cnt"] or 0)
            followups_sent_window = int(win_row["fu_cnt"] or 0)
            emails_sent_window = new_leads_sent_window + followups_sent_window

            cur.execute(
                """
                SELECT COUNT(*) as cnt FROM outreach
                WHERE status = 'replied' AND sequence_step = 99
                  AND sent_at >= datetime('now', ?)
                """,
                (win_modifier,),
            )
            replies_sent_window = cur.fetchone()["cnt"]

            cur.execute(
                """
                SELECT COUNT(*) as cnt FROM outreach
                WHERE status = 'sent' AND COALESCE(is_warmup, 0) = 1
                  AND sent_at >= datetime('now', ?)
                """,
                (win_modifier,),
            )
            warmups_window = cur.fetchone()["cnt"]

            cur.execute(
                "SELECT COUNT(*) as cnt FROM leads WHERE created_at >= datetime('now', ?)",
                (win_modifier,),
            )
            leads_added_window = cur.fetchone()["cnt"]

            cur.execute(
                """
                SELECT COUNT(*) as cnt FROM outreach
                WHERE status = 'bounced' AND COALESCE(sent_at, created_at) >= datetime('now', ?)
                """,
                (win_modifier,),
            )
            bounces_window = cur.fetchone()["cnt"]

            cur.execute(
                """
                SELECT
                    SUM(CASE WHEN status IN ('blocked', 'deferred') OR COALESCE(action_taken, '') IN ('REROUTE_AFTER_BLOCK', 'DEFERRED_RETRY') THEN 1 ELSE 0 END) as rerouted_cnt,
                    SUM(CASE WHEN COALESCE(action_taken, '') = 'RESCUED_ALT_EMAIL' THEN 1 ELSE 0 END) as rescued_cnt
                FROM outreach
                WHERE created_at >= datetime('now', ?)
                """,
                (win_modifier,),
            )
            rec_row = cur.fetchone()
            rerouted_window = int((rec_row["rerouted_cnt"] if rec_row else 0) or 0)
            rescued_window = int((rec_row["rescued_cnt"] if rec_row else 0) or 0)

            cur.execute(
                """
                SELECT
                    SUM(CASE WHEN sequence_step = 1 THEN 1 ELSE 0 END) as new_today,
                    SUM(CASE WHEN sequence_step BETWEEN 2 AND 5 THEN 1 ELSE 0 END) as fu_today
                FROM outreach
                WHERE status = 'sent' AND COALESCE(is_warmup, 0) = 0
                  AND sequence_step BETWEEN 1 AND 5 AND sent_at >= ?
                """,
                (pt_start_utc,),
            )
            tod_row = cur.fetchone()
            new_leads_sent_today = int(tod_row["new_today"] or 0)
            followups_sent_today = int(tod_row["fu_today"] or 0)
            sent_today = new_leads_sent_today + followups_sent_today

            cur.execute(
                """
                SELECT COUNT(*) as cnt FROM outreach
                WHERE status = 'sent' AND COALESCE(is_warmup, 0) = 0
                  AND sequence_step BETWEEN 2 AND 5
                """
            )
            followups_sent = cur.fetchone()["cnt"]

            cur.execute(
                """
                SELECT COUNT(*) as cnt FROM outreach
                WHERE status = 'sent' AND is_warmup = 1 AND sent_at >= ?
                """,
                (pt_start_utc,),
            )
            warmups_today = cur.fetchone()["cnt"]

            cur.execute(
                """
                SELECT COUNT(DISTINCT o.lead_id) as cnt FROM outreach o
                WHERE o.status IN ('sent', 'replied') AND COALESCE(o.is_warmup, 0) = 0
                  AND o.sequence_step BETWEEN 1 AND 5
                """
            )
            total_contacted = int((cur.fetchone()["cnt"] or 0))

            cur.execute(
                "SELECT COUNT(*) as cnt FROM leads WHERE status IN ('replied', 'meeting_booked', 'call_booked', 'hot_deal_in_progress', 'trial_active', 'won')"
            )
            total_replied = int((cur.fetchone()["cnt"] or 0))

            cur.execute(
                """
                SELECT COUNT(DISTINCT l.id) as cnt FROM leads l
                WHERE l.status IN ('meeting_booked', 'call_booked')
                  AND (
                      EXISTS (SELECT 1 FROM outreach o WHERE o.lead_id = l.id AND COALESCE(o.action_taken, '') = 'CALENDLY_BOOKED')
                      OR EXISTS (SELECT 1 FROM processed_inbox_messages pm WHERE pm.detected_intent = 'CALENDLY_BOOKED' AND LOWER(TRIM(pm.sender_email)) = LOWER(TRIM(l.email)))
                  )
                """
            )
            meeting_booked = int((cur.fetchone()["cnt"] or 0))

            cur.execute("SELECT COUNT(*) as cnt FROM leads WHERE COALESCE(human_handoff, 0) = 1 AND status NOT IN ('won', 'unsubscribed', 'bounced', 'not_interested')")
            active_handoffs = int((cur.fetchone()["cnt"] or 0))

            cur.execute("SELECT COUNT(*) as cnt FROM leads WHERE status = 'won'")
            won_deals = int((cur.fetchone()["cnt"] or 0))

            cur.execute(
                """
                SELECT COUNT(DISTINCT l.id) as cnt FROM leads l
                JOIN campaigns c ON l.campaign_id = c.id
                JOIN outreach o ON l.id = o.lead_id
                WHERE l.status IN ('discovered', 'ready_for_outreach', 'audited')
                  AND o.sequence_step = 1 AND o.status = 'drafted'
                  AND c.status = 'active'
                  AND COALESCE(l.email, '') != ''
                """
            )
            discovered_ready = int((cur.fetchone()["cnt"] or 0))

            cur.execute("SELECT COUNT(*) as cnt FROM email_accounts WHERE status = 'active'")
            active_accounts = cur.fetchone()["cnt"]

            cur.execute(
                """
                SELECT ea.id, ea.email, ea.status,
                       (SELECT COUNT(*) FROM outreach o
                        WHERE o.account_id = ea.id AND o.status = 'sent'
                          AND COALESCE(o.is_warmup, 0) = 0 AND o.sequence_step BETWEEN 1 AND 5
                          AND o.sent_at >= datetime('now', ?)) as sent_window,
                       (SELECT COUNT(*) FROM outreach o
                        WHERE o.account_id = ea.id AND o.status = 'sent'
                          AND COALESCE(o.is_warmup, 0) = 0 AND o.sequence_step BETWEEN 1 AND 5
                          AND o.sent_at >= ?) as sent_today
                FROM email_accounts ea
                ORDER BY ea.id ASC
                """,
                (win_modifier, pt_start_utc),
            )
            per_inbox_summary = [dict(r) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT email, COALESCE(last_error_message, '') as last_error_message, cooldown_until
                FROM email_accounts
                WHERE (
                    status = 'warmup_only'
                    OR (cooldown_until IS NOT NULL AND cooldown_until > CURRENT_TIMESTAMP)
                    OR last_error_message LIKE 'Auto-rehabilitating%'
                    OR last_error_message LIKE 'Rehabilitating%'
                )
                  AND status != 'auth_required'
                ORDER BY id ASC
                """
            )
            auto_rehab_accounts = [dict(r) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT email, COALESCE(last_error_message, '') as last_error_message
                FROM email_accounts
                WHERE status = 'paused'
                   OR (
                       health_status = 'degraded'
                       AND status != 'auth_required'
                       AND status != 'warmup_only'
                       AND (cooldown_until IS NULL OR cooldown_until <= CURRENT_TIMESTAMP)
                       AND last_error_message NOT LIKE 'Auto-rehabilitating%'
                       AND last_error_message NOT LIKE 'Rehabilitating%'
                   )
                ORDER BY id ASC
                """
            )
            degraded_accounts = [dict(r) for r in cur.fetchall()]

            cur.execute("SELECT email, COALESCE(last_error_message, '') as last_error_message FROM email_accounts WHERE status = 'auth_required' ORDER BY id ASC")
            auth_required_accounts = [dict(r) for r in cur.fetchall()]
            auth_retrying_inboxes = len(auth_required_accounts)

            cur.execute(
                """
                SELECT l.id, l.company_name, l.email, l.phone, l.website, l.location, l.status,
                       l.decision_maker, COALESCE(l.human_handoff, 0) as human_handoff, ea.email AS assigned_inbox,
                       (
                           SELECT CASE WHEN COUNT(*) > 0 THEN 1 ELSE 0 END
                           FROM outreach oc WHERE oc.lead_id = l.id AND COALESCE(oc.action_taken, '') = 'CALENDLY_BOOKED'
                       ) AS calendly_confirmed,
                       (
                           SELECT pm.sender_email FROM processed_inbox_messages pm
                           WHERE pm.account_id = l.assigned_account_id
                             AND COALESCE(pm.detected_intent, '') NOT IN ('HUMAN_GMAIL_SENT', 'WARMUP_PEER', 'BOUNCE', 'DEFERRED')
                             AND LOWER(TRIM(pm.sender_email)) != LOWER(TRIM(COALESCE(ea.email, '')))
                             AND EXISTS (
                                 SELECT 1 FROM outreach o3 WHERE o3.lead_id = l.id
                                   AND LOWER(TRIM(REPLACE(REPLACE(COALESCE(o3.subject,''),'Re: ',''),'re: ',''))) =
                                       LOWER(TRIM(REPLACE(REPLACE(COALESCE(pm.subject,''),'Re: ',''),'re: ','')))
                             )
                           ORDER BY pm.id DESC LIMIT 1
                       ) AS reply_sender_email,
                       (
                           SELECT o.reply_snippet FROM outreach o
                           WHERE o.lead_id = l.id AND o.status = 'replied'
                           ORDER BY o.id DESC LIMIT 1
                       ) AS latest_reply,
                       (
                           SELECT o.sent_at FROM outreach o
                           WHERE o.lead_id = l.id AND o.status = 'replied'
                           ORDER BY o.id DESC LIMIT 1
                       ) AS replied_at
                FROM leads l
                LEFT JOIN email_accounts ea ON l.assigned_account_id = ea.id
                WHERE l.status IN ('meeting_booked', 'call_booked', 'hot_deal_in_progress', 'trial_active', 'won', 'replied')
                ORDER BY
                    CASE l.status
                        WHEN 'won' THEN 0
                        WHEN 'hot_deal_in_progress' THEN 1
                        WHEN 'trial_active' THEN 2
                        WHEN 'meeting_booked' THEN 3
                        WHEN 'call_booked' THEN 4
                        ELSE 5
                    END,
                    l.id DESC
                LIMIT 8
                """
            )
            hot_pipeline_leads = [dict(r) for r in cur.fetchall()]

            return {
                "window_hours": window_hours,
                "emails_sent_window": emails_sent_window,
                "new_leads_sent_window": new_leads_sent_window,
                "followups_sent_window": followups_sent_window,
                "replies_sent_window": replies_sent_window,
                "warmups_window": warmups_window,
                "leads_added_window": leads_added_window,
                "bounces_window": bounces_window,
                "rerouted_window": rerouted_window,
                "rescued_window": rescued_window,
                "per_inbox_summary": per_inbox_summary,
                "sent_today": sent_today,
                "new_leads_sent_today": new_leads_sent_today,
                "followups_sent_today": followups_sent_today,
                "followups_sent": followups_sent,
                "total_contacted": total_contacted,
                "warmups_today": warmups_today,
                "total_replied": total_replied,
                "meeting_booked": meeting_booked,
                "active_handoffs": active_handoffs,
                "won_deals": won_deals,
                "discovered_ready": discovered_ready,
                "active_accounts": active_accounts,
                "total_capacity_today": account_pool.get_pool_summary().get("total_capacity_today", 0),
                "auth_retrying_inboxes": auth_retrying_inboxes,
                "auth_required_accounts": auth_required_accounts,
                "auto_rehab_accounts": auto_rehab_accounts,
                "degraded_accounts": degraded_accounts,
                "hot_pipeline_leads": hot_pipeline_leads,
            }
        finally:
            conn.close()

    async def send_ntfy_alert(self, title: str, message: str) -> bool:
        """
        Sends an instant push notification to your phone via free ntfy.sh app.
        Zero signup required. Just subscribe to the topic on your phone!
        """
        if not settings.NTFY_TOPIC:
            return False

        url = f"https://ntfy.sh/{settings.NTFY_TOPIC}"
        headers = {
            "Title": title,
            "Priority": "urgent",
            "Tags": "fire,moneybag"
        }
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.post(url, content=message.encode("utf-8"), headers=headers)
                return resp.status_code == 200
        except Exception as e:
            print(f"[Notifier] ntfy.sh alert error: {e}")
            return False

    async def send_discord_alert(self, title: str, description: str, fields: list = None) -> bool:
        """Sends rich embed card to a private Discord channel webhook on your phone."""
        if not settings.DISCORD_WEBHOOK_URL:
            return False

        embed = {
            "title": f"🔥 {title}",
            "description": description,
            "color": 15158332, # Fire Red
            "fields": fields or []
        }
        payload = {"embeds": [embed]}
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.post(settings.DISCORD_WEBHOOK_URL, json=payload)
                return resp.status_code in (200, 204)
        except Exception as e:
            print(f"[Notifier] Discord alert error: {e}")
            return False

    async def dispatch_hot_lead_alert(
        self,
        company_name: str,
        prospect_email: str,
        intent: str,
        prospect_reply: str,
        recommended_reply: str,
        website: str = "",
        location: str = "",
        inbox_email: str = "",
        lead_source: str = "",
        conversation_summary: str = "",
        actions_taken: Optional[List[str]] = None,
        dedup_key: str = "",
        auto_replied: Optional[bool] = None,
        auto_reply_error: str = "",
        prospect_phone: str = "",
    ) -> Dict[str, bool]:
        """
        Master Alert Dispatcher:
        Fires strictly ONCE per unique incoming prospect reply with inbox attribution,
        lead source, autonomous reply confirmation, and full conversation summary when meeting/deal ready.
        """
        effective_dedup = (dedup_key or "").strip() or hashlib.sha256(
            f"{(prospect_email or '').strip().lower()}|{(intent or '').strip()}|{(prospect_reply or '').strip()[:300]}".encode("utf-8", errors="ignore")
        ).hexdigest()

        if effective_dedup in _DISPATCHED_DEDUP_KEYS:
            return {"deduplicated": True, "email_alert": False, "telegram_alert": False, "ntfy_alert": False, "discord_alert": False}

        # Persistent dedup check across daemon restarts
        try:
            conn_d = get_connection()
            cur_d = conn_d.cursor()
            cur_d.execute("""
            CREATE TABLE IF NOT EXISTS system_notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                channel TEXT NOT NULL,
                status TEXT DEFAULT 'unread',
                dedup_key TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """)
            cols = [r[1] for r in cur_d.execute("PRAGMA table_info(system_notifications)").fetchall()]
            if "dedup_key" not in cols:
                cur_d.execute("ALTER TABLE system_notifications ADD COLUMN dedup_key TEXT")
            existing = cur_d.execute(
                "SELECT id FROM system_notifications WHERE dedup_key = ? LIMIT 1",
                (effective_dedup,),
            ).fetchone()
            conn_d.commit()
            conn_d.close()
            if existing:
                _DISPATCHED_DEDUP_KEYS.add(effective_dedup)
                return {"deduplicated": True, "email_alert": False, "telegram_alert": False, "ntfy_alert": False, "discord_alert": False}
        except Exception as e:
            print(f"[Notifier] Dedup check notice: {e}")

        _DISPATCHED_DEDUP_KEYS.add(effective_dedup)
        if intent == "NEEDS_HUMAN_REVIEW":
            title = f"Needs Human Review: {company_name}"
        elif intent in ("MEETING_READY", "ASYNC_DEAL_READY"):
            title = f"Hot Lead Ready: {company_name} ({intent})"
        else:
            title = f"Prospect Reply: {company_name} ({intent})"

        if auto_replied is True:
            reply_label_plain = "✉️ Human Reply Sent"
            reply_label_html = "✉️ <b>Reply Sent:</b>"
        elif auto_replied is False and auto_reply_error:
            reply_label_plain = f"⚠️ Auto-Reply Failed ({auto_reply_error[:120]})"
            reply_label_html = "⚠️ <b>Auto-Reply Failed:</b>"
        elif intent == "NEEDS_HUMAN_REVIEW" or (auto_replied is False and not (recommended_reply or "").strip()):
            reply_label_plain = "🙋 Held for your personal reply (nothing auto-sent)"
            reply_label_html = "🙋 <b>Held For Your Personal Reply:</b>"
        elif auto_replied is False:
            reply_label_plain = "📝 Reply Draft (Handled)"
            reply_label_html = "📝 <b>Reply Draft (Handled):</b>"
        else:
            reply_label_plain = "✉️ Reply Draft"
            reply_label_html = "✉️ <b>Reply Draft:</b>"

        # 1. Terminal High-Visibility Banner
        print("\n" + "🔥" * 32)
        print(f"🔥 [HOT OPPORTUNITY ALERT] {company_name} ({prospect_email}) via {inbox_email or 'unknown inbox'} ({intent})")
        print(f"🔥 Prospect said: \"{prospect_reply}\"")
        print(f"🔥 {reply_label_plain}:\n{recommended_reply}")
        print("🔥" * 32 + "\n")

        # 2. Record in SQLite Notifications (with dedup_key)
        try:
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO system_notifications (title, message, channel, dedup_key)
            VALUES (?, ?, ?, ?)
            """, (title, f"Inbox: {inbox_email}\nSource: {lead_source}\nProspect: {prospect_reply}\n\n{reply_label_plain}: {recommended_reply}", "hot_lead", effective_dedup))
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"[Notifier] DB record error: {e}")

        import html as _html
        if auto_replied is False and auto_reply_error:
            reply_label_html = f"⚠️ <b>Auto-Reply Failed</b> (<code>{_html.escape(str(auto_reply_error)[:120])}</code>):"

        # Formatted messages for mobile push (HTML-escaped to prevent 400 drops on '&', '<', '>')
        safe_intent = _html.escape(str(intent or ""))
        safe_company = _html.escape(str(company_name or ""))
        safe_email = _html.escape(str(prospect_email or ""))
        safe_website = _html.escape(str(website or "N/A"))
        safe_inbox = _html.escape(str(inbox_email or "Check assigned Gmail inbox"))
        safe_source = _html.escape(str(lead_source or ""))
        clean_actions = [a for a in (actions_taken or []) if a and a != "NONE"]
        safe_actions = _html.escape(", ".join(clean_actions))
        safe_reply = _html.escape(str(prospect_reply or "")[:1100])
        safe_rec = _html.escape(str(recommended_reply or "")[:1100])
        safe_summary = _html.escape(str(conversation_summary or "")[:1200])

        if intent == "MEETING_READY":
            header = f"📅 <b>MEETING READY — {safe_company}</b>"
        elif intent == "ASYNC_DEAL_READY":
            header = f"💰 <b>DEAL READY — {safe_company}</b>"
        elif intent == "NEEDS_HUMAN_REVIEW":
            header = f"⚠️ <b>NEEDS YOUR HUMAN REPLY — {safe_company}</b>"
        else:
            header = f"💬 <b>PROSPECT REPLY ({safe_intent}) — {safe_company}</b>"

        tg_parts = [
            header,
            "",
            f"📥 <b>Gmail Inbox:</b> <code>{safe_inbox}</code>",
            f"👤 <b>Prospect:</b> {safe_email}",
            f"🌐 <b>Website:</b> {safe_website}",
        ]
        if (prospect_phone or "").strip():
            safe_phone = _html.escape(str(prospect_phone).strip())
            tg_parts.append(f"📱 <b>Call/SMS Follow-Up:</b> <code>{safe_phone}</code>")
        if safe_source:
            tg_parts.append(f"🧭 <b>Source:</b> {safe_source}")
        if safe_actions:
            tg_parts.append(f"🛠️ <b>Actions / Attachments:</b> {safe_actions}")
        tg_parts.extend([
            "",
            f"<b>Prospect Said:</b>\n<i>\"{safe_reply[:700]}\"</i>",
            "",
            f"{reply_label_html}\n<code>{safe_rec[:700]}</code>",
        ])
        video_cue_block = ""
        if safe_summary:
            tg_parts.extend(["", f"🧾 <b>Thread:</b>\n{safe_summary[:600]}"])

        telegram_html = "\n".join(tg_parts)

        email_body = (
            f"HOT LEAD ALERT: {company_name} has replied!\n\n"
            f"Your Gmail Inbox: {inbox_email or 'Unknown'}\n"
            f"Intent: {intent}\n"
            f"Company: {company_name}\n"
            f"Email: {prospect_email}\n"
            f"Website: {website}\n"
            f"Source: {lead_source or 'N/A'}\n\n"
            f"--- PROSPECT'S MESSAGE ---\n"
            f"\"{prospect_reply}\"\n\n"
            f"--- {reply_label_plain.upper()} ---\n"
            f"{recommended_reply}\n"
            + video_cue_block
            + (f"\n--- FULL CONVERSATION SUMMARY ---\n{conversation_summary}\n" if conversation_summary else "")
            + f"\nSent/logged automatically in {inbox_email or 'Gmail'}."
        )

        discord_fields = [
            {"name": "Gmail Inbox", "value": inbox_email or "N/A", "inline": True},
            {"name": "Company", "value": company_name, "inline": True},
            {"name": "Intent", "value": intent, "inline": True},
            {"name": "Prospect Said", "value": f"\"{prospect_reply[:300]}\"", "inline": False},
            {"name": reply_label_plain, "value": (recommended_reply or "Manual review requested.")[:500], "inline": False}
        ]

        # Execute parallel dispatch across all active notification channels
        tasks = [
            self.send_personal_email_alert(title, email_body),
            self.send_telegram_alert(telegram_html),
            self.send_ntfy_alert(title, f"{company_name}: \"{prospect_reply[:100]}\"\n\nReply: {recommended_reply[:150]}"),
            self.send_discord_alert(title, f"**Prospect Said:** \"{prospect_reply[:200]}\"", discord_fields)
        ]

        results = await asyncio.gather(*tasks, return_exceptions=True)

        return {
            "email_alert": bool(results[0]) if not isinstance(results[0], Exception) else False,
            "telegram_alert": bool(results[1]) if not isinstance(results[1], Exception) else False,
            "ntfy_alert": bool(results[2]) if not isinstance(results[2], Exception) else False,
            "discord_alert": bool(results[3]) if not isinstance(results[3], Exception) else False
        }

    _last_startup_alert_at: float = 0.0

    async def send_startup_alert(self, trigger_source: str = "System Startup / Watchdog") -> bool:
        """Sends an autonomous Telegram notification on cold startup (suppressed on silent/frequent reloads)."""
        import os
        import sys
        import time
        import html as _html
        from zoneinfo import ZoneInfo
        from datetime import datetime
        from config import settings
        from database import get_connection, get_system_state, set_system_state
        from core.account_pool import account_pool

        if os.environ.get("GTM_SILENT_RESTART") == "1" or "unittest" in sys.modules or os.getenv("PYTEST_CURRENT_TEST"):
            return False

        # Persist 24h startup alert debounce so routine restarts/supervisors never spam Telegram
        now_ts = time.time()
        if (now_ts - self._last_startup_alert_at) < 45.0:
            return False
        try:
            prev_ts = float(get_system_state("last_startup_alert_at", "0") or 0)
            if (now_ts - prev_ts) < 86400.0:
                return False
        except Exception:
            pass
        self._last_startup_alert_at = now_ts
        set_system_state("last_startup_alert_at", str(now_ts))

        now_ist = datetime.now()
        et_tz = ZoneInfo("America/New_York")
        now_et = datetime.now(et_tz)

        ist_str = now_ist.strftime("%I:%M %p IST (%d %b)")
        et_str = now_et.strftime("%I:%M %p ET")

        # Business hours check (8:00 AM to 5:30 PM ET)
        et_hour = now_et.hour + (now_et.minute / 60.0)
        is_biz_hours = (8.0 <= et_hour <= 17.5) and (now_et.weekday() < 6 or settings.SEND_ON_SUNDAYS)

        if is_biz_hours:
            biz_status = f"🟢 <b>US Business Hours OPEN ({et_str}):</b> Dispatching cold leads with 4-min interleaved delays."
        else:
            biz_status = f"🌙 <b>Outside US Hours ({et_str}):</b> Holding cold sends to protect domain reputation. Auto-dispatch will begin at 8:00 AM ET (~6:30 PM IST)."

        conn = get_connection()
        c = conn.cursor()

        # Drafted uncontacted leads
        ready_leads = 0
        try:
            row_l = c.execute("""
                SELECT COUNT(DISTINCT l.id) as cnt
                FROM leads l
                JOIN outreach o ON l.id = o.lead_id
                WHERE l.status IN ('discovered', 'ready_for_outreach')
                  AND o.sequence_step = 1 AND o.status = 'drafted'
                  AND l.email != '' AND l.email IS NOT NULL
            """).fetchone()
            ready_leads = row_l["cnt"] if row_l else 0
        except Exception:
            pass

        # Inboxes
        accounts = []
        try:
            accounts = c.execute("SELECT id, email, status, is_warmup_enabled, daily_limit, health_status, last_error_at, last_error_message, cooldown_until, created_at FROM email_accounts ORDER BY id ASC").fetchall()
        except Exception:
            pass
        conn.close()

        inbox_lines = []
        active_count = 0
        cooldown_count = 0
        for acc in accounts:
            em = _html.escape(acc["email"])
            st = acc["status"]
            if st == "active":
                active_count += 1
                acc_dict = dict(acc)
                days = account_pool.get_account_active_days(acc["id"])
                eff = account_pool.calculate_effective_limit(acc_dict)
                mode = acc_dict.get("is_warmup_enabled", 1)
                if mode is None:
                    mode = 1
                still_warming = (
                    account_pool.is_in_soak_period(acc_dict, soak_hours=12.0)
                    or (mode == 2 and days <= 14)
                    or (mode == 1 and days <= 28)
                )
                if still_warming:
                    stage_lbl = account_pool.get_warmup_stage_label(acc_dict, days_active=days)
                    inbox_lines.append(f"  • <code>{em}</code>: <b>Active</b> ({stage_lbl} | {eff}/day limit)")
                else:
                    inbox_lines.append(f"  • <code>{em}</code>: <b>Active</b> ({eff}/day limit)")
            elif st == "warmup_only":
                cooldown_count += 1
                cu = acc["cooldown_until"]
                rec_note = f"resumes after {str(cu)[11:16]} UTC" if cu else "in warmup recovery"
                inbox_lines.append(f"  • <code>{em}</code>: <b>Warmup-Only</b> ({rec_note})")
            else:
                inbox_lines.append(f"  • <code>{em}</code>: <b>{st.capitalize()}</b>")

        lines = [
            "🚀 <b>GTM Autonomous Agent Started & Online</b>",
            "",
            f"• <b>Trigger:</b> {_html.escape(trigger_source)}",
            f"• <b>Current Time:</b> {ist_str} | {et_str}",
            f"• <b>Inboxes:</b> {active_count} active sending ({cooldown_count} in warmup cooldown)",
            f"• <b>Lead Buffer:</b> {ready_leads} verified prospects queued in CRM",
            "",
            "<b>Inboxes Status:</b>",
            *inbox_lines,
            "",
            "<b>Current Work & Immediate Schedule:</b>",
            f"• <b>Cold Outreach:</b> {biz_status}",
            "• <b>Reply Listener:</b> 🟢 Active 24/7 (polling every 2.5 min for replies, objections & bounces)",
            "• <b>Peer Warmup:</b> 🟢 Active (scheduled peer-to-peer exchanges across inboxes)",
            "• <b>Self-Healing Watchdog:</b> 🟢 Active (reboots automatically if laptop sleeps)",
            "",
            "✅ <i>Agent is working autonomously in background. No manual action needed.</i>"
        ]

        msg = "\n".join(lines)
        return await self.send_telegram_alert(msg)

    async def send_wake_alert(self, asleep_minutes: int = 0) -> bool:
        """Sends a wake alert only after >= 15m real sleep and at most once per 4 hours."""
        import os
        import sys
        import time
        from zoneinfo import ZoneInfo
        from datetime import datetime
        from database import get_connection, get_system_state, set_system_state
        from core.account_pool import account_pool

        if int(asleep_minutes or 0) < 15:
            return False
        now_ts = time.time()
        try:
            prev_wake = float(get_system_state("last_wake_alert_at", "0") or 0)
            if (now_ts - prev_wake) < 14400.0:
                return False
        except Exception:
            pass
        set_system_state("last_wake_alert_at", str(now_ts))

        now_ist = datetime.now()
        et_tz = ZoneInfo("America/New_York")
        now_et = datetime.now(et_tz)

        ist_str = now_ist.strftime("%I:%M %p IST")
        et_str = now_et.strftime("%I:%M %p ET")

        summary = account_pool.get_pool_summary()
        conn = get_connection()
        cur = conn.cursor()
        cur.execute("""
            SELECT COUNT(DISTINCT lead_id) as cnt FROM outreach
            WHERE status IN ('sent', 'replied') AND COALESCE(is_warmup, 0) = 0 AND sequence_step BETWEEN 1 AND 5
        """)
        total_contacted = cur.fetchone()["cnt"]
        cur.execute("SELECT COUNT(*) as cnt FROM leads WHERE status IN ('discovered', 'ready_for_outreach', 'audited')")
        ready_leads = cur.fetchone()["cnt"]
        conn.close()

        lines = [
            "⚡ <b>GTM Agent Resumed / Laptop Reopened</b>",
            "",
            f"• <b>Standby Duration:</b> ~{asleep_minutes} mins (resumed at {ist_str} | {et_str})",
            f"• <b>Process Status:</b> 🟢 Running (PID {os.getpid()})",
            f"• <b>Emails Sent Today:</b> {summary.get('total_sent_today', 0)} / {summary.get('total_capacity_today', 0)} daily limit",
            f"• <b>Total Contacted Leads:</b> {total_contacted}",
            f"• <b>Lead Buffer:</b> {ready_leads} drafted prospects ready",
            f"• <b>Active Inboxes:</b> {summary.get('total_accounts', 0)} connected",
            "",
            "✅ <i>Background outreach, reply listener & peer warmup immediately resumed.</i>"
        ]
        return await self.send_telegram_alert("\n".join(lines))


notifier = RemoteNotifier()

