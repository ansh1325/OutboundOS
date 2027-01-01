import json
import re
from typing import Any, Dict, List, Optional
from config import settings
from database import get_connection

_JOB_KEYWORDS = (
    "internship",
    "intern ",
    "interns",
    "software engineer",
    "backend engineer",
    "frontend engineer",
    "full stack",
    "full-stack",
    "ml engineer",
    "ai engineer",
    "job search",
    "new grad",
    "hiring manager",
    "engineering manager",
    "technical recruiter",
    "recruiter",
    "resume",
    "portfolio",
    "apprentice",
    "fellowship",
    "applying for",
    "open role",
    "developer role",
)

_RESTORATION_KEYWORDS = (
    "water damage",
    "restoration",
    "flood",
    "mitigation",
    "remediation",
    "missed-call",
    "missed call",
    "damage photo",
    "24/7 revenue rescue",
    "plumb",
)


def parse_strategy_dict(strategy_json: Any) -> Dict[str, Any]:
    if isinstance(strategy_json, dict):
        return dict(strategy_json)
    if isinstance(strategy_json, str) and strategy_json.strip():
        try:
            obj = json.loads(strategy_json)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return {}


def resolve_campaign_profile(
    campaign: Optional[Dict[str, Any]] = None,
    *,
    campaign_id: Optional[int] = None,
    icp: str = "",
    offer: str = "",
    name: str = "",
    location: str = "",
    strategy_json: Any = None,
) -> Dict[str, Any]:
    """
    Single canonical resolver turning any campaign record or inline ICP/offer metadata
    into an execution profile (`missed_call_restoration`, `job_search`, or `general_b2b`).
    """
    camp_data: Dict[str, Any] = dict(campaign) if isinstance(campaign, dict) else {}
    if not camp_data and campaign_id is not None:
        conn = get_connection()
        try:
            row = conn.execute("SELECT * FROM campaigns WHERE id = ? LIMIT 1", (campaign_id,)).fetchone()
            if row:
                camp_data = dict(row)
        except Exception:
            pass
        finally:
            conn.close()

    eff_icp = (icp or camp_data.get("icp_description") or camp_data.get("icp") or "").strip()
    eff_offer = (offer or camp_data.get("offer_description") or camp_data.get("offer") or "").strip()
    eff_name = (name or camp_data.get("name") or "").strip()
    eff_loc = (location or camp_data.get("target_location") or camp_data.get("location") or "").strip()
    strat = parse_strategy_dict(strategy_json if strategy_json is not None else camp_data.get("strategy_json"))

    combined = f"{eff_name} {eff_icp} {eff_offer} {strat.get('decision_maker', '')} {strat.get('hiring_signal', '')}".lower()
    explicit_mode = str(strat.get("campaign_mode") or "").strip().lower()

    if explicit_mode in ("job_search", "career", "internship", "jobs"):
        mode = "job_search"
    elif explicit_mode in ("missed_call_restoration", "water_damage", "restoration"):
        mode = "missed_call_restoration"
    elif explicit_mode in ("self_serve_saas", "flowsentinel"):
        mode = "self_serve_saas"
    elif explicit_mode in ("general_b2b", "agency", "saas", "custom"):
        mode = "general_b2b"
    elif any(k in combined for k in ("flowsentinel", "silent checkout", "broken form", "conversion-flow sentinel")):
        mode = "self_serve_saas"
    elif any(k in combined for k in _JOB_KEYWORDS):
        mode = "job_search"
    elif (not eff_icp and not eff_offer) or any(k in combined for k in _RESTORATION_KEYWORDS):
        mode = "missed_call_restoration"
    else:
        mode = "general_b2b"

    raw_sender = (strat.get("sender_name") or getattr(settings, "FROM_NAME", "") or "Ansh").strip()
    sender_name = "Ansh" if (not raw_sender or raw_sender.lower() == "growth partner") else raw_sender

    proof_url = (
        strat.get("proof_url")
        or strat.get("portfolio_url")
        or strat.get("demo_url")
        or ""
    ).strip()
    if mode == "missed_call_restoration" and not proof_url:
        cand_demo = str(getattr(settings, "DEMO_VIDEO_URL", "") or "").strip()
        if cand_demo.startswith("http"):
            proof_url = cand_demo

    trial_url = (
        strat.get("trial_url")
        or strat.get("signup_url")
        or strat.get("onboarding_url")
        or ""
    ).strip()

    explicit_goal = str(strat.get("conversion_goal") or "").strip().lower()
    if explicit_goal in ("free_trial", "trial", "trial_signup", "async_trial"):
        conversion_goal = "free_trial"
    elif explicit_goal:
        conversion_goal = explicit_goal
    elif mode != "job_search" and any(
        tok in combined
        for tok in ("free trial", "7-day", "7 day", "free pilot", "try free", "try it free", "no credit card")
    ):
        conversion_goal = "free_trial"
    else:
        conversion_goal = "role_interview" if mode == "job_search" else "async_or_meeting_if_asked"

    try:
        target_conversions = max(0, int(strat.get("target_conversions") or 0))
    except (TypeError, ValueError):
        target_conversions = 0

    handoff_policy = str(strat.get("handoff_policy") or "money_or_meeting_only").strip().lower()

    if "allow_sundays" in strat and strat.get("allow_sundays") is not None:
        allow_sundays = bool(strat.get("allow_sundays"))
    else:
        allow_sundays = False

    if "allow_weekends" in strat and strat.get("allow_weekends") is not None:
        allow_weekends = bool(strat.get("allow_weekends"))
    else:
        allow_weekends = bool(allow_sundays)

    if "allow_career_roles" in strat and strat.get("allow_career_roles") is not None:
        allow_career_roles = bool(strat.get("allow_career_roles"))
    else:
        allow_career_roles = (mode == "job_search")

    us_only_hint = eff_loc.lower() in ("us", "usa", "united states", "nationwide", "") or bool(
        re.search(r",\s*[A-Z]{2}\b", eff_loc)
    )
    if "allow_global_tlds" in strat and strat.get("allow_global_tlds") is not None:
        allow_global_tlds = bool(strat.get("allow_global_tlds"))
    else:
        allow_global_tlds = (mode == "job_search") or (not us_only_hint)

    allowed_ids_raw = strat.get("allowed_account_ids")
    allowed_account_ids: Optional[List[int]] = None
    if isinstance(allowed_ids_raw, (list, tuple)):
        parsed_ids = []
        for x in allowed_ids_raw:
            try:
                parsed_ids.append(int(x))
            except (TypeError, ValueError):
                continue
        if parsed_ids:
            allowed_account_ids = parsed_ids

    account_tag = str(strat.get("account_tag") or "").strip().lower()
    if not account_tag and mode == "job_search":
        account_tag = "career"

    search_queries = [
        str(q).strip()
        for q in (strat.get("search_queries") or [])
        if str(q).strip()
    ]
    discovery_channels = [
        str(c).strip()
        for c in (strat.get("discovery_channels") or [])
        if str(c).strip()
    ] or (
        ["web_serp", "hiring_intent", "social_bio"]
        if mode == "job_search"
        else ["google_maps", "web_serp", "hiring_intent", "social_bio"]
    )

    strict_isolation = bool(strat.get("strict_inbox_isolation", mode == "job_search"))
    default_fu = 2 if mode == "job_search" else 4
    raw_fu = strat.get("followups_per_lead")
    try:
        eff_followups = max(1, min(4, int(raw_fu))) if raw_fu is not None else default_fu
    except (TypeError, ValueError):
        eff_followups = default_fu
    eff_max_cold_touches = min(5, eff_followups + 1)

    allow_long_copy = bool(strat.get("allow_long_copy", False))
    try:
        default_words = 220 if allow_long_copy else 120
        max_body_words = max(80, min(280, int(strat.get("max_body_words") or default_words)))
    except (TypeError, ValueError):
        max_body_words = 220 if allow_long_copy else 120

    return {
        "campaign_id": camp_data.get("id") or campaign_id,
        "mode": mode,
        "is_restoration": mode == "missed_call_restoration",
        "is_job_search": mode == "job_search",
        "is_general_b2b": mode == "general_b2b",
        "is_self_serve_saas": mode == "self_serve_saas",
        "name": eff_name,
        "icp": eff_icp or ("Independent US Water Damage Restoration Contractors" if mode == "missed_call_restoration" else "Target companies"),
        "offer": eff_offer or ("24/7 Missed-Call SMS & Emergency Photo Recovery" if mode == "missed_call_restoration" else "Custom B2B solution"),
        "location": eff_loc or "United States",
        "decision_maker": str(strat.get("decision_maker") or ("Founder / Engineering Manager" if mode == "job_search" else "Owner / Founder")).strip(),
        "hiring_signal": str(strat.get("hiring_signal") or "").strip(),
        "search_queries": search_queries,
        "discovery_channels": discovery_channels,
        "sender_name": sender_name,
        "proof_url": proof_url,
        "trial_url": trial_url,
        "conversion_goal": conversion_goal,
        "target_conversions": target_conversions,
        "handoff_policy": handoff_policy,
        "allow_sundays": allow_sundays,
        "allow_weekends": allow_weekends,
        "allow_career_roles": allow_career_roles,
        "allow_global_tlds": allow_global_tlds,
        "followups_per_lead": eff_followups,
        "max_cold_touches": eff_max_cold_touches,
        "one_company_per_area": bool(strat.get("one_company_per_area", mode != "job_search")),
        "allowed_account_ids": allowed_account_ids,
        "account_tag": account_tag,
        "strict_inbox_isolation": strict_isolation,
        "allow_shared_pool": bool(strat.get("allow_shared_pool", not strict_isolation)),
        "allow_shared_fallback": not strict_isolation,
        "strict_person_email_only": bool(strat.get("strict_person_email_only", False)),
        "notify_all_replies": bool(strat.get("notify_all_replies", False)),
        "not_before_local": str(strat.get("not_before_local") or "").strip(),
        "allow_long_copy": allow_long_copy,
        "max_body_words": max_body_words,
        "preserve_subject_case": bool(strat.get("preserve_subject_case", False)),
        "new_year_2027": bool(strat.get("new_year_2027", False)),
        "strategy": strat,
    }


