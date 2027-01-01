import re
from typing import Any, Dict, Optional, Tuple


BANNED_SOCIAL_SLOP = (
    "i hope this finds you well",
    "just circling back",
    "quick synergy",
    "game-changer",
    "revolutionize",
    "best regards",
    "sincerely,",
)
URL_IN_TEXT_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)


def _clean_first_name(lead: Dict[str, Any]) -> str:
    dm = (lead.get("display_name") or lead.get("decision_maker") or "").strip()
    if dm and dm.lower() not in ("owner", "team", "unknown", "founder", "dispatch"):
        part = re.split(r"[\s,|]+", dm)[0].strip(",.")
        if 2 <= len(part) <= 18 and part.isalpha():
            return part
    return ""


def _build_grounded_hook(lead: Dict[str, Any]) -> str:
    pre_audit = (lead.get("pre_audit_summary") or "").strip()
    post_snip = (lead.get("recent_post_snippet") or "").strip()
    intent = (lead.get("intent_signal") or "").strip()
    if pre_audit and not pre_audit.lower().startswith("site returned http 403"):
        return f"checked your site and noticed {pre_audit.lower()}"
    if post_snip:
        clean_snip = re.sub(r"\s+", " ", post_snip)[:85].rstrip("., ")
        return f'saw your post about "{clean_snip}"'
    if intent and "verified site social" not in intent.lower():
        clean_int = re.sub(r"\s+", " ", intent)[:85].rstrip("., ")
        return f"noticed {clean_int[0].lower() + clean_int[1:]}"
    co = (lead.get("company_name") or lead.get("handle") or "your page").strip()
    return f"checked out {co}'s page"


