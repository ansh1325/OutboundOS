import asyncio
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlparse

from database import (
    add_to_suppression_list,
    get_connection,
    get_system_state,
    is_email_suppressed,
    remove_from_suppression_list,
    set_system_state,
)

MAJOR_WEBMAIL_DOMAINS: Set[str] = {
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "outlook.com",
    "hotmail.com",
    "live.com",
    "icloud.com",
    "me.com",
    "aol.com",
}

MAX_BLOCK_RETRIES_PER_STEP = 2
MAX_DEFERRED_RETRIES_PER_STEP = 2

_DIAG_PATTERN = re.compile(
    r"(?:Diagnostic-Code:[^\r\n]+|(?:55[0-9]|552|45[012]|421)\s+(?:\d\.\d\.\d+\s+)?[^\r\n]{6,180}|https://support\.google\.com/mail/answer/69585)",
    re.IGNORECASE,
)


def extract_dsn_diagnostic(raw_text: str, fallback: str = "Mailer-daemon delivery failure") -> str:
    """Extracts a concise, high-signal single-line SMTP/DSN diagnostic snippet."""
    txt = (raw_text or "").strip()
    if not txt:
        return fallback
    m_diag = re.search(r"Diagnostic-Code:\s*[^\r\n]+", txt, re.IGNORECASE)
    if m_diag:
        line = re.sub(r"\s+", " ", m_diag.group(0)).strip()
        if "69585" in txt and "69585" not in line:
            line = f"{line} (support.google.com/mail/answer/69585)"
        return line[:220]
    m_code = _DIAG_PATTERN.search(txt)
    if m_code:
        line = re.sub(r"\s+", " ", m_code.group(0)).strip()
        if "69585" in txt and "69585" not in line:
            line = f"{line} (support.google.com/mail/answer/69585)"
        return line[:220]
    first_nonempty = next((ln.strip() for ln in txt.splitlines() if ln.strip()), fallback)
    return re.sub(r"\s+", " ", first_nonempty)[:220]


