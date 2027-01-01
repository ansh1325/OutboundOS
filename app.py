import json
import os
import asyncio
from pathlib import Path
from fastapi import FastAPI, Request, HTTPException, UploadFile, File, Form
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import Optional, Dict, Any, List
from datetime import datetime, timedelta, timezone

from config import settings
from database import (
    init_db, get_connection, get_campaign_leads,
    get_lead_details, update_lead_status, add_email_account, get_all_email_accounts
)
from core.orchestrator import gtm_orchestrator
from core.feedback_loop import optimize_campaign_learning
from core.safe_mailer import safe_mailer
from core.sequence_manager import sequence_manager
from core.reply_agent import reply_agent
from core.account_pool import account_pool
from core.imap_poller import imap_poller
from core.clean_copywriter import generate_safe_sequence

app = FastAPI(title=settings.APP_NAME)


@app.middleware("http")
async def _security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    return response

# Optionally mount local client delivery module if present
try:
    from service_delivery.emergency_intake_app import intake_page, submit_intake, twilio_voice_webhook
    app.add_api_route("/intake/{client_slug}", intake_page, methods=["GET"], response_class=HTMLResponse)
    app.add_api_route("/api/intake/submit/{client_slug}", submit_intake, methods=["POST"])
    app.add_api_route("/webhook/twilio/voice/{client_slug}", twilio_voice_webhook, methods=["POST"])
except ImportError:
    pass

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

class LaunchCampaignRequest(BaseModel):
    offer: str
    icp: str
    location: Optional[str] = ""
    limit: Optional[int] = 3
    auto_send: Optional[bool] = False

class UpdateStatusRequest(BaseModel):
    lead_id: int
    status: str
    deal_value: Optional[float] = 0.0

class TestAnglesRequest(BaseModel):
    company_name: str
    website: str
    offer: str
    detected_pain: str
    decision_maker: Optional[str] = None
    icp: Optional[str] = None
    angle: Optional[str] = "friction"

class HandleReplyRequest(BaseModel):
    lead_id: int
    reply_text: str
    dry_run: bool = False

class SendEmailRequest(BaseModel):
    lead_id: int
    step: int = 1

class AddAccountRequest(BaseModel):
    email: str
    smtp_user: str
    smtp_password: str
    smtp_host: Optional[str] = "smtp.gmail.com"
    smtp_port: Optional[int] = 587
    display_name: Optional[str] = ""
    is_warmup: Optional[int] = 1
    daily_limit: Optional[int] = 30
    account_tag: Optional[str] = "general"
    is_backup: Optional[bool] = False

class BulkAddAccountsRequest(BaseModel):
    accounts: list[AddAccountRequest]

class ChatMessageRequest(BaseModel):
    session_id: Optional[str] = None
    message: str

class LLMSetupRequest(BaseModel):
    provider: str = "groq"
    api_key: str = ""
    cal_link: Optional[str] = None
    anymailfinder_api_key: Optional[str] = None

class BulkTextImportRequest(BaseModel):
    raw_text: str
    provider: str = "auto"
    warmup_days: int = 28
    max_daily_limit: int = 30
    display_name: str = "Growth Team"
    account_tag: str = "general"
    reserve_backup_count: int = 0

class CampaignStatusRequest(BaseModel):
    status: str

class AccountTagRequest(BaseModel):
    account_tag: str = "general"

class BulkTagAccountsRequest(BaseModel):
    account_ids: Optional[list[int]] = None
    from_tag: Optional[str] = None
    account_tag: str = "general"
    is_backup: Optional[bool] = None

class CreateCampaignRequest(BaseModel):
    name: str
    offer_description: str
    icp_description: str
    target_location: Optional[str] = "United States"
    status: Optional[str] = "active"
    audience_type: Optional[str] = "custom"
    campaign_mode: Optional[str] = None
    account_tag: Optional[str] = None
    allowed_account_ids: Optional[list[int]] = None
    strict_inbox_isolation: Optional[bool] = None
    followups_per_lead: Optional[int] = None
    daily_cap_override: Optional[int] = None
    min_lead_score: Optional[int] = None
    allow_sundays: Optional[bool] = None
    allow_career_roles: Optional[bool] = None
    one_company_per_area: Optional[bool] = None
    send_windows: Optional[list[list[float]]] = None
    conversion_goal: Optional[str] = None
    custom_copy_rules: Optional[str] = ""
    proof_of_work: Optional[str] = ""
    why_now_hook: Optional[str] = ""
    multi_thread_enabled: Optional[bool] = None
    multi_thread_mode: Optional[str] = None
    multi_thread_max_contacts: Optional[int] = None
    media_enabled: Optional[bool] = False
    media_mode: Optional[str] = "inline"
    media_steps: Optional[list[int]] = None
    media_files: Optional[list[str]] = None
    media_caption: Optional[str] = ""
    builtin_media_assets: Optional[list[str]] = None
    launch_hunter: Optional[bool] = False
    hunter_limit: Optional[int] = 5

class UpdateCampaignRulesRequest(BaseModel):
    name: Optional[str] = None
    offer_description: Optional[str] = None
    icp_description: Optional[str] = None
    target_location: Optional[str] = None
    status: Optional[str] = None
    audience_type: Optional[str] = None
    campaign_mode: Optional[str] = None
    account_tag: Optional[str] = None
    allowed_account_ids: Optional[list[int]] = None
    strict_inbox_isolation: Optional[bool] = None
    followups_per_lead: Optional[int] = None
    daily_cap_override: Optional[int] = None
    min_lead_score: Optional[int] = None
    allow_sundays: Optional[bool] = None
    allow_career_roles: Optional[bool] = None
    one_company_per_area: Optional[bool] = None
    send_windows: Optional[list[list[float]]] = None
    conversion_goal: Optional[str] = None
    custom_copy_rules: Optional[str] = None
    proof_of_work: Optional[str] = None
    why_now_hook: Optional[str] = None
    multi_thread_enabled: Optional[bool] = None
    multi_thread_mode: Optional[str] = None
    multi_thread_max_contacts: Optional[int] = None
    media_enabled: Optional[bool] = None
    media_mode: Optional[str] = None
    media_steps: Optional[list[int]] = None
    media_files: Optional[list[str]] = None
    media_caption: Optional[str] = None

class AttachBuiltinMediaRequest(BaseModel):
    asset_name: str
    enable_media: Optional[bool] = True
    media_mode: Optional[str] = None
    media_steps: Optional[list[int]] = None

class MoveStageRequest(BaseModel):
    lead_id: int
    stage_id: str
    deal_value: Optional[float] = None
    note: Optional[str] = ""

class LeadNoteRequest(BaseModel):
    note: str
    note_type: Optional[str] = "note"
    next_action: Optional[str] = ""
    next_action_at: Optional[str] = ""

class ManualReplyRequest(BaseModel):
    body: str
    attach_custom_demo: Optional[bool] = False

class HunterDomainRequest(BaseModel):
    domain: str
    full_name: Optional[str] = ""

class HunterVerifyRequest(BaseModel):
    email: str
    website_domain: Optional[str] = ""

class PermuteVerifyRequest(BaseModel):
    domain: str
    people: Optional[list[dict[str, Any]]] = None
    raw_names: Optional[str] = ""

class StakeholderSearchRequest(BaseModel):
    domain: str
    company_name: Optional[str] = ""
    titles: Optional[list[str]] = None
    limit: Optional[int] = 4
    save_to_campaign_id: Optional[int] = None
    thread_mode: Optional[str] = "separate"

class KillSwitchRequest(BaseModel):
    active: Optional[bool] = None
    enabled: Optional[bool] = None


class DotCommandRequest(BaseModel):
    text: str


class DotCallbackRequest(BaseModel):
    data: str


class HunterSaveLeadRequest(BaseModel):
    company_name: str
    email: str
    website: Optional[str] = ""
    location: Optional[str] = "United States"
    decision_maker: Optional[str] = ""
    campaign_id: Optional[int] = None

from core.auto_scheduler import auto_scheduler
from core.notifier import notifier

@app.on_event("startup")
async def on_startup():
    from core.power_manager import enable_always_on
    enable_always_on()
    init_db()
    auto_scheduler.start()
    try:
        await notifier.send_startup_alert("System Startup / Watchdog Online")
    except Exception as e:
        print(f"[Startup] Startup alert notice: {e}")

@app.on_event("shutdown")
def on_shutdown():
    from core.power_manager import disable_always_on
    disable_always_on()
    auto_scheduler.stop()

@app.get("/api/scheduler/status")
async def get_scheduler_status():
    """Returns live status of the 24-hour autonomous background scheduler."""
    return auto_scheduler.get_status()

@app.get("/api/dot/status")
async def get_telegram_dot_status():
    """Returns Personal Telegram Dot controller state, recent goals, and persistent memory."""
    from core.telegram_dot import telegram_dot
    from database import get_recent_agent_goals, get_dot_memories
    return {
        "telegram_configured": bool(telegram_dot.token),
        "polling_active": bool(telegram_dot._running),
        "bot_username": telegram_dot._bot_username,
        "telegram_url": f"https://t.me/{telegram_dot._bot_username}" if telegram_dot._bot_username else "",
        "authorized_chat_count": len(telegram_dot.allowed_chat_ids()),
        "recent_goals": get_recent_agent_goals(limit=8),
        "memories": get_dot_memories(limit=12),
    }


@app.post("/api/dot/command")
async def run_dot_command(req: DotCommandRequest):
    """Runs any Personal Dot command or plain-English instruction cleanly from the browser console."""
    from core.telegram_dot import telegram_dot
    msgs = await telegram_dot.run_local_command(req.text)
    return {"ok": True, "messages": msgs}


@app.post("/api/dot/callback")
async def run_dot_callback(req: DotCallbackRequest):
    """Executes any Personal Dot inline button or approval callback cleanly from the browser console."""
    from core.telegram_dot import telegram_dot
    msgs = await telegram_dot.run_local_callback(req.data)
    return {"ok": True, "messages": msgs}

@app.get("/api/dot/goals")
async def get_telegram_dot_goals():
    """Returns queued and completed autonomous Dot goals."""
    from database import get_recent_agent_goals
    return {"goals": get_recent_agent_goals(limit=25)}

@app.get("/api/dot/memory")
async def get_telegram_dot_memory():
    """Returns persistent standing rules stored in Dot memory."""
    from database import get_dot_memories
    return {"memories": get_dot_memories(limit=50)}

class ApolloSetupRequest(BaseModel):
    apollo_api_key: Optional[str] = None
    hunter_api_key: Optional[str] = None
    anymailfinder_api_key: Optional[str] = None
    serper_api_key: Optional[str] = None
    x_bearer_token: Optional[str] = None
    apify_api_token: Optional[str] = None
    linkedin_li_at: Optional[str] = None

@app.get("/api/apollo/status")
async def get_apollo_status():
    """Returns built-in 'Own Apollo' waterfall capabilities and optional external key status."""
    from core.apollo_engine import apollo_engine
    return apollo_engine.get_capabilities()

@app.post("/api/setup/apollo")
async def save_apollo_setup(req: ApolloSetupRequest):
    """Stores optional Apollo / Hunter / AnymailFinder / Serper / X / Apify / LinkedIn tokens cleanly into runtime & SQLite state."""
    from database import set_system_state
    from core.apollo_engine import apollo_engine
    field_map = (
        (req.apollo_api_key, "APOLLO_API_KEY", "apollo_api_key"),
        (req.hunter_api_key, "HUNTER_API_KEY", "hunter_api_key"),
        (req.anymailfinder_api_key, "ANYMAILFINDER_API_KEY", "anymailfinder_api_key"),
        (req.serper_api_key, "SERPER_API_KEY", "serper_api_key"),
        (req.x_bearer_token, "X_BEARER_TOKEN", "x_bearer_token"),
        (req.apify_api_token, "APIFY_API_TOKEN", "apify_api_token"),
        (req.linkedin_li_at, "LINKEDIN_LI_AT", "linkedin_li_at"),
    )
    for raw_v, attr_name, state_k in field_map:
        if raw_v is not None:
            val = raw_v.strip()
            setattr(settings, attr_name, val)
            set_system_state(state_k, val)
    return {"success": True, "capabilities": apollo_engine.get_capabilities()}

@app.post("/api/scheduler/trigger")
async def trigger_scheduler_cycle():
    """Manually triggers the outreach cycle immediately in background."""
    asyncio.create_task(auto_scheduler.trigger_cycle_now(trigger_source="manual_override"))
    return {"success": True, "message": "Autonomous outreach cadence triggered in background"}

@app.post("/api/warmup/trigger")
async def trigger_peer_warmup():
    """Manually triggers an internal peer warmup round across connected accounts."""
    from core.peer_warmup_engine import peer_warmup_engine
    res = await peer_warmup_engine.execute_p2p_warmup_round()
    return {"success": True, "result": res}

@app.get("/api/kill-switch")
async def get_kill_switch():
    """Returns status of the Emergency Outbound Kill Switch."""
    from database import get_kill_switch_status
    return {"kill_switch_active": get_kill_switch_status()}

@app.post("/api/kill-switch")
async def toggle_kill_switch(req: KillSwitchRequest):
    """Activates or deactivates the Emergency Kill Switch (Halts all outbound sending instantly)."""
    from database import set_kill_switch
    val = req.active if req.active is not None else req.enabled
    is_active = True if val is None else bool(val)
    set_kill_switch(is_active)
    return {"success": True, "kill_switch_active": is_active}

@app.get("/api/suppression-list")
async def get_suppression_list():
    """Returns permanent suppression list records."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id, email, reason, created_at FROM suppression_list ORDER BY id DESC LIMIT 100")
        records = [dict(r) for r in cursor.fetchall()]
        return {"suppression_list": records}
    finally:
        conn.close()

@app.get("/api/notifications")
async def get_system_notifications():
    """Returns system notifications and hot lead alerts."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM system_notifications ORDER BY id DESC LIMIT 50")
        notifs = [dict(r) for r in cursor.fetchall()]
        return {"notifications": notifs}
    finally:
        conn.close()

@app.get("/", response_class=HTMLResponse)
async def index():
    dashboard_file = TEMPLATES_DIR / "dashboard.html"
    if not dashboard_file.exists():
        raise HTTPException(status_code=404, detail="Dashboard template not found")
    return HTMLResponse(content=dashboard_file.read_text(encoding="utf-8"))

@app.get("/chat", response_class=HTMLResponse)
async def chat_ui():
    chat_file = TEMPLATES_DIR / "chat.html"
    if not chat_file.exists():
        raise HTTPException(status_code=404, detail="Chat template not found")
    return HTMLResponse(content=chat_file.read_text(encoding="utf-8"))


@app.get("/dot", response_class=HTMLResponse)
async def dot_console_ui():
    dot_file = TEMPLATES_DIR / "dot.html"
    if not dot_file.exists():
        raise HTTPException(status_code=404, detail="Personal Dot template not found")
    return HTMLResponse(content=dot_file.read_text(encoding="utf-8"))

@app.post("/api/chat/session")
async def create_chat_session():
    from core.targeting_chat import targeting_chat
    session = targeting_chat.create_session()
    return {
        "session_id": session["session_id"],
        "messages": session["messages"],
        "draft_plan": session["draft_plan"],
    }

@app.post("/api/chat/message")
async def send_chat_message(req: ChatMessageRequest):
    from core.targeting_chat import targeting_chat
    return await targeting_chat.process_message(
        session_id=req.session_id,
        user_message=req.message,
        launch_background=True,
    )

@app.get("/api/setup/llm")
async def get_llm_setup():
    from core.domain_onboarder import get_llm_config_status
    return get_llm_config_status()

