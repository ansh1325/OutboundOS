import asyncio
import json
import uuid
from typing import Dict, Any, List, Optional
from core.llm_client import llm
from database import save_campaign, get_system_state, set_system_state


INITIAL_GREETING = (
    "Hey! I'm your **OutboundOS Targeting Strategist**.\n\n"
    "Tell me roughly what type of businesses or people you want to reach out to, and what you're offering them. "
    "Feel free to start vague — we'll bounce ideas back and forth, challenge weak angles, and dial in the exact "
    "customer profile together before we launch."
)


def _default_plan() -> Dict[str, Any]:
    return {
        "campaign_mode": "",
        "icp": "",
        "offer": "",
        "location": "",
        "decision_maker": "",
        "proof_url": "",
        "sender_name": "Ansh",
        "account_tag": "general",
        "search_keywords": [],
        "discovery_channels": ["web_serp", "hiring_intent", "social_bio"],
        "hiring_signal": "",
        "ready_to_launch": False,
        "user_confirmed": False,
        "launched": False,
        "campaign_id": None,
    }


SYSTEM_PROMPT = """You are an elite Outbound Targeting Strategist inside OutboundOS supporting BOTH:
A) Agency / SaaS / B2B client outreach (`campaign_mode`: `"general_b2b"` or `"missed_call_restoration"`)
B) Job / Internship / Engineering role outreach (`campaign_mode`: `"job_search"`)

HOW TO BEHAVE:
1. **Challenge vague targets constructively.** Whether pitching businesses or applying to startups/teams, push for crisp specifics (company stage/stack, location or Remote, who receives the email, and the exact value or builder proof).
2. **Track ALL Pillars in `draft_plan`:**
   - `campaign_mode`: `"job_search"` (internships/jobs), `"missed_call_restoration"`, or `"general_b2b"`
   - `icp`: Specific target companies/teams (e.g. "Seed-Series B AI developer tools startups (10-60 people)")
   - `offer`: Core service value prop OR candidate summary + concrete projects built (for `job_search`)
   - `location`: City/Country or `"Remote"`
   - `decision_maker`: Specific person/role (e.g. "CTO / Engineering Manager / Founder" or "Owner / Managing Partner")
   - `proof_url`: Optional GitHub, portfolio, resume, Loom, or case-study URL (leave `""` if not provided)
   - `account_tag`: `"career"` when `campaign_mode == "job_search"` (keeps job outreach isolated from bulk agency inboxes!), else `"general"`
   - `search_keywords`: 2-4 crisp search phrases for discovering targets.
3. **Confirm before launching:**
   - Once `icp`, `offer`, `location`, and `decision_maker` are crisp, set `ready_to_launch: true`.
   - When `campaign_mode == "job_search"`, remind them in 1 sentence that they can optionally paste a dedicated personal `email:app_password` (`career` inbox) right in chat so job notes never share reputation with agency cold inboxes!
4. **Natural Language Launch Trigger (`user_confirmed`):**
   - Set `user_confirmed: true` ONLY when `ready_to_launch` is true AND the user's latest message clearly confirms launching.

Return ONLY valid JSON:
{
  "reply": "Conversational response...",
  "draft_plan": {
    "campaign_mode": "general_b2b | job_search | missed_call_restoration",
    "icp": "string",
    "offer": "string",
    "location": "string",
    "decision_maker": "string",
    "proof_url": "string",
    "account_tag": "general | career",
    "search_keywords": ["keyword 1", "keyword 2"],
    "ready_to_launch": false,
    "user_confirmed": false
  }
}"""