def get_campaign_conversion_progress(campaign_id: int) -> Dict[str, Any]:
    """Counts autonomous trial/deal conversions vs target_conversions for a campaign."""
    prof = resolve_campaign_profile(campaign_id=campaign_id)
    target = int(prof.get("target_conversions") or 0)
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT COUNT(DISTINCT l.id) AS converted
            FROM leads l
            LEFT JOIN outreach o ON o.lead_id = l.id
            WHERE l.campaign_id = ?
              AND (
                l.status IN ('trial_active', 'hot_deal_in_progress', 'meeting_booked', 'won')
                OR COALESCE(o.action_taken, '') LIKE '%TRIAL%'
              )
            """,
            (int(campaign_id),),
        ).fetchone()
        converted = int(row["converted"] if row else 0)
    except Exception:
        converted = 0
    finally:
        conn.close()
    return {
        "campaign_id": int(campaign_id),
        "conversion_goal": prof.get("conversion_goal", "free_trial"),
        "converted": converted,
        "target_conversions": target,
    }


def resolve_profile_for_lead(
    lead: Optional[Dict[str, Any]] = None,
    campaign_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Loads a lead's campaign row if needed and resolves its execution profile cleanly."""
    ld = lead or {}
    cid = campaign_id or ld.get("campaign_id")
    icp = ld.get("icp_description") or ld.get("icp") or ""
    offer = ld.get("offer_description") or ld.get("offer") or ""
    strat = ld.get("strategy_json")
    loc = ld.get("target_location") or ld.get("location") or ""
    cname = ld.get("campaign_name") or ""
    if cid and (not icp or not offer or not strat or not cname):
        try:
            from database import get_connection
            conn = get_connection()
            row = conn.execute("SELECT * FROM campaigns WHERE id = ? LIMIT 1", (int(cid),)).fetchone()
            conn.close()
            if row:
                crow = dict(row)
                icp = icp or crow.get("icp_description") or ""
                offer = offer or crow.get("offer_description") or crow.get("offer") or ""
                strat = strat or crow.get("strategy_json")
                loc = loc or crow.get("target_location") or ""
                cname = cname or crow.get("name") or ""
        except Exception:
            pass
    return resolve_campaign_profile(
        campaign_id=cid,
        icp=icp,
        offer=offer,
        name=cname,
        location=loc,
        strategy_json=strat,
    )