@app.post("/api/setup/llm")
async def save_llm_setup(req: LLMSetupRequest):
    from core.domain_onboarder import save_llm_config
    return save_llm_config(
        provider=req.provider,
        api_key=req.api_key,
        cal_link=req.cal_link,
        anymailfinder_api_key=req.anymailfinder_api_key,
    )

@app.post("/api/accounts/bulk-import")
@app.post("/api/accounts/bulk-import-text")
async def bulk_import_accounts_text(req: BulkTextImportRequest):
    from core.domain_onboarder import bulk_import_accounts_from_text
    return bulk_import_accounts_from_text(
        raw_text=req.raw_text,
        provider=req.provider,
        warmup_days=req.warmup_days,
        max_daily_limit=min(30, max(1, int(req.max_daily_limit or 30))),
        display_name=req.display_name,
        account_tag=req.account_tag,
        reserve_backup_count=req.reserve_backup_count,
    )

@app.get("/api/accounts/warmup-math")
async def get_warmup_math(count: Optional[int] = None):
    from core.domain_onboarder import get_pool_warmup_math
    return get_pool_warmup_math(count)

@app.get("/api/accounts/dns-health")
async def get_sender_dns_health(domain: Optional[str] = None, dkim_selector: Optional[str] = None):
    """Audits sender domains (or explicit target domain) for MX, SPF, DKIM, and DMARC with copy-paste DNS fixes."""
    from core.domain_onboarder import check_sender_domains_dns_health
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, check_sender_domains_dns_health, domain, dkim_selector)

@app.get("/api/domains/dns-audit")
async def audit_domain_dns_endpoint(domain: Optional[str] = None, dkim_selector: Optional[str] = None):
    """Checks any sending domain (or connected pool domains) for MX, SPF, DKIM & DMARC readiness + exact DNS fixes."""
    from core.domain_onboarder import check_sender_domains_dns_health
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, check_sender_domains_dns_health, domain, dkim_selector)

@app.get("/audit/{slug}", response_class=HTMLResponse)
async def view_audit_funnel(slug: str):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT html_content, visits FROM funnels WHERE slug = ?", (slug,))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Page not found")
        visits = (row["visits"] or 0) + 1
        cursor.execute("UPDATE funnels SET visits = ? WHERE slug = ?", (visits, slug))
        conn.commit()
        return HTMLResponse(content=row["html_content"])
    finally:
        conn.close()

@app.post("/api/launch-campaign")
async def launch_campaign(req: LaunchCampaignRequest):
    try:
        result = await gtm_orchestrator.run_pipeline(
            offer=req.offer,
            icp=req.icp,
            location=req.location or "Austin, TX",
            lead_limit=req.limit or 3,
            auto_send_first_email=req.auto_send or False
        )
        return {
            "success": True,
            "campaign_id": result["campaign_id"],
            "leads_processed": result["leads_processed"]
        }
    except Exception as e:
        print(f"[LaunchCampaign] Error: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": "Campaign launch failed. Check server logs for details."})

@app.get("/api/pool-stats")
async def get_pool_stats(
    tag: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
    summary_only: bool = False,
):
    """Returns multi-account pool capacity and telemetry, with tag filtering & pagination for 1,000+ inbox fleets."""
    clean_tag = (tag or "").strip().lower() or None
    summary = dict(account_pool.get_pool_summary(account_tag=clean_tag))
    all_accs = list(summary.get("accounts") or [])
    summary["filtered_account_count"] = len(all_accs)
    if summary_only:
        summary["accounts"] = []
    elif limit is not None:
        safe_off = max(0, int(offset or 0))
        safe_lim = max(1, min(1000, int(limit)))
        summary["accounts"] = all_accs[safe_off:safe_off + safe_lim]
        summary["offset"] = safe_off
        summary["limit"] = safe_lim
    return summary

@app.post("/api/accounts")
async def add_account(req: AddAccountRequest):
    """Adds a new Gmail or Outlook account to the rotation pool."""
    acc_id = add_email_account(
        email=req.email,
        smtp_user=req.smtp_user,
        smtp_pass=req.smtp_password,
        smtp_host=req.smtp_host or "smtp.gmail.com",
        smtp_port=req.smtp_port or 587,
        name=(req.display_name or "").strip(),
        is_warmup=req.is_warmup if req.is_warmup is not None else 1,
        daily_limit=min(30, max(1, int(req.daily_limit or 30))),
        account_tag=req.account_tag or "general",
        is_backup=bool(req.is_backup),
    )
    account_pool.invalidate_cache()
    from core.auto_scheduler import auto_scheduler
    auto_scheduler.request_early_cycle("account_pool_updated")
    return {"success": True, "account_id": acc_id, "is_backup": bool(req.is_backup)}

@app.post("/api/accounts/bulk")
async def bulk_add_accounts(req: BulkAddAccountsRequest):
    """Bulk imports unlimited email accounts in a single transaction (supports 100-1000+ accounts, max 30/day/inbox)."""
    from database import bulk_upsert_email_accounts
    payload = [
        {
            "email": acc.email,
            "smtp_user": acc.smtp_user,
            "smtp_password": acc.smtp_password,
            "smtp_host": acc.smtp_host or "smtp.gmail.com",
            "smtp_port": acc.smtp_port or 587,
            "display_name": (acc.display_name or "").strip(),
            "is_warmup": acc.is_warmup if acc.is_warmup is not None else 1,
            "daily_limit": min(30, max(1, int(acc.daily_limit or 30))),
            "account_tag": acc.account_tag or "general",
            "is_backup": bool(acc.is_backup),
        }
        for acc in req.accounts
    ]
    added_ids = bulk_upsert_email_accounts(payload)
    account_pool.invalidate_cache()
    from core.auto_scheduler import auto_scheduler
    auto_scheduler.request_early_cycle("account_pool_updated")
    return {"success": True, "count": len(added_ids), "account_ids": added_ids}

@app.delete("/api/accounts/{account_id}")
async def delete_account(account_id: int):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM email_accounts WHERE id = ?", (account_id,))
        conn.commit()
    finally:
        conn.close()
    account_pool.invalidate_cache()
    return {"success": True}

@app.post("/api/accounts/{account_id}/resume")
async def resume_account(account_id: int):
    """Restores a paused account back to active status and resets its 7-day health window."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        UPDATE email_accounts
        SET status = 'active',
            health_status = 'healthy',
            last_error_message = NULL,
            health_reset_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """, (account_id,))
        conn.commit()
    finally:
        conn.close()
    account_pool.invalidate_cache()
    from core.auto_scheduler import auto_scheduler
    auto_scheduler.request_early_cycle("account_resumed")
    return {"success": True, "account_id": account_id}

@app.post("/api/accounts/{account_id}/tag")
async def tag_account(account_id: int, req: AccountTagRequest):
    """Assigns an account_tag (`general` vs `career` vs campaign pool tag) so campaign inboxes isolate cleanly."""
    clean_tag = (req.account_tag or "general").strip().lower() or "general"
    conn = get_connection()
    try:
        conn.execute("UPDATE email_accounts SET account_tag = ? WHERE id = ?", (clean_tag, account_id))
        conn.commit()
    finally:
        conn.close()
    account_pool.invalidate_cache()
    return {"success": True, "account_id": account_id, "account_tag": clean_tag}

@app.post("/api/accounts/bulk-tag")
async def bulk_tag_accounts_endpoint(req: BulkTagAccountsRequest):
    """Bulk updates account tags across selected accounts or by source tag (supports 100-1000+ account fleets)."""
    from database import bulk_tag_email_accounts
    updated = bulk_tag_email_accounts(
        account_ids=req.account_ids,
        account_tag=req.account_tag,
        from_tag=req.from_tag,
        is_backup=req.is_backup,
    )
    account_pool.invalidate_cache()
    return {"success": True, "updated_count": updated, "account_tag": (req.account_tag or "general").strip().lower()}

