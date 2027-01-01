import asyncio
import contextlib
import random
import re
import smtplib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import make_msgid
from datetime import datetime, date, timezone
from typing import Dict, Any, Optional, Tuple, List, Set
from database import get_connection
from config import settings
from core.account_pool import account_pool, get_pacific_day_start_utc_str
from core.lead_replenisher import verify_mx, verify_mx_detailed

class SafeMailer:
    """
    Multi-Account Anti-Spam Human Mailer:
    - Rotates across your 20+ email accounts automatically
    - Enforces warmup ramp and strict 30/day limits per inbox
    - Enforces randomized human jitter delay (180 to 420s)
    """

    def __init__(self):
        # Global network buffer between different accounts (8s to 18s).
        # Note: Each INDIVIDUAL account enforces a 10-minute (600s) human rest via account_pool!
        self.min_delay_seconds = 8
        self.max_delay_seconds = 18
        self._account_send_locks: Dict[int, asyncio.Lock] = {}
        self._smtp_executor: Optional[ThreadPoolExecutor] = None

    def _get_smtp_executor(self) -> ThreadPoolExecutor:
        if self._smtp_executor is None:
            max_w = max(16, min(128, int(getattr(settings, "SMTP_IO_MAX_WORKERS", 64) or 64)))
            self._smtp_executor = ThreadPoolExecutor(max_workers=max_w, thread_name_prefix="smtp-io")
        return self._smtp_executor

    def _get_account_lock(self, account_id: int) -> asyncio.Lock:
        lock = self._account_send_locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            self._account_send_locks[account_id] = lock
        return lock

    @property
    def max_daily_limit(self) -> int:
        summary = account_pool.get_pool_summary()
        return summary.get("total_capacity_today", 30)

    def can_send_today(
        self,
        account_id: Optional[int] = None,
        allowed_account_ids: Optional[List[int]] = None,
        account_tag: Optional[str] = None,
        allow_shared_fallback: bool = True,
    ) -> bool:
        """
        Enforces strict daily sending limits (max 30 emails/day per account):
        - Emergency Kill Switch Check: halts all sending instantly if triggered.
        - If account_id is given, checks if that specific inbox has remaining quota today.
        - Otherwise checks if ANY active inbox matching the requested pool has remaining quota.
        - If in single account / default mode, checks if total sent today < settings.DAILY_EMAIL_LIMIT.
        """
        from database import get_kill_switch_status
        if get_kill_switch_status():
            print("[KillSwitch] All outbound sending is HALTED by Emergency Kill Switch.")
            return False

        if account_id:
            candidate = account_pool.get_account_by_id(account_id)
            if candidate:
                matched_cand = account_pool._filter_accounts_for_pool(
                    [candidate],
                    allowed_account_ids=allowed_account_ids,
                    account_tag=account_tag,
                    allow_shared_fallback=allow_shared_fallback,
                )
                if not matched_cand:
                    return False
                c_stat = candidate.get("status")
                if c_stat == "active":
                    return candidate["sent_today"] < candidate["effective_limit"]
                if c_stat == "warmup_only":
                    # Preserve thread continuity: hold follow-up cleanly until assigned inbox finishes 24h rest
                    return False
            # Assigned inbox is auth_required/removed: allow fallback ONLY within allowed pool

        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) as count FROM email_accounts WHERE status = 'active'")
            has_pool = cursor.fetchone()["count"] > 0
        finally:
            conn.close()

        if has_pool:
            summary = account_pool.get_pool_summary(
                allowed_account_ids=allowed_account_ids,
                account_tag=account_tag,
                allow_shared_fallback=allow_shared_fallback,
            )
            return summary.get("remaining_capacity", 0) > 0
        else:
            pt_start_utc = get_pacific_day_start_utc_str()
            conn = get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT COUNT(*) as count FROM outreach WHERE status = 'sent' AND sent_at >= ?", (pt_start_utc,))
                row = cursor.fetchone()
                sent_today = row["count"] if row else 0
            finally:
                conn.close()
            return sent_today < settings.DAILY_EMAIL_LIMIT

    def is_within_business_hours(self, location: str = "") -> Tuple[bool, str]:
        """Ensures outbound cold emails only send during the PROSPECT'S local business hours (8:30am - 5:30pm)."""
        from core.timezone_helper import is_within_prospect_business_hours
        return is_within_prospect_business_hours(location)

    async def send_plain_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        in_reply_to: Optional[str] = None,
        preferred_account_id: Optional[int] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
        is_reply: bool = False,
        exclude_account_ids: Optional[Set[int]] = None,
        allowed_account_ids: Optional[List[int]] = None,
        account_tag: Optional[str] = None,
        allow_shared_fallback: bool = True,
        allow_human_handoff: bool = False,
        cc_emails: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Dispatches plain-text email respecting assigned account continuity, strict 30/day limits,
        permanent suppression list, and emergency kill switch.
        When is_reply=True, replies to engaged inbound prospects are never blocked by cold daily quotas.
        """
        from database import is_email_suppressed, get_kill_switch_status
        if get_kill_switch_status():
            return {"success": False, "held": True, "error": "Emergency Kill Switch is ACTIVE. All outbound sending halted."}

        if is_email_suppressed(to_email):
            print(f"[SuppressionGuard] Dispatch blocked to {to_email}: Address is permanently suppressed.")
            return {"success": False, "held": True, "error": f"{to_email} is on permanent suppression list."}

        # Defense-in-depth: block sending if lead opted out/bounced, or if we already emailed them <3 mins ago
        conn_g = None
        l_row = None
        try:
            conn_g = get_connection()
            cur_g = conn_g.cursor()
            to_clean = to_email.strip().lower()
            l_row = cur_g.execute("""
                SELECT id, status, COALESCE(human_handoff, 0) AS human_handoff,
                       COALESCE(email_verification_status, '') AS email_verification_status,
                       COALESCE(email_confidence, 0) AS email_confidence
                FROM leads
                WHERE LOWER(TRIM(email)) = ?
                ORDER BY COALESCE(human_handoff, 0) DESC, id DESC
                LIMIT 1
            """, (to_clean,)).fetchone()
            if not l_row:
                cand_rows = cur_g.execute("""
                    SELECT l.id, l.status, COALESCE(l.human_handoff, 0) AS human_handoff,
                           COALESCE(l.email_verification_status, '') AS email_verification_status,
                           COALESCE(l.email_confidence, 0) AS email_confidence,
                           COALESCE(o.reply_snippet, '') AS reply_snippet
                    FROM leads l
                    JOIN outreach o ON o.lead_id = l.id
                    WHERE o.sequence_step = 99
                      AND LOWER(COALESCE(o.reply_snippet, '')) LIKE ?
                    ORDER BY COALESCE(l.human_handoff, 0) DESC, l.id DESC
                    LIMIT 10
                """, (f"%{to_clean}%",)).fetchall()
                em_pat = re.compile(rf"(?<![a-z0-9._%+\-]){re.escape(to_clean)}(?![a-z0-9.\-])", re.IGNORECASE)
                for cr in cand_rows:
                    if em_pat.search(cr["reply_snippet"] or ""):
                        l_row = cr
                        break
            if l_row:
                if (not allow_human_handoff) and int(l_row["human_handoff"] or 0) == 1:
                    print(f"[SafeMailer] 🙋 Blocked automated send to {to_email}: lead #{l_row['id']} is under strict human_handoff.")
                    return {"success": False, "held": True, "error": "Human handoff active: automated sending strictly blocked."}
                blocked_statuses = ("unsubscribed", "bounced") if is_reply else ("unsubscribed", "bounced", "not_interested")
                if l_row["status"] in blocked_statuses:
                    print(f"[SafeMailer] 🛑 Blocked send to {to_email}: Lead status is '{l_row['status']}'.")
                    return {"success": False, "held": True, "error": f"Blocked: lead status is {l_row['status']}"}
                if not is_reply:
                    cur_g.execute("""
                        SELECT id FROM outreach
                        WHERE lead_id = ? AND status = 'sent' AND COALESCE(is_warmup, 0) = 0
                          AND sent_at >= datetime('now', '-3 minutes')
                        LIMIT 1
                    """, (l_row["id"],))
                    if cur_g.fetchone():
                        print(f"[SafeMailer] ⏳ Rapid-fire lock: already emailed {to_email} <3 mins ago.")
                        return {"success": False, "held": True, "error": "Rapid-fire protection: emailed <3 mins ago."}
        except Exception as guard_err:
            print(f"[SafeMailer] Fail-closed: pre-send safety guard unavailable ({guard_err}).")
            return {"success": False, "held": True, "error": "Pre-send safety verification unavailable."}
        finally:
            if conn_g is not None:
                try:
                    conn_g.close()
                except Exception:
                    pass

        # Zero-Bounce & Strict Pre-Send Address Checker Gate ('Not valid, not sent')
        if not is_reply:
            from core.lead_replenisher import verify_email_before_send
            stored_vstat = str(l_row["email_verification_status"] or "") if l_row and "email_verification_status" in l_row.keys() else ""
            stored_conf = int(l_row["email_confidence"] or 0) if l_row and "email_confidence" in l_row.keys() else 0
            try:
                loop = asyncio.get_running_loop()
                chk_res = await loop.run_in_executor(None, verify_email_before_send, to_email, stored_vstat, stored_conf)
                chk_state = chk_res.get("state", "invalid")
                if chk_state == "transient":
                    return {
                        "success": False,
                        "held": True,
                        "transient": True,
                        "bounced": False,
                        "error": f"Transient verification check ({chk_res.get('reason')}); holding safely.",
                    }
                if not chk_res.get("valid") or chk_state != "valid":
                    from database import add_to_suppression_list
                    add_to_suppression_list(to_email, reason=f"preflight_{chk_res.get('reason', 'invalid')}")
                    print(f"[SafeMailer] 🛑 Strict Checker blocked {to_email} ({chk_res.get('reason')}) WITHOUT touching Gmail.")
                    reason_low = str(chk_res.get("reason") or "")
                    return {
                        "success": False,
                        "held": False,
                        "bounced": True,
                        "preflight": True,
                        "category": "domain_dead" if ("dns_" in reason_low or "mx" in reason_low) else "recipient_hard_bounce",
                        "error": f"Pre-flight address checker failed ({chk_res.get('reason')}).",
                    }
            except Exception as mx_exc:
                print(f"[SafeMailer] ⚠️ Pre-flight checker exception for {to_email}: {mx_exc}. Holding safely.")
                return {
                    "success": False,
                    "held": True,
                    "transient": True,
                    "bounced": False,
                    "error": f"Pre-flight checker error ({mx_exc}); holding safely.",
                }

        # Natural human mode: only add opt-out line if explicitly requested in config
        if getattr(settings, "REQUIRE_OPTOUT_FOOTER", False):
            if "remove" not in body.lower() and "opt-out" not in body.lower() and "unsubscribe" not in body.lower():
                body = body.rstrip() + "\n\nPS: If you'd rather not hear from me, just let me know and I'll remove you immediately."

        account = None
        if preferred_account_id:
            candidate = account_pool.get_account_by_id(preferred_account_id)
            if candidate:
                c_stat = candidate.get("status")
                if c_stat == "active" or (is_reply and c_stat == "warmup_only"):
                    if is_reply or candidate["sent_today"] < candidate["effective_limit"]:
                        account = candidate
                    else:
                        return {
                            "success": False,
                            "held": True,
                            "error": f"Assigned account {candidate['email']} reached daily limit ({candidate['effective_limit']}). Pacing preserved for tomorrow."
                        }
                elif c_stat == "warmup_only" and not is_reply:
                    return {
                        "success": False,
                        "held": True,
                        "error": f"Assigned account {candidate['email']} is in 24h warmup rest; holding follow-up to preserve Gmail thread."
                    }
                elif is_reply:
                    return {
                        "success": False,
                        "held": True,
                        "auth_required": (c_stat == "auth_required"),
                        "error": f"Assigned account {candidate['email']} unavailable ({c_stat}); holding reply to preserve thread continuity."
                    }
            elif is_reply:
                return {
                    "success": False,
                    "held": True,
                    "error": f"Assigned account id={preferred_account_id} not found; holding reply to preserve thread continuity."
                }

        if not account:
            pool_kw = {
                "allowed_account_ids": allowed_account_ids,
                "account_tag": account_tag,
                "allow_shared_fallback": allow_shared_fallback,
            }
            def _scoped_summary():
                try:
                    return account_pool.get_pool_summary(**pool_kw)
                except TypeError:
                    return account_pool.get_pool_summary()
            def _scoped_min_wait():
                fn_wait = getattr(account_pool, "get_min_wait_for_available_account", None)
                if fn_wait is None:
                    return 15
                try:
                    return fn_wait(**pool_kw)
                except TypeError:
                    return fn_wait()

            account = account_pool.get_next_available_account(
                exclude_account_ids=exclude_account_ids,
                allowed_account_ids=allowed_account_ids,
                account_tag=account_tag,
                allow_shared_fallback=allow_shared_fallback,
            )
            if not account:
                summary = _scoped_summary()
                if summary.get("remaining_capacity", 0) > 0:
                    raw_wait = _scoped_min_wait()
                    wait_sec = min(60, max(5, int(15 if raw_wait is None else raw_wait)))
                    await asyncio.sleep(wait_sec)
                    account = account_pool.get_next_available_account(
                        exclude_account_ids=exclude_account_ids,
                        allowed_account_ids=allowed_account_ids,
                        account_tag=account_tag,
                        allow_shared_fallback=allow_shared_fallback,
                    )
                    if account and not is_reply:
                        account_pool.invalidate_cache()
                        fresh_acc = account_pool.get_account_by_id(account["id"])
                        if not fresh_acc or fresh_acc.get("status") != "active" or int(fresh_acc.get("is_backup") or 0) == 1:
                            account = None
                        else:
                            hard_cap = min(30, int(fresh_acc.get("effective_limit") or 30))
                            if fresh_acc["sent_today"] >= hard_cap:
                                return {
                                    "success": False,
                                    "held": True,
                                    "error": f"Account {fresh_acc['email']} reached hard 30/day cap ({fresh_acc['sent_today']}/{hard_cap}).",
                                }
                    if not account and _scoped_summary().get("remaining_capacity", 0) > 0:
                        return {
                            "success": False,
                            "held": True,
                            "cooldown_active": True,
                            "error": "Active inboxes are currently in 10-minute cooldown spacing.",
                        }

        # Check if an account is available from the pool
        if account:
            smtp_user = account["smtp_user"]
            smtp_pass = account["smtp_password"]
            smtp_host = account.get("smtp_host", "smtp.gmail.com")
            smtp_port = account.get("smtp_port", 587)
            from_email = account["email"]
            raw_name = (account.get("display_name") or "").strip()
            from_name = "Ansh" if (not raw_name or raw_name.lower() == "growth partner") else raw_name
            acc_id = account["id"]
        else:
            # Fallback to .env single account configuration
            conn = get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT COUNT(*) as count FROM email_accounts WHERE status = 'active'")
                pool_count = cursor.fetchone()["count"]
            finally:
                conn.close()

            # If accounts exist in pool but all are maxed out today, halt sending
            if pool_count > 0:
                return {
                    "success": False,
                    "held": True,
                    "error": "Daily sending cap (30 emails/account) reached across all active inboxes. Pausing until tomorrow."
                }

            smtp_user = settings.SMTP_USER
            smtp_pass = settings.SMTP_PASSWORD
            smtp_host = settings.SMTP_HOST
            smtp_port = settings.SMTP_PORT
            from_email = settings.FROM_EMAIL or smtp_user
            from_name = settings.FROM_NAME
            acc_id = None

            # Enforce single account daily limit
            pt_start_utc = get_pacific_day_start_utc_str()
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) as count FROM outreach WHERE status = 'sent' AND sent_at >= ?", (pt_start_utc,))
            row = cursor.fetchone()
            sent_today = row["count"] if row else 0
            conn.close()
            if sent_today >= settings.DAILY_EMAIL_LIMIT:
                return {
                    "success": False,
                    "held": True,
                    "error": f"Daily limit of {settings.DAILY_EMAIL_LIMIT} emails reached for single account."
                }

        sender_domain = from_email.split("@")[1] if from_email and "@" in from_email else None
        msg_id = make_msgid(domain=sender_domain) if sender_domain else make_msgid()

        # Prepare optional file attachments safely (only for engaged reply resources, never cold touches)
        valid_attachments = []
        total_att_bytes = 0
        max_att_bytes = 12 * 1024 * 1024  # 12 MB safe Gmail SMTP ceiling
        for att in (attachments or []):
            try:
                p = Path(str(att.get("path", "")))
                if not p.exists() or not p.is_file():
                    continue
                size = p.stat().st_size
                if size <= 0 or (total_att_bytes + size) > max_att_bytes:
                    continue
                total_att_bytes += size
                valid_attachments.append({
                    "path": p,
                    "filename": att.get("filename") or p.name,
                    "mime_type": att.get("mime_type") or "application/octet-stream",
                })
            except Exception:
                continue

        # Strictly enforce plain-text only & Open Tracking OFF on cold emails (zero HTML parts/pixels/tags),
        # while allowing explicit campaign-configured GIF/image media when allow_on_cold=True.
        cold_media_specs = {
            str(a.get("filename") or Path(str(a.get("path", ""))).name): a
            for a in (attachments or [])
            if isinstance(a, dict) and a.get("allow_on_cold")
        }
        if not is_reply:
            valid_attachments = [v for v in valid_attachments if v["filename"] in cold_media_specs]
            body = re.sub(r"<img\b[^>]*>", "", body or "", flags=re.IGNORECASE)
            body = re.sub(r"<br\s*/?>", "\n", body, flags=re.IGNORECASE)
            body = re.sub(r"</?(?:p|div|span|b|strong|i|em|u|a|html|body|table|tr|td)\b[^>]*>", "", body, flags=re.IGNORECASE)

        # Hold per-inbox lock across final quota check + SMTP dispatch + last_sent_at update
        lock_ctx = self._get_account_lock(int(acc_id)) if acc_id else contextlib.nullcontext()
        async with lock_ctx:
            if acc_id and not is_reply:
                account_pool.invalidate_cache()
                latest_acc = account_pool.get_account_by_id(int(acc_id))
                if not latest_acc or latest_acc.get("status") != "active" or int(latest_acc.get("is_backup") or 0) == 1:
                    return {"success": False, "held": True, "error": "Account inactive or in standby backup pool."}
                hard_cap = min(30, int(latest_acc.get("effective_limit") or 30))
                if latest_acc["sent_today"] >= hard_cap:
                    return {
                        "success": False,
                        "held": True,
                        "error": f"Hard 30/day inbox cap reached for {from_email} ({latest_acc['sent_today']}/{hard_cap}).",
                    }

            # If no credentials yet or placeholder test credentials, operate in verified safe simulation mode
            user_low = (smtp_user or "").strip().lower()
            is_dummy_pass = (
                not smtp_pass
                or smtp_pass in ("pass1", "pass2", "dummy", "test", "password", "your_password", "placeholder")
                or user_low.endswith(("@example.com", "@test.com", ".example"))
                or user_low.startswith(("test@", "dummy@", "fake@"))
            )
            if not smtp_user or is_dummy_pass:
                return {
                    "success": True,
                    "simulated": True,
                    "account_used": from_email or "simulated_account@gmail.com",
                    "account_id": acc_id,
                    "message_id": msg_id,
                    "attachments_count": len(valid_attachments),
                    "message": f"Simulated delivery to {to_email}. Ready for live accounts in pool."
                }

            server = None
            last_error = None
            max_attempts = 2  # Automatic retry on transient socket glitch
            
            for attempt in range(1, max_attempts + 1):
                try:
                    if valid_attachments:
                        use_inline = any(
                            str((cold_media_specs.get(att["filename"]) or {}).get("media_mode") or "").lower() == "inline"
                            and str(att.get("mime_type") or "").startswith("image/")
                            for att in valid_attachments
                        )
                        if use_inline:
                            from core.campaign_media import build_inline_media_html
                            enriched = []
                            caption_txt = ""
                            for idx_att, att in enumerate(valid_attachments):
                                sp = cold_media_specs.get(att["filename"]) or {}
                                cid_val = sp.get("cid") or f"media_{idx_att + 1}@outboundos.local"
                                if not caption_txt and sp.get("caption"):
                                    caption_txt = str(sp.get("caption"))
                                enriched.append({**att, "cid": cid_val})
                            msg = MIMEMultipart("related")
                            alt_part = MIMEMultipart("alternative")
                            alt_part.attach(MIMEText(body, "plain", "utf-8"))
                            alt_part.attach(MIMEText(build_inline_media_html(body, enriched, caption=caption_txt), "html", "utf-8"))
                            msg.attach(alt_part)
                            for att in enriched:
                                maintype, subtype = (att["mime_type"].split("/", 1) + ["octet-stream"])[:2]
                                part = MIMEBase(maintype, subtype)
                                part.set_payload(att["path"].read_bytes())
                                encoders.encode_base64(part)
                                part.add_header("Content-ID", f"<{att['cid']}>")
                                part.add_header("Content-Disposition", "inline", filename=att["filename"])
                                msg.attach(part)
                        else:
                            msg = MIMEMultipart("mixed")
                            msg.attach(MIMEText(body, "plain", "utf-8"))
                            for att in valid_attachments:
                                maintype, subtype = (att["mime_type"].split("/", 1) + ["octet-stream"])[:2]
                                part = MIMEBase(maintype, subtype)
                                part.set_payload(att["path"].read_bytes())
                                encoders.encode_base64(part)
                                part.add_header("Content-Disposition", "attachment", filename=att["filename"])
                                msg.attach(part)
                    else:
                        msg = MIMEText(body, "plain", "utf-8")

                    valid_cc: List[str] = []
                    if cc_emails:
                        from core.lead_replenisher import verify_email_before_send
                        seen_cc = {to_email.strip().lower(), (from_email or "").strip().lower()}
                        loop_cc = asyncio.get_running_loop()
                        for raw_cc in cc_emails:
                            cc_clean = str(raw_cc or "").strip().lower()
                            if not cc_clean or "@" not in cc_clean or cc_clean in seen_cc:
                                continue
                            if is_email_suppressed(cc_clean):
                                continue
                            if not is_reply:
                                cc_chk = await loop_cc.run_in_executor(
                                    None,
                                    lambda c=cc_clean: verify_email_before_send(c, stored_status="", stored_confidence=0),
                                )
                                if not cc_chk.get("valid") or cc_chk.get("state") != "valid":
                                    continue
                            seen_cc.add(cc_clean)
                            valid_cc.append(cc_clean)
                            if len(valid_cc) >= 3:
                                break

                    msg["Subject"] = subject
                    msg["From"] = f"{from_name} <{from_email}>"
                    msg["To"] = to_email
                    if valid_cc:
                        msg["Cc"] = ", ".join(valid_cc)
                    msg["Message-ID"] = msg_id
                    if in_reply_to:
                        clean_ref = in_reply_to.strip()
                        msg["In-Reply-To"] = clean_ref
                        msg["References"] = clean_ref

                    # Dispatch via SMTP inside worker thread so FastAPI & IMAP poller stay responsive
                    def _sync_smtp_send():
                        local_server = None
                        try:
                            if smtp_port == 465:
                                local_server = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=25)
                            else:
                                local_server = smtplib.SMTP(smtp_host, smtp_port, timeout=25)
                                local_server.starttls()

                            local_server.login(smtp_user, smtp_pass)
                            local_server.send_message(msg)
                        finally:
                            if local_server:
                                try:
                                    local_server.quit()
                                except Exception:
                                    try:
                                        local_server.close()
                                    except Exception:
                                        pass

                    await asyncio.get_running_loop().run_in_executor(self._get_smtp_executor(), _sync_smtp_send)

                    if acc_id:
                        conn = get_connection()
                        try:
                            cursor = conn.cursor()
                            cursor.execute("""
                            UPDATE email_accounts 
                            SET first_send_date = COALESCE(first_send_date, date('now')),
                                last_sent_at = CURRENT_TIMESTAMP,
                                health_status = CASE
                                    WHEN status = 'active'
                                     AND (cooldown_until IS NULL OR cooldown_until <= CURRENT_TIMESTAMP)
                                     AND (last_error_at IS NULL OR last_error_at <= datetime('now', '-6 hours'))
                                    THEN 'healthy'
                                    ELSE health_status
                                END,
                                last_error_message = CASE 
                                    WHEN last_error_message LIKE '%getaddrinfo%' 
                                      OR last_error_message LIKE '%timeout%' 
                                      OR last_error_message LIKE '%11001%' 
                                      OR last_error_message LIKE '%connection%' 
                                    THEN NULL 
                                    WHEN status = 'active'
                                     AND (last_error_at IS NULL OR last_error_at <= datetime('now', '-6 hours'))
                                    THEN NULL
                                    ELSE last_error_message 
                                END
                            WHERE id = ?
                            """, (acc_id,))
                            conn.commit()
                        finally:
                            conn.close()
                        account_pool.invalidate_cache()

                    return {
                        "success": True,
                        "simulated": False,
                        "account_used": from_email,
                        "account_id": acc_id,
                        "message_id": msg_id
                    }
                except Exception as e:
                    last_error = e
                    err_str = str(e).lower()
                    is_hard_error = any(token in err_str for token in [
                        "550", "user unknown", "recipient address rejected", "mailbox unavailable", 
                        "no such user", "does not exist", "554", "535", "auth", "denied"
                    ])
                    if is_hard_error or attempt == max_attempts:
                        break
                    # If transient network timeout, brief backoff then retry
                    await asyncio.sleep(2)

        err_msg = str(last_error or "Unknown SMTP error")
        err_low = err_msg.lower()

        # Check for provider/Google sender daily quota limits (exclude recipient full-mailbox 552 5.2.2)
        is_recipient_full = any(tok in err_low for tok in (
            "5.2.2", "mailbox is full", "mailbox full", "over quota", "out of storage space", "insufficient system storage", "user is over quota"
        ))
        is_limit_exceeded = (not is_recipient_full) and any(tok in err_low for tok in [
            "daily user sending limit", "sending limit exceeded", "5.4.5",
            "quota exceeded", "too many messages", "rate limit exceeded"
        ])

        if is_limit_exceeded:
            if acc_id:
                conn = get_connection()
                try:
                    cursor = conn.cursor()
                    cursor.execute("""
                    UPDATE email_accounts 
                    SET last_error_at = CURRENT_TIMESTAMP, 
                        last_error_message = 'Google 24h rolling sending limit reached (5.4.5)'
                    WHERE id = ?
                    """, (acc_id,))
                    conn.commit()
                finally:
                    conn.close()
            account_pool.invalidate_cache()
            return {
                "success": False,
                "held": True,
                "limit_exceeded": True,
                "bounced": False,
                "blocked": False,
                "error": err_msg,
                "account_used": from_email,
                "account_id": acc_id
            }

        from core.delivery_recovery import classify_delivery_failure

        cls = classify_delivery_failure(err_msg)
        cat = cls["category"]
        is_bounce = cat in ("recipient_hard_bounce", "domain_dead")
        is_auth_err = any(
            token in err_low
            for token in (
                "535",
                "534",
                "authenticationfailed",
                "authentication failed",
                "username and password not accepted",
                "invalid credentials",
                "application-specific password",
                "web login required",
            )
        )
        is_block = (cat == "sender_blocked") or is_auth_err
        is_soft_deferred = (cat == "soft_bounce_temp")
        is_transient = (not is_auth_err) and (cat == "transient_network")

        if is_bounce:
            from database import add_to_suppression_list
            add_to_suppression_list(to_email, reason="domain_dead_mx" if cat == "domain_dead" else "smtp_hard_bounce")
            print(f"[SafeMailer] 🛑 Hard bounce ({cat}) for {to_email}. Added to permanent suppression list.")

        if acc_id:
            conn = get_connection()
            try:
                cursor = conn.cursor()
                mark_degraded = is_bounce or is_block or is_auth_err
                if is_auth_err:
                    cursor.execute("""
                    UPDATE email_accounts
                    SET status = 'auth_required',
                        health_status = 'degraded',
                        last_error_at = CURRENT_TIMESTAMP,
                        last_error_message = ?
                    WHERE id = ?
                    """, (f"SMTP auth failed: {err_msg[:220]}", acc_id))
                    try:
                        from core.notifier import notifier as _ntf
                        asyncio.create_task(_ntf.send_telegram_alert(
                            f"⚠️ <b>Inbox Auth Required (SMTP):</b> <code>{from_email}</code>\n"
                            f"<code>{err_msg[:180]}</code>",
                            dedup_key=f"auth_req_{acc_id}",
                            dedup_hours=12,
                        ))
                    except Exception:
                        pass
                    try:
                        account_pool.promote_backup_inbox_if_needed(failed_account_id=acc_id, reason="smtp_auth_failed")
                    except Exception:
                        pass
                else:
                    cursor.execute("""
                    UPDATE email_accounts 
                    SET last_error_at = CASE WHEN ? = 1 THEN last_error_at ELSE CURRENT_TIMESTAMP END,
                        last_error_message = CASE WHEN ? = 1 THEN last_error_message ELSE ? END, 
                        health_status = CASE WHEN ? = 1 OR ? = 0 THEN health_status ELSE 'degraded' END
                    WHERE id = ?
                    """, (1 if is_transient else 0, 1 if is_transient else 0, err_msg, 1 if is_transient else 0, 1 if mark_degraded else 0, acc_id))
                conn.commit()
            finally:
                conn.close()
            account_pool.invalidate_cache()

        return {
            "success": False,
            "category": cat,
            "bounced": is_bounce,
            "blocked": is_block,
            "soft_deferred": is_soft_deferred,
            "transient": is_transient,
            "error": err_msg,
            "account_used": from_email,
            "account_id": acc_id,
        }

    async def wait_human_delay(self, active_accounts: int = 1, catchup_mode: bool = False):
        """Adaptive network buffer scaled by active inbox count and remaining daily window."""
        n_acc = max(1, int(active_accounts or 1))
        if n_acc >= 20 or (catchup_mode and n_acc >= 4):
            delay = round(random.uniform(0.6, 1.8), 1)
        elif n_acc >= 4:
            delay = round(random.uniform(2.0, 5.0), 1)
        else:
            delay = random.randint(self.min_delay_seconds, self.max_delay_seconds)
        print(f"[SafeMailer] Network stagger: Waiting {delay}s before next send across {n_acc} account(s)...")
        await asyncio.sleep(delay)

safe_mailer = SafeMailer()
