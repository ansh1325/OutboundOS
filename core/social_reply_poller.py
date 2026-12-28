from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus

from core.llm_client import llm
from core.notifier import notifier
from core.social_drivers import get_driver_for_platform
from core.social_pool import normalize_platform, social_pool
from core.timezone_helper import suggest_two_exact_times_in_prospect_tz
from database import get_connection


class SocialReplyPoller:
    """
    Processes inbound social DM replies & Meta Comment-to-DM triggers cleanly:
    - Stops follow-ups immediately upon any human reply
    - Drafts concise human responses directing interested buyers straight to <25s live proof + self-serve checkout
    - Escalates enterprise/custom buyers to Telegram immediately
    """

    async def handle_inbound_social_reply(
        self,
        social_lead_id: int,
        reply_text: str,
        app_base_url: str = "https://flowsentinel.io",
        self_serve_only: bool = True,
    ) -> Dict[str, Any]:
        clean = (reply_text or "").strip()
        if not clean:
            return {"ok": False, "error": "Empty reply text"}

        conn = get_connection()
        try:
            lead_row = conn.execute("SELECT * FROM social_leads WHERE id = ? LIMIT 1", (social_lead_id,)).fetchone()
            if not lead_row:
                return {"ok": False, "error": "Social lead not found"}
            lead = dict(lead_row)
        finally:
            conn.close()

        low = clean.lower()
        if any(w in low for w in ("stop", "unsubscribe", "not interested", "leave me alone", "no thanks")):
            conn = get_connection()
            conn.execute("UPDATE social_leads SET status = 'opted_out', next_action_at = NULL WHERE id = ?", (social_lead_id,))
            conn.execute("UPDATE social_outreach SET status = 'skipped' WHERE social_lead_id = ? AND status = 'queued_assisted'", (social_lead_id,))
            conn.commit()
            conn.close()
            return {"ok": True, "intent": "OPT_OUT", "reply_draft": "", "action": "stopped_silently"}

        web = (lead.get("website") or "").strip()
        proof_url = f"{app_base_url.rstrip('/')}/?url={quote_plus(web)}" if web else f"{app_base_url.rstrip('/')}/#proof"
        asks_call = any(k in low for k in ("call", "zoom", "meet", "phone", "demo call"))
        loc = lead.get("location") or "United States"

        if asks_call and not self_serve_only:
            times_info = suggest_two_exact_times_in_prospect_tz(loc)
            draft = (
                f"sure — happy to jump on a quick 10-min chat. does {times_info['formatted_slots']} work on your end, "
                f"or you can test your URL live right now here: {proof_url}"
            )
            intent = "MEETING_READY"
            new_status = "hot_deal_in_progress"
        else:
            intent = "INTERESTED_OR_QUESTION"
            new_status = "replied"
            prompt = (
                f"Write a casual 2-sentence DM reply from founder to @{lead.get('handle')} on {lead.get('platform')}. "
                f"Prospect replied: \"{clean}\". "
                f"Share this exact live diagnostic URL so they can inspect their own site free in 20s and upgrade self-serve for $39/mo if useful: {proof_url}. "
                f"Do not push a phone call or add formal email sign-offs."
            )
            try:
                ai_res = await llm.generate_json(
                    f'{prompt}\nReturn JSON {{"reply": "..."}}',
                    system_prompt="Return strict JSON with key 'reply'. Concise human DM tone, <= 280 chars.",
                    temperature=0.4,
                )
                draft = str((ai_res or {}).get("reply") or "").strip()
            except Exception:
                draft = ""
            if not draft or proof_url not in draft:
                draft = f"here is the live 20s check pre-loaded for your site (no signup needed): {proof_url} — you can keep 1 flow free or turn on 15-min alerts self-serve anytime."

        conn = get_connection()
        try:
            conn.execute(
                """
                UPDATE social_leads
                SET status = ?, is_connected = 1, next_action_at = NULL,
                    human_handoff = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (new_status, 1 if intent == "MEETING_READY" else 0, social_lead_id),
            )
            conn.execute(
                "UPDATE social_outreach SET status = 'replied', reply_snippet = ? WHERE social_lead_id = ? AND status = 'sent'",
                (clean[:250], social_lead_id),
            )
            conn.execute(
                """
                INSERT INTO social_outreach (
                    social_lead_id, social_account_id, platform, action_type,
                    sequence_step, message_body, target_url, execution_mode, status
                )
                VALUES (?, ?, ?, 'dm', 99, ?, ?, 'assisted', 'queued_assisted')
                """,
                (social_lead_id, lead.get("assigned_social_account_id"), lead["platform"], draft, lead["profile_url"]),
            )
            conn.commit()
        finally:
            conn.close()

        try:
            await notifier.send_telegram_alert(
                f"💬 <b>Social DM Reply ({lead['platform']} @{lead['handle']})</b>\n"
                f"Prospect: <i>{clean[:180]}</i>\n"
                f"Queued Reply: {draft[:240]}"
            )
        except Exception:
            pass

        return {"ok": True, "intent": intent, "reply_draft": draft, "proof_url": proof_url}

    async def poll_all_automated_inboxes(self) -> Dict[str, Any]:
        conn = get_connection()
        try:
            accs = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM social_accounts WHERE execution_mode = 'browser_auto' AND status = 'active'"
                ).fetchall()
            ]
        finally:
            conn.close()

        scanned = 0
        items: List[Dict[str, Any]] = []
        for acc in accs[:5]:
            driver = get_driver_for_platform(acc["platform"])
            try:
                found = await driver.fetch_inbox_replies(acc, limit=8)
                scanned += 1
                items.extend(found)
            except Exception:
                continue
        return {"accounts_polled": scanned, "snippets_seen": len(items)}


social_reply_poller = SocialReplyPoller()