@app.post("/api/accounts/{account_id}/backup")
async def toggle_backup_account(account_id: int, backup: Optional[bool] = None):
    """Toggles standby warmed backup status on an inbox (auto-promoted if a primary inbox gets banned)."""
    conn = get_connection()
    try:
        row = conn.execute("SELECT status, COALESCE(is_backup, 0) AS is_backup FROM email_accounts WHERE id = ?", (account_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Account not found")
        cur_bkp = bool(row["status"] == "backup" or int(row["is_backup"] or 0) == 1)
        new_bkp = (not cur_bkp) if backup is None else bool(backup)
        new_status = "backup" if new_bkp else "active"
        conn.execute("UPDATE email_accounts SET is_backup = ?, status = ? WHERE id = ?", (1 if new_bkp else 0, new_status, account_id))
        conn.commit()
    finally:
        conn.close()
    account_pool.invalidate_cache()
    return {"success": True, "account_id": account_id, "is_backup": new_bkp, "status": new_status}

@app.get("/api/campaigns")
async def list_campaigns():
    """Lists all campaigns with resolved execution mode, normalized rules, and media inventory."""
    from core.campaign_profile import resolve_campaign_profile
    from core.campaign_media import extract_campaign_rules, list_campaign_media
    conn = get_connection()
    try:
        rows = conn.execute("""
            SELECT c.*,
                   COUNT(DISTINCT l.id) AS lead_count,
                   SUM(CASE WHEN l.status IN ('replied','hot_deal_in_progress','meeting_booked','won') THEN 1 ELSE 0 END) AS reply_count
            FROM campaigns c
            LEFT JOIN leads l ON l.campaign_id = c.id
            GROUP BY c.id
            ORDER BY c.id DESC
        """).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            prof = resolve_campaign_profile(d)
            rules = extract_campaign_rules(d.get("strategy_json"))
            media_list = list_campaign_media(int(d["id"]))
            d["campaign_mode"] = prof["mode"]
            d["account_tag"] = rules["account_tag"]
            d["allow_sundays"] = rules["allow_sundays"]
            d["rules"] = rules
            d["media_files"] = media_list
            d["media_count"] = len(media_list)
            out.append(d)
        return {"success": True, "campaigns": out}
    finally:
        conn.close()

@app.get("/campaigns", response_class=HTMLResponse)
async def campaigns_studio_page():
    """Serves the dedicated Multi-Campaign Studio, Rules, Analytics & GIF/Image Media Vault UI."""
    p = TEMPLATES_DIR / "campaigns.html"
    if not p.exists():
        raise HTTPException(status_code=404, detail="Campaigns template not found")
    return HTMLResponse(content=p.read_text(encoding="utf-8"))

@app.get("/api/campaigns/presets")
async def get_campaign_presets():
    """Returns built-in buyer persona presets and demo GIF/image media assets."""
    from core.campaign_media import AUDIENCE_PRESETS, list_builtin_media_assets
    return {
        "success": True,
        "presets": AUDIENCE_PRESETS,
        "builtin_media": list_builtin_media_assets(),
    }

@app.get("/api/campaigns/analytics")
async def get_campaigns_analytics():
    """Returns fleet-wide and per-campaign conversion rates, funnels, step attribution, and capacity."""
    from core.campaign_analytics import campaign_analytics
    return campaign_analytics.get_all_campaigns_analytics()

@app.get("/api/campaigns/{campaign_id}/analytics")
async def get_single_campaign_analytics(campaign_id: int):
    """Returns full analytics, step funnel, top subjects, angles, and media files for one campaign."""
    from core.campaign_analytics import campaign_analytics
    data = campaign_analytics.get_single_campaign_analytics(campaign_id)
    if not data:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return data

@app.post("/api/campaigns")
async def create_campaign_endpoint(req: CreateCampaignRequest):
    """Creates a campaign with buyer-type preset defaults, isolated rules, and optional GIF/image media."""
    from core.campaign_media import (
        AUDIENCE_PRESETS,
        attach_builtin_media_to_campaign,
        merge_campaign_rules,
    )
    from database import save_campaign

    preset = AUDIENCE_PRESETS.get((req.audience_type or "custom").strip().lower(), AUDIENCE_PRESETS["custom"])
    base_strat = {
        "audience_type": preset["key"],
        "campaign_mode": req.campaign_mode or preset["campaign_mode"],
        "account_tag": req.account_tag or preset["account_tag"],
        "allowed_account_ids": req.allowed_account_ids,
        "strict_inbox_isolation": preset["strict_inbox_isolation"] if req.strict_inbox_isolation is None else bool(req.strict_inbox_isolation),
        "followups_per_lead": preset["followups_per_lead"] if req.followups_per_lead is None else int(req.followups_per_lead),
        "daily_cap_override": int(req.daily_cap_override or 0),
        "min_lead_score": int(req.min_lead_score or 0),
        "allow_sundays": preset["allow_sundays"] if req.allow_sundays is None else bool(req.allow_sundays),
        "allow_career_roles": preset["allow_career_roles"] if req.allow_career_roles is None else bool(req.allow_career_roles),
        "one_company_per_area": preset["one_company_per_area"] if req.one_company_per_area is None else bool(req.one_company_per_area),
        "send_windows": req.send_windows or preset["send_windows"],
        "conversion_goal": req.conversion_goal or preset["conversion_goal"],
        "custom_copy_rules": (req.custom_copy_rules or "").strip(),
        "proof_of_work": (req.proof_of_work or "").strip(),
        "why_now_hook": (req.why_now_hook or "").strip(),
        "multi_thread_enabled": preset.get("multi_thread_enabled", False) if req.multi_thread_enabled is None else bool(req.multi_thread_enabled),
        "multi_thread_mode": req.multi_thread_mode or preset.get("multi_thread_mode", "separate"),
        "multi_thread_max_contacts": req.multi_thread_max_contacts if req.multi_thread_max_contacts is not None else preset.get("multi_thread_max_contacts", 4),
        "media_enabled": bool(req.media_enabled),
        "media_mode": req.media_mode or "inline",
        "media_steps": req.media_steps if req.media_steps is not None else [2, 3],
        "media_files": req.media_files or [],
        "media_caption": (req.media_caption or "").strip(),
    }
    strategy = merge_campaign_rules({}, base_strat)
    cid = save_campaign(
        offer=(req.offer_description or preset["default_offer"]).strip(),
        icp=(req.icp_description or preset["default_icp"]).strip(),
        location=(req.target_location or "United States").strip(),
        name=(req.name or f"{preset['label']}").strip(),
        strategy=strategy,
    )
    attached_files = list(strategy.get("media_files") or [])
    for asset_key in (req.builtin_media_assets or []):
        try:
            saved_asset = attach_builtin_media_to_campaign(cid, asset_key)
            if saved_asset["filename"] not in attached_files:
                attached_files.append(saved_asset["filename"])
        except ValueError:
            pass
    if attached_files != list(strategy.get("media_files") or []) or (req.status and req.status.strip().lower() != "active"):
        strategy["media_files"] = attached_files
        clean_stat = (req.status or "active").strip().lower()
        if clean_stat not in ("active", "paused", "archived"):
            clean_stat = "active"
        conn = get_connection()
        try:
            conn.execute(
                "UPDATE campaigns SET strategy_json = ?, status = ? WHERE id = ?",
                (json.dumps(strategy), clean_stat, cid),
            )
            conn.commit()
        finally:
            conn.close()

    if req.launch_hunter:
        async def _bg_hunt():
            try:
                await gtm_orchestrator.run_pipeline(
                    offer=(req.offer_description or preset["default_offer"]).strip(),
                    icp=(req.icp_description or preset["default_icp"]).strip(),
                    location=(req.target_location or "United States").strip(),
                    lead_limit=max(1, min(30, int(req.hunter_limit or 5))),
                    auto_send_first_email=False,
                    existing_campaign_id=cid,
                )
            except Exception as exc:
                print(f"[CampaignLaunch] Background hunter error for campaign #{cid}: {exc}")
        asyncio.create_task(_bg_hunt())

    from core.auto_scheduler import auto_scheduler
    auto_scheduler.request_early_cycle("campaign_created")
    return {"success": True, "campaign_id": cid, "rules": strategy}

@app.patch("/api/campaigns/{campaign_id}/rules")
async def update_campaign_rules(campaign_id: int, req: UpdateCampaignRulesRequest):
    """Updates a campaign's targeting, custom copy rules, cadence, pool isolation, and GIF/image settings."""
    from core.campaign_media import merge_campaign_rules
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Campaign not found")
        camp = dict(row)
        updates = req.model_dump(exclude_unset=True)
        col_updates: Dict[str, Any] = {}
        for col in ("name", "offer_description", "icp_description", "target_location", "status"):
            if col in updates and updates[col] is not None:
                val = str(updates.pop(col)).strip()
                if col == "status":
                    val = val.lower()
                    if val not in ("active", "paused", "archived"):
                        raise HTTPException(status_code=400, detail="Status must be active, paused, or archived")
                col_updates[col] = val

        new_strat = merge_campaign_rules(camp.get("strategy_json"), updates)
        if "allowed_account_ids" in updates and updates["allowed_account_ids"] == []:
            new_strat.pop("allowed_account_ids", None)

        set_clauses = ["strategy_json = ?"]
        params: list[Any] = [json.dumps(new_strat)]
        for col, val in col_updates.items():
            set_clauses.append(f"{col} = ?")
            params.append(val)
        params.append(campaign_id)
        conn.execute(f"UPDATE campaigns SET {', '.join(set_clauses)} WHERE id = ?", params)
        conn.commit()
    finally:
        conn.close()

    from core.auto_scheduler import auto_scheduler
    auto_scheduler.request_early_cycle("campaign_rules_updated")
    return {"success": True, "campaign_id": campaign_id, "rules": new_strat}

@app.get("/api/campaigns/{campaign_id}/media")
async def get_campaign_media(campaign_id: int):
    from core.campaign_media import list_builtin_media_assets, list_campaign_media
    return {
        "success": True,
        "campaign_id": campaign_id,
        "media_files": list_campaign_media(campaign_id),
        "builtin_media": list_builtin_media_assets(),
    }

@app.post("/api/campaigns/{campaign_id}/media")
async def upload_campaign_media(
    campaign_id: int,
    file: UploadFile = File(...),
    enable_media: bool = Form(True),
):
    """Uploads and validates a GIF/PNG/JPG/WEBP asset directly into this campaign's Media Vault."""
    from core.campaign_media import merge_campaign_rules, save_campaign_media_file
    conn = get_connection()
    try:
        row = conn.execute("SELECT id, strategy_json FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Campaign not found")
        raw = await file.read()
        try:
            saved = save_campaign_media_file(campaign_id, file.filename or "upload.gif", raw)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

        cur_strat = json.loads(row["strategy_json"]) if row["strategy_json"] else {}
        files_list = list(cur_strat.get("media_files") or [])
        if saved["filename"] not in files_list:
            files_list.append(saved["filename"])
        updates: Dict[str, Any] = {"media_files": files_list}
        if enable_media:
            updates["media_enabled"] = True
        new_strat = merge_campaign_rules(cur_strat, updates)
        conn.execute("UPDATE campaigns SET strategy_json = ? WHERE id = ?", (json.dumps(new_strat), campaign_id))
        conn.commit()
    finally:
        conn.close()
    return {"success": True, "campaign_id": campaign_id, "file": saved, "rules": new_strat}

@app.post("/api/campaigns/{campaign_id}/media/builtin")
async def attach_campaign_builtin_media(campaign_id: int, req: AttachBuiltinMediaRequest):
    """Attaches a built-in demo GIF or screenshot image cleanly to a campaign."""
    from core.campaign_media import attach_builtin_media_to_campaign, merge_campaign_rules
    conn = get_connection()
    try:
        row = conn.execute("SELECT id, strategy_json FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Campaign not found")
        try:
            saved = attach_builtin_media_to_campaign(campaign_id, req.asset_name)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        cur_strat = json.loads(row["strategy_json"]) if row["strategy_json"] else {}
        files_list = list(cur_strat.get("media_files") or [])
        if saved["filename"] not in files_list:
            files_list.append(saved["filename"])
        updates: Dict[str, Any] = {"media_files": files_list}
        if req.enable_media:
            updates["media_enabled"] = True
        if req.media_mode:
            updates["media_mode"] = req.media_mode
        if req.media_steps is not None:
            updates["media_steps"] = req.media_steps
        new_strat = merge_campaign_rules(cur_strat, updates)
        conn.execute("UPDATE campaigns SET strategy_json = ? WHERE id = ?", (json.dumps(new_strat), campaign_id))
        conn.commit()
    finally:
        conn.close()
    return {"success": True, "campaign_id": campaign_id, "file": saved, "rules": new_strat}

@app.get("/api/campaigns/{campaign_id}/media/file/{filename}")
async def serve_campaign_media_file(campaign_id: int, filename: str):
    """Serves a validated campaign media asset cleanly for UI preview."""
    from core.campaign_media import ALLOWED_MEDIA_MIME, get_campaign_media_file_path
    path = get_campaign_media_file_path(campaign_id, filename)
    if not path:
        raise HTTPException(status_code=404, detail="Media file not found")
    mime = ALLOWED_MEDIA_MIME.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(str(path), media_type=mime, filename=path.name)

@app.delete("/api/campaigns/{campaign_id}/media/{filename}")
async def remove_campaign_media_file(campaign_id: int, filename: str):
    """Removes a GIF/image asset from a campaign's Media Vault and rules."""
    from core.campaign_media import delete_campaign_media, merge_campaign_rules
    deleted = delete_campaign_media(campaign_id, filename)
    conn = get_connection()
    try:
        row = conn.execute("SELECT strategy_json FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
        if row:
            cur_strat = json.loads(row["strategy_json"]) if row["strategy_json"] else {}
            files_list = [f for f in (cur_strat.get("media_files") or []) if f != filename]
            new_strat = merge_campaign_rules(cur_strat, {"media_files": files_list})
            conn.execute("UPDATE campaigns SET strategy_json = ? WHERE id = ?", (json.dumps(new_strat), campaign_id))
            conn.commit()
    finally:
        conn.close()
    return {"success": True, "deleted": deleted, "filename": filename}

@app.post("/api/campaigns/{campaign_id}/status")
async def update_campaign_status(campaign_id: int, req: CampaignStatusRequest):
    new_status = (req.status or "").strip().lower()
    if new_status not in ("active", "paused", "archived"):
        raise HTTPException(status_code=400, detail="Status must be active, paused, or archived")
    conn = get_connection()
    try:
        conn.execute("UPDATE campaigns SET status = ? WHERE id = ?", (new_status, campaign_id))
        conn.commit()
    finally:
        conn.close()
    from core.auto_scheduler import auto_scheduler
    if new_status == "active":
        auto_scheduler.request_early_cycle("campaign_activated")
    return {"success": True, "campaign_id": campaign_id, "status": new_status}

@app.post("/api/send-email")
async def send_email(req: SendEmailRequest):
    from core.campaign_profile import resolve_profile_for_lead
    from core.timezone_helper import is_within_prospect_business_hours
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT l.email, l.company_name, l.location, l.assigned_account_id, l.campaign_id,
               c.strategy_json,
               o.subject, o.body, o.id as outreach_id, o.status as draft_status
        FROM leads l
        LEFT JOIN campaigns c ON c.id = l.campaign_id
        JOIN outreach o ON l.id = o.lead_id
        WHERE l.id = ? AND o.sequence_step = ?
        ORDER BY CASE WHEN o.status = 'drafted' THEN 0 ELSE 1 END, o.id DESC
        LIMIT 1
        """, (req.lead_id, req.step))
        raw_row = cursor.fetchone()
        if not raw_row:
            raise HTTPException(status_code=404, detail="Email draft not found")
        row = dict(raw_row)
        if row.get("draft_status") == "sent":
            return {"success": False, "held": True, "error": f"Step {req.step} was already sent to this lead."}

        prof = resolve_profile_for_lead({"campaign_id": row.get("campaign_id"), "location": row.get("location")}, campaign_id=row.get("campaign_id"))
        in_window, tz_desc = is_within_prospect_business_hours(
            row.get("location") or "",
            allow_sundays=prof["allow_sundays"],
            campaign_id=row.get("campaign_id"),
            strategy_json=prof.get("strategy"),
        )
        if not in_window:
            return {"success": False, "held": True, "prospect_time_info": tz_desc, "error": f"Held safely outside prospect business hours ({tz_desc})."}

        from core.campaign_media import resolve_media_for_step
        media_spec = resolve_media_for_step(row.get("campaign_id"), row.get("strategy_json"), step=int(req.step or 1))
        att_payload = [
            {**att, "allow_on_cold": True, "media_mode": media_spec["mode"], "caption": media_spec.get("caption", "")}
            for att in media_spec.get("attachments", [])
        ]
        allow_shared = not bool(prof["strategy"].get("strict_inbox_isolation"))
        res = await safe_mailer.send_plain_email(
            to_email=row["email"],
            subject=row["subject"],
            body=row["body"],
            preferred_account_id=row.get("assigned_account_id"),
            allowed_account_ids=prof["allowed_account_ids"],
            account_tag=prof["account_tag"],
            allow_shared_fallback=allow_shared,
            attachments=att_payload or None,
        )
        res["prospect_time_info"] = tz_desc
        if res.get("success"):
            acc_id = res.get("account_id")
            msg_id = res.get("message_id")
            cursor.execute("UPDATE outreach SET status = 'sent', account_id = ?, message_id = COALESCE(?, message_id), sent_at = CURRENT_TIMESTAMP WHERE id = ?", 
                           (acc_id, msg_id, row["outreach_id"]))
            cursor.execute("UPDATE leads SET status = 'contacted', assigned_account_id = COALESCE(assigned_account_id, ?) WHERE id = ?", (acc_id, req.lead_id))
            conn.commit()
        return res
    finally:
        conn.close()

@app.post("/api/handle-reply")
async def handle_reply(req: HandleReplyRequest):
    res = await reply_agent.analyze_and_respond(req.lead_id, req.reply_text, dry_run=req.dry_run)
    if isinstance(res, dict) and res.get("status") == "lead not found":
        raise HTTPException(status_code=404, detail="Lead not found")
    return {"success": True, "data": res}

@app.post("/api/run-cadence")
async def run_cadence():
    async with auto_scheduler._cycle_lock:
        res = await sequence_manager.run_daily_outreach_cycle()
    return {"success": True, "result": res}

@app.get("/followups", response_class=HTMLResponse)
async def view_followups_page():
    followups_file = TEMPLATES_DIR / "followups.html"
    if not followups_file.exists():
        raise HTTPException(status_code=404, detail="Followups template not found")
    return HTMLResponse(content=followups_file.read_text(encoding="utf-8"))

def _query_followups_and_replies(conn) -> Dict[str, Any]:
    """Queries active 5-touch sequences, live prospect replies with AI actions, and inbox health."""
    cursor = conn.cursor()

    cursor.execute("""
    SELECT l.id as lead_id, l.company_name, l.email, l.location, l.decision_maker, l.status,
           ea.email as assigned_inbox,
           o.sequence_step, o.sent_at, o.subject
    FROM leads l
    JOIN campaigns c ON l.campaign_id = c.id
    JOIN outreach o ON l.id = o.lead_id
    LEFT JOIN email_accounts ea ON l.assigned_account_id = ea.id
    WHERE l.status = 'contacted'
      AND o.status = 'sent'
      AND COALESCE(o.is_warmup, 0) = 0
      AND o.sequence_step BETWEEN 1 AND 5
      AND c.status = 'active'
    ORDER BY o.sequence_step DESC, o.sent_at DESC
    """)
    rows = [dict(r) for r in cursor.fetchall()]

    lead_map = {}
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    cadence_wait = {2: 2, 3: 4, 4: 4, 5: 4}

    for r in rows:
        lid = r["lead_id"]
        if lid not in lead_map:
            lead_map[lid] = r

    lead_list = []
    for lid, lead in lead_map.items():
        curr_step = lead["sequence_step"]
        sent_str = lead["sent_at"] or ""
        try:
            sent_dt = datetime.fromisoformat(sent_str.replace("Z", "+00:00"))
            if sent_dt.tzinfo is not None:
                sent_dt = sent_dt.astimezone(timezone.utc).replace(tzinfo=None)
        except Exception:
            sent_dt = now_utc

        is_completed = curr_step >= 5
        next_step = 5 if is_completed else curr_step + 1
        wait_days = cadence_wait.get(next_step, 3)
        hours_elapsed = (now_utc - sent_dt).total_seconds() / 3600.0
        is_due = (not is_completed) and (now_utc.date() - sent_dt.date()).days >= wait_days and hours_elapsed >= (wait_days * 24 - 6)

        sent_local = sent_dt.replace(tzinfo=timezone.utc).astimezone()
        due_local = sent_local + timedelta(days=wait_days)

        lead_list.append({
            "lead_id": lid,
            "company_name": lead["company_name"],
            "email": lead["email"],
            "location": lead["location"],
            "decision_maker": lead["decision_maker"],
            "assigned_inbox": lead["assigned_inbox"],
            "current_step": curr_step,
            "is_completed": is_completed,
            "last_sent_str": sent_local.strftime("%b %d, %I:%M %p"),
            "next_step": next_step,
            "due_date_str": "Done (5/5)" if is_completed else due_local.strftime("%b %d"),
            "is_due_now": is_due
        })

    cursor.execute("""
        SELECT COUNT(*) as cnt FROM outreach
        WHERE sequence_step BETWEEN 2 AND 5
          AND status = 'sent'
          AND COALESCE(is_warmup, 0) = 0
    """)
    followups_sent = cursor.fetchone()["cnt"]

    cursor.execute("SELECT COUNT(*) as cnt FROM leads WHERE status IN ('replied', 'meeting_booked', 'hot_deal_in_progress')")
    replied = cursor.fetchone()["cnt"]

    cursor.execute("""
        SELECT l.id as lead_id, l.company_name, l.email, l.location, l.status as lead_status,
               ea.email as assigned_inbox,
               o.subject, o.body as ai_reply, o.reply_snippet,
               COALESCE(o.action_taken, '') as action_taken, o.sent_at
        FROM outreach o
        JOIN leads l ON l.id = o.lead_id
        LEFT JOIN email_accounts ea ON l.assigned_account_id = ea.id
        WHERE COALESCE(o.is_warmup, 0) = 0
          AND (o.sequence_step = 99 OR COALESCE(o.reply_snippet, '') != '')
        ORDER BY o.sent_at DESC, o.id DESC
        LIMIT 50
    """)
    replies = []
    seen_reply_leads = set()
    for r in cursor.fetchall():
        item = dict(r)
        seen_reply_leads.add(item["lead_id"])
        sent_str = item.get("sent_at") or ""
        try:
            dt = datetime.fromisoformat(sent_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            item["sent_at_local"] = dt.astimezone().strftime("%b %d, %I:%M %p")
        except Exception:
            item["sent_at_local"] = sent_str
        replies.append(item)

    # Also include replied/meeting_booked leads that predate sequence_step=99 logging
    cursor.execute("""
        SELECT l.id as lead_id, l.company_name, l.email, l.location, l.status as lead_status,
               ea.email as assigned_inbox
        FROM leads l
        LEFT JOIN email_accounts ea ON l.assigned_account_id = ea.id
        WHERE l.status IN ('replied', 'meeting_booked', 'hot_deal_in_progress')
        ORDER BY l.id DESC
        LIMIT 30
    """)
    for r in cursor.fetchall():
        item = dict(r)
        if item["lead_id"] not in seen_reply_leads:
            replies.append({
                **item,
                "subject": "(Reply detected in Gmail Inbox)",
                "ai_reply": "",
                "reply_snippet": "Opened/replied in Gmail inbox — inspect Gmail or thread preview.",
                "action_taken": "",
                "sent_at": "",
                "sent_at_local": "Active"
            })

    cursor.execute("""
        SELECT id, email, status, is_warmup_enabled,
               COALESCE(health_status, 'healthy') as health_status,
               COALESCE(last_error_message, '') as last_error_message,
               last_error_at
        FROM email_accounts
        WHERE status IN ('active', 'warmup_only', 'auth_required')
        ORDER BY CASE status WHEN 'auth_required' THEN 0 WHEN 'warmup_only' THEN 1 ELSE 2 END, id ASC
    """)
    inboxes = [dict(r) for r in cursor.fetchall()]

    return {
        "leads": lead_list,
        "total_followups_sent": followups_sent,
        "total_replied": replied,
        "replies": replies,
        "inboxes": inboxes,
    }


@app.get("/api/followups")
async def get_followups_api():
    conn = get_connection()
    try:
        return _query_followups_and_replies(conn)
    finally:
        conn.close()


@app.get("/api/replies")
async def get_replies_api():
    conn = get_connection()
    try:
        data = _query_followups_and_replies(conn)
        return {
            "total_replied": data["total_replied"],
            "replies": data["replies"],
            "inboxes": data["inboxes"],
        }
    finally:
        conn.close()

@app.get("/api/lead/{lead_id}/sequence")
async def get_lead_sequence(lead_id: int):
    from datetime import datetime as _dt, timedelta as _td
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM leads WHERE id = ?", (lead_id,))
        l_row = cursor.fetchone()
        if not l_row:
            raise HTTPException(status_code=404, detail="Lead not found")
        lead = dict(l_row)

        cursor.execute("SELECT * FROM outreach WHERE lead_id = ? ORDER BY sequence_step ASC", (lead_id,))
        existing_outreach = {r["sequence_step"]: dict(r) for r in cursor.fetchall()}
    finally:
        conn.close()

    from core.campaign_profile import resolve_profile_for_lead
    prof_seq = resolve_profile_for_lead(lead)
    company = lead.get("company_name") or "your team"
    city = (lead.get("location") or "your area").split(",")[0].strip()

    if prof_seq["is_job_search"]:
        step_meta = [
            {"step": 1, "name": "Direct Engineering / Builder Note", "offset_days": 0},
            {"step": 2, "name": "Concise Work / Project Follow-Up", "offset_days": 2},
            {"step": 3, "name": "Respectful Final Career Loop", "offset_days": 6},
        ]
    elif not prof_seq["is_restoration"]:
        step_meta = [
            {"step": 1, "name": "Tailored B2B Peer Question", "offset_days": 0},
            {"step": 2, "name": "Workflow Breakdown Offer", "offset_days": 2},
            {"step": 3, "name": "Low-Lift Implementation Note", "offset_days": 6},
            {"step": 4, "name": "Concise Timing Check-In", "offset_days": 10},
            {"step": 5, "name": "Clean Breakup & Close", "offset_days": 14},
        ]
    else:
        step_meta = [
            {"step": 1, "name": "The Peer Question (Hook)", "offset_days": 0},
            {"step": 2, "name": "Specific Leak & Custom Demo", "offset_days": 2},
            {"step": 3, "name": "Done-For-You & 30-Day Guarantee", "offset_days": 6},
            {"step": 4, "name": "Clean Breakup & Close", "offset_days": 10},
        ]

    max_touches = max(1, min(5, int(prof_seq.get("max_cold_touches") or len(step_meta))))
    step_meta = step_meta[:max_touches]
    if max_touches == 4 and len(step_meta) == 4 and step_meta[-1]["name"].startswith("Concise"):
        step_meta[-1]["name"] = "Clean Breakup & Close"

    touch1_dt = None
    t1_raw = (existing_outreach.get(1) or {}).get("sent_at")
    if t1_raw:
        try:
            touch1_dt = _dt.fromisoformat(str(t1_raw).replace("Z", "+00:00"))
        except Exception:
            touch1_dt = None

    steps = []
    marked_next = False
    for m in step_meta:
        step_num = m["step"]
        due_str = (touch1_dt + _td(days=m["offset_days"])).strftime("%Y-%m-%d") if touch1_dt else f"Day {m['offset_days'] + 1}"
        existing = existing_outreach.get(step_num)
        if existing and existing["status"] in ("sent", "drafted"):
            is_next_flag = False
            if existing["status"] == "drafted" and not marked_next:
                is_next_flag = True
                marked_next = True
            steps.append({
                "step": step_num,
                "name": m["name"],
                "subject": existing["subject"],
                "body": existing["body"],
                "status": existing["status"],
                "sent_at": existing.get("sent_at"),
                "due_date": existing.get("sent_at") or due_str,
                "is_next": is_next_flag,
            })
        else:
            is_next_flag = not marked_next
            marked_next = True
            t1_subj = (existing_outreach.get(1) or {}).get("subject") or f"quick question {company.lower()[:18]}"
            subj = f"Re: {t1_subj}" if not t1_subj.lower().startswith("re:") else t1_subj
            if prof_seq["is_job_search"]:
                if step_num == 2:
                    bdy = f"Hi {company} team,\n\nWanted to follow up briefly in case this slipped down your inbox - happy to share relevant systems I've built.\n\nWorth sending over?\n\n- {prof_seq['sender_name']}"
                else:
                    bdy = f"Hi {company} team,\n\nRespect your team's time so I won't keep nudging here. Feel free to reach back out anytime if hiring opens up.\n\nThanks,\n{prof_seq['sender_name']}"
            elif not prof_seq["is_restoration"]:
                offer_s = (prof_seq["offer"] or "our workflow")[:110]
                if step_num == 2:
                    bdy = f"Hi {company} team,\n\nQuick follow-up on {offer_s} - happy to share a concise example tailored for {company}.\n\nWant me to send that over?\n\n- {prof_seq['sender_name']}"
                elif step_num in (3, 4):
                    bdy = f"Hi {company} team,\n\nShould {offer_s} stay on your radar at {company}, or covered cleanly right now?\n\n- {prof_seq['sender_name']}"
                else:
                    bdy = f"Closing my notes here for {company} so I don't crowd your inbox - feel free to reply anytime.\n\nThanks,\n{prof_seq['sender_name']}"
            elif step_num == 2:
                bdy = f"Hey {company} team,\n\nMost emergency callers hang up rather than waiting on hold or voicemail. When a ring isn't answered, an automatic text off your existing line captures the address and a damage photo before they dial another crew.\n\nHow do you catch missed after-hours calls today?\n\n- {prof_seq['sender_name']}"
            elif step_num == 3:
                bdy = f"Hey {company} team,\n\nEverything wraps around your existing office line with zero new phone numbers or field apps. Happy to run a quick test to your cell so you can see how it feels.\n\nOpen to a quick look later this week?\n\n- {prof_seq['sender_name']}"
            elif step_num == 4:
                bdy = f"Hey {company} team,\n\nShould I keep missed-call coverage on my radar for {company}, or is every after-hours call already answered live right now?\n\n- {prof_seq['sender_name']}"
            else:
                bdy = f"Closing my notes here for {company} so I don't crowd your inbox. If catching missed emergency calls after hours ever moves up your list later, feel free to reply anytime.\n\nThanks,\n{prof_seq['sender_name']}"

            steps.append({
                "step": step_num,
                "name": m["name"],
                "subject": subj,
                "body": bdy,
                "status": "scheduled",
                "sent_at": None,
                "due_date": due_str,
                "is_next": is_next_flag,
            })

    return {
        "lead_id": lead_id,
        "company_name": company,
        "email": lead["email"],
        "location": lead.get("location", ""),
        "steps": steps,
    }

@app.get("/api/leads")
async def get_leads(campaign_id: Optional[int] = None):
    if campaign_id:
        return {"leads": get_campaign_leads(campaign_id)}
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT l.*, a.audit_slug, a.recommended_angle, f.slug as funnel_slug, d.id as has_dossier
        FROM leads l
        LEFT JOIN audits a ON l.id = a.lead_id
        LEFT JOIN funnels f ON l.id = f.lead_id
        LEFT JOIN dossiers d ON l.id = d.lead_id
        ORDER BY l.created_at DESC, l.lead_score DESC
        LIMIT 50
        """)
        leads = [dict(r) for r in cursor.fetchall()]
        return {"leads": leads}
    finally:
        conn.close()

@app.get("/api/lead/{lead_id}")
async def get_lead(lead_id: int):
    lead = get_lead_details(lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    from core.campaign_profile import resolve_profile_for_lead
    prof = resolve_profile_for_lead(lead)
    lead["campaign_mode"] = prof["mode"]
    lead["campaign_offer"] = prof["offer"]
    lead["sender_name"] = prof["sender_name"]
    return {"lead": lead}

@app.get("/api/second-brain/telemetry")
async def get_second_brain_telemetry(campaign_id: Optional[int] = None):
    """Returns mathematical funnel economics (Emails per reply, Emails per booking, etc.)."""
    from core.feedback_loop import second_brain
    from core.campaign_profile import resolve_profile_for_lead
    mode = resolve_profile_for_lead({"campaign_id": campaign_id}, campaign_id=campaign_id)["mode"] if campaign_id else None
    metrics = second_brain.calculate_funnel_metrics(campaign_id)
    heuristics = second_brain.get_second_brain_heuristics(campaign_id=campaign_id, mode=mode)
    return {"success": True, "metrics": metrics, "heuristics": heuristics}

@app.get("/api/revops/executive-summary")
async def get_revops_executive_summary(campaign_id: Optional[int] = None):
    """Returns CRO-level pipeline funnel, step attribution, lead tiering, top subjects, fleet health, and action items."""
    from core.revops_intel import revops_intel
    return {"success": True, "summary": revops_intel.get_executive_summary(campaign_id)}

@app.post("/api/webhooks/stripe-onboard")
async def stripe_auto_onboard(request: Request):
    """Autonomous post-payment onboarding webhook: provisions branded intake workflow & marks deal 'won'."""
    import hashlib, hmac
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    expected_secret = (getattr(settings, "STRIPE_WEBHOOK_SECRET", "") or "").strip()
    if expected_secret:
        sig_hdr = request.headers.get("stripe-signature", "")
        direct_secret = request.headers.get("x-webhook-secret", "")
        verified = False
        if direct_secret and hmac.compare_digest(direct_secret, expected_secret):
            verified = True
        elif sig_hdr:
            # Verify standard Stripe v1 HMAC-SHA256 signature header (t=...,v1=...)
            parts = dict(item.split("=", 1) for item in sig_hdr.split(",") if "=" in item)
            ts = parts.get("t", "")
            v1 = parts.get("v1", "")
            if ts and v1:
                signed_payload = f"{ts}.".encode("utf-8") + raw_body
                expected_sig = hmac.new(expected_secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
                if hmac.compare_digest(expected_sig, v1):
                    verified = True
        if not verified:
            raise HTTPException(status_code=403, detail="Invalid Stripe webhook signature or secret")

    # Normalize either Stripe checkout.session.completed payload or direct JSON
    obj = (payload.get("data") or {}).get("object") or payload
    meta = obj.get("metadata") or {}
    cust_details = obj.get("customer_details") or {}

    email = (cust_details.get("email") or obj.get("customer_email") or payload.get("email") or "").strip().lower()
    owner_name = (cust_details.get("name") or meta.get("owner_name") or payload.get("owner_name") or "Owner").strip()
    company_name = (meta.get("company_name") or payload.get("company_name") or (email.split("@")[1].split(".")[0].title() if "@" in email else "Partner")).strip()
    contractor_cell = (cust_details.get("phone") or meta.get("contractor_cell") or payload.get("contractor_cell") or "").strip()
    city = (meta.get("city") or payload.get("city") or "USA").strip()
    amount_raw = obj.get("amount_total")
    raw_dv = payload.get("deal_value")
    deal_value = float(amount_raw) / 100.0 if isinstance(amount_raw, (int, float)) and amount_raw > 50 else float(raw_dv if raw_dv is not None else 497.0)

    try:
        from service_delivery.provisioning_agent import ClientProvisioningAgent
        prov = ClientProvisioningAgent().provision_client(
            company_name=company_name,
            owner_name=owner_name,
            contractor_cell=contractor_cell,
            city=city,
            email=email,
            domain_base=(getattr(settings, "PUBLIC_BASE_URL", "http://localhost:8000") or "http://localhost:8000").rstrip("/"),
        )
    except ImportError:
        prov = {
            "client": {
                "company_name": company_name,
                "owner_name": owner_name,
                "city": city,
                "email": email,
                "status": "active",
                "live_intake_url": f"{(getattr(settings, 'PUBLIC_BASE_URL', 'http://localhost:8000') or 'http://localhost:8000').rstrip('/')}/intake",
            }
        }

    if email or company_name:
        conn = get_connection()
        try:
            cur = conn.cursor()
            row = None
            meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
            pref_cid = None
            try:
                if meta.get("campaign_id"):
                    pref_cid = int(meta.get("campaign_id"))
            except (TypeError, ValueError):
                pref_cid = None
            if email:
                row = cur.execute(
                    """
                    SELECT id FROM leads
                    WHERE LOWER(TRIM(email)) = ?
                    ORDER BY CASE WHEN campaign_id = ? THEN 0 ELSE 1 END ASC, id DESC
                    LIMIT 1
                    """,
                    (email, pref_cid or -1),
                ).fetchone()
            if not row and company_name and company_name.lower() != "partner":
                row = cur.execute(
                    """
                    SELECT id FROM leads
                    WHERE LOWER(TRIM(company_name)) = LOWER(TRIM(?))
                    ORDER BY CASE WHEN campaign_id = ? THEN 0 ELSE 1 END ASC, id DESC
                    LIMIT 1
                    """,
                    (company_name, pref_cid or -1),
                ).fetchone()
            if row:
                lid = row["id"]
                cur.execute("UPDATE leads SET status = 'won', human_handoff = 1 WHERE id = ?", (lid,))
                cur.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lid,))
                cur.execute(
                    """
                    INSERT INTO dossiers (lead_id, deal_outcome, deal_value, pipeline_stage, probability)
                    VALUES (?, 'won', ?, 'won', 100)
                    ON CONFLICT(lead_id) DO UPDATE SET
                        deal_outcome = 'won',
                        deal_value = excluded.deal_value,
                        pipeline_stage = 'won',
                        probability = 100
                    """,
                    (lid, deal_value),
                )
            conn.commit()
        finally:
            conn.close()

    try:
        import html as _html
        from core.notifier import notifier
        await notifier.send_telegram_alert(
            f"💰 <b>DEAL WON & AUTO-ONBOARDED!</b>\n\n"
            f"🏢 <b>{_html.escape(company_name)}</b> ({_html.escape(city)})\n"
            f"📧 {_html.escape(email or 'N/A')} | Value: <b>${deal_value:,.2f}</b>\n"
            f"🔗 Live Intake URL: <code>{_html.escape(str(prov['client']['live_intake_url']))}</code>"
        )
    except Exception:
        pass
    return {"success": True, "provisioned": prov["client"], "deal_value": deal_value}


@app.post("/api/webhooks/calendly")
async def calendly_webhook(request: Request):
    """Receives Calendly v2 booking events, promotes lead to meeting_booked, locks handoff, and alerts user."""
    import hashlib, hmac, html as _html
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    expected_secret = (os.getenv("CALENDLY_WEBHOOK_SECRET", "") or "").strip()
    if expected_secret:
        direct_sec = request.headers.get("x-webhook-secret", "")
        sig_hdr = request.headers.get("calendly-webhook-signature", "")
        ok = False
        if direct_sec and hmac.compare_digest(direct_sec, expected_secret):
            ok = True
        elif sig_hdr:
            parts = dict(item.split("=", 1) for item in sig_hdr.split(",") if "=" in item)
            ts, v1 = parts.get("t", ""), parts.get("v1", "")
            if ts and v1:
                signed = f"{ts}.".encode("utf-8") + raw_body
                exp = hmac.new(expected_secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
                ok = hmac.compare_digest(exp, v1)
        if not ok:
            raise HTTPException(status_code=403, detail="Invalid Calendly webhook signature")

    event_name = (payload.get("event") or "invitee.created").lower()
    if "canceled" in event_name:
        return {"success": True, "ignored": event_name}

    node = payload.get("payload") or payload
    invitee_email = (node.get("email") or payload.get("email") or "").strip().lower()
    invitee_name = (node.get("name") or payload.get("name") or "").strip()
    ev_obj = node.get("scheduled_event") or {}
    start_time = (ev_obj.get("start_time") or payload.get("start_time") or "").strip()

    matched_lead = None
    if invitee_email or invitee_name:
        conn = get_connection()
        try:
            cur = conn.cursor()
            if invitee_email:
                r = cur.execute(
                    "SELECT * FROM leads WHERE LOWER(TRIM(email)) = ? ORDER BY COALESCE(human_last_outbound_at, created_at) DESC, id DESC LIMIT 1",
                    (invitee_email,),
                ).fetchone()
                if r:
                    matched_lead = dict(r)
                else:
                    pm_r = cur.execute(
                        """
                        SELECT l.* FROM processed_inbox_messages pm
                        JOIN outreach o ON LOWER(TRIM(o.message_id)) = LOWER(TRIM(pm.message_id))
                        JOIN leads l ON l.id = o.lead_id
                        WHERE LOWER(TRIM(pm.sender_email)) = ?
                        ORDER BY l.id DESC LIMIT 1
                        """,
                        (invitee_email,),
                    ).fetchone()
                    if pm_r:
                        matched_lead = dict(pm_r)
            if not matched_lead and invitee_name:
                r = cur.execute("SELECT * FROM leads WHERE LOWER(TRIM(company_name)) LIKE ? LIMIT 1", (f"%{invitee_name.lower()}%",)).fetchone()
                if r:
                    matched_lead = dict(r)

            if matched_lead:
                lid = matched_lead["id"]
                cur.execute("UPDATE leads SET status = 'meeting_booked', human_handoff = 1 WHERE id = ?", (lid,))
                cur.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lid,))
                cur.execute(
                    """
                    INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, reply_snippet, action_taken, sent_at)
                    VALUES (?, ?, 'email', 'Calendly Meeting Booked', '', 99, 'replied', 0, ?, 'CALENDLY_BOOKED', CURRENT_TIMESTAMP)
                    """,
                    (lid, matched_lead.get("assigned_account_id"), f"Calendly booked by {invitee_name or invitee_email} ({start_time or 'scheduled'})"),
                )
                conn.commit()
        finally:
            conn.close()

    try:
        from core.notifier import notifier
        co_disp = matched_lead.get("company_name") if matched_lead else (invitee_name or "Prospect")
        await notifier.send_telegram_alert(
            f"📅 <b>CALENDLY MEETING BOOKED — {_html.escape(str(co_disp))}</b>\n\n"
            f"👤 {_html.escape(invitee_name or 'Invitee')} (<code>{_html.escape(invitee_email or 'unknown')}</code>)\n"
            f"🕒 Start: {_html.escape(start_time or 'See Calendly calendar')}\n"
            f"🛑 Automation halted & handed over cleanly."
        )
    except Exception:
        pass
    return {"success": True, "matched_lead_id": matched_lead["id"] if matched_lead else None}


@app.get("/activate/{slug}", response_class=HTMLResponse)
async def serve_activation_page(slug: str, company: str = "", city: str = ""):
    import html as _html
    import re
    clean_slug = re.sub(r"[^a-z0-9-]", "", (slug or "").lower()) or "partner"
    co_display = (company or clean_slug.replace("-", " ").title()).strip()
    city_display = (city or "Your Service Area").strip()
    safe_co = _html.escape(co_display, quote=True)
    safe_city = _html.escape(city_display, quote=True)
    safe_slug = _html.escape(clean_slug, quote=True)
    stripe_link = (getattr(settings, "STRIPE_PAYMENT_LINK", "") or "").strip()
    cta_label = "Activate & Continue to Secure Checkout →" if stripe_link else "Activate 30-Day Guaranteed Launch →"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0">
  <title>Launch 24/7 Missed-Call Rescue — {safe_co}</title>
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen flex items-center justify-center p-4">
  <div class="max-w-lg w-full bg-slate-900 border border-slate-800 rounded-3xl p-7 space-y-5 shadow-2xl">
    <div>
      <div class="text-xs font-bold uppercase tracking-widest text-emerald-400">24/7 Revenue Rescue • Fast Onboarding</div>
      <h1 class="text-2xl font-extrabold text-white mt-1">Activate Missed-Call Capture for {safe_co}</h1>
      <p class="text-xs text-slate-400 mt-1">Serving {safe_city} • Runs behind your existing dispatch number with zero app installs for techs.</p>
    </div>
    <div class="p-4 rounded-2xl bg-slate-950 border border-slate-800 text-xs space-y-1.5 text-slate-300">
      <div>✅ <strong class="text-emerald-400">7-Day Free Trial on Your Phone</strong> — test it live before paying anything</div>
      <div>✅ <strong class="text-white">$97/mo Only If You Keep It</strong> (Month-to-Month, zero annual contract or setup lock-in)</div>
      <div>✅ Instant missed-call SMS + homeowner damage photo intake forwarded straight to your cell</div>
    </div>
    <form method="post" action="/api/activate/{safe_slug}" class="space-y-3 text-sm">
      <input type="hidden" name="company_name" value="{safe_co}">
      <input type="hidden" name="city" value="{safe_city}">
      <div>
        <label class="block text-xs font-semibold text-slate-300 mb-1">Your Name</label>
        <input name="owner_name" required placeholder="Owner / Dispatch Manager" class="w-full bg-slate-950 border border-slate-700 rounded-xl px-3.5 py-2.5 text-white">
      </div>
      <div>
        <label class="block text-xs font-semibold text-slate-300 mb-1">Dispatch Mobile Number (Where Alerts Go)</label>
        <input name="contractor_cell" required placeholder="(555) 234-5678" class="w-full bg-slate-950 border border-slate-700 rounded-xl px-3.5 py-2.5 text-white">
      </div>
      <div>
        <label class="block text-xs font-semibold text-slate-300 mb-1">Work Email</label>
        <input type="email" name="email" required placeholder="owner@company.com" class="w-full bg-slate-950 border border-slate-700 rounded-xl px-3.5 py-2.5 text-white">
      </div>
      <button type="submit" class="w-full py-3 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white font-bold shadow-lg shadow-emerald-600/20">{cta_label}</button>
    </form>
    <p class="text-[11px] text-center text-slate-500">Live in ~48 hours • Keep your current phone number &amp; answering service.</p>
  </div>
</body>
</html>"""


@app.post("/api/activate/{slug}", response_class=HTMLResponse)
async def submit_activation_page(
    slug: str,
    company_name: str = Form("Partner"),
    city: str = Form("USA"),
    owner_name: str = Form("Owner"),
    contractor_cell: str = Form(...),
    email: str = Form(...),
):
    import html as _html
    import re
    clean_slug = re.sub(r"[^a-z0-9-]", "", (slug or "").lower()) or "partner"
    co_clean = (company_name or clean_slug.replace("-", " ").title()).strip()
    em_clean = (email or "").strip().lower()
    cell_clean = (contractor_cell or "").strip()
    city_clean = (city or "USA").strip()
    owner_clean = (owner_name or "Owner").strip()

    if "@" not in em_clean or len(re.sub(r"\D", "", cell_clean)) < 7:
        raise HTTPException(status_code=400, detail="Valid work email and dispatch phone number required.")

    from service_delivery.provisioning_agent import ClientProvisioningAgent
    domain_base = (getattr(settings, "PUBLIC_BASE_URL", "http://localhost:8000") or "http://localhost:8000").rstrip("/")
    prov = ClientProvisioningAgent().provision_client(
        company_name=co_clean,
        owner_name=owner_clean,
        contractor_cell=cell_clean,
        city=city_clean,
        email=em_clean,
        domain_base=domain_base,
    )
    prov_slug = prov["client"].get("slug") or clean_slug

    stripe_link = (getattr(settings, "STRIPE_PAYMENT_LINK", "") or "").strip()
    target_status = "hot_deal_in_progress" if stripe_link else "won"

    if em_clean:
        conn = get_connection()
        try:
            cur = conn.cursor()
            row = cur.execute(
                "SELECT id FROM leads WHERE LOWER(TRIM(email)) = ? ORDER BY id DESC LIMIT 1",
                (em_clean,),
            ).fetchone()
            if row:
                lid = row["id"]
                cur.execute("UPDATE leads SET status = ?, human_handoff = 1 WHERE id = ?", (target_status, lid))
                cur.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lid,))
                if not stripe_link:
                    cur.execute(
                        """
                        INSERT INTO dossiers (lead_id, deal_outcome, deal_value, pipeline_stage, probability)
                        VALUES (?, 'won', 596.0, 'won', 100)
                        ON CONFLICT(lead_id) DO UPDATE SET
                            deal_outcome = 'won',
                            deal_value = 596.0,
                            pipeline_stage = 'won',
                            probability = 100
                        """,
                        (lid,),
                    )
            conn.commit()
        finally:
            conn.close()

    try:
        from core.notifier import notifier
        await notifier.send_telegram_alert(
            f"💰 <b>SELF-SERVE LAUNCH ACTIVATED!</b>\n\n"
            f"🏢 <b>{_html.escape(co_clean)}</b> ({_html.escape(city_clean)})\n"
            f"👤 {_html.escape(owner_clean)} | 📱 {_html.escape(cell_clean)}\n"
            f"📧 <code>{_html.escape(em_clean)}</code>\n"
            f"🔗 Intake URL: <code>{_html.escape(prov['client']['live_intake_url'])}</code>"
        )
    except Exception:
        pass

    if stripe_link:
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url=stripe_link, status_code=303)

    safe_co = _html.escape(co_clean)
    raw_url = str(prov["client"]["live_intake_url"] or "")
    is_pub = raw_url.startswith("http") and "localhost" not in raw_url.lower() and "127.0.0.1" not in raw_url
    portal_line = f'<div class="text-[11px] text-slate-500 font-mono">Portal URL: {_html.escape(raw_url)}</div>' if is_pub else '<div class="text-[11px] text-slate-400">Your dedicated portal link will be emailed once DNS provisioning completes.</div>'
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>Onboarding Reserved — {safe_co}</title><script src="https://cdn.tailwindcss.com"></script></head>
<body class="bg-slate-950 text-slate-100 min-h-screen flex items-center justify-center p-4">
  <div class="max-w-lg w-full bg-slate-900 border border-emerald-500/40 rounded-3xl p-7 space-y-4 text-center">
    <div class="text-3xl">🚀</div>
    <h1 class="text-2xl font-extrabold text-white">You're Reserved, {safe_co}!</h1>
    <p class="text-xs text-slate-300">Your custom emergency photo-intake portal is provisioned and Ansh has been notified right now to finish call-forwarding setup (~48h go-live, 30-day money-back guarantee).</p>
    <a href="/intake/{_html.escape(prov_slug)}" class="inline-block px-5 py-2.5 rounded-xl bg-blue-600 hover:bg-blue-500 text-white text-xs font-bold">Preview Your Live Homeowner Intake Page →</a>
    {portal_line}
  </div>
</body></html>"""

@app.post("/api/second-brain/evolve")
async def trigger_second_brain_evolution(campaign_id: Optional[int] = None):
    """Triggers autonomous Groq self-improvement cycle to synthesize winning patterns."""
    from core.feedback_loop import second_brain
    res = await second_brain.evolve_second_brain(campaign_id)
    return {"success": True, "evolution": res}

@app.post("/api/optimize/{campaign_id}")
async def optimize_campaign(campaign_id: int):
    from core.feedback_loop import second_brain
    insights = await second_brain.evolve_second_brain(campaign_id)
    return {"success": True, "insights": insights}

@app.post("/api/update-lead-status")
async def update_status(req: UpdateStatusRequest):
    update_lead_status(req.lead_id, req.status)
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if req.status in ("meeting_booked", "call_booked", "hot_deal_in_progress", "won"):
            cursor.execute("UPDATE leads SET human_handoff = 1 WHERE id = ?", (req.lead_id,))
        if req.status in ("won", "meeting_booked", "call_booked", "not_interested", "unsubscribed", "lost"):
            cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (req.lead_id,))
        lead_row = cursor.execute("SELECT * FROM leads WHERE id = ? LIMIT 1", (req.lead_id,)).fetchone()
        if req.status in ("won", "lost"):
            st_p = "won" if req.status == "won" else "lost"
            prob_p = 100 if req.status == "won" else 0
            cursor.execute(
                """
                INSERT INTO dossiers (lead_id, deal_outcome, deal_value, pipeline_stage, probability)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(lead_id) DO UPDATE SET
                    deal_outcome = excluded.deal_outcome,
                    deal_value = excluded.deal_value,
                    pipeline_stage = excluded.pipeline_stage,
                    probability = excluded.probability
                """,
                (req.lead_id, req.status, req.deal_value, st_p, prob_p),
            )
        conn.commit()
    finally:
        conn.close()

    if req.status == "won" and lead_row:
        try:
            from core.campaign_profile import resolve_profile_for_lead
            if resolve_profile_for_lead(dict(lead_row))["is_restoration"]:
                from service_delivery.provisioning_agent import ClientProvisioningAgent
                domain_base = (getattr(settings, "PUBLIC_BASE_URL", "http://localhost:8000") or "http://localhost:8000").rstrip("/")
                ClientProvisioningAgent().provision_client(
                    company_name=lead_row["company_name"] or "Partner Company",
                    owner_name=lead_row["decision_maker"] or "Owner",
                    contractor_cell=lead_row["phone"] or "",
                    city=lead_row["location"] or "USA",
                    email=lead_row["email"] or "",
                    domain_base=domain_base,
                )
        except Exception:
            pass
    return {"success": True}

