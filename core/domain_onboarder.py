import csv
import io
import os
import re
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from config import BASE_DIR, settings
from database import add_email_account, get_connection
from core.llm_client import llm

PROVIDER_SMTP_DEFAULTS: Dict[str, Tuple[str, int]] = {
    "gmail": ("smtp.gmail.com", 587),
    "google": ("smtp.gmail.com", 587),
    "namecheap": ("mail.privateemail.com", 587),
    "privateemail": ("mail.privateemail.com", 587),
    "outlook": ("smtp.office365.com", 587),
    "office365": ("smtp.office365.com", 587),
    "zoho": ("smtp.zoho.com", 587),
}

ENV_KEY_MAP: Dict[str, str] = {
    "groq": "GROQ_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "cerebras": "CEREBRAS_API_KEY",
    "nvidia": "NVIDIA_API_KEY",
    "sambanova": "SAMBANOVA_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "glm": "ZHIPU_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}


def detect_smtp_for_email(email_addr: str, provider_hint: str = "auto") -> Tuple[str, int]:
    """Resolves SMTP host and port from provider hint or email domain."""
    hint = (provider_hint or "auto").strip().lower()
    if hint in PROVIDER_SMTP_DEFAULTS:
        return PROVIDER_SMTP_DEFAULTS[hint]

    domain = email_addr.split("@")[-1].strip().lower() if "@" in email_addr else ""
    if domain in ("gmail.com", "googlemail.com"):
        return ("smtp.gmail.com", 587)
    if domain in ("outlook.com", "hotmail.com", "live.com", "msn.com"):
        return ("smtp.office365.com", 587)
    if domain in ("zoho.com", "zohomail.com"):
        return ("smtp.zoho.com", 587)
    # Default for custom bought domains (Namecheap PrivateEmail is most common)
    return ("mail.privateemail.com", 587)


def get_pool_warmup_math(account_count: Optional[int] = None) -> Dict[str, Any]:
    """
    Calculates realistic peer-to-peer warmup capacity and cold outreach graduation math
    for any pool size (e.g. 2 accounts vs 20 vs 100 Namecheap domains).
    """
    if account_count is None:
        conn = get_connection()
        try:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) as cnt FROM email_accounts WHERE status IN ('active', 'warmup_only')")
            account_count = cur.fetchone()["cnt"]
        finally:
            conn.close()

    n = max(0, int(account_count))
    if n == 0:
        p2p_per_inbox = 0
        note = "No active accounts connected yet. Connect at least 2 accounts to enable $0 peer-to-peer warmup."
    elif n == 1:
        p2p_per_inbox = 0
        note = "With 1 account, P2P warmup is disabled (need at least 2 accounts so they can reply to each other)."
    elif n == 2:
        p2p_per_inbox = 3
        note = (
            "With 2 accounts, each inbox only has 1 peer partner. To stay natural and avoid bot patterns, "
            "each inbox exchanges ~2-4 peer warmup emails/day (6 total across the pair). Add more domains anytime to scale."
        )
    elif n <= 5:
        p2p_per_inbox = 4
        note = f"With {n} accounts ({n - 1} peers each), each inbox safely exchanges ~4 peer warmup emails/day."
    else:
        p2p_per_inbox = 6
        note = f"With {n} accounts ({n - 1} peers each), full peer-mesh warmup runs at 6+ varied threads/day per inbox."

    return {
        "account_count": n,
        "p2p_warmup_per_inbox_per_day": p2p_per_inbox,
        "total_p2p_warmup_per_day": n * p2p_per_inbox,
        "graduated_cold_min_per_day": n * 30,
        "graduated_cold_max_per_day": n * 30,
        "schedules": {
            "28_day_new_domain": "Days 1-21 (3 full weeks): 0 cold (pure warmup) -> Days 22-24: 15/day -> Days 25-27: 24/day -> Day 28+: max 30/day",
            "14_day_aged_domain": "Days 1-7: 10/day -> Days 8-14: 20/day -> Days 15-18: 26/day -> Day 21+: max 30/day",
            "0_day_no_warmup": "Immediate sending capped strictly at 30 cold emails/day/inbox (add more inboxes to scale)",
        },
        "note": note + " Rule: NEVER push past 30/day per inbox; add more primary + standby backup inboxes to scale.",
    }


