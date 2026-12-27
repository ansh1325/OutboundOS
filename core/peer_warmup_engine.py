import re
import random
import asyncio
import smtplib
from email.mime.text import MIMEText
from email.utils import make_msgid
from datetime import datetime, date, timedelta, timezone
from typing import Dict, Any, List, Optional
from database import get_connection
from core.clean_copywriter import spin_text
from core.account_pool import account_pool

# High-quality human conversational threads for $0 P2P Warmup
WARMUP_TOPICS = [
    {
        "subject": "{quick question on the deck|deck feedback|reviewing the notes|status update}",
        "body": "{Hey|Hi} {name},\n\n{Wanted to check if you had a moment to review|Did you get a chance to glance over} {the slide deck|the project brief|the roadmap notes}?\n\n{Let me know what you think when you have a second|No rush, ping me whenever you are free}.",
        "reply": "{Hey|Hi},\n\n{Just took a look|Reviewed it earlier}—{everything looks solid|looks great so far}! {Let's discuss tomorrow|Good to move forward}."
    },
    {
        "subject": "{coffee catch up|catching up this week|quick sync}",
        "body": "{Hey|Hi} {name},\n\n{Are you free for a quick 10-minute sync|Wanted to see if you have time for a quick catch up} {sometime tomorrow afternoon|later this week}?\n\n{Let me know what time works best|Talk soon}.",
        "reply": "{Sounds great|Works for me}! {How does Thursday around 2pm look on your calendar?|Let's connect tomorrow afternoon}."
    },
    {
        "subject": "{shared document link|notes from earlier|meeting summary}",
        "body": "{Hi|Hey} {name},\n\n{Attaching the summary points from our earlier discussion|Here are the quick notes from our chat earlier}.\n\n{Let me know if I missed anything|Check it out and let me know}.",
        "reply": "{Thanks for sharing|Got it, thanks}! {Looks comprehensive|All points covered}, {I will review in detail shortly|talk to you soon}."
    },
    {
        "subject": "{Thursday schedule check|Q4 budget sheet|vendor quote review}",
        "body": "{Hey|Hi} {name},\n\n{Did you get the updated spreadsheet I sent over|Were you able to open the revised draft from Monday}?\n\n{Ping me whenever works best for you|Appreciate you double-checking that}.",
        "reply": "{Got it|Opened it just now}—{everything lines up nicely|numbers look consistent}. {Talk tomorrow|Thanks for sending}."
    },
    {
        "subject": "{project timeline update|client onboarding doc|Friday check-in}",
        "body": "{Hi|Hey} {name},\n\n{Just making sure Friday morning still holds on your end|Wanted to confirm whether Friday around 11 works better}.\n\n{No rush at all|Let me know when you get a minute}.",
        "reply": "{Friday morning works well|Count me in for 11am}! {Appreciate the heads up|See you then}."
    },
    {
        "subject": "{quick follow up|logistics question|venue details}",
        "body": "{Hey|Hi} {name},\n\n{Do you happen to have the parking details handy for tomorrow|Could you resend the arrival instructions when free}?\n\n{Thanks a lot|Talk soon}.",
        "reply": "{Sure thing|Sending that right now}—{use the east entrance by the main lot|just park near the west lobby}. {See you shortly|Catch up soon}."
    }
]