@app.post("/api/imap/poll")
async def poll_inboxes():
    res = await imap_poller.poll_all_accounts()
    return {"success": True, "data": res}

@app.post("/api/replenish-leads")
async def replenish_leads_endpoint(campaign_id: Optional[int] = None, target_count: int = 20):
    from database import resolve_campaign_id
    from core.lead_replenisher import lead_replenisher
    cid = resolve_campaign_id(campaign_id)
    res = await lead_replenisher.ensure_lead_buffer(campaign_id=cid, min_buffer=target_count, batch_size=target_count)
    return {"success": True, "data": res}

@app.post("/api/leads/import-csv")
async def import_leads_csv(
    file: Optional[UploadFile] = File(None),
    raw_csv: Optional[str] = Form(None),
    campaign_id: Optional[int] = Form(None),
):
    """
    High-Capacity Verified Decision-Maker Lead Ingestion (Apollo / Clay / ListKit / ZoomInfo):
    - Imports 100 to 10,000+ verified owner leads in seconds.
    - Flexible column matching for First Name, Last Name, Title, Company, Work Email, Phone, City, State.
    - Zero-bounce DNS MX check & automatic suppression check.
    - Dynamic SecondBrainOS Touch 1 drafting for every imported contact.
    """
    import csv
    from database import save_lead, save_outreach, is_email_suppressed, get_connection, resolve_campaign_id
    from core.campaign_profile import resolve_profile_for_lead
    from core.lead_replenisher import is_clean_lead_email, verify_mx
    from core.clean_copywriter import generate_dynamic_touch1

    cid = resolve_campaign_id(campaign_id)
    camp_prof = resolve_profile_for_lead({"campaign_id": cid}, campaign_id=cid)
    content = ""
    if file:
        file_bytes = await file.read()
        content = file_bytes.decode("utf-8", errors="ignore")
    elif raw_csv:
        content = raw_csv
    else:
        raise HTTPException(status_code=400, detail="Provide a CSV file or raw_csv string")

    lines = content.strip().splitlines()
    if not lines:
        raise HTTPException(status_code=400, detail="Empty CSV content")

    reader = csv.DictReader(lines)
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV must contain a header row")

    headers = {f.strip().lower().replace("_", " "): f for f in reader.fieldnames if f and str(f).strip()}

    def get_field(row, *aliases):
        for a in aliases:
            for k, orig in headers.items():
                if k == a or a in k:
                    val = row.get(orig)
                    if val and str(val).strip():
                        return str(val).strip()
        return ""

    imported = 0
    skipped_duplicates = 0
    skipped_bounces = 0
    skipped_invalid = 0

    conn = get_connection()
    try:
        existing_emails = {r["email"].lower() for r in conn.execute("SELECT email FROM leads WHERE campaign_id = ? AND email IS NOT NULL AND email != ''", (cid,))}
    finally:
        conn.close()

    parsed_rows = []
    for row in reader:
        email = get_field(row, "email", "work email", "contact email", "e-mail", "email address").lower()
        if not email or "@" not in email or not is_clean_lead_email(
            email,
            allow_career_roles=camp_prof["allow_career_roles"],
            allow_global_tlds=camp_prof["allow_global_tlds"],
            is_restoration=camp_prof["is_restoration"],
        ):
            skipped_invalid += 1
            continue
        if email in existing_emails:
            skipped_duplicates += 1
            continue
        if is_email_suppressed(email):
            skipped_bounces += 1
            continue
        existing_emails.add(email)

        company = get_field(row, "company", "company name", "organization", "account name", "business name") or "Your Team"
        first_name = get_field(row, "first name", "firstname", "first")
        last_name = get_field(row, "last name", "lastname", "last")
        full_dm = get_field(row, "decision maker", "contact name", "full name", "name", "owner", "title")
        if first_name:
            dm = f"{first_name} {last_name}".strip() if last_name else first_name
        elif full_dm:
            dm = full_dm
        else:
            dm = "Hiring Team" if camp_prof["is_job_search"] else "Owner"

        website = get_field(row, "website", "url", "domain", "company website")
        city = get_field(row, "city", "locality") or ("Global" if camp_prof["allow_global_tlds"] else "your area")
        state = get_field(row, "state", "region")
        loc = f"{city}, {state}".strip(", ") if state else city
        phone = get_field(row, "phone", "phone number", "mobile", "direct phone", "company phone")
        parsed_rows.append((email, company, dm, website, city, state, loc, phone))

    loop = asyncio.get_running_loop()
    mx_sem = asyncio.Semaphore(25)
    mx_domain_cache: Dict[str, bool] = {}

    async def _check_domain_mx(dom: str, sample_email: str) -> bool:
        if dom in mx_domain_cache:
            return mx_domain_cache[dom]
        async with mx_sem:
            if dom in mx_domain_cache:
                return mx_domain_cache[dom]
            ok = await loop.run_in_executor(None, verify_mx, sample_email)
            mx_domain_cache[dom] = bool(ok)
            return bool(ok)

    unique_doms = {}
    for row_item in parsed_rows:
        em = row_item[0]
        dom = em.split("@", 1)[1]
        if dom not in unique_doms:
            unique_doms[dom] = em
    await asyncio.gather(*[_check_domain_mx(d, e) for d, e in unique_doms.items()], return_exceptions=True)

    mx_valid_rows = []
    for row_item in parsed_rows:
        dom = row_item[0].split("@", 1)[1]
        if not mx_domain_cache.get(dom, False):
            skipped_invalid += 1
            continue
        mx_valid_rows.append(row_item)

    draft_sem = asyncio.Semaphore(10)

    async def _draft_csv_row(idx: int, row_item):
        email, company, dm, website, city, state, loc, phone = row_item
        clean_company = company.replace(" Inc.", "").replace(" LLC", "").replace(" Co.", "")
        async with draft_sem:
            t1 = await generate_dynamic_touch1(
                company_name=clean_company,
                city=city,
                decision_maker=dm,
                lead_idx=idx,
                offer=camp_prof["offer"],
                icp=camp_prof["icp"],
                campaign_mode=camp_prof["mode"],
                strategy_json=camp_prof.get("strategy"),
            )
        return row_item, t1

    drafted_pairs = await asyncio.gather(
        *[_draft_csv_row(i, r) for i, r in enumerate(mx_valid_rows)],
        return_exceptions=True,
    )

    for pair in drafted_pairs:
        if isinstance(pair, Exception):
            skipped_invalid += 1
            continue
        row_item, t1 = pair
        if not isinstance(t1, dict) or not t1.get("body") or not t1.get("subject"):
            skipped_invalid += 1
            continue
        email, company, dm, website, city, state, loc, phone = row_item
        lead_data = {
            "company_name": company,
            "location": loc,
            "city": city,
            "state": state,
            "website": website,
            "email": email,
            "phone": phone,
            "decision_maker": dm,
            "lead_score": 90.0,
        }
        lead_id = save_lead(cid, lead_data)
        outreach_id = save_outreach(lead_id, channel="email", subject=t1["subject"], body=t1["body"], step=1, angle_tag=t1.get("angle_tag"))
        if outreach_id:
            imported += 1

    return {
        "success": True,
        "imported": imported,
        "skipped_duplicates": skipped_duplicates,
        "skipped_bounces": skipped_bounces,
        "skipped_invalid": skipped_invalid,
        "total_rows_processed": imported + skipped_duplicates + skipped_bounces + skipped_invalid
    }

