import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from database import get_connection, resolve_campaign_id, save_lead, save_outreach


STAGE_DEFINITIONS: List[Dict[str, Any]] = [
    {"id": "ready_queue", "label": "Qualified Queue", "probability": 5, "default_status": "discovered"},
    {"id": "in_sequence", "label": "In Sequence", "probability": 10, "default_status": "contacted"},
    {"id": "engaged", "label": "Engaged / Replied", "probability": 30, "default_status": "replied"},
    {"id": "demo_sent", "label": "Custom Demo Sent", "probability": 50, "default_status": "replied"},
    {"id": "demo_booked", "label": "Demo Booked", "probability": 60, "default_status": "meeting_booked"},
    {"id": "proposal", "label": "Closing / Proposal", "probability": 80, "default_status": "hot_deal_in_progress"},
    {"id": "won", "label": "Won", "probability": 100, "default_status": "won"},
    {"id": "lost", "label": "Lost / Parked", "probability": 0, "default_status": "not_interested"},
]

STAGE_BY_ID: Dict[str, Dict[str, Any]] = {s["id"]: s for s in STAGE_DEFINITIONS}


def _slug(text: str, lead_id: int) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:40]
    return s or f"lead-{lead_id}"


def _resolve_stage(lead_status: str, dossier_stage: str, has_custom_demo_sent: bool) -> str:
    st = (lead_status or "discovered").strip().lower()
    ds = (dossier_stage or "").strip().lower()
    if st == "won":
        return "won"
    if st in ("not_interested", "unsubscribed", "bounced", "filtered_invalid", "out_of_office"):
        return "lost"
    if st == "hot_deal_in_progress":
        return "proposal"
    if st == "meeting_booked":
        return "demo_booked"
    if st == "replied":
        if ds == "demo_sent" or has_custom_demo_sent:
            return "demo_sent"
        return "engaged"
    if st in ("contacted", "completed_no_reply"):
        return "in_sequence"
    if ds in STAGE_BY_ID:
        return ds
    return "ready_queue"


def _ensure_dossier_row(
    cursor,
    lead_id: int,
    company_name: str,
    location: str = "",
    website: str = "",
    campaign_id: Optional[int] = None,
):
    row = cursor.execute("SELECT * FROM dossiers WHERE lead_id = ? LIMIT 1", (lead_id,)).fetchone()
    if row:
        return dict(row)
    from core.campaign_profile import resolve_profile_for_lead
    prof = resolve_profile_for_lead({"id": lead_id, "campaign_id": campaign_id, "location": location})
    if prof["is_job_search"]:
        pain_pts = json.dumps(["Engineering bandwidth & high-ownership execution", f"Role alignment ({prof['icp']})"])
        openers = json.dumps([f"Share tailored repository/project walkthrough relevant to {company_name}'s product and stack."])
        budget_tier = "Candidate Opportunity"
        pricing_rec = "Career / Internship Opportunity (Personal Interview Handoff)"
        obj_handlers = json.dumps({"Timing": "Fast ramp-up and concrete project ownership."})
        default_dv = 0.0
    elif not prof["is_restoration"]:
        pain_pts = json.dumps([f"Operational workflow targeted by: {prof['offer']}", f"ICP: {prof['icp']}"])
        openers = json.dumps([f"Share concise overview tailored to {company_name} around {prof['offer']}."])
        budget_tier = "Custom B2B Scope"
        pricing_rec = f"Aligned to campaign scope ({prof['offer']})"
        obj_handlers = json.dumps({"Already Handled": "Low-friction pilot complementing existing internal processes."})
        default_dv = 0.0
    else:
        pain_pts = json.dumps(["After-hours missed emergency calls", "Slow manual address & photo intake"])
        openers = json.dumps([f"Offer a custom demo tailored specifically for {company_name} backed by a 30-day money-back guarantee."])
        budget_tier = "Growth ($596 M1 / $99 mo)"
        pricing_rec = "$497 one-time setup + $99/mo per line (30-day money-back guarantee + month-to-month)."
        obj_handlers = json.dumps({
            "Free Trial Ask": "Offer custom tailored demo first + 30-day money-back guarantee.",
            "Answering Service": "Backup strictly on unanswered/overflow calls with instant photo SMS.",
        })
        default_dv = 596.0
    cursor.execute(
        """
        INSERT INTO dossiers (
            lead_id, company_summary, key_pain_points, conversation_openers,
            budget_tier, pricing_recommendation, objection_handlers,
            meeting_notes, deal_outcome, deal_value, activity_log, pipeline_stage, probability
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, '[]', '', 25)
        """,
        (
            lead_id,
            f"{company_name} ({location or 'Global'}) | Website: {website or 'N/A'}",
            pain_pts,
            openers,
            budget_tier,
            pricing_rec,
            obj_handlers,
            "",
            default_dv,
        ),
    )
    return dict(cursor.execute("SELECT * FROM dossiers WHERE lead_id = ? LIMIT 1", (lead_id,)).fetchone())