class TargetingChatManager:
    """Manages multi-turn conversational ICP discovery and natural-language campaign launch."""

    def __init__(self):
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._background_tasks: set = set()

    def _save_session(self, session: Dict[str, Any]) -> None:
        sid = session["session_id"]
        self._sessions[sid] = session
        try:
            set_system_state(f"chat_session:{sid}", json.dumps(session))
        except Exception:
            pass

    def create_session(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        sid = session_id or str(uuid.uuid4())
        session = {
            "session_id": sid,
            "messages": [{"role": "assistant", "content": INITIAL_GREETING}],
            "draft_plan": _default_plan(),
        }
        self._save_session(session)
        return session

    def get_or_create_session(self, session_id: Optional[str] = None) -> Dict[str, Any]:
        if session_id and session_id in self._sessions:
            return self._sessions[session_id]
        if session_id:
            try:
                raw = get_system_state(f"chat_session:{session_id}", "")
                if raw:
                    loaded = json.loads(raw)
                    if isinstance(loaded, dict) and "messages" in loaded:
                        self._sessions[session_id] = loaded
                        return loaded
            except Exception:
                pass
        return self.create_session(session_id)

    async def process_message(
        self,
        session_id: Optional[str],
        user_message: str,
        launch_background: bool = True,
    ) -> Dict[str, Any]:
        session = self.get_or_create_session(session_id)
        sid = session["session_id"]
        clean_msg = (user_message or "").strip()
        if not clean_msg:
            return {
                "session_id": sid,
                "reply": "Tell me who you're thinking of targeting or what you're selling — even a rough idea works!",
                "draft_plan": session["draft_plan"],
                "launched": session["draft_plan"].get("launched", False),
                "campaign_id": session["draft_plan"].get("campaign_id"),
            }

        session["messages"].append({"role": "user", "content": clean_msg})
        plan = session["draft_plan"]

        # 0a. Detect bulk email:password / email,password pasted directly into chat
        import re as _re
        lines = [ln.strip() for ln in clean_msg.splitlines() if ln.strip()]
        email_pw_lines = [ln for ln in lines if "@" in ln and _re.search(r"[,;\t]|:(?!//)", ln)]
        if email_pw_lines and len(email_pw_lines) >= max(1, len(lines) // 2):
            from core.domain_onboarder import bulk_import_accounts_from_text
            low = clean_msg.lower()
            warmup_days = 0 if "no warmup" in low else (14 if "14" in low else 28)
            provider = "namecheap" if "namecheap" in low else ("gmail" if "gmail" in low else "auto")
            inferred_tag = "career" if (plan.get("campaign_mode") == "job_search" or any(w in low for w in ("career", "job", "intern", "personal"))) else "general"
            imp = bulk_import_accounts_from_text(clean_msg, provider=provider, warmup_days=warmup_days, max_daily_limit=35, account_tag=inferred_tag)
            wm = imp.get("warmup_math", {})
            reply = (
                f"Connected **{imp.get('added', 0)} email account(s)** to your pool "
                f"(Warmup: **{warmup_days}-day** mode, Max graduated limit: **{imp.get('max_daily_limit', 35)}/day**).\n\n"
                f"**Pool Warmup & Capacity Math ({wm.get('account_count', 0)} total inboxes):**\n"
                f"• **P2P Warmup Capacity:** ~{wm.get('p2p_warmup_per_inbox_per_day', 0)} warmup emails/day per inbox "
                f"({wm.get('total_p2p_warmup_per_day', 0)}/day total across pool)\n"
                f"• **Graduated Cold Capacity:** {wm.get('graduated_cold_min_per_day', 0)}–{wm.get('graduated_cold_max_per_day', 0)} cold emails/day\n"
                f"• **Note:** {wm.get('note', '')}"
            )
            session["messages"].append({"role": "assistant", "content": reply})
            return {"session_id": sid, "reply": reply, "draft_plan": plan, "launched": False, "campaign_id": None}

        # 0b. Answer live warmup / pool capacity questions directly from real DB math
        low_msg = clean_msg.lower()
        if any(k in low_msg for k in ("warmup", "how many accounts", "2 accounts", "max send", "namecheap", "connect domain", "pool capacity")):
            from core.domain_onboarder import get_pool_warmup_math
            import re as _re2
            m_num = _re2.search(r"\b(\d+)\s*(?:account|inbox|domain)", low_msg)
            sample_n = int(m_num.group(1)) if m_num else None
            wm = get_pool_warmup_math(sample_n)
            reply = (
                f"Here is the exact math for **{wm['account_count']} inbox(es)**:\n\n"
                f"• **P2P Warmup Capacity:** ~**{wm['p2p_warmup_per_inbox_per_day']} warmup emails/day** per inbox "
                f"(**{wm['total_p2p_warmup_per_day']}/day** pool total) — {wm['note']}\n"
                f"• **3-Week New Domain Warmup:** {wm['schedules']['28_day_new_domain']}\n"
                f"• **Aged Domain Ramp:** {wm['schedules']['14_day_aged_domain']}\n"
                f"• **Aged & Warmed (Full):** {wm['schedules']['0_day_no_warmup']}\n"
                f"• **Hard Cap:** Max **{wm['graduated_cold_max_per_day']} cold emails/day** (strictly <= 30/inbox — add more inboxes to scale).\n\n"
                "To connect 1 to 100+ domains or standby backup inboxes right now, click **Connect Domains** in the top bar or paste `email,password` lines right here!"
            )
            session["messages"].append({"role": "assistant", "content": reply})
            return {"session_id": sid, "reply": reply, "draft_plan": plan, "launched": False, "campaign_id": None}

        if plan.get("launched"):
            reply = (
                f"Campaign **#{plan.get('campaign_id')}** is already live and actively targeting "
                f"**{plan.get('icp')}** in **{plan.get('location')}**! "
                "Start a new chat anytime if you want to spin up another campaign."
            )
            session["messages"].append({"role": "assistant", "content": reply})
            return {
                "session_id": sid,
                "reply": reply,
                "draft_plan": plan,
                "launched": True,
                "campaign_id": plan.get("campaign_id"),
            }

        history_text = "\n".join(
            f"{'User' if m['role'] == 'user' else 'Strategist'}: {m['content']}"
            for m in session["messages"][-12:]
        )

        prompt = (
            f"CURRENT DRAFT PLAN:\n{json.dumps(plan, indent=2)}\n\n"
            f"CONVERSATION HISTORY:\n{history_text}\n\n"
            "Respond as the Targeting Strategist. Challenge vague ideas, align on specifics, "
            "update draft_plan, and only set user_confirmed=true if the user clearly confirmed launching the agreed plan."
        )

        llm_resp = await llm.generate_json(prompt=prompt, system_prompt=SYSTEM_PROMPT)

        if isinstance(llm_resp, dict) and "reply" in llm_resp and isinstance(llm_resp.get("draft_plan"), dict):
            reply_text = str(llm_resp["reply"]).strip()
            new_plan = llm_resp["draft_plan"]
            for key in ("campaign_mode", "icp", "offer", "location", "decision_maker", "proof_url", "account_tag"):
                if key in new_plan and new_plan[key] is not None:
                    plan[key] = str(new_plan[key]).strip()
            if isinstance(new_plan.get("search_keywords"), list):
                plan["search_keywords"] = [str(k).strip() for k in new_plan["search_keywords"] if str(k).strip()][:5]
            plan["ready_to_launch"] = bool(new_plan.get("ready_to_launch", False)) and all(
                plan.get(k) for k in ("icp", "offer", "location", "decision_maker")
            )
            plan["user_confirmed"] = bool(new_plan.get("user_confirmed", False)) and plan["ready_to_launch"]
        else:
            # Offline / no-API-key heuristic fallback so cloned repos work out of the box
            reply_text, plan = self._heuristic_turn(clean_msg, plan)

        # Auto-infer career mode/tag if user discussed internships/jobs directly
        comb_hint = f"{plan.get('icp', '')} {plan.get('offer', '')} {plan.get('campaign_mode', '')}".lower()
        if any(k in comb_hint for k in ("intern", "job search", "software engineer", "hiring manager", "new grad")):
            plan["campaign_mode"] = plan.get("campaign_mode") or "job_search"
            if not plan.get("account_tag") or plan.get("account_tag") == "general":
                plan["account_tag"] = "career"

        campaign_id = None
        launched = False

        if plan.get("user_confirmed") and not plan.get("launched"):
            campaign_id = await self._launch_campaign_from_plan(plan, run_in_background=launch_background)
            plan["launched"] = True
            plan["campaign_id"] = campaign_id
            launched = True
            reply_text = (
                f"{reply_text}\n\n"
                f"🚀 **Targeting Launched! (Campaign #{campaign_id})**\n"
                f"• **Target:** {plan['icp']} ({plan['decision_maker']})\n"
                f"• **Location:** {plan['location']}\n"
                f"• **Offer:** {plan['offer']}\n\n"
                "The autonomous engine is now discovering verified leads, checking DNS MX records, "
                "and queuing personalized outreach in the background."
            )

        session["messages"].append({"role": "assistant", "content": reply_text})
        self._save_session(session)
        return {
            "session_id": sid,
            "reply": reply_text,
            "draft_plan": plan,
            "launched": launched,
            "campaign_id": campaign_id,
        }

    def _heuristic_turn(self, user_msg: str, plan: Dict[str, Any]) -> tuple[str, Dict[str, Any]]:
        """Smart offline conversational fallback when no LLM API key is configured."""
        low = user_msg.lower()
        confirm_words = ("yes", "confirm", "launch", "go ahead", "start targeting", "do it", "looks good", "perfect", "ship it")

        if plan.get("ready_to_launch") and any(w in low for w in confirm_words) and "no" not in low.split():
            plan["user_confirmed"] = True
            return "Awesome, we're locked in!", plan

        if not plan["icp"]:
            if any(k in low for k in ("intern", "job", "hiring", "software engineer", "career")):
                plan["campaign_mode"] = "job_search"
                plan["account_tag"] = "career"
            if len(user_msg.split()) <= 4:
                plan["icp"] = f"Independent {user_msg.strip()} businesses (5-25 employees)"
                return (
                    f"'{user_msg.strip()}' is a solid starting point, though going too broad usually tanks reply rates. "
                    f"I'd recommend narrowing to **{plan['icp']}** rather than huge enterprises.\n\n"
                    "Do you agree with that size, and **what specific problem/offer** are you pitching them (plus which **cities/countries**)?"
                ), plan
            plan["icp"] = user_msg.strip()

        if not plan["offer"]:
            plan["offer"] = (
                "Hands-on Python, backend, and AI agent engineering systems"
                if plan.get("campaign_mode") == "job_search"
                else ("Automated lead capture & follow-up system" if "offer" not in low else user_msg.strip())
            )
            if len(user_msg.split()) > 4 and not plan["location"]:
                return (
                    f"Got it — targeting **{plan['icp']}**.\n\n"
                    "To make sure we hit the right people at the right time: **what exact offer/result** are you pitching them, "
                    "and **which location** (e.g., Texas, US, UK, or Remote) should we focus on?"
                ), plan

        if not plan["location"]:
            plan["location"] = "Remote" if "remote" in low else ("United States" if "us" in low else user_msg.strip())
        if not plan["decision_maker"]:
            plan["decision_maker"] = "Founder / Engineering Manager" if plan.get("campaign_mode") == "job_search" else "Owner / Founder"
        if not plan["search_keywords"]:
            plan["search_keywords"] = [plan["icp"], f"{plan['icp']} {plan['location']}"]

        plan["ready_to_launch"] = all(plan.get(k) for k in ("icp", "offer", "location", "decision_maker"))
        reply = (
            "Here is the sharpened **Target Blueprint** we've built:\n"
            f"- **Target ICP:** {plan['icp']}\n"
            f"- **Decision Maker:** {plan['decision_maker']}\n"
            f"- **Location:** {plan['location']}\n"
            f"- **Offer:** {plan['offer']}\n\n"
            "Does this hit the mark, or would you like to tweak any part? Say **'yes, start targeting'** when you're ready to launch."
        )
        return reply, plan

    async def _launch_campaign_from_plan(self, plan: Dict[str, Any], run_in_background: bool = True) -> int:
        """Persists the agreed campaign and triggers autonomous lead discovery + outreach."""
        icp = plan.get("icp", "B2B Decision Makers")
        offer = plan.get("offer", "Growth & Automation")
        location = plan.get("location", "United States")
        keywords = plan.get("search_keywords") or [f"{icp} {location}".strip()]

        is_job = plan.get("campaign_mode") == "job_search"
        strategy = {
            "campaign_mode": plan.get("campaign_mode") or "",
            "target_category": icp,
            "decision_maker": plan.get("decision_maker", "Founder / Engineering Manager" if is_job else "Owner / Founder"),
            "search_queries": keywords,
            "discovery_channels": plan.get("discovery_channels") or (["web_serp", "hiring_intent", "social_bio"] if is_job else ["google_maps", "web_serp", "hiring_intent", "social_bio"]),
            "hiring_signal": plan.get("hiring_signal", ""),
            "proof_url": plan.get("proof_url", ""),
            "sender_name": plan.get("sender_name") or "Ansh",
            "account_tag": plan.get("account_tag") or ("career" if is_job else "general"),
            "source": "conversational_targeting_chat",
        }

        campaign_id = save_campaign(
            offer=offer,
            icp=icp,
            location=location,
            name=f"{icp[:35]} - {offer[:25]}",
            strategy=strategy,
        )

        async def _kickoff_pipeline():
            try:
                from core.lead_replenisher import lead_replenisher
                from core.auto_scheduler import auto_scheduler

                # Replenish initial lead batch for this new campaign
                await lead_replenisher.ensure_lead_buffer(
                    campaign_id=campaign_id,
                    min_buffer=15,
                    batch_size=15,
                )
                auto_scheduler.request_early_cycle("chat_campaign_confirmed")
            except Exception as e:
                print(f"[TargetingChat] Background kickoff notice for campaign #{campaign_id}: {e}")

        if run_in_background:
            t = asyncio.create_task(_kickoff_pipeline())
            self._background_tasks.add(t)
            t.add_done_callback(self._background_tasks.discard)
        else:
            await _kickoff_pipeline()

        return campaign_id


targeting_chat = TargetingChatManager()