@app.post("/api/copy/test-angles")
async def test_copy_angles(req: TestAnglesRequest):
    seq = await generate_safe_sequence(
        company_name=req.company_name,
        website=req.website,
        offer=req.offer,
        detected_pain=req.detected_pain,
        decision_maker=req.decision_maker,
        icp=req.icp,
        angle=req.angle or "friction"
    )
    return {"success": True, "sequence": seq}

@app.get("/demo", response_class=HTMLResponse)
async def serve_demo_walkthrough():
    demo_file = TEMPLATES_DIR / "demo_walkthrough.html"
    if demo_file.exists():
        return demo_file.read_text(encoding="utf-8")
    return "Demo walkthrough template not found."

@app.get("/demo-assets/sample_burst_pipe.jpg")
async def serve_demo_photo():
    img_path = BASE_DIR / "static" / "demo" / "sample_burst_pipe.jpg"
    if not img_path.exists():
        raise HTTPException(status_code=404, detail="Demo sample image not found")
    return FileResponse(path=str(img_path), media_type="image/jpeg")

@app.api_route("/demo-video", methods=["GET", "HEAD"])
async def serve_demo_video():
    video_path = BASE_DIR / "demo_video" / "25s_revenue_rescue_demo.webm"
    if not video_path.exists():
        raise HTTPException(status_code=404, detail="Recorded demo video not generated yet")
    return FileResponse(
        path=str(video_path),
        media_type="video/webm",
        filename="25s_revenue_rescue_demo.webm"
    )


