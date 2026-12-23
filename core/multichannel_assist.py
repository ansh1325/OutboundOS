import json
from typing import Any, Dict, List, Optional

from database import get_connection


def _parse_json_field(raw: Any, default: Any):
    if isinstance(raw, type(default)):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, type(default)):
                return parsed
        except Exception:
            pass
    return default


def build_linkedin_and_dm_copy(lead: Dict[str, Any], sender_name: str = "Ansh") -> Dict[str, str]:
    """
    Generates a grounded, 1-of-1 LinkedIn connection note (<= 260 chars) and
    short follow-up DM referencing verified facts from that prospect's website.
    """
    co = (lead.get("company_name") or "your team").strip()
    dm = (lead.get("decision_maker") or "").strip()
    first = ""
    if dm and dm.lower() not in ("owner", "team", "unknown", "hiring team", "dispatch"):
        first = dm.split()[0].strip(",.")
    greet = f"Hi {first}" if first else f"Hey {co} team"

    intel = _parse_json_field(lead.get("company_intel"), {})
    facts = [str(f).strip() for f in (intel.get("website_facts") or []) if str(f).strip()]
    services = [str(s).strip() for s in (intel.get("services") or []) if str(s).strip()]
    site_sig = (lead.get("site_signal") or "").strip()
    if any(b in site_sig.lower() for b in ("active 202", "active 201", "verified 90-day")):
        site_sig = ""

    if facts:
        hook = facts[0].rstrip(".")
    elif services:
        hook = f"saw {co} handles {', '.join(services[:2])}"
    elif site_sig:
        hook = site_sig.split(";")[0].split(",")[0].strip()[:90]
    else:
        loc = (lead.get("location") or "").split(",")[0].strip()
        hook = f"checked out {co}'s site{f' in {loc}' if loc else ''}"

    hook_lower = hook[0].lower() + hook[1:] if hook else hook
    conn_note = f"{greet} - {hook_lower}. Curious how you catch after-hours leak calls when your crew is already out on jobs? - {sender_name}"
    if len(conn_note) > 275:
        conn_note = conn_note[:272].rsplit(" ", 1)[0].strip()

    dm_msg = (
        f"{greet} - I noticed {hook_lower}. When an urgent call goes to voicemail while crews are busy, "
        f"we can send callers an instant text behind your existing line to grab their address and damage photos straight to dispatch. "
        f"Open to seeing a quick example? - {sender_name}"
    )
    return {
        "linkedin_connection_note": conn_note,
        "social_dm": dm_msg,
    }


def get_ready_multichannel_queue(campaign_id: Optional[int] = None, limit: int = 10) -> List[Dict[str, Any]]:
    """
    Returns prioritized leads that already have verified LinkedIn/Facebook/Instagram URLs
    (favoring Lookalikes, hot leads, bounced-fallback leads, or unanswered Touch 2+ threads)
    paired with bespoke 1-of-1 social/LinkedIn connection notes & DMs.
    """
    conn = get_connection()
    try:
        camp_sql = "AND l.campaign_id = ?" if campaign_id is not None else ""
        params: tuple = (campaign_id, limit) if campaign_id is not None else (limit,)
        rows = conn.execute(
            f"""
            SELECT l.id, l.campaign_id, l.company_name, l.website, l.email, l.phone,
                   l.location, l.decision_maker, l.status, l.lead_score,
                   l.social_profiles, COALESCE(l.site_signal, '') AS site_signal,
                   COALESCE(l.company_intel, '') AS company_intel,
                   (SELECT COALESCE(MAX(o.sequence_step), 0) FROM outreach o WHERE o.lead_id = l.id AND COALESCE(o.is_warmup, 0) = 0 AND o.status = 'sent') AS max_step
            FROM leads l
            WHERE l.social_profiles IS NOT NULL
              AND l.social_profiles NOT IN ('', '{{}}')
              AND l.status IN ('discovered', 'ready_for_outreach', 'contacted', 'bounced', 'hot_deal_in_progress', 'replied')
              {camp_sql}
            ORDER BY
              CASE l.status WHEN 'hot_deal_in_progress' THEN 0 WHEN 'bounced' THEN 1 ELSE 2 END,
              l.lead_score DESC,
              l.id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
    finally:
        conn.close()

    queue: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        sp = _parse_json_field(d.get("social_profiles"), {})
        linkedin = str(sp.get("linkedin") or "").strip()
        facebook = str(sp.get("facebook") or "").strip()
        instagram = str(sp.get("instagram") or "").strip()
        twitter = str(sp.get("twitter") or "").strip()
        if not any((linkedin, facebook, instagram, twitter)):
            continue
        copy_pack = build_linkedin_and_dm_copy(d)
        queue.append({
            "lead_id": d["id"],
            "company_name": d["company_name"],
            "decision_maker": d.get("decision_maker") or "",
            "location": d.get("location") or "",
            "email": d.get("email") or "",
            "status": d["status"],
            "max_step": d.get("max_step") or 0,
            "lead_score": d.get("lead_score") or 0,
            "linkedin_url": linkedin,
            "facebook_url": facebook,
            "instagram_url": instagram,
            "twitter_url": twitter,
            "linkedin_connection_note": copy_pack["linkedin_connection_note"],
            "social_dm": copy_pack["social_dm"],
        })
    return queue