class PeerWarmupEngine:
    """
    Autonomous $0 Peer-to-Peer Warmup Engine:
    - Eliminates the need for paid tools like Smartlead or Instantly ($30-$90/mo).
    - Pairs accounts in your pool to exchange authentic, human peer emails.
    - Generates 100% open rate, high reply rates, and positive reputation in Google's logs.
    - Automatically marks emails as read and stars them via IMAP.
    """

    MAX_WARMUP_PER_DAY = 6

    def get_warmup_eligible_accounts(self) -> List[Dict[str, Any]]:
        """Finds warmup_only recovery, standby backup, and ramping accounts (stops initiating once graduated)."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT * FROM email_accounts 
            WHERE status IN ('warmup_only', 'backup')
               OR COALESCE(is_backup, 0) = 1
               OR (status = 'active' AND is_warmup_enabled IN (1, 2))
            """)
            rows = [dict(r) for r in cursor.fetchall()]
            eligible: List[Dict[str, Any]] = []
            graduated_ids: List[int] = []
            for acc in rows:
                is_bkp = bool(acc.get("status") == "backup" or int(acc.get("is_backup") or 0) == 1)
                if is_bkp:
                    eligible.append(acc)
                    continue
                if acc.get("status") == "active" and account_pool.is_warmup_graduated(acc):
                    if (acc.get("health_status") or "healthy") == "healthy":
                        graduated_ids.append(int(acc["id"]))
                    continue
                eligible.append(acc)
            if graduated_ids:
                placeholders = ",".join("?" * len(graduated_ids))
                cursor.execute(
                    f"UPDATE email_accounts SET is_warmup_enabled = 0 WHERE id IN ({placeholders}) AND status = 'active' AND COALESCE(is_backup, 0) = 0",
                    graduated_ids,
                )
                conn.commit()
                account_pool.invalidate_cache()
            return eligible
        finally:
            conn.close()

    def _get_all_active_accounts(self) -> List[Dict[str, Any]]:
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM email_accounts WHERE status IN ('active', 'warmup_only', 'backup')")
            return [dict(r) for r in cursor.fetchall()]
        finally:
            conn.close()

    def _already_warmed_recently(self, account_id: int, hours: int = 18) -> bool:
        """Prevents duplicate initial P2P warmup sends within 18 hours across laptop restarts."""
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
        SELECT MAX(sent_at) AS last_warmup
        FROM outreach
        WHERE account_id = ?
          AND COALESCE(is_warmup, 0) = 1
          AND status = 'sent'
          AND LOWER(COALESCE(subject, '')) NOT LIKE 're:%'
        """, (account_id,))
        row = cursor.fetchone()
        conn.close()
        if not row or not row["last_warmup"]:
            return False
        try:
            last_dt = datetime.fromisoformat(row["last_warmup"].replace("Z", "+00:00"))
            if last_dt.tzinfo is not None:
                last_dt = last_dt.astimezone(timezone.utc).replace(tzinfo=None)
            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            return (now_utc - last_dt).total_seconds() < hours * 3600
        except Exception:
            return False

    def is_in_soak_period(self, account: Dict[str, Any], soak_hours: float = 12.0) -> bool:
        """
        Enforces a mandatory 12-hour resting/soak window for brand-new Gmail inboxes.
        Outbound automated email during the first 12h of account creation can trip anti-bot filters.
        """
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

    def is_in_first_7_days(self, account_or_email: Any) -> bool:
        """
        Identifies whether an inbox is in its 3-week (21 active days) pure warmup window.
        Kept name backwards-compatible for reply prioritization.
        """
        return self.is_in_first_21_days(account_or_email)

    def is_in_first_21_days(self, account_or_email: Any) -> bool:
        """
        Identifies whether an inbox is inside its mandatory 3-week (21 active days) pure warmup wait.
        """
        acc = None
        if isinstance(account_or_email, str):
            conn = get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT id, is_warmup_enabled, first_send_date, created_at FROM email_accounts WHERE LOWER(email) = ?",
                    (account_or_email.strip().lower(),),
                )
                row = cursor.fetchone()
                if row:
                    acc = dict(row)
            finally:
                conn.close()
        elif isinstance(account_or_email, dict):
            acc = account_or_email

        if not acc:
            return False
        mode = acc.get("is_warmup_enabled", 1)
        if mode == 0:
            return False
        acc_id = acc.get("id")
        if acc_id:
            try:
                return account_pool.get_account_active_days(int(acc_id)) <= 21
            except Exception:
                pass
        ref_date = acc.get("first_send_date") or acc.get("created_at")
        if not ref_date:
            return True
        try:
            clean_date = str(ref_date)[:10]
            ref_d = datetime.fromisoformat(clean_date).date()
            return (date.today() - ref_d).days < 21
        except Exception:
            return True

    def can_send_warmup_reply(self, account_id: int, sender_email: Optional[str] = None) -> bool:
        """
        Checks whether account is active/warmup_only/backup and below daily warmup reply cap.
        If sender_email is inside its 3-week (21d) warmup window, grants priority reply status.
        """
        acc = account_pool.get_account_by_id(account_id)
        if not acc or acc.get("status") not in ("active", "warmup_only", "backup"):
            return False
        if account_pool.is_in_soak_period(acc):
            return False
        err_l = (acc.get("last_error_message") or "").lower()
        if ("5.4.5" in err_l or "sending limit" in err_l) and acc.get("last_error_at"):
            try:
                dt = datetime.fromisoformat(str(acc["last_error_at"]).replace("Z", "+00:00"))
                if dt.tzinfo is not None:
                    dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
                if (datetime.now(timezone.utc).replace(tzinfo=None) - dt).total_seconds() < 12 * 3600:
                    return False
            except Exception:
                pass

        # If incoming email is from an inbox in Days 1-7, guarantee reply with an elevated cap
        if sender_email and self.is_in_first_7_days(sender_email):
            warmup_today = account_pool.get_account_warmup_sent_today(account_id)
            return warmup_today < 15

        warmup_today = account_pool.get_account_warmup_sent_today(account_id)
        is_pure_warmup = (acc.get("status") in ("warmup_only", "backup")) or (acc.get("effective_limit", 0) == 0)
        if not is_pure_warmup:
            cold_today = account_pool.get_account_sent_today(account_id)
            eff_lim = int(acc.get("effective_limit") or 30)
            if (cold_today + warmup_today) >= eff_lim or (account_pool.is_warmup_graduated(acc) and cold_today >= 25):
                return False
        max_daily = 6 if is_pure_warmup else self.MAX_WARMUP_PER_DAY
        return warmup_today < max_daily

    def is_peer_account(self, email_address: str) -> bool:
        """Checks if an email address belongs to one of our pool accounts."""
        clean_addr = (email_address or "").strip().lower()
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM email_accounts WHERE LOWER(email) = ?", (clean_addr,))
        row = cursor.fetchone()
        conn.close()
        return bool(row)

    async def execute_p2p_warmup_round(self) -> Dict[str, Any]:
        """
        Executes a bounded round of peer-to-peer warmup emails across the account pool:
        - Warmup-enabled accounts (mode 1 or 2) initiate at most 1 initial email per 18h
        - Pairs against any other active pool inbox (including already-warmed aged inboxes)
        - Honors MAX_WARMUP_PER_DAY and each account's effective_limit
        """
        warming_accounts = self.get_warmup_eligible_accounts()
        if not warming_accounts:
            return {"status": "no_warming_needed", "accounts_involved": 0, "warmup_emails_sent": 0}

        all_active = self._get_all_active_accounts()
        if len(all_active) < 2:
            return {"status": "insufficient_accounts", "message": "Need at least 2 active accounts in pool for P2P warmup.", "warmup_emails_sent": 0}

        random.shuffle(warming_accounts)
        random.shuffle(all_active)
        exchanges_sent = 0

        for sender in warming_accounts:
            # 0. Enforce mandatory 12-hour resting/soak period for brand-new inboxes
            if self.is_in_soak_period(sender, soak_hours=12.0):
                print(f"[PeerWarmup] ⏳ Account {sender['email']} is resting in initial 12h soak period. Outbound send skipped.")
                continue

            is_pure_warmup = (sender.get("status") == "warmup_only") or (account_pool.calculate_effective_limit(sender) == 0)
            min_hours = 3.5 if is_pure_warmup else 12.0
            max_daily = 6 if is_pure_warmup else self.MAX_WARMUP_PER_DAY

            if self._already_warmed_recently(sender["id"], hours=min_hours):
                continue
            if account_pool.get_account_warmup_sent_today(sender["id"]) >= max_daily:
                continue
            if sender.get("status") != "warmup_only":
                effective_limit = account_pool.calculate_effective_limit(sender)
                if effective_limit > 0 and account_pool.get_account_sent_today(sender["id"]) >= effective_limit:
                    continue

            partners = [a for a in all_active if a["id"] != sender["id"]]
            if not partners:
                continue
            warming_peers = [
                a for a in partners
                if (a.get("status") == "warmup_only" or not account_pool.is_warmup_graduated(a))
                and self.can_send_warmup_reply(a["id"], sender_email=sender["email"])
            ]
            standard_ready = warming_peers or [
                a for a in partners
                if self.can_send_warmup_reply(a["id"])
            ]
            if not standard_ready and not warming_peers:
                # Prefer idle/lowest-load peer instead of flooding an inbox at its 30/day cold limit
                under_cap = [
                    a for a in partners
                    if (account_pool.get_account_sent_today(a["id"]) + account_pool.get_account_warmup_sent_today(a["id"])) < max(30, account_pool.calculate_effective_limit(a))
                ]
                standard_ready = under_cap or [
                    a for a in partners
                    if self.can_send_warmup_reply(a["id"], sender_email=sender["email"])
                ]
            pool_cands = standard_ready or partners
            pool_cands.sort(
                key=lambda a: (
                    0 if a.get("status") == "warmup_only" else 1,
                    account_pool.get_account_sent_today(a["id"]) + account_pool.get_account_warmup_sent_today(a["id"]),
                )
            )
            receiver = pool_cands[0]

            topic = random.choice(WARMUP_TOPICS)
            rx_name = (receiver.get("display_name") or "there").split()[0]
            subj = spin_text(topic["subject"]).strip().lower()
            body = spin_text(topic["body"].replace("{name}", rx_name)).strip()

            success = await self._send_warmup_email(
                sender_acc=sender,
                receiver_email=receiver["email"],
                subject=subj,
                body=body
            )

            if success:
                exchanges_sent += 1
                await asyncio.sleep(random.randint(8, 20))

        return {
            "status": "completed",
            "accounts_involved": len(warming_accounts),
            "warmup_emails_sent": exchanges_sent
        }

    async def _send_warmup_email(
        self,
        sender_acc: Dict[str, Any],
        receiver_email: str,
        subject: str,
        body: str,
        in_reply_to: Optional[str] = None
    ) -> bool:
        """Sends a plain-text warmup email through sender's SMTP."""
        smtp_user = sender_acc.get("smtp_user")
        smtp_pass = sender_acc.get("smtp_password")
        smtp_host = sender_acc.get("smtp_host", "smtp.gmail.com")
        smtp_port = sender_acc.get("smtp_port", 587)
        from_email = sender_acc.get("email")
        from_name = sender_acc.get("display_name", "Team")

        if not smtp_user or not smtp_pass:
            self._record_warmup_send(sender_acc["id"], subject, body, receiver_email, in_reply_to=in_reply_to)
            return True

        server = None
        try:
            msg = MIMEText(body, "plain", "utf-8")
            msg["Subject"] = subject
            msg["From"] = f"{from_name} <{from_email}>"
            msg["To"] = receiver_email
            msg["X-GTM-Warmup"] = "peer-v1"
            domain = from_email.split("@")[1] if from_email and "@" in from_email else None
            msg["Message-ID"] = make_msgid(domain=domain) if domain else make_msgid()
            if in_reply_to:
                msg["In-Reply-To"] = in_reply_to
                msg["References"] = in_reply_to

            def _sync_warmup_send():
                local_server = None
                try:
                    if smtp_port == 465:
                        local_server = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15)
                    else:
                        local_server = smtplib.SMTP(smtp_host, smtp_port, timeout=15)
                        local_server.starttls()

                    local_server.login(smtp_user, smtp_pass)
                    local_server.send_message(msg)
                finally:
                    if local_server is not None:
                        try:
                            local_server.quit()
                        except Exception:
                            try:
                                local_server.close()
                            except Exception:
                                pass

            await asyncio.get_running_loop().run_in_executor(None, _sync_warmup_send)

            self._record_warmup_send(
                sender_acc["id"],
                subject,
                body,
                receiver_email,
                message_id=msg["Message-ID"],
                in_reply_to=in_reply_to,
            )
            print(f"[PeerWarmup] Sent peer email: {from_email} -> {receiver_email} ('{subject}')")
            return True
        except Exception as e:
            err_msg = str(e)
            print(f"[PeerWarmup] Failed to send warmup {from_email} -> {receiver_email}: {err_msg}")
            err_low = err_msg.lower()
            if any(
                tok in err_low
                for tok in (
                    "535",
                    "534",
                    "authenticationfailed",
                    "authentication failed",
                    "username and password not accepted",
                    "application-specific password",
                    "invalid credentials",
                    "web login required",
                )
            ):
                try:
                    from database import get_connection
                    conn = get_connection()
                    try:
                        conn.execute(
                            "UPDATE email_accounts SET status = 'auth_required', last_error_at = CURRENT_TIMESTAMP, last_error_message = ?, health_status = 'degraded' WHERE id = ?",
                            (f"Warmup SMTP auth error: {err_msg[:200]}", sender_acc["id"]),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    from core.notifier import notifier as _ntf
                    asyncio.create_task(_ntf.send_telegram_alert(
                        f"⚠️ <b>Inbox Auth Required (Warmup SMTP):</b> <code>{from_email}</code>\n"
                        f"<code>{err_msg[:180]}</code>",
                        dedup_key=f"auth_req_{sender_acc['id']}",
                        dedup_hours=12,
                    ))
                except Exception:
                    pass
            return False

    def _record_warmup_send(
        self,
        account_id: int,
        subject: str,
        body: str,
        to_email: str,
        message_id: Optional[str] = None,
        in_reply_to: Optional[str] = None,
    ):
        """Records warmup outreach record in SQLite (storing in_reply_to Message-ID in angle_tag for 1-to-1 reply dedup)."""
        reply_ref = (in_reply_to or "").strip().lower()[:240] or None
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, message_id, angle_tag, sent_at)
            VALUES (NULL, ?, 'email', ?, ?, 0, 'sent', 1, ?, ?, CURRENT_TIMESTAMP)
            """, (account_id, subject, body, message_id, reply_ref))
            cursor.execute("""
            UPDATE email_accounts 
            SET first_send_date = COALESCE(first_send_date, date('now')) 
            WHERE id = ?
            """, (account_id,))
            conn.commit()
        finally:
            conn.close()

    def _has_already_replied(
        self,
        account_id: int,
        message_id: Optional[str],
        subject: str,
        msg_utc_str: Optional[str] = None,
    ) -> bool:
        """Checks exact Message-ID reply reference first, then subject+date window so old threads never loop every 48h."""
        clean_mid = (message_id or "").strip().lower()
        clean_re_subj = f"re: {(subject or '').strip()}".lower()
        conn = get_connection()
        try:
            cur = conn.cursor()
            if clean_mid:
                cur.execute(
                    """
                    SELECT id FROM outreach
                    WHERE account_id = ? AND COALESCE(is_warmup, 0) = 1
                      AND LOWER(TRIM(COALESCE(angle_tag, ''))) = ?
                    LIMIT 1
                    """,
                    (account_id, clean_mid),
                )
                if cur.fetchone():
                    return True
            if clean_re_subj != "re:":
                since_sql = msg_utc_str or ""
                if since_sql:
                    cur.execute(
                        """
                        SELECT id FROM outreach
                        WHERE account_id = ? AND COALESCE(is_warmup, 0) = 1
                          AND status = 'sent'
                          AND LOWER(TRIM(COALESCE(subject, ''))) = ?
                          AND sent_at >= datetime(?, '-10 minutes')
                        LIMIT 1
                        """,
                        (account_id, clean_re_subj, since_sql),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id FROM outreach
                        WHERE account_id = ? AND COALESCE(is_warmup, 0) = 1
                          AND status = 'sent'
                          AND LOWER(TRIM(COALESCE(subject, ''))) = ?
                          AND sent_at >= datetime('now', '-14 days')
                        LIMIT 1
                        """,
                        (account_id, clean_re_subj),
                    )
                if cur.fetchone():
                    return True
            return False
        finally:
            conn.close()

    async def auto_respond_to_warmup(
        self,
        receiver_acc: Dict[str, Any],
        sender_email: str,
        subject: str,
        message_id: Optional[str] = None,
        is_priority: bool = False
    ):
        """
        Generates an authentic peer reply to an incoming warmup email (never replies to Re: threads).
        Honors 12h soak, 5.4.5 limits, and exact Message-ID dedup while guaranteeing Days 1-7 priority capacity.
        """
        clean_subj = (subject or "").strip()
        if clean_subj.lower().startswith("re:"):
            return
        if not self.can_send_warmup_reply(receiver_acc["id"], sender_email=sender_email):
            return
        if self._has_already_replied(receiver_acc["id"], message_id, clean_subj):
            return

        reply_template = random.choice(WARMUP_TOPICS)["reply"]
        reply_body = spin_text(reply_template).strip()
        reply_subject = f"Re: {clean_subj}"

        await self._send_warmup_email(
            sender_acc=receiver_acc,
            receiver_email=sender_email,
            subject=reply_subject,
            body=reply_body,
            in_reply_to=message_id
        )

    async def sweep_and_heal_warmup_threads(self) -> Dict[str, Any]:
        """
        Autonomous Deliverability Sweeper:
        - Scans all inboxes in pool (active + warmup_only) via IMAP.
        - Guarantees 100% of peer warmup emails are marked Read (\\Seen) and Starred (\\Flagged).
        - Dispatches authentic threaded replies to any initial warmup emails that haven't received a reply yet.
        - Automatically rescues any misplaced peer emails from Spam into INBOX.
        """
        import imaplib
        import email as _email
        conn = get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT id, email, smtp_user, smtp_password, smtp_host, smtp_port, display_name, is_warmup_enabled FROM email_accounts WHERE status IN ('active', 'warmup_only')")
            accounts = [dict(r) for r in cursor.fetchall()]
            all_peer_emails = set(a["email"].lower() for a in accounts)
            peer_meta = {a["email"].lower(): a for a in accounts}

            if len(accounts) < 2:
                return {"status": "insufficient_accounts", "starred_fixed": 0, "replies_sent": 0}

            starred_fixed = 0
            replies_sent = 0
            raw_candidates = []

            from core.imap_poller import imap_poller
            since_str = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%d-%b-%Y")
            sem = asyncio.Semaphore(5)

            async def _scan_account(acc: Dict[str, Any]):
                email_addr = acc["email"]
                user = acc.get("smtp_user")
                pwd = acc.get("smtp_password")
                if not user or not pwd:
                    return 0, []

                def _inspect_inbox():
                    local_starred = 0
                    found_threads = []
                    mail = None
                    try:
                        imap_host = imap_poller._get_imap_host(acc.get("smtp_host", "smtp.gmail.com"))
                        mail = imaplib.IMAP4_SSL(imap_host, 993, timeout=12)
                        mail.login(user, pwd)

                        # 1. Batched Spam Rescue (last 7 days only)
                        try:
                            res_spam = mail.select('"[Gmail]/Spam"')
                            if res_spam[0] == "OK":
                                st_s, s_msgs = mail.uid("search", None, f'(SINCE "{since_str}")')
                                if st_s == "OK" and s_msgs and s_msgs[0]:
                                    s_uids = s_msgs[0].split()[-25:]
                                    s_csv = b",".join(s_uids).decode("ascii", errors="ignore")
                                    if s_csv:
                                        res_f, f_data = mail.uid("fetch", s_csv, "(UID BODY.PEEK[HEADER.FIELDS (FROM)])")
                                        if res_f == "OK" and f_data:
                                            rescued_any = False
                                            for item in f_data:
                                                if not isinstance(item, tuple):
                                                    continue
                                                meta_b = item[0] if isinstance(item[0], bytes) else str(item[0]).encode("ascii", errors="ignore")
                                                m_uid = re.search(rb"UID\s+(\d+)", meta_b)
                                                if not m_uid:
                                                    continue
                                                s_msg = _email.message_from_bytes(item[1])
                                                s_from = _email.utils.parseaddr(s_msg.get("From", ""))[1].lower()
                                                if s_from in all_peer_emails and s_from != email_addr.lower():
                                                    u_b = m_uid.group(1)
                                                    mail.uid("COPY", u_b, "INBOX")
                                                    mail.uid("STORE", u_b, "+FLAGS", "(\\Deleted)")
                                                    rescued_any = True
                                                    print(f"[WarmupSweeper] 🚨 Rescued peer email {s_from} -> {email_addr} from Spam into INBOX")
                                            if rescued_any:
                                                mail.expunge()
                        except Exception:
                            pass

                        # 2. Fast Batched INBOX Star & Recent-Thread Verification (last 7 days in 1 search + 1 fetch)
                        res_inbox = mail.select("INBOX")
                        if res_inbox[0] != "OK":
                            return local_starred, found_threads

                        st, msgs = mail.uid("search", None, f'(SINCE "{since_str}")')
                        if st != "OK" or not msgs or not msgs[0]:
                            return local_starred, found_threads

                        uids = msgs[0].split()[-150:]
                        uid_csv = b",".join(uids).decode("ascii", errors="ignore")
                        if not uid_csv:
                            return local_starred, found_threads

                        rf, fdata = mail.uid(
                            "fetch",
                            uid_csv,
                            "(UID FLAGS BODY.PEEK[HEADER.FIELDS (SUBJECT MESSAGE-ID IN-REPLY-TO FROM DATE)])",
                        )
                        if rf != "OK" or not fdata:
                            return local_starred, found_threads

                        uids_to_star = []
                        for item in fdata:
                            if not isinstance(item, tuple):
                                continue
                            meta_b = item[0] if isinstance(item[0], bytes) else str(item[0]).encode("ascii", errors="ignore")
                            m_uid = re.search(rb"UID\s+(\d+)", meta_b)
                            if not m_uid:
                                continue
                            uid_b = m_uid.group(1)
                            raw_flags = meta_b.decode("utf-8", errors="ignore")
                            msg = _email.message_from_bytes(item[1])
                            peer = _email.utils.parseaddr(msg.get("From", ""))[1].lower()
                            if peer not in all_peer_emails or peer == email_addr.lower():
                                continue

                            subj = (msg.get("Subject") or "").strip()
                            msg_id = (msg.get("Message-ID") or "").strip()
                            in_reply_to = (msg.get("In-Reply-To") or "").strip()
                            date_hdr = (msg.get("Date") or "").strip()

                            if "\\Flagged" not in raw_flags or "\\Seen" not in raw_flags:
                                uids_to_star.append(uid_b)

                            msg_utc_str = None
                            is_recent_msg = True
                            if date_hdr:
                                try:
                                    dt_parsed = _email.utils.parsedate_to_datetime(date_hdr)
                                    if dt_parsed.tzinfo is not None:
                                        dt_utc = dt_parsed.astimezone(timezone.utc).replace(tzinfo=None)
                                    else:
                                        dt_utc = dt_parsed
                                    msg_utc_str = dt_utc.strftime("%Y-%m-%d %H:%M:%S")
                                    age_days = (datetime.now(timezone.utc).replace(tzinfo=None) - dt_utc).total_seconds() / 86400.0
                                    if age_days > 7.0:
                                        is_recent_msg = False
                                except Exception:
                                    pass

                            if is_recent_msg and subj and not subj.lower().startswith("re:") and not in_reply_to:
                                found_threads.append({
                                    "receiver_acc": acc,
                                    "sender_email": peer,
                                    "subject": subj.strip(),
                                    "message_id": msg_id,
                                    "msg_utc_str": msg_utc_str,
                                })

                        if uids_to_star:
                            try:
                                star_csv = b",".join(uids_to_star).decode("ascii", errors="ignore")
                                mail.uid("store", star_csv, "+FLAGS", "(\\Seen \\Flagged)")
                                local_starred += len(uids_to_star)
                            except Exception:
                                pass
                    except Exception:
                        pass
                    finally:
                        if mail:
                            try:
                                mail.logout()
                            except Exception:
                                try:
                                    mail.close()
                                except Exception:
                                    pass
                    return local_starred, found_threads

                async with sem:
                    loop = asyncio.get_running_loop()
                    return await loop.run_in_executor(None, _inspect_inbox)

            scan_results = await asyncio.gather(*[_scan_account(acc) for acc in accounts])
            for local_starred, discovered in scan_results:
                starred_fixed += local_starred
                if discovered:
                    raw_candidates.extend(discovered)

            # Check DB strictly on event-loop thread; deduplicate per exact Message-ID & email timestamp (zero 48h old-thread spam)
            unreplied_items = []
            seen_keys = set()
            for item in raw_candidates:
                mid = (item.get("message_id") or "").strip().lower()
                key = (item["receiver_acc"]["id"], item["sender_email"].lower(), mid or item["subject"].lower())
                if key in seen_keys:
                    continue
                if self._has_already_replied(
                    item["receiver_acc"]["id"],
                    mid,
                    item["subject"],
                    msg_utc_str=item.get("msg_utc_str"),
                ):
                    continue
                seen_keys.add(key)
                unreplied_items.append(item)

            # Prioritize newer Days 1-7 & actively warming senders BEFORE aged accounts so future accounts always get replied
            def _sender_priority(it: Dict[str, Any]) -> tuple:
                s_em = it["sender_email"].lower()
                s_meta = peer_meta.get(s_em) or {}
                if self.is_in_first_7_days(s_meta or s_em):
                    tier = 0
                elif s_meta.get("is_warmup_enabled", 1) in (1, 2):
                    tier = 1
                else:
                    tier = 2
                return (tier, -(s_meta.get("id") or 0))

            unreplied_items.sort(key=_sender_priority)

            # Dispatch replies to any unreplied threads strictly within warmup caps and soak protections
            for item in unreplied_items:
                rec_acc = item["receiver_acc"]
                if not self.can_send_warmup_reply(rec_acc["id"], sender_email=item["sender_email"]):
                    continue
                try:
                    topic = random.choice(WARMUP_TOPICS)
                    reply_body = spin_text(topic["reply"]).strip()
                    reply_subject = f"Re: {item['subject']}"
                    ok = await self._send_warmup_email(
                        sender_acc=item["receiver_acc"],
                        receiver_email=item["sender_email"],
                        subject=reply_subject,
                        body=reply_body,
                        in_reply_to=item.get("message_id")
                    )
                    if ok:
                        replies_sent += 1
                        print(f"[WarmupSweeper] 🤝 Auto-completed unreplied warmup: {item['receiver_acc']['email']} -> {item['sender_email']} ('{reply_subject}')")
                        await asyncio.sleep(random.randint(4, 8))
                except Exception as e:
                    print(f"[WarmupSweeper] Error dispatching auto-reply: {e}")

            if starred_fixed > 0 or replies_sent > 0:
                print(f"[WarmupSweeper] ✅ Deliverability sweep complete: {starred_fixed} emails starred/seen, {replies_sent} replies dispatched.")
            return {"status": "success", "starred_fixed": starred_fixed, "replies_sent": replies_sent}
        finally:
            conn.close()

peer_warmup_engine = PeerWarmupEngine()
