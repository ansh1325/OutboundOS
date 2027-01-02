import html
import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
CAMPAIGN_MEDIA_ROOT = BASE_DIR / "data" / "campaign_media"
MAX_MEDIA_BYTES = 4 * 1024 * 1024  # 4 MB per media asset (fast SMTP + inbox-safe)

ALLOWED_MEDIA_MIME: Dict[str, str] = {
    ".gif": "image/gif",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

BUILTIN_MEDIA_ASSETS: Dict[str, Dict[str, Any]] = {
    "outboundos-demo.gif": {
        "path": BASE_DIR / "static" / "screenshots" / "outboundos-demo.gif",
        "mime_type": "image/gif",
        "label": "OutboundOS Live Walkthrough (GIF)",
    },
    "sample_burst_pipe.jpg": {
        "path": BASE_DIR / "static" / "demo" / "sample_burst_pipe.jpg",
        "mime_type": "image/jpeg",
        "label": "Water Damage Photo Intake Sample (JPG)",
    },
    "chat-workspace.png": {
        "path": BASE_DIR / "static" / "screenshots" / "chat-workspace.png",
        "mime_type": "image/png",
        "label": "AI Campaign Workspace Preview (PNG)",
    },
    "connect-domains.png": {
        "path": BASE_DIR / "static" / "screenshots" / "connect-domains.png",
        "mime_type": "image/png",
        "label": "Multi-Inbox Pool Architecture (PNG)",
    },
}

AUDIENCE_PRESETS: Dict[str, Dict[str, Any]] = {
    "local_trades": {
        "key": "local_trades",
        "label": "Home Services & Local Trades",
        "audience_desc": "Owners at plumbing, HVAC, roofing, and water damage restoration shops.",
        "default_offer": "24/7 Missed-Call Recovery & Emergency Photo Intake",
        "default_icp": "US Water Damage Restoration & Plumbing Contractors",
        "campaign_mode": "missed_call_restoration",
        "account_tag": "general",
        "followups_per_lead": 4,
        "send_windows": [[7.0, 12.0]],
        "one_company_per_area": True,
        "allow_sundays": False,
        "allow_career_roles": False,
        "strict_inbox_isolation": False,
        "conversion_goal": "meeting_booked",
        "recommended_media": ["outboundos-demo.gif", "sample_burst_pipe.jpg"],
    },
    "saas_founders": {
        "key": "saas_founders",
        "label": "SaaS & Tech Founders",
        "audience_desc": "Founders, CEOs, and heads of growth at B2B software companies.",
        "default_offer": "AI Outbound & Automated Pipeline Engine",
        "default_icp": "B2B SaaS Founders & Heads of Growth",
        "campaign_mode": "general_b2b",
        "account_tag": "saas",
        "followups_per_lead": 4,
        "send_windows": [[8.0, 12.0]],
        "one_company_per_area": False,
        "allow_sundays": False,
        "allow_career_roles": False,
        "strict_inbox_isolation": False,
        "conversion_goal": "demo_reply",
        "recommended_media": ["outboundos-demo.gif", "chat-workspace.png"],
    },
    "ecommerce_brands": {
        "key": "ecommerce_brands",
        "label": "E-Commerce & DTC Brands",
        "audience_desc": "Founders and operators at Shopify & DTC consumer brands.",
        "default_offer": "Automated Retention & Recovery Workflows",
        "default_icp": "Shopify & DTC E-Commerce Brand Owners",
        "campaign_mode": "general_b2b",
        "account_tag": "ecom",
        "followups_per_lead": 4,
        "send_windows": [[8.5, 12.0]],
        "one_company_per_area": False,
        "allow_sundays": False,
        "allow_career_roles": False,
        "strict_inbox_isolation": False,
        "conversion_goal": "self_serve_trial",
        "recommended_media": ["outboundos-demo.gif"],
    },
    "agencies_consultants": {
        "key": "agencies_consultants",
        "label": "Agencies & Consultants",
        "audience_desc": "Owners of digital marketing, SEO, web, and recruiting agencies.",
        "default_offer": "White-Label Client Acquisition & Follow-Up System",
        "default_icp": "B2B Marketing & Software Agency Owners",
        "campaign_mode": "general_b2b",
        "account_tag": "agency",
        "followups_per_lead": 4,
        "send_windows": [[8.0, 12.0]],
        "one_company_per_area": True,
        "allow_sundays": False,
        "allow_career_roles": False,
        "strict_inbox_isolation": False,
        "conversion_goal": "meeting_booked",
        "recommended_media": ["outboundos-demo.gif", "connect-domains.png"],
    },
    "job_search": {
        "key": "job_search",
        "label": "Job Search & Internships",
        "audience_desc": "Engineering leaders & startup founders (strictly isolated career inboxes).",
        "default_offer": "Python & AI Systems Engineering Internship / Builder Role",
        "default_icp": "AI & SaaS Engineering Founders",
        "campaign_mode": "job_search",
        "account_tag": "career",
        "followups_per_lead": 2,
        "send_windows": [[8.0, 12.0]],
        "one_company_per_area": False,
        "allow_sundays": False,
        "allow_career_roles": True,
        "strict_inbox_isolation": True,
        "conversion_goal": "interview_booked",
        "recommended_media": [],
    },
    "custom": {
        "key": "custom",
        "label": "Custom B2B Persona",
        "audience_desc": "Define any custom buyer persona, copy rules, send windows, and inbox pool.",
        "default_offer": "Custom B2B Offer",
        "default_icp": "Target Business Decision Makers",
        "campaign_mode": "general_b2b",
        "account_tag": "general",
        "followups_per_lead": 4,
        "send_windows": [[5.0, 12.0]],
        "one_company_per_area": False,
        "allow_sundays": False,
        "allow_career_roles": False,
        "strict_inbox_isolation": False,
        "conversion_goal": "meeting_booked",
        "multi_thread_enabled": False,
        "multi_thread_mode": "separate",
        "multi_thread_max_contacts": 4,
        "proof_of_work": "",
        "recommended_media": ["outboundos-demo.gif"],
    },
    "enterprise_abm": {
        "key": "enterprise_abm",
        "label": "Enterprise Multi-Thread (Adobe / Salesforce / Shopify)",
        "audience_desc": "Targets up to 4 verified stakeholders per enterprise account with researched company angle + proof of work.",
        "default_offer": "AI Workflow Automation & Pipeline Infrastructure",
        "default_icp": "VP Growth, Head of Sales Ops, RevOps Director, CTO at Enterprise Software",
        "campaign_mode": "general_b2b",
        "account_tag": "enterprise",
        "followups_per_lead": 4,
        "send_windows": [[7.5, 11.5]],
        "one_company_per_area": False,
        "allow_sundays": False,
        "allow_career_roles": False,
        "strict_inbox_isolation": False,
        "conversion_goal": "demo_reply",
        "multi_thread_enabled": True,
        "multi_thread_mode": "separate",
        "multi_thread_max_contacts": 4,
        "proof_of_work": "",
        "recommended_media": ["outboundos-demo.gif", "chat-workspace.png"],
    },
}


def parse_strategy_dict(raw_strategy: Any) -> Dict[str, Any]:
    """Safely parses strategy_json into a mutable dictionary."""
    if isinstance(raw_strategy, dict):
        return dict(raw_strategy)
    if isinstance(raw_strategy, str) and raw_strategy.strip():
        try:
            parsed = json.loads(raw_strategy)
            if isinstance(parsed, dict):
                return dict(parsed)
        except Exception:
            pass
    return {}


def _sanitize_media_filename(filename: str) -> str:
    base = Path(str(filename or "")).name.strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base)
    return cleaned[:100]