def classify_delivery_failure(error_or_dsn_text: str, via_imap: bool = False) -> Dict[str, Any]:
    """
    Separates delivery failures into five actionable categories so sender blocks and
    temporary deferrals never permanently suppress valid prospect emails:
      - soft_bounce_temp: 552 OverQuota / mailbox full / 4xx temporary deferral
      - transient_network: local DNS/socket timeout (never returned IMAP mailer-daemon DSNs)
      - domain_dead: NXDOMAIN / Host not found / Null MX / unreachable recipient domain
      - recipient_hard_bounce: 550 5.1.1 user unknown / 5.2.1 disabled / 5.4.1 denied
      - sender_blocked: Google 69585 / 550 5.7.1 / 554 / spam or sender policy rejection
    """
    low = (error_or_dsn_text or "").lower()

    is_sender_quota_limit = any(
        tok in low
        for tok in (
            "daily user sending limit",
            "sending limit exceeded",
            "5.4.5",
            "too many messages",
            "rate limit exceeded",
        )
    )
    if is_sender_quota_limit:
        return {
            "category": "sender_quota_limit",
            "reason": "sender_daily_limit",
            "retry_hours": 20,
            "is_mailbox_full": False,
            "should_rescue_alt_email": False,
        }

    # Explicit temporary delay notices inside returned IMAP DSNs
    if via_imap and any(tok in low for tok in ("action: delayed", "delivery incomplete", "will keep trying")):
        return {
            "category": "soft_bounce_temp",
            "reason": "temp_deferred_4xx",
            "retry_hours": 24,
            "is_mailbox_full": False,
            "should_rescue_alt_email": False,
        }

    # 1. Transient local network / DNS hiccups (ONLY when raised locally, NOT exhausted IMAP DSNs)
    if (not via_imap) and any(
        tok in low
        for tok in (
            "getaddrinfo",
            "11001",
            "10051",
            "10054",
            "10060",
            "10061",
            "timed out",
            "timeout",
            "lifetimetimeout",
            "nonameservers",
            "connection refused",
            "network unreachable",
            "temporary failure in name resolution",
            "dns_transient_",
        )
    ):
        return {
            "category": "transient_network",
            "reason": "transient_network",
            "retry_hours": 1,
            "is_mailbox_full": False,
            "should_rescue_alt_email": False,
        }

    # 2. Dead domain / non-existent DNS / Null MX / exhausted unreachable MX DSN
    if any(
        tok in low
        for tok in (
            "nxdomain",
            "host or domain name not found",
            "name service error",
            "dns type 'mx' lookup",
            "no mx record",
            "null mx",
            "null_or_parked_mx",
            "domain does not exist",
            "unrouteable address",
            "pre-flight mx verification failed",
            "dns_nxdomain",
            "dns_noanswer",
        )
    ) or (via_imap and any(tok in low for tok in ("did not accept our requests to connect", "connection refused", "timed out"))):
        return {
            "category": "domain_dead",
            "reason": "domain_dead_mx",
            "retry_hours": 0,
            "is_mailbox_full": False,
            "should_rescue_alt_email": False,
        }

    # 3. Soft bounces: full recipient mailbox OR explicit 4xx temporary deferral
    is_mailbox_full = any(
        tok in low
        for tok in (
            "552 5.2.2",
            "5.2.2",
            "overquot",
            "over quota",
            "out of storage",
            "mailbox is full",
            "mailbox full",
            "inode limit exceeded",
            "blocks limit exceeded",
            "storage limit",
            "quota exceeded",
        )
    )
    if is_mailbox_full:
        return {
            "category": "soft_bounce_temp",
            "reason": "recipient_mailbox_full",
            "retry_hours": 72,
            "is_mailbox_full": True,
            "should_rescue_alt_email": True,
        }

    # Check hard 5xx recipient markers first so stray digits in queue headers never downgrade a 550 bounce
    has_explicit_5xx_hard = any(
        tok in low for tok in ("5.1.1", "5.1.0", "5.1.10", "5.2.1", "5.4.1", "550 ", "550-", "551 ", "553 ", "554 ")
    )
    is_temp_4xx = (not has_explicit_5xx_hard) and (
        bool(re.search(r"(?:^|\s|;|smtp;\s*)(?:421|450|451|452|4\.[247]\.\d+)(?:\s|$|;)", low))
        or any(
            tok in low
            for tok in (
                "unable to verify user",
                "temporarily deferred",
                "try again later",
                "greylist",
                "delivery incomplete",
                "temp fail",
            )
        )
    )
    if is_temp_4xx:
        return {
            "category": "soft_bounce_temp",
            "reason": "temp_deferred_4xx",
            "retry_hours": 24,
            "is_mailbox_full": False,
            "should_rescue_alt_email": False,
        }

    # 4. Specific recipient mailbox non-existent (checked BEFORE sender_blocked so
    #    "550 5.1.1 Recipient address rejected: User unknown" counts as dead recipient!)
    if any(
        tok in low
        for tok in (
            "5.1.1",
            "5.1.0",
            "5.1.10",
            "5.2.1",
            "5.4.1",
            "user unknown",
            "no such user",
            "does not exist",
            "unknown user",
            "invalid recipient",
            "recipient address rejected",
            "mailbox not found",
            "mailbox unavailable",
            "mailbox disabled",
            "bad destination",
            "no mailbox here",
            "account disabled",
            "no such recipient",
            "address could not be found",
            "relaying denied",
            "relay access denied",
            "relay not permitted",
            "550 5.4.1 access denied",
            "smtp_rcpt_",
        )
    ):
        return {
            "category": "recipient_hard_bounce",
            "reason": "recipient_user_unknown",
            "retry_hours": 0,
            "is_mailbox_full": False,
            "should_rescue_alt_email": True,
        }

    # 4b. Recipient-side firewall/forwarding/group/tenant policy rejections (never retry with another inbox)
    is_google_sender_69585 = "69585" in low or any(tok in low for tok in ("spf", "dkim", "dmarc", "sender reputation", "poor reputation"))
    is_recipient_policy_reject = any(
        tok in low
        for tok in (
            "5.7.133",
            "sendernotauthenticatedforgroup",
            "not authenticated when sending to this group",
            "5.4.300",
            "no mail-enabled subscriptions",
            "configured in a hosted tenant",
            "5.7.520",
            "external forwarding",
            "does not allow external forwarding",
            "organization does not allow",
            "client host rejected",
            "service unavailable",
            "rejected by recipient",
            "recipient rejected",
            "policy rejection",
            "barracuda",
            "proofpoint",
            "mimecast",
        )
    ) or ((not is_google_sender_69585) and any(tok in low for tok in ("550 5.7", "554 5.7", "5.7.1")) and any(tok in low for tok in ("access denied", "not authorized", "rejected", "blocked", "denied")))
    if is_recipient_policy_reject:
        return {
            "category": "recipient_hard_bounce",
            "reason": "recipient_policy_blocked",
            "retry_hours": 0,
            "is_mailbox_full": False,
            "should_rescue_alt_email": False,
        }

    # 5. Sender reputation / policy / spam filter blocks (prospect mailbox IS valid)
    if any(
        tok in low
        for tok in (
            "69585",
            "5.7.1",
            "5.7.0",
            "5.7.23",
            "5.7.26",
            "550 5.7",
            "554",
            "message rejected",
            "spam detected",
            "identified as spam",
            "classified as spam",
            "considered spam",
            "looks like spam",
            "suspicious activity",
            "sender reputation",
            "poor reputation",
            "blacklist",
            "blocklist",
            "spamhaus",
            "barracuda",
            "proofpoint",
            "mimecast",
            "policy violation",
            "rejected due to",
            "policy rejection",
            "blocked",
            "denied",
            "unsolicited",
            "dmarc",
            "dkim",
        )
    ):
        return {
            "category": "sender_blocked",
            "reason": "sender_blocked",
            "retry_hours": 4,
            "is_mailbox_full": False,
            "should_rescue_alt_email": False,
        }

    # 6. Fallback hard bounce
    return {
        "category": "recipient_hard_bounce",
        "reason": "hard_bounce_generic",
        "retry_hours": 0,
        "is_mailbox_full": False,
        "should_rescue_alt_email": True,
    }


def _bump_recovery_counter(state_key: str, delta: int = 1, conn=None):
    if delta <= 0:
        return
    try:
        if conn is not None:
            cur = conn.cursor()
            row = cur.execute("SELECT value FROM system_state WHERE key = ?", (state_key,)).fetchone()
            curr = int((row["value"] if row else 0) or 0)
            cur.execute(
                "INSERT OR REPLACE INTO system_state (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
                (state_key, str(curr + delta)),
            )
            return
        curr = int(get_system_state(state_key, "0") or 0)
        set_system_state(state_key, str(curr + delta))
    except Exception:
        pass