def create_flowsentinel_preset_campaign(app_base_url: str = "https://flowsentinel.io") -> int:
    """
    Idempotently provisions an OutboundOS self-serve FlowSentinel campaign
    so email + social waves can pitch the live <25s checker with zero human calls.
    """
    clean_url = (app_base_url or "https://flowsentinel.io").strip().rstrip("/")
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id FROM campaigns WHERE name LIKE 'FlowSentinel%' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row:
            return int(row[0])
        strategy = {
            "campaign_mode": "self_serve_saas",
            "conversion_goal": "free_trial",
            "handoff_policy": "self_serve_checkout",
            "proof_url": f"{clean_url}/?url=",
            "trial_url": f"{clean_url}/#proof",
            "decision_maker": "Founder / Head of Growth / Ecommerce Ops",
            "one_company_per_area": False,
        }
        cur = conn.execute(
            """
            INSERT INTO campaigns (name, offer_description, icp_description, target_location, status, strategy_json)
            VALUES (?, ?, ?, ?, 'active', ?)
            """,
            (
                "FlowSentinel Self-Serve Growth",
                "Silent Checkout, Lead-Form & Conversion-Flow Sentinel — flat $39/mo continuous verification with live 20s URL check and self-serve alerts",
                "SaaS founders, Shopify Plus/WooCommerce stores, B2B lead-gen clinics and digital agencies",
                "United States",
                json.dumps(strategy),
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()