def validate_image_bytes(filename: str, raw_bytes: bytes) -> Tuple[bool, str, str]:
    """Validates image/GIF uploads by extension, size limit, and authentic file magic bytes."""
    clean_name = _sanitize_media_filename(filename)
    ext = Path(clean_name).suffix.lower()
    if ext not in ALLOWED_MEDIA_MIME:
        return False, "", f"Unsupported media extension '{ext}'. Allowed: .gif, .png, .jpg, .jpeg, .webp"
    if not raw_bytes or len(raw_bytes) < 12:
        return False, "", "Uploaded media file is empty or too small."
    if len(raw_bytes) > MAX_MEDIA_BYTES:
        return False, "", f"File exceeds {MAX_MEDIA_BYTES // (1024 * 1024)} MB safety cap for inbox deliverability."

    head = raw_bytes[:16]
    if ext == ".gif" and not (head.startswith(b"GIF87a") or head.startswith(b"GIF89a")):
        return False, "", "Invalid GIF header bytes."
    if ext == ".png" and not head.startswith(b"\x89PNG\r\n\x1a\n"):
        return False, "", "Invalid PNG header bytes."
    if ext in (".jpg", ".jpeg") and not head.startswith(b"\xff\xd8\xff"):
        return False, "", "Invalid JPEG header bytes."
    if ext == ".webp" and not (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
        return False, "", "Invalid WEBP header bytes."

    return True, ALLOWED_MEDIA_MIME[ext], clean_name


def _get_media_root() -> Path:
    """Keeps uploaded campaign media scoped alongside the active database directory (cleanly isolated in tests)."""
    try:
        from config import settings
        db_parent = Path(str(settings.DATABASE_PATH)).resolve().parent
        if db_parent.exists() or "data" in str(db_parent).lower():
            return (db_parent / "campaign_media").resolve()
    except Exception:
        pass
    return CAMPAIGN_MEDIA_ROOT.resolve()


def _campaign_media_dir(campaign_id: int) -> Path:
    root_res = _get_media_root()
    d = (root_res / f"campaign_{int(campaign_id)}").resolve()
    d.relative_to(root_res)
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_builtin_media_assets() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for key, meta in BUILTIN_MEDIA_ASSETS.items():
        p: Path = meta["path"]
        out.append({
            "filename": key,
            "label": meta["label"],
            "mime_type": meta["mime_type"],
            "exists": p.exists(),
            "size_bytes": p.stat().st_size if p.exists() else 0,
            "is_gif": meta["mime_type"] == "image/gif",
            "preview_url": f"/static/{'screenshots' if 'screenshots' in str(p) else 'demo'}/{p.name}",
        })
    return out


def list_campaign_media(campaign_id: int) -> List[Dict[str, Any]]:
    cdir = _campaign_media_dir(campaign_id)
    items: List[Dict[str, Any]] = []
    for p in sorted(cdir.iterdir(), key=lambda x: x.name.lower()):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        mime = ALLOWED_MEDIA_MIME.get(ext)
        if not mime:
            continue
        items.append({
            "filename": p.name,
            "mime_type": mime,
            "size_bytes": p.stat().st_size,
            "is_gif": mime == "image/gif",
            "url": f"/api/campaigns/{int(campaign_id)}/media/file/{p.name}",
        })
    return items


def save_campaign_media_file(campaign_id: int, filename: str, raw_bytes: bytes) -> Dict[str, Any]:
    ok, mime, clean_name = validate_image_bytes(filename, raw_bytes)
    if not ok:
        raise ValueError(mime or clean_name)
    cdir = _campaign_media_dir(campaign_id)
    dest = (cdir / clean_name).resolve()
    dest.relative_to(cdir)
    dest.write_bytes(raw_bytes)
    return {
        "filename": clean_name,
        "mime_type": mime,
        "size_bytes": len(raw_bytes),
        "is_gif": mime == "image/gif",
        "url": f"/api/campaigns/{int(campaign_id)}/media/file/{clean_name}",
    }


def attach_builtin_media_to_campaign(campaign_id: int, asset_key: str) -> Dict[str, Any]:
    clean_key = _sanitize_media_filename(asset_key)
    meta = BUILTIN_MEDIA_ASSETS.get(clean_key)
    if not meta:
        raise ValueError(f"Unknown built-in asset '{asset_key}'.")
    src: Path = meta["path"]
    if not src.exists():
        raise ValueError(f"Built-in asset missing on disk: {clean_key}")
    cdir = _campaign_media_dir(campaign_id)
    dest = (cdir / clean_key).resolve()
    dest.relative_to(cdir)
    shutil.copyfile(src, dest)
    return {
        "filename": clean_key,
        "mime_type": meta["mime_type"],
        "size_bytes": dest.stat().st_size,
        "is_gif": meta["mime_type"] == "image/gif",
        "url": f"/api/campaigns/{int(campaign_id)}/media/file/{clean_key}",
    }


def delete_campaign_media(campaign_id: int, filename: str) -> bool:
    clean_name = _sanitize_media_filename(filename)
    if not clean_name:
        return False
    cdir = _campaign_media_dir(campaign_id)
    target = (cdir / clean_name).resolve()
    target.relative_to(cdir)
    if target.exists() and target.is_file():
        target.unlink()
        return True
    return False


def get_campaign_media_file_path(campaign_id: int, filename: str) -> Optional[Path]:
    clean_name = _sanitize_media_filename(filename)
    if not clean_name:
        return None
    cdir = _campaign_media_dir(campaign_id)
    target = (cdir / clean_name).resolve()
    try:
        target.relative_to(cdir)
    except ValueError:
        return None
    if target.exists() and target.is_file() and target.suffix.lower() in ALLOWED_MEDIA_MIME:
        return target
    # Also allow clean read fallback to known built-in library files when referenced explicitly
    meta = BUILTIN_MEDIA_ASSETS.get(clean_name)
    if meta and meta["path"].exists():
        return meta["path"]
    return None


def extract_campaign_rules(strategy_json: Any) -> Dict[str, Any]:
    """Extracts normalized per-campaign rules & automatic GIF/image media settings."""
    strat = parse_strategy_dict(strategy_json)
    audience_type = str(strat.get("audience_type") or "").strip().lower()
    if audience_type not in AUDIENCE_PRESETS:
        mode_raw = str(strat.get("campaign_mode") or "").strip().lower()
        audience_type = "job_search" if mode_raw == "job_search" else ("local_trades" if mode_raw == "missed_call_restoration" else "custom")

    preset = AUDIENCE_PRESETS[audience_type]
    raw_fu = strat.get("followups_per_lead", preset["followups_per_lead"])
    try:
        followups_per_lead = max(1, min(4, int(raw_fu)))
    except Exception:
        followups_per_lead = 4

    try:
        daily_cap_override = max(0, min(50000, int(strat.get("daily_cap_override") or 0)))
    except Exception:
        daily_cap_override = 0

    try:
        min_lead_score = max(0, min(100, int(strat.get("min_lead_score") or 0)))
    except Exception:
        min_lead_score = 0

    media_enabled = bool(strat.get("media_enabled", False))
    media_mode = str(strat.get("media_mode") or "inline").strip().lower()
    if media_mode not in ("inline", "attachment"):
        media_mode = "inline"

    raw_steps = strat.get("media_steps")
    if isinstance(raw_steps, list):
        media_steps = sorted({int(s) for s in raw_steps if str(s).isdigit() and 1 <= int(s) <= 5})
    else:
        # Touch 1 stays pure plain text by default; GIF/image visual proof activates on Touch 2 & 3 follow-ups
        media_steps = [2, 3]

    raw_files = strat.get("media_files")
    if isinstance(raw_files, list):
        media_files = [_sanitize_media_filename(x) for x in raw_files if _sanitize_media_filename(x)]
    else:
        media_files = []

    raw_windows = strat.get("send_windows")
    send_windows: List[List[float]] = []
    if isinstance(raw_windows, list):
        for pair in raw_windows:
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                try:
                    st = max(0.0, min(23.5, float(pair[0])))
                    en = max(st + 0.5, min(24.0, float(pair[1])))
                    send_windows.append([st, en])
                except Exception:
                    pass
    if not send_windows:
        send_windows = preset["send_windows"]

    allowed_ids: Optional[List[int]] = None
    if isinstance(strat.get("allowed_account_ids"), list) and strat["allowed_account_ids"]:
        allowed_ids = [int(x) for x in strat["allowed_account_ids"] if str(x).isdigit()]

    mt_mode = str(strat.get("multi_thread_mode") or preset.get("multi_thread_mode") or "separate").strip().lower()
    if mt_mode not in ("separate", "cc_chain"):
        mt_mode = "separate"
    try:
        mt_max = max(1, min(6, int(strat.get("multi_thread_max_contacts", preset.get("multi_thread_max_contacts", 4)) or 4)))
    except Exception:
        mt_max = 4

    return {
        "audience_type": audience_type,
        "campaign_mode": str(strat.get("campaign_mode") or preset["campaign_mode"]).strip().lower(),
        "account_tag": str(strat.get("account_tag") or preset["account_tag"]).strip().lower() or "general",
        "allowed_account_ids": allowed_ids,
        "strict_inbox_isolation": bool(strat.get("strict_inbox_isolation", preset["strict_inbox_isolation"])),
        "followups_per_lead": followups_per_lead,
        "max_cold_touches": followups_per_lead + 1,
        "daily_cap_override": daily_cap_override,
        "min_lead_score": min_lead_score,
        "allow_sundays": bool(strat.get("allow_sundays", strat.get("allow_weekends", preset["allow_sundays"]))),
        "allow_weekends": bool(strat.get("allow_weekends", strat.get("allow_sundays", preset["allow_sundays"]))),
        "allow_career_roles": bool(strat.get("allow_career_roles", preset["allow_career_roles"])),
        "one_company_per_area": bool(strat.get("one_company_per_area", preset["one_company_per_area"])),
        "send_windows": send_windows,
        "conversion_goal": str(strat.get("conversion_goal") or preset["conversion_goal"]),
        "custom_copy_rules": str(strat.get("custom_copy_rules") or "").strip()[:600],
        "proof_of_work": str(strat.get("proof_of_work") or preset.get("proof_of_work") or "").strip()[:400],
        "why_now_hook": str(strat.get("why_now_hook") or "").strip()[:300],
        "multi_thread_enabled": bool(strat.get("multi_thread_enabled", preset.get("multi_thread_enabled", False))),
        "multi_thread_mode": mt_mode,
        "multi_thread_max_contacts": mt_max,
        "media_enabled": media_enabled,
        "media_mode": media_mode,
        "media_steps": media_steps,
        "media_files": media_files,
        "media_caption": str(strat.get("media_caption") or "").strip()[:160],
        "strict_person_email_only": bool(strat.get("strict_person_email_only", False)),
        "notify_all_replies": bool(strat.get("notify_all_replies", False)),
        "not_before_local": str(strat.get("not_before_local") or "").strip()[:40],
        "allow_long_copy": bool(strat.get("allow_long_copy", False)),
        "max_body_words": max(80, min(280, int(strat.get("max_body_words") or (220 if strat.get("allow_long_copy") else 120)))) if str(strat.get("max_body_words") or "").isdigit() else (220 if strat.get("allow_long_copy") else 120),
        "preserve_subject_case": bool(strat.get("preserve_subject_case", False)),
        "new_year_2027": bool(strat.get("new_year_2027", False)),
        "replenish_until_date": str(strat.get("replenish_until_date") or "").strip()[:10],
    }


def merge_campaign_rules(existing_strategy: Any, updates: Dict[str, Any]) -> Dict[str, Any]:
    """Merges incoming campaign rule updates safely into strategy_json without wiping existing keys."""
    base = parse_strategy_dict(existing_strategy)
    for k, v in (updates or {}).items():
        if v is not None:
            base[k] = v
    normalized = extract_campaign_rules(base)
    base.update(normalized)
    if base.get("allowed_account_ids") is None:
        base.pop("allowed_account_ids", None)
    return base


def resolve_media_for_step(
    campaign_id: Optional[int],
    strategy_json: Any,
    step: int,
) -> Dict[str, Any]:
    """
    Returns configured GIF/image attachments for a campaign & sequence step.
    Safe-by-default: returns empty attachments unless media_enabled=True AND step in media_steps.
    """
    rules = extract_campaign_rules(strategy_json)
    if not rules["media_enabled"] or int(step) not in rules["media_steps"]:
        return {"enabled": False, "mode": rules["media_mode"], "attachments": [], "caption": ""}

    selected_paths: List[Path] = []
    seen_names: set = set()
    candidates = list(rules["media_files"])

    # If user turned Auto Media ON and selected files exist in the campaign media dir, auto-load them
    if (not candidates) and campaign_id is not None:
        for item in list_campaign_media(int(campaign_id)):
            candidates.append(item["filename"])

    for fname in candidates:
        clean_f = _sanitize_media_filename(fname)
        if not clean_f or clean_f in seen_names:
            continue
        p = get_campaign_media_file_path(int(campaign_id), clean_f) if campaign_id is not None else None
        if p is None:
            meta = BUILTIN_MEDIA_ASSETS.get(clean_f)
            if meta and meta["path"].exists():
                p = meta["path"]
        if p is not None and p.exists() and p.is_file():
            ext = p.suffix.lower()
            mime = ALLOWED_MEDIA_MIME.get(ext)
            if mime:
                seen_names.add(clean_f)
                selected_paths.append(p)
        if len(selected_paths) >= 3:
            break

    attachments: List[Dict[str, Any]] = []
    for idx, p in enumerate(selected_paths):
        mime = ALLOWED_MEDIA_MIME.get(p.suffix.lower(), "application/octet-stream")
        safe_cid = re.sub(r"[^A-Za-z0-9._-]+", "", p.stem)[:32] or f"media{idx + 1}"
        attachments.append({
            "path": str(p),
            "filename": p.name,
            "mime_type": mime,
            "cid": f"outbound_media_{idx + 1}_{safe_cid}@outboundos.local",
        })

    return {
        "enabled": bool(attachments),
        "mode": rules["media_mode"],
        "attachments": attachments,
        "caption": rules["media_caption"],
    }


def build_inline_media_html(
    plain_body: str,
    attachments: List[Dict[str, Any]],
    caption: str = "",
) -> str:
    """
    Renders a minimal clean HTML sibling purely for CID inline GIF/image display.
    Contains ZERO external URLs, ZERO tracking pixels, ZERO styling bloat.
    """
    safe_text_html = html.escape(plain_body or "").replace("\n", "<br>\n")
    img_blocks = []
    for att in attachments:
        cid = html.escape(str(att.get("cid") or ""))
        alt_txt = html.escape(caption or att.get("filename") or "Preview")
        if cid:
            img_blocks.append(
                f'<div style="margin-top:12px;"><img src="cid:{cid}" alt="{alt_txt}" style="max-width:520px;width:100%;height:auto;border-radius:8px;display:block;" /></div>'
            )
    imgs_html = "\n".join(img_blocks)
    return (
        "<!DOCTYPE html><html><body style=\"font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.5;color:#111111;\">"
        f"<div>{safe_text_html}</div>\n{imgs_html}"
        "</body></html>"
    )