def get_blocked_account_ids_for_lead(lead_id: int, sequence_step: Optional[int] = None, conn=None) -> Set[int]:
    """Returns sender account_ids that already suffered a block/deferral for this lead."""
    close_conn = conn is None
    if conn is None:
        conn = get_connection()
    try:
        cur = conn.cursor()
        if sequence_step is not None:
            rows = cur.execute(
                """
                SELECT DISTINCT account_id FROM outreach
                WHERE lead_id = ? AND sequence_step = ? AND account_id IS NOT NULL
                  AND status IN ('blocked', 'deferred')
                """,
                (lead_id, sequence_step),
            ).fetchall()
        else:
            rows = cur.execute(
                """
                SELECT DISTINCT account_id FROM outreach
                WHERE lead_id = ? AND account_id IS NOT NULL
                  AND status IN ('blocked', 'deferred')
                """,
                (lead_id,),
            ).fetchall()
        return {int(r["account_id"]) for r in rows if r["account_id"] is not None}
    finally:
        if close_conn:
            conn.close()


def handle_delivery_failure(
    lead_id: int,
    outreach_id: Optional[int],
    account_id: Optional[int],
    sequence_step: int,
    to_email: str,
    raw_error: str,
    via_imap: bool = False,
    is_preflight: bool = False,
    conn=None,
) -> Dict[str, Any]:
    """
    Unified delivery failure handler for both live SMTP errors and async IMAP DSNs.
    Returns dict with keys: category, reason, diag, suppressed, rerouted, account_id, lead_status.
    """
    cls = classify_delivery_failure(raw_error, via_imap=via_imap)
    category = cls["category"]
    diag = extract_dsn_diagnostic(raw_error, fallback=cls["reason"])

    close_conn = conn is None
    if conn is None:
        conn = get_connection()

    try:
        cur = conn.cursor()
        cur.execute("SELECT id, campaign_id, email, company_name, status, COALESCE(human_handoff, 0) AS human_handoff FROM leads WHERE id = ? LIMIT 1", (lead_id,))
        lead_row = cur.fetchone()
        if not lead_row:
            return {"category": category, "reason": cls["reason"], "diag": diag, "suppressed": False, "rerouted": False}

        lead_dict = dict(lead_row)
        target_email = (to_email or lead_dict.get("email") or "").strip().lower()
        step = int(sequence_step or 1)
        is_protected_deal = (
            int(lead_dict.get("human_handoff") or 0) == 1
            or (lead_dict.get("status") or "") in ("won", "meeting_booked", "hot_deal_in_progress", "trial_active")
        )

        outreach_row = None
        if outreach_id:
            r_o = cur.execute("SELECT * FROM outreach WHERE id = ? LIMIT 1", (outreach_id,)).fetchone()
            outreach_row = dict(r_o) if r_o else None

        prior_sent = cur.execute(
            """
            SELECT COUNT(*) AS c FROM outreach
            WHERE lead_id = ? AND status = 'sent' AND COALESCE(is_warmup, 0) = 0
              AND (? IS NULL OR id != ?)
            """,
            (lead_id, outreach_id, outreach_id),
        ).fetchone()["c"]

        if category == "sender_blocked":
            if outreach_id:
                cur.execute(
                    """
                    UPDATE outreach
                    SET status = 'blocked',
                        account_id = COALESCE(account_id, ?),
                        sent_at = COALESCE(sent_at, CURRENT_TIMESTAMP),
                        error_message = ?
                    WHERE id = ?
                    """,
                    (account_id, diag, outreach_id),
                )
            elif is_protected_deal:
                cur.execute(
                    """
                    INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, error_message, sent_at)
                    VALUES (?, ?, 'email', ?, '', ?, 'blocked', ?, CURRENT_TIMESTAMP)
                    """,
                    (lead_id, account_id, (outreach_row or {}).get("subject") or "delivery failure", step, diag),
                )

            if is_protected_deal:
                if close_conn:
                    conn.commit()
                return {
                    "category": category,
                    "reason": cls["reason"],
                    "diag": diag,
                    "suppressed": False,
                    "rerouted": False,
                    "account_id": account_id,
                    "lead_status": lead_dict.get("status"),
                }

            total_blocked = cur.execute(
                "SELECT COUNT(*) AS c FROM outreach WHERE lead_id = ? AND status = 'blocked'",
                (lead_id,),
            ).fetchone()["c"]
            is_suppressed_now = bool(
                target_email
                and cur.execute("SELECT 1 FROM suppression_list WHERE LOWER(email) = LOWER(?)", (target_email,)).fetchone()
            )

            rerouted = False
            if total_blocked < MAX_BLOCK_RETRIES_PER_STEP and not is_suppressed_now:
                retry_expr = f"+{int(cls.get('retry_hours') or 4)} hours"
                if prior_sent > 0 and step >= 2:
                    new_lead_status = "contacted"
                    cur.execute(
                        "UPDATE leads SET status = 'contacted', assigned_account_id = NULL WHERE id = ?",
                        (lead_id,),
                    )
                    # Replace any pending/cancelled copy for this step with a clean reroute draft
                    cur.execute(
                        "DELETE FROM outreach WHERE lead_id = ? AND sequence_step = ? AND status = 'drafted'",
                        (lead_id, step),
                    )
                    cur.execute(
                        """
                        INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, action_taken, retry_after)
                        VALUES (?, 'email', ?, '', ?, 'drafted', 'REROUTE_AFTER_BLOCK', datetime('now', ?))
                        """,
                        (
                            lead_id,
                            (outreach_row or {}).get("subject") or f"Re: {lead_dict.get('company_name') or 'quick question'}",
                            step,
                            retry_expr,
                        ),
                    )
                else:
                    new_lead_status = "ready_for_outreach"
                    cur.execute(
                        "UPDATE leads SET status = 'ready_for_outreach', assigned_account_id = NULL WHERE id = ?",
                        (lead_id,),
                    )
                    cur.execute(
                        "DELETE FROM outreach WHERE lead_id = ? AND sequence_step = 1 AND status = 'drafted'",
                        (lead_id,),
                    )
                    cur.execute(
                        """
                        INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, action_taken, angle_tag, retry_after)
                        VALUES (?, 'email', ?, ?, 1, 'drafted', 'REROUTE_AFTER_BLOCK', ?, datetime('now', ?))
                        """,
                        (
                            lead_id,
                            (outreach_row or {}).get("subject") or f"question for {lead_dict.get('company_name') or 'your team'}",
                            (outreach_row or {}).get("body") or "",
                            (outreach_row or {}).get("angle_tag") or "",
                            retry_expr,
                        ),
                    )
                rerouted = True
                _bump_recovery_counter("recovery_blocks_rerouted", 1, conn=conn)
            else:
                new_lead_status = "completed_no_reply" if prior_sent > 0 else "blocked_delivery"
                if target_email:
                    add_to_suppression_list(target_email, reason="repeated_delivery_blocks", conn=conn)
                cur.execute(
                    "UPDATE leads SET status = ?, assigned_account_id = NULL WHERE id = ?",
                    (new_lead_status, lead_id),
                )
                cur.execute(
                    "UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'",
                    (lead_id,),
                )

            if close_conn:
                conn.commit()
            return {
                "category": category,
                "reason": cls["reason"],
                "diag": diag,
                "suppressed": False,
                "rerouted": rerouted,
                "account_id": account_id,
                "lead_status": new_lead_status,
            }

        if category == "soft_bounce_temp":
            if outreach_id:
                cur.execute(
                    """
                    UPDATE outreach
                    SET status = 'deferred',
                        account_id = COALESCE(account_id, ?),
                        sent_at = COALESCE(sent_at, CURRENT_TIMESTAMP),
                        error_message = ?
                    WHERE id = ?
                    """,
                    (account_id, diag, outreach_id),
                )
            if is_protected_deal:
                if close_conn:
                    conn.commit()
                return {
                    "category": category,
                    "reason": cls["reason"],
                    "diag": diag,
                    "suppressed": False,
                    "rerouted": False,
                    "account_id": account_id,
                    "lead_status": lead_dict.get("status"),
                }
            total_deferred = cur.execute(
                "SELECT COUNT(*) AS c FROM outreach WHERE lead_id = ? AND sequence_step = ? AND status = 'deferred'",
                (lead_id, step),
            ).fetchone()["c"]

            if total_deferred < MAX_DEFERRED_RETRIES_PER_STEP:
                retry_expr = f"+{int(cls.get('retry_hours') or 24)} hours"
                new_lead_status = "contacted" if (prior_sent > 0 and step >= 2) else "ready_for_outreach"
                cur.execute(
                    """
                    UPDATE leads
                    SET status = ?,
                        assigned_account_id = NULL,
                        rescue_attempted_at = CASE WHEN ? = 1 THEN NULL ELSE rescue_attempted_at END
                    WHERE id = ?
                    """,
                    (new_lead_status, 1 if cls.get("is_mailbox_full") else 0, lead_id),
                )
                cur.execute(
                    "DELETE FROM outreach WHERE lead_id = ? AND sequence_step = ? AND status = 'drafted'",
                    (lead_id, step),
                )
                cur.execute(
                    """
                    INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, action_taken, angle_tag, retry_after)
                    VALUES (?, 'email', ?, ?, ?, 'drafted', 'DEFERRED_RETRY', ?, datetime('now', ?))
                    """,
                    (
                        lead_id,
                        (outreach_row or {}).get("subject") or f"question for {lead_dict.get('company_name') or 'your team'}",
                        "" if step >= 2 else ((outreach_row or {}).get("body") or ""),
                        step,
                        (outreach_row or {}).get("angle_tag") or "",
                        retry_expr,
                    ),
                )
                _bump_recovery_counter("recovery_soft_deferred", 1, conn=conn)
                if close_conn:
                    conn.commit()
                return {
                    "category": category,
                    "reason": cls["reason"],
                    "diag": diag,
                    "suppressed": False,
                    "rerouted": True,
                    "account_id": account_id,
                    "lead_status": new_lead_status,
                }
            # Exhausted soft bounce retries -> promote cleanly to hard bounce + suppression
            sup_reason = "repeated_soft_bounce_exhausted"
            add_to_suppression_list(target_email, reason=sup_reason, conn=conn)
            if outreach_id:
                cur.execute("UPDATE outreach SET status = 'bounced' WHERE id = ?", (outreach_id,))
            if not is_protected_deal:
                cur.execute("UPDATE leads SET status = 'bounced' WHERE id = ?", (lead_id,))
            cur.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,))
            if close_conn:
                conn.commit()
            return {
                "category": "recipient_hard_bounce",
                "reason": sup_reason,
                "diag": diag,
                "suppressed": True,
                "rerouted": False,
                "account_id": account_id,
                "lead_status": "bounced",
            }

        if category == "transient_network":
            if outreach_id:
                cur.execute(
                    """
                    UPDATE outreach
                    SET status = 'drafted',
                        retry_after = datetime('now', '+30 minutes'),
                        error_message = ?
                    WHERE id = ? AND status = 'drafted'
                    """,
                    (diag, outreach_id),
                )
            if close_conn:
                conn.commit()
            return {
                "category": category,
                "reason": cls["reason"],
                "diag": diag,
                "suppressed": False,
                "rerouted": True,
                "account_id": None,
                "lead_status": lead_dict.get("status"),
            }

        if category == "sender_quota_limit":
            if outreach_id:
                cur.execute(
                    """
                    UPDATE outreach
                    SET status = 'blocked',
                        account_id = COALESCE(account_id, ?),
                        sent_at = COALESCE(sent_at, CURRENT_TIMESTAMP),
                        error_message = ?
                    WHERE id = ?
                    """,
                    (account_id, diag, outreach_id),
                )
            elif is_protected_deal:
                cur.execute(
                    """
                    INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, error_message, sent_at)
                    VALUES (?, ?, 'email', ?, '', ?, 'blocked', ?, CURRENT_TIMESTAMP)
                    """,
                    (lead_id, account_id, (outreach_row or {}).get("subject") or "delivery quota limit", step, diag),
                )
            if is_protected_deal:
                if close_conn:
                    conn.commit()
                return {
                    "category": category,
                    "reason": cls["reason"],
                    "diag": diag,
                    "suppressed": False,
                    "rerouted": False,
                    "account_id": account_id,
                    "lead_status": lead_dict.get("status"),
                }
            new_lead_status = "contacted" if (prior_sent > 0 and step >= 2) else "ready_for_outreach"
            cur.execute("UPDATE leads SET status = ?, assigned_account_id = NULL WHERE id = ?", (new_lead_status, lead_id))
            cur.execute("DELETE FROM outreach WHERE lead_id = ? AND sequence_step = ? AND status = 'drafted'", (lead_id, step))
            cur.execute(
                """
                INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, action_taken, retry_after)
                VALUES (?, 'email', ?, ?, ?, 'drafted', 'REROUTE_AFTER_QUOTA', datetime('now', '+4 hours'))
                """,
                (
                    lead_id,
                    (outreach_row or {}).get("subject") or f"Re: {lead_dict.get('company_name') or 'quick question'}",
                    "" if step >= 2 else ((outreach_row or {}).get("body") or ""),
                    step,
                ),
            )
            if close_conn:
                conn.commit()
            return {
                "category": category,
                "reason": cls["reason"],
                "diag": diag,
                "suppressed": False,
                "rerouted": True,
                "account_id": account_id,
                "lead_status": new_lead_status,
            }

        # recipient_hard_bounce OR domain_dead
        if category == "domain_dead":
            sup_reason = "preflight_mx_failed" if is_preflight else "domain_dead_mx"
        else:
            sup_reason = "preflight_mx_failed" if is_preflight else ("imap_bounce_daemon" if via_imap else "smtp_hard_bounce")

        if target_email:
            add_to_suppression_list(target_email, reason=sup_reason, conn=conn)

        if outreach_id:
            if is_preflight:
                # Never blame inbox bounce rate OR inflate reported bounce rate for pre-flight hygiene catches
                cur.execute(
                    """
                    UPDATE outreach
                    SET status = 'cancelled',
                        account_id = NULL,
                        error_message = ?
                    WHERE id = ?
                    """,
                    (diag, outreach_id),
                )
            else:
                cur.execute(
                    """
                    UPDATE outreach
                    SET status = 'bounced',
                        account_id = COALESCE(account_id, ?),
                        sent_at = COALESCE(sent_at, CURRENT_TIMESTAMP),
                        error_message = ?
                    WHERE id = ?
                    """,
                    (account_id, diag, outreach_id),
                )

        if not is_protected_deal:
            if is_preflight:
                cur.execute(
                    "UPDATE leads SET status = 'filtered_invalid', mx_valid = 0, rescue_attempted_at = NULL WHERE id = ?",
                    (lead_id,),
                )
            elif category == "domain_dead":
                cur.execute(
                    "UPDATE leads SET status = 'bounced', mx_valid = 0, rescue_attempted_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (lead_id,),
                )
            else:
                cur.execute("UPDATE leads SET status = 'bounced' WHERE id = ?", (lead_id,))
        cur.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,))

        if close_conn:
            conn.commit()
        return {
            "category": category,
            "reason": sup_reason,
            "diag": diag,
            "suppressed": True,
            "rerouted": False,
            "account_id": None if is_preflight else account_id,
            "lead_status": "filtered_invalid" if is_preflight else "bounced",
        }
    finally:
        if close_conn:
            conn.close()