@app.api_route("/custom-demo-video/{slug}", methods=["GET", "HEAD"])
async def serve_custom_demo_video(slug: str):
    import re
    clean_slug = re.sub(r"[^a-z0-9-]", "", (slug or "").lower())
    if not clean_slug:
        raise HTTPException(status_code=404, detail="Invalid slug")
    assets_dir = Path(settings.DATABASE_PATH).resolve().parent / "generated_assets"
    video_path = assets_dir / f"{clean_slug}_custom_demo.webm"
    if not video_path.exists():
        raise HTTPException(status_code=404, detail="Custom prospect demo video not generated yet")
    return FileResponse(
        path=str(video_path),
        media_type="video/webm",
        filename=f"{clean_slug}_custom_demo.webm",
    )


@app.get("/api/demo-video/check")
async def check_demo_video_availability(slug: str = ""):
    import re
    clean_slug = re.sub(r"[^a-z0-9-]", "", (slug or "").lower())
    if clean_slug:
        assets_dir = Path(settings.DATABASE_PATH).resolve().parent / "generated_assets"
        custom_path = assets_dir / f"{clean_slug}_custom_demo.webm"
        if custom_path.exists():
            return {"exists": True, "url": f"/custom-demo-video/{clean_slug}", "custom": True}
    generic_path = BASE_DIR / "demo_video" / "25s_revenue_rescue_demo.webm"
    if generic_path.exists():
        return {"exists": True, "url": "/demo-video", "custom": False}
    return {"exists": False, "url": "", "custom": False}


# =========================================================================
# UNIFIED APOLLO + HUNTER + CLOSE + PIPEDRIVE WORKSPACE ROUTES
# =========================================================================
@app.get("/crm", response_class=HTMLResponse)
async def serve_crm_workspace():
    crm_file = TEMPLATES_DIR / "crm.html"
    if crm_file.exists():
        return crm_file.read_text(encoding="utf-8")
    return "CRM template not found."


@app.get("/api/crm/prospects")
async def crm_query_prospects(
    smart_view: str = "all",
    q: str = "",
    tier: str = "",
    min_confidence: int = 0,
    limit: int = 80,
):
    from core.crm_engine import crm_engine
    return {"success": True, **crm_engine.query_prospects(smart_view=smart_view, q=q, tier=tier, min_confidence=min_confidence, limit=limit)}


@app.get("/api/crm/pipeline")
async def crm_pipeline_board():
    from core.crm_engine import crm_engine
    return {"success": True, **crm_engine.get_pipeline_board()}


@app.get("/api/crm/lead/{lead_id}")
async def crm_lead_workspace(lead_id: int):
    from core.crm_engine import crm_engine
    ws = crm_engine.get_lead_workspace(lead_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Lead not found")
    return {"success": True, **ws}


@app.post("/api/crm/move-stage")
async def crm_move_stage(req: MoveStageRequest):
    from core.crm_engine import crm_engine
    try:
        res = crm_engine.move_deal_stage(req.lead_id, req.stage_id, deal_value=req.deal_value, note=req.note or "")
        return {"success": True, **res}
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))


@app.post("/api/crm/lead/{lead_id}/note")
async def crm_add_note(lead_id: int, req: LeadNoteRequest):
    from core.crm_engine import crm_engine
    try:
        res = crm_engine.log_lead_activity(
            lead_id,
            note=req.note,
            note_type=req.note_type or "note",
            next_action=req.next_action or "",
            next_action_at=req.next_action_at or "",
        )
        return {"success": True, **res}
    except ValueError as err:
        raise HTTPException(status_code=404, detail=str(err))


@app.post("/api/crm/lead/{lead_id}/enrich")
async def crm_enrich_lead(lead_id: int):
    from core.crm_engine import crm_engine
    try:
        res = await crm_engine.enrich_lead_via_hunter(lead_id)
        return {"success": True, **res}
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))


