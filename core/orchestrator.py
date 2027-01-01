import asyncio
import json
from typing import Dict, Any, List, Optional
from core.planner import generate_gtm_strategy
from scrapers.lead_discovery import search_leads
from scrapers.crawl_engine import crawl_website
from scrapers.social_reach import inspect_social_reach
from core.human_lead_finder import extract_verified_human_lead
from core.clean_copywriter import generate_safe_sequence
from auditor.pain_point_engine import audit_lead_pain_points
from generator.funnel_builder import generate_dynamic_funnel_html
from generator.dossier_builder import build_pre_call_dossier
from core.safe_mailer import safe_mailer
from database import (
    save_campaign, save_lead, update_lead_status,
    save_audit, save_funnel, save_outreach, save_dossier,
    get_campaign_leads
)

class GTMOrchestrator:
    """The master orchestrator coordinating all autonomous GTM agent nodes."""

    async def run_pipeline(
        self,
        offer: str,
        icp: str,
        location: str = "",
        lead_limit: int = 5,
        auto_send_first_email: bool = False,
        progress_callback = None,
        existing_campaign_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Executes the human-first plain-text GTM cycle:
        Plan -> Discover -> Verify Email -> Crawl -> Agent-Reach -> Audit Pain Points -> draft sequence -> Build Sales Dossier
        """
        async def notify(stage: str, message: str):
            print(f"[{stage.upper()}] {message}")
            if progress_callback:
                await progress_callback(stage, message)

        # 1. Strategy & Planning Node (reuse existing campaign cleanly when launch_hunter=True)
        if existing_campaign_id is not None:
            campaign_id = int(existing_campaign_id)
            from database import get_connection
            conn_c = get_connection()
            try:
                row_c = conn_c.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
            finally:
                conn_c.close()
            raw_strat = dict(row_c).get("strategy_json") if row_c else "{}"
            try:
                strategy = json.loads(raw_strat) if isinstance(raw_strat, str) and raw_strat.strip() else (raw_strat if isinstance(raw_strat, dict) else {})
            except Exception:
                strategy = {}
            if not strategy.get("search_queries"):
                gen_s = await generate_gtm_strategy(offer, icp, location)
                strategy = {**(gen_s if isinstance(gen_s, dict) else {}), **strategy}
        else:
            await notify("planning", f"Planning anti-spam outreach strategy for: {offer[:35]}...")
            strategy = await generate_gtm_strategy(offer, icp, location)
            campaign_id = save_campaign(
                offer=offer,
                icp=icp,
                location=location,
                name=f"{icp} - {offer[:25]}",
                strategy=strategy
            )

        from core.campaign_profile import resolve_campaign_profile
        camp_prof = resolve_campaign_profile(campaign_id=campaign_id, icp=icp, offer=offer, location=location, strategy_json=strategy)

        # 2. Lead Discovery Node
        search_queries = strategy.get("search_queries") or [f"{icp} {location}"]
        search_query = search_queries[0] if search_queries else f"{icp} {location}"
        await notify("prospecting", f"Hunting live business entities for: '{search_query}'...")
        raw_leads = await search_leads(query=search_query, location=location, limit=lead_limit)
        await notify("prospecting", f"Discovered {len(raw_leads)} targets.")

        processed_leads = []

        # 3. Process Each Lead through the Anti-Spam Pipeline with Fault Isolation
        for idx, lead_info in enumerate(raw_leads):
            company_name = lead_info["company_name"]
            website = lead_info["website"]
            await notify("crawling", f"({idx+1}/{len(raw_leads)}) Crawling {company_name} for verified human email & site health...")

            try:
                # Extract real verified email + decision maker + MX verification (Hybrid Regex + AI Qualifier)
                lead_extraction = await extract_verified_human_lead(company_name, website)
                if not lead_extraction:
                    await notify("crawling", f"Skipped {company_name}: Low ICP fit or no verified email found.")
                    continue
                lead_info["email"] = lead_extraction.get("verified_email", "")
                lead_info["decision_maker"] = lead_extraction.get("decision_maker", "")
                lead_info["mx_valid"] = lead_extraction.get("mx_valid", True)

                # Zero Bounce Protection: skip domains that cannot receive email
                if not lead_info["mx_valid"]:
                    await notify("crawling", f"Skipped {company_name} ({lead_info['email']}): Zero MX records found. Deliverability protected.")
                    continue

                # Crawl website using BloodBrowser / Crawl4AI
                crawl_data = await crawl_website(website)

                # Inspect genuine multi-channel social footprint using Agent-Reach discovery
                social_data = inspect_social_reach(
                    company_name=company_name,
                    website=website,
                    external_links=crawl_data.get("external_links", []),
                    page_text=crawl_data.get("markdown", "")
                )
                lead_info["social_profiles"] = social_data.get("profiles", {})

                # Save initial lead record in CRM
                lead_id = save_lead(campaign_id, lead_info)

                # Audit & Scoring Node
                await notify("auditing", f"Auditing pain points & calculating Propensity Score for {company_name}...")
                audit_result = await audit_lead_pain_points(
                    company_name=company_name,
                    website=website,
                    crawl_data=crawl_data,
                    offer=offer,
                    icp=icp,
                    rating=lead_info.get("rating", 0.0),
                    review_count=lead_info.get("review_count", 0)
                )

                # Save Audit
                audit_slug = f"audit-{lead_id}-{company_name.lower().replace(' ', '-')[:20]}"
                audit_result["audit_slug"] = audit_slug
                save_audit(lead_id, audit_result)

                # Update Lead in CRM with Score
                update_lead_status(
                    lead_id=lead_id,
                    status="audited",
                    lead_score=audit_result["lead_score"],
                    score_breakdown=audit_result["score_breakdown"]
                )

                # 4. Generate Plain-Text Sequence (respecting campaign rules & mode)
                strat_json_str = json.dumps(strategy) if isinstance(strategy, dict) else "{}"
                await notify("copywriting", f"Drafting {camp_prof['max_cold_touches']}-touch high-converting sequence for {company_name}...")
                primary_pain = audit_result.get("identified_pain_points", ["friction in mobile client intake"])[0]
                seq = await generate_safe_sequence(
                    company_name=company_name,
                    website=website,
                    offer=offer,
                    detected_pain=primary_pain,
                    decision_maker=lead_info.get("decision_maker", ""),
                    icp=icp,
                    strategy_json=strat_json_str,
                    location=location,
                    campaign_id=campaign_id,
                )

                # Save spaced sequence steps (Touch 1 to Touch 5: Days 1, 3, 7, 11, 15; 3 for job_search)
                for s in range(1, camp_prof["max_cold_touches"] + 1):
                    body_text = seq.get(f"step_{s}") or seq.get(f"day_{s}", "")
                    step_subj = seq["subject"] if s == 1 else f"Re: {seq['subject']}"
                    save_outreach(lead_id, channel="email", subject=step_subj, body=body_text, step=s)

                # Optional Funnel asset kept in background
                funnel_data = generate_dynamic_funnel_html(
                    company_name=company_name,
                    website=website,
                    offer=offer,
                    audit_data=audit_result
                )
                save_funnel(lead_id, funnel_data["slug"], funnel_data["headline"], funnel_data["subheadline"], funnel_data["html_content"])

                # 5. Pre-Call Sales Dossier & Dynamic Pricing Node
                await notify("dossier", f"Generating pre-call sales briefing & pricing playbook for {company_name}...")
                dossier_data = await build_pre_call_dossier(
                    company_name=company_name,
                    website=website,
                    offer=offer,
                    icp=icp,
                    audit_data=audit_result
                )
                save_dossier(lead_id, dossier_data)

                # 6. Auto-send Step 1 if requested and daily cap allows + prospect is inside business hours + QA clean
                if auto_send_first_email and lead_info["email"]:
                    from core.timezone_helper import is_within_prospect_business_hours
                    in_window, _tz_desc = is_within_prospect_business_hours(location, allow_sundays=camp_prof["allow_sundays"])
                    if in_window and safe_mailer.can_send_today(
                        allowed_account_ids=camp_prof["allowed_account_ids"],
                        account_tag=camp_prof["account_tag"],
                        allow_shared_fallback=camp_prof["allow_shared_fallback"],
                    ):
                        from core.sales_qa_gate import sales_qa_gate
                        qa_subj, qa_body, qa_rep = await sales_qa_gate.ensure_send_ready(
                            seq["subject"],
                            seq.get("day_1") or seq.get("step_1", ""),
                            step=1,
                            company_name=company_name,
                            sender_name=camp_prof["sender_name"],
                            mode=camp_prof["mode"],
                            offer=camp_prof["offer"],
                            icp=camp_prof["icp"],
                        )
                        if qa_rep.get("passed"):
                            await notify("outbound", f"Safely dispatching Day 1 email to {lead_info['email']}...")
                            res = await safe_mailer.send_plain_email(
                                to_email=lead_info["email"],
                                subject=qa_subj,
                                body=qa_body,
                                allowed_account_ids=camp_prof["allowed_account_ids"],
                                account_tag=camp_prof["account_tag"],
                                allow_shared_fallback=not bool(camp_prof["strategy"].get("strict_inbox_isolation")),
                            )
                            from database import get_connection
                            acc_id = res.get("account_id")
                            msg_id = res.get("message_id")
                            conn = get_connection()
                            try:
                                cursor = conn.cursor()
                                if res.get("success"):
                                    update_lead_status(lead_id, status="contacted")
                                    cursor.execute("UPDATE leads SET assigned_account_id = ? WHERE id = ?", (acc_id, lead_id))
                                    cursor.execute("""
                                    UPDATE outreach SET status = 'sent', account_id = ?, message_id = ?, sent_at = CURRENT_TIMESTAMP
                                    WHERE lead_id = ? AND sequence_step = 1
                                    """, (acc_id, msg_id, lead_id))
                                elif res.get("bounced"):
                                    update_lead_status(lead_id, status="bounced")
                                    cursor.execute("""
                                    UPDATE outreach SET status = 'bounced', account_id = ?, error_message = ?, sent_at = CURRENT_TIMESTAMP
                                    WHERE lead_id = ? AND sequence_step = 1
                                    """, (acc_id, res.get("error", ""), lead_id))
                                else:
                                    update_lead_status(lead_id, status="ready_for_outreach")
                                conn.commit()
                            finally:
                                conn.close()
                            if res.get("success"):
                                await safe_mailer.wait_human_delay()
                        else:
                            update_lead_status(lead_id, status="ready_for_outreach")
                    else:
                        await notify("outbound", f"Outside hours or daily volume cap reached. Queued cleanly for automated schedule.")
                        update_lead_status(lead_id, status="ready_for_outreach")
                else:
                    update_lead_status(lead_id, status="ready_for_outreach")

                processed_leads.append(lead_id)
                await asyncio.sleep(1.0) # Free tier token smoothing

            except Exception as err:
                print(f"[Orchestrator] Warning processing lead {company_name}: {err}")
                await notify("warning", f"Notice for {company_name}: {err}. Continuing pipeline...")
                continue

        await notify("completed", f"Cycle complete! {len(processed_leads)} leads ready with verified emails and 8-day sequences.")
        return {
            "campaign_id": campaign_id,
            "leads_processed": len(processed_leads),
            "leads": get_campaign_leads(campaign_id),
            "strategy": strategy
        }

gtm_orchestrator = GTMOrchestrator()