def _domain_from_url_or_email(val: str) -> str:
    raw = (val or "").strip().lower()
    if "@" in raw:
        return raw.split("@", 1)[1].strip()
    if raw and not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    host = (urlparse(raw).netloc or "").split(":")[0].lower()
    return host[4:] if host.startswith("www.") else host


async def rescue_bounced_leads_batch(max_leads: int = 5) -> Dict[str, Any]:
    """
    Autonomous Bounce & Full-Mailbox Rescue:
    For hard-bounced or mailbox-full companies that have a live website on a valid MX domain,
    discovers an alternative clean verified mailbox on-site, keeps the old mailbox suppressed,
    and queues a fresh Touch 1 pitch without duplicating existing leads.
    """
    from core.hunter_engine import search_domain
    from core.lead_replenisher import is_clean_lead_email, verify_mx_detailed

    conn = get_connection()
    try:
        cur = conn.cursor()
        rows = [
            dict(r)
            for r in cur.execute(
                """
                SELECT l.id, l.campaign_id, l.company_name, l.website, l.email, l.decision_maker,
                       l.status, l.location, l.site_signal, l.lead_score
                FROM leads l
                JOIN campaigns c ON l.campaign_id = c.id
                WHERE c.status = 'active'
                  AND COALESCE(l.website, '') != ''
                  AND l.rescue_attempted_at IS NULL
                  AND COALESCE(l.human_handoff, 0) = 0
                  AND (
                        l.status = 'bounced'
                     OR (
                        l.status IN ('ready_for_outreach', 'contacted')
                        AND EXISTS (
                            SELECT 1 FROM outreach o
                            WHERE o.lead_id = l.id AND o.status = 'deferred'
                              AND (LOWER(COALESCE(o.error_message, '')) LIKE '%full%' OR LOWER(COALESCE(o.error_message, '')) LIKE '%overquot%' OR LOWER(COALESCE(o.error_message, '')) LIKE '%storage%')
                        )
                     )
                  )
                ORDER BY CASE WHEN l.status != 'bounced' THEN 0 ELSE 1 END, COALESCE(l.lead_score, 0) DESC, l.id DESC
                LIMIT ?
                """,
                (max(1, int(max_leads or 5)),),
            ).fetchall()
        ]
        if not rows:
            return {"checked": 0, "rescued": 0, "skipped_dead_mx": 0}
    finally:
        conn.close()

    def _mark_rescue_attempted(lid: int):
        c_m = get_connection()
        try:
            c_m.execute("UPDATE leads SET rescue_attempted_at = CURRENT_TIMESTAMP WHERE id = ?", (lid,))
            c_m.commit()
        finally:
            c_m.close()

    checked = 0
    rescued = 0
    skipped_dead_mx = 0
    loop = asyncio.get_running_loop()

    for lead in rows:
        checked += 1
        old_email = (lead.get("email") or "").strip().lower()
        site = (lead.get("website") or "").strip()
        site_dom = _domain_from_url_or_email(site)
        if not site_dom or "." not in site_dom:
            _mark_rescue_attempted(lead["id"])
            continue

        mx_chk = await loop.run_in_executor(None, verify_mx_detailed, f"probe@{site_dom}")
        if mx_chk.get("state") == "transient":
            continue
        if mx_chk.get("state") == "invalid":
            skipped_dead_mx += 1
            _mark_rescue_attempted(lead["id"])
            continue

        try:
            hunter_res = await asyncio.wait_for(
                search_domain(site, full_name=(lead.get("decision_maker") or "").strip()),
                timeout=12.0,
            )
        except Exception:
            continue

        if not hunter_res.get("mx_valid"):
            skipped_dead_mx += 1
            _mark_rescue_attempted(lead["id"])
            continue

        from core.campaign_profile import resolve_campaign_profile
        prof_dr = resolve_campaign_profile(campaign_id=lead.get("campaign_id"))
        chosen = None
        for cand in hunter_res.get("emails") or []:
            c_em = (cand.get("email") or "").strip().lower()
            if not c_em or c_em == old_email:
                continue
            if is_email_suppressed(c_em):
                continue
            if not is_clean_lead_email(
                c_em,
                website_domain=site_dom,
                allow_career_roles=prof_dr["allow_career_roles"],
                allow_global_tlds=prof_dr["allow_global_tlds"],
                is_restoration=prof_dr["is_restoration"],
            ):
                continue
            c_stat = cand.get("status") or ""
            c_conf = int(cand.get("confidence") or 0)
            sigs = " ".join(cand.get("signals") or []).lower()
            is_smtp_confirmed = (
                c_stat == "verified" or "smtp rcpt verified" in sigs or "smtp verified" in sigs
            )
            if c_conf >= 65 and is_smtp_confirmed:
                chosen = cand
                break

        if not chosen:
            _mark_rescue_attempted(lead["id"])
            continue

        new_email = chosen["email"].strip().lower()
        # Final live MX verification when alternative is another domain or pattern
        new_mx = await loop.run_in_executor(None, verify_mx_detailed, new_email)
        if new_mx.get("state") != "valid":
            _mark_rescue_attempted(lead["id"])
            continue

        c_w = get_connection()
        try:
            cur_w = c_w.cursor()
            dup = cur_w.execute(
                """
                SELECT id FROM leads
                WHERE LOWER(TRIM(email)) = LOWER(TRIM(?))
                  AND id != ?
                  AND COALESCE(campaign_id, 0) = COALESCE((SELECT campaign_id FROM leads WHERE id = ?), 0)
                LIMIT 1
                """,
                (new_email, lead["id"], lead["id"]),
            ).fetchone()
            if dup:
                _mark_rescue_attempted(lead["id"])
                continue

            if old_email:
                add_to_suppression_list(old_email, reason="hard_bounce_rescued_old_email", conn=c_w)

            new_dm = (lead.get("decision_maker") or "").strip()
            if (not new_dm or new_dm.lower() in ("owner", "team", "unknown")) and hunter_res.get("owner_detected"):
                new_dm = hunter_res["owner_detected"]

            cur_w.execute(
                """
                UPDATE leads
                SET email = ?,
                    decision_maker = ?,
                    status = 'ready_for_outreach',
                    assigned_account_id = NULL,
                    mx_valid = 1,
                    email_confidence = ?,
                    email_verification_status = ?,
                    domain_pattern = COALESCE(?, domain_pattern)
                WHERE id = ?
                """,
                (
                    new_email,
                    new_dm,
                    int(chosen.get("confidence") or 75),
                    chosen.get("status") or "likely_valid",
                    hunter_res.get("pattern") or None,
                    lead["id"],
                ),
            )
            cur_w.execute(
                "UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'",
                (lead["id"],),
            )
            cur_w.execute(
                "UPDATE outreach SET status = 'replaced_by_rescue' WHERE lead_id = ? AND status = 'bounced'",
                (lead["id"],),
            )
            cur_w.execute(
                """
                INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, action_taken)
                VALUES (?, 'email', ?, '', 1, 'drafted', 'RESCUED_ALT_EMAIL')
                """,
                (lead["id"], f"question for {lead.get('company_name') or 'your team'}"),
            )
            rescued += 1
            _bump_recovery_counter("recovery_alt_emails_rescued", 1, conn=c_w)
            c_w.commit()
            print(f"[BounceRescue] ✅ Rescued {lead['company_name']}: {old_email} -> {new_email} ({chosen.get('confidence')}%)")
        finally:
            c_w.close()

    return {"checked": checked, "rescued": rescued, "skipped_dead_mx": skipped_dead_mx}