class UnifiedCRMEngine:
    """Combines Apollo prospecting attribution, Hunter verification, Close Smart Views, and Pipedrive Kanban."""

    def query_prospects(
        self,
        smart_view: str = "all",
        q: str = "",
        tier: str = "",
        min_confidence: int = 0,
        limit: int = 80,
    ) -> Dict[str, Any]:
        where_clauses = ["l.status != 'filtered_invalid'"]
        params: List[Any] = []
        sv = (smart_view or "all").strip().lower()
        if sv == "hot_attention":
            where_clauses.append("l.status IN ('replied', 'hot_deal_in_progress', 'meeting_booked', 'won')")
        elif sv == "demo_ready":
            where_clauses.append("(l.status IN ('replied', 'hot_deal_in_progress', 'meeting_booked') OR (l.status IN ('discovered', 'ready_for_outreach', 'audited') AND COALESCE(l.lead_score, 0) >= 80))")
        elif sv == "verified_queue":
            where_clauses.append("l.status IN ('discovered', 'ready_for_outreach', 'audited')")
        elif sv == "in_sequence":
            where_clauses.append("l.status IN ('contacted', 'completed_no_reply')")
        elif sv == "bounced_rescue":
            where_clauses.append("l.status = 'bounced' AND COALESCE(l.website, '') != ''")

        if tier == "A":
            where_clauses.append("COALESCE(l.lead_score, 0) >= 80")
        elif tier == "B":
            where_clauses.append("COALESCE(l.lead_score, 0) >= 60 AND COALESCE(l.lead_score, 0) < 80")
        elif tier == "C":
            where_clauses.append("COALESCE(l.lead_score, 0) < 60")

        if min_confidence > 0:
            where_clauses.append("COALESCE(l.email_confidence, 0) >= ?")
            params.append(int(min_confidence))

        if q and q.strip():
            like = f"%{q.strip()}%"
            where_clauses.append(
                "(l.company_name LIKE ? OR COALESCE(l.email,'') LIKE ? OR COALESCE(l.location,'') LIKE ? "
                "OR COALESCE(l.decision_maker,'') LIKE ? OR COALESCE(l.site_signal,'') LIKE ?)"
            )
            params.extend([like, like, like, like, like])

        order_sql = (
            "CASE WHEN l.status IN ('meeting_booked','hot_deal_in_progress','replied') THEN 0 ELSE 1 END, "
            "COALESCE(l.email_confidence, 0) DESC, COALESCE(l.lead_score, 0) DESC, l.id DESC"
        )
        safe_limit = max(1, min(150, int(limit or 80)))
        sql = f"""
        SELECT
            l.*,
            d.deal_value,
            d.deal_outcome,
            d.pipeline_stage,
            d.probability,
            (SELECT MAX(o.sent_at) FROM outreach o WHERE o.lead_id = l.id AND o.status IN ('sent','replied')) AS last_touch_at,
            (SELECT MAX(CASE WHEN o.action_taken LIKE '%ATTACH_DEMO_VIDEO%' THEN 1 ELSE 0 END) FROM outreach o WHERE o.lead_id = l.id) AS has_demo_video,
            (SELECT COUNT(*) FROM outreach o WHERE o.lead_id = l.id AND o.status = 'replied') AS reply_count
        FROM leads l
        LEFT JOIN dossiers d ON l.id = d.lead_id
        WHERE {' AND '.join(where_clauses)}
        ORDER BY {order_sql}
        LIMIT ?
        """
        params.append(safe_limit)
        conn = get_connection()
        try:
            cursor = conn.cursor()
            rows = [dict(r) for r in cursor.execute(sql, params).fetchall()]

            counts_row = dict(cursor.execute("""
            SELECT
                COUNT(CASE WHEN status != 'filtered_invalid' THEN 1 END) AS total_all,
                SUM(CASE WHEN status IN ('replied', 'hot_deal_in_progress', 'meeting_booked', 'won') THEN 1 ELSE 0 END) AS hot_attention,
                SUM(CASE WHEN status IN ('replied', 'hot_deal_in_progress', 'meeting_booked') OR (status IN ('discovered', 'ready_for_outreach', 'audited') AND COALESCE(lead_score, 0) >= 80) THEN 1 ELSE 0 END) AS demo_ready,
                SUM(CASE WHEN status IN ('discovered', 'ready_for_outreach', 'audited') THEN 1 ELSE 0 END) AS verified_queue,
                SUM(CASE WHEN status IN ('contacted', 'completed_no_reply') THEN 1 ELSE 0 END) AS in_sequence,
                SUM(CASE WHEN status = 'bounced' AND COALESCE(website, '') != '' THEN 1 ELSE 0 END) AS bounced_rescue
            FROM leads
            """).fetchone() or {})
        finally:
            conn.close()

        for item in rows:
            item["stage_id"] = _resolve_stage(item.get("status", ""), item.get("pipeline_stage", ""), bool(item.get("has_demo_video")))
            item["stage_label"] = STAGE_BY_ID.get(item["stage_id"], {}).get("label", item["stage_id"])
            item["tier"] = "A" if (item.get("lead_score") or 0) >= 80 else ("B" if (item.get("lead_score") or 0) >= 60 else "C")
            item["custom_demo_screen_url"] = "/demo?" + urlencode({
                "company": item.get("company_name") or "Your Team",
                "city": item.get("location") or "US",
                "slug": _slug(item.get("company_name") or "", item["id"]),
            })

        return {
            "prospects": rows,
            "counts": {k: (v or 0) for k, v in counts_row.items()},
        }

    def get_pipeline_board(self) -> Dict[str, Any]:
        """Builds Pipedrive-style deal stages with forecast math and RevOps intelligence."""
        conn = get_connection()
        try:
            cursor = conn.cursor()

            rows = [dict(r) for r in cursor.execute("""
            SELECT
                l.id, l.campaign_id, l.company_name, l.email, l.location, l.website, l.phone,
                l.decision_maker, l.status, l.lead_score, l.email_confidence,
                l.email_verification_status, l.site_signal, l.next_action, l.next_action_at,
                c.offer_description AS campaign_offer, c.icp_description AS campaign_icp, c.strategy_json AS campaign_strategy,
                d.deal_value, d.deal_outcome, d.pipeline_stage, d.probability,
                (SELECT MAX(CASE WHEN o.action_taken LIKE '%ATTACH_DEMO_VIDEO%' THEN 1 ELSE 0 END) FROM outreach o WHERE o.lead_id = l.id) AS has_demo_video,
                (SELECT o.reply_snippet FROM outreach o WHERE o.lead_id = l.id AND o.status = 'replied' ORDER BY o.id DESC LIMIT 1) AS latest_reply
            FROM leads l
            LEFT JOIN campaigns c ON l.campaign_id = c.id
            LEFT JOIN dossiers d ON l.id = d.lead_id
            WHERE l.status IN ('discovered', 'ready_for_outreach', 'audited', 'contacted', 'replied', 'meeting_booked', 'hot_deal_in_progress', 'won')
            ORDER BY
                CASE l.status
                    WHEN 'won' THEN 0
                    WHEN 'hot_deal_in_progress' THEN 1
                    WHEN 'meeting_booked' THEN 2
                    WHEN 'replied' THEN 3
                    WHEN 'contacted' THEN 4
                    ELSE 5
                END,
                COALESCE(l.email_confidence, 0) DESC,
                COALESCE(l.lead_score, 0) DESC,
                l.id DESC
            """).fetchall()]
        finally:
            conn.close()

        columns: Dict[str, List[Dict[str, Any]]] = {s["id"]: [] for s in STAGE_DEFINITIONS if s["id"] != "lost"}
        stage_totals: Dict[str, Dict[str, float]] = {s["id"]: {"count": 0, "total_value": 0.0, "weighted_value": 0.0} for s in STAGE_DEFINITIONS if s["id"] != "lost"}

        from core.campaign_profile import resolve_campaign_profile
        prof_cache: Dict[int, bool] = {}

        for r in rows:
            st_id = _resolve_stage(r.get("status", ""), r.get("pipeline_stage", ""), bool(r.get("has_demo_video")))
            if st_id not in columns:
                continue
            cid_r = r.get("campaign_id")
            if cid_r not in prof_cache:
                camp_dict = {
                    "id": cid_r,
                    "offer_description": r.get("campaign_offer") or "",
                    "icp_description": r.get("campaign_icp") or "",
                    "strategy_json": r.get("campaign_strategy") or "",
                }
                prof_cache[cid_r] = resolve_campaign_profile(campaign=camp_dict, campaign_id=cid_r)["is_restoration"]
            is_rest_row = prof_cache[cid_r]
            raw_dv = r.get("deal_value")
            if raw_dv is not None and float(raw_dv) > 0:
                val = float(raw_dv)
            elif raw_dv is not None and not is_rest_row:
                val = float(raw_dv)
            else:
                val = 596.0 if is_rest_row else 0.0
            prob = STAGE_BY_ID[st_id]["probability"]
            stage_totals[st_id]["count"] += 1
            stage_totals[st_id]["total_value"] += val
            stage_totals[st_id]["weighted_value"] += val * (prob / 100.0)
            if len(columns[st_id]) < 25:
                r["deal_value_display"] = val
                r["stage_id"] = st_id
                columns[st_id].append(r)

        stages_out = []
        weighted_active_usd = 0.0
        won_usd = stage_totals["won"]["total_value"]
        for s in STAGE_DEFINITIONS:
            sid = s["id"]
            if sid == "lost":
                continue
            tot = stage_totals[sid]
            if sid in ("engaged", "demo_sent", "demo_booked", "proposal", "won"):
                weighted_active_usd += tot["weighted_value"]
            stages_out.append({
                "id": sid,
                "label": s["label"],
                "probability": s["probability"],
                "count": int(tot["count"]),
                "total_value": round(tot["total_value"], 2),
                "weighted_value": round(tot["weighted_value"], 2),
                "deals": columns[sid],
            })

        from core.revops_intel import revops_intel
        revops = revops_intel.get_executive_summary()
        return {
            "stages": stages_out,
            "forecast": {
                "monthly_goal_usd": 1000,
                "baseline_client_m1_usd": 596,
                "won_usd": round(won_usd, 2),
                "weighted_active_pipeline_usd": round(weighted_active_usd, 2),
                "goal_progress_pct": min(100.0, round((won_usd / 1000.0) * 100.0, 1)),
            },
            "revops": revops,
        }

    def get_lead_workspace(self, lead_id: int) -> Optional[Dict[str, Any]]:
        """Close.com-style full prospect record: thread timeline, notes, dossier, custom demo & Hunter status."""
        conn = get_connection()
        cursor = conn.cursor()
        row = cursor.execute("SELECT * FROM leads WHERE id = ? LIMIT 1", (lead_id,)).fetchone()
        if not row:
            conn.close()
            return None
        lead = dict(row)

        dossier_row = cursor.execute("SELECT * FROM dossiers WHERE lead_id = ? LIMIT 1", (lead_id,)).fetchone()
        dossier = dict(dossier_row) if dossier_row else {}
        outreach_rows = [
            dict(r)
            for r in cursor.execute(
                """
                SELECT o.*, ea.email AS sender_email
                FROM outreach o
                LEFT JOIN email_accounts ea ON o.account_id = ea.id
                WHERE o.lead_id = ?
                ORDER BY o.created_at ASC, o.id ASC
                """,
                (lead_id,),
            ).fetchall()
        ]
        conn.close()

        has_demo = any("ATTACH_DEMO_VIDEO" in (o.get("action_taken") or "") for o in outreach_rows)
        stage_id = _resolve_stage(lead.get("status", ""), dossier.get("pipeline_stage", ""), has_demo)
        slug = _slug(lead.get("company_name") or "", lead_id)

        from pathlib import Path as _Path
        from config import settings
        custom_vid_path = _Path(settings.DATABASE_PATH).resolve().parent / "generated_assets" / f"{slug}_custom_demo.webm"
        custom_vid_url = f"/custom-demo-video/{slug}" if custom_vid_path.exists() else ""

        activity_log: List[Dict[str, Any]] = []
        try:
            parsed_log = json.loads(dossier.get("activity_log") or "[]")
            if isinstance(parsed_log, list):
                activity_log = parsed_log
        except Exception:
            activity_log = []

        from core.campaign_profile import resolve_profile_for_lead
        prof = resolve_profile_for_lead(lead)
        if prof["is_job_search"]:
            v_script = (
                f"Hey {lead.get('decision_maker') or lead.get('company_name') or 'team'}, wanted to follow up briefly on "
                f"{prof['offer']} and share relevant work examples built around what {lead.get('company_name') or 'your team'} does."
            )
            demo_screen = prof.get("proof_url") or ""
        elif not prof["is_restoration"]:
            v_script = (
                f"Hey {lead.get('decision_maker') or lead.get('company_name') or 'team'}, put together a short overview for "
                f"{lead.get('company_name') or 'your team'} showing how {prof['offer']} fits into your workflow."
            )
            demo_screen = prof.get("proof_url") or ""
        else:
            v_script = (
                f"Hey {lead.get('decision_maker') or lead.get('company_name') or 'team'}, made this quick custom demo specifically for "
                f"{lead.get('company_name') or 'your shop'}. Whenever an after-hours call goes unanswered, callers get an instant text for their address & damage photo straight to your cell—month-to-month with a full 30-day money-back guarantee."
            )
            demo_screen = "/demo?" + urlencode({
                "company": lead.get("company_name") or "Your Team",
                "city": lead.get("location") or "US",
                "slug": slug,
            })

        return {
            "lead": lead,
            "stage_id": stage_id,
            "stage_label": STAGE_BY_ID.get(stage_id, {}).get("label", stage_id),
            "dossier": dossier,
            "activity_log": activity_log,
            "timeline": outreach_rows,
            "campaign_mode": prof["mode"],
            "campaign_offer": prof["offer"],
            "custom_demo_screen_url": demo_screen,
            "custom_demo_video_url": custom_vid_url if prof["is_restoration"] else (prof.get("proof_url") or ""),
            "video_script": v_script,
        }

    def move_deal_stage(self, lead_id: int, stage_id: str, deal_value: Optional[float] = None, note: str = "") -> Dict[str, Any]:
        st_def = STAGE_BY_ID.get(stage_id)
        if not st_def:
            raise ValueError(f"Unknown pipeline stage: {stage_id}")

        conn = get_connection()
        try:
            cursor = conn.cursor()
            row = cursor.execute("SELECT * FROM leads WHERE id = ? LIMIT 1", (lead_id,)).fetchone()
            if not row:
                raise ValueError("Lead not found")
            lead = dict(row)

            from core.campaign_profile import resolve_profile_for_lead
            prof_move = resolve_profile_for_lead(lead)
            new_lead_status = st_def["default_status"]
            if stage_id in ("won", "demo_booked", "proposal", "meeting_booked", "hot_deal_in_progress", "proposal_sent"):
                cursor.execute("UPDATE leads SET status = ?, human_handoff = 1 WHERE id = ?", (new_lead_status, lead_id))
            else:
                cursor.execute("UPDATE leads SET status = ? WHERE id = ?", (new_lead_status, lead_id))
            if new_lead_status in ("won", "not_interested", "unsubscribed", "meeting_booked", "call_booked") or stage_id in ("won", "demo_booked", "proposal", "lost"):
                cursor.execute("UPDATE outreach SET status = 'cancelled' WHERE lead_id = ? AND status = 'drafted'", (lead_id,))

            dossier = _ensure_dossier_row(
                cursor, lead_id, lead.get("company_name") or "", lead.get("location") or "",
                lead.get("website") or "", campaign_id=lead.get("campaign_id"),
            )
            logs = []
            try:
                logs = json.loads(dossier.get("activity_log") or "[]")
            except Exception:
                logs = []
            logs.append({
                "ts": datetime.now(timezone.utc).isoformat(),
                "type": "stage_change",
                "text": f"Moved to {st_def['label']}" + (f" — {note}" if note else ""),
            })

            if deal_value is not None:
                final_val = float(deal_value)
            elif dossier.get("deal_value") is not None:
                final_val = float(dossier["deal_value"])
            else:
                final_val = 596.0 if prof_move["is_restoration"] else 0.0
            outcome = "won" if stage_id == "won" else ("lost" if stage_id == "lost" else "pending")
            cursor.execute(
                """
                UPDATE dossiers
                SET pipeline_stage = ?, probability = ?, deal_outcome = ?, deal_value = ?, activity_log = ?
                WHERE lead_id = ?
                """,
                (stage_id, st_def["probability"], outcome, final_val, json.dumps(logs[-40:]), lead_id),
            )
            conn.commit()
            if stage_id == "won" and prof_move["is_restoration"]:
                try:
                    from config import settings
                    from service_delivery.provisioning_agent import ClientProvisioningAgent
                    domain_base = (settings.PUBLIC_BASE_URL or "http://localhost:8000").rstrip("/")
                    agent = ClientProvisioningAgent()
                    agent.provision_client(
                        company_name=lead.get("company_name") or "Partner Company",
                        owner_name=lead.get("decision_maker") or "Owner",
                        contractor_cell=lead.get("phone") or "",
                        city=lead.get("location") or "USA",
                        email=lead.get("email") or "",
                        domain_base=domain_base,
                    )
                except Exception as prov_err:
                    print(f"[CRM] Auto-provision notice on Won lead {lead_id}: {prov_err}")
            return {"lead_id": lead_id, "stage_id": stage_id, "lead_status": new_lead_status, "deal_value": final_val}
        finally:
            conn.close()

    def log_lead_activity(
        self,
        lead_id: int,
        note: str,
        note_type: str = "note",
        next_action: str = "",
        next_action_at: str = "",
    ) -> Dict[str, Any]:
        conn = get_connection()
        try:
            cursor = conn.cursor()
            row = cursor.execute("SELECT * FROM leads WHERE id = ? LIMIT 1", (lead_id,)).fetchone()
            if not row:
                raise ValueError("Lead not found")
            lead = dict(row)

            if next_action or next_action_at:
                cursor.execute(
                    "UPDATE leads SET next_action = COALESCE(NULLIF(?, ''), next_action), next_action_at = COALESCE(NULLIF(?, ''), next_action_at) WHERE id = ?",
                    (next_action, next_action_at, lead_id),
                )

            dossier = _ensure_dossier_row(
                cursor, lead_id, lead.get("company_name") or "", lead.get("location") or "",
                lead.get("website") or "", campaign_id=lead.get("campaign_id"),
            )
            logs = []
            try:
                logs = json.loads(dossier.get("activity_log") or "[]")
            except Exception:
                logs = []
            entry = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "type": note_type or "note",
                "text": note.strip(),
            }
            logs.append(entry)
            cursor.execute("UPDATE dossiers SET activity_log = ? WHERE lead_id = ?", (json.dumps(logs[-40:]), lead_id))
            conn.commit()
            return {"lead_id": lead_id, "entry": entry}
        finally:
            conn.close()

    async def enrich_lead_via_hunter(self, lead_id: int) -> Dict[str, Any]:
        """Runs live Hunter Domain Finder on an existing lead and upgrades email/confidence/owner when possible."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            row = cursor.execute("SELECT * FROM leads WHERE id = ? LIMIT 1", (lead_id,)).fetchone()
        finally:
            conn.close()
        if not row:
            raise ValueError("Lead not found")
        lead = dict(row)

        target = (lead.get("website") or "").strip()
        if not target and "@" in (lead.get("email") or ""):
            target = lead["email"].split("@", 1)[1]
        if not target:
            raise ValueError("Lead has no website or email domain to inspect")

        from core.hunter_engine import search_domain, verify_email
        hunter_res = await search_domain(target, full_name=lead.get("decision_maker") or "")
        best_email = hunter_res.get("recommended_email")
        best_conf = int(hunter_res.get("recommended_confidence") or 0)
        best_status = hunter_res.get("recommended_status") or ""

        # Always verify current email too if different or domain search found none
        curr_email = (lead.get("email") or "").strip().lower()
        upgraded = False
        new_email = curr_email
        if curr_email and (not best_email or curr_email == best_email):
            ver = await verify_email(curr_email, website_domain=hunter_res.get("domain", ""))
            best_conf = max(best_conf, int(ver.get("confidence") or 0))
            best_status = ver.get("status") or best_status
        elif best_email and best_email != curr_email:
            is_curr_generic = any(curr_email.startswith(p + "@") for p in ("info", "contact", "office", "admin", "sales", "support", "hello"))
            if is_curr_generic or lead.get("status") == "bounced" or not curr_email:
                new_email = best_email
                upgraded = True

        new_dm = (lead.get("decision_maker") or "").strip()
        if (not new_dm or new_dm.lower() in ("owner", "team", "unknown")) and hunter_res.get("owner_detected"):
            new_dm = hunter_res["owner_detected"]

        conn = get_connection()
        try:
            cur = conn.cursor()
            cur.execute(
                """
                UPDATE leads
                SET email = ?,
                    decision_maker = ?,
                    mx_valid = ?,
                    email_confidence = ?,
                    email_verification_status = ?,
                    domain_pattern = ?
                WHERE id = ?
                """,
                (
                    new_email,
                    new_dm,
                    1 if hunter_res.get("mx_valid") else 0,
                    best_conf,
                    best_status,
                    hunter_res.get("pattern") or "",
                    lead_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        note = (
            f"Hunter scan ({hunter_res.get('domain')}): {best_conf}% [{best_status}] | "
            f"MX={hunter_res.get('provider')} | SPF={hunter_res.get('has_spf')} | DMARC={hunter_res.get('has_dmarc')}"
            + (f" | Upgraded email -> {new_email}" if upgraded else "")
        )
        self.log_lead_activity(lead_id, note, note_type="hunter_scan")
        return {
            "lead_id": lead_id,
            "upgraded_email": upgraded,
            "email": new_email,
            "confidence": best_conf,
            "verification_status": best_status,
            "hunter": hunter_res,
        }

    async def save_hunter_lead_to_queue(
        self,
        company_name: str,
        email: str,
        website: str = "",
        location: str = "United States",
        decision_maker: str = "",
        campaign_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Apollo/Hunter bridge: verifies contact strictly, saves into DB, and drafts custom Touch 1 immediately."""
        from database import is_email_suppressed
        clean_em = (email or "").strip().lower()
        if is_email_suppressed(clean_em):
            raise ValueError(f"Email {clean_em} is on permanent suppression list (unsubscribed or previously bounced)")

        cid = resolve_campaign_id(campaign_id)
        from core.campaign_profile import resolve_profile_for_lead
        prof = resolve_profile_for_lead({"campaign_id": cid}, campaign_id=cid)

        from core.hunter_engine import verify_email
        ver = await verify_email(
            clean_em,
            website_domain=website,
            allow_career_roles=prof["allow_career_roles"],
            allow_global_tlds=prof["allow_global_tlds"],
            is_restoration=prof["is_restoration"],
        )
        v_stat = str(ver.get("status") or "").lower()
        if not ver.get("mx_valid") or ver.get("high_bounce_risk") or v_stat in ("invalid", "risky_unverified", "mx_only", "risky_catch_all"):
            raise ValueError(f"Email failed pre-flight verification ({v_stat or 'unverified'}: {', '.join(ver.get('signals') or ['Invalid MX/mailbox'])})")

        lead_data = {
            "company_name": company_name.strip(),
            "email": clean_em,
            "website": website.strip(),
            "location": location.strip() or "United States",
            "decision_maker": decision_maker.strip() or "Owner",
            "lead_score": 92.0 if "@" in clean_em and not clean_em.startswith(("info@", "contact@", "office@")) else 82.0,
            "mx_valid": 1,
            "email_confidence": ver.get("confidence", 0),
            "email_verification_status": ver.get("status", ""),
        }
        lead_id = save_lead(cid, lead_data)

        from core.clean_copywriter import generate_dynamic_touch1
        city = lead_data["location"].split(",")[0].strip()
        t1 = await generate_dynamic_touch1(
            company_name=lead_data["company_name"],
            city=city,
            decision_maker=lead_data["decision_maker"],
            offer=prof["offer"],
            icp=prof["icp"],
            campaign_mode=prof["mode"],
            strategy_json=prof.get("strategy"),
            lead_idx=lead_id,
        )
        if t1 and t1.get("body"):
            save_outreach(
                lead_id,
                channel="email",
                subject=t1["subject"],
                body=t1["body"],
                step=1,
                angle_tag=t1.get("angle_tag"),
            )
        return {"lead_id": lead_id, "verification": ver, "draft_touch1": t1}


crm_engine = UnifiedCRMEngine()