def build_social_touch_copy(
    lead: Dict[str, Any],
    step: int = 1,
    offer_mode: str = "flowsentinel",
    app_base_url: str = "https://flowsentinel.io",
    campaign_profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """
    Generates platform-native conversational outreach copy:
    - Step 0: short genuine post comment (no pitch, zero links)
    - Step 1: 2-3 line casual human DM / <=275 char LinkedIn note (ZERO links, 1 easy question)
    - Step 2-4: concise follow-ups with low-pressure proof offer (only sent when allowed by platform)
    """
    platform = (lead.get("platform") or "twitter").strip().lower()
    first = _clean_first_name(lead)
    greet = f"hey {first.lower()}" if first else "hey"
    hook = _build_grounded_hook(lead)
    co = (lead.get("company_name") or lead.get("handle") or "your team").strip()
    web = (lead.get("website") or "").strip()

    if step == 0:
        # Warm public comment on a post (no pitch, no link)
        snip = (lead.get("recent_post_snippet") or "").strip()
        if snip:
            msg = "Great breakdown — keeping client lead capture working after every site edit is huge."
        else:
            msg = f"Clean work over at {co} — appreciate you sharing updates here."
        return {"action_type": "post_reply", "message_body": msg[:140], "angle_tag": "social_warm_engage"}

    def _get_top_learned_angle() -> str:
        try:
            from database import get_connection
            conn = get_connection()
            try:
                modes = ["social_content"]
                if campaign_profile and campaign_profile.get("mode"):
                    modes.append(str(campaign_profile["mode"]))
                else:
                    modes.append("missed_call_restoration")
                ph_m = ",".join("?" for _ in modes)
                row = conn.execute(
                    f"""
                    SELECT sample_quote, content FROM second_brain_memory
                    WHERE category = 'winning_hook' AND campaign_mode IN ({ph_m})
                    ORDER BY performance_score DESC, id DESC LIMIT 1
                    """,
                    tuple(modes),
                ).fetchone()
                if row:
                    txt = (row["sample_quote"] or row["content"] or "").strip()
                    return re.sub(r"\s+", " ", txt)[:90]
            finally:
                conn.close()
        except Exception:
            pass
        return ""

    eff_offer = offer_mode
    custom_offer_txt = ""
    if campaign_profile:
        if campaign_profile.get("is_restoration"):
            eff_offer = "missed_call_restoration"
        elif campaign_profile.get("trial_url") or campaign_profile.get("proof_url"):
            app_base_url = (campaign_profile.get("trial_url") or campaign_profile.get("proof_url") or app_base_url).strip()
        custom_offer_txt = str(campaign_profile.get("offer") or "").strip()[:140]
        if not campaign_profile.get("is_restoration") and custom_offer_txt and "flowsentinel" not in custom_offer_txt.lower():
            eff_offer = "campaign_offer"

    if step == 1:
        learned = _get_top_learned_angle()
        if eff_offer == "flowsentinel":
            core = (
                f"{greet} — {hook}. "
                f"quick question: do you already get alerted if your contact form, booking embed, or email DMARC quietly drops a lead after a deploy? "
                f"nothing changes on your site, zero scripts to install."
            )
            angle = "flowsentinel_learned_q" if learned else "flowsentinel_hook_q"
        elif eff_offer == "campaign_offer":
            core = (
                f"{greet} — {hook}. "
                f"quick question: are you looking at anything right now around {custom_offer_txt.lower()}?"
            )
            angle = f"{campaign_profile.get('mode', 'b2b')}_learned_q" if learned else f"{campaign_profile.get('mode', 'b2b')}_hook_q"
        else:
            core = (
                f"{greet} — {hook}. "
                f"quick question: how are you catching after-hours missed calls or form inquiries when your crew is busy?"
            )
            angle = "general_learned_q" if learned else "general_hook_q"

        # Strip any accidental links from Touch 1
        core = URL_IN_TEXT_RE.sub("", core).strip()
        if platform == "linkedin":
            if len(core) > 270:
                core = core[:267].rsplit(" ", 1)[0].strip() + "?"
            return {"action_type": "connect_note", "message_body": core, "angle_tag": angle}
        return {"action_type": "dm", "message_body": core[:450], "angle_tag": angle}

    proof_link = f"{app_base_url.rstrip('/')}/?url={web}" if (web and eff_offer == "flowsentinel") else app_base_url.rstrip('/')
    if step == 2:
        if eff_offer == "flowsentinel":
            body = (
                f"{greet} quick follow up — most ping tools still say 200 OK green even when a form or DMARC record breaks. "
                f"want me to drop the free 20-sec check snapshot for {co}?"
            )
        else:
            snippet_offer = custom_offer_txt or "our workflow setup"
            body = (
                f"{greet} quick follow up — teams we work with usually test {snippet_offer.lower()[:90]} in under 10 minutes with zero workflow changes. "
                f"worth sending over a quick 1-min look for {co}?"
            )
        return {"action_type": "dm", "message_body": body[:420], "angle_tag": "social_fu_2"}

    if step == 3:
        if eff_offer == "flowsentinel":
            body = f"here's the direct 20s self-check if helpful anytime (no signup needed): {proof_link}"
        else:
            body = f"here's the direct walkthrough/link for {co} if useful anytime: {proof_link}"
        return {"action_type": "dm", "message_body": body[:420], "angle_tag": "social_fu_3"}

    if eff_offer == "flowsentinel":
        body = f"last ping from me — keeping that check open if you ever want automatic form & checkout alerts for {co}. wishing you a strong week!"
    else:
        body = f"last ping from me — keeping the door open if {co} ever wants to explore this later. wishing you a strong week!"
    return {"action_type": "dm", "message_body": body[:420], "angle_tag": "social_fu_4_close"}


def validate_social_copy(message_body: str, step: int, platform: str) -> Tuple[bool, str]:
    txt = (message_body or "").strip()
    if not txt or len(txt) < 12:
        return False, "empty_or_too_short"
    low = txt.lower()
    for slop in BANNED_SOCIAL_SLOP:
        if slop in low:
            return False, f"slop_phrase:{slop}"
    if step in (0, 1) and URL_IN_TEXT_RE.search(txt):
        return False, "no_links_in_touch0_or_touch1"
    if platform == "linkedin" and step == 1 and len(txt) > 275:
        return False, "linkedin_connect_note_over_275"
    if len(txt) > 650:
        return False, "too_long_for_social_dm"
    return True, "ok"