def heal_misclassified_deliveries_once() -> Dict[str, int]:
    """
    One-time idempotent repair for historical rows suppressed/bounced exclusively due to:
      1) Sender-side reputation/policy rejections (support.google.com/mail/answer/69585, 5.7.1, blocked)
      2) Soft 451 temporary deferrals
      3) Transient DNS resolver failures hitting major webmail domains (@gmail.com, @icloud.com, etc.)
    Never touches unsubscribed leads or true 550 5.1.1 / custom NXDOMAIN hard bounces.
    """
    if get_system_state("healed_blocks_v1", "") == "1":
        return {"healed_leads": 0, "healed_outreach": 0}

    conn = get_connection()
    healed_leads = 0
    healed_outreach = 0
    try:
        cur = conn.cursor()
        candidates = [
            dict(r)
            for r in cur.execute(
                """
                SELECT DISTINCT l.id AS lead_id, l.email, l.company_name, l.status
                FROM leads l
                JOIN outreach o ON o.lead_id = l.id
                WHERE COALESCE(l.human_handoff, 0) = 0
                  AND l.status IN ('bounced', 'contacted')
                  AND (
                       o.error_message LIKE '%69585%'
                    OR o.error_message LIKE '%451%'
                    OR (
                        o.error_message LIKE '%Pre-flight MX%'
                        AND l.email LIKE '%@%'
                    )
                  )
                """
            ).fetchall()
        ]

        for cand in candidates:
            lid = cand["lead_id"]
            em = (cand.get("email") or "").strip().lower()
            dom = em.split("@", 1)[1] if "@" in em else ""

            sup_rows = [
                r["reason"]
                for r in cur.execute(
                    "SELECT reason FROM suppression_list WHERE LOWER(TRIM(email)) = ?",
                    (em,),
                ).fetchall()
            ]
            if any(sr in ("prospect_unsubscribed", "unsubscribed_by_prospect", "unsubscribe") for sr in sup_rows):
                continue

            bad_outreach = [
                dict(r)
                for r in cur.execute(
                    "SELECT id, account_id, sequence_step, subject, body, angle_tag, error_message, status FROM outreach WHERE lead_id = ? AND status = 'bounced'",
                    (lid,),
                ).fetchall()
            ]
            if not bad_outreach:
                continue

            # Only heal if ALL bounced outreach rows on this lead are cleanly provable false hard-bounces
            all_recoverable = True
            verified_pf_mx: Optional[bool] = None
            for bo in bad_outreach:
                err = bo.get("error_message") or ""
                c_cls = classify_delivery_failure(err)["category"]
                if c_cls in ("sender_blocked", "transient_network") or (
                    c_cls == "soft_bounce_temp" and "451" in err
                ):
                    continue
                if "Pre-flight MX" in err:
                    if dom in MAJOR_WEBMAIL_DOMAINS:
                        continue
                    if verified_pf_mx is None:
                        try:
                            from core.lead_replenisher import verify_mx_detailed
                            verified_pf_mx = verify_mx_detailed(em).get("state") == "valid"
                        except Exception:
                            verified_pf_mx = False
                    if verified_pf_mx:
                        continue
                all_recoverable = False
                break

            if not all_recoverable:
                continue

            remove_from_suppression_list(
                em,
                reasons=("imap_bounce_daemon", "preflight_mx_failed", "smtp_hard_bounce"),
                conn=conn,
            )

            for bo in bad_outreach:
                err = bo.get("error_message") or ""
                c_cls = classify_delivery_failure(err)["category"]
                if c_cls == "sender_blocked":
                    cur.execute("UPDATE outreach SET status = 'blocked' WHERE id = ?", (bo["id"],))
                    healed_outreach += 1
                elif c_cls == "soft_bounce_temp":
                    cur.execute("UPDATE outreach SET status = 'deferred' WHERE id = ?", (bo["id"],))
                    healed_outreach += 1
                else:
                    # Major webmail transient DNS false positive
                    cur.execute(
                        "UPDATE outreach SET status = 'drafted', account_id = NULL, error_message = NULL, retry_after = NULL WHERE id = ?",
                        (bo["id"],),
                    )
                    healed_outreach += 1

            prior_sent = cur.execute(
                "SELECT COUNT(*) AS c FROM outreach WHERE lead_id = ? AND status = 'sent' AND COALESCE(is_warmup, 0) = 0",
                (lid,),
            ).fetchone()["c"]
            latest_bo = bad_outreach[-1]
            step = int(latest_bo.get("sequence_step") or 1)
            new_lstat = "contacted" if prior_sent > 0 else "ready_for_outreach"
            cur.execute(
                "UPDATE leads SET status = ?, assigned_account_id = NULL, mx_valid = 1 WHERE id = ?",
                (new_lstat, lid),
            )
            # Ensure a clean pending retry draft exists unless the outreach row itself was restored to drafted
            has_draft = cur.execute(
                "SELECT id FROM outreach WHERE lead_id = ? AND sequence_step = ? AND status = 'drafted'",
                (lid, step),
            ).fetchone()
            if not has_draft:
                cur.execute(
                    """
                    INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, action_taken, angle_tag)
                    VALUES (?, 'email', ?, ?, ?, 'drafted', 'REROUTE_AFTER_BLOCK', ?)
                    """,
                    (
                        lid,
                        latest_bo.get("subject") or f"question for {cand.get('company_name') or 'your team'}",
                        "" if step >= 2 else (latest_bo.get("body") or ""),
                        step,
                        latest_bo.get("angle_tag") or "",
                    ),
                )
            # Also un-cancel any higher pending follow-ups that aren't already replaced
            healed_leads += 1

        conn.commit()
    finally:
        conn.close()

    set_system_state("healed_blocks_v1", "1")
    if healed_leads > 0:
        _bump_recovery_counter("recovery_blocks_rerouted", healed_leads)
        print(f"[DeliveryRecovery] Healed {healed_leads} misclassified lead(s) ({healed_outreach} outreach rows) for healthy inbox re-routing.")
    return {"healed_leads": healed_leads, "healed_outreach": healed_outreach}


