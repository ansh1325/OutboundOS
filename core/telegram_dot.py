import asyncio
import contextvars
import json
import os
import re
import smtplib
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo
import httpx

_LOCAL_CAPTURE_SINK: contextvars.ContextVar[Optional[List[Dict[str, Any]]]] = contextvars.ContextVar(
    "_local_dot_sink",
    default=None,
)

from config import settings
from database import (
    create_agent_goal,
    create_dot_approval,
    get_connection,
    get_dot_approval,
    get_dot_memories,
    get_kill_switch_status,
    get_recent_agent_goals,
    get_system_state,
    resolve_dot_approval,
    save_campaign,
    save_outreach,
    set_dot_memory,
    set_kill_switch,
    set_system_state,
)


def _split_telegram_chunks(text: str, max_len: int = 3800) -> List[str]:
    """Splits long Telegram responses cleanly on line boundaries."""
    raw = (text or "").strip()
    if not raw:
        return []
    if len(raw) <= max_len:
        return [raw]
    chunks: List[str] = []
    cur: List[str] = []
    cur_len = 0
    for line in raw.splitlines():
        add_len = len(line) + 1
        if cur and cur_len + add_len > max_len:
            chunks.append("\n".join(cur))
            cur = [line]
            cur_len = len(line)
        else:
            cur.append(line)
            cur_len += add_len
    if cur:
        chunks.append("\n".join(cur))
    return chunks