def bulk_import_accounts_from_text(
    raw_text: str,
    provider: str = "auto",
    warmup_days: int = 28,
    max_daily_limit: int = 30,
    display_name: str = "Growth Team",
    account_tag: str = "general",
    reserve_backup_count: int = 0,
) -> Dict[str, Any]:
    """
    Bulk-imports 1 to 100+ email accounts from pasted lines or CSV:
    Supports:
      - email,password
      - email:password
      - email,password,smtp_host,smtp_port,display_name
      - CSV with headers (email, password, smtp_host, smtp_port, display_name)
    """
    text = (raw_text or "").strip()
    if not text:
        return {"success": False, "error": "No email accounts provided.", "added": 0}

    warmup_mode_map = {28: 1, 21: 1, 14: 2, 0: 0}
    is_warmup = warmup_mode_map.get(int(warmup_days), 1)
    daily_limit = max(1, min(30, int(max_daily_limit or 30)))

    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    parsed_rows: List[Dict[str, Any]] = []
    skipped: List[str] = []

    # Check if headered CSV
    first_low = lines[0].lower()
    if "email" in first_low and ("," in first_low or "\t" in first_low):
        delim = "\t" if "\t" in lines[0] else ","
        reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delim)
        for row in reader:
            norm = {str(k).strip().lower(): (v or "").strip() for k, v in row.items() if k}
            em = norm.get("email") or norm.get("smtp_user") or ""
            pw = norm.get("password") or norm.get("smtp_password") or norm.get("app_password") or ""
            if "@" not in em or not pw:
                skipped.append(em or "invalid_row")
                continue
            def_host, def_port = detect_smtp_for_email(em, provider)
            host = norm.get("smtp_host") or norm.get("host") or def_host
            try:
                port = int(norm.get("smtp_port") or norm.get("port") or def_port)
            except ValueError:
                port = def_port
            dname = norm.get("display_name") or norm.get("name") or display_name
            parsed_rows.append({"email": em, "password": pw, "host": host, "port": port, "name": dname})
    else:
        for ln in lines:
            # Support email,password,host,port,name (comma/semicolon/tab) and email:password
            if any(sep in ln for sep in (",", ";", "\t")):
                parts = [p.strip() for p in re.split(r"[,;\t]", ln, maxsplit=4) if p.strip()]
            elif ":" in ln:
                parts = [p.strip() for p in ln.split(":", 1) if p.strip()]
            else:
                parts = []
            if len(parts) < 2 or "@" not in parts[0]:
                skipped.append(ln[:40])
                continue
            em = parts[0]
            pw = parts[1]
            def_host, def_port = detect_smtp_for_email(em, provider)
            host = parts[2] if len(parts) >= 3 else def_host
            try:
                port = int(parts[3]) if len(parts) >= 4 else def_port
            except ValueError:
                port = def_port
            dname = parts[4] if len(parts) >= 5 else display_name
            parsed_rows.append({"email": em, "password": pw, "host": host, "port": port, "name": dname})

    added_ids: List[int] = []
    res_bkp = max(0, min(len(parsed_rows) // 2 if len(parsed_rows) > 1 else 0, int(reserve_backup_count or 0)))
    primary_cut = len(parsed_rows) - res_bkp
    for idx_r, item in enumerate(parsed_rows):
        acc_id = add_email_account(
            email=item["email"],
            smtp_user=item["email"],
            smtp_pass=item["password"],
            smtp_host=item["host"],
            smtp_port=item["port"],
            name=item["name"],
            is_warmup=is_warmup,
            daily_limit=daily_limit,
            account_tag=account_tag,
            is_backup=(idx_r >= primary_cut),
        )
        added_ids.append(acc_id)

    try:
        from core.auto_scheduler import auto_scheduler
        if added_ids:
            auto_scheduler.request_early_cycle("bulk_accounts_connected")
    except Exception:
        pass

    warmup_math = get_pool_warmup_math()
    return {
        "success": True,
        "added": len(added_ids),
        "skipped": len(skipped),
        "warmup_days": int(warmup_days),
        "max_daily_limit": daily_limit,
        "warmup_math": warmup_math,
    }


def _mask_key(val: str) -> str:
    if not val:
        return ""
    if len(val) <= 8:
        return "*" * len(val)
    return f"{val[:4]}...{val[-4:]}"


def get_llm_config_status() -> Dict[str, Any]:
    """Returns active provider and masked status of configured API keys."""
    return {
        "active_provider": settings.DEFAULT_LLM_PROVIDER,
        "cal_link": settings.CALCOM_LINK,
        "providers": {
            "groq": {"configured": bool(settings.GROQ_API_KEY), "masked": _mask_key(settings.GROQ_API_KEY), "model": settings.GROQ_MODEL},
            "gemini": {"configured": bool(settings.GEMINI_API_KEY), "masked": _mask_key(settings.GEMINI_API_KEY), "model": "gemini-2.5-flash"},
            "cerebras": {"configured": bool(getattr(settings, "CEREBRAS_API_KEY", "")), "masked": _mask_key(getattr(settings, "CEREBRAS_API_KEY", "")), "model": getattr(settings, "CEREBRAS_MODEL", "gpt-oss-120b")},
            "nvidia": {"configured": bool(getattr(settings, "NVIDIA_API_KEY", "")), "masked": _mask_key(getattr(settings, "NVIDIA_API_KEY", "")), "model": getattr(settings, "NVIDIA_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b")},
            "sambanova": {"configured": bool(getattr(settings, "SAMBANOVA_API_KEY", "")), "masked": _mask_key(getattr(settings, "SAMBANOVA_API_KEY", "")), "model": getattr(settings, "SAMBANOVA_MODEL", "Meta-Llama-3.3-70B-Instruct")},
            "mistral": {"configured": bool(getattr(settings, "MISTRAL_API_KEY", "")), "masked": _mask_key(getattr(settings, "MISTRAL_API_KEY", "")), "model": getattr(settings, "MISTRAL_MODEL", "mistral-small-latest")},
            "openrouter": {"configured": bool(settings.OPENROUTER_API_KEY), "masked": _mask_key(settings.OPENROUTER_API_KEY), "model": settings.OPENROUTER_MODEL},
            "glm": {"configured": bool(settings.ZHIPU_API_KEY), "masked": _mask_key(settings.ZHIPU_API_KEY), "model": settings.GLM_MODEL},
            "openai": {"configured": bool(settings.OPENAI_API_KEY), "masked": _mask_key(settings.OPENAI_API_KEY), "model": settings.OPENAI_MODEL},
            "anthropic": {"configured": bool(settings.ANTHROPIC_API_KEY), "masked": _mask_key(settings.ANTHROPIC_API_KEY), "model": settings.ANTHROPIC_MODEL},
            "ollama": {"configured": True, "masked": settings.OLLAMA_BASE_URL, "model": settings.OLLAMA_MODEL},
        },
        "anymailfinder_configured": bool(getattr(settings, "ANYMAILFINDER_API_KEY", "")),
        "anymailfinder_masked": _mask_key(getattr(settings, "ANYMAILFINDER_API_KEY", "")),
    }


def save_llm_config(provider: str, api_key: str = "", cal_link: Optional[str] = None, anymailfinder_api_key: Optional[str] = None) -> Dict[str, Any]:
    """Saves API key & provider to .env and hot-reloads settings + llm singleton immediately."""
    def _clean_env_val(raw_val: str) -> str:
        return (raw_val or "").replace("\r", "").replace("\n", "").strip()

    prov = _clean_env_val(provider or "auto").lower()
    env_path = BASE_DIR / ".env"
    example_path = BASE_DIR / ".env.example"

    if not env_path.exists() and example_path.exists():
        env_path.write_text(example_path.read_text(encoding="utf-8"), encoding="utf-8")
    elif not env_path.exists():
        env_path.write_text("", encoding="utf-8")

    lines = env_path.read_text(encoding="utf-8").splitlines()
    updates: Dict[str, str] = {"DEFAULT_LLM_PROVIDER": prov}

    clean_key = _clean_env_val(api_key or "")
    if prov in ENV_KEY_MAP and clean_key:
        updates[ENV_KEY_MAP[prov]] = clean_key
    if cal_link and _clean_env_val(cal_link):
        updates["CALCOM_LINK"] = _clean_env_val(cal_link)
    if anymailfinder_api_key and _clean_env_val(anymailfinder_api_key):
        updates["ANYMAILFINDER_API_KEY"] = _clean_env_val(anymailfinder_api_key)

    seen = set()
    new_lines: List[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            k = line.split("=", 1)[0].strip()
            if k in updates:
                new_lines.append(f"{k}={updates[k]}")
                seen.add(k)
                continue
        new_lines.append(line)

    for k, v in updates.items():
        if k not in seen:
            new_lines.append(f"{k}={v}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    # Hot-reload in-memory settings & LLM client
    for k, v in updates.items():
        os.environ[k] = v
        setattr(settings, k, v)

    llm.provider = settings.DEFAULT_LLM_PROVIDER
    llm.groq_key = settings.GROQ_API_KEY
    llm.zhipu_key = settings.ZHIPU_API_KEY
    llm.openrouter_key = settings.OPENROUTER_API_KEY
    llm.gemini_key = settings.GEMINI_API_KEY
    llm.cerebras_key = getattr(settings, "CEREBRAS_API_KEY", "")
    llm.nvidia_key = getattr(settings, "NVIDIA_API_KEY", "")
    llm.sambanova_key = getattr(settings, "SAMBANOVA_API_KEY", "")
    llm.mistral_key = getattr(settings, "MISTRAL_API_KEY", "")
    llm.openai_key = settings.OPENAI_API_KEY
    llm.anthropic_key = settings.ANTHROPIC_API_KEY

    return {"success": True, **get_llm_config_status()}


def check_sender_domains_dns_health() -> Dict[str, Any]:
    """Audits every unique sending domain in email_accounts for SPF and DMARC DNS records."""
    import dns.resolver
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT DISTINCT email FROM email_accounts WHERE status IN ('active', 'warmup_only')")
        emails = [r["email"] for r in cur.fetchall()]
    finally:
        conn.close()

    domains = sorted({e.split("@")[-1].strip().lower() for e in emails if "@" in e})
    results = []
    for dom in domains:
        has_spf = False
        has_dmarc = False
        try:
            for rdata in dns.resolver.resolve(dom, "TXT", lifetime=3.0):
                if "v=spf1" in str(rdata).lower():
                    has_spf = True
                    break
        except Exception:
            pass
        try:
            for rdata in dns.resolver.resolve(f"_dmarc.{dom}", "TXT", lifetime=3.0):
                if "v=dmarc1" in str(rdata).lower():
                    has_dmarc = True
                    break
        except Exception:
            pass
        results.append({"domain": dom, "spf": has_spf, "dmarc": has_dmarc, "ready": has_spf and has_dmarc})
    return {"domains_checked": len(results), "results": results}
