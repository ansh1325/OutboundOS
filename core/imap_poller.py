import imaplib
import email
import email.utils
import re
from email.header import decode_header
import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, List, Optional, Tuple
from database import get_connection
from core.account_pool import account_pool
from core.reply_agent import reply_agent

FREEMAIL_DOMAINS = {
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com",
    "icloud.com", "comcast.net", "att.net", "verizon.net", "sbcglobal.net",
    "me.com", "live.com", "msn.com", "proton.me", "protonmail.com", "ymail.com",
}

AUTOMATED_SENDER_PREFIXES = (
    "noreply@", "no-reply@", "donotreply@", "do-not-reply@",
    "newsletter@", "notifications@", "billing@", "receipts@", "support@google",
)
CALENDAR_BOOKING_SENDERS = (
    "notifications@calendly.com",
    "calendar-notification@google.com",
    "notifications@cal.com",
    "hello@cal.com",
)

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
        html_fallback = ""
        dsn_extras: List[str] = []
        x_failed = (msg.get("X-Failed-Recipients") or "").strip()
        if x_failed:
            dsn_extras.append(f"X-Failed-Recipients: {x_failed}")
        if msg.is_multipart():
            for part in msg.walk():
                content_type = (part.get_content_type() or "").lower()
                content_disposition = str(part.get("Content-Disposition") or "")
                if content_type in ("message/delivery-status", "text/rfc822-headers", "message/rfc822"):
                    try:
                        payload = part.get_payload(decode=True)
                        if isinstance(payload, (bytes, bytearray)) and payload:
                            dsn_extras.append(payload.decode(part.get_content_charset() or "utf-8", errors="replace")[:1500])
                        elif isinstance(part.get_payload(), list):
                            for sub in part.get_payload():
                                dsn_extras.append(str(sub)[:1500])
                        else:
                            raw_p = str(part.get_payload() or "")
                            if raw_p:
                                dsn_extras.append(raw_p[:1500])
                    except Exception:
                        pass
                    continue
                if "attachment" in content_disposition:
                    continue
                if content_type == "text/plain":
                    payload = part.get_payload(decode=True)
                    if payload:
                        charset = part.get_content_charset() or "utf-8"
                        body += payload.decode(charset, errors="replace") + "\n"
                elif content_type == "text/html" and not html_fallback:
                    payload = part.get_payload(decode=True)
                    if payload:
                        charset = part.get_content_charset() or "utf-8"
                        html_fallback = payload.decode(charset, errors="replace")
        else:
            payload = msg.get_payload(decode=True)
            if payload:
                charset = msg.get_content_charset() or "utf-8"
                raw = payload.decode(charset, errors="replace")
                if msg.get_content_type() == "text/html":
                    html_fallback = raw
                else:
                    body = raw
        clean_text = body.strip()
        if not clean_text and html_fallback:
            clean_text = re.sub(r"<style[^>]*>.*?</style>", " ", html_fallback, flags=re.IGNORECASE | re.DOTALL)
            clean_text = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", clean_text, flags=re.IGNORECASE)
            clean_text = re.sub(r"<[^>]+>", " ", clean_text)
            clean_text = re.sub(r"[ \t]+", " ", clean_text).strip()
        if dsn_extras:
            dsn_block = "\n".join(dsn_extras)
            clean_text = f"{dsn_block}\n\n{clean_text}" if clean_text else dsn_block
        return clean_text.strip()

    def _parse_sender_email(self, from_raw: str) -> str:
        parsed_addr = (email.utils.parseaddr(from_raw)[1] or "").strip().lower()
        if "@" not in parsed_addr:
            match = re.search(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', from_raw or "")
            parsed_addr = match.group(0).lower() if match else ""
        return parsed_addr

    def _load_match_index(self) -> Tuple[set, set, set, set]:
        conn = get_connection()
        cursor = conn.cursor()
        try:
            lead_emails = set()
            lead_domains = set()
            for row in cursor.execute("SELECT email FROM leads WHERE email IS NOT NULL").fetchall():
                em = (row["email"] or "").strip().lower()
                if "@" in em:
                    lead_emails.add(em)
                    dom = em.split("@", 1)[1]
                    if dom not in FREEMAIL_DOMAINS:
                        lead_domains.add(dom)

            outreach_msgids = set()
            for row in cursor.execute(
                "SELECT message_id FROM outreach WHERE COALESCE(is_warmup, 0) = 0 AND message_id IS NOT NULL"
            ).fetchall():
                mid = (row["message_id"] or "").strip().lower()
                if mid:
                    outreach_msgids.add(mid)

            processed_msgids = set()
            for row in cursor.execute("SELECT message_id FROM processed_inbox_messages WHERE message_id IS NOT NULL").fetchall():
                mid = (row["message_id"] or "").strip().lower()
                if mid:
                    processed_msgids.add(mid)
            return lead_emails, lead_domains, outreach_msgids, processed_msgids
        finally:
            conn.close()

    def _load_handoff_targets(self, account_id: Optional[int]) -> List[Dict[str, Any]]:
        """Loads active human_handoff leads and thread identifiers for Sent Mail synchronization."""
        conn = get_connection()
        try:
            cur = conn.cursor()
            leads = cur.execute(
                """
                SELECT id, company_name, LOWER(TRIM(COALESCE(email, ''))) AS email, assigned_account_id
                FROM leads
                WHERE COALESCE(human_handoff, 0) = 1
                  AND status NOT IN ('won', 'unsubscribed', 'bounced', 'skipped_low_quality')
                  AND (assigned_account_id = ? OR assigned_account_id IS NULL)
                """,
                (account_id,),
            ).fetchall()
            targets: List[Dict[str, Any]] = []
            for row in leads:
                d = dict(row)
                lid = d["id"]
                mids = {
                    (r["message_id"] or "").strip().lower()
                    for r in cur.execute(
                        "SELECT message_id FROM outreach WHERE lead_id = ? AND message_id IS NOT NULL",
                        (lid,),
                    ).fetchall()
                    if (r["message_id"] or "").strip()
                }
                pm_emails = {
                    (r["sender_email"] or "").strip().lower()
                    for r in cur.execute(
                        """
                        SELECT pm.sender_email FROM processed_inbox_messages pm
                        WHERE pm.account_id = ? AND pm.sender_email IS NOT NULL AND pm.sender_email != ''
                          AND (
                              LOWER(TRIM(pm.sender_email)) = ?
                              OR EXISTS (SELECT 1 FROM outreach o2 WHERE o2.lead_id = ? AND LOWER(TRIM(o2.message_id)) = LOWER(TRIM(pm.message_id)))
                              OR EXISTS (
                                  SELECT 1 FROM outreach o3
                                  WHERE o3.lead_id = ?
                                    AND LOWER(TRIM(REPLACE(REPLACE(COALESCE(o3.subject,''), 'Re: ', ''), 're: ', ''))) =
                                        LOWER(TRIM(REPLACE(REPLACE(COALESCE(pm.subject,''), 'Re: ', ''), 're: ', '')))
                              )
                          )
                        """,
                        (account_id, d["email"], lid, lid),
                    ).fetchall()
                    if "@" in (r["sender_email"] or "")
                }
                rec_emails = ({d["email"]} if "@" in d["email"] else set()) | pm_emails
                subjs = {
                    re.sub(r"^(?:re|fwd?)\s*:\s*", "", (r["subject"] or "").strip().lower()).strip()
                    for r in cur.execute(
                        "SELECT subject FROM outreach WHERE lead_id = ? AND subject IS NOT NULL AND subject != ''",
                        (lid,),
                    ).fetchall()
                }
                subjs.discard("")
                dom = d["email"].split("@", 1)[1] if "@" in d["email"] else ""
                targets.append({
                    "lead_id": lid,
                    "company_name": d["company_name"],
                    "emails": rec_emails,
                    "domain": dom if dom and dom not in FREEMAIL_DOMAINS else "",
                    "msg_ids": mids,
                    "subjects": subjs,
                })
            return targets
        finally:
            conn.close()

    def _resolve_lead_for_inbound(
        self,
        cursor,
        account_id: Optional[int],
        from_email: str,
        subject: str,
        in_reply_to: str,
        references: str = "",
    ) -> Optional[Dict[str, Any]]:
        """
        Resolves incoming email to the exact CRM lead:
        1. In-Reply-To / References -> outreach.message_id (catches forwards & cross-domain colleague replies)
        2. Exact lead email match (includes completed_no_reply / out_of_office / historical leads)
        3. Corporate domain match (non-freemail) when thread/reply indicators exist
        """
        ref_tokens = []
        if in_reply_to:
            ref_tokens.append(in_reply_to.strip().lower())
        if references:
            for tok in references.split():
                t = tok.strip().lower()
                if t and t not in ref_tokens:
                    ref_tokens.append(t)

        for tok in ref_tokens:
            row = cursor.execute(
                """
                SELECT l.id, l.company_name, l.email, l.status, l.location, l.website,
                       COALESCE(l.human_handoff, 0) AS human_handoff,
                       COALESCE(l.human_followup_count, 0) AS human_followup_count
                FROM outreach o
                JOIN leads l ON o.lead_id = l.id
                WHERE COALESCE(o.is_warmup, 0) = 0 AND LOWER(TRIM(o.message_id)) = ?
                ORDER BY o.id DESC LIMIT 1
                """,
                (tok,),
            ).fetchone()
            if row:
                return dict(row)

        clean_from = (from_email or "").strip().lower()
        row = cursor.execute(
            """
            SELECT id, company_name, email, status, location, website,
                   COALESCE(human_handoff, 0) AS human_handoff,
                   COALESCE(human_followup_count, 0) AS human_followup_count
            FROM leads
            WHERE LOWER(TRIM(email)) = ?
              AND status IN ('contacted', 'audited', 'discovered', 'ready_for_outreach', 'replied', 'hot_deal_in_progress',
                             'meeting_booked', 'call_booked', 'trial_active', 'won', 'interested',
                             'completed_no_reply', 'out_of_office', 'not_interested', 'unsubscribed')
            ORDER BY id DESC LIMIT 1
            """,
            (clean_from,),
        ).fetchone()
        if row:
            return dict(row)

        if "@" in clean_from and not clean_from.startswith(AUTOMATED_SENDER_PREFIXES):
            dom = clean_from.split("@", 1)[1]
            subj_low = (subject or "").strip().lower()
            has_reply_cue = bool(ref_tokens) or subj_low.startswith(("re:", "automatic reply", "out of office", "limited email"))
            if dom not in FREEMAIL_DOMAINS and has_reply_cue:
                rows = cursor.execute(
                    """
                    SELECT id, company_name, email, status, location, website, assigned_account_id,
                           COALESCE(human_handoff, 0) AS human_handoff,
                           COALESCE(human_followup_count, 0) AS human_followup_count
                    FROM leads
                    WHERE LOWER(email) LIKE ?
                      AND status IN ('contacted', 'replied', 'hot_deal_in_progress', 'meeting_booked',
                                     'call_booked', 'trial_active', 'won', 'interested',
                                     'completed_no_reply', 'out_of_office', 'not_interested', 'unsubscribed')
                    ORDER BY CASE WHEN assigned_account_id = ? THEN 0 ELSE 1 END, id DESC
                    LIMIT 1
                    """,
                    (f"%@{dom}", account_id),
                ).fetchone()
                if rows:
                    return dict(rows)

        if "@" in clean_from and not clean_from.startswith(AUTOMATED_SENDER_PREFIXES):
            row = cursor.execute(
                """
                SELECT l.id, l.company_name, l.email, l.status, l.location, l.website,
                       COALESCE(l.human_handoff, 0) AS human_handoff,
                       COALESCE(l.human_followup_count, 0) AS human_followup_count
                FROM leads l
                WHERE COALESCE(l.human_handoff, 0) = 1
                  AND l.status NOT IN ('won', 'unsubscribed', 'bounced', 'skipped_low_quality')
                  AND EXISTS (
                      SELECT 1 FROM processed_inbox_messages pm
                      WHERE LOWER(TRIM(pm.sender_email)) = ?
                        AND (l.assigned_account_id IS NULL OR pm.account_id = l.assigned_account_id)
                        AND (
                            LOWER(TRIM(pm.sender_email)) = LOWER(TRIM(COALESCE(l.email, '')))
                            OR EXISTS (
                                SELECT 1 FROM outreach o2
                                WHERE o2.lead_id = l.id AND LOWER(TRIM(o2.message_id)) = LOWER(TRIM(pm.message_id))
                            )
                            OR EXISTS (
                                SELECT 1 FROM outreach o3
                                WHERE o3.lead_id = l.id
                                  AND LOWER(TRIM(REPLACE(REPLACE(COALESCE(o3.subject,''), 'Re: ', ''), 're: ', ''))) =
                                      LOWER(TRIM(REPLACE(REPLACE(COALESCE(pm.subject,''), 'Re: ', ''), 're: ', '')))
                            )
                        )
                  )
                ORDER BY CASE WHEN l.assigned_account_id = ? THEN 0 ELSE 1 END, l.id DESC
                LIMIT 1
                """,
                (clean_from, account_id),
            ).fetchone()
            if row:
                return dict(row)
        return None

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

        lead_emails, lead_domains, outreach_msgids, processed_msgids = self._load_match_index()
        handoff_targets = self._load_handoff_targets(account.get("id"))
        for _ht in handoff_targets:
            lead_emails.update(_ht["emails"])
        since_str = (datetime.utcnow() - timedelta(days=7)).strftime("%d-%b-%Y")
        acc_email_low = (account.get("email") or user or "").strip().lower()

        def sync_fetch():
            new_replies = []
            sent_events = []
            max_tries = 2
            for attempt in range(1, max_tries + 1):
                mail = None
                try:
                    mail = imaplib.IMAP4_SSL(imap_host, 993, timeout=25)
                    mail.login(user, pwd)

                    from core.peer_warmup_engine import peer_warmup_engine

                    def _collect_from_folder(folder_name: str, check_spam_only: bool = False) -> bool:
                        try:
                            quoted_folder = f'"{folder_name}"' if ("[" in folder_name or " " in folder_name) else folder_name
                            st_sel, _ = mail.select(quoted_folder)
                            if st_sel != "OK":
                                return False
                        except Exception:
                            return False

                        candidate_uids = []
                        seen_uids = set()
                        if check_spam_only:
                            st_s, s_msgs = mail.uid("search", None, f'(SINCE "{since_str}")')
                            if st_s == "OK" and s_msgs and s_msgs[0]:
                                for u in s_msgs[0].split()[-25:]:
                                    if u not in seen_uids:
                                        seen_uids.add(u)
                                        candidate_uids.append(u)
                        else:
                            for query_expr, tail_n in (
                                ("UNSEEN", 60),
                                (f'(SINCE "{since_str}")', 60),
                                ('(FROM "mailer-daemon")', 10),
                                ('(FROM "postmaster")', 10),
                            ):
                                try:
                                    st_q, q_msgs = mail.uid("search", None, query_expr)
                                    if st_q == "OK" and q_msgs and q_msgs[0]:
                                        for u in q_msgs[0].split()[-tail_n:]:
                                            if u not in seen_uids:
                                                seen_uids.add(u)
                                                candidate_uids.append(u)
                                except Exception:
                                    pass

                        if not candidate_uids:
                            return

                        candidate_uids.sort(key=lambda u: int(u) if u.isdigit() else 0)
                        # Batch header pre-filter keeps personal emails untouched and avoids downloading heavy newsletters
                        uid_csv = b",".join(candidate_uids[-130:]).decode("ascii", errors="ignore")
                        if not uid_csv:
                            return
                        st_h, hdr_data = mail.uid(
                            "fetch",
                            uid_csv,
                            "(UID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES)])",
                        )
                        if st_h != "OK" or not hdr_data:
                            return

                        uids_to_fetch = []
                        rescued_spam = False
                        for item in hdr_data:
                            if not isinstance(item, tuple):
                                continue
                            meta = item[0].decode("utf-8", errors="ignore")
                            m_uid = re.search(r"UID\s+(\d+)", meta)
                            if not m_uid:
                                continue
                            uid_bytes = m_uid.group(1).encode("ascii")
                            hdr_msg = email.message_from_bytes(item[1])
                            from_raw = self._clean_header(hdr_msg.get("From", ""))
                            from_addr = self._parse_sender_email(from_raw)
                            if not from_addr or from_addr == acc_email_low:
                                continue

                            subject_raw = self._clean_header(hdr_msg.get("Subject", ""))
                            msg_id = (hdr_msg.get("Message-ID") or "").strip() or f"<inbox_{account['id']}_{m_uid.group(1)}>"
                            msg_id_low = msg_id.lower()

                            if check_spam_only and peer_warmup_engine.is_peer_account(from_addr):
                                try:
                                    mail.uid("COPY", uid_bytes, "INBOX")
                                    mail.uid("STORE", uid_bytes, "+FLAGS", "(\\Deleted)")
                                    rescued_spam = True
                                    print(f"[IMAP] 🚨 Rescued peer warmup email from {from_addr} out of Spam into INBOX on {user}")
                                except Exception:
                                    pass
                                continue

                            if msg_id_low in processed_msgids:
                                continue

                            in_rep = self._clean_header(hdr_msg.get("In-Reply-To", "")).lower()
                            refs = self._clean_header(hdr_msg.get("References", "")).lower()
                            subj_low = subject_raw.lower()

                            is_peer = peer_warmup_engine.is_peer_account(from_addr)
                            is_bounce = any(d in from_addr for d in ("mailer-daemon", "postmaster", "mail-daemon", "daemon")) or any(
                                w in subj_low for w in (
                                    "delivery status notification", "undelivered", "returned to sender",
                                    "undeliverable", "mail delivery failed", "failure notice",
                                    "non-delivery", "returning message to sender",
                                )
                            )
                            is_calendar = (from_addr in CALENDAR_BOOKING_SENDERS) or (
                                any(d in from_addr for d in ("calendly.com", "cal.com"))
                                and any(k in subj_low for k in ("new event", "scheduled", "confirmed", "invitation", "booking"))
                            )
                            ref_hit = (in_rep in outreach_msgids) or any(t in outreach_msgids for t in refs.split())
                            dom = from_addr.split("@", 1)[1] if "@" in from_addr else ""
                            lead_hit = (from_addr in lead_emails) or (
                                dom not in FREEMAIL_DOMAINS
                                and dom in lead_domains
                                and not from_addr.startswith(AUTOMATED_SENDER_PREFIXES)
                                and (bool(in_rep) or bool(refs) or subj_low.startswith(("re:", "automatic reply", "out of office", "limited email")))
                            )

                            if is_peer or is_bounce or is_calendar or ref_hit or lead_hit:
                                uids_to_fetch.append((uid_bytes, is_peer, msg_id))

                        if check_spam_only and rescued_spam:
                            try:
                                mail.expunge()
                            except Exception:
                                pass

                        for uid_b, is_peer_msg, expected_msg_id in uids_to_fetch:
                            res, data = mail.uid("fetch", uid_b, "(BODY.PEEK[])")
                            if res != "OK" or not data:
                                continue
                            for response_part in data:
                                if not isinstance(response_part, tuple):
                                    continue
                                msg = email.message_from_bytes(response_part[1])
                                uid_str = uid_b.decode("utf-8", errors="ignore")
                                msg_id = (msg.get("Message-ID") or "").strip() or expected_msg_id or f"<inbox_{account['id']}_{uid_str}>"
                                from_raw = self._clean_header(msg.get("From", ""))
                                parsed_dn, _ = email.utils.parseaddr(from_raw)
                                from_addr = self._parse_sender_email(from_raw)
                                if not from_addr:
                                    continue
                                subject_raw = self._clean_header(msg.get("Subject", ""))
                                in_reply_to = self._clean_header(msg.get("In-Reply-To", ""))
                                references = self._clean_header(msg.get("References", ""))
                                date_hdr = (msg.get("Date") or "").strip()
                                body_text = self._extract_body(msg)

                                flagged_inline = False
                                if not check_spam_only and is_peer_msg:
                                    try:
                                        mail.uid("store", uid_b, "+FLAGS", "(\\Seen \\Flagged)")
                                        flagged_inline = True
                                    except Exception:
                                        pass

                                new_replies.append({
                                    "mid": uid_b,
                                    "folder": folder_name,
                                    "message_id": msg_id,
                                    "from_email": from_addr,
                                    "from_name": (parsed_dn or "").strip(),
                                    "subject": subject_raw,
                                    "in_reply_to": in_reply_to,
                                    "references": references,
                                    "date": date_hdr,
                                    "body": body_text[:4500],
                                    "flagged_inline": flagged_inline,
                                })

                    def _collect_sent_handoffs():
                        if not handoff_targets:
                            return
                        sent_selected = False
                        for sf in ("[Gmail]/Sent Mail", "Sent", "Sent Items", "Sent Messages"):
                            try:
                                st_sel, _ = mail.select(f'"{sf}"' if ("[" in sf or " " in sf) else sf, readonly=True)
                                if st_sel == "OK":
                                    sent_selected = True
                                    break
                            except Exception:
                                continue
                        if not sent_selected:
                            return
                        try:
                            st_q, q_msgs = mail.uid("search", None, f'(SINCE "{since_str}")')
                            if st_q != "OK" or not q_msgs or not q_msgs[0]:
                                return
                            uids = q_msgs[0].split()[-40:]
                            uid_csv = b",".join(uids).decode("ascii", errors="ignore")
                            if not uid_csv:
                                return
                            st_h, hdr_data = mail.uid(
                                "fetch",
                                uid_csv,
                                "(UID BODY.PEEK[HEADER.FIELDS (TO CC SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES)])",
                            )
                            if st_h != "OK" or not hdr_data:
                                return
                            matched_sent_uids = []
                            for item in hdr_data:
                                if not isinstance(item, tuple):
                                    continue
                                meta = item[0].decode("utf-8", errors="ignore")
                                m_uid = re.search(r"UID\s+(\d+)", meta)
                                if not m_uid:
                                    continue
                                hdr_msg = email.message_from_bytes(item[1])
                                msg_id = (hdr_msg.get("Message-ID") or "").strip()
                                if not msg_id:
                                    continue
                                mid_low = msg_id.lower()
                                if mid_low in processed_msgids or mid_low in outreach_msgids:
                                    continue
                                to_cc_raw = [self._clean_header(hdr_msg.get("To", "")), self._clean_header(hdr_msg.get("Cc", ""))]
                                recipients = {addr.strip().lower() for _, addr in email.utils.getaddresses(to_cc_raw) if "@" in (addr or "")}
                                subj_raw = self._clean_header(hdr_msg.get("Subject", ""))
                                if "[system test]" in subj_raw.lower() or "new emergency lead:" in subj_raw.lower():
                                    continue
                                bare_subj = re.sub(r"^(?:re|fwd?)\s*:\s*", "", subj_raw.lower()).strip()
                                in_rep = self._clean_header(hdr_msg.get("In-Reply-To", "")).lower()
                                refs = set(self._clean_header(hdr_msg.get("References", "")).lower().split())
                                ref_set = ({in_rep} if in_rep else set()) | refs

                                matched_lead = None
                                for t in handoff_targets:
                                    if ref_set & t["msg_ids"]:
                                        matched_lead = t
                                        break
                                    if recipients & t["emails"]:
                                        matched_lead = t
                                        break
                                    if t["domain"] and any(r.endswith("@" + t["domain"]) for r in recipients) and bare_subj and bare_subj in t["subjects"]:
                                        matched_lead = t
                                        break
                                if matched_lead:
                                    matched_sent_uids.append((m_uid.group(1).encode("ascii"), matched_lead, msg_id, subj_raw, hdr_msg.get("Date", "")))

                            for uid_b, matched_lead, expected_mid, expected_subj, raw_date in matched_sent_uids:
                                r_f, f_data = mail.uid("fetch", uid_b, "(BODY.PEEK[])")
                                body_txt = ""
                                dt_utc_str = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
                                if raw_date:
                                    try:
                                        pdt = email.utils.parsedate_to_datetime(raw_date)
                                        if pdt.tzinfo is not None:
                                            pdt = pdt.astimezone(timezone.utc).replace(tzinfo=None)
                                        dt_utc_str = pdt.strftime("%Y-%m-%d %H:%M:%S")
                                    except Exception:
                                        pass
                                if r_f == "OK" and f_data:
                                    for part in f_data:
                                        if isinstance(part, tuple):
                                            full_m = email.message_from_bytes(part[1])
                                            body_txt = self._extract_body(full_m)[:600]
                                            break
                                outreach_msgids.add(expected_mid.lower())
                                sent_events.append({
                                    "lead_id": matched_lead["lead_id"],
                                    "company_name": matched_lead["company_name"],
                                    "message_id": expected_mid,
                                    "subject": expected_subj,
                                    "body": body_txt,
                                    "sent_at": dt_utc_str,
                                })
                        except Exception as se:
                            print(f"[IMAPPoller] Sent Mail sync notice for {user}: {se}")

                    _collect_sent_handoffs()
                    spam_folders = ("[Gmail]/Spam",) if "gmail" in imap_host.lower() else ("Junk Email", "Junk", "Spam", "[Gmail]/Spam")
                    for sf in spam_folders:
                        try:
                            if _collect_from_folder(sf, check_spam_only=True) and sf != "[Gmail]/Spam":
                                break
                        except Exception:
                            continue
                    _collect_from_folder("INBOX", check_spam_only=False)
                    return new_replies, sent_events
                except Exception as e:
                    err_txt = str(e)
                    err_low = err_txt.lower()
                    if any(tok in err_low for tok in ("authenticationfailed", "invalid credentials", "application-specific password", "535", "web login required")):
                        print(f"[IMAPPoller] Error checking {user}: {err_txt}")
                        try:
                            c_err = get_connection()
                            try:
                                c_err.execute(
                                    "UPDATE email_accounts SET last_error_at = CURRENT_TIMESTAMP, last_error_message = ?, health_status = 'degraded', status = 'auth_required' WHERE id = ?",
                                    (f"IMAP auth failed: {err_txt[:220]}", account.get("id")),
                                )
                                c_err.commit()
                            finally:
                                c_err.close()
                            from core.account_pool import account_pool
                            account_pool.promote_backup_inbox_if_needed(failed_account_id=account.get("id"), reason="imap_auth_failed")
                        except Exception:
                            pass
                        return [], []
                    is_transient = any(tok in err_low for tok in ("timed out", "timeout", "eof", "reset", "handshake", "temporarily", "11001", "getaddrinfo", "name resolution", "10051", "10054", "10060", "10061", "unreachable"))
                    if is_transient and attempt < max_tries:
                        time.sleep(1.5)
                        new_replies = []
                        sent_events = []
                        continue
                    print(f"[IMAPPoller] Error checking {user}: {err_txt}")
                    return [], []
                finally:
                    if mail:
                        try:
                            mail.logout()
                        except Exception:
                            try:
                                mail.close()
                            except Exception:
                                pass
            return new_replies, sent_events

        loop = asyncio.get_event_loop()
        detected_replies, detected_sent_handoffs = await loop.run_in_executor(None, sync_fetch)
        processed_events = []

        conn = get_connection()
        try:
            cursor = conn.cursor()

            for s_ev in detected_sent_handoffs:
                s_mid = s_ev["message_id"]
                if cursor.execute("SELECT id FROM processed_inbox_messages WHERE LOWER(message_id) = LOWER(?)", (s_mid,)).fetchone():
                    continue
                if cursor.execute("SELECT id FROM outreach WHERE LOWER(TRIM(message_id)) = LOWER(TRIM(?))", (s_mid,)).fetchone():
                    continue
                cursor.execute(
                    """
                    INSERT OR IGNORE INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent)
                    VALUES (?, ?, ?, ?, 'HUMAN_GMAIL_SENT')
                    """,
                    (account.get("id"), s_mid, acc_email_low, s_ev["subject"]),
                )
                cursor.execute(
                    """
                    INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, message_id, action_taken, sent_at)
                    VALUES (?, ?, 'email', ?, ?, 99, 'sent', 0, ?, 'HUMAN_GMAIL_SENT', ?)
                    """,
                    (s_ev["lead_id"], account.get("id"), s_ev["subject"], s_ev["body"], s_mid, s_ev["sent_at"]),
                )
                cursor.execute(
                    """
                    UPDATE leads
                    SET human_last_outbound_at = CASE
                        WHEN human_last_outbound_at IS NULL OR human_last_outbound_at < ? THEN ?
                        ELSE human_last_outbound_at
                    END
                    WHERE id = ?
                    """,
                    (s_ev["sent_at"], s_ev["sent_at"], s_ev["lead_id"]),
                )
                conn.commit()
                print(f"[IMAPPoller] ✉️ Synced manual Gmail reply for {s_ev['company_name']} ({s_ev['sent_at']} UTC).")

            for reply in detected_replies:
                from_email = reply["from_email"]

                # 0. INTERNAL PEER WARMUP CHECK ($0 Warmup Pool)
                from core.peer_warmup_engine import peer_warmup_engine
                if peer_warmup_engine.is_peer_account(from_email):
                    msg_id = reply["message_id"]
                    cursor.execute("SELECT id FROM processed_inbox_messages WHERE LOWER(message_id) = LOWER(?)", (msg_id,))
                    if not cursor.fetchone():
                        cursor.execute("""
                        INSERT OR IGNORE INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent)
                        VALUES (?, ?, ?, ?, 'WARMUP_PEER')
                        """, (account.get("id"), msg_id, from_email, reply["subject"]))
                        conn.commit()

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
                subj_low_b = (reply.get("subject") or "").lower()
                is_bounce_daemon = any(daemon in from_email for daemon in ["mailer-daemon", "postmaster", "mail-daemon", "daemon"]) or \
                                   any(fail_word in subj_low_b for fail_word in ["delivery status notification", "delivery failure", "failure notice", "mail delivery failed", "undelivered", "returned to sender", "undeliverable"])

                if is_bounce_daemon:
                    msg_id = reply["message_id"]
                    cursor.execute("SELECT id FROM processed_inbox_messages WHERE LOWER(message_id) = LOWER(?)", (msg_id,))
                    if cursor.fetchone():
                        continue

                    from core.delivery_recovery import handle_delivery_failure

                    body_txt = reply.get("body") or ""
                    priority_chunks = re.findall(
                        r"(?:X-Failed-Recipients|Final-Recipient|Original-Recipient)\s*:[^\r\n]+",
                        body_txt,
                        re.IGNORECASE,
                    )
                    priority_emails = []
                    for ch in priority_chunks:
                        priority_emails.extend(re.findall(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', ch))
                    all_body_emails = re.findall(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', body_txt)
                    found_emails = list(dict.fromkeys(priority_emails + all_body_emails))

                    matched_lead = None
                    for candidate_email in found_emails:
                        cand_clean = candidate_email.lower()
                        if (
                            cand_clean == account.get("email", "").lower()
                            or "google" in cand_clean
                            or "microsoft" in cand_clean
                            or cand_clean.startswith(("mailer-daemon@", "postmaster@", "noreply@", "no-reply@"))
                        ):
                            continue
                        poll_id_match = account.get("id")
                        cursor.execute(
                            """
                            SELECT l.id, l.company_name, l.email
                            FROM leads l
                            WHERE lower(l.email) = ?
                            ORDER BY
                                CASE WHEN EXISTS (
                                    SELECT 1 FROM outreach o
                                    WHERE o.lead_id = l.id AND o.account_id = ? AND o.status = 'sent' AND COALESCE(o.is_warmup, 0) = 0
                                ) THEN 0 ELSE 1 END ASC,
                                CASE WHEN l.assigned_account_id = ? THEN 0 ELSE 1 END ASC,
                                l.id DESC
                            LIMIT 1
                            """,
                            (cand_clean, poll_id_match, poll_id_match),
                        )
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
                        poll_acc_id = account.get("id")
                        outreach_hit = cursor.execute(
                            """
                            SELECT id, account_id, sequence_step
                            FROM outreach
                            WHERE lead_id = ? AND status = 'sent' AND COALESCE(is_warmup, 0) = 0
                            ORDER BY CASE WHEN account_id = ? THEN 0 ELSE 1 END, id DESC
                            LIMIT 1
                            """,
                            (b_lead_id, poll_acc_id),
                        ).fetchone()
                        b_outreach_id = outreach_hit["id"] if outreach_hit else None
                        attributed_acc_id = (outreach_hit["account_id"] if outreach_hit and outreach_hit["account_id"] else poll_acc_id)
                        b_step = int(outreach_hit["sequence_step"]) if outreach_hit and outreach_hit["sequence_step"] else 1

                        rec = handle_delivery_failure(
                            lead_id=b_lead_id,
                            outreach_id=b_outreach_id,
                            account_id=attributed_acc_id,
                            sequence_step=b_step,
                            to_email=b_email,
                            raw_error=body_txt,
                            via_imap=True,
                            conn=conn,
                        )
                        conn.commit()

                        cat = rec.get("category")
                        if cat == "sender_blocked":
                            print(
                                f"[IMAPPoller] 🛡️ Sender Block detected on {account.get('email')} for {b_email} "
                                f"({matched_lead['company_name']}): {rec.get('diag')}. Prospect protected & rerouted={rec.get('rerouted')}."
                            )
                        elif cat == "soft_bounce_temp":
                            print(
                                f"[IMAPPoller] ⏳ Soft deferral for {b_email} ({matched_lead['company_name']}): "
                                f"{rec.get('diag')}. Deferred safely (rerouted={rec.get('rerouted')})."
                            )
                        else:
                            print(
                                f"[IMAPPoller] 🛑 Hard Bounce ({cat}) for {b_email} ({matched_lead['company_name']}): "
                                f"{rec.get('diag')}"
                            )

                        if cat in ("sender_blocked", "recipient_hard_bounce", "domain_dead"):
                            gate_res = account_pool.evaluate_and_protect_account(attributed_acc_id)
                            if gate_res.get("tripped_cooldown"):
                                try:
                                    from core.notifier import notifier
                                    import html as _h
                                    asyncio.ensure_future(
                                        notifier.send_telegram_alert(
                                            f"⚠️ <b>Inbox Protected by HealthGate</b>\n"
                                            f"Inbox <code>{_h.escape(str(account.get('email') or ''))}</code> moved to <b>24h Warmup Rest</b> "
                                            f"due to {cat.replace('_', ' ')} rejections (Blocks 7d: {gate_res['health'].get('blocks_7d', 0)}, "
                                            f"Bounces 7d: {gate_res['health'].get('bounces_7d', 0)}).\n"
                                            f"Pending leads automatically routed to healthy inboxes."
                                        )
                                    )
                                except Exception:
                                    pass

                        loop.run_in_executor(None, _apply_imap_flags, user, pwd, imap_host, reply["mid"], "(\\Seen)")
                    continue

                # 0.6 CALENDLY / CAL.COM / GOOGLE CALENDAR BOOKING CONFIRMATION SYNC
                is_calendar_booking = (from_email in CALENDAR_BOOKING_SENDERS) or (
                    any(d in from_email for d in ("calendly.com", "cal.com"))
                    and any(k in reply.get("subject", "").lower() for k in ("new event", "scheduled", "confirmed", "invitation", "booking"))
                )
                if is_calendar_booking:
                    msg_id = reply["message_id"]
                    if cursor.execute("SELECT id FROM processed_inbox_messages WHERE LOWER(message_id) = LOWER(?)", (msg_id,)).fetchone():
                        continue
                    body_low = reply.get("body", "")
                    cal_emails = re.findall(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+", body_low)
                    cal_lead = None
                    matched_invitee = ""
                    for ce in cal_emails:
                        ce_low = ce.strip().lower()
                        if ce_low == acc_email_low or any(skip_d in ce_low for skip_d in ("calendly.com", "cal.com", "google.com", "noreply", "no-reply", "notifications@")):
                            continue
                        cal_lead = self._resolve_lead_for_inbound(
                            cursor=cursor,
                            account_id=account.get("id"),
                            from_email=ce_low,
                            subject=reply.get("subject", ""),
                            in_reply_to="",
                            references="",
                        )
                        if cal_lead:
                            matched_invitee = ce_low
                            break
                    if not cal_lead:
                        # Fallback match by decision maker / company name words inside calendar invitee body
                        cand_rows = cursor.execute(
                            "SELECT * FROM leads WHERE assigned_account_id = ? AND status IN ('contacted', 'replied', 'hot_deal_in_progress') ORDER BY id DESC LIMIT 120",
                            (account.get("id"),),
                        ).fetchall()
                        blob_cal = f"{reply.get('subject', '')} {body_low}".lower()
                        for r in cand_rows:
                            rd = dict(r)
                            dm_txt = (rd.get("decision_maker") or "").strip().lower()
                            co_txt = (rd.get("company_name") or "").strip().lower()
                            if (dm_txt and dm_txt not in ("owner", "team", "unknown") and len(dm_txt) >= 5 and dm_txt in blob_cal) or (len(co_txt) >= 6 and co_txt in blob_cal):
                                cal_lead = rd
                                break
                    if not cal_lead:
                        cursor.execute(
                            "INSERT OR IGNORE INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent) VALUES (?, ?, ?, ?, 'CALENDLY_UNMATCHED')",
                            (account.get("id"), msg_id, from_email, reply.get("subject", "")),
                        )
                        conn.commit()
                        continue
                    if cal_lead:
                        cursor.execute(
                            "INSERT OR IGNORE INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent) VALUES (?, ?, ?, ?, 'CALENDLY_BOOKED')",
                            (account.get("id"), msg_id, matched_invitee or from_email, reply.get("subject", "")),
                        )
                        cursor.execute("UPDATE leads SET status = 'meeting_booked', human_handoff = 1 WHERE id = ?", (cal_lead["id"],))
                        cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (cal_lead["id"],))
                        cursor.execute(
                            """
                            INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, message_id, reply_snippet, action_taken, sent_at)
                            VALUES (?, ?, 'email', ?, '', 99, 'replied', 0, ?, ?, 'CALENDLY_BOOKED', CURRENT_TIMESTAMP)
                            """,
                            (cal_lead["id"], account.get("id"), reply.get("subject", "Calendly Event"), msg_id, reply.get("body", "")[:600]),
                        )
                        conn.commit()
                        if reply.get("folder") == "INBOX":
                            loop.run_in_executor(None, _apply_imap_flags, user, pwd, imap_host, reply["mid"], "(\\Seen)")
                        try:
                            from core.notifier import notifier
                            await notifier.dispatch_hot_lead_alert(
                                company_name=cal_lead.get("company_name", "Prospective Client"),
                                prospect_email=matched_invitee or cal_lead.get("email", ""),
                                intent="MEETING_READY",
                                prospect_reply=f"Calendly Confirmation: {reply.get('subject', '')}\n{reply.get('body', '')[:300]}",
                                recommended_reply="",
                                website=cal_lead.get("website", ""),
                                location=cal_lead.get("location", ""),
                                inbox_email=account.get("email", ""),
                                conversation_summary="Meeting auto-booked via Calendly notification; all automated outreach paused for personal handoff.",
                                dedup_key=f"cal_{msg_id}",
                                auto_replied=False,
                            )
                        except Exception:
                            pass
                        processed_events.append({
                            "lead_id": cal_lead["id"],
                            "company_name": cal_lead.get("company_name", ""),
                            "from_email": matched_invitee or from_email,
                            "subject": reply.get("subject", ""),
                            "body": reply.get("body", "")[:200],
                            "intent": "CALENDLY_BOOKED",
                            "suggested_response": "",
                        })
                        print(f"[IMAPPoller] 📅 Calendly booking auto-synced for {cal_lead.get('company_name')} ({matched_invitee}).")
                    continue

                # 1. PERSONAL INBOX SAFETY CHECK
                lead = self._resolve_lead_for_inbound(
                    cursor=cursor,
                    account_id=account.get("id"),
                    from_email=from_email,
                    subject=reply.get("subject", ""),
                    in_reply_to=reply.get("in_reply_to", ""),
                    references=reply.get("references", ""),
                )

                if not lead:
                    continue

                msg_id = reply["message_id"]

                cursor.execute("SELECT id FROM processed_inbox_messages WHERE LOWER(message_id) = LOWER(?)", (msg_id,))
                if cursor.fetchone():
                    continue

                from database import is_email_suppressed
                if is_email_suppressed(from_email) or is_email_suppressed(lead.get("email", "")):
                    cursor.execute(
                        """
                        INSERT OR IGNORE INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent)
                        VALUES (?, ?, ?, ?, 'UNSUBSCRIBE')
                        """,
                        (account.get("id"), msg_id, from_email, reply["subject"]),
                    )
                    conn.commit()
                    if reply.get("folder") == "INBOX":
                        loop.run_in_executor(None, _apply_imap_flags, user, pwd, imap_host, reply["mid"], "(\\Seen)")
                    continue

                from core.reply_agent import is_helpdesk_auto_ack, is_out_of_office_reply
                if is_helpdesk_auto_ack(reply.get("body", ""), from_email=from_email, subject=reply.get("subject", "")):
                    cursor.execute(
                        """
                        INSERT OR IGNORE INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent)
                        VALUES (?, ?, ?, ?, 'AUTO_TICKET_ACK')
                        """,
                        (account.get("id"), msg_id, from_email, reply["subject"]),
                    )
                    cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead["id"],))
                    if (lead.get("status") or "").lower() not in ("hot_deal_in_progress", "meeting_booked", "call_booked", "won") and int(lead.get("human_handoff") or 0) == 0:
                        cursor.execute("UPDATE leads SET status = 'completed_no_reply', human_handoff = 0 WHERE id = ?", (lead["id"],))
                    conn.commit()
                    if reply.get("folder") == "INBOX":
                        loop.run_in_executor(None, _apply_imap_flags, user, pwd, imap_host, reply["mid"], "(\\Seen)")
                    print(f"[IMAPPoller] 🎫 Helpdesk ticket auto-receipt suppressed cleanly for {lead.get('company_name')} ({from_email}).")
                    continue

                if is_out_of_office_reply(reply.get("body", ""), subject=reply.get("subject", "")):
                    cursor.execute(
                        """
                        INSERT OR IGNORE INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent)
                        VALUES (?, ?, ?, ?, 'OUT_OF_OFFICE')
                        """,
                        (account.get("id"), msg_id, from_email, reply["subject"]),
                    )
                    cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead["id"],))
                    if (lead.get("status") or "").lower() not in ("hot_deal_in_progress", "meeting_booked", "call_booked", "won") and int(lead.get("human_handoff") or 0) == 0:
                        cursor.execute("UPDATE leads SET status = 'out_of_office', human_handoff = 0 WHERE id = ?", (lead["id"],))
                    conn.commit()
                    if reply.get("folder") == "INBOX":
                        loop.run_in_executor(None, _apply_imap_flags, user, pwd, imap_host, reply["mid"], "(\\Seen)")
                    print(f"[IMAPPoller] ✈️ Out-of-Office auto-reply suppressed cleanly for {lead.get('company_name')} ({from_email}).")
                    continue

                if int(lead.get("human_handoff") or 0) == 1:
                    cursor.execute(
                        """
                        INSERT OR IGNORE INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent)
                        VALUES (?, ?, ?, ?, 'HUMAN_HANDOFF')
                        """,
                        (account.get("id"), msg_id, from_email, reply["subject"]),
                    )
                    cursor.execute(
                        """
                        INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, message_id, reply_snippet, action_taken, sent_at)
                        VALUES (?, ?, 'email', ?, '', 99, 'replied', 0, ?, ?, 'HUMAN_HANDOFF_INBOUND', CURRENT_TIMESTAMP)
                        """,
                        (lead["id"], account.get("id"), reply.get("subject", ""), msg_id, reply.get("body", "")),
                    )
                    cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead["id"],))
                    # Prospect replied on a human-handoff thread: unlock a fresh 5-touch human reminder cycle
                    cursor.execute(
                        """
                        UPDATE leads
                        SET human_followup_count = 0,
                            human_last_nudge_at = NULL,
                            human_last_outbound_at = NULL
                        WHERE id = ?
                        """,
                        (lead["id"],),
                    )
                    conn.commit()
                    try:
                        from core.notifier import notifier
                        notifier.clear_dedup_prefix(f"human_fup_{lead['id']}_")
                    except Exception:
                        pass
                    if reply.get("folder") == "INBOX":
                        loop.run_in_executor(None, _apply_imap_flags, user, pwd, imap_host, reply["mid"], "(\\Seen)")
                    try:
                        from core.notifier import notifier
                        await notifier.dispatch_hot_lead_alert(
                            company_name=lead.get("company_name", "Prospective Client"),
                            prospect_email=from_email,
                            intent="NEEDS_HUMAN_REVIEW",
                            prospect_reply=reply.get("body", "")[:500],
                            recommended_reply="",
                            website=lead.get("website", ""),
                            location=lead.get("location", ""),
                            inbox_email=account.get("email", ""),
                            conversation_summary="Human handoff active — agent stayed completely silent so you can reply 1-on-1.",
                            dedup_key=f"human_{msg_id}",
                            auto_replied=False,
                        )
                    except Exception:
                        pass
                    processed_events.append({
                        "lead_id": lead["id"],
                        "company_name": lead.get("company_name", ""),
                        "from_email": from_email,
                        "subject": reply["subject"],
                        "body": reply["body"][:200],
                        "intent": "HUMAN_HANDOFF",
                        "suggested_response": "",
                    })
                    print(f"[IMAPPoller] 🙋 Human-handoff reply received from {lead.get('company_name')} ({from_email}); agent stayed silent.")
                    continue

                cursor.execute("""
                INSERT OR IGNORE INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent)
                VALUES (?, ?, ?, ?, ?)
                """, (account.get("id"), msg_id, from_email, reply["subject"], "PENDING"))
                conn.commit()

                lead_id = lead["id"]
                company = lead["company_name"]
                print(f"[IMAPPoller] 🚨 NEW OUTREACH REPLY DETECTED from {company} ({from_email} -> {account.get('email')})!")

                cursor.execute("""
                UPDATE outreach 
                SET status = 'cancelled' 
                WHERE lead_id = ? AND status = 'drafted'
                """, (lead_id,))
                conn.commit()
                conn.close()
                conn = None

                try:
                    analysis = await reply_agent.analyze_and_respond(
                        lead_id,
                        reply["body"],
                        receiving_inbox=account.get("email", ""),
                        message_id=msg_id,
                        reply_from_email=from_email,
                        reply_date=reply.get("date", ""),
                        reply_subject=reply.get("subject", ""),
                        reply_from_name=reply.get("from_name", ""),
                    )
                    detected_intent = analysis.get("intent", "QUESTION")
                except Exception as err:
                    print(f"[IMAPPoller] ReplyAgent analysis error for lead {lead_id}: {err}")
                    analysis = {"intent": "NEEDS_HUMAN_REVIEW", "recommended_response": ""}
                    detected_intent = "NEEDS_HUMAN_REVIEW"

                conn = get_connection()
                cursor = conn.cursor()
                cursor.execute(
                    "UPDATE processed_inbox_messages SET detected_intent = ? WHERE LOWER(message_id) = LOWER(?)",
                    (detected_intent, msg_id),
                )
                conn.commit()

                processed_events.append({
                    "lead_id": lead_id,
                    "company_name": company,
                    "from_email": from_email,
                    "subject": reply["subject"],
                    "body": reply["body"][:200],
                    "intent": detected_intent,
                    "suggested_response": analysis.get("recommended_response") or analysis.get("suggested_response", ""),
                })
        finally:
            if conn is not None:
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
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM email_accounts WHERE status IN ('active', 'warmup_only')")
                accounts = [dict(r) for r in cursor.fetchall()]
            finally:
                conn.close()

            if not accounts:
                return {"accounts_checked": 0, "new_replies_found": 0, "replies": []}

            # Dynamic bounded concurrency: scales from 4 (small pools) up to 64 (3,334+ accounts / 100k+ daily fleets)
            sem_limit = max(4, min(64, max(4, len(accounts) // 8)))
            sem = asyncio.Semaphore(sem_limit)

            async def sem_poll(idx: int, acc: Dict[str, Any]):
                async with sem:
                    if idx > 0:
                        await asyncio.sleep(0.03 * (idx % sem_limit))
                    try:
                        return await asyncio.wait_for(self.poll_account(acc), timeout=18.0)
                    except asyncio.TimeoutError:
                        return []

            results = await asyncio.gather(*[sem_poll(i, acc) for i, acc in enumerate(accounts)], return_exceptions=True)
            self._last_poll_mono = time.monotonic()

            all_replies = []
            for res in results:
                if isinstance(res, list):
                    all_replies.extend(res)

            # Immediately surface any newly flagged auth_required accounts (once per 12h per inbox)
            try:
                polled_ids = [int(a["id"]) for a in accounts if a.get("id")]
                if polled_ids:
                    c_chk = get_connection()
                    try:
                        ph = ",".join("?" for _ in polled_ids)
                        newly_auth = c_chk.execute(
                            f"SELECT id, email, COALESCE(last_error_message,'') as err FROM email_accounts WHERE id IN ({ph}) AND status = 'auth_required'",
                            polled_ids,
                        ).fetchall()
                    finally:
                        c_chk.close()
                    if newly_auth:
                        from core.notifier import notifier as _ntf
                        for row in newly_auth:
                            await _ntf.send_telegram_alert(
                                f"⚠️ <b>Inbox Auth Required (IMAP):</b> <code>{row['email']}</code>\n"
                                f"<code>{str(row['err'])[:180]}</code>",
                                dedup_key=f"auth_req_{row['id']}",
                                dedup_hours=12,
                            )
            except Exception:
                pass

            return {
                "accounts_checked": len(accounts),
                "new_replies_found": len(all_replies),
                "replies": all_replies
            }

imap_poller = IMAPPoller()