class TelegramDotAgent:
    """
    Two-way autonomous Telegram 'Personal Dot' controller:
    - Listens continuously via Telegram Bot API getUpdates inside the daemon.
    - Controls lead generation, multi-account outreach waves, warmup, and inbox checks.
    - Runs background goals (agent_goals) and persists standing instructions (dot_memory).
    - Requires inline button approval (✅ Approve / ❌ Cancel) for consequential changes.
    """

    def __init__(self) -> None:
        self._running: bool = False
        self._background_tasks: Set[asyncio.Task] = set()
        self._webhook_cleared: bool = False
        self._bot_username: str = ""

    @property
    def token(self) -> str:
        return (getattr(settings, "TELEGRAM_BOT_TOKEN", "") or os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()

    def allowed_chat_ids(self) -> Set[str]:
        """Returns configured authorized Telegram chat/user IDs."""
        ids: Set[str] = set()
        raw_sources = (
            getattr(settings, "TELEGRAM_CHAT_ID", "") or "",
            getattr(settings, "ADMIN_TELEGRAM_CHAT_ID", "") or "",
            os.getenv("TELEGRAM_CHAT_ID", ""),
            os.getenv("ADMIN_TELEGRAM_CHAT_ID", ""),
        )
        for src in raw_sources:
            for part in str(src).split(","):
                clean = part.strip()
                if clean:
                    ids.add(clean)
        return ids

    def is_authorized(self, chat_id: Any, user_id: Any = None) -> bool:
        """Strictly permits only owner-configured chat or admin IDs (or local /dot console)."""
        if _LOCAL_CAPTURE_SINK.get() is not None:
            return True
        allowed = self.allowed_chat_ids()
        if not allowed:
            return False
        candidates = {str(chat_id).strip()}
        if user_id is not None:
            candidates.add(str(user_id).strip())
        return bool(candidates & allowed)

    def default_reply_chat_id(self) -> str:
        """Returns primary chat ID for proactive Dot updates."""
        cid = (getattr(settings, "TELEGRAM_CHAT_ID", "") or os.getenv("TELEGRAM_CHAT_ID", "")).strip()
        if cid:
            return cid.split(",")[0].strip()
        admin = os.getenv("ADMIN_TELEGRAM_CHAT_ID", "").strip()
        return admin.split(",")[0].strip() if admin else ""

    async def _api_call(self, method: str, payload: Optional[Dict[str, Any]] = None, timeout: float = 15.0) -> Dict[str, Any]:
        """Calls a Telegram Bot API method cleanly and decodes JSON."""
        tok = self.token
        if not tok:
            return {"ok": False, "error": "missing_token"}
        url = f"https://api.telegram.org/bot{tok}/{method}"
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, json=payload or {})
            try:
                return resp.json()
            except Exception:
                return {"ok": False, "status_code": resp.status_code, "text": resp.text[:200]}

    async def send_message(
        self,
        chat_id: Any,
        text: str,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Sends plain-text messages (or captures locally for /dot web console)."""
        sink = _LOCAL_CAPTURE_SINK.get()
        if sink is not None:
            clean = (text or "").strip()
            if clean:
                sink.append({"text": clean, "reply_markup": reply_markup})
            return True
        chunks = _split_telegram_chunks(text)
        if not chunks or not self.token:
            return False
        ok_all = True
        for idx, chunk in enumerate(chunks):
            body: Dict[str, Any] = {
                "chat_id": str(chat_id),
                "text": chunk,
                "disable_web_page_preview": True,
            }
            if reply_markup and idx == len(chunks) - 1:
                body["reply_markup"] = reply_markup
            try:
                res = await self._api_call("sendMessage", body, timeout=12.0)
                if not res.get("ok"):
                    ok_all = False
            except Exception:
                ok_all = False
        return ok_all

    async def answer_callback(self, callback_id: str, text: str = "Done") -> None:
        """Clears Telegram's loading spinner on inline button presses."""
        if _LOCAL_CAPTURE_SINK.get() is not None:
            return
        if not callback_id or not self.token:
            return
        try:
            await self._api_call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:180]})
        except Exception:
            pass

    async def register_bot_commands(self) -> bool:
        """Registers native Telegram slash-menu commands for one-tap mobile & desktop access."""
        if not self.token:
            return False
        commands = [
            {"command": "startwork", "description": "Start daily work & finish 30+/day across every account"},
            {"command": "menu", "description": "Open Personal Dot quick-action buttons"},
            {"command": "status", "description": "Live sends, quota, buffer & replies"},
            {"command": "catchup", "description": "Clear wait timers & finish today's 30/acc quota"},
            {"command": "find", "description": "Find & verify new leads (/find 25)"},
            {"command": "scrape", "description": "Unlimited BloodBrowser scrape (/scrape 50 niche | city)"},
            {"command": "inspect", "description": "Deep JS inspect a URL (/inspect https://site.com)"},
            {"command": "accounts", "description": "Check all 21 Gmail accounts & limits"},
            {"command": "replies", "description": "Hot deals & latest prospect replies"},
            {"command": "wave", "description": "Run an outreach send wave now"},
            {"command": "poll", "description": "Poll Gmail inboxes for new replies"},
            {"command": "apollo", "description": "Own-Apollo & 90d LinkedIn/X engine status"},
            {"command": "linkedin", "description": "Hunt active <90d LinkedIn leads"},
            {"command": "x", "description": "Hunt active X / builder leads"},
            {"command": "goals", "description": "View Dot tasks & saved memory rules"},
            {"command": "pause", "description": "Pause all outbound sending"},
            {"command": "resume", "description": "Resume outbound sending"},
            {"command": "help", "description": "Show full Personal Dot command guide"},
        ]
        try:
            res = await self._api_call("setMyCommands", {"commands": commands}, timeout=10.0)
            return bool(res.get("ok"))
        except Exception:
            return False

    @staticmethod
    def main_menu_keyboard() -> Dict[str, Any]:
        """Returns the primary Personal Dot inline control menu."""
        paused = get_kill_switch_status()
        pause_label = "▶ Resume Outreach" if paused else "⏸ Pause Outreach"
        return {
            "inline_keyboard": [
                [
                    {"text": "▶ Start Work", "callback_data": "dot:start_work"},
                    {"text": "📊 Live Status", "callback_data": "dot:status"},
                ],
                [
                    {"text": "🔑 Accounts (30+/d)", "callback_data": "dot:accounts"},
                    {"text": "🔎 Find 25 Leads", "callback_data": "dot:find25"},
                ],
                [
                    {"text": "🚀 Run Send Wave", "callback_data": "dot:wave"},
                    {"text": "🔄 Poll Inbox", "callback_data": "dot:poll_inbox"},
                ],
                [
                    {"text": "💬 Recent Replies", "callback_data": "dot:replies"},
                    {"text": "🎯 Goals & Memory", "callback_data": "dot:goals"},
                ],
                [
                    {"text": pause_label, "callback_data": "dot:toggle_pause"},
                ],
            ]
        }

    def build_help_text(self) -> str:
        """Formats the Personal Dot command & natural-language guide."""
        return (
            "🤖 Personal Dot — Always-On OutboundOS Agent\n"
            "Text me any goal in plain English or tap a button below.\n\n"
            "Quick Commands:\n"
            "• /startwork — Start full daily outreach & complete 30+/day on every account (~150–180m)\n"
            "• /status — Live sends, quota, buffer & replies\n"
            "• /catchup — Clear hold timers & catch up to 30/inbox today\n"
            "• /accounts — All 21 inboxes (30–32/d, throttled, auth issues)\n"
            "• /test_accounts — Live SMTP check on blocked/auth accounts\n"
            "• /find 30 in Florida — Find & verify new leads in background\n"
            "• /scrape 50 roofers | Austin TX — Unlimited BloodBrowser scrape + auto-save\n"
            "• /inspect <url> — Deep JS DOM, JSON-LD, email, phone & social inspect\n"
            "• /wave — Dispatch an outreach wave immediately\n"
            "• /warmup — Run a P2P warmup round across ramping accounts\n"
            "• /replies — Check latest replies & hot deals\n"
            "• /poll — Poll all connected Gmail inboxes right now\n"
            "• /goals — View active & completed Dot tasks\n"
            "• /apollo — Own-Apollo + LinkedIn/X 90d engine status\n"
            "• /linkedin <niche | city> — Hunt 30–90d active LinkedIn leads\n"
            "• /lookalike [company/url | notes] — View or teach Best-Client Lookalike Twins\n"
            "• /multichannel — Copy-ready LinkedIn/IG/FB 1-on-1 DMs for top leads\n"
            "• /x <niche | city> — Hunt active X/Twitter & builder leads\n"
            "• /setplatform <serper|x|linkedin|apify|apollo|hunter> <key> — Connect a platform key\n"
            "• /setapollo <api_key> — Plug in optional Apollo.io key securely\n"
            "• /remember <rule> — Save a standing preference\n"
            "• /new_campaign <niche | location | offer> — Plan & approve a new campaign\n"
            "• /reply <email_or_company> | <text> — Draft & approve an email reply\n"
            "• /setpass <id_or_email> <app_password> — Update Gmail App Password & resume\n"
            "• /pause or /resume — Toggle safety kill switch (asks confirmation)"
        )

    def build_lookalike_text(self, campaign_id: Optional[int] = None) -> str:
        from core.lookalike_engine import lookalike_engine
        from core.auto_scheduler import auto_scheduler
        cid = campaign_id or (auto_scheduler._get_active_campaign_ids() or [7])[0]
        prof = lookalike_engine.build_lookalike_profile(cid)
        seeds = ", ".join(prof.get("seed_companies") or ["None yet"])
        kws = ", ".join(prof.get("winning_keywords") or []) or "general trade"
        return (
            f"🧬 Best-Client Lookalike DNA (Campaign #{cid})\n"
            f"• Winning Seeds: {seeds}\n"
            f"• Target Sub-Niches: {kws}\n"
            f"• Ideal Review Range: {prof['ideal_review_min']}–{prof['ideal_review_max']} reviews\n"
            f"• Auto-Skip 24/7 Live Answering Centers: ON\n\n"
            "Tip: Add another ideal client anytime with:\n"
            "`/lookalike Athens Plumbing | independent well & plumbing shop`"
        )

    def build_multichannel_text(self, limit: int = 5) -> str:
        from core.multichannel_assist import get_ready_multichannel_queue
        items = get_ready_multichannel_queue(limit=limit)
        if not items:
            return "No active leads with verified social/LinkedIn URLs in queue yet."
        lines = ["💬 Ready 1-on-1 Multi-Channel Social/LinkedIn DMs:"]
        for it in items[:limit]:
            url = it.get("linkedin_url") or it.get("facebook_url") or it.get("instagram_url") or it.get("twitter_url")
            chan = "LinkedIn" if it.get("linkedin_url") else ("Facebook" if it.get("facebook_url") else ("Instagram" if it.get("instagram_url") else "X"))
            lines.append(
                f"\n• {it['company_name']} ({chan}: {url})\n"
                f"  Note: {it['linkedin_connection_note']}"
            )
        return "\n".join(lines)[:3800]

    def build_apollo_status_text(self) -> str:
        """Reports built-in $0 90-day live-signal Own-Apollo capabilities and platform connectors."""
        from core.apollo_engine import apollo_engine
        caps = apollo_engine.get_capabilities()
        return (
            "🚀 Built-in Own-Apollo & 90-Day Multi-Platform Engine\n"
            f"• 90-Day Site Freshness & On-Site LinkedIn/X Extractor: ON\n"
            f"• Free 90d Live Feeds (News 90d / GitHub 90d / HN 90d): ON\n"
            f"• Playwright 403/JS Rescue + Maps/BBB/OSM: {'Ready' if caps.get('playwright_js_browser_extract') else 'Unavailable'}\n"
            f"• Serper (LinkedIn & X 90d Filter qdr:m3): {'Connected' if caps.get('serper_90d_linkedin_x') else 'Optional'}\n"
            f"• X Official API v2 (Recent Tweets): {'Connected' if caps.get('x_official_api_v2') else 'Optional'}\n"
            f"• LinkedIn Session (li_at): {'Connected' if caps.get('linkedin_session_connected') else 'Optional'}\n"
            f"• Apify Social Actors: {'Connected' if caps.get('apify_social_actors') else 'Optional'}\n"
            f"• Apollo / Hunter / AMF APIs: {'Apollo' if caps.get('apollo_api_configured') else '-'} / "
            f"{'Hunter' if caps.get('hunter_configured') else '-'} / {'AMF' if caps.get('anymailfinder_configured') else '-'}\n\n"
            "Commands:\n"
            "• /find 30 <niche/city> — Hunt & verify active leads across all channels\n"
            "• /linkedin <keyword | city> — Hunt <90d active LinkedIn operators\n"
            "• /x <keyword | city> — Hunt active X founders & <90d builders\n"
            "• /setplatform <serper|x|linkedin|apify|apollo|hunter> <key>"
        )

    async def _handle_set_apollo_key(self, chat_id: str, raw_key: str, message_id: Optional[int]) -> None:
        """Stores an optional Apollo API key cleanly and deletes the plaintext message in chat."""
        await self._handle_set_platform(chat_id, f"apollo {raw_key}", message_id=message_id)

    async def _handle_set_platform(self, chat_id: str, raw_args: str, message_id: Optional[int]) -> None:
        """Stores any optional platform token securely (auto-deletes secret message from Telegram chat)."""
        if message_id is not None:
            try:
                await self._api_call("deleteMessage", {"chat_id": str(chat_id), "message_id": int(message_id)})
            except Exception:
                pass
        parts = (raw_args or "").strip().split(None, 1)
        if len(parts) < 2 or len(parts[1].strip()) < 6:
            await self.send_message(chat_id, "Usage: /setplatform <serper|x|linkedin|apify|apollo|hunter|amf> <token>")
            return
        alias, secret = parts[0].lower().strip(), parts[1].strip()
        key_map = {
            "serper": ("SERPER_API_KEY", "serper_api_key", "Serper (90d LinkedIn/X Search)"),
            "x": ("X_BEARER_TOKEN", "x_bearer_token", "X Official API v2"),
            "twitter": ("X_BEARER_TOKEN", "x_bearer_token", "X Official API v2"),
            "linkedin": ("LINKEDIN_LI_AT", "linkedin_li_at", "LinkedIn Session Cookie"),
            "apify": ("APIFY_API_TOKEN", "apify_api_token", "Apify Social Actors"),
            "apollo": ("APOLLO_API_KEY", "apollo_api_key", "Apollo.io API"),
            "hunter": ("HUNTER_API_KEY", "hunter_api_key", "Hunter.io API"),
            "amf": ("ANYMAILFINDER_API_KEY", "anymailfinder_api_key", "AnymailFinder API"),
        }
        target = key_map.get(alias)
        if not target:
            await self.send_message(chat_id, f"❌ Unknown platform '{alias}'. Supported: serper, x, linkedin, apify, apollo, hunter, amf")
            return
        attr_name, state_k, label = target
        setattr(settings, attr_name, secret)
        set_system_state(state_k, secret)
        await self.send_message(chat_id, f"✅ {label} connected cleanly to OutboundOS!")

    async def _run_social_platform_hunt(self, chat_id: str, platform: str, raw_spec: str) -> None:
        """Hunts active <90d prospects directly from LinkedIn, X/Twitter, GitHub, Hacker News, or News."""
        from scrapers.social_bio_hunter import (
            hunt_linkedin_90d_active,
            hunt_live_builder_and_news_signals,
            hunt_x_recent_signals,
        )

        spec = (raw_spec or "").strip()
        parts = [p.strip() for p in re.split(r"\s*\|\s*", spec) if p.strip()]
        keyword = parts[0] if parts else "water damage restoration"
        location = parts[1] if len(parts) >= 2 else ""

        if platform == "linkedin":
            items = await hunt_linkedin_90d_active(keyword, location, limit=8)
            label = "LinkedIn (<90d active)"
        else:
            x_hits, live_hits = await asyncio.gather(
                hunt_x_recent_signals(keyword, location, limit=6),
                hunt_live_builder_and_news_signals(keyword, location, limit=6),
                return_exceptions=True,
            )
            items = []
            if isinstance(x_hits, list):
                items.extend(x_hits)
            if isinstance(live_hits, list):
                items.extend(live_hits)
            label = "X / Live <90d Platforms"

        if not items:
            hint = (
                "No <90d results returned right now. Connect a free Serper key (/setplatform serper <key>) "
                "or X Bearer token (/setplatform x <token>) / LinkedIn session (/setplatform linkedin <li_at>) "
                "to unlock deep live search on that platform."
            )
            await self.send_message(chat_id, f"🔎 {label} search for '{keyword}':\n{hint}")
            return

        lines = [f"✅ Top {len(items[:6])} {label} matches for '{keyword}':"]
        for it in items[:6]:
            sig = (it.get("intent_signal") or it.get("bio_snippet") or "")[:75]
            lines.append(f"• {it.get('company_name')} — {it.get('email') or it.get('website')}\n  {sig}")
        await self.send_message(chat_id, "\n".join(lines))

    def build_status_text(self) -> str:
        """Builds a concise, verified snapshot directly from AutoScheduler + SQLite."""
        from core.auto_scheduler import auto_scheduler
        from core.account_pool import account_pool

        st = auto_scheduler.get_status()
        pool = account_pool.get_pool_summary()
        accounts = pool.get("accounts") or []
        healthy_30 = sum(1 for a in accounts if a.get("status") == "active" and not a.get("is_backup") and int(a.get("effective_limit") or 0) >= 30)
        throttled = sum(1 for a in accounts if a.get("status") == "active" and not a.get("is_backup") and 0 < int(a.get("effective_limit") or 0) < 30)
        backups = sum(1 for a in accounts if a.get("is_backup") or a.get("status") == "backup")
        cooldown = sum(1 for a in accounts if a.get("status") == "warmup_only")
        auth_req = sum(1 for a in accounts if a.get("status") == "auth_required")
        fb = st.get("fleet_bounce_metrics") or {}

        conn = get_connection()
        try:
            hot_cnt = int(conn.execute("SELECT COUNT(*) FROM leads WHERE status = 'hot_deal_in_progress'").fetchone()[0] or 0)
            active_camps = [
                f"#{r['id']} {r['name']}"
                for r in conn.execute("SELECT id, name FROM campaigns WHERE status = 'active' ORDER BY id").fetchall()
            ]
        finally:
            conn.close()

        goals = get_recent_agent_goals(limit=3)
        running_goals = sum(1 for g in goals if g.get("status") == "running")
        kill_str = "🛑 PAUSED (Kill Switch ON)" if get_kill_switch_status() else "🟢 SENDING ENABLED"
        daemon_str = "Active" if st.get("daemon_running") else "Stopped"

        cp = st.get("client_checkpoint") or {}
        cp_line = (
            f"• 60d Client Check ({cp.get('date', '2027-02-25')}): {cp.get('status', 'active').replace('_', ' ').title()}"
            if cp
            else ""
        )

        lines = [
            f"📊 Personal Dot Status — {kill_str}",
            f"• Scheduler: {daemon_str} | Buffer: {st.get('ready_leads_buffer', 0)} ready leads",
            f"• Cold Outreach Today: {st.get('sent_today', 0)} / {st.get('daily_quota_total', 0)} "
            f"({st.get('daily_completion_pct', 0)}%, {st.get('remaining_daily_capacity', 0)} left)",
            f"• Accounts ({st.get('total_accounts', 0)}): {healthy_30} @ max 30/d | "
            f"{backups} backup | {throttled} throttled | {cooldown} cooldown | {auth_req} need password",
            f"• Guardrails: Weekdays 5 AM-Noon local | 10m gap | Plain text / 0 links #1 | Tracking OFF | 7d bounce {fb.get('bounce_pct_7d', 0)}%",
            f"• Active Campaigns: {', '.join(active_camps) if active_camps else 'None'}",
            f"• Hot Deals: {hot_cnt} | Background Dot Goals Running: {running_goals}",
            f"• Next Window/Wave: {st.get('next_scheduled_run', 'Pending')}",
        ]
        if cp_line:
            lines.append(cp_line)
        return "\n".join(lines)

    def build_accounts_text(self) -> str:
        """Builds a grouped per-account report showing live daily caps and blockers."""
        from core.account_pool import account_pool

        pool = account_pool.get_pool_summary()
        accounts = pool.get("accounts") or []
        healthy, backups, throttled, cooldown, auth_req = [], [], [], [], []
        for a in accounts:
            st_val = a.get("status", "active")
            lim = int(a.get("effective_limit") or 0)
            sent = int(a.get("sent_today") or 0)
            entry = f"#{a['id']} {a['email']} ({sent}/{lim})"
            if a.get("is_backup") or st_val == "backup":
                backups.append(f"#{a['id']} {a['email']} [Standby Reserve]")
            elif st_val == "auth_required":
                auth_req.append(f"#{a['id']} {a['email']}")
            elif st_val == "warmup_only":
                cooldown.append(f"#{a['id']} {a['email']}")
            elif st_val != "active":
                cooldown.append(f"#{a['id']} {a['email']} [{st_val}]")
            elif lim >= 30:
                healthy.append(entry)
            else:
                throttled.append(entry)

        sections = [
            f"🔑 Fleet Summary — {pool.get('total_sent_today', 0)}/{pool.get('total_capacity_today', 0)} cold quota today (Max 30/inbox — add more inboxes to scale)",
            f"\n🟢 Healthy Max 30/day ({len(healthy)}):\n" + ("\n".join(healthy) if healthy else "None"),
        ]
        if backups:
            sections.append(f"\n🛡️ Warmed Backup Reserve ({len(backups)}):\n" + "\n".join(backups))
        if throttled:
            sections.append(f"\n🟡 HealthGate Throttled / Ramping ({len(throttled)}):\n" + "\n".join(throttled))
        if cooldown:
            sections.append(f"\n🟠 24h Cooldown ({len(cooldown)}):\n" + "\n".join(cooldown))
        if auth_req:
            sections.append(
                f"\n🔴 Need New Gmail App Password ({len(auth_req)}):\n"
                + "\n".join(auth_req)
                + "\nTip: /setpass <id_or_email> <16char_password> fixes & tests one directly."
            )
        return "\n".join(sections)

    def build_replies_text(self) -> str:
        """Summarizes active hot leads and latest inbound prospect replies from SQLite."""
        conn = get_connection()
        try:
            hot = conn.execute(
                """
                SELECT id, company_name, email, status,
                       COALESCE(human_last_outbound_at, human_last_nudge_at, created_at) AS activity_at
                FROM leads
                WHERE status IN ('hot_deal_in_progress', 'interested', 'meeting_booked')
                ORDER BY COALESCE(human_last_outbound_at, human_last_nudge_at, created_at) DESC, id DESC LIMIT 8
                """
            ).fetchall()
            inbound = conn.execute(
                """
                SELECT l.company_name, l.email, o.subject, o.body, o.sent_at
                FROM outreach o
                JOIN leads l ON l.id = o.lead_id
                WHERE o.status = 'replied'
                ORDER BY o.id DESC LIMIT 5
                """
            ).fetchall()
        finally:
            conn.close()

        lines = ["💬 Hot Deals & Latest Replies:"]
        if hot:
            for r in hot:
                lines.append(f"• {r['company_name']} ({r['email']}) — {r['status']}")
        else:
            lines.append("• No active hot deals right now.")
        if inbound:
            lines.append("\nLatest Inbound Messages:")
            for r in inbound:
                snippet = re.sub(r"\s+", " ", (r["body"] or "").strip())[:140]
                lines.append(f"- {r['company_name']}: \"{snippet}\"")
        return "\n".join(lines)

    def build_goals_and_memory_text(self) -> str:
        """Lists recent Dot background goals, active trial conversion targets, and saved persistent rules."""
        from core.auto_scheduler import auto_scheduler
        from core.campaign_profile import get_campaign_conversion_progress
        goals = get_recent_agent_goals(limit=6)
        memories = get_dot_memories(limit=8)
        icons = {"completed": "✅", "running": "⏳", "pending": "🕒", "failed": "❌", "cancelled": "🚫"}
        lines = ["🎯 Recent Dot Goals:"]
        cids = auto_scheduler._get_active_campaign_ids()
        for cid in cids[:3]:
            prog = get_campaign_conversion_progress(cid)
            if prog.get("target_conversions"):
                lines.append(
                    f"🚀 Campaign #{cid} [{prog['conversion_goal']}]: {prog['converted']} / {prog['target_conversions']} converted"
                )
        if goals:
            for g in goals:
                ic = icons.get(g.get("status", ""), "•")
                res = f" -> {g['result_summary']}" if g.get("result_summary") else ""
                lines.append(f"{ic} #{g['id']} [{g['status']}] {g['goal_text'][:70]}{res}")
        else:
            lines.append("• No goals queued yet.")

        lines.append("\n🧠 Persistent Dot Memory:")
        if memories:
            for m in memories:
                lines.append(f"• {m['key']}: {m['value']}")
        else:
            lines.append("• Empty. Teach me with /remember <rule>")
        return "\n".join(lines)

    def _track_task(self, coro) -> asyncio.Task:
        """Creates a supervised asyncio task detached from any request-scoped web capture sink."""
        ctx = contextvars.copy_context()
        ctx.run(_LOCAL_CAPTURE_SINK.set, None)
        task = ctx.run(asyncio.create_task, coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def _run_find_leads_goal(self, goal_id: int, chat_id: str, target_count: int, campaign_id: int, hint: str = "") -> None:
        """Executes LeadReplenisher as a background Dot goal and notifies Telegram on completion."""
        from database import update_agent_goal
        from core.lead_replenisher import lead_replenisher

        try:
            res = await lead_replenisher.replenish_leads(campaign_id=campaign_id, target_count=target_count)
            added = int(res.get("added", 0) or 0)
            reservoir = int(res.get("total_reservoir", 0) or 0)
            metros = ", ".join((res.get("metros_searched") or [])[:5])
            summary = f"Added {added} new verified leads (buffer now {reservoir})"
            if metros:
                summary += f" across {metros}"
            update_agent_goal(goal_id, "completed", summary)
            await self.send_message(
                chat_id,
                f"✅ Goal #{goal_id} Done: Found {added} new lead(s) for Campaign #{campaign_id}.\n"
                f"Buffer ready to send: {reservoir} lead(s)."
                + (f"\nMetros checked: {metros}" if metros else ""),
                reply_markup={"inline_keyboard": [[{"text": "🚀 Run Send Wave Now", "callback_data": "dot:wave"}]]} if added > 0 else None,
            )
        except Exception as exc:
            update_agent_goal(goal_id, "failed", str(exc))
            await self.send_message(chat_id, f"❌ Goal #{goal_id} failed: {exc}")

    async def _stage_approval(
        self,
        chat_id: str,
        action_type: str,
        summary: str,
        payload: Dict[str, Any],
        approve_label: str = "✅ Approve",
    ) -> None:
        """Saves a pending human approval and sends Telegram inline [Approve] / [Cancel] buttons."""
        app_id = uuid.uuid4().hex[:10]
        create_dot_approval(app_id, str(chat_id), action_type, summary, payload)
        markup = {
            "inline_keyboard": [[
                {"text": approve_label, "callback_data": f"approve:{app_id}"},
                {"text": "❌ Cancel", "callback_data": f"reject:{app_id}"},
            ]]
        }
        await self.send_message(chat_id, f"🔐 Approval Required:\n{summary}", reply_markup=markup)

    async def _execute_test_accounts_smtp(self, chat_id: str) -> None:
        """Checks live SMTP authentication on auth_required & cooldown inboxes without disrupting sends."""
        from core.account_pool import account_pool

        conn = get_connection()
        try:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, email, smtp_user, smtp_password, smtp_host, smtp_port, status FROM email_accounts "
                    "WHERE status IN ('auth_required', 'warmup_only') ORDER BY id"
                ).fetchall()
            ]
        finally:
            conn.close()

        if not rows:
            await self.send_message(chat_id, "✅ All active accounts are authenticated; no auth_required or cooldown accounts found.")
            return

        loop = asyncio.get_running_loop()

        def _probe_one(acc: Dict[str, Any]) -> Tuple[Dict[str, Any], bool, str]:
            try:
                with smtplib.SMTP(acc.get("smtp_host") or "smtp.gmail.com", int(acc.get("smtp_port") or 587), timeout=7) as srv:
                    srv.starttls()
                    srv.login(acc["smtp_user"], acc["smtp_password"])
                return acc, True, "OK"
            except Exception as exc:
                return acc, False, str(exc)[:90]

        results = await asyncio.gather(*[loop.run_in_executor(None, _probe_one, r) for r in rows])
        lines = ["🔍 SMTP Credential Check Results:"]
        recovered = 0
        for acc, ok, msg in results:
            if ok and acc["status"] == "auth_required":
                conn2 = get_connection()
                try:
                    conn2.execute(
                        "UPDATE email_accounts SET status='active', health_status='healthy', last_error_message=NULL WHERE id=?",
                        (acc["id"],),
                    )
                    conn2.commit()
                    recovered += 1
                finally:
                    conn2.close()
                lines.append(f"✅ #{acc['id']} {acc['email']} — AUTH OK (restored active)")
            elif ok:
                lines.append(f"🟡 #{acc['id']} {acc['email']} — AUTH OK (still in {acc['status']})")
            else:
                lines.append(f"❌ #{acc['id']} {acc['email']} — {msg}")
        if recovered:
            account_pool.invalidate_cache()
        await self.send_message(chat_id, "\n".join(lines))

    async def _execute_blood_scrape(self, chat_id: str, spec: str) -> None:
        """Runs unlimited BloodBrowser lead scraping from Telegram Dot / /dot console."""
        from core.blood_browser import blood_browser
        clean_spec = (spec or "").strip()
        if not clean_spec:
            await self.send_message(chat_id, "Usage: `/scrape 50 roofers | Austin, TX` or `/scrape https://directory.com/list`")
            return

        parts = [p.strip() for p in clean_spec.split("|", 1)]
        head = parts[0]
        location = parts[1] if len(parts) > 1 and parts[1] else "United States"

        seeds = []
        tokens = head.split()
        target_count = 30
        niche_tokens = []
        for tok in tokens:
            if tok.startswith(("http://", "https://")):
                seeds.append(tok)
            elif tok.isdigit() and niche_tokens == [] and target_count == 30:
                target_count = max(1, min(500, int(tok)))
            else:
                niche_tokens.append(tok)
        niche = " ".join(niche_tokens).strip()

        async def _run_scrape():
            try:
                res = await blood_browser.harvest_unlimited_leads(
                    niche=niche,
                    location=location,
                    target_count=target_count,
                    concurrency=6,
                    verify_mx=True,
                    deep_contact_hop=True,
                    save_to_campaign_id=0,
                    sync_social=True,
                    extra_seed_urls=seeds,
                )
                lines = [
                    f"🩸 **BloodBrowser Scrape Complete** ({res.get('elapsed_seconds', 0)}s)",
                    f"• Domains discovered: {res.get('discovered_domains', 0)} | Qualified: **{res.get('qualified_count', 0)}**",
                    f"• Emails: {res.get('emails_found', 0)} | Phones: {res.get('phones_found', 0)} | Socials: {res.get('social_profiles_found', 0)}",
                    f"• Saved to DB: {len(res.get('saved_lead_ids') or [])} leads, {len(res.get('saved_social_ids') or [])} social handles",
                ]
                for ld in (res.get("leads") or [])[:5]:
                    lines.append(
                        f"  - {ld.get('company_name')}: {ld.get('email') or ld.get('phone') or 'social'} ({ld.get('decision_maker')})"
                    )
                await self.send_message(chat_id, "\n".join(lines))
            except Exception as exc:
                await self.send_message(chat_id, f"❌ BloodBrowser scrape error: {str(exc)[:180]}")

        if _LOCAL_CAPTURE_SINK.get() is not None:
            await _run_scrape()
        else:
            await self.send_message(chat_id, f"🩸 BloodBrowser harvesting {target_count} leads for '{niche or seeds[0]}' ({location})...")
            self._track_task(_run_scrape())

    async def _execute_blood_inspect(self, chat_id: str, url_arg: str) -> None:
        """Inspects a public URL with BloodBrowser live JS DOM & structured extraction."""
        from core.blood_browser import blood_browser, normalize_public_url
        try:
            norm = normalize_public_url(url_arg)
        except ValueError as err:
            await self.send_message(chat_id, f"❌ Blocked URL: {err}")
            return

        async def _run_inspect():
            try:
                res = await blood_browser.inspect_url(norm, preset="contacts", include_tables=True, include_screenshot=False)
                intel = res.get("intel") or {}
                lines = [
                    f"🔬 **BloodBrowser Inspect:** {res.get('url')} (HTTP {res.get('status')})",
                    f"• Company: {intel.get('company_name') or 'Unknown'} | DM: {intel.get('decision_maker') or 'Owner'}",
                    f"• Emails: {', '.join(intel.get('emails') or []) or 'none'}",
                    f"• Phones: {', '.join(intel.get('phones') or []) or 'none'}",
                    f"• Socials: {', '.join((intel.get('socials') or {}).keys()) or 'none'}",
                    f"• Tables: {len(res.get('tables') or [])} | JSON-LD blocks: {intel.get('json_ld_count', 0)}",
                ]
                await self.send_message(chat_id, "\n".join(lines))
            except Exception as exc:
                await self.send_message(chat_id, f"❌ Inspect failed: {str(exc)[:180]}")

        if _LOCAL_CAPTURE_SINK.get() is not None:
            await _run_inspect()
        else:
            await self.send_message(chat_id, f"🔬 Rendering live JS DOM for {norm}...")
            self._track_task(_run_inspect())

    async def _handle_set_password(self, chat_id: str, args_text: str, message_id: Optional[int]) -> None:
        """Updates an account's SMTP App Password, tests live login, and restores active status if valid."""
        from core.account_pool import account_pool

        if message_id is not None:
            try:
                await self._api_call("deleteMessage", {"chat_id": str(chat_id), "message_id": int(message_id)})
            except Exception:
                pass

        parts = args_text.strip().split(None, 1)
        if len(parts) < 2:
            await self.send_message(chat_id, "Usage: /setpass <account_id_or_email> <16_char_app_password>")
            return
        ident, new_pass = parts[0].strip(), parts[1].replace(" ", "").strip()
        conn = get_connection()
        try:
            if ident.isdigit():
                row = conn.execute("SELECT * FROM email_accounts WHERE id = ?", (int(ident),)).fetchone()
            else:
                row = conn.execute("SELECT * FROM email_accounts WHERE LOWER(email) = LOWER(?)", (ident,)).fetchone()
        finally:
            conn.close()
        if not row:
            await self.send_message(chat_id, f"❌ Account '{ident}' not found.")
            return
        acc = dict(row)

        loop = asyncio.get_running_loop()

        def _test_login() -> Tuple[bool, str]:
            try:
                with smtplib.SMTP(acc.get("smtp_host") or "smtp.gmail.com", int(acc.get("smtp_port") or 587), timeout=8) as srv:
                    srv.starttls()
                    srv.login(acc["smtp_user"], new_pass)
                return True, "Authenticated"
            except Exception as exc:
                return False, str(exc)[:100]

        ok, detail = await loop.run_in_executor(None, _test_login)
        if not ok:
            await self.send_message(chat_id, f"❌ Login failed for #{acc['id']} {acc['email']}: {detail}\nNo DB change made.")
            return

        conn = get_connection()
        try:
            conn.execute(
                """
                UPDATE email_accounts
                SET smtp_password = ?, status = 'active', health_status = 'healthy',
                    last_error_message = NULL, health_reset_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (new_pass, acc["id"]),
            )
            conn.commit()
        finally:
            conn.close()
        account_pool.invalidate_cache()
        await self.send_message(chat_id, f"✅ #{acc['id']} {acc['email']} verified & restored to active sending/warmup!")

    async def _stage_new_campaign(self, chat_id: str, raw_spec: str) -> None:
        """Plans a GTM campaign using planner.generate_gtm_strategy and requests Telegram approval."""
        from core.planner import generate_gtm_strategy
        from core.campaign_profile import resolve_campaign_profile

        parts = [p.strip() for p in re.split(r"\s*\|\s*", raw_spec) if p.strip()]
        icp = parts[0] if parts else raw_spec.strip()
        location = parts[1] if len(parts) >= 2 else "United States"
        inferred_prof = resolve_campaign_profile(icp=icp, location=location, name=icp)
        inferred_mode = inferred_prof["mode"]
        if len(parts) >= 3:
            offer = parts[2]
        elif inferred_mode == "missed_call_restoration":
            offer = "24/7 Missed-Call Capture & Automated Dispatch"
        elif inferred_mode == "job_search":
            offer = f"Full-stack / AI engineering role inquiry with {icp}"
        else:
            offer = f"Custom automated workflow & growth solution for {icp}"
        if not icp:
            await self.send_message(chat_id, "Usage: /new_campaign <Target ICP | Location | Offer>")
            return

        await self.send_message(chat_id, f"🧠 Planning campaign for '{icp}' in {location}...")
        strategy = await generate_gtm_strategy(offer=offer, icp=icp, location=location)
        if not strategy.get("campaign_mode"):
            strategy["campaign_mode"] = resolve_campaign_profile(icp=icp, offer=offer, location=location, name=icp)["mode"]
        cat = strategy.get("target_category") or icp[:40]
        queries = ", ".join((strategy.get("search_queries") or [])[:3])
        summary = (
            f"Launch New Campaign: {cat}\n"
            f"• ICP: {icp}\n"
            f"• Location: {location}\n"
            f"• Offer: {offer}\n"
            + (f"• Queries: {queries}" if queries else "")
        )
        await self._stage_approval(
            chat_id,
            "create_campaign",
            summary,
            {
                "name": cat,
                "icp": icp,
                "location": location,
                "offer": offer,
                "strategy_json": json.dumps(strategy),
            },
            approve_label="✅ Approve & Launch",
        )

    async def _stage_email_reply(self, chat_id: str, raw_spec: str) -> None:
        """Resolves a prospect by email or company name and requests Telegram approval before sending."""
        if "|" not in raw_spec:
            await self.send_message(chat_id, "Usage: /reply <email_or_company> | <your message>")
            return
        target, msg_body = [x.strip() for x in raw_spec.split("|", 1)]
        if not target or not msg_body:
            await self.send_message(chat_id, "Provide both target email/company and reply text.")
            return

        conn = get_connection()
        try:
            if "@" in target:
                lead = conn.execute("SELECT id, company_name, email FROM leads WHERE LOWER(email) = LOWER(?) LIMIT 1", (target,)).fetchone()
            else:
                lead = conn.execute(
                    "SELECT id, company_name, email FROM leads WHERE LOWER(company_name) LIKE LOWER(?) ORDER BY COALESCE(human_last_outbound_at, human_last_nudge_at, created_at) DESC, id DESC LIMIT 1",
                    (f"%{target}%",),
                ).fetchone()
            if not lead and "@" not in target:
                await self.send_message(chat_id, f"❌ No lead found matching '{target}'. Pass full email address.")
                return
            to_email = lead["email"] if lead else target
            lead_id = int(lead["id"]) if lead else None
            company = lead["company_name"] if lead else target
            last_out = (
                conn.execute(
                    "SELECT subject, account_id, message_id FROM outreach WHERE lead_id = ? AND channel = 'email' ORDER BY id DESC LIMIT 1",
                    (lead_id,),
                ).fetchone()
                if lead_id
                else None
            )
        finally:
            conn.close()

        subj = (last_out["subject"] if last_out and last_out["subject"] else f"Re: {company}")
        if not subj.lower().startswith("re:"):
            subj = f"Re: {subj}"
        acc_id = int(last_out["account_id"]) if last_out and last_out["account_id"] else None
        in_reply_to = last_out["message_id"] if last_out else None

        summary = f"Send Email Reply to {company} <{to_email}>\nSubject: {subj}\n\n{msg_body}"
        await self._stage_approval(
            chat_id,
            "send_reply_email",
            summary,
            {
                "lead_id": lead_id,
                "to_email": to_email,
                "subject": subj,
                "body": msg_body,
                "preferred_account_id": acc_id,
                "in_reply_to": in_reply_to,
            },
            approve_label="✅ Send Email",
        )

    async def handle_callback_query(self, cb: Dict[str, Any]) -> None:
        """Handles inline Telegram button clicks cleanly and executes approved actions."""
        cb_id = str(cb.get("id") or "")
        data = str(cb.get("data") or "").strip()
        msg = cb.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id") or "")
        user_id = (cb.get("from") or {}).get("id")

        if not self.is_authorized(chat_id, user_id):
            await self.answer_callback(cb_id, "Unauthorized")
            return

        if data == "dot:status":
            await self.answer_callback(cb_id, "Status loaded")
            await self.send_message(chat_id, self.build_status_text(), reply_markup=self.main_menu_keyboard())
            return
        if data == "dot:accounts":
            await self.answer_callback(cb_id, "Accounts loaded")
            await self.send_message(chat_id, self.build_accounts_text())
            return
        if data == "dot:replies":
            await self.answer_callback(cb_id, "Replies loaded")
            await self.send_message(chat_id, self.build_replies_text())
            return
        if data == "dot:goals":
            await self.answer_callback(cb_id, "Goals loaded")
            await self.send_message(chat_id, self.build_goals_and_memory_text())
            return
        if data == "dot:find25":
            await self.answer_callback(cb_id, "Finding 25 leads in background...")
            await self._queue_find_leads_from_text(chat_id, target_count=25, hint="active campaign")
            return
        if data == "dot:wave":
            await self.answer_callback(cb_id, "Starting outreach wave...")
            await self.send_message(chat_id, "🚀 Outreach wave started in background — I'll report back as soon as it finishes.")
            self._track_task(self._run_wave_task(chat_id, "telegram_dot"))
            return
        if data == "dot:start_work":
            await self.answer_callback(cb_id, "Starting daily work across all accounts!")
            await self._start_work_now(chat_id, "telegram_start_work")
            return
        if data == "dot:catchup":
            await self.answer_callback(cb_id, "Catch-up started")
            await self._start_catchup_wave(chat_id, "telegram_dot_catchup")
            return
        if data == "dot:poll_inbox":
            await self.answer_callback(cb_id, "Polling inboxes...")
            await self.send_message(chat_id, "📬 Polling connected Gmail inboxes now...")
            self._track_task(self._run_poll_inbox_task(chat_id))
            return
        if data in ("checkpoint:yes", "checkpoint:no"):
            from core.auto_scheduler import auto_scheduler
            ans = "yes" if data == "checkpoint:yes" else "no"
            await self.answer_callback(cb_id, "Continuing operations..." if ans == "yes" else "Shutting down...")
            await auto_scheduler.resolve_60d_client_checkpoint(ans, chat_id=chat_id)
            return

        if data == "dot:toggle_pause":
            await self.answer_callback(cb_id, "Confirm action")
            target_pause = not get_kill_switch_status()
            action_txt = "PAUSE all outbound email sending" if target_pause else "RESUME autonomous outbound email sending"
            await self._stage_approval(
                chat_id,
                "toggle_kill_switch",
                action_txt,
                {"pause": target_pause},
                approve_label="✅ Confirm",
            )
            return

        if data.startswith("approve:") or data.startswith("reject:"):
            verb, app_id = data.split(":", 1)
            rec = get_dot_approval(app_id)
            if not rec or rec.get("status") != "pending":
                await self.answer_callback(cb_id, "Already resolved")
                return
            if verb == "reject":
                resolve_dot_approval(app_id, "rejected")
                await self.answer_callback(cb_id, "Cancelled")
                await self.send_message(chat_id, f"🚫 Cancelled: {rec['summary'][:120]}")
                return

            resolve_dot_approval(app_id, "approved")
            await self.answer_callback(cb_id, "Approved! Running...")
            await self._execute_approved_action(chat_id, rec)

    async def _execute_approved_action(self, chat_id: str, rec: Dict[str, Any]) -> None:
        """Executes an explicitly human-approved action stored in dot_approvals."""
        act = rec.get("action_type")
        payload = rec.get("payload") or {}

        if act == "toggle_kill_switch":
            pause = bool(payload.get("pause"))
            set_kill_switch(pause)
            if not pause:
                from core.auto_scheduler import auto_scheduler
                auto_scheduler.request_early_cycle("telegram_resumed")
            await self.send_message(
                chat_id,
                "🛑 Kill Switch ACTIVATED — all sending paused." if pause else "🟢 Outreach RESUMED — agent active.",
                reply_markup=self.main_menu_keyboard(),
            )
            return

        if act == "create_campaign":
            strat_val = payload.get("strategy_json") or {}
            if isinstance(strat_val, str):
                try:
                    strat_val = json.loads(strat_val)
                except Exception:
                    strat_val = {}
            cid = save_campaign(
                offer=payload.get("offer") or "",
                icp=payload.get("icp") or "",
                location=payload.get("location") or "United States",
                name=payload.get("name") or "Custom Campaign",
                strategy=strat_val if isinstance(strat_val, dict) else {},
            )
            gid = create_agent_goal(chat_id, f"Seed 25 leads for Campaign #{cid}: {payload.get('name')}", "find_leads", {"campaign_id": cid, "count": 25}, status="running")
            await self.send_message(chat_id, f"✅ Campaign #{cid} created & active! Finding initial 25 leads (Goal #{gid})...")
            self._track_task(self._run_find_leads_goal(gid, chat_id, 25, cid))
            return

        if act == "send_reply_email":
            from core.safe_mailer import safe_mailer
            res = await safe_mailer.send_plain_email(
                to_email=payload["to_email"],
                subject=payload["subject"],
                body=payload["body"],
                in_reply_to=payload.get("in_reply_to"),
                preferred_account_id=payload.get("preferred_account_id"),
                is_reply=True,
                allow_human_handoff=True,
            )
            if res.get("success"):
                if payload.get("lead_id"):
                    save_outreach(
                        payload["lead_id"],
                        "email",
                        payload["subject"],
                        payload["body"],
                        step=98,
                        angle_tag="telegram_dot_reply",
                        status="sent",
                        account_id=res.get("account_id"),
                        message_id=res.get("message_id"),
                        allow_replied=True,
                        sent_at_now=True,
                    )
                    conn_r = get_connection()
                    try:
                        conn_r.execute("UPDATE leads SET human_handoff = 1, human_last_outbound_at = CURRENT_TIMESTAMP WHERE id = ?", (payload["lead_id"],))
                        conn_r.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (payload["lead_id"],))
                        conn_r.commit()
                    finally:
                        conn_r.close()
                await self.send_message(chat_id, f"✅ Reply sent to {payload['to_email']}!")
            else:
                await self.send_message(chat_id, f"❌ Send failed: {res.get('error', 'unknown error')}")
            return

        await self.send_message(chat_id, f"⚠️ Unknown approved action: {act}")

    async def _run_wave_task(self, chat_id: str, trigger_source: str = "telegram_dot") -> None:
        """Executes an outreach cycle without blocking Telegram's polling loop."""
        try:
            from core.auto_scheduler import auto_scheduler
            res = await auto_scheduler.trigger_cycle_now(trigger_source=trigger_source)
            await self.send_message(chat_id, f"🚀 Wave Result:\n{json.dumps(res, indent=2)}", reply_markup=self.main_menu_keyboard())
        except Exception as exc:
            await self.send_message(chat_id, f"❌ Wave failed: {exc}")

    async def _run_warmup_task(self, chat_id: str) -> None:
        """Runs peer warmup without blocking Telegram's polling loop."""
        try:
            from core.peer_warmup_engine import peer_warmup_engine
            res = await peer_warmup_engine.execute_p2p_warmup_round()
            await self.send_message(chat_id, f"🔥 Warmup Round:\n{json.dumps(res, indent=2)}", reply_markup=self.main_menu_keyboard())
        except Exception as exc:
            await self.send_message(chat_id, f"❌ Warmup round failed: {exc}")

    async def _run_poll_inbox_task(self, chat_id: str) -> None:
        """Polls Gmail inboxes without blocking Telegram's polling loop."""
        try:
            from core.imap_poller import imap_poller
            res = await imap_poller.poll_all_accounts()
            await self.send_message(chat_id, f"📬 Inbox Poll Done:\n{json.dumps(res, indent=2)}", reply_markup=self.main_menu_keyboard())
        except Exception as exc:
            await self.send_message(chat_id, f"❌ Inbox poll failed: {exc}")

    async def _queue_find_leads_from_text(self, chat_id: str, target_count: int, hint: str = "") -> None:
        """Queues a lead-finding goal against the matching active campaign cleanly."""
        from core.auto_scheduler import auto_scheduler

        count = max(5, min(100, int(target_count or 25)))
        camp_ids = auto_scheduler._get_active_campaign_ids()
        campaign_id = camp_ids[0] if camp_ids else 7
        hint_low = (hint or "").lower().strip()
        explicit_m = re.search(r"#(\d+)", hint_low)
        if explicit_m:
            req_cid = int(explicit_m.group(1))
            conn_ex = get_connection()
            try:
                if conn_ex.execute("SELECT 1 FROM campaigns WHERE id = ?", (req_cid,)).fetchone():
                    campaign_id = req_cid
            finally:
                conn_ex.close()
        elif hint_low and len(camp_ids) > 1:
            conn_c = get_connection()
            try:
                for cid_cand in camp_ids:
                    row_c = conn_c.execute("SELECT id, name, icp_description, target_location FROM campaigns WHERE id = ?", (cid_cand,)).fetchone()
                    if row_c:
                        blob = f"{row_c['name'] or ''} {row_c['icp_description'] or ''} {row_c['target_location'] or ''}".lower()
                        if any(tok in blob for tok in re.findall(r"[a-z]{3,}", hint_low)):
                            campaign_id = int(row_c["id"])
                            break
            finally:
                conn_c.close()
        gid = create_agent_goal(
            chat_id,
            f"Find {count} verified leads ({hint or f'Campaign #{campaign_id}'})",
            goal_type="find_leads",
            params={"campaign_id": campaign_id, "count": count, "hint": hint},
            status="running",
        )
        await self.send_message(
            chat_id,
            f"🔎 Goal #{gid} started: Hunting & verifying {count} new leads for Campaign #{campaign_id}...\n"
            "I'll text you as soon as it finishes.",
        )
        self._track_task(self._run_find_leads_goal(gid, chat_id, count, campaign_id, hint=hint))

    async def _queue_conversion_goal_from_text(self, chat_id: str, raw_text: str, target_count: int) -> None:
        """Persists an autonomous conversion goal (e.g. '50 free trials for my software') with money/meeting-only handoff."""
        from core.auto_scheduler import auto_scheduler
        from core.campaign_profile import parse_strategy_dict, get_campaign_conversion_progress

        camp_ids = auto_scheduler._get_active_campaign_ids()
        campaign_id = camp_ids[0] if camp_ids else 7
        trial_url_m = re.search(r"(https?://\S+)", raw_text or "")
        trial_url = trial_url_m.group(1).rstrip(".,)") if trial_url_m else ""

        conn = get_connection()
        try:
            row = conn.execute("SELECT strategy_json, name FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
            strat = parse_strategy_dict(row["strategy_json"] if row else "{}")
            strat["conversion_goal"] = "free_trial"
            strat["target_conversions"] = int(target_count)
            strat["handoff_policy"] = "money_or_meeting_only"
            if trial_url:
                strat["trial_url"] = trial_url
            conn.execute("UPDATE campaigns SET strategy_json = ? WHERE id = ?", (json.dumps(strat), campaign_id))
            conn.commit()
        finally:
            conn.close()

        gid = create_agent_goal(
            chat_id,
            f"Close {target_count} free trials autonomously (Campaign #{campaign_id})",
            goal_type="conversion_goal",
            params={"campaign_id": campaign_id, "conversion_goal": "free_trial", "target_conversions": target_count, "handoff_policy": "money_or_meeting_only"},
            status="running",
        )
        prog = get_campaign_conversion_progress(campaign_id)
        await self.send_message(
            chat_id,
            f"🎯 Autonomous Goal #{gid} Locked: {target_count} Free Trials (Campaign #{campaign_id})\n"
            f"• Progress: {prog['converted']} / {target_count}\n"
            f"• Mode: AI handles 100% of cold outreach, follow-ups, multi-turn Q&A & objections over email to convert them into free trials (zero uninvited calls).\n"
            f"• Human Handoff: Triggers ONLY when money/payment/purchase is discussed or a prospect explicitly requests a call.\n"
            + (f"• Trial link saved: {trial_url}\n" if trial_url else "• Tip: Include your signup URL anytime (`/new_campaign <ICP> | <location> | <offer>`) if you want a custom SaaS trial link.\n"),
            reply_markup=self.main_menu_keyboard(),
        )

    async def _route_natural_language(self, chat_id: str, text: str) -> None:
        """Routes plain-English messages to Dot tools using fast patterns + LLM planner fallback."""
        low = text.lower().strip()

        from core.auto_scheduler import auto_scheduler
        cp_state = auto_scheduler.get_client_checkpoint_state()
        if cp_state.get("status") == "awaiting_decision":
            clean_ans = re.sub(r"[.!?\s]+$", "", low)
            if clean_ans in ("yes", "y", "yeah", "yep", "got client", "got a client", "yes got client", "yes keep running", "continue"):
                await auto_scheduler.resolve_60d_client_checkpoint("yes", chat_id=chat_id)
                return
            if clean_ans in ("no", "n", "nope", "nah", "no client", "shut down", "shutdown", "stop", "no shut down"):
                await auto_scheduler.resolve_60d_client_checkpoint("no", chat_id=chat_id)
                return

        if any(k in low for k in ("help", "menu", "commands", "what can you do")):
            await self.send_message(chat_id, self.build_help_text(), reply_markup=self.main_menu_keyboard())
            return
        if re.search(r"\b(status|update|progress|report|how is today|how are we doing)\b", low):
            await self.send_message(chat_id, self.build_status_text(), reply_markup=self.main_menu_keyboard())
            return
        if re.search(r"\b(accounts|inboxes|warmup status|gmail|app password)\b", low):
            await self.send_message(chat_id, self.build_accounts_text())
            return
        m_nl_reply = re.match(r"^(?:reply\s+to|respond\s+to)\s+(.+?)\s*(?:\||:)\s*(.+)$", text.strip(), re.IGNORECASE | re.DOTALL)
        if m_nl_reply:
            await self._stage_email_reply(chat_id, f"{m_nl_reply.group(1).strip()} | {m_nl_reply.group(2).strip()}")
            return
        if re.search(r"\b(repl(?:y|ies)|liam|hot deals|who replied|responses)\b", low) and "reply to " not in low:
            await self.send_message(chat_id, self.build_replies_text())
            return
        if re.search(r"\b(goals|tasks|memory|what do you remember)\b", low):
            await self.send_message(chat_id, self.build_goals_and_memory_text())
            return
        if "apollo" in low:
            await self.send_message(chat_id, self.build_apollo_status_text())
            return
        m_plat = re.search(r"\b(?:find|get|search|hunt)\b.*\b(?:on|from)\s+(linkedin|x|twitter)\b(?:\s+for)?\s*(.*)", low)
        if m_plat:
            plat = "linkedin" if m_plat.group(1) == "linkedin" else "x"
            spec = (m_plat.group(2) or "").strip()
            self._track_task(self._run_social_platform_hunt(chat_id, plat, spec))
            await self.send_message(chat_id, f"🔎 Hunting active <90d leads on {plat.title()}...")
            return
        if low.startswith(("remember ", "note ", "always ", "never ")):
            key = f"rule_{uuid.uuid4().hex[:6]}"
            set_dot_memory(key, text)
            await self.send_message(chat_id, f"🧠 Saved to Dot memory ({key}):\n{text}")
            return

        # Natural lead finding OR conversion goals (e.g., "find 30 leads" / "50 free trials for my software")
        m_find = re.search(r"\b(?:find|get|scrape|hunt)\s+(?:me\s+)?(\d{1,3})?\s*(?:more\s+|new\s+)?leads?\b(.*)", low)
        if m_find:
            cnt = int(m_find.group(1) or 25)
            hint = (m_find.group(2) or "").strip()
            await self._queue_find_leads_from_text(chat_id, target_count=cnt, hint=hint)
            return

        m_goal = re.search(
            r"\b(\d{1,4})\s+(?:free\s+trials?|trials?|sign\s*ups?|signups?|customers?|clients?)\b",
            low,
        )
        if m_goal:
            target_n = max(1, int(m_goal.group(1)))
            await self._queue_conversion_goal_from_text(chat_id, text, target_count=target_n)
            return

        if re.search(r"\b(catch\s*up|started late|finish today|30 leads|30 per account)\b", low):
            await self._start_catchup_wave(chat_id, "telegram_dot_catchup_nl")
            return
        if re.search(r"\b(run wave|send wave|send emails now|trigger wave|start sending)\b", low):
            if _LOCAL_CAPTURE_SINK.get() is not None:
                from core.auto_scheduler import auto_scheduler
                res = await auto_scheduler.trigger_cycle_now(trigger_source="telegram_dot_nl")
                await self.send_message(chat_id, f"🚀 Wave Triggered:\n{json.dumps(res, indent=2)}")
            else:
                await self.send_message(chat_id, "🚀 Outreach wave started in background — I'll update you once it finishes.")
                self._track_task(self._run_wave_task(chat_id, "telegram_dot_nl"))
            return

        # Fallback: LLM assistant grounded strictly in live DB telemetry + Dot memory
        try:
            from core.llm_client import llm
            status_snap = self.build_status_text()
            memories = get_dot_memories(limit=8)
            mem_txt = "\n".join(f"- {m['key']}: {m['value']}" for m in memories) or "None"
            prompt = (
                f"USER TELEGRAM MESSAGE:\n{text}\n\n"
                f"LIVE SYSTEM TELEMETRY:\n{status_snap}\n\n"
                f"PERSISTENT MEMORY RULES:\n{mem_txt}\n\n"
                "Answer concisely (under 900 chars) as their Personal OutboundOS Dot. "
                "State ONLY facts present in telemetry/memory above. If they want an action triggered, name the exact slash command (/find, /wave, /accounts, /new_campaign, /pause)."
            )
            reply = await asyncio.wait_for(
                llm.generate_text(prompt, "You are Personal Dot, a concise autonomous operator running inside Telegram."),
                timeout=12.0,
            )
            if reply and reply.strip():
                await self.send_message(chat_id, reply.strip()[:3500], reply_markup=self.main_menu_keyboard())
                return
        except Exception:
            pass

        await self.send_message(
            chat_id,
            "Got it — pick a command below or use `/find 25`, `/status`, `/accounts`, `/wave`, or `/new_campaign <niche | city | offer>`.",
            reply_markup=self.main_menu_keyboard(),
        )

    async def handle_message(self, msg: Dict[str, Any]) -> None:
        """Routes incoming authorized Telegram messages (slash commands or plain English)."""
        chat_id = str((msg.get("chat") or {}).get("id") or "")
        user_id = (msg.get("from") or {}).get("id")
        message_id = msg.get("message_id")
        text = (msg.get("text") or "").strip()

        if not chat_id or not text or not self.is_authorized(chat_id, user_id):
            return

        if "@" in text.split()[0] and text.startswith("/"):
            cmd_head, *rest = text.split(None, 1)
            text = f"{cmd_head.split('@', 1)[0]} {rest[0]}" if rest else cmd_head.split("@", 1)[0]

        low = text.lower()
        if low in ("/start", "/help", "/menu"):
            await self.send_message(chat_id, self.build_help_text(), reply_markup=self.main_menu_keyboard())
        elif low == "/scrape" or low.startswith("/scrape "):
            spec = text[len("/scrape"):].strip()
            await self._execute_blood_scrape(chat_id, spec)
        elif low.startswith("/inspect "):
            url_arg = text[len("/inspect "):].strip().split()[0]
            await self._execute_blood_inspect(chat_id, url_arg)
        elif low == "/status":
            await self.send_message(chat_id, self.build_status_text(), reply_markup=self.main_menu_keyboard())
        elif low == "/accounts":
            await self.send_message(chat_id, self.build_accounts_text())
        elif low == "/test_accounts":
            await self.send_message(chat_id, "🔍 Testing non-active Gmail SMTP logins live...")
            await self._execute_test_accounts_smtp(chat_id)
        elif low.startswith("/setpass "):
            await self._handle_set_password(chat_id, text[len("/setpass "):], message_id=message_id)
        elif low in ("/find", "/find_leads") or low.startswith(("/find ", "/find_leads ")):
            arg = re.sub(r"^/find(?:_leads)?\b", "", text, flags=re.IGNORECASE).strip()
            m_num = re.search(r"(\d{1,3})", arg)
            cnt = int(m_num.group(1)) if m_num else 25
            hint = re.sub(r"^\d{1,3}\s*", "", arg).strip()
            await self._queue_find_leads_from_text(chat_id, target_count=cnt, hint=hint)
        elif low in ("/startwork", "/start_work", "start work", "start working", "start today work", "start todays work"):
            await self._start_work_now(chat_id, "telegram_start_work")
        elif low == "/wave":
            if _LOCAL_CAPTURE_SINK.get() is not None:
                from core.auto_scheduler import auto_scheduler
                res = await auto_scheduler.trigger_cycle_now(trigger_source="telegram_dot")
                await self.send_message(chat_id, f"🚀 Wave Result:\n{json.dumps(res, indent=2)}")
            else:
                await self.send_message(chat_id, "🚀 Outreach wave started in background — I'll send results when done.")
                self._track_task(self._run_wave_task(chat_id, "telegram_dot"))
        elif low == "/catchup":
            await self._start_catchup_wave(chat_id, "telegram_dot_catchup")
        elif low == "/warmup":
            if _LOCAL_CAPTURE_SINK.get() is not None:
                from core.peer_warmup_engine import peer_warmup_engine
                res = await peer_warmup_engine.execute_p2p_warmup_round()
                await self.send_message(chat_id, f"🔥 Warmup Round:\n{json.dumps(res, indent=2)}")
            else:
                await self.send_message(chat_id, "🔥 Warmup round started in background — I'll report back when done.")
                self._track_task(self._run_warmup_task(chat_id))
        elif low == "/replies":
            await self.send_message(chat_id, self.build_replies_text())
        elif low in ("/poll", "/poll_inbox"):
            if _LOCAL_CAPTURE_SINK.get() is not None:
                from core.imap_poller import imap_poller
                res = await imap_poller.poll_all_accounts()
                await self.send_message(chat_id, f"📬 Inbox Poll Done:\n{json.dumps(res, indent=2)}")
            else:
                await self.send_message(chat_id, "📬 Polling Gmail inboxes in background...")
                self._track_task(self._run_poll_inbox_task(chat_id))
        elif low in ("/goals", "/memory"):
            await self.send_message(chat_id, self.build_goals_and_memory_text())
        elif low == "/social":
            await self.send_message(chat_id, self.build_social_status_text())
        elif low in ("/socialwave", "/social_wave"):
            from core.social_sequence_manager import social_sequence_manager
            res = await social_sequence_manager.run_social_wave(limit_per_wave=10, enforce_daytime=False)
            await self.send_message(chat_id, f"📱 Social Wave Complete:\n{json.dumps(res, indent=2)}")
        elif low.startswith("/socialhunt"):
            spec = text[len("/socialhunt"):].strip()
            parts = [p.strip() for p in spec.split("|", 1)]
            kw = parts[0] if parts and parts[0] else "SaaS founder checkout"
            loc = parts[1] if len(parts) > 1 else "United States"
            from scrapers.social_mass_hunter import hunt_social_mass_leads
            res = await hunt_social_mass_leads(keyword=kw, location=loc, limit=20)
            await self.send_message(chat_id, f"🎯 Social Mass Hunt ('{kw}'):\n{json.dumps(res, indent=2)}")
        elif low == "/workers":
            from core.worker_cluster import worker_cluster
            st = worker_cluster.get_cluster_status()
            await self.send_message(chat_id, f"🧩 Worker Cluster:\n• Online Nodes: {st.get('online_workers', 0)}\n• Leased Pending: {st.get('leased_pending', 0)}")
        elif low == "/apollo":
            await self.send_message(chat_id, self.build_apollo_status_text())
        elif low.startswith("/setapollo "):
            await self._handle_set_apollo_key(chat_id, text[len("/setapollo "):], message_id=message_id)
        elif low.startswith("/setplatform "):
            await self._handle_set_platform(chat_id, text[len("/setplatform "):], message_id=message_id)
        elif low.startswith("/linkedin"):
            spec = text[len("/linkedin"):].strip()
            await self.send_message(chat_id, "🔎 Hunting LinkedIn (<90d active profiles)...")
            self._track_task(self._run_social_platform_hunt(chat_id, "linkedin", spec))
        elif low == "/lookalike" or low.startswith("/lookalike "):
            raw_arg = text[len("/lookalike"):].strip()
            from core.auto_scheduler import auto_scheduler
            cid = (auto_scheduler._get_active_campaign_ids() or [7])[0]
            if raw_arg:
                from core.lookalike_engine import lookalike_engine
                parts = [p.strip() for p in raw_arg.split("|", 1)]
                head = parts[0]
                notes = parts[1] if len(parts) > 1 else ""
                is_url = head.lower().startswith(("http://", "https://")) or ("." in head and " " not in head)
                entry = lookalike_engine.add_best_client_seed(
                    cid,
                    company_name=head,
                    website=(head if head.startswith("http") else (f"https://{head}" if is_url else "")),
                    notes=notes,
                )
                await self.send_message(
                    chat_id,
                    f"🧬 Saved Best-Client Lookalike Seed: {entry['company_name']}\n{self.build_lookalike_text(cid)}",
                )
            else:
                await self.send_message(chat_id, self.build_lookalike_text(cid))
        elif low in ("/multichannel", "/dm", "/dms"):
            await self.send_message(chat_id, self.build_multichannel_text(limit=5))
        elif low == "/x" or low.startswith("/x "):
            spec = text[len("/x"):].strip()
            await self.send_message(chat_id, "🔎 Hunting active X / Live <90d builders & catalysts...")
            self._track_task(self._run_social_platform_hunt(chat_id, "x", spec))
        elif low.startswith("/remember "):
            rule = text[len("/remember "):].strip()
            if rule:
                key = f"rule_{uuid.uuid4().hex[:6]}"
                set_dot_memory(key, rule)
                await self.send_message(chat_id, f"🧠 Saved ({key}): {rule}")
        elif low == "/pause":
            await self._stage_approval(chat_id, "toggle_kill_switch", "PAUSE all outbound email sending", {"pause": True}, "✅ Pause Sending")
        elif low == "/resume":
            await self._stage_approval(chat_id, "toggle_kill_switch", "RESUME outbound email sending", {"pause": False}, "✅ Resume Sending")
        elif low.startswith("/new_campaign"):
            await self._stage_new_campaign(chat_id, text[len("/new_campaign"):].strip())
        elif low.startswith("/reply "):
            await self._stage_email_reply(chat_id, text[len("/reply "):].strip())
        else:
            await self._route_natural_language(chat_id, text)

    async def process_update(self, update: Dict[str, Any]) -> None:
        """Processes a single Telegram Update dict safely."""
        if not isinstance(update, dict):
            return
        if "callback_query" in update:
            await self.handle_callback_query(update["callback_query"])
        elif "message" in update:
            await self.handle_message(update["message"])

    async def run_polling_loop(self) -> None:
        """Continuously polls Telegram getUpdates while daemon is running."""
        if not self.token:
            print("[TelegramDot] Disabled (missing TELEGRAM_BOT_TOKEN).")
            return
        self._running = True
        if not self._webhook_cleared:
            try:
                await self._api_call("deleteWebhook", {"drop_pending_updates": False}, timeout=10.0)
                me = await self._api_call("getMe", {}, timeout=10.0)
                self._bot_username = ((me.get("result") or {}).get("username") or "").strip()
                await self.register_bot_commands()
                self._webhook_cleared = True
                print(f"[TelegramDot] 🤖 Personal Dot listening on Telegram (@{self._bot_username or 'bot'}).")
            except Exception as exc:
                print(f"[TelegramDot] Startup notice: {exc}")

        offset_str = get_system_state("telegram_last_update_id", "0") or "0"
        offset = int(offset_str) if offset_str.isdigit() else 0
        backoff = 5

        while self._running:
            try:
                res = await self._api_call(
                    "getUpdates",
                    {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]},
                    timeout=35.0,
                )
                if res.get("ok"):
                    backoff = 5
                    updates = res.get("result") or []
                    for upd in updates:
                        uid = int(upd.get("update_id") or 0)
                        if uid >= offset:
                            offset = uid + 1
                            set_system_state("telegram_last_update_id", str(offset))
                        try:
                            await self.process_update(upd)
                        except Exception as item_exc:
                            print(f"[TelegramDot] Update error #{uid}: {item_exc}")
                else:
                    code = res.get("error_code")
                    if code == 409:
                        # Another poller briefly held getUpdates during restart
                        await asyncio.sleep(10)
                    else:
                        await asyncio.sleep(backoff)
                        backoff = min(30, backoff + 5)
            except asyncio.CancelledError:
                self._running = False
                break
            except Exception as exc:
                print(f"[TelegramDot] Poll retry ({backoff}s): {exc!r}")
                await asyncio.sleep(backoff)
                backoff = min(30, backoff + 5)

    async def _start_work_now(self, chat_id: str, trigger_source: str = "telegram_start_work") -> None:
        """Unlocks immediate full-day burst and dispatches parallel waves across ALL active accounts until 30+/day completes (~150-180m max)."""
        from zoneinfo import ZoneInfo
        from core.auto_scheduler import auto_scheduler
        from core.account_pool import account_pool

        cp = auto_scheduler.get_client_checkpoint_state()
        if cp.get("status") == "shutdown_no":
            await self.send_message(chat_id, "🛑 Operations were shut down by the 60-day checkpoint. Reply Yes to /resume first if you want to restart.")
            return

        was_paused = get_kill_switch_status()
        if was_paused:
            set_kill_switch(False)

        today_pt = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        set_system_state("daily_immediate_burst_pt", today_pt)
        auto_scheduler._held_retry_until = None
        if not auto_scheduler._is_active and _LOCAL_CAPTURE_SINK.get() is None:
            auto_scheduler.start()

        account_pool.check_and_resume_cooldown_accounts()
        account_pool.invalidate_cache()
        st = auto_scheduler.get_status()
        pool = account_pool.get_pool_summary(use_cache=False)
        active_accs = int(st.get("active_accounts") or 0)
        rem_cap = int(st.get("remaining_daily_capacity") or 0)
        total_cap = int(st.get("daily_quota_total") or 0)
        sent_today = int(st.get("sent_today") or 0)
        auth_req = [a for a in (pool.get("accounts") or []) if a.get("status") == "auth_required"]
        pause_note = "🟢 Kill Switch cleared automatically.\n" if was_paused else ""
        auth_note = f"\n⚠️ {len(auth_req)} inbox(es) need App Passwords (/accounts to inspect)." if auth_req else ""

        if active_accs == 0:
            await self.send_message(
                chat_id,
                f"{pause_note}⚠️ No active inboxes are ready right now (all are warming up or need auth). Tap /accounts to check details.",
                reply_markup=self.main_menu_keyboard(),
            )
            return

        if rem_cap <= 0:
            await self.send_message(
                chat_id,
                f"✅ All active accounts already finished today's quota ({sent_today}/{total_cap})!\n"
                f"• Next reset: 12:05 AM US Pacific (1:35 PM IST standard / 12:35 PM IST DST)\n"
                f"• Inbox reply polling stays active automatically.",
                reply_markup=self.main_menu_keyboard(),
            )
            return

        msg = (
            f"▶ Start Work Activated!\n"
            f"{pause_note}"
            f"• Progress today: {sent_today}/{total_cap} ({rem_cap} remaining across {active_accs} active account(s))\n"
            f"• Buffer ready: {st.get('ready_leads_buffer', 0)} drafted leads\n"
            f"• Pacing: Parallel across all {active_accs} inbox(es) (10 min apart, max 30/inbox, Weekdays 5 AM-Noon local){auth_note}"
        )
        await self.send_message(chat_id, msg, reply_markup=self.main_menu_keyboard())
        if _LOCAL_CAPTURE_SINK.get() is None:
            self._track_task(self._run_wave_task(chat_id, trigger_source))
        else:
            self._track_task(auto_scheduler.trigger_cycle_now(trigger_source=trigger_source))

    async def _start_catchup_wave(self, chat_id: str, trigger_source: str = "telegram_dot_catchup") -> None:
        """Clears hold timers and launches catch-up waves so active inboxes finish 30+/day cleanly."""
        if get_kill_switch_status():
            await self.send_message(chat_id, "🛑 Kill Switch is ON — send /resume first to catch up.")
            return
        from core.auto_scheduler import auto_scheduler
        from core.account_pool import account_pool

        auto_scheduler._held_retry_until = None
        account_pool.check_and_resume_cooldown_accounts()
        account_pool.invalidate_cache()
        st = auto_scheduler.get_status()
        pool = account_pool.get_pool_summary()
        auth_req = [a for a in (pool.get("accounts") or []) if a.get("status") == "auth_required"]
        auth_note = f"\nNote: {len(auth_req)} account(s) need new App Passwords (/accounts to list)." if auth_req else ""
        msg = (
            f"⚡ Late-Start Catch-Up Activated\n"
            f"• Remaining Today: {st.get('remaining_daily_capacity', 0)} emails across {st.get('active_accounts', 0)} active inbox(es)\n"
            f"• Ready Lead Buffer: {st.get('ready_leads_buffer', 0)} drafted{auth_note}\n"
            "Dispatching accelerated waves now (~45–90s spacing until today's 30+/inbox quota completes)."
        )
        await self.send_message(chat_id, msg, reply_markup=self.main_menu_keyboard())
        if _LOCAL_CAPTURE_SINK.get() is None:
            self._track_task(self._run_wave_task(chat_id, trigger_source))
        else:
            self._track_task(auto_scheduler.trigger_cycle_now(trigger_source=trigger_source))

    async def run_local_command(self, text: str) -> List[Dict[str, Any]]:
        """Executes any Dot slash command or plain-English prompt cleanly from the /dot web console."""
        clean = (text or "").strip()
        if not clean:
            return []
        cid = self.default_reply_chat_id() or "web-dot"
        sink: List[Dict[str, Any]] = []
        tok = _LOCAL_CAPTURE_SINK.set(sink)
        try:
            await self.handle_message({
                "chat": {"id": cid},
                "from": {"id": cid},
                "text": clean,
            })
            return sink
        finally:
            _LOCAL_CAPTURE_SINK.reset(tok)

    async def run_local_callback(self, data: str) -> List[Dict[str, Any]]:
        """Executes any Dot inline action or approval button cleanly from the /dot web console."""
        clean = (data or "").strip()
        if not clean:
            return []
        cid = self.default_reply_chat_id() or "web-dot"
        sink: List[Dict[str, Any]] = []
        tok = _LOCAL_CAPTURE_SINK.set(sink)
        try:
            await self.handle_callback_query({
                "id": "web_cb",
                "from": {"id": cid},
                "data": clean,
                "message": {"chat": {"id": cid}},
            })
            return sink
        finally:
            _LOCAL_CAPTURE_SINK.reset(tok)

    def build_social_status_text(self) -> str:
        from database import get_social_pause_status, get_connection
        from core.social_pool import social_pool
        summary = social_pool.get_pool_summary()
        paused = get_social_pause_status()
        conn = get_connection()
        try:
            q_cnt = int(conn.execute("SELECT COUNT(*) FROM social_outreach WHERE status = 'queued_assisted'").fetchone()[0])
            l_cnt = int(conn.execute("SELECT COUNT(*) FROM social_leads").fetchone()[0])
        finally:
            conn.close()
        plat_lines = []
        for plat, st in sorted((summary.get("by_platform") or {}).items()):
            plat_lines.append(f"  • {plat}: {st.get('dm_sent', 0)}/{st.get('dm_cap', 0)} DMs ({st.get('accounts', 0)} acc)")
        plats_block = "\n".join(plat_lines) if plat_lines else "  • No social accounts configured yet (/social web cockpit)"
        return (
            f"📱 Social Reachout Status — {'⏸ PAUSED' if paused else '🟢 ACTIVE'}\n"
            f"• Total DM Capacity Today: {summary.get('total_dm_sent_today', 0)}/{summary.get('total_dm_capacity_today', 0)} (decoupled from Gmail 30/d)\n"
            f"• Social Leads: {l_cnt} | Assisted Queue Ready: {q_cnt}\n"
            f"• Platforms:\n{plats_block}\n"
            f"Commands: /social · /socialwave · /socialhunt <keyword> | <city> · /workers"
        )

    def stop(self) -> None:
        """Signals polling loop and supervised goal tasks to stop cleanly."""
        self._running = False
        for t in list(self._background_tasks):
            if not t.done():
                t.cancel()


telegram_dot = TelegramDotAgent()