def repair_orphaned_pipeline_leads() -> int:
    """
    Rebuilds missing drafted Touch 1 rows for active-campaign uncontacted leads
    that were stranded with only deferred/cancelled/higher-step outreach rows.
    """
    conn = get_connection()
    repaired = 0
    try:
        cur = conn.cursor()
        orphans = [
            dict(r)
            for r in cur.execute(
                """
                SELECT l.id, l.company_name, l.email
                FROM leads l
                JOIN campaigns c ON l.campaign_id = c.id
                WHERE c.status = 'active'
                  AND l.status IN ('ready_for_outreach', 'audited', 'discovered')
                  AND COALESCE(l.human_handoff, 0) = 0
                  AND COALESCE(l.email, '') != ''
                  AND NOT EXISTS (
                      SELECT 1 FROM outreach o
                      WHERE o.lead_id = l.id AND o.status = 'sent' AND COALESCE(o.is_warmup, 0) = 0
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM outreach o
                      WHERE o.lead_id = l.id AND o.sequence_step = 1 AND o.status = 'drafted'
                  )
                """
            ).fetchall()
        ]
        for orph in orphans:
            lid = orph["id"]
            deferred_cnt = cur.execute(
                "SELECT COUNT(*) AS c FROM outreach WHERE lead_id = ? AND sequence_step = 1 AND status = 'deferred'",
                (lid,),
            ).fetchone()["c"]
            if deferred_cnt >= MAX_DEFERRED_RETRIES_PER_STEP:
                if orph.get("email"):
                    add_to_suppression_list(orph["email"], reason="repeated_soft_bounce_exhausted", conn=conn)
                cur.execute("UPDATE leads SET status = 'bounced' WHERE id = ?", (lid,))
                cur.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lid,))
            else:
                cur.execute("DELETE FROM outreach WHERE lead_id = ? AND status = 'drafted'", (lid,))
                cur.execute(
                    """
                    INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, action_taken)
                    VALUES (?, 'email', ?, '', 1, 'drafted', 'REROUTE_AFTER_BLOCK')
                    """,
                    (lid, f"question for {orph.get('company_name') or 'your team'}"),
                )
            repaired += 1
        if repaired:
            conn.commit()
            print(f"[DeliveryRecovery] Repaired {repaired} orphaned uncontacted pipeline lead(s) for fresh Touch 1 dispatch.")
    finally:
        conn.close()
    return repaired