@app.post("/api/crm/lead/{lead_id}/custom-demo")
async def crm_generate_custom_demo(lead_id: int):
    from core.crm_engine import crm_engine, _slug
    from core.prospect_actions import prospect_actions
    ws = crm_engine.get_lead_workspace(lead_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Lead not found")
    lead = ws["lead"]
    vid_res = await prospect_actions.prepare_demo_video(lead=lead)
    slug = _slug(lead.get("company_name") or "", lead_id)
    screen_url = ws["custom_demo_screen_url"]
    att_obj = vid_res.get("attachment") or {}
    att_name = att_obj.get("filename") or ""
    crm_engine.log_lead_activity(
        lead_id,
        f"Prepared custom demo for {lead.get('company_name')} ({att_name or screen_url})",
        note_type="custom_demo",
    )
    conn = get_connection()
    try:
        conn.execute("UPDATE leads SET custom_demo_url = ? WHERE id = ?", (screen_url, lead_id))
        conn.commit()
    finally:
        conn.close()
    return {
        "success": bool(vid_res.get("success")),
        "screen_url": screen_url,
        "video_url": f"/custom-demo-video/{slug}" if "custom_demo.webm" in str(att_name) else "/demo-video",
        "attachment": vid_res.get("attachment"),
        "note": vid_res.get("note"),
    }


@app.post("/api/crm/lead/{lead_id}/reply-manual")
async def crm_send_manual_reply(lead_id: int, req: ManualReplyRequest):
    from core.crm_engine import crm_engine
    from core.reply_agent import reply_agent
    from core.safe_mailer import safe_mailer
    from core.prospect_actions import prospect_actions
    ws = crm_engine.get_lead_workspace(lead_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Lead not found")
    lead = ws["lead"]
    to_email = (lead.get("email") or "").strip()
    if not to_email:
        raise HTTPException(status_code=400, detail="Lead has no email address")
    body = (req.body or "").strip()
    if not body:
        raise HTTPException(status_code=400, detail="Reply body is required")

    attachments = []
    if req.attach_custom_demo:
        vid = await prospect_actions.prepare_demo_video(lead=lead)
        if vid.get("attachment"):
            attachments.append(vid["attachment"])

    from core.campaign_profile import resolve_profile_for_lead
    camp_prof = resolve_profile_for_lead(lead)
    subj, msg_id, acc_id = reply_agent._resolve_reply_thread_context(lead)
    send_res = await safe_mailer.send_plain_email(
        to_email=to_email,
        subject=subj,
        body=body,
        in_reply_to=msg_id,
        preferred_account_id=acc_id,
        attachments=attachments or None,
        is_reply=True,
        allow_human_handoff=True,
        allowed_account_ids=camp_prof.get("allowed_account_ids"),
        account_tag=camp_prof.get("account_tag") or "",
        allow_shared_fallback=camp_prof.get("allow_shared_fallback", True),
    )
    if not send_res.get("success"):
        raise HTTPException(status_code=500, detail=send_res.get("error") or "SMTP send failed")

    act_tag = "MANUAL_CUSTOM_DEMO" if attachments else "MANUAL_REPLY"
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at, message_id, action_taken)
            VALUES (?, ?, 'email', ?, ?, 99, 'sent', CURRENT_TIMESTAMP, ?, ?)
            """,
            (lead_id, send_res.get("account_id") or acc_id, subj, body, send_res.get("message_id"), act_tag),
        )
        conn.execute("UPDATE leads SET human_handoff = 1, human_last_outbound_at = CURRENT_TIMESTAMP WHERE id = ?", (lead_id,))
        conn.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,))
        conn.commit()
    finally:
        conn.close()
    crm_engine.log_lead_activity(lead_id, f"Sent manual email ({act_tag}): {body[:140]}", note_type="email_sent")
    return {"success": True, "send_result": send_res}


@app.post("/api/crm/lead/{lead_id}/human-handoff")
async def crm_lock_human_handoff(lead_id: int):
    conn = get_connection()
    try:
        cur = conn.cursor()
        row = cur.execute("SELECT id, company_name FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Lead not found")
        cur.execute("UPDATE leads SET human_handoff = 1 WHERE id = ?", (lead_id,))
        cur.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,))
        conn.commit()
    finally:
        conn.close()
    return {"success": True, "lead_id": lead_id, "human_handoff": True}


@app.post("/api/hunter/domain-search")
async def hunter_domain_search(req: HunterDomainRequest):
    from core.hunter_engine import search_domain
    return {"success": True, **(await search_domain(req.domain, full_name=req.full_name or ""))}


@app.post("/api/hunter/verify-email")
async def hunter_verify_email(req: HunterVerifyRequest):
    from core.hunter_engine import verify_email
    return {"success": True, **(await verify_email(req.email, website_domain=req.website_domain or ""))}


@app.post("/api/hunter/permute-verify")
async def hunter_permute_verify(req: PermuteVerifyRequest):
    """Generates corporate email format permutations from First/Last names and verifies them via MX/SMTP/Apollo/Hunter."""
    from core.apollo_engine import apollo_engine
    people_list = list(req.people or [])
    if (not people_list) and (req.raw_names or "").strip():
        for line in (req.raw_names or "").splitlines():
            clean = line.strip()
            if not clean:
                continue
            # Support "First Last, Title" or "First Last"
            parts_csv = [p.strip() for p in clean.split(",", 1)]
            name_toks = [x for x in parts_csv[0].split() if x]
            if name_toks:
                people_list.append({
                    "first_name": name_toks[0],
                    "last_name": " ".join(name_toks[1:]) if len(name_toks) > 1 else "",
                    "title": parts_csv[1] if len(parts_csv) > 1 else "Decision Maker",
                })
    out = await apollo_engine.permute_and_verify_people(req.domain, people_list)
    return {"success": True, **out}


@app.post("/api/hunter/stakeholders")
async def hunter_search_stakeholders(req: StakeholderSearchRequest):
    """Finds up to 4 verified stakeholders at one target company and optionally queues them into a multi-thread campaign."""
    from core.apollo_engine import apollo_engine
    res = await apollo_engine.search_company_stakeholders(
        domain=req.domain,
        company_name=req.company_name or "",
        titles=req.titles,
        limit=max(1, min(6, int(req.limit or 4))),
    )
    saved_lead_ids: list[int] = []
    if req.save_to_campaign_id and res.get("stakeholders"):
        from database import resolve_campaign_id
        from core.clean_copywriter import generate_dynamic_touch1
        cid = resolve_campaign_id(req.save_to_campaign_id)
        dom = res.get("domain") or req.domain.strip().lower()
        tkey = f"cid:{cid}:domain:{dom}"
        conn = get_connection()
        try:
            camp_row = conn.execute("SELECT * FROM campaigns WHERE id = ?", (cid,)).fetchone()
            camp = dict(camp_row) if camp_row else {}
        finally:
            conn.close()

        mode = (req.thread_mode or "separate").strip().lower()
        stakeholders = res["stakeholders"]
        conn = get_connection()
        try:
            cur = conn.cursor()
            if mode == "cc_chain":
                primary = stakeholders[0]
                cc_list = [s["email"] for s in stakeholders[1:4] if s.get("email")]
                ex = cur.execute("SELECT id FROM leads WHERE LOWER(TRIM(email)) = ? AND campaign_id = ? LIMIT 1", (primary["email"].lower(), cid)).fetchone()
                if not ex:
                    cur.execute(
                        """
                        INSERT INTO leads (campaign_id, company_name, website, email, location, status, lead_score, decision_maker, email_verification_status, email_confidence, cc_emails, thread_group_key)
                        VALUES (?, ?, ?, ?, 'United States', 'ready_for_outreach', 88, ?, ?, ?, ?, ?)
                        """,
                        (cid, res["company_name"], f"https://{dom}", primary["email"], f"{primary['name']} ({primary['title']})", primary.get("status", "verified"), int(primary.get("confidence") or 88), json.dumps(cc_list), tkey),
                    )
                    lid = cur.lastrowid
                    saved_lead_ids.append(lid)
                else:
                    lid = int(ex["id"])
                    cur.execute("UPDATE leads SET cc_emails = ?, thread_group_key = ? WHERE id = ?", (json.dumps(cc_list), tkey, lid))
                    saved_lead_ids.append(lid)
                conn.commit()
            else:
                for st in stakeholders:
                    ex = cur.execute("SELECT id FROM leads WHERE LOWER(TRIM(email)) = ? AND campaign_id = ? LIMIT 1", (st["email"].lower(), cid)).fetchone()
                    if ex:
                        saved_lead_ids.append(int(ex["id"]))
                        continue
                    cur.execute(
                        """
                        INSERT INTO leads (campaign_id, company_name, website, email, location, status, lead_score, decision_maker, email_verification_status, email_confidence, cc_emails, thread_group_key)
                        VALUES (?, ?, ?, ?, 'United States', 'ready_for_outreach', 88, ?, ?, ?, '[]', ?)
                        """,
                        (cid, res["company_name"], f"https://{dom}", st["email"], f"{st['name']} ({st['title']})", st.get("status", "verified"), int(st.get("confidence") or 88), tkey),
                    )
                    saved_lead_ids.append(cur.lastrowid)
                conn.commit()
        finally:
            conn.close()

        # Draft personalized Touch 1 emails for newly saved leads cleanly
        for lid in saved_lead_ids:
            c_d = get_connection()
            try:
                has_o = c_d.execute("SELECT 1 FROM outreach WHERE lead_id = ? AND sequence_step = 1 LIMIT 1", (lid,)).fetchone()
                ld_row = c_d.execute("SELECT * FROM leads WHERE id = ?", (lid,)).fetchone()
            finally:
                c_d.close()
            if (not has_o) and ld_row:
                ld_dict = dict(ld_row)
                draft = await generate_dynamic_touch1(
                    company_name=ld_dict["company_name"],
                    city=ld_dict.get("location") or "",
                    decision_maker=ld_dict.get("decision_maker"),
                    lead_idx=lid,
                    offer=camp.get("offer_description"),
                    icp=camp.get("icp_description"),
                    strategy_json=camp.get("strategy_json"),
                )
                c_ins = get_connection()
                try:
                    c_ins.execute(
                        "INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, angle_tag) VALUES (?, 'email', ?, ?, 1, 'drafted', ?)",
                        (lid, draft["subject"], draft["body"], draft.get("angle_tag", "enterprise_stakeholder")),
                    )
                    c_ins.commit()
                finally:
                    c_ins.close()

    return {"success": True, **res, "saved_lead_ids": saved_lead_ids}


@app.post("/api/hunter/save-lead")
async def hunter_save_lead(req: HunterSaveLeadRequest):
    from core.crm_engine import crm_engine
    try:
        res = await crm_engine.save_hunter_lead_to_queue(
            company_name=req.company_name,
            email=req.email,
            website=req.website or "",
            location=req.location or "United States",
            decision_maker=req.decision_maker or "",
            campaign_id=req.campaign_id,
        )
        return {"success": True, **res}
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))

@app.get("/api/lookalikes")
def get_lookalike_profile(campaign_id: Optional[int] = None):
    from core.lookalike_engine import lookalike_engine
    return {"success": True, "profile": lookalike_engine.build_lookalike_profile(campaign_id=campaign_id)}


@app.post("/api/lookalikes")
def add_lookalike_seed(campaign_id: int, company_name: str, website: str = "", notes: str = ""):
    from core.lookalike_engine import lookalike_engine
    entry = lookalike_engine.add_best_client_seed(
        campaign_id,
        company_name=company_name,
        website=website,
        notes=notes,
    )
    return {"success": True, "seed": entry, "profile": lookalike_engine.build_lookalike_profile(campaign_id)}


@app.get("/api/multichannel")
def get_multichannel_queue(campaign_id: Optional[int] = None, limit: int = 10):
    from core.multichannel_assist import get_ready_multichannel_queue
    return {"success": True, "items": get_ready_multichannel_queue(campaign_id=campaign_id, limit=limit)}


def _verify_worker_secret(request: Request) -> None:
    """Enforces timing-safe worker authentication; fails closed for remote callers even when secret is unset."""
    import hmac
    expected = (os.getenv("OUTBOUND_WORKER_SECRET") or os.getenv("CRON_SECRET") or "").strip()
    if expected:
        provided = (
            request.headers.get("x-worker-secret")
            or request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        )
        if not provided or not hmac.compare_digest(provided, expected):
            raise HTTPException(status_code=401, detail="Unauthorized worker secret")
        return

    client_host = ((request.client.host if request.client else "") or "").strip().lower()
    if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(status_code=401, detail="Worker secret required for non-local requests")


class SocialAccountCreateRequest(BaseModel):
    platform: str
    handle: str
    display_name: Optional[str] = ""
    profile_url: Optional[str] = ""
    execution_mode: Optional[str] = "assisted"
    is_aged: Optional[bool] = False
    is_backup: Optional[bool] = False
    account_tag: Optional[str] = "general"
    daily_dm_limit: Optional[int] = None
    daily_engage_limit: Optional[int] = None
    hourly_action_limit: Optional[int] = None


class SocialModeRequest(BaseModel):
    execution_mode: str


class SocialHuntRequest(BaseModel):
    keyword: str
    location: Optional[str] = ""
    platforms: Optional[list] = None
    limit: Optional[int] = 25
    campaign_id: Optional[int] = None
    run_pre_audit: Optional[bool] = True


class SocialSyncRequest(BaseModel):
    limit: Optional[int] = 250


class SocialWaveRequest(BaseModel):
    platforms: Optional[list] = None
    offer_mode: Optional[str] = "flowsentinel"
    limit_per_wave: Optional[int] = 12
    enforce_daytime: Optional[bool] = True


class SocialMarkSentRequest(BaseModel):
    account_id: Optional[int] = None


class SocialPauseRequest(BaseModel):
    paused: bool


class SocialInboundRequest(BaseModel):
    social_lead_id: int
    reply_text: str
    app_base_url: Optional[str] = "https://flowsentinel.io"
    self_serve_only: Optional[bool] = True


class WorkerRegisterRequest(BaseModel):
    worker_id: str
    hostname: Optional[str] = ""
    platforms: Optional[list] = None
    max_concurrency: Optional[int] = 2


class WorkerLeaseRequest(BaseModel):
    worker_id: str
    platforms: Optional[list] = None
    limit: Optional[int] = 10


class WorkerReportRequest(BaseModel):
    outreach_id: int
    success: bool
    error_message: Optional[str] = ""


class EmailWorkerLeaseRequest(BaseModel):
    worker_id: str
    limit: Optional[int] = 50
    campaign_id: Optional[int] = None


class EmailWorkerReportRequest(BaseModel):
    outreach_id: int
    success: bool
    account_id: Optional[int] = None
    message_id: Optional[str] = ""
    error_message: Optional[str] = ""


@app.get("/social", response_class=HTMLResponse)
def social_cockpit_page():
    html_path = TEMPLATES_DIR / "social.html"
    if not html_path.exists():
        raise HTTPException(status_code=404, detail="social.html not found")
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/api/social/summary")
def api_social_summary():
    from database import get_social_pause_status
    from core.social_pool import social_pool
    conn = get_connection()
    try:
        leads_total = int(conn.execute("SELECT COUNT(*) FROM social_leads").fetchone()[0])
        leads_replied = int(
            conn.execute("SELECT COUNT(*) FROM social_leads WHERE status IN ('replied', 'hot_deal_in_progress', 'meeting_booked')").fetchone()[0]
        )
        queued_assisted = int(conn.execute("SELECT COUNT(*) FROM social_outreach WHERE status = 'queued_assisted'").fetchone()[0])
    finally:
        conn.close()
    return {
        "success": True,
        "paused": get_social_pause_status(),
        "pool": social_pool.get_pool_summary(),
        "leads_total": leads_total,
        "leads_replied": leads_replied,
        "queued_assisted": queued_assisted,
    }


@app.get("/api/social/accounts")
def api_get_social_accounts(platform: Optional[str] = None):
    from core.social_pool import social_pool
    summary = social_pool.get_pool_summary()
    accs = summary["accounts"]
    if platform:
        from core.social_pool import normalize_platform
        np = normalize_platform(platform)
        accs = [a for a in accs if a["platform"] == np]
    return {"success": True, "accounts": accs, "summary": summary}


@app.post("/api/social/accounts")
def api_add_social_account(req: SocialAccountCreateRequest):
    from database import add_social_account
    from core.social_pool import normalize_platform
    plat = normalize_platform(req.platform)
    if plat not in ("instagram", "linkedin", "twitter", "facebook_page", "reddit", "skool", "tiktok", "youtube_shorts"):
        raise HTTPException(status_code=400, detail="Unsupported social platform")
    clean_handle = (req.handle or "").strip().lstrip("@")
    if not clean_handle:
        raise HTTPException(status_code=400, detail="Handle is required")
    acc_id = add_social_account(
        platform=plat,
        handle=clean_handle,
        display_name=req.display_name or clean_handle,
        profile_url=req.profile_url or "",
        execution_mode="browser_auto" if req.execution_mode == "browser_auto" else "assisted",
        is_aged=bool(req.is_aged),
        is_backup=bool(req.is_backup),
        account_tag=req.account_tag or "general",
        daily_dm_limit=req.daily_dm_limit,
        daily_engage_limit=req.daily_engage_limit,
        hourly_action_limit=req.hourly_action_limit,
    )
    return {"success": True, "id": acc_id, "platform": plat, "handle": clean_handle}


class SocialBulkAccountsRequest(BaseModel):
    platform: str
    handles_raw: str
    execution_mode: Optional[str] = "assisted"
    is_aged: Optional[bool] = False
    is_backup: Optional[bool] = False
    account_tag: Optional[str] = "general"
    daily_dm_limit: Optional[int] = None


@app.post("/api/social/accounts/bulk")
def api_bulk_add_social_accounts(req: SocialBulkAccountsRequest):
    from core.social_content_engine import bulk_add_social_accounts
    try:
        res = bulk_add_social_accounts(
            platform=req.platform,
            handles_raw=req.handles_raw,
            execution_mode=req.execution_mode or "assisted",
            is_aged=bool(req.is_aged),
            is_backup=bool(req.is_backup),
            account_tag=req.account_tag or "general",
            daily_dm_limit=req.daily_dm_limit,
        )
        return {"success": True, **res}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/social/accounts/{account_id}/login")
async def api_login_social_account(account_id: int):
    from core.human_browser import human_browser
    from core.social_drivers import get_driver_for_platform
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM social_accounts WHERE id = ? LIMIT 1", (account_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Social account not found")
        acc = dict(row)
    finally:
        conn.close()
    session_dir = acc.get("session_dir") or str(BASE_DIR / "data" / "social_sessions" / f"{acc['platform']}_{acc['id']}")
    start_url = get_driver_for_platform(acc["platform"]).get_login_url()
    asyncio.create_task(human_browser.open_login_window(session_dir=session_dir, start_url=start_url))
    return {"success": True, "account_id": account_id, "start_url": start_url, "message": "Chromium profile opened for manual login/2FA."}


@app.post("/api/social/accounts/{account_id}/mode")
def api_set_social_account_mode(account_id: int, req: SocialModeRequest):
    mode = "browser_auto" if req.execution_mode == "browser_auto" else "assisted"
    conn = get_connection()
    try:
        conn.execute("UPDATE social_accounts SET execution_mode = ? WHERE id = ?", (mode, account_id))
        conn.commit()
    finally:
        conn.close()
    return {"success": True, "account_id": account_id, "execution_mode": mode}


@app.post("/api/social/accounts/{account_id}/resume")
def api_resume_social_account(account_id: int):
    conn = get_connection()
    try:
        conn.execute(
            """
            UPDATE social_accounts
            SET status = 'active', cooldown_reason = NULL, cooldown_until = NULL,
                break_until = NULL, last_error_message = NULL
            WHERE id = ?
            """,
            (account_id,),
        )
        conn.commit()
    finally:
        conn.close()
    return {"success": True, "account_id": account_id, "status": "active"}


@app.get("/api/social/leads")
def api_get_social_leads(platform: Optional[str] = None, status: Optional[str] = None, limit: int = 50):
    from core.social_pool import normalize_platform
    clauses = []
    params: list = []
    if platform:
        clauses.append("platform = ?")
        params.append(normalize_platform(platform))
    if status:
        clauses.append("status = ?")
        params.append(status.strip())
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(min(200, max(1, int(limit))))
    conn = get_connection()
    try:
        rows = conn.execute(
            f"SELECT * FROM social_leads {where_sql} ORDER BY lead_score DESC, id DESC LIMIT ?",
            tuple(params),
        ).fetchall()
        return {"success": True, "leads": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/social/hunt")
async def api_hunt_social_leads(req: SocialHuntRequest):
    from scrapers.social_mass_hunter import hunt_social_mass_leads
    res = await hunt_social_mass_leads(
        keyword=req.keyword,
        location=req.location or "",
        platforms=req.platforms,
        limit=max(1, min(100, int(req.limit or 25))),
        campaign_id=req.campaign_id,
        run_pre_audit=bool(req.run_pre_audit),
    )
    return {"success": True, **res}


@app.post("/api/social/sync-from-email")
def api_sync_social_from_email(req: SocialSyncRequest):
    from scrapers.social_mass_hunter import sync_verified_social_from_email_leads
    res = sync_verified_social_from_email_leads(limit=max(1, min(1000, int(req.limit or 250))))
    return {"success": True, **res}


@app.get("/api/social/queue")
def api_get_social_queue(platform: Optional[str] = None, limit: int = 30):
    from core.social_sequence_manager import social_sequence_manager
    items = social_sequence_manager.get_assisted_queue(platform=platform or None, limit=min(100, max(1, int(limit))))
    return {"success": True, "items": items}


@app.post("/api/social/queue/{outreach_id}/mark-sent")
def api_mark_social_sent(outreach_id: int, req: SocialMarkSentRequest):
    from core.social_sequence_manager import social_sequence_manager
    res = social_sequence_manager.mark_assisted_sent(outreach_id, account_id=req.account_id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Outreach row not found")
    return {"success": True, **res}


@app.post("/api/social/wave")
async def api_run_social_wave(req: SocialWaveRequest):
    from core.social_sequence_manager import social_sequence_manager
    res = await social_sequence_manager.run_social_wave(
        platforms=req.platforms,
        offer_mode=req.offer_mode or "flowsentinel",
        limit_per_wave=max(1, min(50, int(req.limit_per_wave or 12))),
        enforce_daytime=bool(req.enforce_daytime),
    )
    return {"success": True, **res}


@app.post("/api/social/inbound")
async def api_social_inbound(req: SocialInboundRequest):
    from core.social_reply_poller import social_reply_poller
    res = await social_reply_poller.handle_inbound_social_reply(
        social_lead_id=req.social_lead_id,
        reply_text=req.reply_text,
        app_base_url=req.app_base_url or "https://flowsentinel.io",
        self_serve_only=bool(req.self_serve_only),
    )
    return {"success": bool(res.get("ok")), **res}


@app.post("/api/social/poll-replies")
async def api_social_poll_replies():
    from core.social_reply_poller import social_reply_poller
    res = await social_reply_poller.poll_all_automated_inboxes()
    return {"success": True, **res}


@app.post("/api/social/pause")
def api_social_pause(req: SocialPauseRequest):
    from database import set_social_pause_status
    set_social_pause_status(bool(req.paused))
    return {"success": True, "paused": bool(req.paused)}


@app.get("/api/workers/status")
def api_workers_status():
    from core.worker_cluster import worker_cluster
    return {"success": True, **worker_cluster.get_cluster_status()}


@app.post("/api/workers/register")
def api_workers_register(request: Request, req: WorkerRegisterRequest):
    _verify_worker_secret(request)
    from core.worker_cluster import worker_cluster
    try:
        res = worker_cluster.register_or_heartbeat(
            worker_id=req.worker_id,
            hostname=req.hostname or "",
            platforms=req.platforms,
            max_concurrency=int(req.max_concurrency or 2),
        )
        return {"success": True, **res}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workers/lease-jobs")
def api_workers_lease_jobs(request: Request, req: WorkerLeaseRequest):
    _verify_worker_secret(request)
    from core.worker_cluster import worker_cluster
    try:
        jobs = worker_cluster.lease_social_jobs(
            worker_id=req.worker_id,
            platforms=req.platforms,
            limit=max(1, min(50, int(req.limit or 10))),
        )
        return {"success": True, "jobs": jobs, "count": len(jobs)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workers/report-result")
def api_workers_report_result(request: Request, req: WorkerReportRequest):
    _verify_worker_secret(request)
    from core.worker_cluster import worker_cluster
    return {"success": True, **worker_cluster.report_job_result(req.outreach_id, req.success, req.error_message or "")}


@app.post("/api/workers/lease-email-jobs")
def api_workers_lease_email_jobs(request: Request, req: EmailWorkerLeaseRequest):
    """Leases Touch 1 cold email dispatches atomically to horizontal remote worker nodes (for 100,000+/day clusters)."""
    _verify_worker_secret(request)
    from core.worker_cluster import worker_cluster
    try:
        jobs = worker_cluster.lease_email_jobs(
            worker_id=req.worker_id,
            limit=max(1, min(200, int(req.limit or 50))),
            campaign_id=req.campaign_id,
        )
        return {"success": True, "jobs": jobs, "count": len(jobs)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/workers/report-email-result")
def api_workers_report_email_result(request: Request, req: EmailWorkerReportRequest):
    _verify_worker_secret(request)
    from core.worker_cluster import worker_cluster
    return {
        "success": True,
        **worker_cluster.report_email_job_result(
            outreach_id=req.outreach_id,
            success=req.success,
            account_id=req.account_id,
            message_id=req.message_id or "",
            error_message=req.error_message or "",
        ),
    }


class SocialContentGenerateRequest(BaseModel):
    product_name: str
    offer_summary: str
    target_audience: Optional[str] = "Founders & Service Operators"
    platforms: Optional[list] = None
    hook_angle: Optional[str] = None
    trigger_keyword: Optional[str] = "GUIDE"
    campaign_id: Optional[int] = None
    max_accounts: Optional[int] = 25
    render_video: Optional[bool] = True


class SocialContentEngageWaveRequest(BaseModel):
    max_peer_actions: Optional[int] = 8
    include_comments: Optional[bool] = True
    simulate_execute: Optional[bool] = True


class SocialContentCommentRequest(BaseModel):
    author_handle: str
    comment_text: str
    app_base_url: Optional[str] = ""


class SocialContentMetricsRequest(BaseModel):
    views: Optional[int] = None
    likes: Optional[int] = None
    comments_count: Optional[int] = None
    dm_triggers_sent: Optional[int] = None
    conversions: Optional[int] = None
    status: Optional[str] = None


class SocialContentEvolveRequest(BaseModel):
    min_views: Optional[int] = 30
    campaign_id: Optional[int] = None


@app.get("/api/social/content/posts")
def api_social_content_posts(platform: Optional[str] = None, limit: int = 50):
    from core.social_content_engine import list_content_posts
    return {"success": True, **list_content_posts(platform=platform or None, limit=min(200, max(1, int(limit))))}


@app.post("/api/social/content/generate")
async def api_social_content_generate(req: SocialContentGenerateRequest):
    from core.social_content_engine import generate_content_batch
    res = await generate_content_batch(
        product_name=req.product_name,
        offer_summary=req.offer_summary,
        target_audience=req.target_audience or "Founders & Service Operators",
        platforms=req.platforms,
        hook_angle=req.hook_angle or None,
        trigger_keyword=req.trigger_keyword or "GUIDE",
        campaign_id=req.campaign_id,
        max_accounts=int(req.max_accounts or 25),
        render_video=bool(req.render_video),
    )
    return {"success": True, **res}


@app.post("/api/social/content/{post_id}/engage-wave")
def api_social_content_engage_wave(post_id: int, req: SocialContentEngageWaveRequest):
    from core.social_content_engine import run_cross_account_engagement_wave
    try:
        res = run_cross_account_engagement_wave(
            post_id=post_id,
            max_peer_actions=max(1, min(50, int(req.max_peer_actions or 8))),
            include_comments=bool(req.include_comments),
            simulate_execute=bool(req.simulate_execute),
        )
        return {"success": True, **res}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/social/content/{post_id}/comment")
def api_social_content_comment(post_id: int, req: SocialContentCommentRequest):
    from core.social_content_engine import handle_post_comment
    try:
        res = handle_post_comment(
            post_id=post_id,
            author_handle=req.author_handle,
            comment_text=req.comment_text,
            app_base_url=req.app_base_url or "",
        )
        return {"success": True, **res}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/social/content/{post_id}/metrics")
def api_social_content_metrics(post_id: int, req: SocialContentMetricsRequest):
    from core.social_content_engine import record_post_metrics
    try:
        post = record_post_metrics(
            post_id=post_id,
            views=req.views,
            likes=req.likes,
            comments_count=req.comments_count,
            dm_triggers_sent=req.dm_triggers_sent,
            conversions=req.conversions,
            status=req.status,
        )
        return {"success": True, "post": post}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/social/content/evolve")
def api_social_content_evolve(req: SocialContentEvolveRequest):
    from core.social_content_engine import evolve_social_content_brain
    res = evolve_social_content_brain(min_views=int(req.min_views or 30), campaign_id=req.campaign_id)
    return {"success": True, **res}


@app.get("/api/social/content/media/{filename}")
def api_social_content_media(filename: str):
    from core.social_content_engine import get_content_media_file
    try:
        target = get_content_media_file(filename)
        return FileResponse(path=str(target), media_type="image/gif", filename=target.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Media file not found")


class BloodInspectRequest(BaseModel):
    url: str
    preset: Optional[str] = None
    spec: Optional[Dict[str, Any]] = None
    selector: Optional[str] = None
    main_only: bool = True
    include_tables: bool = True
    include_screenshot: bool = False


class BloodHarvestRequest(BaseModel):
    niche: str = ""
    location: str = "United States"
    target_count: int = 25
    concurrency: int = 6
    verify_mx: bool = True
    deep_contact_hop: bool = True
    save_to_campaign_id: Optional[int] = None
    auto_save: bool = False
    sync_social: bool = True
    extra_seed_urls: Optional[List[str]] = None


class BloodScreenshotRequest(BaseModel):
    url: str
    full_page: bool = False
    width: int = 1280
    height: int = 720
    dark: bool = False
    format: str = "png"
    selector: Optional[str] = None
    actions: Optional[List[Dict[str, Any]]] = None
    wait_for: Optional[str] = None
    delay_ms: Optional[int] = None


class BloodRunRequest(BaseModel):
    command: str = "render"
    urls: Optional[List[str]] = None
    html: Optional[str] = None
    preset: Optional[str] = None
    spec: Optional[Dict[str, Any]] = None
    script: Optional[str] = None
    actions: Optional[List[Dict[str, Any]]] = None
    outputs: Optional[str] = None
    selector: Optional[str] = None
    main_only: bool = False
    wait_until: Optional[str] = None
    wait_for: Optional[str] = None
    wait_function: Optional[str] = None
    delay_ms: Optional[int] = None
    block: Optional[List[str]] = None
    viewport: Optional[str] = None
    dark: bool = False
    no_javascript: bool = False
    no_links: bool = False
    no_images: bool = False
    format: Optional[str] = None
    timings: bool = True
    concurrency: int = 6


class BloodPdfRequest(BaseModel):
    url: Optional[str] = None
    html: Optional[str] = None
    paper: str = "letter"
    landscape: bool = False
    print_background: bool = True
    header_footer: bool = False
    margin: Optional[str] = None
    actions: Optional[List[Dict[str, Any]]] = None
    viewport: Optional[str] = None
    dark: bool = False


@app.get("/api/blood-browser/status")
def api_blood_browser_status(refresh: bool = False):
    from core.blood_browser import blood_browser
    return {"success": True, **blood_browser.get_status(force_refresh=bool(refresh))}


@app.post("/api/blood-browser/inspect")
async def api_blood_browser_inspect(req: BloodInspectRequest):
    from core.blood_browser import blood_browser, normalize_public_url
    try:
        normalize_public_url(req.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        res = await blood_browser.inspect_url(
            req.url,
            preset=req.preset,
            spec=req.spec,
            selector=req.selector,
            main_only=req.main_only,
            include_tables=req.include_tables,
            include_screenshot=req.include_screenshot,
        )
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"BloodBrowser inspect failed: {str(exc)[:200]}")


@app.post("/api/blood-browser/harvest")
async def api_blood_browser_harvest(req: BloodHarvestRequest):
    from core.blood_browser import blood_browser, normalize_public_url
    seeds = [s.strip() for s in (req.extra_seed_urls or []) if (s or "").strip()]
    for s in seeds:
        try:
            normalize_public_url(s)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if not (req.niche or "").strip() and not seeds:
        raise HTTPException(status_code=400, detail="Provide either niche or at least one seed URL")

    save_cid = req.save_to_campaign_id
    if save_cid is None and req.auto_save:
        save_cid = 0  # Auto-resolve active campaign inside harvest_unlimited_leads

    res = await blood_browser.harvest_unlimited_leads(
        niche=(req.niche or "").strip(),
        location=(req.location or "United States").strip(),
        target_count=req.target_count,
        concurrency=req.concurrency,
        verify_mx=req.verify_mx,
        deep_contact_hop=req.deep_contact_hop,
        save_to_campaign_id=save_cid,
        sync_social=req.sync_social,
        extra_seed_urls=seeds,
    )
    return res


@app.post("/api/blood-browser/screenshot")
async def api_blood_browser_screenshot(req: BloodScreenshotRequest):
    from core.blood_browser import blood_browser, normalize_public_url
    try:
        normalize_public_url(req.url)
        res = await blood_browser.capture_screenshot(
            req.url,
            full_page=req.full_page,
            width=req.width,
            height=req.height,
            dark=req.dark,
            fmt=req.format,
            selector=req.selector,
            actions=req.actions,
            wait_for=req.wait_for,
            delay_ms=req.delay_ms,
        )
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Screenshot failed: {str(exc)[:200]}")


@app.post("/api/blood-browser/run")
async def api_blood_browser_run(req: BloodRunRequest):
    """Universal runner exposing every BloodBrowser CLI capability (render, markdown, html, text, links, metadata, tables, extract, eval)."""
    from core.blood_browser import blood_browser, normalize_public_url
    try:
        for u in (req.urls or []):
            if (u or "").strip():
                normalize_public_url(u)
        return await blood_browser.run_capability(
            command=req.command,
            urls=req.urls,
            html_literal=req.html,
            preset=req.preset,
            spec=req.spec,
            script=req.script,
            actions=req.actions,
            outputs=req.outputs,
            selector=req.selector,
            main_only=req.main_only,
            wait_until=req.wait_until,
            wait_for=req.wait_for,
            wait_function=req.wait_function,
            delay_ms=req.delay_ms,
            block=req.block,
            viewport=req.viewport,
            dark=req.dark,
            no_javascript=req.no_javascript,
            no_links=req.no_links,
            no_images=req.no_images,
            format_opt=req.format,
            timings=req.timings,
            concurrency=req.concurrency,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"BloodBrowser run failed: {str(exc)[:200]}")


@app.post("/api/blood-browser/pdf")
async def api_blood_browser_pdf(req: BloodPdfRequest):
    """Prints any public URL or literal HTML to PDF cleanly using BloodBrowser."""
    from core.blood_browser import blood_browser
    try:
        return await blood_browser.export_pdf(
            url=req.url,
            html_literal=req.html,
            paper=req.paper,
            landscape=req.landscape,
            print_background=req.print_background,
            header_footer=req.header_footer,
            margin=req.margin,
            actions=req.actions,
            viewport=req.viewport,
            dark=req.dark,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"PDF export failed: {str(exc)[:200]}")


@app.get("/api/blood-browser/media/{filename}")
def api_blood_browser_media(filename: str):
    from core.blood_browser import get_capture_file
    try:
        target = get_capture_file(filename)
        ext = target.suffix.lower()
        media_type = "image/png" if ext == ".png" else ("image/jpeg" if ext in (".jpg", ".jpeg") else "application/pdf")
        return FileResponse(path=str(target), media_type=media_type, filename=target.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Capture file not found")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host=settings.HOST, port=settings.PORT, reload=settings.DEBUG)
