import imaplib
import email
from email.header import decode_header
import asyncio
import time
from datetime import datetime
from typing import Dict, Any, List
from database import get_connection, update_lead_status
from core.reply_agent import reply_agent

class IMAPPoller:
    """
    Autonomous Inbound Inbox Poller:
    - Periodically checks connected inboxes (Gmail / Outlook) via IMAP
    - Matches incoming emails against contacted leads in CRM
    - Instantly cancels active sequences for replied leads (Stop-On-Reply)
    - Triggers Groq 120B to classify intent and draft custom response
    """

    def __init__(self):
        self._poll_lock: Optional[asyncio.Lock] = None
        self._last_poll_mono: float = 0.0

    def _get_imap_host(self, smtp_host: str) -> str:
        if "gmail" in smtp_host.lower():
            return "imap.gmail.com"
        elif "office365" in smtp_host.lower() or "outlook" in smtp_host.lower():
            return "outlook.office365.com"
        return smtp_host.replace("smtp.", "imap.")

    def _clean_header(self, raw_header: str) -> str:
        if not raw_header:
            return ""
        decoded_parts = decode_header(raw_header)
        text_parts = []
        for part, encoding in decoded_parts:
            if isinstance(part, bytes):
                text_parts.append(part.decode(encoding or "utf-8", errors="ignore"))
            else:
                text_parts.append(str(part))
        return "".join(text_parts).strip()

    def _extract_body(self, msg) -> str:
        body = ""
        if msg.is_multipart():
            for part in msg.walk():
                content_type = part.get_content_type()
                content_disposition = str(part.get("Content-Disposition"))
                if content_type == "text/plain" and "attachment" not in content_disposition:
                    payload = part.get_payload(decode=True)
                    if payload:
                        body += payload.decode("utf-8", errors="ignore") + "\n"
        else:
            payload = msg.get_payload(decode=True)
            if payload:
                body = payload.decode("utf-8", errors="ignore")
        return body.strip()

    async def poll_account(self, account: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Checks a single email account's inbox for prospect replies."""
        user = account.get("smtp_user")
        pwd = account.get("smtp_password")
        smtp_host = account.get("smtp_host", "smtp.gmail.com")
        imap_host = self._get_imap_host(smtp_host)

        if not user or not pwd:
            return []

        def _apply_imap_flags(acc_user: str, acc_pwd: str, host: str, uid_bytes: bytes, flags: str):
            m_client = None
            try:
                m_client = imaplib.IMAP4_SSL(host, 993, timeout=12)
                m_client.login(acc_user, acc_pwd)
                m_client.select("INBOX")
                m_client.uid("store", uid_bytes, "+FLAGS", flags)
            except Exception:
                pass
            finally:
                if m_client:
                    try:
                        m_client.logout()
                    except Exception:
                        try:
                            m_client.close()
                        except Exception:
                            pass

        def sync_fetch():
            new_replies = []
            max_tries = 2
            for attempt in range(1, max_tries + 1):
                mail = None
                try:
                    mail = imaplib.IMAP4_SSL(imap_host, 993, timeout=25)
                    mail.login(user, pwd)

                    # 0. Spam Rescue for internal peer warmup emails ($0 P2P Warmup Deliverability Engine)
                    inbox_selected = False
                    try:
                        res_spam = mail.select('"[Gmail]/Spam"')
                        if res_spam[0] == "OK":
                            st_s, s_msgs = mail.uid("search", None, "ALL")
                            if st_s == "OK" and s_msgs[0]:
                                from core.peer_warmup_engine import peer_warmup_engine
                                for s_uid in s_msgs[0].split()[-10:]:
                                    res_f, f_data = mail.uid("fetch", s_uid, "(BODY.PEEK[HEADER])")
                                    if res_f == "OK" and f_data:
                                        s_msg = email.message_from_bytes(f_data[0][1])
                                        s_from = email.utils.parseaddr(s_msg.get("From", ""))[1].lower()
                                        if peer_warmup_engine.is_peer_account(s_from):
                                            mail.uid("COPY", s_uid, "INBOX")
                                            mail.uid("STORE", s_uid, "+FLAGS", "(\\Deleted)")
                                            print(f"[IMAP] 🚨 Rescued peer warmup email from {s_from} out of Spam into INBOX on {user}")
                                mail.expunge()
                    except Exception:
                        pass

                    # Safely select INBOX
                    try:
                        res_inbox = mail.select("INBOX")
                        if res_inbox[0] == "OK":
                            inbox_selected = True
                    except Exception:
                        inbox_selected = False

                    if not inbox_selected:
                        return []

                    # Gather candidate UIDs: all UNSEEN + recent mailer-daemon notifications (even if previewed in browser)
                    candidate_uids = []
                    seen_uids = set()

                    status, messages = mail.uid("search", None, "UNSEEN")
                    if status == "OK" and messages[0]:
                        for u in messages[0].split():
                            if u not in seen_uids:
                                seen_uids.add(u)
                                candidate_uids.append(u)

                    try:
                        status_b, b_messages = mail.uid("search", None, '(FROM "mailer-daemon")')
                        if status_b == "OK" and b_messages[0]:
                            for u in b_messages[0].split()[-10:]:
                                if u not in seen_uids:
                                    seen_uids.add(u)
                                    candidate_uids.append(u)
                    except Exception:
                        pass

                    if not candidate_uids:
                        return []

                    for uid in candidate_uids[-25:]:
                        # BODY.PEEK[] fetches email WITHOUT marking it as read, keeping personal emails untouched
                        res, data = mail.uid("fetch", uid, "(BODY.PEEK[])")
                        if res != "OK":
                            continue
                        for response_part in data:
                            if isinstance(response_part, tuple):
                                msg = email.message_from_bytes(response_part[1])
                                uid_str = uid.decode("utf-8", errors="ignore")
                                msg_id = (msg.get("Message-ID") or "").strip() or f"<inbox_{account['id']}_{uid_str}>"
                                from_raw = self._clean_header(msg.get("From", ""))
                                subject_raw = self._clean_header(msg.get("Subject", ""))
                                in_reply_to = self._clean_header(msg.get("In-Reply-To", ""))
                                body_text = self._extract_body(msg)

                                import re
                                parsed_addr = (email.utils.parseaddr(from_raw)[1] or "").strip().lower()
                                if "@" not in parsed_addr:
                                    match = re.search(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', from_raw)
                                    parsed_addr = match.group(0).lower() if match else ""
                                if parsed_addr:
                                    from_addr = parsed_addr
                                    flagged_inline = False

                                    # Instant in-line Starring & Read status for peer warmup emails on open IMAP socket
                                    from core.peer_warmup_engine import peer_warmup_engine
                                    if peer_warmup_engine.is_peer_account(from_addr):
                                        try:
                                            mail.uid("store", uid, "+FLAGS", "(\\Seen \\Flagged)")
                                            flagged_inline = True
                                        except Exception:
                                            pass

                                    new_replies.append({
                                        "mid": uid,
                                        "message_id": msg_id,
                                        "from_email": from_addr,
                                        "subject": subject_raw,
                                        "in_reply_to": in_reply_to,
                                        "body": body_text[:1000],
                                        "flagged_inline": flagged_inline,
                                    })
                    return new_replies
                except Exception as e:
                    err_txt = str(e)
                    err_low = err_txt.lower()
                    if any(tok in err_low for tok in ("authenticationfailed", "invalid credentials", "application-specific password", "535")):
                        print(f"[IMAPPoller] Error checking {user}: {err_txt}")
                        try:
                            c_err = get_connection()
                            c_err.execute(
                                "UPDATE email_accounts SET last_error_at = CURRENT_TIMESTAMP, last_error_message = ?, health_status = 'degraded', status = 'auth_required' WHERE id = ?",
                                (f"IMAP auth failed: {err_txt[:220]}", account.get("id")),
                            )
                            c_err.commit()
                            c_err.close()
                        except Exception:
                            pass
                        return []
                    is_transient = any(tok in err_low for tok in ("timed out", "timeout", "eof", "reset", "handshake", "temporarily"))
                    if is_transient and attempt < max_tries:
                        time.sleep(1.5)
                        new_replies = []
                        continue
                    print(f"[IMAPPoller] Error checking {user}: {err_txt}")
                    return []
                finally:
                    if mail:
                        try:
                            mail.logout()
                        except Exception:
                            try:
                                mail.close()
                            except Exception:
                                pass
            return new_replies

        loop = asyncio.get_event_loop()
        detected_replies = await loop.run_in_executor(None, sync_fetch)
        processed_events = []

        conn = get_connection()
        cursor = conn.cursor()

        for reply in detected_replies:
            from_email = reply["from_email"]

            # 0. INTERNAL PEER WARMUP CHECK ($0 Warmup Pool)
            from core.peer_warmup_engine import peer_warmup_engine
            if peer_warmup_engine.is_peer_account(from_email):
                msg_id = reply["message_id"]
                cursor.execute("SELECT id FROM processed_inbox_messages WHERE message_id = ?", (msg_id,))
                if not cursor.fetchone():
                    cursor.execute("""
                    INSERT OR IGNORE INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent)
                    VALUES (?, ?, ?, ?, 'WARMUP_PEER')
                    """, (account.get("id"), msg_id, from_email, reply["subject"]))
                    conn.commit()

                    # Avoid opening a redundant IMAP login if sync_fetch already applied (\Seen \Flagged) inline
                    if not reply.get("flagged_inline"):
                        loop.run_in_executor(None, _apply_imap_flags, user, pwd, imap_host, reply["mid"], "(\\Seen \\Flagged)")

                    subj_lower = (reply.get("subject") or "").strip().lower()
                    in_reply_to = (reply.get("in_reply_to") or "").strip()
                    is_reply_thread = subj_lower.startswith("re:") or bool(in_reply_to)

                    is_sender_new = peer_warmup_engine.is_in_first_7_days(from_email)
                    if is_reply_thread:
                        print(f"[PeerWarmup] ⭐ Marked peer warmup reply from {from_email} -> {account['email']} as Read & Starred (thread complete, no loop).")
                    elif account.get("status", "active") not in ("active", "warmup_only"):
                        print(f"[PeerWarmup] ⏸️ Skipping peer auto-reply from paused account {account['email']} (marked Read & Starred).")
                    elif not is_sender_new and not peer_warmup_engine.can_send_warmup_reply(account["id"], sender_email=from_email):
                        print(f"[PeerWarmup] 🛑 Daily warmup cap reached for {account['email']}; marked Read & Starred without extra reply.")
                    else:
                        tag = " (100% Guaranteed Priority Reply for Days 1-7 Inbox)" if is_sender_new else ""
                        print(f"[PeerWarmup] 🤝 Inbound peer warmup from {from_email} to {account['email']}{tag}. Auto-starred & replying once to complete loop...")
                        asyncio.create_task(peer_warmup_engine.auto_respond_to_warmup(
                            receiver_acc=account,
                            sender_email=from_email,
                            subject=reply["subject"],
                            message_id=msg_id,
                            is_priority=is_sender_new
                        ))
                continue

            # 0.5 BOUNCE DAEMON & DELIVERY FAILURE NOTIFICATION CHECK
            is_bounce_daemon = any(daemon in from_email for daemon in ["mailer-daemon", "postmaster", "mail-daemon", "daemon"]) or \
                               any(fail_word in reply["subject"].lower() for fail_word in ["delivery status notification", "failure", "undelivered", "returned to sender", "undeliverable"])

            if is_bounce_daemon:
                msg_id = reply["message_id"]
                cursor.execute("SELECT id FROM processed_inbox_messages WHERE message_id = ?", (msg_id,))
                if cursor.fetchone():
                    continue

                import re
                found_emails = re.findall(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', reply["body"])
                matched_lead = None
                for candidate_email in found_emails:
                    cand_clean = candidate_email.lower()
                    if cand_clean == account.get("email", "").lower() or "google" in cand_clean or "microsoft" in cand_clean:
                        continue
                    cursor.execute("SELECT id, company_name, email FROM leads WHERE lower(email) = ?", (cand_clean,))
                    row = cursor.fetchone()
                    if row:
                        matched_lead = dict(row)
                        break

                if matched_lead:
                    cursor.execute("""
                    INSERT OR IGNORE INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent)
                    VALUES (?, ?, ?, ?, 'BOUNCE')
                    """, (account.get("id"), msg_id, from_email, reply["subject"]))

                    b_lead_id = matched_lead["id"]
                    b_email = matched_lead["email"]
                    print(f"[IMAPPoller] 🛑 Inbound Hard Bounce detected for {b_email} ({matched_lead['company_name']}).")

                    cursor.execute("""
                    INSERT OR IGNORE INTO suppression_list (email, reason)
                    VALUES (LOWER(?), 'imap_bounce_daemon')
                    """, (b_email.strip(),))
                    cursor.execute("UPDATE leads SET status = 'bounced' WHERE id = ?", (b_lead_id,))
                    cursor.execute("UPDATE outreach SET status = 'bounced', error_message = 'Mailer-daemon delivery failure' WHERE lead_id = ? AND status = 'sent'", (b_lead_id,))
                    cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (b_lead_id,))
                    conn.commit()

                    # Clear handled CRM bounce notification from UNSEEN so it isn't re-scanned every 2.5 mins
                    loop.run_in_executor(None, _apply_imap_flags, user, pwd, imap_host, reply["mid"], "(\\Seen)")
                continue

            # 1. PERSONAL INBOX SAFETY CHECK:
            # Is this email from an active, contacted prospect in our CRM?
            cursor.execute("""
            SELECT id, company_name, status FROM leads 
            WHERE lower(email) = ? AND status IN ('contacted', 'audited', 'discovered', 'replied', 'hot_deal_in_progress', 'meeting_booked')
            """, (from_email,))
            lead = cursor.fetchone()

            # If NOT an outreach lead, this is a personal email (family, receipts, newsletters).
            # Ignore completely and leave unread so personal mail is 100% untouched!
            if not lead:
                continue

            from database import is_email_suppressed
            if is_email_suppressed(from_email):
                loop.run_in_executor(None, _apply_imap_flags, user, pwd, imap_host, reply["mid"], "(\\Seen)")
                continue

            msg_id = reply["message_id"]

            # 2. DEDUPLICATION CHECK: Have we already processed this exact reply before?
            cursor.execute("SELECT id FROM processed_inbox_messages WHERE message_id = ?", (msg_id,))
            if cursor.fetchone():
                # Already processed previously. Skip completely (Not New).
                continue

            # Record in processed messages table
            cursor.execute("""
            INSERT OR IGNORE INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent)
            VALUES (?, ?, ?, ?, ?)
            """, (account.get("id"), msg_id, from_email, reply["subject"], "PENDING"))
            conn.commit()

            lead_id = lead["id"]
            company = lead["company_name"]
            print(f"[IMAPPoller] 🚨 NEW OUTREACH REPLY DETECTED from {company} ({from_email})!")

            # 3. Update lead status to 'replied'
            update_lead_status(lead_id, status="replied")

            # 4. Halt all remaining sequence steps immediately (Stop-On-Reply rule)
            cursor.execute("""
            UPDATE outreach 
            SET status = 'cancelled' 
            WHERE lead_id = ? AND status = 'drafted'
            """, (lead_id,))
            conn.commit()
            conn.close()

            # 5. Analyze reply with Groq 120B & draft custom 1-on-1 response
            analysis = await reply_agent.analyze_and_respond(
                lead_id,
                reply["body"],
                receiving_inbox=account.get("email", ""),
                message_id=msg_id,
            )

            # Re-open connection to record final detected intent
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("UPDATE processed_inbox_messages SET detected_intent = ? WHERE message_id = ?", 
                           (analysis.get("intent", "QUESTION"), msg_id))
            conn.commit()

            processed_events.append({
                "lead_id": lead_id,
                "company_name": company,
                "from_email": from_email,
                "subject": reply["subject"],
                "body": reply["body"][:200],
                "intent": analysis.get("intent", "QUESTION"),
                "suggested_response": analysis.get("suggested_response", "")
            })

        conn.close()
        return processed_events

    async def poll_all_accounts(self, skip_if_recent_seconds: float = 0.0) -> Dict[str, Any]:
        """
        Polls every active inbox across your account pool.
        Serializes overlapping loops with a lock and throttles concurrency to avoid Gmail IMAP timeouts.
        """
        if skip_if_recent_seconds > 0 and (time.monotonic() - self._last_poll_mono) < skip_if_recent_seconds:
            return {"accounts_checked": 0, "new_replies_found": 0, "replies": [], "skipped_recent": True}

        if self._poll_lock is None:
            self._poll_lock = asyncio.Lock()
        if self._poll_lock.locked():
            return {"accounts_checked": 0, "new_replies_found": 0, "replies": [], "skipped_busy": True}

        async with self._poll_lock:
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM email_accounts WHERE status IN ('active', 'warmup_only')")
            accounts = [dict(r) for r in cursor.fetchall()]
            conn.close()

            if not accounts:
                return {"accounts_checked": 0, "new_replies_found": 0, "replies": []}

            # Check up to 3 inboxes concurrently with tiny stagger to prevent Gmail socket drops
            sem = asyncio.Semaphore(3)

            async def sem_poll(idx: int, acc: Dict[str, Any]):
                async with sem:
                    if idx > 0:
                        await asyncio.sleep(0.25)
                    return await self.poll_account(acc)

            results = await asyncio.gather(*[sem_poll(i, acc) for i, acc in enumerate(accounts)], return_exceptions=True)
            self._last_poll_mono = time.monotonic()

            all_replies = []
            for res in results:
                if isinstance(res, list):
                    all_replies.extend(res)

            return {
                "accounts_checked": len(accounts),
                "new_replies_found": len(all_replies),
                "replies": all_replies
            }

imap_poller = IMAPPoller()

