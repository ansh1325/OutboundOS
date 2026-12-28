import asyncio
import os
import sys
import unittest
import tempfile
import sqlite3
from unittest.mock import patch

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import dns.resolver
from config import settings
from database import init_db, get_connection, is_email_suppressed
from core.account_pool import account_pool
from core.lead_replenisher import verify_mx, verify_mx_detailed
from core.delivery_recovery import (
    classify_delivery_failure,
    handle_delivery_failure,
    heal_misclassified_deliveries_once,
    rescue_bounced_leads_batch,
)


class TestAutonomousGTMAgent(unittest.TestCase):
    def setUp(self):
        self.tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp_db_path = self.tmp_db.name
        self.tmp_db.close()
        self.orig_db_path = settings.DATABASE_PATH
        self.orig_tg_token = settings.TELEGRAM_BOT_TOKEN
        self.orig_tg_chat = settings.TELEGRAM_CHAT_ID
        self.orig_env_tg_token = os.environ.get("TELEGRAM_BOT_TOKEN")
        self.orig_env_tg_chat = os.environ.get("TELEGRAM_CHAT_ID")
        settings.DATABASE_PATH = self.tmp_db_path
        settings.TELEGRAM_BOT_TOKEN = ""
        settings.TELEGRAM_CHAT_ID = ""
        os.environ["TELEGRAM_BOT_TOKEN"] = ""
        os.environ["TELEGRAM_CHAT_ID"] = ""
        init_db()

    def tearDown(self):
        settings.DATABASE_PATH = self.orig_db_path
        settings.TELEGRAM_BOT_TOKEN = self.orig_tg_token
        settings.TELEGRAM_CHAT_ID = self.orig_tg_chat
        if self.orig_env_tg_token is None:
            os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        else:
            os.environ["TELEGRAM_BOT_TOKEN"] = self.orig_env_tg_token
        if self.orig_env_tg_chat is None:
            os.environ.pop("TELEGRAM_CHAT_ID", None)
        else:
            os.environ["TELEGRAM_CHAT_ID"] = self.orig_env_tg_chat
        if os.path.exists(self.tmp_db_path):
            try:
                os.unlink(self.tmp_db_path)
            except OSError:
                pass

    def test_database_initialization(self):
        """Verify that all core tables and indexes are created on a clean database."""
        conn = get_connection()
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {r[0] for r in cur.fetchall()}
        conn.close()

        expected_tables = {
            "email_accounts",
            "campaigns",
            "leads",
            "audits",
            "funnels",
            "outreach",
            "dossiers",
            "feedback_insights",
            "processed_inbox_messages",
            "system_state",
            "suppression_list",
            "second_brain_memory",
        }
        for table in expected_tables:
            self.assertIn(table, tables, f"Expected table '{table}' was not created.")

    def test_preflight_mx_shield(self):
        """Verify that the DNS MX shield accurately flags known good and bad domains."""
        # Known valid domains with MX
        self.assertTrue(verify_mx("test@gmail.com"))
        self.assertTrue(verify_mx("support@google.com"))

        # Known non-existent domains
        self.assertFalse(verify_mx("user@this-domain-does-not-exist-at-all-xyz987.com"))

        # Invalid formats
        self.assertFalse(verify_mx("invalid-email-format"))
        self.assertFalse(verify_mx(""))

    def test_account_pool_pacing_and_cooldown(self):
        """Verify that the account pool correctly calculates limits and enforces cooldowns."""
        conn = get_connection()
        cur = conn.cursor()
        # 1. Warmup account on Day 1 should safely have 0 cold sending capacity
        cur.execute(
            """
            INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status)
            VALUES ('warmup@example.com', 'Warmup Sender', 'warmup@example.com', 'dummy_pwd', 30, 1, 'active')
            """
        )
        # 2. Aged account (is_warmup_enabled = 0, created > 12h ago) should have full capacity (28-30)
        cur.execute(
            """
            INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, created_at)
            VALUES ('aged@example.com', 'Aged Sender', 'aged@example.com', 'dummy_pwd', 30, 0, 'active', '2026-01-01 00:00:00')
            """
        )
        conn.commit()
        conn.close()

        summary = account_pool.get_pool_summary()
        self.assertEqual(summary["total_accounts"], 2)
        # Aged account gives 28-30 daily capacity
        self.assertGreaterEqual(summary["total_capacity_today"], 28)

    def test_delivery_failure_classification_matrix(self):
        """Verify Google 69585 blocks, 5.1.1 hard bounces, 451/552 soft deferrals, NXDOMAIN, and 11001 timeouts."""
        blk = classify_delivery_failure(
            "Diagnostic-Code: smtp; Message rejected. For more information, go to https://support.google.com/mail/answer/69585"
        )
        self.assertEqual(blk["category"], "sender_blocked")

        hb_rejected_unknown = classify_delivery_failure(
            "550 5.1.1 <nobody@example.com>: Recipient address rejected: User unknown in virtual mailbox table"
        )
        self.assertEqual(hb_rejected_unknown["category"], "recipient_hard_bounce")

        relay_denied = classify_delivery_failure(
            "Diagnostic-Code: smtp; 554 5.7.1 <info@drypropertynow.com>: Relay access denied"
        )
        self.assertEqual(relay_denied["category"], "recipient_hard_bounce")

        quota = classify_delivery_failure(
            "552 5.2.2 The recipient's inbox is out of storage space and inactive. OverQuota"
        )
        self.assertEqual(quota["category"], "soft_bounce_temp")
        self.assertTrue(quota["is_mailbox_full"])

        defer_451 = classify_delivery_failure("Diagnostic-Code: smtp; 451 unable to verify user")
        self.assertEqual(defer_451["category"], "soft_bounce_temp")
        self.assertEqual(defer_451["retry_hours"], 24)

        dead = classify_delivery_failure("Diagnostic-Code: X-Postfix; Host or domain name not found. NXDOMAIN")
        self.assertEqual(dead["category"], "domain_dead")

        net = classify_delivery_failure("[Errno 11001] getaddrinfo failed")
        self.assertEqual(net["category"], "transient_network")

    def test_sender_block_protects_prospect_reroutes_and_counts_account_blocks(self):
        """Verify 69585 block does NOT suppress prospect, clears blocked inbox, and triggers HealthGate."""
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Test', 'Offer', 'ICP', 'active')"
        )
        cid = cur.lastrowid
        cur.execute(
            "INSERT INTO email_accounts (email, smtp_user, smtp_password, status, is_warmup_enabled, created_at) VALUES ('bad@gmail.com', 'bad@gmail.com', 'secret', 'active', 0, '2026-01-01 00:00:00')"
        )
        acc_id = cur.lastrowid
        cur.execute(
            "INSERT INTO leads (campaign_id, company_name, website, email, status, assigned_account_id) VALUES (?, 'Acme Restoration', 'https://acme-restoration.example', 'owner@acme-restoration.example', 'contacted', ?)",
            (cid, acc_id),
        )
        lid = cur.lastrowid
        # Touch 1 delivered previously; Touch 2 gets hit by Gmail 69585 sender block
        cur.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 'q', 'hi', 1, 'sent', datetime('now', '-3 days'))",
            (lid, acc_id),
        )
        cur.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 'Re: q', 'follow up', 2, 'sent', CURRENT_TIMESTAMP)",
            (lid, acc_id),
        )
        oid2 = cur.lastrowid
        conn.commit()
        conn.close()

        res = handle_delivery_failure(
            lead_id=lid,
            outreach_id=oid2,
            account_id=acc_id,
            sequence_step=2,
            to_email="owner@acme-restoration.example",
            raw_error="Diagnostic-Code: smtp; Message rejected. For more information, go to https://support.google.com/mail/answer/69585",
            via_imap=True,
        )
        self.assertEqual(res["category"], "sender_blocked")
        self.assertFalse(res["suppressed"])
        self.assertTrue(res["rerouted"])
        self.assertFalse(is_email_suppressed("owner@acme-restoration.example"))

        conn = get_connection()
        cur = conn.cursor()
        l_row = dict(cur.execute("SELECT status, assigned_account_id FROM leads WHERE id = ?", (lid,)).fetchone())
        o2 = dict(cur.execute("SELECT status FROM outreach WHERE id = ?", (oid2,)).fetchone())
        draft = cur.execute(
            "SELECT action_taken, retry_after FROM outreach WHERE lead_id = ? AND sequence_step = 2 AND status = 'drafted'",
            (lid,),
        ).fetchone()
        conn.close()
        self.assertEqual(l_row["status"], "contacted")
        self.assertIsNone(l_row["assigned_account_id"])
        self.assertEqual(o2["status"], "blocked")
        self.assertIsNotNone(draft)
        self.assertEqual(draft["action_taken"], "REROUTE_AFTER_BLOCK")

        metrics = account_pool.get_account_health_metrics(acc_id)
        self.assertEqual(metrics["blocks_7d"], 1)
        self.assertEqual(metrics["bounces_7d"], 0)

    def test_soft_deferral_retries_once_then_exhausts_cleanly(self):
        """Verify 1st 451 deferral preserves lead without suppression and 2nd suppresses cleanly."""
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Test', 'Offer', 'ICP', 'active')"
        )
        cid = cur.lastrowid
        cur.execute(
            "INSERT INTO leads (campaign_id, company_name, website, email, status) VALUES (?, 'Beta LLC', 'https://beta-restoration.example', 'info@beta-restoration.example', 'ready_for_outreach')",
            (cid,),
        )
        lid = cur.lastrowid
        cur.execute(
            "INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status) VALUES (?, 'email', 'q', 'hello', 1, 'drafted')",
            (lid,),
        )
        oid1 = cur.lastrowid
        conn.commit()
        conn.close()

        r1 = handle_delivery_failure(
            lead_id=lid,
            outreach_id=oid1,
            account_id=None,
            sequence_step=1,
            to_email="info@beta-restoration.example",
            raw_error="451 unable to verify user",
            via_imap=True,
        )
        self.assertEqual(r1["category"], "soft_bounce_temp")
        self.assertFalse(r1["suppressed"])
        self.assertFalse(is_email_suppressed("info@beta-restoration.example"))

        conn = get_connection()
        oid2 = conn.execute(
            "SELECT id FROM outreach WHERE lead_id = ? AND sequence_step = 1 AND status = 'drafted' ORDER BY id DESC LIMIT 1",
            (lid,),
        ).fetchone()["id"]
        conn.close()

        r2 = handle_delivery_failure(
            lead_id=lid,
            outreach_id=oid2,
            account_id=None,
            sequence_step=1,
            to_email="info@beta-restoration.example",
            raw_error="451 unable to verify user",
            via_imap=True,
        )
        self.assertTrue(r2["suppressed"])
        self.assertTrue(is_email_suppressed("info@beta-restoration.example"))

    def test_verify_mx_detailed_separates_transient_dns_from_nxdomain(self):
        """Verify DNS timeouts return state='transient' (never 'invalid') while NXDOMAIN returns 'invalid'."""
        with patch("core.lead_replenisher.dns.resolver.resolve", side_effect=dns.resolver.LifetimeTimeout()):
            res_t = verify_mx_detailed("owner@icloud.com")
        self.assertEqual(res_t["state"], "transient")

        with patch("core.lead_replenisher.dns.resolver.resolve", side_effect=dns.resolver.NXDOMAIN()):
            res_i = verify_mx_detailed("owner@nonexistent-xyz1234.com")
        self.assertEqual(res_i["state"], "invalid")

    def test_rescue_bounced_lead_finds_verified_alt_email_and_heals_69585(self):
        """Verify bounced lead with live website upgrades to verified alt email and historical 69585 row heals cleanly."""
        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Test', 'Offer', 'ICP', 'active')"
        )
        cid = cur.lastrowid
        cur.execute(
            "INSERT INTO leads (campaign_id, company_name, website, email, status) VALUES (?, 'Rescue Plumbing', 'https://rescueplumb.com', 'dead@rescueplumb.com', 'bounced')",
            (cid,),
        )
        lid_bounce = cur.lastrowid
        cur.execute(
            "INSERT INTO suppression_list (email, reason) VALUES ('dead@rescueplumb.com', 'imap_bounce_daemon')"
        )
        # Also seed a historically misclassified 69585 row
        cur.execute(
            "INSERT INTO leads (campaign_id, company_name, website, email, status) VALUES (?, 'Valid Shop', 'https://validshop.com', 'owner@validshop.com', 'bounced')",
            (cid,),
        )
        lid_69585 = cur.lastrowid
        cur.execute(
            "INSERT INTO suppression_list (email, reason) VALUES ('owner@validshop.com', 'imap_bounce_daemon')"
        )
        cur.execute(
            "INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, error_message) VALUES (?, 'email', 'q', 'hi', 1, 'bounced', 'Diagnostic-Code: smtp; Message rejected. For more information, go to https://support.google.com/mail/answer/69585')",
            (lid_69585,),
        )
        conn.commit()
        conn.close()

        heal_res = heal_misclassified_deliveries_once()
        self.assertEqual(heal_res["healed_leads"], 1)
        self.assertFalse(is_email_suppressed("owner@validshop.com"))

        async def _fake_search_domain(site, full_name=""):
            return {
                "domain": "rescueplumb.com",
                "pattern": "first@domain",
                "owner_detected": "Mike Miller",
                "mx_valid": True,
                "emails": [
                    {"email": "dead@rescueplumb.com", "source": "website", "confidence": 85, "status": "verified", "signals": []},
                    {"email": "mike@rescueplumb.com", "source": "website", "confidence": 92, "status": "verified", "signals": ["Live SMTP RCPT verified (250 OK)"]},
                ],
            }

        with patch("core.hunter_engine.search_domain", side_effect=_fake_search_domain), patch(
            "core.lead_replenisher.verify_mx_detailed", return_value={"valid": True, "state": "valid", "reason": "ok"}
        ):
            rescue_res = asyncio.run(rescue_bounced_leads_batch(max_leads=5))

        self.assertEqual(rescue_res["rescued"], 1)
        self.assertTrue(is_email_suppressed("dead@rescueplumb.com"))

        conn = get_connection()
        l_row = dict(conn.execute("SELECT email, status, decision_maker FROM leads WHERE id = ?", (lid_bounce,)).fetchone())
        draft = conn.execute("SELECT action_taken FROM outreach WHERE lead_id = ? AND status = 'drafted'", (lid_bounce,)).fetchone()
        conn.close()
        self.assertEqual(l_row["email"], "mike@rescueplumb.com")
        self.assertEqual(l_row["status"], "ready_for_outreach")
        self.assertEqual(l_row["decision_maker"], "Mike Miller")
        self.assertEqual(draft["action_taken"], "RESCUED_ALT_EMAIL")

    def test_post_close_and_polite_decline_replies_stay_silent_with_no_call_push(self):
        """Verify Maria Moreno style post-Touch-5 polite notes close silently without pushing calls."""
        from core.reply_agent import reply_agent

        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Test', 'Missed-call capture', 'Water Damage', 'active')"
        )
        cid = cur.lastrowid
        cur.execute(
            "INSERT INTO leads (campaign_id, company_name, website, email, status) VALUES (?, 'Master Restoration', 'https://masterrestores.com', 'office@masterrestores.com', 'contacted')",
            (cid,),
        )
        lid = cur.lastrowid
        cur.execute(
            "INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, 'email', 'after hours calls', 'Leaving things here for you.', 5, 'sent', datetime('now', '-2 hours'))",
            (lid,),
        )
        cur.execute(
            "INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, reply_snippet) VALUES (?, 'email', 'Re: after hours calls', 'Thanks for letting me know.', 99, 'replied', 'Thank you, this file is now closed on our end as well.')",
            (lid,),
        )
        conn.commit()
        conn.close()

        with patch("core.llm_client.llm.generate_json") as mock_llm:
            res = asyncio.run(
                reply_agent.analyze_and_respond(
                    lead_id=lid,
                    reply_text="Hello Ansh,\n\nI have received your note and will certainly keep that in mind should any further questions arise regarding our call procedures.\n\nBest regards,\nMaria Moreno",
                    reply_from_email="admin@masterrestores.com",
                    reply_from_name="Maria Moreno",
                    dry_run=True,
                )
            )
        mock_llm.assert_not_called()
        self.assertEqual(res["intent"], "POLITE_DECLINE")
        self.assertEqual(res["recommended_response"], "")

    def test_demo_request_shares_loom_and_video_file_without_localhost_or_call_push(self):
        """Verify explicit demo requests share Loom URL + video attachment framed for a local business with no localhost."""
        from core.reply_agent import reply_agent

        orig_demo_url = settings.DEMO_VIDEO_URL
        orig_cal_link = settings.CALCOM_LINK
        settings.DEMO_VIDEO_URL = "https://www.loom.com/share/a6b0bf21350648dd910175b672adcf8f"
        settings.CALCOM_LINK = "https://calendly.com/example/15min"
        try:
            conn = get_connection()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Test', 'Missed-call capture', 'Water Damage', 'active')"
            )
            cid = cur.lastrowid
            cur.execute(
                "INSERT INTO leads (campaign_id, company_name, website, email, status) VALUES (?, 'Athens Plumbing', 'https://athensplumbing.example', 'quotes@athensplumbing.example', 'contacted')",
                (cid,),
            )
            lid = cur.lastrowid
            cur.execute(
                "INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status) VALUES (?, 'email', 'question for athens', 'hi', 1, 'sent')",
                (lid,),
            )
            conn.commit()
            conn.close()

            llm_seq = [
                {
                    "intent": "QUESTION",
                    "is_hot_lead": True,
                    "chosen_actions": ["ATTACH_DEMO_VIDEO"],
                    "recommended_response": "Here is the walkthrough.",
                    "reasoning": "Asked to see demo",
                },
                {
                    "recommended_response": "Hi Liam,\n\nHere is a quick 1-minute walkthrough we put together for a local restoration business to show how missed calls turn into an automatic address and damage photo flow: https://www.loom.com/share/a6b0bf21350648dd910175b672adcf8f\n\nI also attached the video file directly so it's easy to view here.\n\nThanks,\nAnsh"
                },
                {"send_ok": True, "reason": "ok"},
            ]
            with patch("core.llm_client.llm.generate_json", side_effect=llm_seq):
                res = asyncio.run(
                    reply_agent.analyze_and_respond(
                        lead_id=lid,
                        reply_text="Yes please show us how it works.\n\nThanks,\nLiam Morrison",
                        reply_from_email="liam@athensplumbing.example",
                        reply_from_name="Liam Morrison",
                        dry_run=True,
                    )
                )
            self.assertIn("ATTACH_DEMO_VIDEO", res["executed_actions"])
            body = res["recommended_response"]
            self.assertIn("https://www.loom.com/share/a6b0bf21350648dd910175b672adcf8f", body)
            self.assertIn("Ansh", body)
            self.assertNotIn("localhost", body.lower())
            self.assertNotIn("calendly.com", body.lower())
        finally:
            settings.DEMO_VIDEO_URL = orig_demo_url
            settings.CALCOM_LINK = orig_cal_link

    def test_human_followup_tracker_targets_prospect_never_sender_inbox(self):
        """Verify HUMAN_GMAIL_SENT logs never overwrite To: with the user's own Gmail address."""
        from core.human_followup_tracker import human_followup_tracker

        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Test', 'Offer', 'ICP', 'active')"
        )
        cid = cur.lastrowid
        cur.execute(
            "INSERT INTO email_accounts (email, smtp_user, smtp_password, status) VALUES ('sender@gmail.com', 'sender@gmail.com', 'dummy', 'active')"
        )
        acc_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO leads (campaign_id, company_name, email, status, assigned_account_id, decision_maker, human_handoff, human_last_outbound_at)
            VALUES (?, 'Athens Plumbing', 'quotes@plumbinginfo.example', 'hot_deal_in_progress', ?, 'Owner', 1, datetime('now', '-55 hours'))
            """,
            (cid, acc_id),
        )
        lid = cur.lastrowid
        cur.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at, created_at) VALUES (?, ?, 'email', 'question for athens', 'hi', 1, 'sent', datetime('now', '-72 hours'), datetime('now', '-72 hours'))",
            (lid, acc_id),
        )
        cur.execute(
            "INSERT INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent) VALUES (?, '<m1>', 'liammorrison@telastudios.org', 'Re: question for athens', 'QUESTION')",
            (acc_id,),
        )
        cur.execute(
            "INSERT INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent) VALUES (?, '<m2>', 'sender@gmail.com', 'Re: question for athens', 'HUMAN_GMAIL_SENT')",
            (acc_id,),
        )
        conn.commit()
        conn.close()

        captured = []

        async def _fake_tg(txt):
            captured.append(txt)
            return True

        with patch("core.notifier.notifier.send_telegram_alert", side_effect=_fake_tg):
            res = asyncio.run(human_followup_tracker.check_and_notify_due_followups(respect_quiet_hours=False))

        self.assertEqual(res["notified"], 1)
        self.assertIn("liammorrison@telastudios.org", captured[0])
        self.assertNotIn("<b>To:</b> sender@gmail.com", captured[0])

    def test_notifier_no_localhost_and_telegram_4h_dedup(self):
        """Verify Telegram reply alerts omit localhost/Loom scripts and deduplicate identical alerts."""
        from core.notifier import notifier, _RECENT_TG_HASHES

        _RECENT_TG_HASHES.clear()
        orig_tok, orig_chat = settings.TELEGRAM_BOT_TOKEN, settings.TELEGRAM_CHAT_ID
        settings.TELEGRAM_BOT_TOKEN = "fake-token"
        settings.TELEGRAM_CHAT_ID = "12345"

        posted_texts = []

        class _FakeResp:
            status_code = 200
            text = "ok"

        class _FakeClient:
            def __init__(self, *a, **kw):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
            async def post(self, url, json=None):
                posted_texts.append((json or {}).get("text", ""))
                return _FakeResp()

        try:
            with patch("core.notifier.httpx.AsyncClient", _FakeClient):
                ok1 = asyncio.run(notifier.send_telegram_alert("Exact duplicate alert test"))
                ok2 = asyncio.run(notifier.send_telegram_alert("Exact duplicate alert test"))
                self.assertTrue(ok1)
                self.assertFalse(ok2)

                asyncio.run(
                    notifier.dispatch_hot_lead_alert(
                        company_name="Acme Restoration",
                        prospect_email="owner@acme.example",
                        intent="QUESTION",
                        prospect_reply="Can you send the demo?",
                        recommended_reply="Sure - here is the Loom.\n\n- Ansh",
                        inbox_email="sender@gmail.com",
                        dedup_key="unique_test_alert_1",
                        auto_replied=True,
                    )
                )
            joined = "\n".join(posted_texts)
            self.assertNotIn("localhost", joined.lower())
            self.assertNotIn("Custom Video Loom Cue", joined)
        finally:
            settings.TELEGRAM_BOT_TOKEN = orig_tok
            settings.TELEGRAM_CHAT_ID = orig_chat
            _RECENT_TG_HASHES.clear()

    def test_human_copywriter_signature_and_bad_brand_guards(self):
        """Verify human Ansh signature preservation, ASCII hyphen cleanup, and bad brand/SaaS filtering."""
        from core.clean_copywriter import sanitize_body, _safe_first_name, _safe_company_greeting
        from core.lead_replenisher import _is_relevant_trade_site, _is_generic_brand
        from core.sales_qa_gate import sales_qa_gate

        cleaned = sanitize_body("Hi there,\n\nJust checking—we handle missed‑call texts.\n\nWorth a quick look?")
        self.assertIn("Ansh", cleaned)
        self.assertNotIn("\u2014", cleaned)
        self.assertNotIn("\u2011", cleaned)

        self.assertEqual(_safe_first_name("Drypro", company_name="Dry Pro, LLC"), "")
        self.assertEqual(_safe_first_name("scottgray10", company_name="Jesus Saves Restoration"), "")
        self.assertEqual(_safe_first_name("Driven", company_name="Emergency Plumbing in Henderson"), "")
        self.assertEqual(_safe_company_greeting("› water"), "Hi there,")
        self.assertTrue(_is_generic_brand("› water"))
        self.assertFalse(_is_relevant_trade_site("ZipAppointments is the #1 B2B appointment setting SaaS platform", domain="zipappointments.com", title="ZipAppointments"))

        qa_bad = sales_qa_gate.grade_email("quick q", "Hi there,\n\nI can send a 1-minute plain-text walkthrough.\n\n- Ansh", step=1)
        self.assertFalse(qa_bad["passed"])

    def test_daily_rollover_wrapup_fires_once_for_unfinished_previous_pacific_day(self):
        """Verify unfinished previous Pacific day still emits a single Telegram summary after rollover."""
        from core.auto_scheduler import auto_scheduler, PACIFIC_TZ
        from database import get_system_state, set_system_state
        from datetime import datetime, timedelta, timezone

        today_pt = datetime.now(PACIFIC_TZ).date()
        prev_pt = today_pt - timedelta(days=1)
        prev_pt_str = prev_pt.isoformat()
        mid_prev_utc = (
            datetime(prev_pt.year, prev_pt.month, prev_pt.day, 12, 0, tzinfo=PACIFIC_TZ)
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
            .strftime("%Y-%m-%d %H:%M:%S")
        )

        conn = get_connection()
        cur = conn.cursor()
        cur.execute("INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Test', 'Offer', 'ICP', 'active')")
        cid = cur.lastrowid
        cur.execute("INSERT INTO email_accounts (email, smtp_user, smtp_password, status) VALUES ('sender@gmail.com', 'sender@gmail.com', 'dummy', 'active')")
        acc_id = cur.lastrowid
        cur.execute("INSERT INTO leads (campaign_id, company_name, email, status, assigned_account_id) VALUES (?, 'Test Co', 'owner@testco.example', 'contacted', ?)", (cid, acc_id))
        lid = cur.lastrowid
        cur.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'sent', 0, ?)", (lid, acc_id, mid_prev_utc))
        cur.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, sent_at) VALUES (?, ?, 'email', 'w', 'w', 1, 'sent', 1, ?)", (lid, acc_id, mid_prev_utc))
        conn.commit()
        conn.close()

        set_system_state("last_active_pt_date", prev_pt_str)
        set_system_state("last_daily_complete_pt_date", "")
        set_system_state("last_daily_wrapup_pt_date", "")

        sent_msgs = []

        async def _fake_tg(txt):
            sent_msgs.append(txt)
            return True

        with patch("core.notifier.notifier.send_telegram_alert", side_effect=_fake_tg):
            first = asyncio.run(auto_scheduler._maybe_send_yesterday_wrapup())
            second = asyncio.run(auto_scheduler._maybe_send_yesterday_wrapup())

        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(len(sent_msgs), 1)
        self.assertIn(f"Daily Work Summary ({prev_pt_str})", sent_msgs[0])
        self.assertIn("1</b> outreach email(s)", sent_msgs[0])
        self.assertEqual(get_system_state("last_daily_wrapup_pt_date", ""), prev_pt_str)
        self.assertEqual(get_system_state("last_active_pt_date", ""), today_pt.isoformat())

    def test_audience_custom_and_learned_peak_reply_windows(self):
        """Verify custom audience peak windows, learned campaign reply telemetry, and off-peak prioritization."""
        import json
        from datetime import datetime, timezone
        import zoneinfo
        from core.timezone_helper import (
            _LEARNED_WINDOWS_CACHE,
            evaluate_prospect_send_timing,
            learn_campaign_reply_windows,
            parse_custom_send_windows,
            should_hold_for_audience_peak,
        )

        _LEARNED_WINDOWS_CACHE.clear()
        # 1. Explicit strategy_json custom windows override defaults for any audience
        parsed = parse_custom_send_windows(json.dumps({"optimal_send_windows": [[10.0, 12.0], "15:30-17:15"]}))
        self.assertEqual(parsed, [(10.0, 12.0), (15.5, 17.25)])

        # 2. Campaign reply learner discovers prospect local reply peak (e.g. 13:00 EST -> 12.5-14.25 window)
        conn = get_connection()
        cur = conn.cursor()
        cur.execute("INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('SaaS Founders', 'AI Ops', 'B2B SaaS Startups', 'active')")
        cid = cur.lastrowid
        cur.execute("INSERT INTO email_accounts (email, smtp_user, smtp_password, status) VALUES ('s@gmail.com', 's@gmail.com', 'd', 'active')")
        acc_id = cur.lastrowid
        cur.execute("INSERT INTO leads (campaign_id, company_name, email, location, status, assigned_account_id) VALUES (?, 'Acme SaaS', 'ceo@acmesaas.example', 'New York, NY', 'replied', ?)", (cid, acc_id))
        cur.execute("INSERT INTO leads (campaign_id, company_name, email, location, status, assigned_account_id) VALUES (?, 'Beta SaaS', 'founder@betasaas.example', 'Boston, MA', 'hot_deal_in_progress', ?)", (cid, acc_id))

        mon_13_est_utc = datetime(2026, 12, 7, 13, 15, tzinfo=zoneinfo.ZoneInfo("America/New_York")).astimezone(timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
        cur.execute("INSERT INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent, processed_at) VALUES (?, '<r1>', 'ceo@acmesaas.example', 'Re: hi', 'MEETING_READY', ?)", (acc_id, mon_13_est_utc))
        cur.execute("INSERT INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent, processed_at) VALUES (?, '<r2>', 'founder@betasaas.example', 'Re: hi', 'QUESTION', ?)", (acc_id, mon_13_est_utc))
        conn.commit()
        conn.close()

        learned = learn_campaign_reply_windows(campaign_id=cid, min_replies=3)
        self.assertTrue(any(s <= 13.0 <= e for s, e in learned), f"Expected ~13:00 in learned windows, got {learned}")

        # 3. Standard Weekday 5 AM - Noon Local enforcement (post-noon holds, morning sends)
        mon_10_30_est = datetime(2026, 12, 7, 10, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"))
        with patch("core.timezone_helper.get_prospect_local_time", return_value=(mon_10_30_est, "America/New_York")):
            timing = evaluate_prospect_send_timing("Atlanta, GA", industry="Water Damage Restoration")
            self.assertEqual(timing["tier"], 2)
            self.assertTrue(timing["allowed"])

        mon_12_30_est = datetime(2026, 12, 7, 12, 30, tzinfo=zoneinfo.ZoneInfo("America/New_York"))
        with patch("core.timezone_helper.get_prospect_local_time", return_value=(mon_12_30_est, "America/New_York")):
            timing_noon = evaluate_prospect_send_timing("Atlanta, GA", industry="Water Damage Restoration")
            self.assertFalse(timing_noon["allowed"])
            self.assertEqual(timing_noon["tier"], 0)
            timing_custom = evaluate_prospect_send_timing("Atlanta, GA", industry="Water Damage Restoration", strategy_json=json.dumps({"optimal_send_windows": [[12.0, 14.0]]}))
            self.assertTrue(timing_custom["allowed"])
            self.assertEqual(timing_custom["tier"], 2)
        _LEARNED_WINDOWS_CACHE.clear()

    def test_daily_digest_accuracy_no_fake_booked_meetings_or_truncated_greeting(self):
        """Verify meeting_booked strictly tracks CALENDLY_BOOKED and reply previews skip bare greetings."""
        from core.notifier import notifier, RemoteNotifier

        # Bare greeting followed by substantive ask must strip the greeting line
        snippet = RemoteNotifier._clean_reply_preview("Hi Ansh,\n\nCould you share your phone number so we can discuss?")
        self.assertNotEqual(snippet.strip().lower(), "hi ansh,")
        self.assertIn("share your phone number", snippet)

        conn = get_connection()
        cur = conn.cursor()
        cur.execute("INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Restoration', 'Missed Call', 'Water Damage', 'active')")
        cid = cur.lastrowid
        cur.execute("INSERT INTO email_accounts (email, smtp_user, smtp_password, status) VALUES ('s1@gmail.com', 's1@gmail.com', 'd', 'active')")
        acc_id = cur.lastrowid
        # 1 legacy falsely-tagged 'meeting_booked' lead (0 CALENDLY_BOOKED rows), 1 completed_no_reply, 1 audited ready
        cur.execute("INSERT INTO leads (campaign_id, company_name, email, status, human_handoff, assigned_account_id) VALUES (?, 'Crawl Pros', 'ld@crawlpros.example', 'meeting_booked', 1, ?)", (cid, acc_id))
        l1 = cur.lastrowid
        cur.execute("INSERT INTO leads (campaign_id, company_name, email, status, assigned_account_id) VALUES (?, 'Old Lead', 'old@oldlead.example', 'completed_no_reply', ?)", (cid, acc_id))
        l2 = cur.lastrowid
        cur.execute("INSERT INTO leads (campaign_id, company_name, email, status, assigned_account_id) VALUES (?, 'Ready Audited', 'r@ready.example', 'audited', ?)", (cid, acc_id))
        l3 = cur.lastrowid
        cur.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, sent_at, reply_snippet) VALUES (?, ?, 'email', 'Re: question', 'b', 1, 'replied', 0, datetime('now'), ?)",
            (l1, acc_id, "Hi Ansh,\n\nCould you share your phone number so our GM can connect?"),
        )
        cur.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup) VALUES (?, ?, 'email', 'draft s', 'draft b', 1, 'drafted', 0)", (l3, acc_id))
        cur.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, sent_at) VALUES (?, ?, 'email', 's', 'b', 5, 'sent', 0, datetime('now'))", (l2, acc_id))
        cur.execute("INSERT INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent, processed_at) VALUES (?, '<m1>', 'ld@crawlpros.example', 'Re: question', 'MEETING_READY', datetime('now'))", (acc_id,))
        conn.commit()
        conn.close()

        summary = notifier.build_daily_digest_summary()
        self.assertEqual(summary["total_contacted"], 2)
        self.assertEqual(summary["discovered_ready"], 1)
        self.assertEqual(summary["meeting_booked"], 0)
        self.assertEqual(summary["active_handoffs"], 1)
        self.assertTrue(summary["hot_pipeline_leads"])
        rendered_preview = RemoteNotifier._clean_reply_preview(summary["hot_pipeline_leads"][0]["latest_reply"])
        self.assertIn("share your phone number", rendered_preview)

        sent_msgs = []
        async def _fake_tg(txt):
            sent_msgs.append(txt)
            return True
        with patch("core.notifier.notifier.send_telegram_alert", side_effect=_fake_tg):
            asyncio.run(notifier.send_daily_digest(summary))
        self.assertEqual(len(sent_msgs), 1)
        self.assertIn("Calendly Booked:", sent_msgs[0])
        self.assertIn("share your phone number", sent_msgs[0])
        self.assertNotIn("YC goal", sent_msgs[0])

    def test_search_poison_guard_and_url_cleanup(self):
        """Verify degraded Wikipedia batches are rejected and UTM parameters are stripped cleanly."""
        from scrapers.lead_discovery import filter_clean_serp_rows, is_poisoned_serp_batch, sanitize_website_url

        wiki_batch = [
            {"title": "Water - Wikipedia", "href": "https://en.wikipedia.org/wiki/Water", "body": ""},
            {"title": "Water | Definition", "href": "https://www.britannica.com/science/water", "body": ""},
            {"title": "WATER Definition", "href": "https://www.merriam-webster.com/dictionary/water", "body": ""},
            {"title": "ATEX Restoration", "href": "https://austinwaterdamage.com/", "body": ""},
        ]
        self.assertTrue(is_poisoned_serp_batch(wiki_batch))

        clean_batch = [
            {"title": "ATEX Restoration", "href": "https://austinwaterdamage.com/?utm_source=gbp&utm_medium=maps", "body": ""},
            {"title": "Total Restoration", "href": "https://trtexas.com/services/water?gclid=123&page=water", "body": ""},
            {"title": "Water - Wikipedia", "href": "https://en.wikipedia.org/wiki/Water", "body": ""},
        ]
        self.assertFalse(is_poisoned_serp_batch(clean_batch))
        filtered = filter_clean_serp_rows(clean_batch)
        self.assertEqual([r["href"] for r in filtered], [
            "https://austinwaterdamage.com/",
            "https://trtexas.com/services/water?page=water",
        ])
        self.assertEqual(sanitize_website_url("https://example.com/?utm_source=google&fbclid=xyz"), "https://example.com/")

    def test_hunter_drops_smtp_rejected_and_blocks_directory_or_placeholder_emails(self):
        """Verify SMTP 550 rejections drop even on-site emails and high-risk roles/directories are filtered."""
        from core.hunter_engine import score_email_confidence, search_domain
        from core.lead_replenisher import is_blocked_candidate_url, is_clean_lead_email, _is_relevant_trade_site

        self.assertFalse(is_clean_lead_email("yourname@apexrestoration.com", website_domain="apexrestoration.com"))
        self.assertFalse(is_clean_lead_email("assets@apexrestoration.woff2", website_domain="apexrestoration.com"))
        self.assertFalse(is_clean_lead_email("owner@jobber.com", website_domain="apexrestoration.com"))
        self.assertTrue(is_clean_lead_email("office@apexrestoration.com", website_domain="apexrestoration.com"))

        self.assertTrue(is_blocked_candidate_url("https://plumbinginformationsite.com/ga/athens-plumbing/"))
        self.assertTrue(is_blocked_candidate_url("https://www.instagram.com/someplumber/"))
        self.assertTrue(is_blocked_candidate_url("https://www.firstonsite.com/locations/"))
        self.assertFalse(_is_relevant_trade_site("Top 10 Best Plumbers in Dallas - Find local contractors and get free quotes from directory listings.", domain="bestplumbers.example"))

        dns_ok = {"domain": "apexrestoration.com", "mx_valid": True, "mx_host": "aspmx.l.google.com", "provider": "Google Workspace", "has_spf": True, "has_dmarc": True, "self_hosted_mx": False, "forwarding_mx": False}
        dns_basic = {"domain": "customshop.com", "mx_valid": True, "mx_host": "mail.customshop.com", "provider": "Custom SMTP", "has_spf": True, "has_dmarc": False, "self_hosted_mx": True, "forwarding_mx": False}
        _, st_unprobed, _ = score_email_confidence("john@apexrestoration.com", dns_ok, on_site=True, smtp_state="unprobed")
        self.assertEqual(st_unprobed, "likely_valid")  # Never 'verified' without SMTP RCPT
        conf_contact, st_contact, _ = score_email_confidence("contact@customshop.com", dns_basic, on_site=True, smtp_state="unprobed")
        self.assertEqual(st_contact, "risky_unverified")
        self.assertLessEqual(conf_contact, 55)

        fake_html = "<html><body>Contact us at dead@apexrestoration.com or mike@apexrestoration.com for 24/7 water damage restoration.</body></html>"

        class _Resp:
            status_code = 200
            text = fake_html

        class _FakeClient:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): pass
            async def get(self, *a, **kw): return _Resp()

        with patch("core.hunter_engine.httpx.AsyncClient", return_value=_FakeClient()), \
             patch("core.hunter_engine.inspect_domain_dns", return_value=dns_ok), \
             patch("core.hunter_engine._probe_smtp_candidates", return_value={
                 "verified_email": "mike@apexrestoration.com",
                 "verified_emails": ["mike@apexrestoration.com"],
                 "rejected_emails": ["dead@apexrestoration.com"],
                 "is_catch_all": False,
             }):
            res = asyncio.run(search_domain("https://apexrestoration.com"))
        found_emails = [e["email"] for e in res["emails"]]
        self.assertIn("mike@apexrestoration.com", found_emails)
        self.assertNotIn("dead@apexrestoration.com", found_emails)

    def test_imap_dsn_timeout_classified_dead_and_preflight_not_inflating_bounce_rate(self):
        """Verify exhausted IMAP DSN connection errors map to domain_dead and pre-flight stops mark filtered_invalid."""
        from core.delivery_recovery import classify_delivery_failure, handle_delivery_failure

        dsn = "The recipient server did not accept our requests to connect. The connection attempt timed out."
        self.assertEqual(classify_delivery_failure(dsn, via_imap=False)["category"], "transient_network")
        self.assertEqual(classify_delivery_failure(dsn, via_imap=True)["category"], "domain_dead")

        conn = get_connection()
        cur = conn.cursor()
        cur.execute("INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Restoration', 'Offer', 'ICP', 'active')")
        cid = cur.lastrowid
        cur.execute("INSERT INTO leads (campaign_id, company_name, email, status) VALUES (?, 'Dead MX Co', 'o@deadmx.invalid', 'ready_for_outreach')", (cid,))
        lid = cur.lastrowid
        cur.execute("INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status) VALUES (?, 'email', 's', 'b', 1, 'drafted')", (lid,))
        oid = cur.lastrowid
        conn.commit()
        conn.close()

        out = handle_delivery_failure(lid, oid, None, 1, "o@deadmx.invalid", "Pre-flight MX verification failed (dns_nxdomain).", is_preflight=True)
        self.assertEqual(out["lead_status"], "filtered_invalid")
        conn = get_connection()
        l_row = conn.execute("SELECT status FROM leads WHERE id = ?", (lid,)).fetchone()
        o_row = conn.execute("SELECT status FROM outreach WHERE id = ?", (oid,)).fetchone()
        conn.close()
        self.assertEqual(l_row["status"], "filtered_invalid")
        self.assertEqual(o_row["status"], "cancelled")

    def test_reply_courtesy_and_timezone_boundaries(self):
        """Verify positive short follow-up replies aren't killed as declines and timezone/industry boundaries are clean."""
        from core.reply_agent import reply_agent
        from core.timezone_helper import detect_industry_hint, resolve_prospect_timezone

        from core.clean_copywriter import _safe_company_greeting, _safe_first_name, sanitize_body
        self.assertEqual(detect_industry_hint("Barber Plumbing & Supply"), "plumbing")
        self.assertIsNone(detect_industry_hint("Barber Supply Co"))
        self.assertEqual(detect_industry_hint("Family Restaurant Group"), "restaurant")
        self.assertEqual(resolve_prospect_timezone("Honolulu, HI"), "Pacific/Honolulu")
        self.assertEqual(resolve_prospect_timezone("Austin TX"), "America/Chicago")
        self.assertEqual(_safe_first_name("Ghcsradmin", "Beaver Property Restoration"), "")
        self.assertEqual(_safe_company_greeting("Plumber Myrtle Beach SC"), "Hi there,")
        self.assertEqual(_safe_company_greeting("Plumbers of Greensboro"), "Hi there,")
        self.assertNotIn("plain-text walkthrough", sanitize_body("Hi there,\n\nI can send a 1-minute plain-text walkthrough.\n\n- Ansh").lower())

        conn = get_connection()
        cur = conn.cursor()
        cur.execute("INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Restoration', 'Offer', 'ICP', 'active')")
        cid = cur.lastrowid
        cur.execute("INSERT INTO email_accounts (email, smtp_user, smtp_password, status) VALUES ('s@gmail.com', 's@gmail.com', 'd', 'active')")
        acc_id = cur.lastrowid
        cur.execute("INSERT INTO leads (campaign_id, company_name, email, status, assigned_account_id) VALUES (?, 'Quick Dry', 'owner@quickdry.example', 'replied', ?)", (cid, acc_id))
        lid = cur.lastrowid
        cur.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at, reply_snippet) VALUES (?, ?, 'email', 'Re: hi', 'Here is a walkthrough for a local shop.', 99, 'replied', datetime('now'), 'Yes send it')", (lid, acc_id))
        conn.commit()
        conn.close()

        fake_llm_res = {
            "intent": "MEETING_READY",
            "is_hot_lead": True,
            "chosen_actions": ["NONE"],
            "recommended_response": "Sounds great, Tuesday at 10am works cleanly on our end.\n\n- Ansh",
            "reasoning": "Prospect agreed to meet Tuesday morning.",
        }
        with patch("core.reply_agent.llm.generate_json", return_value=fake_llm_res), \
             patch("core.feedback_loop.second_brain.get_second_brain_heuristics", return_value=""):
            res = asyncio.run(reply_agent.analyze_and_respond(lid, "Sounds good, Tuesday morning works", dry_run=True))
        self.assertEqual(res["intent"], "MEETING_READY")
        self.assertTrue(res["is_hot_lead"])

    def test_brand_name_sanitization_orphan_repair_and_http_routes(self):
        """Verify garbage brand/name blocking, quoted-header stripping, orphan healing, and HTTP routes."""
        from core.clean_copywriter import _safe_first_name, _safe_company_greeting, is_valid_company_brand
        from core.sales_qa_gate import sales_qa_gate
        from core.delivery_recovery import repair_orphaned_pipeline_leads
        from core.human_followup_tracker import human_followup_tracker
        from fastapi.testclient import TestClient
        import app as app_mod

        for bad_name in ("On", "Re", "Sent", "Thanks", "To", "Best", "Ghcsradmin"):
            self.assertEqual(_safe_first_name(bad_name), "", bad_name)
        for good_name in ("David", "Liam", "Al", "Dr. Maya"):
            self.assertTrue(bool(_safe_first_name(good_name)), good_name)

        for bad_co in ("Toilet", "(402", "water", "waco", "areas", "Grand", "Mass"):
            self.assertFalse(is_valid_company_brand(bad_co), bad_co)
            self.assertEqual(_safe_company_greeting(bad_co, ""), "Hi there,", bad_co)
            _, qa_body, _ = asyncio.run(
                sales_qa_gate.ensure_send_ready("question for crew", f"Hey {bad_co} team,\n\nHow do you catch missed calls?\n\n- Ansh", step=1, company_name=bad_co)
            )
            self.assertTrue(qa_body.startswith("Hi there,"), qa_body)

        for good_co in ("Dilling", "Dr. Steam", "Tan & Taz", "Classic Restoration"):
            self.assertTrue(is_valid_company_brand(good_co), good_co)

        conn = get_connection()
        cur = conn.cursor()
        cur.execute("INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Restoration', 'Offer', 'ICP', 'active')")
        cid = cur.lastrowid
        cur.execute("INSERT INTO leads (campaign_id, company_name, email, status) VALUES (?, 'Tan & Taz', 'info@tandtaz.example', 'ready_for_outreach')", (cid,))
        orph_id = cur.lastrowid
        cur.execute("INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status) VALUES (?, 'email', 's1', 'b1', 1, 'deferred')", (orph_id,))
        cur.execute("INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status) VALUES (?, 'email', 's2', '', 2, 'drafted')", (orph_id,))

        cur.execute("INSERT INTO email_accounts (email, smtp_user, smtp_password, status) VALUES ('h@gmail.com', 'h@gmail.com', 'd', 'active')")
        acc_id = cur.lastrowid
        cur.execute(
            "INSERT INTO leads (campaign_id, company_name, email, status, assigned_account_id, decision_maker, human_handoff, human_followup_count, human_last_outbound_at) "
            "VALUES (?, 'Crawl Pros', 'info@crawlpros.example', 'hot_deal_in_progress', ?, 'Owner', 1, 0, datetime('now', '-5 days'))",
            (cid, acc_id),
        )
        hf_lid = cur.lastrowid
        cur.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at, reply_snippet) "
            "VALUES (?, ?, 'email', 'after hours', '', 99, 'replied', datetime('now', '-5 days'), ?)",
            (hf_lid, acc_id, "Yes please show us\n\nThanks,\nOn Tue, Dec 8, 2026 Ansh wrote:\n> hi"),
        )
        conn.commit()
        conn.close()

        repaired = repair_orphaned_pipeline_leads()
        self.assertEqual(repaired, 1)
        conn = get_connection()
        step1_draft = conn.execute("SELECT status FROM outreach WHERE lead_id = ? AND sequence_step = 1 AND status = 'drafted'", (orph_id,)).fetchone()
        step2_left = conn.execute("SELECT status FROM outreach WHERE lead_id = ? AND sequence_step = 2 AND status = 'drafted'", (orph_id,)).fetchone()
        conn.close()
        self.assertIsNotNone(step1_draft)
        self.assertIsNone(step2_left)

        sent_alerts = []
        async def _fake_tg(msg):
            sent_alerts.append(msg)
            return True

        with patch("core.human_followup_tracker.datetime") as mock_hf_dt, \
             patch("core.notifier.notifier.send_telegram_alert", side_effect=_fake_tg):
            from datetime import datetime as _dt, timedelta as _td
            _shift_h0 = 8 if _dt.now().hour < 8 else 0
            mock_hf_dt.now.side_effect = lambda tz=None: _dt.now(tz) + _td(hours=_shift_h0)
            mock_hf_dt.fromisoformat.side_effect = _dt.fromisoformat
            hf_res = asyncio.run(human_followup_tracker.check_and_notify_due_followups())
        self.assertEqual(hf_res["notified"], 1)
        self.assertNotIn("Hey On", sent_alerts[0])

        with patch("core.auto_scheduler.auto_scheduler.start", lambda: None), \
             patch("core.auto_scheduler.auto_scheduler.stop", lambda: None):
            client = TestClient(app_mod.app)
            for path in ("/", "/chat", "/crm", "/followups", "/demo", "/api/scheduler/status", "/api/pool-stats", "/api/revops/executive-summary", "/api/second-brain/telemetry", "/api/campaigns"):
                resp = client.get(path)
                self.assertEqual(resp.status_code, 200, f"{path} -> {resp.status_code}")

    def test_universal_agency_and_job_search_isolation_zero_bleed(self):
        """Verify job_search & general_b2b campaigns isolate inboxes, timing, copy, followups, and replies with zero restoration bleed."""
        from core.campaign_profile import resolve_campaign_profile
        from core.account_pool import account_pool
        from core.clean_copywriter import generate_dynamic_touch1
        from core.sequence_manager import sequence_manager
        from core.reply_agent import reply_agent
        from core.timezone_helper import evaluate_prospect_send_timing
        from fastapi.testclient import TestClient
        import app as app_mod

        p_rest = resolve_campaign_profile(icp="US Water Damage Restoration", offer="24/7 Missed-Call SMS & Damage Photo")
        p_b2b = resolve_campaign_profile(icp="Shopify Plus DTC Brands", offer="Checkout speed optimization & CRO sprints")
        p_job = resolve_campaign_profile(icp="Seed AI engineering teams hiring interns", offer="Built Python & multi-agent systems end-to-end")

        self.assertEqual(p_rest["mode"], "missed_call_restoration")
        self.assertFalse(p_rest["allow_sundays"])
        self.assertEqual(p_rest["max_cold_touches"], 5)

        self.assertEqual(p_b2b["mode"], "general_b2b")
        self.assertFalse(p_b2b["allow_sundays"])
        self.assertEqual(p_b2b["max_cold_touches"], 5)

        self.assertEqual(p_job["mode"], "job_search")
        self.assertEqual(p_job["account_tag"], "career")
        self.assertEqual(p_job["max_cold_touches"], 3)
        self.assertTrue(p_job["allow_career_roles"])
        self.assertFalse(p_job["allow_sundays"])

        # Weekends only (Sat & Sun held across ALL campaign modes)
        from datetime import datetime
        sun_dt = datetime(2026, 12, 13, 10, 0, 0)  # Sunday morning
        sat_dt = datetime(2026, 12, 12, 10, 0, 0)  # Saturday morning
        with patch("core.timezone_helper.get_prospect_local_time", return_value=(sun_dt, "America/Los_Angeles")):
            self.assertFalse(evaluate_prospect_send_timing("San Francisco, CA", strategy_json='{"campaign_mode": "job_search"}')["allowed"])
            self.assertFalse(evaluate_prospect_send_timing("San Francisco, CA", strategy_json='{"campaign_mode": "missed_call_restoration"}')["allowed"])
        with patch("core.timezone_helper.get_prospect_local_time", return_value=(sat_dt, "America/Los_Angeles")):
            self.assertFalse(evaluate_prospect_send_timing("San Francisco, CA", strategy_json='{"campaign_mode": "missed_call_restoration"}')["allowed"])

        # Isolated account routing: career inbox strictly separated from general pool
        from database import add_email_account
        gen_id = add_email_account("gen@agency.com", "gen@agency.com", "pw", name="Ansh", is_warmup=0, account_tag="general")
        job_id = add_email_account("personal@gmail.com", "personal@gmail.com", "pw", name="Ansh", is_warmup=0, account_tag="career")
        conn = get_connection()
        conn.execute("UPDATE email_accounts SET created_at = datetime('now', '-2 days') WHERE id IN (?, ?)", (gen_id, job_id))
        conn.commit()
        conn.close()

        picked_gen = account_pool.get_next_available_account(min_cooldown_seconds=0)
        picked_job = account_pool.get_next_available_account(min_cooldown_seconds=0, account_tag="career", allow_shared_fallback=False)
        self.assertEqual(picked_gen["id"], gen_id)
        self.assertEqual(picked_job["id"], job_id)

        # Fallback Touch 1 + JIT Followup + Reply dry_run must NEVER bleed water damage restoration copy
        with patch("core.clean_copywriter.llm.generate_json", return_value={}):
            t1_job = asyncio.run(generate_dynamic_touch1(
                company_name="Acme AI Labs",
                city="San Francisco",
                decision_maker="Maya Chen",
                offer="Built autonomous Python systems & distributed backend APIs",
                icp="AI engineering teams hiring interns",
                campaign_mode="job_search",
            ))
            t1_b2b = asyncio.run(generate_dynamic_touch1(
                company_name="Glow Commerce",
                city="Austin",
                decision_maker="Alex Rivera",
                offer="Checkout conversion optimization for Shopify brands",
                icp="Shopify DTC Brands",
                campaign_mode="general_b2b",
            ))
        for res in (t1_job, t1_b2b):
            low_txt = (res["subject"] + "\n" + res["body"]).lower()
            for leaked in ("water damage", "homeowner", "damage photo", "restoration"):
                self.assertNotIn(leaked, low_txt)

        conn = get_connection()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO campaigns (name, offer_description, icp_description, target_location, status, strategy_json) "
            "VALUES ('AI Eng Internships', 'Built production Python & AI systems', 'AI Startups', 'San Francisco, CA', 'active', ?)",
            ('{"campaign_mode":"job_search","proof_url":"https://github.com/ansh","account_tag":"career"}',),
        )
        j_cid = cur.lastrowid
        cur.execute(
            "INSERT INTO leads (campaign_id, company_name, website, email, location, status, assigned_account_id) "
            "VALUES (?, 'Acme AI', 'https://acme.ai', 'maya@acme.ai', 'San Francisco, CA', 'replied', ?)",
            (j_cid, job_id),
        )
        j_lid = cur.lastrowid
        cur.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at, reply_snippet) "
            "VALUES (?, ?, 'email', 'acme ai team', 'Interested in interning.', 1, 'sent', datetime('now', '-3 days'), 'Can you send your GitHub?')",
            (j_lid, job_id),
        )
        conn.commit()
        conn.close()

        with patch("core.llm_client.llm.generate_json", return_value={}):
            fu_row = asyncio.run(sequence_manager.generate_just_in_time_followup(
                {
                    "id": j_lid,
                    "campaign_id": j_cid,
                    "company_name": "Acme AI",
                    "location": "San Francisco, CA",
                    "subject": "acme ai team",
                    "body": t1_job["body"],
                    "offer_description": "Built production Python & AI systems",
                    "icp_description": "AI Startups",
                    "strategy_json": '{"campaign_mode":"job_search"}',
                },
                step=2,
                cursor=None,
                conn=None,
            ))
        self.assertIsNotNone(fu_row)
        self.assertNotIn("homeowner", fu_row["body"].lower())
        self.assertNotIn("restoration", fu_row["body"].lower())

        fake_job_reply = {
            "intent": "QUESTION",
            "is_hot_lead": True,
            "chosen_actions": ["NONE"],
            "recommended_response": "Happy to share my GitHub here: https://github.com/ansh\n\nThanks,\nAnsh",
            "reasoning": "Candidate sharing requested GitHub link.",
        }
        with patch("core.reply_agent.llm.generate_json", return_value=fake_job_reply):
            rep_res = asyncio.run(reply_agent.analyze_and_respond(j_lid, "Sure, can you send your GitHub?", dry_run=True))
        self.assertEqual(rep_res["intent"], "QUESTION")
        self.assertEqual(rep_res["attachments"], [])

        # Verify campaign & account tag management HTTP routes work cleanly
        with patch("core.auto_scheduler.auto_scheduler.start", lambda: None), \
             patch("core.auto_scheduler.auto_scheduler.stop", lambda: None):
            client = TestClient(app_mod.app)
            r_list = client.get("/api/campaigns")
            self.assertEqual(r_list.status_code, 200)
            self.assertTrue(any(c["campaign_mode"] == "job_search" for c in r_list.json()["campaigns"]))
            r_tag = client.post(f"/api/accounts/{gen_id}/tag", json={"account_tag": "agency"})
            self.assertEqual(r_tag.status_code, 200)
            self.assertEqual(r_tag.json()["account_tag"], "agency")
            r_stat = client.post(f"/api/campaigns/{j_cid}/status", json={"status": "paused"})
            self.assertEqual(r_stat.status_code, 200)
            self.assertEqual(r_stat.json()["status"], "paused")

    def test_dehardcoded_sender_feedback_dealroom_and_scrapers(self):
        """Ensure custom sender_name, SecondBrainOS isolation, DealRoom, PainPointEngine, ProspectActions, and IntentHunter work cleanly for any niche."""
        from core.sales_qa_gate import sales_qa_gate
        from core.clean_copywriter import sanitize_body
        from core.feedback_loop import second_brain
        from core.ae_deal_room import ae_deal_room
        from core.prospect_actions import prospect_actions
        from auditor.pain_point_engine import audit_lead_pain_points
        from scrapers.intent_hunter import hunt_hiring_intent_leads
        from database import save_campaign, save_lead, get_connection

        # 1. Custom sender_name in QA gate and clean_copywriter never forces "- Ansh"
        body_clean = sanitize_body("Hi team,\n\nWe streamline CRO audits for Shopify stores.\n\nWorth a quick chat?", sender_name="Priya")
        self.assertIn("- Priya", body_clean.replace("Thanks,\nPriya", "- Priya").replace("Best,\nPriya", "- Priya"))
        self.assertNotIn("ansh", body_clean.lower())
        qa_s, qa_b, qa_r = asyncio.run(sales_qa_gate.ensure_send_ready(
            "cro audit note",
            "Hi team,\n\nWould sharing a brief teardown of your Shopify mobile checkout fit your roadmap?\n\n- Priya",
            step=1,
            company_name="Acme DTC",
            sender_name="Priya",
            mode="general_b2b",
            offer="CRO Audits",
            icp="Shopify Brands",
        ))
        self.assertTrue(qa_r["passed"], qa_r)
        self.assertIn("Priya", qa_b)
        self.assertNotIn("Ansh", qa_b)

        # 2. SecondBrainOS mode isolation blocks restoration memory from leaking into general_b2b / job_search
        conn = get_connection()
        try:
            for col_sql in (
                "ALTER TABLE second_brain_memory ADD COLUMN campaign_id INTEGER",
                "ALTER TABLE second_brain_memory ADD COLUMN campaign_mode TEXT DEFAULT 'missed_call_restoration'",
            ):
                try:
                    conn.execute(col_sql)
                except Exception:
                    pass
            conn.execute(
                "INSERT INTO second_brain_memory (category, content, campaign_mode) VALUES ('winning_hook', 'Ask about homeowner water damage photos on voicemail', 'missed_call_restoration')"
            )
            conn.execute(
                "INSERT INTO second_brain_memory (category, content, campaign_mode) VALUES ('winning_hook', 'Ask founders about Python agent latency bottlenecks', 'general_b2b')"
            )
            conn.commit()
        finally:
            conn.close()
        b2b_heur = second_brain.get_second_brain_heuristics(mode="general_b2b")
        self.assertIn("Python agent latency", b2b_heur)
        self.assertNotIn("water damage", b2b_heur.lower())

        # 3. PainPointEngine, DealRoom, and ProspectActions avoid restoration bleed on non-restoration leads
        with patch("auditor.pain_point_engine.llm.generate_json", return_value={}):
            aud = asyncio.run(audit_lead_pain_points("Acme SaaS", "https://acmesaas.io", {"load_seconds": 1.2, "markdown": ""}, offer="SOC2 Compliance Automation", icp="B2B SaaS"))
        self.assertNotIn("missed-call", " ".join(aud["identified_pain_points"]).lower())

        b2b_cid = save_campaign("SaaS Outreach", "SOC2 Compliance Automation", "Series A B2B SaaS", "United States", '{"campaign_mode":"general_b2b","sender_name":"Priya"}')
        b2b_lid = save_lead(b2b_cid, {"company_name": "Acme SaaS", "email": "ceo@acmesaas.io", "location": "Austin, TX", "website": "https://acmesaas.io"})
        ae_deal_room.ensure_pre_call_deal_brief(
            {"id": b2b_lid, "campaign_id": b2b_cid, "company_name": "Acme SaaS", "location": "Austin, TX", "website": "https://acmesaas.io"},
            "MEETING_READY",
            "Happy to chat Thursday at 2pm",
        )
        conn = get_connection()
        d_row = dict(conn.execute("SELECT * FROM dossiers WHERE lead_id = ?", (b2b_lid,)).fetchone())
        conn.close()
        self.assertNotIn("homeowner", d_row["conversation_openers"].lower())
        self.assertNotIn("$497", d_row["pricing_recommendation"])

        mock_res = prospect_actions.build_custom_intake_mockup({"id": b2b_lid, "campaign_id": b2b_cid, "company_name": "Acme SaaS", "location": "Austin, TX"})
        self.assertTrue(mock_res["success"])
        from pathlib import Path
        html_preview = Path(mock_res["attachment"]["path"]).read_text(encoding="utf-8")
        self.assertIn("SOC2 Compliance Automation", html_preview)
        self.assertNotIn("Burst Pipe", html_preview)

        # 4. IntentHunter runs cleanly without NameError and returns direct company sites
        fake_serp = [{"href": "https://acmeai.dev/careers", "title": "Acme AI - Founding Engineer", "body": "We are hiring a Python engineer"}]
        with patch("scrapers.intent_hunter.ddg_search_clean", return_value=fake_serp):
            h_leads = asyncio.run(hunt_hiring_intent_leads("Python Engineer", "San Francisco, CA", limit=4, mode="job_search"))
        self.assertTrue(any(h["website"] == "https://acmeai.dev" for h in h_leads))

    def test_multi_campaign_touch1_pool_isolation_and_linear_scaling(self):
        """Verify Touch 1 continues past exhausted/cooled pools to dispatch other campaigns, OOO respects max_cold_touches, and replenisher buffer scales with fleet size."""
        from database import add_email_account, save_campaign, save_lead, save_outreach, get_connection
        from core.account_pool import account_pool
        from core.sequence_manager import sequence_manager
        from core.reactivation_agent import reactivation_agent
        from core.auto_scheduler import auto_scheduler

        acc_career = add_email_account("me@gmail.com", "me@gmail.com", "pw", "smtp.gmail.com", 587, "Priya", is_warmup=0, daily_limit=30, account_tag="career")
        acc_b2b = add_email_account("outreach1@acmeops.com", "outreach1@acmeops.com", "pw", "smtp.gmail.com", 587, "Sam", is_warmup=0, daily_limit=35, account_tag="general")

        # Mark career account as exhausted (30 sent today), while general account is aged past soak and idle (0 sent today)
        c_job = save_campaign("Jobs Campaign", "Python & AI Systems Portfolio", "AI Startups", "San Francisco, CA", '{"campaign_mode":"job_search","account_tag":"career","strict_inbox_isolation":true,"sender_name":"Priya"}')
        c_b2b = save_campaign("Agency Campaign", "AI Workflow Automation", "B2B Agencies", "Austin, TX", '{"campaign_mode":"general_b2b","account_tag":"general","sender_name":"Sam"}')

        l_job = save_lead(c_job, {"company_name": "StarAI", "email": "founders@starai.dev", "location": "San Francisco, CA", "lead_score": 99.0})
        save_outreach(l_job, "email", "starai eng note", "Hi team,\n\nBuilt multi-agent Python tools.\n\nOpen to a chat?\n\n- Priya", step=1)
        l_b2b = save_lead(c_b2b, {"company_name": "NorthGrowth Co", "email": "alex@northgrowth.io", "location": "Austin, TX", "lead_score": 80.0})
        save_outreach(l_b2b, "email", "northgrowth workflow", "Hi Alex,\n\nWe help B2B agencies automate ops.\n\nWorth a quick example?\n\n- Sam", step=1)

        # Age accounts past 12h soak and exhaust career account Quota today (32 sends covers 30-32 variance) via synthetic sent rows
        conn = get_connection()
        conn.execute("UPDATE email_accounts SET created_at = datetime('now', '-2 days') WHERE id IN (?, ?)", (acc_career, acc_b2b))
        for _ in range(32):
            conn.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'sent', CURRENT_TIMESTAMP)", (l_job, acc_career))
        conn.commit()
        conn.close()
        account_pool.invalidate_cache()

        # General pool must still report remaining wait=0 / capacity=35
        self.assertEqual(account_pool.get_min_wait_for_available_account(account_tag="general"), 0.0)
        self.assertIsNone(account_pool.get_min_wait_for_available_account(account_tag="career", allow_shared_fallback=False))

        sent_calls = []
        async def _fake_send(to_email, subject, body, preferred_account_id=None, **kwargs):
            sent_calls.append((to_email, preferred_account_id, kwargs.get("account_tag")))
            return {"success": True, "account_id": preferred_account_id, "message_id": f"<m_{to_email}>"}

        async def _fake_poll(*a, **k):
            return {"new_replies_found": 0}

        # Mock business hours open & send_plain_email cleanly
        with patch("core.sequence_manager.evaluate_prospect_send_timing", return_value={"tier": 3, "in_window": True, "reason": "peak"}), \
             patch("core.sequence_manager.should_hold_for_audience_peak", return_value=(False, "peak")), \
             patch("core.safe_mailer.safe_mailer.send_plain_email", side_effect=_fake_send), \
             patch("core.safe_mailer.safe_mailer.wait_human_delay", return_value=None), \
             patch("core.imap_poller.imap_poller.poll_all_accounts", side_effect=_fake_poll):
            res = asyncio.run(sequence_manager.run_daily_outreach_cycle())

        # StarAI (career exhausted) MUST NOT block NorthGrowth Co (general active)!
        self.assertEqual(res["new_leads_contacted"], 1)
        self.assertEqual(len(sent_calls), 1)
        self.assertEqual(sent_calls[0][0], "alex@northgrowth.io")
        self.assertEqual(sent_calls[0][1], acc_b2b)

        # Verify Phase 3 OOO reactivation respects max_cold_touches=3 for job_search
        l_ooo = save_lead(c_job, {"company_name": "DoneAI", "email": "hr@doneai.dev"})
        conn = get_connection()
        conn.execute("UPDATE leads SET status = 'out_of_office' WHERE id = ?", (l_ooo,))
        conn.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 's', 'b', 3, 'sent', datetime('now', '-10 days'))", (l_ooo, acc_career))
        conn.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 're', 'ooo', 99, 'replied', datetime('now', '-8 days'))", (l_ooo, acc_career))
        conn.commit()
        conn.close()
        with patch("core.imap_poller.imap_poller.poll_all_accounts", side_effect=_fake_poll):
            asyncio.run(reactivation_agent.sweep_and_reactivate_leads())
        conn = get_connection()
        ooo_st = conn.execute("SELECT status FROM leads WHERE id = ?", (l_ooo,)).fetchone()["status"]
        conn.close()
        self.assertEqual(ooo_st, "out_of_office")  # 3 cold touches already completed for job_search

        # Verify AutoScheduler replenishment target scales linearly beyond old 500 cap for big inbox fleets
        conn = get_connection()
        for idx in range(25):
            conn.execute(
                "INSERT INTO email_accounts (email, smtp_user, smtp_password, smtp_host, smtp_port, display_name, is_warmup_enabled, daily_limit, status, account_tag, created_at) VALUES (?, ?, 'pw', 'smtp.gmail.com', 587, 'S', 0, 35, 'active', 'general', datetime('now', '-2 days'))",
                (f"scale{idx}@dom{idx}.com", f"scale{idx}@dom{idx}.com"),
            )
        conn.commit()
        conn.close()
        account_pool.invalidate_cache()
        captured_buffers = []
        async def _fake_ensure(campaign_id=7, min_buffer=20, batch_size=20):
            captured_buffers.append((campaign_id, min_buffer, batch_size))
            return {"added": 0}
        with patch("core.lead_replenisher.lead_replenisher.ensure_lead_buffer", side_effect=_fake_ensure):
            auto_scheduler._hours_since_state = lambda *a, **k: True
            asyncio.run(auto_scheduler._run_replenish_if_due("2026-12-13T18:00:00"))
        self.assertTrue(any(mb > 500 for _cid, mb, _bs in captured_buffers), captured_buffers)

    def test_scheduler_pacing_handoff_reset_and_reactivation_archival(self):
        """Verify active_accounts count, wave cooldown retry >300s, human handoff inbound reset+dedup clear, and 7d post-reactivation archival."""
        from datetime import datetime, timedelta
        from database import add_email_account, save_campaign, save_lead, set_system_state, get_connection
        from core.account_pool import account_pool
        from core.auto_scheduler import auto_scheduler
        from core.human_followup_tracker import human_followup_tracker, HUMAN_FOLLOWUP_INTERVALS_HOURS
        from core.imap_poller import imap_poller
        from core.notifier import notifier, _DISPATCHED_DEDUP_KEYS
        from core.reactivation_agent import reactivation_agent

        acc_act = add_email_account("act1@testdom.com", "act1@testdom.com", "pw", "smtp.gmail.com", 587, "Ansh", is_warmup=0, daily_limit=30)
        acc_bad = add_email_account("bad1@testdom.com", "bad1@testdom.com", "pw", "smtp.gmail.com", 587, "Ansh", is_warmup=0, daily_limit=30)
        conn = get_connection()
        conn.execute("UPDATE email_accounts SET created_at = datetime('now', '-2 days') WHERE id IN (?, ?)", (acc_act, acc_bad))
        conn.execute("UPDATE email_accounts SET status = 'auth_required' WHERE id = ?", (acc_bad,))
        conn.commit()
        conn.close()
        account_pool.invalidate_cache()

        st = auto_scheduler.get_status()
        self.assertEqual(st["active_accounts"], 1)
        self.assertEqual(st["total_accounts"], 2)

        # Verify should_run_today honors 1.25m wave pacing when _held_retry_until has just elapsed
        set_system_state("last_daily_cycle_run", (datetime.now() - timedelta(minutes=2)).isoformat())
        auto_scheduler._held_retry_until = datetime.now() - timedelta(seconds=5)
        self.assertTrue(auto_scheduler.should_run_today())

        # Verify trigger_cycle_now preserves >300s min_wait (e.g. 720s) instead of clamping to 300s
        auto_scheduler._is_running = False
        async def _fake_cycle():
            return {
                "followups_sent": 0,
                "new_leads_contacted": 0,
                "held_cooldown": 5,
                "effective_cooldown_seconds": 900,
                "remaining_daily_capacity": 20,
            }
        with patch("core.sequence_manager.sequence_manager.run_daily_outreach_cycle", side_effect=_fake_cycle), \
             patch("core.account_pool.account_pool.get_min_wait_for_available_account", return_value=720.0), \
             patch.object(auto_scheduler, "_run_autonomous_background_jobs", return_value=None):
            asyncio.run(auto_scheduler.trigger_cycle_now(trigger_source="test_wave"))
        self.assertIsNotNone(auto_scheduler._held_retry_until)
        rem_wait = (auto_scheduler._held_retry_until - datetime.now()).total_seconds()
        self.assertGreater(rem_wait, 650.0)
        auto_scheduler._held_retry_until = None

        # Verify human_handoff inbound reset + dedup clear allows a fresh 5-step follow-up cycle
        cid = save_campaign("Demo Camp", "Offer", "ICP", "Austin, TX")
        lid = save_lead(cid, {"company_name": "Acme Restoration", "email": "owner@acmerest.com", "location": "Austin, TX"})
        conn = get_connection()
        conn.execute(
            """
            UPDATE leads
            SET status = 'hot_deal_in_progress',
                human_handoff = 1,
                human_followup_count = 5,
                human_last_nudge_at = datetime('now', '-5 days'),
                human_last_outbound_at = datetime('now', '-5 days'),
                assigned_account_id = ?
            WHERE id = ?
            """,
            (acc_act, lid),
        )
        conn.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at, message_id) VALUES (?, ?, 'email', 'Re: workflow', 'hi', 1, 'sent', datetime('now', '-6 days'), '<orig-1>')",
            (lid, acc_act),
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS system_notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                channel TEXT NOT NULL,
                status TEXT DEFAULT 'unread',
                dedup_key TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "INSERT INTO system_notifications (title, message, channel, dedup_key) VALUES ('old', 'old', 'human_followup', ?)",
            (f"human_fup_{lid}_1",),
        )
        conn.commit()
        conn.close()
        _DISPATCHED_DEDUP_KEYS.add(f"human_fup_{lid}_1")

        # Simulate inbound reply on active human_handoff lead through imap_poller.poll_account logic
        fake_msg = {
            "mid": b"1",
            "folder": "INBOX",
            "from_email": "owner@acmerest.com",
            "from_name": "Owner",
            "subject": "Re: workflow",
            "body": "Sounds good, let us reconnect Thursday afternoon!",
            "message_id": "<inbound-turn-2>",
            "in_reply_to": "<orig-1>",
            "date": "Mon, 14 Dec 2026 10:00:00 +0000",
        }
        def _fake_exec(executor, func, *args):
            fut = asyncio.get_running_loop().create_future()
            fut.set_result(([fake_msg], []) if getattr(func, "__name__", "") == "sync_fetch" else None)
            return fut

        with patch("asyncio.BaseEventLoop.run_in_executor", side_effect=_fake_exec), \
             patch("core.notifier.notifier.dispatch_hot_lead_alert", return_value={"telegram_alert": True}):
            events = asyncio.run(imap_poller.poll_account({"id": acc_act, "email": "act1@testdom.com", "smtp_user": "act1@testdom.com", "smtp_host": "smtp.gmail.com", "smtp_password": "pw"}))

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["intent"], "HUMAN_HANDOFF")
        self.assertNotIn(f"human_fup_{lid}_1", _DISPATCHED_DEDUP_KEYS)

        conn = get_connection()
        lrow = dict(conn.execute("SELECT human_followup_count, human_last_nudge_at, human_last_outbound_at FROM leads WHERE id = ?", (lid,)).fetchone())
        sys_cnt = conn.execute("SELECT COUNT(*) FROM system_notifications WHERE dedup_key = ?", (f"human_fup_{lid}_1",)).fetchone()[0]
        conn.close()
        self.assertEqual(lrow["human_followup_count"], 0)
        self.assertIsNone(lrow["human_last_nudge_at"])
        self.assertIsNone(lrow["human_last_outbound_at"])
        self.assertEqual(sys_cnt, 0)

        # Immediately after inbound reply (0h elapsed), human_followup_tracker must wait 48h (not nudge prematurely)
        _shift_h = 8 if datetime.now().hour < 8 else 0
        _fake_now = lambda tz=None: datetime.now(tz) + timedelta(hours=_shift_h)
        with patch("core.human_followup_tracker.datetime") as mock_dt:
            mock_dt.now.side_effect = _fake_now
            mock_dt.fromisoformat.side_effect = datetime.fromisoformat
            hf_early = asyncio.run(human_followup_tracker.check_and_notify_due_followups())
        self.assertEqual(hf_early["notified"], 0)

        # Age inbound reply >= 48h and confirm step 1/5 fires fresh!
        conn = get_connection()
        conn.execute(
            "UPDATE outreach SET sent_at = datetime('now', ?), created_at = datetime('now', ?) WHERE lead_id = ? AND action_taken = 'HUMAN_HANDOFF_INBOUND'",
            (f"-{int(HUMAN_FOLLOWUP_INTERVALS_HOURS[1]) + 2} hours", f"-{int(HUMAN_FOLLOWUP_INTERVALS_HOURS[1]) + 2} hours", lid),
        )
        conn.commit()
        conn.close()
        with patch("core.human_followup_tracker.datetime") as mock_dt, \
             patch("core.notifier.notifier.send_telegram_alert", return_value=True):
            mock_dt.now.side_effect = _fake_now
            mock_dt.fromisoformat.side_effect = datetime.fromisoformat
            hf_due = asyncio.run(human_followup_tracker.check_and_notify_due_followups())
        self.assertEqual(hf_due["notified"], 1)

        # Verify Phase 4 archival: stale post-step-98 replied lead (>=7d silent) archives cleanly, while <7d stays open
        l_stale = save_lead(cid, {"company_name": "Stale Co", "email": "a@staleco.com"})
        l_recent = save_lead(cid, {"company_name": "Recent Co", "email": "b@recentco.com"})
        conn = get_connection()
        conn.execute("UPDATE leads SET status = 'replied', human_handoff = 0 WHERE id IN (?, ?)", (l_stale, l_recent))
        conn.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 'Re: s', 'check', 98, 'sent', datetime('now', '-8 days'))", (l_stale, acc_act))
        conn.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 'Re: r', 'check', 98, 'sent', datetime('now', '-5 days'))", (l_recent, acc_act))
        conn.commit()
        conn.close()

        async def _fake_poll_ok(*a, **k):
            return {"new_replies_found": 0}
        with patch("core.imap_poller.imap_poller.poll_all_accounts", side_effect=_fake_poll_ok):
            arch_res = asyncio.run(reactivation_agent.sweep_and_reactivate_leads())
        self.assertEqual(arch_res["archived_count"], 1)
        conn = get_connection()
        st_stale = conn.execute("SELECT status FROM leads WHERE id = ?", (l_stale,)).fetchone()["status"]
        st_rec = conn.execute("SELECT status FROM leads WHERE id = ?", (l_recent,)).fetchone()["status"]
        conn.close()
        self.assertEqual(st_stale, "completed_no_reply")
        self.assertEqual(st_rec, "replied")

        # Verify repaired imports, type hints, verify_email_sync (GENERIC_ROLE_PREFIXES), and send_telegram_alert dedup_key/dedup_hours
        import typing
        from config import settings
        from core import human_lead_finder, hunter_engine, imap_poller as ip_mod, lead_replenisher as lr_mod, orchestrator as orch_mod
        from core.notifier import _RECENT_TG_HASHES
        self.assertIn("return", typing.get_type_hints(auto_scheduler._get_active_campaign_ids))
        self.assertIn("existing_domains", typing.get_type_hints(lr_mod.search_google_maps_contractors))
        self.assertTrue(hasattr(ip_mod, "account_pool"))
        self.assertTrue(hasattr(human_lead_finder, "asyncio"))
        self.assertTrue(hasattr(orch_mod, "json"))

        ve_res = hunter_engine.verify_email_sync(
            "info@acme-test.org",
            domain_dns={"domain": "acme-test.org", "mx_valid": True, "mx_host": None, "provider": "Google Workspace", "has_spf": True, "has_dmarc": True},
        )
        self.assertEqual(ve_res["email"], "info@acme-test.org")

        _RECENT_TG_HASHES.clear()
        tg_posts = []
        class _FakeResp:
            status_code = 200
            text = "ok"
        class _FakeClient:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def post(self, url, json=None):
                tg_posts.append(json)
                return _FakeResp()
        with patch.object(settings, "TELEGRAM_BOT_TOKEN", "tok"), \
             patch.object(settings, "TELEGRAM_CHAT_ID", "chat"), \
             patch("httpx.AsyncClient", return_value=_FakeClient()):
            a1 = asyncio.run(notifier.send_telegram_alert("Auth failed 1", dedup_key="auth_req_999", dedup_hours=12))
            a2 = asyncio.run(notifier.send_telegram_alert("Auth failed 2 (different body)", dedup_key="auth_req_999", dedup_hours=12))
        self.assertTrue(a1)
        self.assertFalse(a2)
        self.assertEqual(len(tg_posts), 1)
        _RECENT_TG_HASHES.clear()

        # Verify helpdesk auto-ticket shield (Zendesk/Freshdesk) & deterministic Out-of-Office guard
        from core.reply_agent import is_helpdesk_auto_ack, is_out_of_office_reply
        from core.lead_replenisher import _score_lead_priority, is_clean_lead_email
        zd_body = "##- Please type your reply above this line -##\nYour request (69139) has been received and is being reviewed by our support staff."
        ooo_body = "Hello,\n\nThank for your email. I am traveling for business this week returning to the office on Thursday December 17th."
        self.assertTrue(is_helpdesk_auto_ack(zd_body, from_email="support@indianamold.zendesk.com", subject="Re: quick q"))
        self.assertFalse(is_helpdesk_auto_ack("Yes please show us", from_email="liam@plumbing.com", subject="Re: quick q"))
        self.assertTrue(is_out_of_office_reply(ooo_body, subject="Re: quick q"))
        self.assertFalse(is_out_of_office_reply("Yes please show us", subject="Re: quick q"))
        self.assertGreater(_score_lead_priority("john@acmerest.com", "John Doe"), _score_lead_priority("acmerest@gmail.com", "John Doe"))
        self.assertFalse(is_clean_lead_email("tickets@acmerest.com", website_domain="acmerest.com"))

        l_zd = save_lead(cid, {"company_name": "Indiana Mold Test", "email": "info@indianamoldtest.com"})
        conn = get_connection()
        conn.execute("UPDATE leads SET status = 'contacted', human_handoff = 0, assigned_account_id = ? WHERE id = ?", (acc_act, l_zd))
        conn.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at, message_id) VALUES (?, ?, 'email', 'quick q - indiana', 'hi', 1, 'sent', CURRENT_TIMESTAMP, '<zd-1>')", (l_zd, acc_act))
        conn.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status) VALUES (?, ?, 'email', 'Re: quick q - indiana', 'fu', 2, 'drafted')", (l_zd, acc_act))
        conn.commit()
        conn.close()

        zd_msg = {
            "mid": b"2",
            "folder": "INBOX",
            "from_email": "support@indianamoldtest.zendesk.com",
            "from_name": "Indiana Mold Test",
            "subject": "Re: quick q - indiana",
            "body": zd_body,
            "message_id": "<zd-ack-1>",
            "in_reply_to": "<zd-1>",
            "date": "Mon, 14 Dec 2026 11:00:00 +0000",
        }
        def _fake_exec_zd(executor, func, *args):
            fut = asyncio.get_running_loop().create_future()
            fut.set_result(([zd_msg], []) if getattr(func, "__name__", "") == "sync_fetch" else None)
            return fut

        hot_alerts = []
        async def _track_hot(*a, **k):
            hot_alerts.append(k)
            return {"telegram_alert": True}

        with patch("asyncio.BaseEventLoop.run_in_executor", side_effect=_fake_exec_zd), \
             patch("core.notifier.notifier.dispatch_hot_lead_alert", side_effect=_track_hot):
            zd_events = asyncio.run(imap_poller.poll_account({"id": acc_act, "email": "act1@testdom.com", "smtp_user": "act1@testdom.com", "smtp_host": "smtp.gmail.com", "smtp_password": "pw"}))

        self.assertEqual(zd_events, [])
        self.assertEqual(hot_alerts, [])
        conn = get_connection()
        zd_lead_row = dict(conn.execute("SELECT status, human_handoff FROM leads WHERE id = ?", (l_zd,)).fetchone())
        zd_drafts = conn.execute("SELECT COUNT(*) FROM outreach WHERE lead_id = ? AND status = 'drafted'", (l_zd,)).fetchone()[0]
        zd_pm = conn.execute("SELECT detected_intent FROM processed_inbox_messages WHERE message_id = '<zd-ack-1>'").fetchone()["detected_intent"]
        conn.close()
        self.assertEqual(zd_lead_row["status"], "completed_no_reply")
        self.assertEqual(zd_lead_row["human_handoff"], 0)
        self.assertEqual(zd_drafts, 0)
        self.assertEqual(zd_pm, "AUTO_TICKET_ACK")

    def test_reputation_shield_blocks_bounces_and_bad_leads(self):
        """Verify recipient policy blocks suppress immediately, lifetime block caps stop multi-step poisoning, unverified rescues don't re-bounce, and bad leads filter upfront."""
        from core.delivery_recovery import classify_delivery_failure, handle_delivery_failure, rescue_bounced_leads_batch
        from core.hunter_engine import score_email_confidence
        from core.lead_replenisher import _is_generic_brand, is_clean_lead_email
        from core.sequence_manager import sequence_manager

        # 1. Recipient forwarding/firewall/policy errors never classify as reroutable sender_blocked
        pol = classify_delivery_failure(
            "Diagnostic-Code: smtp;550 5.7.520 Access denied, Your organization does not allow external forwarding."
        )
        self.assertEqual(pol["category"], "recipient_hard_bounce")
        self.assertFalse(pol["should_rescue_alt_email"])

        mm = classify_delivery_failure("550 5.7.1 Rejected by Mimecast security policy")
        self.assertEqual(mm["category"], "recipient_hard_bounce")

        # 2. Unprobed domains lacking both SPF and DMARC cap at risky_unverified; %20/alert@/BBB/1-800boardup rejected upfront
        dns_no_auth = {"domain": "noauth.com", "mx_valid": True, "provider": "Custom", "has_spf": False, "has_dmarc": False}
        conf_na, st_na, _ = score_email_confidence("john@noauth.com", dns_no_auth, on_site=True, smtp_state="unprobed")
        self.assertEqual(st_na, "risky_unverified")
        self.assertLessEqual(conf_na, 62)
        self.assertFalse(is_clean_lead_email("%20info@fischerrestore.com"))
        self.assertFalse(is_clean_lead_email("alert@bionic.com"))
        self.assertFalse(is_clean_lead_email("info@1-800boardup.com"))
        self.assertTrue(_is_generic_brand("Better Business Bureau Website Program"))

        # 3. Lifetime block cap across steps stops multi-step retries & suppresses address
        conn = get_connection()
        cur = conn.cursor()
        cur.execute("INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Test', 'Offer', 'ICP', 'active')")
        cid = cur.lastrowid
        cur.execute("INSERT INTO email_accounts (email, smtp_user, smtp_password, status, is_warmup_enabled, created_at) VALUES ('s1@gmail.com', 's1@gmail.com', 'pw', 'active', 0, datetime('now', '-5 days'))")
        acc1 = cur.lastrowid
        cur.execute("INSERT INTO leads (campaign_id, company_name, website, email, status, assigned_account_id) VALUES (?, 'Blocked Co', 'https://blockedco.com', 'owner@blockedco.com', 'contacted', ?)", (cid, acc1))
        lid_b = cur.lastrowid
        # Historical step-1 block + current step-2 block => lifetime blocks = 2 => must stop & suppress!
        cur.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status) VALUES (?, ?, 'email', 'q', 'b', 1, 'blocked')", (lid_b, acc1))
        cur.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status) VALUES (?, ?, 'email', 'Re: q', 'b2', 2, 'sent')", (lid_b, acc1))
        oid_b2 = cur.lastrowid

        # Also seed a previously bounced lead still erroneously left in 'ready_for_outreach' + drafted step 1 -> sequence_manager must skip it
        cur.execute("INSERT INTO leads (campaign_id, company_name, website, email, status) VALUES (?, 'Zomb Co', 'https://zombco.com', 'dead@zombco.com', 'ready_for_outreach')", (cid,))
        lid_z = cur.lastrowid
        cur.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status) VALUES (?, ?, 'email', 'q', 'hi', 1, 'bounced')", (lid_z, acc1))
        cur.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status) VALUES (?, ?, 'email', 'q', 'hi2', 1, 'drafted')", (lid_z, acc1))

        # Seed bounced lead whose domain only returns an unverified 'likely_valid' site email -> rescue must skip it
        cur.execute("INSERT INTO leads (campaign_id, company_name, website, email, status) VALUES (?, 'Unver Rescue Co', 'https://unverrescue.com', 'old@unverrescue.com', 'bounced')", (cid,))
        lid_r = cur.lastrowid
        conn.commit()
        conn.close()

        res_blk = handle_delivery_failure(
            lid_b, oid_b2, acc1, 2, "owner@blockedco.com",
            "https://support.google.com/mail/answer/69585", via_imap=True
        )
        self.assertFalse(res_blk["rerouted"])
        self.assertTrue(is_email_suppressed("owner@blockedco.com"))

        async def _fake_sd(site, full_name=""):
            return {
                "domain": "unverrescue.com",
                "mx_valid": True,
                "emails": [{"email": "guess@unverrescue.com", "source": "website", "confidence": 80, "status": "likely_valid", "signals": []}],
            }
        with patch("core.hunter_engine.search_domain", side_effect=_fake_sd), \
             patch("core.lead_replenisher.verify_mx_detailed", return_value={"valid": True, "state": "valid", "reason": "ok"}):
            r_unver = asyncio.run(rescue_bounced_leads_batch(max_leads=5))
        self.assertEqual(r_unver["rescued"], 0)

        sent_to = []
        async def _fake_send(to_email, **kw):
            sent_to.append(to_email)
            return {"success": True, "account_id": acc1, "message_id": "<x>"}
        async def _fake_poll(*a, **k):
            return {"new_replies_found": 0}
        with patch("core.sequence_manager.evaluate_prospect_send_timing", return_value={"tier": 3, "in_window": True, "reason": "peak"}), \
             patch("core.sequence_manager.should_hold_for_audience_peak", return_value=(False, "peak")), \
             patch("core.safe_mailer.safe_mailer.send_plain_email", side_effect=_fake_send), \
             patch("core.safe_mailer.safe_mailer.wait_human_delay", return_value=None), \
             patch("core.imap_poller.imap_poller.poll_all_accounts", side_effect=_fake_poll):
            res_cd = asyncio.run(sequence_manager.run_daily_outreach_cycle())
        self.assertNotIn("dead@zombco.com", sent_to)
        self.assertNotIn("owner@blockedco.com", sent_to)
        self.assertEqual(res_cd["effective_cooldown_seconds"], 600)
        self.assertTrue(_is_generic_brand("blog"))

    def test_hunter_redos_guard_and_multiphone_missed_call_delivery(self):
        """Verify extract_emails_from_html stays sub-second on adversarial whitespace/dots and multi-phone missed-call intake alerts cleanly."""
        import json
        import tempfile
        import time
        from pathlib import Path
        from core.hunter_engine import extract_emails_from_html

        adversarial = (
            "<div>" + (" " * 80 + "call at 10.20.30.40 " * 5 + "<span>foo</span>\n") * 250
            + "Reach mike [at] testplumb [dot] com today.</div>"
        )
        t0 = time.monotonic()
        emails = extract_emails_from_html(adversarial, domain_filter="testplumb.com")
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertIn("mike@testplumb.com", emails)

        if not Path("service_delivery/emergency_intake_app.py").exists():
            return

        from fastapi.testclient import TestClient
        import service_delivery.emergency_intake_app as intake_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_clients = Path(tmpdir) / "clients.json"
            tmp_clients.write_text(
                json.dumps(
                    {
                        "multi-shop": {
                            "slug": "multi-shop",
                            "company_name": "Multi Phone Plumbing",
                            "contractor_cell": "+17065550101, (706) 555-0102",
                            "email": "dispatch1@multishop.example, dispatch2@multishop.example",
                            "status": "active",
                        }
                    }
                ),
                encoding="utf-8",
            )
            client_http = TestClient(intake_mod.app)
            sms_sent = []
            emails_sent = []

            async def _fake_sms(to_num, body_txt, from_number=""):
                sms_sent.append((to_num, body_txt))
                return True

            async def _fake_mail(to_email, **kw):
                emails_sent.append(to_email)
                return {"success": True}

            intake_mod._RECENT_MISSED_CALL_SMS.clear()
            tg_alerts = []

            async def _fake_tg_alert(msg, **kw):
                tg_alerts.append(msg)
                return True

            with patch.object(intake_mod, "CLIENTS_FILE", tmp_clients), \
                 patch.object(intake_mod, "_send_twilio_sms", side_effect=_fake_sms), \
                 patch("core.safe_mailer.safe_mailer.send_plain_email", side_effect=_fake_mail), \
                 patch("core.notifier.notifier.send_telegram_alert", side_effect=_fake_tg_alert):
                # 1. Simul-ring TwiML emits both company phones
                r_dial = client_http.post("/webhook/twilio/voice/multi-shop", data={"From": "+17065559999"})
                self.assertEqual(r_dial.status_code, 200)
                self.assertIn("<Number>+17065550101</Number>", r_dial.text)
                self.assertIn("<Number>+17065550102</Number>", r_dial.text)

                # 2. Direct conditional-forwarded missed-call mode texts caller once without <Dial> loop
                r_miss = client_http.post("/webhook/twilio/voice/multi-shop?mode=missed", data={"From": "(706) 555-8888"})
                self.assertEqual(r_miss.status_code, 200)
                self.assertNotIn("<Dial", r_miss.text)
                self.assertTrue(any(p == "(706) 555-8888" and "/intake/multi-shop" in b for p, b in sms_sent))

                # 3. Form submission notifies ALL configured on-call phones and dispatch emails
                sms_sent.clear()
                r_sub = client_http.post(
                    "/api/intake/submit/multi-shop",
                    data={
                        "phone": "(706) 555-8888",
                        "address": "100 Main St, Athens, GA",
                        "water_source": "Burst Pipe / Plumbing Leak",
                    },
                )
                self.assertEqual(r_sub.status_code, 200)
                sent_nums = [p for p, _ in sms_sent]
                self.assertIn("+17065550101", sent_nums)
                self.assertIn("(706) 555-0102", sent_nums)
                self.assertEqual(sorted(emails_sent), ["dispatch1@multishop.example", "dispatch2@multishop.example"])
                self.assertEqual(len(tg_alerts), 1)
                self.assertIn("Multi Phone Plumbing", tg_alerts[0])

    def test_peer_warmup_exact_reply_dedup_and_active_day_priority(self):
        """Ensure peer warmup never infinitely re-replies to >48h threads, respects active Days 1-7, and picks reply-ready partners."""
        from core.peer_warmup_engine import peer_warmup_engine

        conn = get_connection()
        cur = conn.cursor()
        # Account A: created 25 calendar days ago, only 2 active sending days -> MUST still be in Days 1-7 priority!
        cur.execute(
            "INSERT INTO email_accounts (email, smtp_user, smtp_password, status, is_warmup_enabled, created_at, first_send_date) "
            "VALUES ('newbie@example.com', 'newbie@example.com', '', 'active', 1, datetime('now', '-25 days'), date('now', '-25 days'))"
        )
        acc_new = cur.lastrowid
        # Account B: aged receiver with existing capacity
        cur.execute(
            "INSERT INTO email_accounts (email, smtp_user, smtp_password, status, is_warmup_enabled, created_at) "
            "VALUES ('aged_rx@example.com', 'aged_rx@example.com', '', 'active', 0, datetime('now', '-40 days'))"
        )
        acc_rx = cur.lastrowid
        # Account C: capped today at 6 warmup sends -> round should pick B organically (lowest load < 6), even though Days 1-7 priority allows up to 15!
        cur.execute(
            "INSERT INTO email_accounts (email, smtp_user, smtp_password, status, is_warmup_enabled, created_at) "
            "VALUES ('capped_rx@example.com', 'capped_rx@example.com', '', 'active', 0, datetime('now', '-40 days'))"
        )
        acc_capped = cur.lastrowid
        for i in range(6):
            cur.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, sent_at) "
                "VALUES (NULL, ?, 'email', ?, 'b', 0, 'sent', 1, CURRENT_TIMESTAMP)",
                (acc_capped, f"Re: topic {i}"),
            )
        conn.commit()
        conn.close()

        self.assertTrue(peer_warmup_engine.is_in_first_7_days("newbie@example.com"))

        # Simulate B replying once to message_id '<msg-101@example.com>' -> second check must be blocked forever (even >48h later)
        peer_warmup_engine._record_warmup_send(
            acc_rx,
            "Re: deck feedback",
            "Looks great",
            "newbie@example.com",
            message_id="<rep-101@example.com>",
            in_reply_to="<msg-101@example.com>",
        )
        self.assertTrue(
            peer_warmup_engine._has_already_replied(acc_rx, "<msg-101@example.com>", "deck feedback")
        )
        # A brand-new email with a different Message-ID on a later day MUST still be eligible for 1 reply!
        self.assertFalse(
            peer_warmup_engine._has_already_replied(
                acc_rx,
                "<msg-999@example.com>",
                "deck feedback",
                msg_utc_str="2099-01-01 00:00:00",
            )
        )

        # Round must pick 'aged_rx@example.com' (reply-ready) rather than 'capped_rx@example.com'
        chosen = []
        async def _fake_send(sender_acc, receiver_email, subject, body, in_reply_to=None):
            chosen.append(receiver_email)
            return True
        with patch.object(peer_warmup_engine, "_send_warmup_email", side_effect=_fake_send):
            res = asyncio.run(peer_warmup_engine.execute_p2p_warmup_round())
        self.assertEqual(res["warmup_emails_sent"], 1)
        self.assertEqual(chosen, ["aged_rx@example.com"])

    def test_min30_warmed_capacity_and_buyer_intent_prioritization(self):
        """Healthy aged/warmed accounts get 30-32/day; non-trade/doorway filters and upfront buyer-intent pass work."""
        from datetime import datetime, timedelta, timezone
        from core.lead_replenisher import (
            _is_relevant_trade_site,
            _score_lead_priority,
            is_doorway_slug_str,
            lead_replenisher,
        )

        conn = get_connection()
        cur = conn.cursor()
        # 1) Healthy aged account (is_warmup_enabled=0) with nominal daily_limit=30 -> >= 30 (30-32)
        cur.execute(
            """
            INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, created_at)
            VALUES ('aged30@example.com', 'Aged 30', 'aged30@example.com', 'pwd', 30, 0, 'active', '2026-01-01 00:00:00')
            """
        )
        aged_id = cur.lastrowid

        # 2) Matured fast-aged account (is_warmup_enabled=2, >14 active days) -> >= 30 (30-32)
        cur.execute(
            """
            INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, created_at)
            VALUES ('fast30@example.com', 'Fast 30', 'fast30@example.com', 'pwd', 30, 2, 'active', '2026-01-01 00:00:00')
            """
        )
        fast_id = cur.lastrowid

        # 3) Matured standard account (is_warmup_enabled=1, >28 active days, clean 7d) -> >= 30 (30-32)
        cur.execute(
            """
            INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, created_at)
            VALUES ('warm30@example.com', 'Warm 30', 'warm30@example.com', 'pwd', 30, 1, 'active', '2026-01-01 00:00:00')
            """
        )
        warm_id = cur.lastrowid

        from database import save_lead
        cur.execute(
            """
            INSERT OR REPLACE INTO campaigns (id, name, offer_description, icp_description, target_location, status)
            VALUES (7, '24/7 Revenue Rescue', 'Missed call capture', 'Water damage restoration', 'Athens, GA', 'active')
            """
        )
        conn.commit()
        dummy_lead_id = save_lead(7, {"company_name": "History Dummy", "email": "hist@dummy.example"})

        now_utc = datetime.now(timezone.utc)
        for acc_id, days in ((fast_id, 16), (warm_id, 30)):
            for d in range(1, days + 1):
                sent_ts = (now_utc - timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")
                cur.execute(
                    "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'sent', ?)",
                    (dummy_lead_id, acc_id, sent_ts),
                )
        # 1 minor historical bounce out of ~30 sends must NOT demote a graduated Day-29+ inbox below 30/day
        cur.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'bounced', ?)",
            (dummy_lead_id, warm_id, (now_utc - timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S")),
        )
        # Still-warming account (Day 10, warmup_mode=1) stays on ramp (< 30) until it finishes Day 28
        cur.execute(
            """
            INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, created_at)
            VALUES ('ramping@example.com', 'Ramping', 'ramping@example.com', 'pwd', 30, 1, 'active', '2026-01-01 00:00:00')
            """
        )
        ramp_id = cur.lastrowid
        for d in range(1, 10):
            cur.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'sent', ?)",
                (dummy_lead_id, ramp_id, (now_utc - timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")),
            )
        conn.commit()

        cur.execute("SELECT * FROM email_accounts WHERE id IN (?, ?, ?)", (aged_id, fast_id, warm_id))
        accounts = [dict(r) for r in cur.fetchall()]
        ramp_acc = dict(cur.execute("SELECT * FROM email_accounts WHERE id = ?", (ramp_id,)).fetchone())
        conn.close()

        for acc in accounts:
            limit = account_pool.calculate_effective_limit(acc)
            self.assertGreaterEqual(limit, 30, f"Expected >=30 for {acc['email']}, got {limit}")
            self.assertLessEqual(limit, 32, f"Expected <=32 for {acc['email']}, got {limit}")
        self.assertLess(account_pool.calculate_effective_limit(ramp_acc), 30)

        # Verify doorway & roofer exclusions and buyer-intent scoring prioritization
        self.assertTrue(is_doorway_slug_str("sumppumprepairlafayette"))
        self.assertFalse(
            _is_relevant_trade_site(
                "Moonshot Roofing provides residential roof repair, siding and gutters, and storm damage inspection services for homeowners.",
                domain="moonshotroofing.com",
                title="Moonshot Roofing",
            )
        )
        high_intent_score = _score_lead_priority(
            "tyler@fcrestore.com",
            "Tyler Lee",
            "Missed-call review friction during 24/7 emergency dispatch",
            source="buying_signal",
            phone="706-555-1234",
        )
        generic_score = _score_lead_priority("info@generic.com", "Owner", "", source="web_serp")
        custom_no_intent = _score_lead_priority("dan@customrestoration.com", "Owner", "", source="web_serp")
        self.assertGreater(high_intent_score, generic_score)
        self.assertGreater(high_intent_score, custom_no_intent)

        # Verify replenish_leads runs upfront buyer-intent hunting before metro SERP loops
        async def _fake_buying_signals(*args, **kwargs):
            return [
                {
                    "website": "https://acmerestorationga.com",
                    "company_name": "Acme Restoration",
                    "intent_signal": "24/7 emergency water extraction & missed-call response",
                    "source": "buying_signal",
                }
            ]

        async def _fake_empty(*args, **kwargs):
            return []

        async def _fake_fetch(url, *args, **kwargs):
            return {
                "reachable": True,
                "rejected_icp": False,
                "email": "tyler@acmerestorationga.com",
                "email_on_site": True,
                "decision_maker": "Tyler Reed",
                "company_name": "Acme Restoration",
                "phone": "706-555-0199",
                "pitch_angle": "24/7 emergency dispatch",
                "domain_pattern": "{first}@acmerestorationga.com",
            }

        async def _fake_t1(*args, **kwargs):
            return {"subject": "quick question", "body": "Saw your 24/7 line in Athens.", "angle_tag": "missed_call"}

        with patch("scrapers.buying_signal_hunter.hunt_buying_signal_leads", side_effect=_fake_buying_signals) as mock_bs, \
             patch("scrapers.intent_hunter.hunt_hiring_intent_leads", side_effect=_fake_empty), \
             patch("scrapers.social_bio_hunter.hunt_social_bio_leads", side_effect=_fake_empty), \
             patch("scrapers.lead_discovery.search_osm_leads", side_effect=_fake_empty), \
             patch("core.lead_replenisher._ddg_search", side_effect=_fake_empty), \
             patch("core.lead_replenisher.fetch_site_details", side_effect=_fake_fetch), \
             patch("core.hunter_engine.verify_email_sync", return_value={"valid": True, "mx_valid": True, "confidence": 96, "status": "verified", "high_bounce_risk": False}), \
             patch("core.clean_copywriter.generate_dynamic_touch1", side_effect=_fake_t1):
            res = asyncio.run(lead_replenisher.replenish_leads(campaign_id=7, target_count=1))

        self.assertGreaterEqual(mock_bs.call_count, 1)
        self.assertEqual(res["added"], 1)

    def test_telegram_dot_controls_approvals_memory_and_bottrap_filter(self):
        """Verify two-way Telegram Dot auth, inline approvals, background goals, memory, API routes, and spam SERP rejection."""
        from fastapi.testclient import TestClient
        from app import app
        from database import (
            add_email_account,
            get_dot_memories,
            get_kill_switch_status,
            get_recent_agent_goals,
            save_campaign,
        )
        from scrapers.lead_discovery import is_poisoned_serp_batch
        from core.telegram_dot import telegram_dot

        # 1) SERP poison guard catches Indian e-commerce/gov spam and single-domain bot traps
        self.assertTrue(is_poisoned_serp_batch([
            {"href": "https://www.meesho.com/"},
            {"href": "https://supplier.meesho.com/panel"},
            {"href": "https://pmsuryaghar.gov.in/"},
        ]))
        self.assertTrue(is_poisoned_serp_batch([
            {"href": "https://www.youtube.com/"},
            {"href": "https://music.youtube.com/"},
            {"href": "https://studio.youtube.com/"},
            {"href": "https://kids.youtube.com/"},
        ]))
        self.assertFalse(is_poisoned_serp_batch([
            {"href": "https://miami-restoration.com/"},
            {"href": "https://restorationdoctorfl.com/"},
            {"href": "https://vice-restoration.com/"},
            {"href": "https://caldercorestoration.com/"},
        ]))

        # Seed active campaign + account + Dot auth chat
        cid = save_campaign("Water Damage", "24/7 Missed Call Capture", "Water damage restoration", "United States", "{}")
        add_email_account("dot1@gmail.com", "dot1@gmail.com", "pw", "smtp.gmail.com", 587, "Ansh", is_warmup=0, daily_limit=30)
        conn = get_connection()
        conn.execute("UPDATE email_accounts SET created_at = '2026-01-01 00:00:00'")
        conn.commit()
        conn.close()
        account_pool.invalidate_cache()

        sent_msgs = []
        async def _fake_tg_send(chat_id, text, reply_markup=None):
            sent_msgs.append({"chat_id": str(chat_id), "text": text, "reply_markup": reply_markup})
            return True

        async def _fake_replenish(campaign_id=cid, target_count=15):
            return {"added": 6, "metros_searched": ["Miami, FL"], "total_reservoir": 6}

        async def _fake_strategy(offer="", icp="", location=""):
            return {"target_category": "Plumbing Outreach", "search_queries": ["emergency plumber Austin TX"]}

        async def _run_dot_flow():
            # Unauthorized user must be ignored completely
            await telegram_dot.process_update({
                "update_id": 100,
                "message": {"chat": {"id": "999999"}, "from": {"id": "999999"}, "text": "/status"},
            })
            self.assertEqual(len(sent_msgs), 0)

            # Authorized /status and /accounts respond with live metrics
            await telegram_dot.process_update({
                "update_id": 101,
                "message": {"chat": {"id": "-5349702038"}, "from": {"id": "1782280471"}, "text": "/status"},
            })
            self.assertIn("Personal Dot Status", sent_msgs[-1]["text"])
            self.assertIn("30", sent_msgs[-1]["text"])

            await telegram_dot.process_update({
                "update_id": 102,
                "message": {"chat": {"id": "-5349702038"}, "from": {"id": "1782280471"}, "text": "/accounts"},
            })
            self.assertIn("dot1@gmail.com", sent_msgs[-1]["text"])

            # /remember persists rule in dot_memory
            await telegram_dot.process_update({
                "update_id": 103,
                "message": {"chat": {"id": "-5349702038"}, "from": {"id": "1782280471"}, "text": "/remember Never pitch roofers"},
            })
            self.assertTrue(any("Never pitch roofers" in m["value"] for m in get_dot_memories()))

            # /pause stages an inline approval instead of blindly flipping kill switch
            self.assertFalse(get_kill_switch_status())
            await telegram_dot.process_update({
                "update_id": 104,
                "message": {"chat": {"id": "-5349702038"}, "from": {"id": "1782280471"}, "text": "/pause"},
            })
            self.assertFalse(get_kill_switch_status())
            cb_data = sent_msgs[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            self.assertTrue(cb_data.startswith("approve:"))

            # Pressing inline ✅ Approve flips kill switch
            await telegram_dot.process_update({
                "update_id": 105,
                "callback_query": {"id": "cb1", "from": {"id": "1782280471"}, "data": cb_data, "message": {"chat": {"id": "-5349702038"}}},
            })
            self.assertTrue(get_kill_switch_status())

            # Natural language "find 15 leads in Miami" spawns background goal & notifies on completion
            await telegram_dot.process_update({
                "update_id": 106,
                "message": {"chat": {"id": "-5349702038"}, "from": {"id": "1782280471"}, "text": "find 15 leads in Miami"},
            })
            if telegram_dot._background_tasks:
                await asyncio.gather(*list(telegram_dot._background_tasks))
            goals = get_recent_agent_goals(limit=5)
            self.assertEqual(goals[0]["status"], "completed")
            self.assertIn("Added 6 new verified leads", goals[0]["result_summary"])

            # /new_campaign plans strategy & awaits approval button
            await telegram_dot.process_update({
                "update_id": 107,
                "message": {"chat": {"id": "-5349702038"}, "from": {"id": "1782280471"}, "text": "/new_campaign Emergency Plumbers | Austin, TX | 24/7 SMS"},
            })
            camp_cb = sent_msgs[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            await telegram_dot.process_update({
                "update_id": 108,
                "callback_query": {"id": "cb2", "from": {"id": "1782280471"}, "data": camp_cb, "message": {"chat": {"id": "-5349702038"}}},
            })
            if telegram_dot._background_tasks:
                await asyncio.gather(*list(telegram_dot._background_tasks))
            self.assertTrue(any("Campaign #" in m["text"] and "created" in m["text"] for m in sent_msgs))

        with patch.object(settings, "TELEGRAM_BOT_TOKEN", "dummy_tok"), \
             patch.object(settings, "TELEGRAM_CHAT_ID", "-5349702038"), \
             patch.object(telegram_dot, "send_message", side_effect=_fake_tg_send), \
             patch.object(telegram_dot, "answer_callback", return_value=None), \
             patch("core.lead_replenisher.lead_replenisher.replenish_leads", side_effect=_fake_replenish), \
             patch("core.planner.generate_gtm_strategy", side_effect=_fake_strategy):
            asyncio.run(_run_dot_flow())

        client = TestClient(app)
        r_dot = client.get("/api/dot/status")
        self.assertEqual(r_dot.status_code, 200)
        self.assertGreaterEqual(len(r_dot.json().get("recent_goals", [])), 2)
        self.assertEqual(client.get("/api/dot/goals").status_code, 200)
        self.assertEqual(client.get("/api/dot/memory").status_code, 200)

    def test_own_apollo_engine_calderco_fix_and_playwright_rescue(self):
        """Verify large JS-heavy site fix, Playwright 403/JS rescue, optional Apollo API plugin, and HTTP/Telegram setup."""
        from types import SimpleNamespace
        from fastapi.testclient import TestClient
        from app import app
        from database import save_campaign
        from core.apollo_engine import apollo_engine
        from core.lead_replenisher import fetch_site_details, lead_replenisher
        from core.telegram_dot import telegram_dot

        # 1) Long JS/CSS header before water-damage body must NOT trigger false rejected_icp
        filler = "var x = 'ui banner welcome section'; " * 40  # >1200 chars before restoration copy
        html_heavy = (
            "<html><head><title>Calderco Restoration Services | Miami Springs, Florida</title>"
            "<meta name='description' content='24/7 emergency water damage restoration'>"
            '<script type="importmap">{"imports":{"three":"three.module.js"}}</script></head>'
            f"<body><div>{filler}</div>"
            "<div><h2>Water Damage Restoration & Flood Cleanup</h2>"
            "<p>Call Carlos Calderon at <a href='mailto:carlos@caldercorestoration.com'>carlos@caldercorestoration.com</a>.</p>"
            "</div></body></html>"
        )

        class _MockAsyncClient:
            def __init__(self, *a, **kw):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
            async def get(self, url, **kw):
                return SimpleNamespace(status_code=200, text=html_heavy, url=url)

        with patch("core.lead_replenisher.httpx.AsyncClient", _MockAsyncClient):
            details = asyncio.run(fetch_site_details("https://caldercorestoration.com/", require_water_icp=True))
        self.assertFalse(details.get("rejected_icp"))
        self.assertTrue(details.get("reachable"))
        self.assertEqual(details.get("email"), "carlos@caldercorestoration.com")

        # 2) Apollo setup API + Apollo Search integration inside replenish_leads + Playwright 403 rescue
        orig_apollo = settings.APOLLO_API_KEY
        try:
            client = TestClient(app)
            r_cap = client.get("/api/apollo/status")
            self.assertEqual(r_cap.status_code, 200)
            self.assertTrue(r_cap.json()["built_in_free_apollo"])

            r_set = client.post("/api/setup/apollo", json={"apollo_api_key": "ap_test_key_12345"})
            self.assertEqual(r_set.status_code, 200)
            self.assertTrue(r_set.json()["capabilities"]["apollo_api_configured"])

            cid = save_campaign("Water Damage Rescue", "24/7 Missed Call Capture", "Water damage restoration", "Miami, FL", "{}")

            async def _fake_apollo_search(*args, **kwargs):
                return [
                    {
                        "company_name": "SunCoast Restoration",
                        "website": "https://suncoastrestore.com",
                        "domain": "suncoastrestore.com",
                        "email": "mike@suncoastrestore.com",
                        "decision_maker": "Mike Alvarez",
                        "title": "Founder",
                        "phone": "305-555-0188",
                        "location": "Miami, FL",
                        "intent_signal": "Apollo verified Founder",
                        "source": "apollo_api",
                    }
                ]

            async def _fake_empty(*args, **kwargs):
                return []

            async def _fake_maps(*args, **kwargs):
                return [
                    {
                        "company_name": "DEC Construction",
                        "website": "https://decconstruction.com/",
                        "domain": "decconstruction.com",
                        "city": "Miami",
                        "state": "FL",
                        "location": "Miami, FL",
                        "phone": "305-555-0144",
                        "source": "google_maps",
                    }
                ]

            async def _fake_fetch_403(url, *args, **kwargs):
                return {"reachable": False, "rejected_icp": False, "email": "", "phone": "", "decision_maker": ""}

            async def _fake_pw_rescue(urls, **kwargs):
                return {
                    "https://decconstruction.com/": {
                        "reachable": True,
                        "email": "info@decconstruction.com",
                        "email_on_site": True,
                        "phone": "305-555-0144",
                        "decision_maker": "Owner",
                        "company_name": "DEC Construction",
                        "text": "24/7 Fire & Water Damage Restoration Services emergency water cleanup in Miami FL",
                    }
                }

            async def _fake_t1(company_name="", **kwargs):
                return {"subject": "quick question", "body": f"Saw {company_name} online.", "angle_tag": "missed_call"}

            with patch("core.apollo_engine.apollo_engine.search_apollo_leads", side_effect=_fake_apollo_search), \
                 patch("core.apollo_engine.apollo_engine.playwright_extract_contacts_batch", side_effect=_fake_pw_rescue) as mock_pw, \
                 patch("scrapers.buying_signal_hunter.hunt_buying_signal_leads", side_effect=_fake_empty), \
                 patch("scrapers.intent_hunter.hunt_hiring_intent_leads", side_effect=_fake_empty), \
                 patch("scrapers.social_bio_hunter.hunt_social_bio_leads", side_effect=_fake_empty), \
                 patch("scrapers.lead_discovery.search_osm_leads", side_effect=_fake_empty), \
                 patch("core.lead_replenisher._ddg_search", side_effect=_fake_empty), \
                 patch("core.lead_replenisher.search_bbb_contractors", side_effect=_fake_empty), \
                 patch("core.lead_replenisher.search_google_maps_contractors", side_effect=_fake_maps), \
                 patch("core.lead_replenisher.fetch_site_details", side_effect=_fake_fetch_403), \
                 patch("core.hunter_engine.verify_email_sync", return_value={"valid": True, "mx_valid": True, "confidence": 92, "status": "verified", "high_bounce_risk": False}), \
                 patch("core.clean_copywriter.generate_dynamic_touch1", side_effect=_fake_t1):
                res = asyncio.run(lead_replenisher.replenish_leads(campaign_id=cid, target_count=5))

            self.assertEqual(res["added"], 2)
            self.assertGreaterEqual(mock_pw.call_count, 1)

            # Telegram /apollo reports live capabilities cleanly
            sent_tg = []
            async def _cap_tg(chat_id, text, reply_markup=None):
                sent_tg.append(text)
                return True
            with patch.object(settings, "TELEGRAM_BOT_TOKEN", "dummy"), \
                 patch.object(settings, "TELEGRAM_CHAT_ID", "-5349702038"), \
                 patch.object(telegram_dot, "send_message", side_effect=_cap_tg):
                asyncio.run(telegram_dot.process_update({
                    "update_id": 201,
                    "message": {"chat": {"id": "-5349702038"}, "from": {"id": "1782280471"}, "text": "/apollo"},
                }))
            self.assertTrue(
                "Own-Apollo" in sent_tg[-1] or "Apollo Engine Status" in sent_tg[-1],
                f"Unexpected /apollo output: {sent_tg[-1]}",
            )
            self.assertIn("Apollo", sent_tg[-1])
        finally:
            settings.APOLLO_API_KEY = orig_apollo

    def test_conversion_play_custom_domains_proof_copy_and_reply_suppression(self):
        """Verify custom domain priority, mail-merge ban, 0-reply angle retirement, form-ack filter, 7d/$97 preview delivery, and strict cadence suppression."""
        from core.clean_copywriter import generate_dynamic_touch1
        from core.sales_qa_gate import sales_qa_gate
        from core.revops_intel import revops_intel
        from core.reply_agent import is_helpdesk_auto_ack, reply_agent
        from core.sequence_manager import sequence_manager
        from database import add_email_account, save_campaign, save_lead, save_outreach

        # 1. Custom business domain prioritized over freemail when prefer_custom_domain=True
        gmail_id = add_email_account("sender@gmail.com", "sender@gmail.com", "pw", "smtp.gmail.com", 587, "A", is_warmup=0, daily_limit=30)
        custom_id = add_email_account("ansh@rescueops.io", "ansh@rescueops.io", "pw", "smtp.gmail.com", 587, "Ansh", is_warmup=0, daily_limit=30)
        conn = get_connection()
        conn.execute("UPDATE email_accounts SET created_at = datetime('now', '-2 days') WHERE id IN (?, ?)", (gmail_id, custom_id))
        conn.commit()
        conn.close()
        account_pool.invalidate_cache()

        pool_summary = account_pool.get_pool_summary()
        self.assertEqual(pool_summary["custom_domain_accounts"], 1)
        self.assertEqual(pool_summary["freemail_accounts"], 1)
        picked = account_pool.get_next_available_account(min_cooldown_seconds=0, prefer_custom_domain=True)
        self.assertEqual(picked["id"], custom_id)

        # 2. Mail-merge opener banned in SalesQAGate and never emitted by generate_dynamic_touch1 fallbacks
        bad_qa = sales_qa_gate.grade_email(
            "dallas dispatch",
            "Hey Acme Restoration team,\n\nSaw Acme Restoration handles mold remediation in Dallas. Want a call?\n\n- Ansh",
            step=1,
        )
        self.assertFalse(bad_qa["passed"])
        self.assertTrue(any("fake_template_opener" in i for i in bad_qa["issues"]))

        with patch("core.clean_copywriter.llm.generate_json", side_effect=RuntimeError("offline")):
            t1 = asyncio.run(
                generate_dynamic_touch1(
                    company_name="Acme Restoration",
                    city="Dallas, TX",
                    decision_maker="Tyler Lee",
                    pitch_angle="The company operates 24/7 fire damage restoration services in Dallas",
                )
            )
        self.assertNotIn("saw acme restoration handles", t1["body"].lower())
        self.assertIn("preview", t1["body"].lower())
        self.assertIn("phone", t1["body"].lower())

        # 3. Form auto-acknowledgment ("Message From ...") detected deterministically; dead angle (>=50 sends, 0 human positives) retired
        self.assertTrue(is_helpdesk_auto_ack("", from_email="service@3brestoration.com", subject="Re: Message From 3B Restoration Properties Re: dispatch"))
        self.assertFalse(is_helpdesk_auto_ack("Yes please send the preview link", from_email="owner@acme.com", subject="Re: acme preview"))

        cid = save_campaign("Water Damage Rescue", "24/7 missed-call intake", "Water Damage Restoration", "Dallas, TX", '{"campaign_mode":"missed_call_restoration"}')
        conn = get_connection()
        cur = conn.cursor()
        for idx in range(50):
            cur.execute(
                "INSERT INTO leads (campaign_id, company_name, email, status) VALUES (?, ?, ?, ?)",
                (cid, f"DeadCo {idx}", f"lead{idx}@deadco{idx}.com", "hot_deal_in_progress" if idx == 0 else "contacted"),
            )
            lid = cur.lastrowid
            cur.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, angle_tag, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'sent', 0, 'live_preview_page', CURRENT_TIMESTAMP)",
                (lid, custom_id),
            )
            if idx == 0:
                cur.execute(
                    "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, action_taken, sent_at) VALUES (?, ?, 'email', 'Re: Message From DeadCo 0', '', 99, 'replied', 0, 'AUTO_FORM_ACK', CURRENT_TIMESTAMP)",
                    (lid, custom_id),
                )
        conn.commit()
        conn.close()

        retired = revops_intel.get_retired_angles(min_sends=50, campaign_id=cid)
        self.assertIn("live_preview_page", retired)

        with patch("core.clean_copywriter.llm.generate_json", side_effect=RuntimeError("offline")):
            t1_next = asyncio.run(generate_dynamic_touch1(company_name="Next Dry Co", city="Austin, TX", lead_idx=0))
        self.assertNotEqual(t1_next["angle_tag"], "live_preview_page")

        # 4. Pre-send cadence inbound suppression stops follow-ups if processed_inbox_messages or step=99 exists
        lid_replied = save_lead(cid, {"company_name": "Quiet Reply Co", "email": "owner@quietreply.com", "location": "Dallas, TX", "phone": "(214) 555-0144"})
        save_outreach(lid_replied, "email", "quiet reply preview", "Built a preview page - want the link?", step=1)
        conn = get_connection()
        conn.execute("UPDATE leads SET status = 'contacted', assigned_account_id = ? WHERE id = ?", (custom_id, lid_replied))
        conn.execute("UPDATE outreach SET status = 'sent', account_id = ?, sent_at = datetime('now', '-5 days') WHERE lead_id = ? AND sequence_step = 1", (custom_id, lid_replied))
        conn.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status) VALUES (?, ?, 'email', 'Re: quiet reply', 'Followup draft', 2, 'drafted')", (lid_replied, custom_id))
        conn.execute("INSERT INTO processed_inbox_messages (account_id, message_id, sender_email, subject, detected_intent) VALUES (?, '<inbound-1>', 'owner@quietreply.com', 'Re: quiet reply', 'QUESTION')", (custom_id,))
        conn.commit()
        conn.close()

        with patch("core.safe_mailer.safe_mailer.send_plain_email") as mock_send:
            cad_res = asyncio.run(sequence_manager.process_active_cadence(cooldown_seconds=0))
        mock_send.assert_not_called()
        self.assertEqual(cad_res["followups_sent"], 0)

        # 5. Affirmative reply to preview offer executes BOTH video + custom branded preview and notifies with phone
        orig_demo_url = settings.DEMO_VIDEO_URL
        settings.DEMO_VIDEO_URL = "https://www.loom.com/share/a6b0bf21350648dd910175b672adcf8f"
        try:
            with patch("core.reply_agent.llm.generate_json", side_effect=[
                {"intent": "QUESTION", "is_hot_lead": True, "chosen_actions": ["ATTACH_DEMO_VIDEO", "BUILD_CUSTOM_INTAKE_MOCKUP"], "recommended_response": "Sending link.", "reasoning": "Said yes"},
                {"recommended_response": "Hi there,\n\nHere is your custom preview file along with the walkthrough clip (https://www.loom.com/share/a6b0bf21350648dd910175b672adcf8f). You can try it free on your phone for 7 days ($97/mo only if you keep it).\n\n- Ansh"},
                {"send_ok": True, "reason": "ok"},
            ]):
                r_res = asyncio.run(reply_agent.analyze_and_respond(lid_replied, "Yes please send the preview link", reply_from_email="owner@quietreply.com", dry_run=True))
            self.assertIn("ATTACH_DEMO_VIDEO", r_res["executed_actions"])
            self.assertIn("BUILD_CUSTOM_INTAKE_MOCKUP", r_res["executed_actions"])
            self.assertIn("$97/mo", r_res["recommended_response"])
        finally:
            settings.DEMO_VIDEO_URL = orig_demo_url

    def test_buyer_quality_shield_blocks_india_corp_role_bounces(self):
        """Verify Indian-IP SERP blocking, Panasonic/SaaS/portal rejection, strict catch-all/pattern bounce shield, and decision-maker upgrade."""
        from types import SimpleNamespace
        from scrapers.lead_discovery import is_poisoned_url, is_poisoned_serp_batch, filter_clean_serp_rows
        from scrapers.buying_signal_hunter import hunt_buying_signal_leads
        from core.lead_replenisher import (
            is_blocked_candidate_url,
            is_clean_lead_email,
            _is_generic_brand,
            _is_relevant_trade_site,
            fetch_site_details,
        )
        from core.hunter_engine import score_email_confidence, verify_email_sync

        # 1. Indian-IP search pollution guards
        self.assertTrue(is_poisoned_url("https://pmsuryaghar.gov.in/", allow_global=False))
        self.assertTrue(is_poisoned_url("https://www.meesho.com/", allow_global=False))
        self.assertTrue(is_poisoned_url("https://www.firstpost.com/india/story.html", allow_global=False))
        self.assertTrue(is_poisoned_url("https://shop.example.co.in/", allow_global=False))
        self.assertTrue(is_poisoned_url("/go/v1/abc123", allow_global=False))
        poison_batch = [
            {"href": "https://vendor.example.in/1", "title": "Surya Ghar Yojana", "body": "Rooftop scheme 5 lakh crore"},
            {"href": "https://www.firstpost.com/x", "title": "News", "body": "Latest updates from India"},
            {"href": "https://legitrestoration.com/", "title": "Legit", "body": "Miami FL"},
        ]
        self.assertTrue(is_poisoned_serp_batch(poison_batch, allow_global=False))
        cleaned_rows = filter_clean_serp_rows(poison_batch, allow_global=False)
        self.assertEqual([r["href"] for r in cleaned_rows], ["https://legitrestoration.com/"])

        with patch("scrapers.buying_signal_hunter.ddg_search_clean", return_value=[]), \
             patch("scrapers.buying_signal_hunter.search_osm_leads", return_value=[{"company_name": "Bayfront Restoration", "website": "https://bayfrontrestore.com", "phone": "305-555-0199"}]):
            bs_res = asyncio.run(hunt_buying_signal_leads("water damage restoration", "Miami, FL", limit=4, mode="restoration"))
        self.assertEqual(len(bs_res), 1)
        self.assertEqual(bs_res[0]["website"], "https://bayfrontrestore.com")

        # 2. Corporate electronics, SaaS software vendors, and India portals rejected
        self.assertTrue(is_blocked_candidate_url("https://us.panasonic.com/support-hub"))
        self.assertTrue(is_blocked_candidate_url("https://zipappointments.com/"))
        self.assertTrue(is_blocked_candidate_url("https://www.firstpost.com/"))
        self.assertFalse(is_clean_lead_email("david.williams@us.panasonic.com", website_domain="us.panasonic.com"))
        self.assertFalse(is_clean_lead_email("booking@zipappointments.com", website_domain="zipappointments.com"))
        self.assertFalse(is_clean_lead_email("pressrelease@firstpost.com", website_domain="firstpost.com"))
        self.assertTrue(_is_generic_brand("Support Hub"))
        self.assertFalse(_is_relevant_trade_site("Support Hub Click the widget for water filter customer support team Monday through Friday.", domain="us.panasonic.com", title="Support Hub"))

        # 3. Tighter bounce shield: unprobed pattern guesses, unauthenticated generic roles, and role catch-alls rejected
        dns_no_dmarc = {"domain": "rapidresto.com", "mx_valid": True, "mx_host": "aspmx.l.google.com", "provider": "Google Workspace", "has_spf": True, "has_dmarc": False, "self_hosted_mx": False, "forwarding_mx": False}
        dns_full = {"domain": "apexrestoration.com", "mx_valid": True, "mx_host": "aspmx.l.google.com", "provider": "Google Workspace", "has_spf": True, "has_dmarc": True, "self_hosted_mx": False, "forwarding_mx": False}

        c_role, st_role, _ = score_email_confidence("info@rapidresto.com", dns_no_dmarc, on_site=True, smtp_state="unprobed")
        self.assertEqual(st_role, "risky_unverified")
        self.assertLess(c_role, 55)

        c_pat, st_pat, _ = score_email_confidence("lukek@apexrestoration.com", dns_full, on_site=False, smtp_state="unprobed", matches_pattern=True)
        self.assertEqual(st_pat, "risky_unverified")
        self.assertLess(c_pat, 55)

        with patch("core.hunter_engine.inspect_domain_dns", return_value=dns_full), \
             patch("core.hunter_engine._probe_smtp_candidates", return_value={"verified_email": None, "verified_emails": [], "rejected_emails": [], "is_catch_all": True}):
            ver_ca_role = verify_email_sync("info@apexrestoration.com", on_site=True)
            self.assertTrue(ver_ca_role["high_bounce_risk"])
            ver_ca_guess = verify_email_sync("tyler@apexrestoration.com", on_site=False, matches_pattern=True)
            self.assertTrue(ver_ca_guess["high_bounce_risk"])

        # 4. Decision-maker email upgrade: info@ on-site upgrades to tyler@ when Tyler Reed is on page
        html_dm = (
            "<html><head><title>Apex Water Damage Restoration | Dallas TX</title></head>"
            "<body><h1>24/7 Emergency Water Damage Restoration &amp; Flood Cleanup</h1>"
            "<p>Owned by Tyler Reed. Email <a href='mailto:info@apexrestoration.com'>info@apexrestoration.com</a> or call (214) 555-0188.</p>"
            "</body></html>"
        )

        class _FakeClientDM:
            def __init__(self, *a, **kw):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
            async def get(self, url, **kw):
                return SimpleNamespace(status_code=200, text=html_dm, url=url)

        async def _fake_enrich(dom, name, company=""):
            return {"email": "tyler@apexrestoration.com", "decision_maker": "Tyler Reed", "confidence": 94, "status": "verified"}

        with patch("core.lead_replenisher.httpx.AsyncClient", _FakeClientDM), \
             patch("core.apollo_engine.apollo_engine.enrich_person_email", side_effect=_fake_enrich):
            det = asyncio.run(fetch_site_details("https://apexrestoration.com/", require_water_icp=True))
        self.assertEqual(det["email"], "tyler@apexrestoration.com")
        self.assertEqual(det["decision_maker"], "Tyler Reed")

    def test_trust_reputation_and_revenue_guards(self):
        from database import save_campaign, save_lead, save_outreach, add_email_account
        from core.telegram_dot import telegram_dot
        from core.sales_qa_gate import sales_qa_gate
        from core.sequence_manager import sequence_manager
        from core.lead_replenisher import is_clean_lead_email, is_doorway_slug_str, _clean_brand

        cid = save_campaign(
            "Water Damage Rescue",
            "24/7 missed-call intake",
            "Water Damage Restoration",
            "Dallas, TX",
            '{"campaign_mode":"missed_call_restoration"}',
        )
        acc_id = add_email_account(
            "sender@rescueops.io",
            "sender@rescueops.io",
            "pw",
            "smtp.gmail.com",
            587,
            "Ansh",
            is_warmup=0,
            daily_limit=30,
        )
        conn = get_connection()
        conn.execute("UPDATE email_accounts SET created_at = datetime('now', '-30 days') WHERE id = ?", (acc_id,))
        conn.commit()
        conn.close()
        account_pool.invalidate_cache()

        # 1. Telegram Dot /replies and /reply queries work cleanly on real leads schema (no updated_at)
        hot_lid = save_lead(
            cid,
            {
                "company_name": "Athens Plumbing Co",
                "email": "liam@athensplumbing.com",
                "location": "Athens, GA",
                "phone": "(706) 555-0194",
            },
        )
        conn = get_connection()
        conn.execute("UPDATE leads SET status = 'hot_deal_in_progress' WHERE id = ?", (hot_lid,))
        conn.commit()
        conn.close()

        replies_txt = telegram_dot.build_replies_text()
        self.assertIn("Athens Plumbing Co", replies_txt)

        sent_tg = []
        async def _cap_tg(chat_id, text, reply_markup=None):
            sent_tg.append(text)
            return True

        with patch.object(telegram_dot, "send_message", side_effect=_cap_tg):
            asyncio.run(telegram_dot._stage_email_reply("1782280471", "Athens Plumbing Co | Sounds good, happy to help!"))
        conn = get_connection()
        app_row = conn.execute("SELECT action_type, summary FROM dot_approvals ORDER BY rowid DESC LIMIT 1").fetchone()
        conn.close()
        self.assertIsNotNone(app_row)
        self.assertEqual(app_row["action_type"], "send_reply_email")
        self.assertIn("liam@athensplumbing.com", app_row["summary"])

        # 2. Reputation & Brand Guards: media news aliases, doorway slugs, raw domain brands, uninvited pricing
        self.assertFalse(is_clean_lead_email("pressrelease@firstpost.com"))
        self.assertFalse(is_clean_lead_email("news@ndtv.com"))
        self.assertTrue(is_doorway_slug_str("bakersfieldwaterrestoration"))
        self.assertTrue(is_doorway_slug_str("montgomerywaterrestoration"))
        self.assertFalse(is_doorway_slug_str("athensplumbing"))

        cleaned_brand = _clean_brand("www.NMDwellSmith.com", "nmdwellsmith")
        self.assertEqual(cleaned_brand, "NM Dwell Smith")

        raw_greet_qa = sales_qa_gate.grade_email(
            "quick question",
            "Hi www.NMDwellSmith.com,\n\nQuick question on after-hours calls.\n\n- Ansh",
            step=1,
        )
        self.assertFalse(raw_greet_qa["passed"])
        self.assertIn("bad_greeting:raw_domain_greeting", raw_greet_qa["issues"])
        _, san_body = sales_qa_gate.sanitize_deterministic(
            "quick question",
            "Hi www.NMDwellSmith.com,\n\nQuick question on after-hours calls.\n\n- Ansh",
            company_name="NM Dwell Smith",
        )
        self.assertTrue(san_body.startswith("Hi there,"))
        self.assertNotIn("www.NMDwellSmith.com", san_body)

        pricing_qa = sales_qa_gate.grade_email(
            "Re: quick question",
            "Hi there,\n\nIt is $97 after a 1-time setup for carrier-grade coverage.\n\n- Ansh",
            step=2,
        )
        self.assertFalse(pricing_qa["passed"])
        self.assertIn("uninvited_pricing_in_cold_touch", pricing_qa["issues"])
        self.assertIn("jargon:carrier-grade", pricing_qa["issues"])

        # 3. Revenue Recovery: SalesQAGate cancels dirty pre-drafted follow-up & regenerates clean Touch 2 in same tick
        fu_lid = save_lead(
            cid,
            {
                "company_name": "NM Dwell Smith",
                "email": "owner@nmdwellsmith.com",
                "location": "Dallas, TX",
                "phone": "(505) 555-0144",
            },
        )
        save_outreach(fu_lid, "email", "missed water calls in dallas", "Hi NM Dwell Smith team,\n\nHow do you catch after-hours calls?\n\n- Ansh", step=1)
        conn = get_connection()
        conn.execute("UPDATE leads SET status = 'contacted', assigned_account_id = ? WHERE id = ?", (acc_id, fu_lid))
        conn.execute(
            "UPDATE outreach SET status = 'sent', account_id = ?, sent_at = datetime('now', '-5 days'), message_id = '<t1@rescueops.io>' WHERE lead_id = ? AND sequence_step = 1",
            (acc_id, fu_lid),
        )
        conn.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status) VALUES (?, ?, 'email', 'Re: missed water calls in dallas', 'Hi team,\n\nIt is $497 setup and $99/month for eliminating missed-call revenue.\n\n- Ansh', 2, 'drafted')",
            (fu_lid, acc_id),
        )
        bad_draft_id = conn.execute("SELECT id FROM outreach WHERE lead_id = ? AND sequence_step = 2", (fu_lid,)).fetchone()["id"]
        conn.commit()
        conn.close()

        async def _fake_send(*args, **kwargs):
            return {
                "success": True,
                "simulated": False,
                "account_used": "sender@rescueops.io",
                "account_id": acc_id,
                "message_id": "<t2@rescueops.io>",
            }

        with patch("core.llm_client.llm.generate_json", side_effect=RuntimeError("offline")), \
             patch("core.sequence_manager.should_hold_for_audience_peak", return_value=(False, "ok")), \
             patch("core.safe_mailer.safe_mailer.is_within_business_hours", return_value=(True, "ok")), \
             patch("core.safe_mailer.safe_mailer.send_plain_email", side_effect=_fake_send) as mock_send:
            cad_res = asyncio.run(sequence_manager.process_active_cadence(cooldown_seconds=0))

        self.assertEqual(cad_res["followups_sent"], 1)
        self.assertEqual(mock_send.call_count, 1)
        sent_body = (mock_send.call_args.kwargs.get("body") or (mock_send.call_args.args[2] if len(mock_send.call_args.args) > 2 else "")).lower()
        self.assertNotIn("$497", sent_body)
        self.assertNotIn("$99", sent_body)
        self.assertNotIn("eliminating missed-call revenue", sent_body)

        conn = get_connection()
        old_row = conn.execute("SELECT status FROM outreach WHERE id = ?", (bad_draft_id,)).fetchone()
        new_row = conn.execute("SELECT status, body FROM outreach WHERE lead_id = ? AND sequence_step = 2 AND id != ? ORDER BY id DESC LIMIT 1", (fu_lid, bad_draft_id)).fetchone()
        conn.close()
        self.assertEqual(old_row["status"], "cancelled")
        self.assertIsNotNone(new_row)
        self.assertEqual(new_row["status"], "sent")

    def test_universal_buyer_pain_signals_gate_and_presend_bounce_shield(self):
        """Verify 4-part buyer quality upgrade: pain/pixel/chat signals across industries, YES/NO + catch-all gates, Maps>Yahoo priority, and Touch-1 pre-send shield."""
        from types import SimpleNamespace
        from core.lead_replenisher import (
            _extract_factual_site_signal,
            _inspect_site_conversion_signals,
            _score_lead_priority,
            evaluate_buyer_yes_no,
            fetch_site_details,
            lead_replenisher,
            qualify_buyer_lead,
        )
        from core.sequence_manager import sequence_manager
        from scrapers.intent_hunter import hunt_hiring_intent_leads
        from database import add_email_account, get_connection, save_campaign, save_lead, save_outreach

        # 1. Active Pain + Budget signals (home services: 24/7 without chat/SMS + <100 reviews; B2B: pixels without self-booking)
        hs_html = "<html><body><h1>24/7 Emergency Water Damage</h1><form><input name='phone'></form></body></html>"
        hs_text = "24/7 emergency water damage restoration and burst pipe dry out in Austin TX"
        sig_hs = _inspect_site_conversion_signals(raw_html=hs_html, plain_text=hs_text)
        self.assertTrue(sig_hs["claims_247"])
        self.assertFalse(sig_hs["has_chat_or_sms_widget"])
        hs_angle = _extract_factual_site_signal(hs_text, raw_html=hs_html, is_restoration=True)
        self.assertIn("24/7 emergency dispatch line", hs_angle)

        sc_small = _score_lead_priority("tyler@austinwater.com", "Tyler Reed", hs_angle, source="google_maps", phone="512-555-0101", review_count=38)
        sc_huge = _score_lead_priority("tyler@austinwater.com", "Tyler Reed", hs_angle, source="google_maps", phone="512-555-0101", review_count=460)
        self.assertGreater(sc_small, sc_huge)

        b2b_html = (
            "<html><head><script>gtag('config','AW-123');fbq('init','999');</script></head>"
            "<body><h1>MedSpa Growth & Patient Intake</h1><form><button>Request Consultation</button></form></body></html>"
        )
        b2b_text = "MedSpa Growth & Patient Intake Request Consultation fill out the form"
        sig_b2b = _inspect_site_conversion_signals(raw_html=b2b_html, plain_text=b2b_text)
        self.assertTrue(sig_b2b["has_ad_pixels"])
        self.assertFalse(sig_b2b["has_booking_widget"])
        b2b_angle = _extract_factual_site_signal(b2b_text, raw_html=b2b_html, is_restoration=False)
        self.assertIn("Active ad tracking", b2b_angle)
        self.assertIn("no self-booking", b2b_angle)

        # Enterprise / Fortune 500 giant rejected during crawl
        corp_html = "<html><body><h1>Global Water Corp</h1><p>Fortune 500 Investor Relations NYSE: GWC worldwide locations with 10,000+ employees across 40 countries.</p><a href='mailto:info@globalcorp.com'>info@globalcorp.com</a></body></html>"
        class _CorpClient:
            def __init__(self, *a, **kw): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def get(self, url, **kw): return SimpleNamespace(status_code=200, text=corp_html, url=url)
        with patch("core.lead_replenisher.httpx.AsyncClient", _CorpClient):
            corp_det = asyncio.run(fetch_site_details("https://globalcorp.com/", require_water_icp=False))
        self.assertTrue(corp_det["rejected_icp"])
        self.assertEqual(corp_det["email"], "")

        # 2. Binary YES/NO qualification + universal catch-all / person-over-domain gate
        with patch.object(
            __import__("core.llm_client", fromlist=["llm"]).llm,
            "groq_key",
            "fake-key",
        ), patch("core.llm_client.llm.generate_json", return_value={"buyer_fit": "NO", "reason": "Software SaaS vendor"}):
            ok_no, why_no = asyncio.run(evaluate_buyer_yes_no("SoftCo", "softco.io", "HVAC Contractors", "Missed call capture", site_text="Cloud SaaS tool"))
        self.assertFalse(ok_no)
        self.assertIn("llm_rejected", why_no)

        ok_ca, _ = qualify_buyer_lead(
            company_name="CatchAll Roofing",
            website="https://catchallroof.com",
            email="john@catchallroof.com",
            decision_maker="John Doe",
            verification={"mx_valid": True, "status": "risky_catch_all", "confidence": 68, "high_bounce_risk": False},
        )
        self.assertFalse(ok_ca)

        ok_big_role, _ = qualify_buyer_lead(
            company_name="Big Shop LLC",
            website="https://bigshop.com",
            email="info@bigshop.com",
            decision_maker="Owner",
            verification={"mx_valid": True, "status": "likely_valid", "confidence": 70, "has_spf": True, "has_dmarc": True, "high_bounce_risk": False},
            review_count=220,
        )
        self.assertFalse(ok_big_role)

        ok_good, _ = qualify_buyer_lead(
            company_name="Lone Star Plumbing",
            website="https://lonestarplumb.com",
            email="mike@lonestarplumb.com",
            decision_maker="Mike Garza",
            verification={"mx_valid": True, "status": "verified", "confidence": 94, "has_spf": True, "has_dmarc": True, "high_bounce_risk": False},
            review_count=44,
        )
        self.assertTrue(ok_good)

        # 3. IntentHunter targets bottleneck roles (dispatcher / SDR / intake coordinator) + Replenisher prioritizes Maps over Yahoo SERP for US B2B
        captured_queries = []
        def _cap_ddg(q, backends=None, max_results=20, timeout=6, region="us-en", allow_global=False):
            captured_queries.append(q)
            return [
                {"href": "https://acmerestore.com/careers", "title": "Acme Restoration - Hiring Dispatcher", "body": "We need an intake coordinator & dispatcher in Miami FL"},
                {"href": "https://indianvendor.in/jobs", "title": "India Co", "body": "Bangalore"},
            ]
        with patch("scrapers.intent_hunter.ddg_search_clean", side_effect=_cap_ddg), \
             patch("scrapers.intent_hunter.search_osm_leads", return_value=[]):
            ih_res = asyncio.run(hunt_hiring_intent_leads("water damage", "Miami, FL", limit=4, mode="missed_call_restoration"))
        self.assertTrue(any("dispatcher" in q.lower() and "intake coordinator" in q.lower() for q in captured_queries))
        self.assertEqual([h["website"] for h in ih_res], ["https://acmerestore.com"])

        b2b_cid = save_campaign(
            "Instant Lead Callback & Intake",
            "MedSpa clinics running ads",
            "Austin, TX",
            name="Austin MedSpas",
            strategy={"campaign_mode": "general_b2b"},
        )
        async def _fake_b2b_maps(*args, **kwargs):
            return [
                {
                    "company_name": f"Glow MedSpa {i}",
                    "website": f"https://glowmedspa{i}.com/",
                    "domain": f"glowmedspa{i}.com",
                    "city": "Austin",
                    "state": "TX",
                    "location": "Austin, TX",
                    "phone": f"512-555-01{i:02d}",
                    "review_count": 35 if i == 1 else 210,
                    "source": "google_maps",
                }
                for i in range(1, 9)
            ]
        async def _fake_b2b_fetch(url, *args, **kwargs):
            return {
                "reachable": True,
                "rejected_icp": False,
                "email": f"founder@{url.split('//')[1].strip('/')}",
                "email_on_site": True,
                "decision_maker": "Sarah Jenkins",
                "phone": "512-555-0100",
                "pitch_angle": "Active ad tracking with form-only intake / no self-booking link",
                "site_text": "MedSpa Austin consultation form",
                "site_signals_meta": {"is_enterprise_giant": False},
            }
        async def _fake_t1(*args, **kwargs):
            return {"subject": "quick question", "body": "Saw your ad landing page.", "angle_tag": "intake"}
        async def _fake_empty(*args, **kwargs):
            return []

        with patch("scrapers.buying_signal_hunter.hunt_buying_signal_leads", side_effect=_fake_empty), \
             patch("scrapers.intent_hunter.hunt_hiring_intent_leads", side_effect=_fake_empty), \
             patch("scrapers.social_bio_hunter.hunt_social_bio_leads", side_effect=_fake_empty), \
             patch("scrapers.lead_discovery.search_osm_leads", side_effect=_fake_empty), \
             patch("core.lead_replenisher.search_google_maps_contractors", side_effect=_fake_b2b_maps), \
             patch("core.lead_replenisher._ddg_search") as mock_yahoo, \
             patch("core.lead_replenisher.fetch_site_details", side_effect=_fake_b2b_fetch), \
             patch("core.apollo_engine.apollo_engine.playwright_extract_contacts_batch", return_value={}), \
             patch("core.hunter_engine.verify_email_sync", return_value={"valid": True, "mx_valid": True, "confidence": 94, "status": "verified", "has_spf": True, "has_dmarc": True, "high_bounce_risk": False}), \
             patch("core.clean_copywriter.generate_dynamic_touch1", side_effect=_fake_t1):
            b2b_rep = asyncio.run(lead_replenisher.replenish_leads(campaign_id=b2b_cid, target_count=3))
        self.assertEqual(b2b_rep["added"], 3)
        mock_yahoo.assert_not_called()

        # 4. Pre-send Touch-1 verification barrier inside SequenceManager blocks legacy risky_catch_all leads
        acc_id = add_email_account("sender@shieldtest.io", "sender@shieldtest.io", "pw", name="Ansh", is_warmup=0)
        conn = get_connection()
        conn.execute("UPDATE email_accounts SET created_at = datetime('now', '-2 days'), daily_limit = 20 WHERE id = ?", (acc_id,))
        conn.commit()
        conn.close()

        ca_lid = save_lead(b2b_cid, {
            "company_name": "CatchAll Legacy Co",
            "email": "info@catchalllegacy.com",
            "website": "https://catchalllegacy.com",
            "location": "Austin, TX",
            "email_confidence": 64,
            "email_verification_status": "risky_catch_all",
        })
        save_outreach(ca_lid, "email", "quick note", "Hi there, quick note.\n\n- Ansh", step=1)
        ok_lid = save_lead(b2b_cid, {
            "company_name": "Verified MedSpa Co",
            "email": "sarah@verifiedmedspa.com",
            "website": "https://verifiedmedspa.com",
            "location": "Austin, TX",
            "email_confidence": 95,
            "email_verification_status": "verified",
        })
        save_outreach(ok_lid, "email", "quick question", "Hi Sarah, noticed your ad form in Austin.\n\n- Ansh", step=1)

        async def _no_sleep(*a, **kw):
            return None
        with patch("core.imap_poller.imap_poller.poll_all_accounts", return_value={"new_replies_found": 0}), \
             patch("core.sequence_manager.asyncio.sleep", side_effect=_no_sleep), \
             patch("core.sequence_manager.should_hold_for_audience_peak", return_value=(False, "ok")), \
             patch("core.safe_mailer.safe_mailer.is_within_business_hours", return_value=(True, "ok")), \
             patch("core.safe_mailer.safe_mailer.send_plain_email", return_value={"success": True, "account_id": acc_id, "message_id": "<ok1@shieldtest.io>"}) as mock_send_t1:
            cyc_res = asyncio.run(sequence_manager.run_daily_outreach_cycle())

        # Note prior tests/same DB might only have these 2 eligible active leads in Austin or let's verify CatchAll was blocked & Verified was sent
        sent_to = [kw_or_arg.kwargs.get("to_email") for kw_or_arg in mock_send_t1.call_args_list]
        self.assertNotIn("info@catchalllegacy.com", sent_to)
        self.assertIn("sarah@verifiedmedspa.com", sent_to)
        conn = get_connection()
        ca_status = conn.execute("SELECT status FROM leads WHERE id = ?", (ca_lid,)).fetchone()["status"]
        ca_draft = conn.execute("SELECT status FROM outreach WHERE lead_id = ? AND sequence_step = 1", (ca_lid,)).fetchone()["status"]
        conn.close()
        self.assertEqual(ca_status, "skipped_low_quality")
        self.assertEqual(ca_draft, "cancelled")

    def test_dot_console_menu_commands_and_zero_test_telegram_spam(self):
        from fastapi.testclient import TestClient
        from app import app
        from core.notifier import notifier
        from core.telegram_dot import telegram_dot
        from database import save_campaign, save_lead

        # 1. Global test isolation ensures tests never accidentally hit live Telegram or fire startup spam
        self.assertEqual(settings.TELEGRAM_BOT_TOKEN, "")
        self.assertEqual(settings.TELEGRAM_CHAT_ID, "")
        self.assertFalse(asyncio.run(notifier.send_startup_alert("unittest_check")))

        # 2. register_bot_commands sends native Telegram '/' Menu commands cleanly
        api_calls = []
        async def _fake_api(method, payload=None, timeout=15.0):
            api_calls.append((method, payload or {}))
            return {"ok": True}

        with patch.object(settings, "TELEGRAM_BOT_TOKEN", "dummy_tok"), \
             patch.object(telegram_dot, "_api_call", side_effect=_fake_api):
            ok_cmd = asyncio.run(telegram_dot.register_bot_commands())
        self.assertTrue(ok_cmd)
        self.assertEqual(api_calls[0][0], "setMyCommands")
        cmd_names = [c["command"] for c in api_calls[0][1]["commands"]]
        for expected in ("menu", "status", "find", "accounts", "replies", "wave", "poll", "apollo", "pause", "resume"):
            self.assertIn(expected, cmd_names)

        # 3. /dot web console + /api/dot/command + /api/dot/callback + /menu + natural 'reply to'
        cid = save_campaign("Water Rescue", "24/7 intake", "Water restoration", "Dallas, TX", "{}")
        hot_id = save_lead(cid, {"company_name": "Athens Plumbing Co", "email": "liam@athensplumbing.com", "location": "Athens, GA"})
        conn = get_connection()
        conn.execute("UPDATE leads SET status = 'hot_deal_in_progress' WHERE id = ?", (hot_id,))
        conn.commit()
        conn.close()

        client = TestClient(app)
        r_page = client.get("/dot")
        self.assertEqual(r_page.status_code, 200)
        self.assertIn("Personal Dot", r_page.text)

        r_menu = client.post("/api/dot/command", json={"text": "/menu"})
        self.assertEqual(r_menu.status_code, 200)
        msgs_menu = r_menu.json()["messages"]
        self.assertTrue(msgs_menu and "Quick Commands" in msgs_menu[0]["text"])
        self.assertIn("inline_keyboard", msgs_menu[0]["reply_markup"])

        r_cb = client.post("/api/dot/callback", json={"data": "dot:accounts"})
        self.assertEqual(r_cb.status_code, 200)
        self.assertIn("Fleet Summary", r_cb.json()["messages"][0]["text"])

        r_nl_reply = client.post("/api/dot/command", json={"text": "reply to Athens Plumbing Co | Ready for the call!"})
        self.assertEqual(r_nl_reply.status_code, 200)
        self.assertIn("liam@athensplumbing.com", r_nl_reply.json()["messages"][0]["text"])

        # 4. Non-blocking wave & poll callbacks schedule background tasks instead of freezing polling
        async def _run_bg_cb():
            sent = []
            async def _cap(chat_id, txt, reply_markup=None):
                sent.append(txt)
                return True
            with patch.object(settings, "TELEGRAM_BOT_TOKEN", "dummy_tok"), \
                 patch.object(settings, "TELEGRAM_CHAT_ID", "1782280471"), \
                 patch.object(telegram_dot, "send_message", side_effect=_cap), \
                 patch.object(telegram_dot, "answer_callback", return_value=None), \
                 patch("core.auto_scheduler.auto_scheduler.trigger_cycle_now", return_value={"followups_sent": 2}), \
                 patch("core.imap_poller.imap_poller.poll_all_accounts", return_value={"checked": 1}):
                await telegram_dot.process_update({
                    "update_id": 901,
                    "callback_query": {"id": "cb_w", "from": {"id": "1782280471"}, "data": "dot:wave", "message": {"chat": {"id": "1782280471"}}},
                })
                await telegram_dot.process_update({
                    "update_id": 902,
                    "callback_query": {"id": "cb_p", "from": {"id": "1782280471"}, "data": "dot:poll_inbox", "message": {"chat": {"id": "1782280471"}}},
                })
                if telegram_dot._background_tasks:
                    await asyncio.gather(*list(telegram_dot._background_tasks))
            self.assertTrue(any("Wave Result" in s and "followups_sent" in s for s in sent))
            self.assertTrue(any("Inbox Poll Done" in s for s in sent))

        asyncio.run(_run_bg_cb())

    def test_repeat_block_72h_quarantine_and_fake_flood_touch1_shield(self):
        """Verify 7d rolling 69585 repeat offenders get 72h rest, healthy accounts outrank degraded ones, fake post-noun floods trigger Touch-1 regeneration, and unverified empty orphans are skipped."""
        from core.account_pool import account_pool
        from core.sales_qa_gate import sales_qa_gate
        from core.sequence_manager import sequence_manager
        from database import add_email_account, get_connection, save_campaign, save_lead, save_outreach

        cid = save_campaign("Water Rescue", "24/7 intake", "Water damage restoration", "Norwalk, CT")
        bad_id = add_email_account("flagged@testpool.io", "flagged@testpool.io", "pw", name="Ansh", is_warmup=0)
        good_id = add_email_account("clean@testpool.io", "clean@testpool.io", "pw", name="Ansh", is_warmup=0)

        dummy_lid = save_lead(cid, {"company_name": "Dummy Target", "email": "owner@dummytarget.com", "location": "Norwalk, CT"})
        conn = get_connection()
        conn.execute("UPDATE email_accounts SET created_at = datetime('now', '-30 days'), health_reset_at = datetime('now', '-2 hours') WHERE id IN (?, ?)", (bad_id, good_id))
        # Seed 3 older 69585 blocks before health_reset_at + 1 new block after health_reset_at (4 total in 7d)
        for offset in ("-4 days", "-3 days", "-2 days"):
            conn.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, error_message, sent_at) VALUES (?, ?, 'email', 'q', 'b', 1, 'blocked', '69585 rejected', datetime('now', ?))",
                (dummy_lid, bad_id, offset),
            )
        conn.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, error_message, sent_at) VALUES (?, ?, 'email', 'q', 'b', 1, 'blocked', '69585 rejected', datetime('now', '-10 minutes'))",
            (dummy_lid, bad_id),
        )
        conn.commit()
        conn.close()

        # 1. Repeat 69585 offender gets 72h warmup rest even though blocks after health_reset_at == 1
        gate = account_pool.evaluate_health_gate({"id": bad_id, "email": "flagged@testpool.io", "status": "active"})
        self.assertTrue(gate["critical"])
        self.assertTrue(gate["tripped_cooldown"])
        self.assertGreaterEqual(gate["health"]["blocks_7d_rolling"], 4)
        conn = get_connection()
        row_bad = conn.execute("SELECT status, last_error_message FROM email_accounts WHERE id = ?", (bad_id,)).fetchone()
        # Verify healthy account ALWAYS beats a warning/degraded active account
        conn.execute("UPDATE email_accounts SET status = 'active', health_status = 'degraded', cooldown_until = NULL WHERE id = ?", (bad_id,))
        conn.execute("UPDATE email_accounts SET last_sent_at = datetime('now', '-1 hours') WHERE id = ?", (good_id,))
        conn.commit()
        conn.close()
        self.assertEqual(row_bad["status"], "warmup_only")
        self.assertIn("72h", row_bad["last_error_message"])
        picked = account_pool.get_next_available_account(min_cooldown_seconds=0)
        self.assertEqual(picked["id"], good_id)

        # Verify repeat offender with 4+ rolling blocks resumes in soft 'degraded' (50% throttled) state rather than full 30/day
        conn = get_connection()
        conn.execute(
            "UPDATE email_accounts SET status = 'warmup_only', cooldown_until = datetime('now', '-5 minutes') WHERE id = ?",
            (bad_id,),
        )
        conn.commit()
        conn.close()
        resumed_list = account_pool.check_and_resume_cooldown_accounts()
        self.assertIn("flagged@testpool.io", resumed_list)
        conn = get_connection()
        res_acc = dict(conn.execute("SELECT status, health_status, daily_limit, is_warmup_enabled FROM email_accounts WHERE id = ?", (bad_id,)).fetchone())
        conn.execute("UPDATE email_accounts SET status = 'warmup_only' WHERE id = ?", (bad_id,))
        conn.commit()
        conn.close()
        self.assertEqual(res_acc["health_status"], "degraded")

        # 2. Fake post-noun flood claim + duplicated company-verb slop fail SalesQAGate
        qa_fake = sales_qa_gate.grade_email(
            "norwalk after hours",
            "Hi Caleb,\n\nI saw Riverside Restoration handling a Norwalk flood last week and noticed you miss calls.\n\n- Ansh",
            step=1,
        )
        self.assertFalse(qa_fake["passed"])
        qa_dup = sales_qa_gate.grade_email(
            "classone",
            "Hi Michael,\n\nNoticed ClassONE offers classone provides fire and water restoration services in PA.\n\n- Ansh",
            step=1,
        )
        self.assertFalse(qa_dup["passed"])

        # 3. SequenceManager blocks empty unverified legacy orphan (Tan & Taz) AND regenerates & sends fake-flood Touch 1 in same wave
        orphan_lid = save_lead(cid, {"company_name": "Tan & Taz", "email": "info@tandtaz.com", "location": "Tucson, AZ", "email_verification_status": "", "email_confidence": 0})
        save_outreach(orphan_lid, "email", "question", "", step=1)
        flood_lid = save_lead(cid, {"company_name": "Riverside Restoration Inc.", "email": "caleb@riversiderestore.com", "decision_maker": "Caleb Wright", "location": "Norwalk, CT", "email_verification_status": "likely_valid", "email_confidence": 82, "site_signal": "24/7 emergency advertised without instant chat/SMS widget on site"})
        save_outreach(flood_lid, "email", "norwalk after hours", "Hi Caleb,\n\nI saw Riverside Restoration handling a Norwalk flood last week and thought I would reach out.\n\n- Ansh", step=1)

        async def _no_sleep(*a, **kw):
            return None
        with patch("core.imap_poller.imap_poller.poll_all_accounts", return_value={"new_replies_found": 0}), \
             patch("core.sequence_manager.asyncio.sleep", side_effect=_no_sleep), \
             patch("core.sequence_manager.should_hold_for_audience_peak", return_value=(False, "ok")), \
             patch("core.safe_mailer.safe_mailer.is_within_business_hours", return_value=(True, "ok")), \
             patch("core.clean_copywriter.llm.generate_json", return_value={}), \
             patch("core.safe_mailer.safe_mailer.send_plain_email", return_value={"success": True, "account_id": good_id, "message_id": "<ok-flood@testpool.io>"}) as mock_send:
            asyncio.run(sequence_manager.run_daily_outreach_cycle())

        sent_to = [c.kwargs.get("to_email") for c in mock_send.call_args_list]
        self.assertNotIn("info@tandtaz.com", sent_to)
        self.assertIn("caleb@riversiderestore.com", sent_to)
        sent_body = next(c.kwargs.get("body", "") for c in mock_send.call_args_list if c.kwargs.get("to_email") == "caleb@riversiderestore.com").lower()
        self.assertNotIn("last week", sent_body)

        conn = get_connection()
        orp_row = conn.execute("SELECT status FROM leads WHERE id = ?", (orphan_lid,)).fetchone()
        conn.close()
        self.assertEqual(orp_row["status"], "skipped_low_quality")

    def test_late_start_catchup_pacing_replenish_lock_and_dot_catchup(self):
        from datetime import datetime as _real_dt
        from zoneinfo import ZoneInfo
        from fastapi.testclient import TestClient
        from app import app
        from core.auto_scheduler import auto_scheduler
        from core.sequence_manager import SequenceManager
        from core.telegram_dot import telegram_dot
        from database import add_email_account, get_connection, save_campaign, set_system_state

        pt_tz = ZoneInfo("America/Los_Angeles")

        class _MockDatetime(_real_dt):
            fixed_now = _real_dt(2026, 12, 21, 8, 0, 0, tzinfo=pt_tz)

            @classmethod
            def now(cls, tz=None):
                return cls.fixed_now if tz is None else cls.fixed_now.astimezone(tz)

        # 1. Enforces 10-minute (600s) spacing per inbox consistently across windows
        with patch("core.sequence_manager.datetime", _MockDatetime):
            _MockDatetime.fixed_now = _real_dt(2026, 12, 21, 8, 0, 0, tzinfo=pt_tz)
            cd_early = SequenceManager.compute_effective_cooldown_seconds(remaining_capacity=390, active_accounts=13)
            self.assertEqual(cd_early, 600)

            _MockDatetime.fixed_now = _real_dt(2026, 12, 21, 11, 0, 0, tzinfo=pt_tz)
            cd_midday_late = SequenceManager.compute_effective_cooldown_seconds(remaining_capacity=390, active_accounts=13)
            self.assertEqual(cd_midday_late, 600)

        # 2. AutoScheduler honors 45s fast-catchup retry floor and deduplicates concurrent replenish calls
        acc_id = add_email_account("fast@catchup.io", "fast@catchup.io", "pw", daily_limit=30, is_warmup=0)
        conn = get_connection()
        conn.execute("UPDATE email_accounts SET created_at = datetime('now', '-30 days') WHERE id = ?", (acc_id,))
        conn.commit()
        conn.close()
        account_pool.invalidate_cache()

        async def _fake_fast_cycle():
            return {
                "followups_sent": 1,
                "new_leads_contacted": 0,
                "held_outside_hours": 0,
                "held_cooldown": 3,
                "effective_cooldown_seconds": 90,
                "remaining_daily_capacity": 29,
            }

        auto_scheduler._held_retry_until = None
        with patch("core.sequence_manager.sequence_manager.run_daily_outreach_cycle", side_effect=_fake_fast_cycle), \
             patch("core.account_pool.account_pool.get_min_wait_for_available_account", return_value=52.0), \
             patch.object(auto_scheduler, "_run_replenish_if_due", return_value=0), \
             patch.object(auto_scheduler, "_run_autonomous_background_jobs", return_value=None):
            asyncio.run(auto_scheduler.trigger_cycle_now(trigger_source="test_fast"))
        fast_wait = (_real_dt.fromisoformat(auto_scheduler._held_retry_until.isoformat()) - _real_dt.now()).total_seconds()
        self.assertGreater(fast_wait, 70.0)
        self.assertLess(fast_wait, 110.0)

        cid = save_campaign("Water Catchup", "24/7 intake", "Water restoration", "Dallas, TX", "{}")
        set_system_state("last_replenish_run", "")
        calls_rep = 0

        async def _slow_ensure(**kw):
            nonlocal calls_rep
            calls_rep += 1
            await asyncio.sleep(0.08)
            return {"added": 5}

        async def _run_concurrent_rep():
            with patch("core.lead_replenisher.lead_replenisher.get_uncontacted_lead_count", return_value=0), \
                 patch("core.lead_replenisher.lead_replenisher.ensure_lead_buffer", side_effect=_slow_ensure):
                r1, r2 = await asyncio.gather(
                    auto_scheduler._run_replenish_if_due("2026-12-21T11:00:00"),
                    auto_scheduler._run_replenish_if_due("2026-12-21T11:00:01"),
                )
                return r1, r2

        res_rep = asyncio.run(_run_concurrent_rep())
        self.assertEqual(calls_rep, 1)
        self.assertEqual(sorted(res_rep), [0, 5])

        # 3. Dot /catchup & web console dot:catchup clear retry waits and trigger catch-up wave
        auto_scheduler._held_retry_until = _real_dt(2099, 1, 1, 0, 0, 0)
        client = TestClient(app)

        async def _fake_catchup_cycle(trigger_source="auto"):
            return {"followups_sent": 0, "new_leads_contacted": 0, "remaining_daily_capacity": 29}

        with patch("core.auto_scheduler.auto_scheduler.trigger_cycle_now", side_effect=_fake_catchup_cycle):
            r_cu = client.post("/api/dot/callback", json={"data": "dot:catchup"})
            self.assertEqual(r_cu.status_code, 200)
            self.assertIn("Late-Start Catch-Up Activated", r_cu.json()["messages"][0]["text"])
            self.assertIsNone(auto_scheduler._held_retry_until)

    def test_substantive_touch1_length_variation_and_garbled_llm_rejection(self):
        from core.clean_copywriter import generate_dynamic_touch1
        from core.sales_qa_gate import sales_qa_gate

        bodies = []
        with patch("core.clean_copywriter.llm.generate_json", side_effect=RuntimeError("offline")):
            for idx in range(4):
                res = asyncio.run(
                    generate_dynamic_touch1(
                        company_name="Acme Restoration",
                        city="Dallas, TX",
                        decision_maker="Tyler Lee",
                        lead_idx=idx,
                    )
                )
                wc = len(res["body"].split())
                qa = sales_qa_gate.grade_email(res["subject"], res["body"], step=1)
                self.assertGreaterEqual(wc, 62)
                self.assertLessEqual(wc, 125)
                self.assertTrue(qa["passed"], f"Touch 1 QA failed idx={idx}: {qa}")
                bodies.append(res["body"])
        self.assertEqual(len(set(bodies)), 4)

        # Garbled mid-signature or short (<48 word) LLM response must fall back to substantive copy
        bad_llm = {"subject": "acme dispatch", "body": "Hey Acme team,\n\n- Ansh. Do you want the live preview link on your phone?\n\n- Ansh"}
        with patch("core.clean_copywriter.llm.generate_json", return_value=bad_llm):
            healed = asyncio.run(generate_dynamic_touch1(company_name="Acme Restoration", city="Dallas, TX", lead_idx=1))
        self.assertGreaterEqual(len(healed["body"].split()), 62)
        self.assertNotIn("- Ansh. Do you want", healed["body"])


    def test_warmed_accounts_never_mentioned_in_telegram(self):
        """Once an account finishes warming (or is auth_required), Telegram warmup & startup alerts stop mentioning it as warming/warmed."""
        from datetime import datetime, timedelta, timezone
        from unittest.mock import AsyncMock
        from database import get_connection, get_system_state
        from core.notifier import notifier
        from core.auto_scheduler import auto_scheduler
        from core.account_pool import account_pool

        conn = get_connection()
        cur = conn.cursor()

        def _insert_acc(email, mode, days_active, status="active"):
            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            created = (now_utc - timedelta(days=max(days_active + 2, 2))).strftime("%Y-%m-%d %H:%M:%S")
            cur.execute(
                """
                INSERT INTO email_accounts (email, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, created_at)
                VALUES (?, ?, 'pw', 30, ?, ?, ?)
                """,
                (email, email, mode, status, created),
            )
            acc_id = cur.lastrowid
            # Seed synthetic lead + distinct past outreach dates so get_account_active_days == days_active
            cur.execute("INSERT INTO leads (company_name, email, status) VALUES (?, ?, 'contacted')", (f"Co-{acc_id}", f"lead-{acc_id}@example.com"))
            lid = cur.lastrowid
            for d in range(days_active):
                ts = (now_utc - timedelta(days=d + 1)).strftime("%Y-%m-%d 12:00:00")
                cur.execute(
                    "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'sent', 0, ?)",
                    (lid, acc_id, ts),
                )
            return acc_id

        id_fast_grad = _insert_acc("fastgrad@example.com", 2, 15, "active")
        id_std_grad = _insert_acc("stdgrad@example.com", 1, 29, "active")
        _insert_acc("brokenauth@example.com", 1, 4, "auth_required")
        conn.commit()
        conn.close()

        # 1. Graduated/warmed + auth_required accounts must NOT appear in build_warmup_report_summary
        summary = notifier.build_warmup_report_summary(window_hours=24)
        self.assertEqual(summary["inboxes"], [])
        self.assertEqual(summary["newly_graduated_ids"], [])
        known_raw = get_system_state("warmup_graduated_account_ids", "") or ""
        self.assertIn(str(id_fast_grad), known_raw.split(","))
        self.assertIn(str(id_std_grad), known_raw.split(","))

        # 2. Neither send_warmup_daily_report nor _maybe_send_warmup_report should hit Telegram when nothing is ramping
        with patch.object(notifier, "send_telegram_alert", new_callable=AsyncMock) as mock_tg:
            self.assertFalse(asyncio.run(notifier.send_warmup_daily_report(summary)))
            self.assertFalse(
                asyncio.run(
                    notifier.send_warmup_daily_report(
                        {
                            "window_hours": 24,
                            "warmup_24h_total": 12,
                            "warmup_lifetime_total": 50,
                            "inboxes": [{"id": id_fast_grad, "email": "fastgrad@example.com", "status": "active", "days_left_to_30": 0, "graduated_today": True}],
                        }
                    )
                )
            )
            self.assertFalse(asyncio.run(auto_scheduler._maybe_send_warmup_report()))
            mock_tg.assert_not_called()
        self.assertTrue(bool(get_system_state("last_warmup_report_run", "")))

        # 3. Genuine still-warming account MUST still report while skipping graduated/auth_required accounts
        conn = get_connection()
        cur = conn.cursor()
        _insert_acc("stillwarming@example.com", 1, 5, "active")
        conn.commit()
        conn.close()

        summary_warming = notifier.build_warmup_report_summary(window_hours=24)
        self.assertEqual([b["email"] for b in summary_warming["inboxes"]], ["stillwarming@example.com"])

        sent_msgs = []
        async def _capture_tg(text, *args, **kwargs):
            sent_msgs.append(text)
            return True

        notifier._last_startup_alert_at = 0.0
        with patch.object(notifier, "send_telegram_alert", side_effect=_capture_tg):
            self.assertTrue(asyncio.run(notifier.send_warmup_daily_report(summary_warming)))
            with patch.dict(sys.modules):
                sys.modules.pop("unittest", None)
                self.assertTrue(asyncio.run(notifier.send_startup_alert("manual_boot")))

        self.assertEqual(len(sent_msgs), 2)
        warmup_msg, startup_msg = sent_msgs
        self.assertIn("stillwarming@example.com", warmup_msg)
        self.assertNotIn("fastgrad@example.com", warmup_msg)
        self.assertNotIn("stdgrad@example.com", warmup_msg)
        self.assertNotIn("brokenauth@example.com", warmup_msg)
        self.assertNotIn("FULLY AGED", warmup_msg)

        # Startup alert never says "Warmed" anywhere, and only shows ramp stage for stillwarming@
        self.assertNotIn("Warmed", startup_msg)
        self.assertIn("stillwarming@example.com", startup_msg)
        self.assertRegex(startup_msg, r"3-Week Warmup \(Day [56]/21")
        self.assertIn("fastgrad@example.com", startup_msg)
        self.assertNotIn("Aged (Warmed)", account_pool.get_warmup_stage_label({"id": id_fast_grad, "status": "active", "is_warmup_enabled": 2}, days_active=16))
        self.assertNotIn("Warmed", account_pool.get_warmup_stage_label({"id": id_std_grad, "status": "active", "is_warmup_enabled": 1}, days_active=30))

    def test_lead_icp_brand_author_guards_and_high_reply_copy(self):
        """Verify off-ICP trade/builder/agency filtering, WordPress /author/ leak guard, slug/brand normalization, QA casing fix, and multi-variant Touch 2-5 copy."""
        from core.lead_replenisher import (
            _extract_json_ld_details,
            _is_relevant_trade_site,
            _normalize_trade_company_name,
            _score_lead_priority,
            infer_owner_from_email,
            is_blocked_candidate_url,
            is_clean_lead_email,
            qualify_buyer_lead,
        )
        from core.sales_qa_gate import sales_qa_gate
        from core.sequence_manager import sequence_manager

        # 1. Wrong trades, free web builders, public works utilities, and web agency footer emails blocked
        self.assertFalse(_is_relevant_trade_site("ACT Carpet Cleaning & Upholstery Shampooing in Bakersfield CA", domain="actcarpet.com", title="ACT Carpet Cleaning"))
        self.assertFalse(_is_relevant_trade_site("Quality Clean Water free in-home water softener and filtration tests", domain="qualitycleanwater.com", title="Quality Clean Water"))
        self.assertFalse(_is_relevant_trade_site("Anthony's Furniture Restoration antique wood refinishing", domain="anthonys.com", title="Anthony's Furniture Restoration"))
        self.assertFalse(_is_relevant_trade_site("Davenport Waste Water Treatment sanitary sewer facility", domain="davenportiowa.com", title="Davenport Waste Water Treatment"))
        self.assertTrue(is_blocked_candidate_url("https://johnavandamme.wixsite.com/wastewaterspecialist"))
        self.assertTrue(is_blocked_candidate_url("https://www.davenportiowa.com/services/public_works/water/wastewater"))
        self.assertFalse(is_clean_lead_email("vawagency.com@gmail.com", website_domain="superiorrenovationsnc.com"))

        # 2. Company brand cleanup + owner inference (never from Yoast /author/ web-dev metadata)
        self.assertEqual(_normalize_trade_company_name("Higgins Plumbing, LLC"), "Higgins Plumbing")
        self.assertEqual(_normalize_trade_company_name("Ready Rooter Inc/ESP"), "Ready Rooter")
        self.assertEqual(_normalize_trade_company_name("B AND P GILLETTE"), "B & P Gillette")
        self.assertEqual(_normalize_trade_company_name("assureplumbingva"), "Assure Plumbing VA")
        self.assertEqual(_normalize_trade_company_name("brentsplumbingandheating"), "Brents Plumbing & Heating")
        self.assertEqual(_normalize_trade_company_name("AAA Well &amp; Pump Service, LLC."), "AAA Well & Pump Service")

        wp_jsonld = (
            '<script type="application/ld+json">{"@graph":[{"@type":"Organization","name":"Shogun Services"},'
            '{"@type":"Person","@id":"https://shogunservices.com/author/rohit/","name":"rohit"}]}</script>'
        )
        jld = _extract_json_ld_details(wp_jsonld)
        self.assertEqual(jld["company_name"], "Shogun Services")
        self.assertEqual(jld["founder"], "")
        self.assertEqual(infer_owner_from_email("dan@absoluteplumbingandboilers.com", "Absolute Plumbing & Boilers"), "Dan")
        self.assertEqual(infer_owner_from_email("brentschey@gmail.com", "Brent's Plumbing & Heating"), "Brent")
        self.assertEqual(infer_owner_from_email("info@si-restoration.com", "SI Restoration"), "")

        # 3. Unnamed low-signal freemail rejected unless operator proof present; custom domain outranks freemail
        ok_free_weak, _ = qualify_buyer_lead(
            company_name="Tiny Pipe Co",
            website="https://tinypipe.com",
            email="tinypipe@gmail.com",
            decision_maker="Owner",
            verification={"mx_valid": True, "status": "likely_valid", "confidence": 80, "has_spf": True, "has_dmarc": True, "high_bounce_risk": False},
            site_info={"email": "tinypipe@gmail.com", "email_on_site": True, "phone": "", "site_signals_meta": {"claims_247": False}},
            review_count=0,
        )
        self.assertFalse(ok_free_weak)
        self.assertGreater(
            _score_lead_priority("sam@vinciplumbing.net", "Sam", "24/7 emergency dispatch", phone="732-555-0100"),
            _score_lead_priority("tinypipe@gmail.com", "Owner", "24/7 emergency dispatch", phone="732-555-0100"),
        )

        # 4. Single-word brand greetings preserve capitalization in SalesQAGate; multi-variant Touch 2-4 vary cleanly
        qa_single = sales_qa_gate.grade_email(
            "plumbdogs after hours",
            "Hey Plumbdogs team,\n\nWhen emergency calls hit voicemail while your techs are out, most callers hang up and try another listing.\n\nOur missed-call text backup catches their address and damage photo automatically.\n\nOpen to a quick look on your phone?\n\n- Ansh",
            step=1,
        )
        self.assertTrue(qa_single["passed"], f"Single-word brand failed QA: {qa_single}")

        from database import save_campaign, save_lead
        cid_t = save_campaign("Water Test", "24/7 intake", "Water restoration", "Dallas, TX", '{"campaign_mode":"missed_call_restoration"}')
        lid_a = save_lead(cid_t, {"company_name": "Acme Restoration", "email": "sam@acmerest.com", "decision_maker": "Sam", "location": "Dallas, TX"})
        lid_b = save_lead(cid_t, {"company_name": "Apex Restoration", "email": "dan@apexrest.com", "decision_maker": "Dan", "location": "Austin, TX"})
        t2_a = asyncio.run(sequence_manager.generate_just_in_time_followup({"id": lid_a, "campaign_id": cid_t, "company_name": "Acme Restoration", "decision_maker": "Sam", "location": "Dallas, TX", "subject": "dallas calls"}, 2, None, None, skip_llm=True))
        t2_b = asyncio.run(sequence_manager.generate_just_in_time_followup({"id": lid_b, "campaign_id": cid_t, "company_name": "Apex Restoration", "decision_maker": "Dan", "location": "Austin, TX", "subject": "austin calls"}, 2, None, None, skip_llm=True))
        self.assertTrue(sales_qa_gate.grade_email(t2_a["subject"], t2_a["body"], step=2)["passed"])
        self.assertNotEqual(t2_a["body"], t2_b["body"])

    def test_primp_waf_rescue_customerservice_block_and_demo_reply_llm_fallback(self):
        """Verify customerservice@ block, @media-safe primp 403 multi-page rescue, Proofpoint/custom MX role scoring, slug/DM fixes, and LLM-down demo fallback."""
        import sys
        from types import ModuleType, SimpleNamespace
        from core.clean_copywriter import _safe_first_name
        from core.hunter_engine import _classify_mx_provider, score_email_confidence
        from core.lead_replenisher import (
            _segment_concatenated_slug,
            fetch_site_details,
            is_clean_lead_email,
        )
        from core.reply_agent import reply_agent

        # 1. Bureaucratic prefix block + slug '&' guard + non-person DM guard
        self.assertFalse(is_clean_lead_email("customerservice@legacyresto.com"))
        self.assertEqual(_segment_concatenated_slug("wdrgarland"), "Wdrgarland")
        self.assertEqual(_segment_concatenated_slug("brentsplumbingandheating"), "Brents Plumbing & Heating")
        self.assertEqual(_safe_first_name("Achievements"), "")
        self.assertEqual(_safe_first_name("Ratcliff Construction"), "")

        # 2. Proofpoint/Enterprise Gateway & custom SPF+DMARC MX pass on-site non-high-risk roles
        pp_provider = _classify_mx_provider("mx1-usg2.ppe-hosted.com")
        self.assertEqual(pp_provider, "Enterprise Gateway")
        c_pp, st_pp, _ = score_email_confidence(
            "info@borrichardson.com",
            {
                "domain": "borrichardson.com",
                "mx_valid": True,
                "mx_host": "mx1-usg2.ppe-hosted.com",
                "provider": pp_provider,
                "has_spf": True,
                "has_dmarc": True,
                "self_hosted_mx": False,
                "forwarding_mx": False,
            },
            on_site=True,
            smtp_state="unprobed",
        )
        self.assertEqual(st_pp, "likely_valid")
        self.assertGreaterEqual(c_pp, 66)

        c_cust, st_cust, _ = score_email_confidence(
            "info@masterrestorationguys.com",
            {
                "domain": "masterrestorationguys.com",
                "mx_valid": True,
                "mx_host": "masterrestorationguys.com",
                "provider": _classify_mx_provider("masterrestorationguys.com"),
                "has_spf": True,
                "has_dmarc": True,
                "self_hosted_mx": True,
                "forwarding_mx": False,
            },
            on_site=True,
            smtp_state="unprobed",
        )
        self.assertEqual(st_cust, "likely_valid")
        self.assertGreaterEqual(c_cust, 66)

        # 3. primp fallback rescues httpx 403 and still visits /contact even when homepage has CSS @media
        class _BlockedHttpxClient:
            def __init__(self, *a, **kw):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
            async def get(self, url, **kw):
                return SimpleNamespace(status_code=403, text="Forbidden", url=url)

        home_html = (
            "<html><head><title>Shield Water Restoration | Richardson TX</title>"
            "<style>@media (max-width:600px){body{margin:0;}}</style></head>"
            "<body><h1>24/7 Emergency Water Damage Restoration &amp; Flood Cleanup</h1>"
            "<p>Serving local homeowners fast.</p></body></html>"
        )
        contact_html = (
            "<html><body><h2>Contact Shield Water Restoration</h2>"
            "<p>Owned by Sam Miller. Reach dispatch at "
            "<a href='mailto:sam@shieldwater.com'>sam@shieldwater.com</a> or (469) 555-0192.</p>"
            "</body></html>"
        )

        class _FakePrimpClient:
            def __init__(self, *a, **kw):
                pass
            def get(self, u):
                if u.rstrip("/").endswith("/contact"):
                    return SimpleNamespace(status_code=200, text=contact_html, url=u)
                return SimpleNamespace(status_code=200, text=home_html, url=u)

        fake_primp_mod = ModuleType("primp")
        fake_primp_mod.Client = _FakePrimpClient

        with patch("core.lead_replenisher.httpx.AsyncClient", _BlockedHttpxClient), \
             patch.dict(sys.modules, {"primp": fake_primp_mod}), \
             patch("core.apollo_engine.apollo_engine.enrich_person_email", return_value={"email": ""}):
            det = asyncio.run(fetch_site_details("https://shieldwater.com/", require_water_icp=True))
        self.assertTrue(det["reachable"])
        self.assertEqual(det["email"], "sam@shieldwater.com")
        self.assertTrue(det["email_on_site"])
        self.assertEqual(det["decision_maker"], "Sam Miller")

        # 4. Hot-reply demo/preview fallback sends Loom + $97/mo trial even when Groq LLM raises 429
        orig_demo = settings.DEMO_VIDEO_URL
        orig_cal = settings.CALCOM_LINK
        settings.DEMO_VIDEO_URL = "https://www.loom.com/share/a6b0bf21350648dd910175b672adcf8f"
        settings.CALCOM_LINK = "https://calendly.com/example/15min"
        try:
            conn = get_connection()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Restoration Test', 'Missed-call capture', 'Water Damage', 'active')"
            )
            cid = cur.lastrowid
            cur.execute(
                "INSERT INTO leads (campaign_id, company_name, website, email, decision_maker, status) VALUES (?, 'Shield Water Restoration', 'https://shieldwater.com', 'sam@shieldwater.com', 'Sam Miller', 'contacted')",
                (cid,),
            )
            lid = cur.lastrowid
            cur.execute(
                "INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status) VALUES (?, 'email', 'after hours calls', 'hi', 1, 'sent')",
                (lid,),
            )
            conn.commit()
            conn.close()

            with patch("core.reply_agent.llm.generate_json", side_effect=RuntimeError("groq_429")):
                res = asyncio.run(
                    reply_agent.analyze_and_respond(
                        lead_id=lid,
                        reply_text="Yes please send the preview link",
                        reply_from_email="sam@shieldwater.com",
                        reply_from_name="Sam Miller",
                        dry_run=True,
                    )
                )
            self.assertIn("ATTACH_DEMO_VIDEO", res.get("executed_actions") or [])
            self.assertIn("BUILD_CUSTOM_INTAKE_MOCKUP", res.get("executed_actions") or [])
            self.assertNotEqual(res.get("intent"), "NEEDS_HUMAN_REVIEW")
            body = res.get("recommended_response") or ""
            self.assertIn("https://www.loom.com/share/a6b0bf21350648dd910175b672adcf8f", body)
            self.assertIn("$39/mo", body)
            self.assertIn("7 days", body.lower())
        finally:
            settings.DEMO_VIDEO_URL = orig_demo
            settings.CALCOM_LINK = orig_cal

    def test_150min_daily_send_cap_and_oneday_laptop_boot_burst(self):
        """Verify <=150m full-day pacing across all inboxes, 1-day elapsed immediate laptop-open burst, and open-laptop fast IMAP polling."""
        from datetime import datetime as _real_dt
        from zoneinfo import ZoneInfo
        from core.account_pool import account_pool
        from core.auto_scheduler import auto_scheduler
        from core.sequence_manager import SequenceManager, sequence_manager
        from database import add_email_account, get_connection, save_campaign, save_lead, save_outreach, set_system_state

        pt_tz = ZoneInfo("America/Los_Angeles")

        class _MorningDT(_real_dt):
            fixed_now = _real_dt(2026, 12, 21, 8, 0, 0, tzinfo=pt_tz)

            @classmethod
            def now(cls, tz=None):
                return cls.fixed_now if tz is None else cls.fixed_now.astimezone(tz)

        # 1. Pacing uses 10 minutes (600s) apart so 30/inbox fits cleanly inside 420-min (5 AM - Noon) weekday window
        with patch("core.sequence_manager.datetime", _MorningDT):
            cd_early = SequenceManager.compute_effective_cooldown_seconds(remaining_capacity=390, active_accounts=13)
        self.assertEqual(cd_early, 600)
        self.assertLess(29 * (cd_early / 60.0), 420)

        # 2. When >=1 day (25h) elapsed since previous cold send, _is_immediate_full_day_burst() activates
        #    inside valid weekday 5 AM - Noon hours (and NEVER violates tier=0 outside-hours holds)
        set_system_state("daily_immediate_burst_pt", "")
        acc_id = add_email_account("burst@testdom.io", "burst@testdom.io", "pw", daily_limit=30, is_warmup=0)
        cid = save_campaign("Water Burst", "Missed call backup", "Water damage restoration", "Dallas, TX")
        prev_lid = save_lead(cid, {"company_name": "Prior Shop", "email": "owner@priorshop.com", "location": "Dallas, TX", "lead_score": 90})
        new_lid = save_lead(cid, {"company_name": "Night Owl Restoration", "email": "joe@nightowlrest.com", "decision_maker": "Joe", "location": "Los Angeles, CA", "lead_score": 92})
        conn = get_connection()
        conn.execute("UPDATE email_accounts SET created_at = datetime('now', '-30 days') WHERE id = ?", (acc_id,))
        conn.execute("UPDATE leads SET status = 'contacted', assigned_account_id = ? WHERE id = ?", (acc_id, prev_lid))
        conn.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 'prev', 'prev body', 1, 'sent', datetime('now', '-25 hours'))",
            (prev_lid, acc_id),
        )
        conn.commit()
        conn.close()
        save_outreach(
            new_lid,
            "email",
            "los angeles after hours",
            "Hey Joe,\n\nNothing changes with your existing phone number or crew routine, and your techs install zero new apps - our missed-call text catches unanswered callers for their address and damage photo while we only work with one restoration company per area in Los Angeles.\n\nOpen to a quick look at how it works?\n\n- Ansh",
            step=1,
        )
        account_pool.invalidate_cache()
        self.assertTrue(sequence_manager._is_immediate_full_day_burst())

        sent_calls = []

        async def _fake_send(to_email, **kw):
            sent_calls.append(to_email)
            return {"success": True, "simulated": False, "account_used": "burst@testdom.io", "account_id": acc_id, "message_id": "<b1>"}

        async def _fake_poll(*a, **k):
            return {"new_replies_found": 0}

        try:
            # Tier 0 (outside weekday 5 AM - noon) MUST hold cleanly even with burst active
            with patch("core.sequence_manager.evaluate_prospect_send_timing", return_value={"allowed": False, "is_peak": False, "tier": 0, "reason": "8:45 PM PST (Outside weekday 5 AM - noon)"}), \
                 patch("core.safe_mailer.safe_mailer.send_plain_email", side_effect=_fake_send), \
                 patch("core.imap_poller.imap_poller.poll_all_accounts", side_effect=_fake_poll):
                res_held = asyncio.run(sequence_manager.run_daily_outreach_cycle())
            self.assertEqual(res_held["new_leads_contacted"], 0)
            self.assertGreaterEqual(res_held["held_outside_hours"], 1)

            # Tier 1 inside weekday window dispatches immediately
            with patch("core.sequence_manager.evaluate_prospect_send_timing", return_value={"allowed": True, "is_peak": False, "tier": 1, "minutes_to_next_peak": 60, "reason": "8:30 AM PT Weekday window"}), \
                 patch("core.safe_mailer.safe_mailer.send_plain_email", side_effect=_fake_send), \
                 patch("core.imap_poller.imap_poller.poll_all_accounts", side_effect=_fake_poll):
                res = asyncio.run(sequence_manager.run_daily_outreach_cycle())
            self.assertEqual(res["new_leads_contacted"], 1)
            self.assertEqual(sent_calls, ["joe@nightowlrest.com"])
        finally:
            account_pool.invalidate_cache()

    def test_autonomous_trial_closer_multi_turn_and_money_only_handoff(self):
        """Verify AI converses multi-turn toward free trial without uninvited calls, and sets human_handoff=1 strictly for money/purchase or explicit meeting requests."""
        import json
        from core.campaign_profile import get_campaign_conversion_progress, resolve_campaign_profile
        from core.reply_agent import is_money_or_purchase_inquiry, reply_agent
        from core.telegram_dot import telegram_dot
        from database import add_email_account, get_connection, get_recent_agent_goals, save_campaign, save_lead, save_outreach

        # 1. Pure free-trial phrases must stay autonomous; payment/invoice/buy triggers money handoff
        self.assertFalse(is_money_or_purchase_inquiry("How do I start the 7-day free trial?", intent="QUESTION"))
        self.assertTrue(is_money_or_purchase_inquiry("We want to buy the annual plan, please send invoice / Stripe link", intent="ASYNC_DEAL_READY"))

        acc_id = add_email_account("founder@saasapp.io", "founder@saasapp.io", "pw", daily_limit=30, is_warmup=0)
        cid = save_campaign(
            "FieldOps SaaS Free Trial",
            "7-day free trial for FieldOps dispatch software",
            "B2B HVAC & Electrical Software Buyers",
            "United States",
            {"campaign_mode": "general_b2b", "conversion_goal": "free_trial", "target_conversions": 50, "trial_url": "https://app.fieldops.example/trial"},
        )
        prof = resolve_campaign_profile(campaign_id=cid)
        self.assertEqual(prof["conversion_goal"], "free_trial")
        self.assertEqual(prof["target_conversions"], 50)
        self.assertEqual(prof["trial_url"], "https://app.fieldops.example/trial")

        lid = save_lead(cid, {"company_name": "VoltFlow Electric", "email": "alex@voltflow.example", "decision_maker": "Alex", "location": "Austin, TX"})
        conn = get_connection()
        conn.execute("UPDATE leads SET status = 'contacted', assigned_account_id = ? WHERE id = ?", (acc_id, lid))
        conn.commit()
        conn.close()
        save_outreach(lid, "email", "field dispatch note", "Hi Alex,\n\nWe help shops cut dispatch paperwork.\n\n- Ansh", step=1)
        conn = get_connection()
        conn.execute("UPDATE outreach SET status = 'sent', account_id = ?, sent_at = datetime('now', '-1 day') WHERE lead_id = ? AND sequence_step = 1", (acc_id, lid))
        conn.commit()
        conn.close()

        orig_cal = settings.CALCOM_LINK
        settings.CALCOM_LINK = "https://calendly.com/example/15min"
        try:
            # Turn 1: Objection handled asynchronously with zero uninvited Calendly link, human_handoff stays 0
            turn1_llm = [
                {
                    "intent": "OBJECTION",
                    "is_hot_lead": True,
                    "chosen_actions": ["NONE"],
                    "recommended_response": "Hi Alex,\n\nMakes total sense — most teams we talk to already use Jobber. FieldOps plugs right beside it with zero workflow changes so you can test it on our 7-day free trial with zero risk.\n\nWant me to send the direct trial access link?\n\nThanks,\nAnsh",
                    "reasoning": "Overcame existing-tool objection cleanly without pushing a call.",
                },
                {"send_ok": True, "reason": "ok"},
            ]
            with patch("core.reply_agent.llm.generate_json", side_effect=turn1_llm), \
                 patch.object(reply_agent, "_spawn_bg", side_effect=lambda coro: coro.close() if hasattr(coro, "close") else None):
                r1 = asyncio.run(reply_agent.analyze_and_respond(lid, "We already use Jobber, why bother switching?", reply_from_email="alex@voltflow.example"))
            self.assertEqual(r1["intent"], "OBJECTION")
            self.assertNotIn("calendly.com", (r1["recommended_response"] or "").lower())
            conn = get_connection()
            row_t1 = dict(conn.execute("SELECT status, human_handoff FROM leads WHERE id = ?", (lid,)).fetchone())
            conn.close()
            self.assertEqual(row_t1["human_handoff"], 0)

            # Turn 2: Prospect accepts free trial while LLM is rate-limited -> closes into trial_active, human_handoff stays 0!
            with patch("core.reply_agent.llm.generate_json", side_effect=RuntimeError("groq_429")), \
                 patch.object(reply_agent, "_spawn_bg", side_effect=lambda coro: coro.close() if hasattr(coro, "close") else None):
                r2 = asyncio.run(reply_agent.analyze_and_respond(lid, "Sure, send me the free trial link to try", reply_from_email="alex@voltflow.example"))
            self.assertEqual(r2["intent"], "ASYNC_DEAL_READY")
            self.assertIn("https://app.fieldops.example/trial", r2["recommended_response"])
            self.assertNotIn("calendly.com", (r2["recommended_response"] or "").lower())
            conn = get_connection()
            row_t2 = dict(conn.execute("SELECT status, human_handoff FROM leads WHERE id = ?", (lid,)).fetchone())
            conn.close()
            self.assertEqual(row_t2["status"], "trial_active")
            self.assertEqual(row_t2["human_handoff"], 0)
            self.assertEqual(get_campaign_conversion_progress(cid)["converted"], 1)

            # Turn 3: Prospect mentions money/paying/Stripe -> hands off IMMEDIATELY (human_handoff=1)!
            with patch("core.reply_agent.llm.generate_json", side_effect=RuntimeError("groq_429")), \
                 patch.object(reply_agent, "_spawn_bg", side_effect=lambda coro: coro.close() if hasattr(coro, "close") else None):
                r3 = asyncio.run(reply_agent.analyze_and_respond(lid, "We love it and are ready to pay for 10 seats, please send the invoice or Stripe checkout link", reply_from_email="alex@voltflow.example"))
            self.assertEqual(r3["intent"], "NEEDS_HUMAN_REVIEW")
            conn = get_connection()
            row_t3 = dict(conn.execute("SELECT status, human_handoff FROM leads WHERE id = ?", (lid,)).fetchone())
            conn.close()
            self.assertEqual(row_t3["status"], "hot_deal_in_progress")
            self.assertEqual(row_t3["human_handoff"], 1)

            # Telegram Dot Hindi/English goal command updates target_conversions=50 & locks autonomous money-only handoff
            sent_dot = []
            async def _fake_dot_send(cid_t, txt_t, **kw):
                sent_dot.append(txt_t)
                return {"ok": True}
            with patch.object(telegram_dot, "is_authorized", return_value=True), \
                 patch.object(telegram_dot, "send_message", side_effect=_fake_dot_send), \
                 patch("core.auto_scheduler.auto_scheduler._get_active_campaign_ids", return_value=[cid]):
                asyncio.run(telegram_dot.handle_message({"chat": {"id": 12345}, "from": {"id": 12345}, "text": "mere software ke liye 50 free trial laa ke de"}))
            self.assertTrue(any("50 Free Trials" in m and "money/payment/purchase" in m for m in sent_dot))
            goals = get_recent_agent_goals(limit=5)
            self.assertTrue(any(g["goal_type"] == "conversion_goal" and "50 free trials" in g["goal_text"].lower() for g in goals))

            # Hygiene & anti-poison guards: customercare@, zplumberz, getphound, $497 memory, chat widget wording
            from core.clean_copywriter import _safe_first_name
            from core.feedback_loop import second_brain
            from core.lead_replenisher import _extract_factual_site_signal, is_blocked_candidate_url, is_clean_lead_email
            self.assertFalse(is_clean_lead_email("customercare@legacyresto.com"))
            self.assertFalse(is_clean_lead_email("newhaven@zplumberz.com"))
            self.assertTrue(is_blocked_candidate_url("https://www.zplumberz.com/newhaven/"))
            self.assertEqual(_safe_first_name("getphound"), "")
            self.assertFalse(second_brain._is_clean_memory("Mention $497 setup and $99/month pricing"))
            sig_clean = _extract_factual_site_signal("We offer 24/7 emergency water restoration across Dallas.", is_restoration=True)
            self.assertNotIn("instant chat", sig_clean.lower())
            self.assertNotIn("widget", sig_clean.lower())

            # Strict human_handoff=1 send block: neither SafeMailer nor ReactivationAgent may send automatically
            from core.reactivation_agent import reactivation_agent
            from core.safe_mailer import safe_mailer
            conn = get_connection()
            conn.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, reply_snippet, sent_at) VALUES (?, ?, 'email', 'Re: note', '', 99, 'replied', 'From alt@voltflow.example', datetime('now', '-3 days'))",
                (lid, acc_id),
            )
            conn.commit()
            conn.close()
            blk_primary = asyncio.run(safe_mailer.send_plain_email("alex@voltflow.example", "Re: note", "auto ping", is_reply=True))
            blk_alt = asyncio.run(safe_mailer.send_plain_email("alt@voltflow.example", "Re: note", "auto ping", is_reply=True))
            self.assertFalse(blk_primary["success"])
            self.assertTrue(blk_primary.get("held"))
            self.assertIn("human handoff", (blk_primary.get("error") or "").lower())
            self.assertFalse(blk_alt["success"])
            self.assertIn("human handoff", (blk_alt.get("error") or "").lower())
            with patch("core.imap_poller.imap_poller.poll_all_accounts", return_value={"new_replies_found": 0}):
                react_out = asyncio.run(reactivation_agent.sweep_and_reactivate_leads())
            self.assertEqual(react_out.get("reactivated_count", 0), 0)
        finally:
            settings.CALCOM_LINK = orig_cal

    def test_reels_upgrade_deep_intel_lookalike_doorway_and_no_reply_guard(self):
        """Verify sub-7B model guard, deep website intel, doorway/phone-glued bounce blocks, Lookalike Twin scoring, 1-call batch Touch1, fake-reply Touch2 guard, LinkedIn DM assist, and bare 'No' decline handling."""
        from types import SimpleNamespace
        from core.clean_copywriter import _extract_concrete_site_fact, generate_touch1_batch
        from core.lead_replenisher import _extract_rich_company_intel, is_clean_lead_email, is_doorway_slug_str, qualify_buyer_lead
        from core.llm_client import is_capable_local_model
        from core.lookalike_engine import lookalike_engine
        from core.multichannel_assist import build_linkedin_and_dm_copy, get_ready_multichannel_queue
        from core.reply_agent import is_polite_decline_reply, reply_agent
        from core.sequence_manager import sequence_manager
        from database import save_campaign, save_lead, save_outreach

        # 1. Sub-7B Ollama model gate blocks llama3.2:1b while permitting >=7B models
        self.assertFalse(is_capable_local_model("llama3.2:1b"))
        self.assertFalse(is_capable_local_model("qwen2.5:3b"))
        self.assertTrue(is_capable_local_model("llama3.3"))
        self.assertTrue(is_capable_local_model("qwen2.5:7b"))

        # 2. Phone-glued emails, typos & Hostinger persona+trade SEO doorways rejected
        self.assertFalse(is_clean_lead_email("469-466-2424info@icsrecon.com", website_domain="icsrecon.com"))
        self.assertFalse(is_clean_lead_email("neweraremdiation@yahoo.com"))
        self.assertTrue(is_doorway_slug_str("lockewaterpros"))
        self.assertTrue(is_doorway_slug_str("forrestwaterrescue"))
        self.assertTrue(is_doorway_slug_str("emmettfloodrecovery"))
        self.assertTrue(is_doorway_slug_str("eastwoodflooddamagewestroxbury"))
        self.assertFalse(is_doorway_slug_str("beardedplumber"))

        ok_door, reason_door = qualify_buyer_lead(
            company_name="Locke Water Pros",
            website="https://lockewaterpros.com",
            email="info@lockewaterpros.com",
            decision_maker="Owner",
            verification={"mx_valid": True, "status": "likely_valid", "confidence": 66, "has_spf": True, "has_dmarc": True, "high_bounce_risk": False, "provider": "Hostinger / Namecheap"},
            review_count=0,
        )
        self.assertFalse(ok_door)
        self.assertEqual(reason_door, "dirty_or_offtopic_email")

        ok_host, reason_host = qualify_buyer_lead(
            company_name="Oakwood Piping",
            website="https://oakwoodpiping.com",
            email="info@oakwoodpiping.com",
            decision_maker="Owner",
            verification={"mx_valid": True, "status": "likely_valid", "confidence": 66, "has_spf": True, "has_dmarc": True, "high_bounce_risk": False, "provider": "Hostinger / Namecheap"},
            review_count=0,
        )
        self.assertFalse(ok_host)
        self.assertIn("hostinger", reason_host)

        # 3. Deep Website Fact Reader extracts real heritage, services & live answering service blocker (never 'Active 2026 web presence' copy)
        site_html = (
            "<html><head><title>Sarasota Repipe & Well Pump Co | Family-Owned Since 2004</title></head>"
            "<body><h1>Repiping &amp; Well Pump Repair in Sarasota</h1>"
            "<p>Family-owned and locally operated since 2004. Office hours Mon-Fri 8am-5pm. Fill out our contact form for estimates.</p>"
            "<footer>Links: mold remediation disclaimer</footer></body></html>"
        )
        site_txt = "Sarasota Repipe & Well Pump Co Family-Owned Since 2004 Repiping & Well Pump Repair Mon-Fri 8am-5pm contact form mold remediation"
        intel = _extract_rich_company_intel(raw_html=site_html, plain_text=site_txt, url="https://sarasotawell.com", is_restoration=True)
        self.assertIn("well pump repair", intel["services"])
        self.assertIn("repiping", intel["services"])
        self.assertNotIn("mold remediation", intel["services"])
        self.assertEqual(intel["ownership_note"], "family-owned")
        self.assertEqual(intel["years_or_founded"], "operating since 2004")
        self.assertFalse(intel["has_live_answering_service"])

        fact_line = _extract_concrete_site_fact("Active 2026 web presence", "Sarasota Well Co", "Sarasota", is_water=True, company_intel=intel)
        self.assertNotIn("active 2026 web presence", fact_line.lower())
        self.assertTrue("mon-fri" in fact_line.lower() or "2004" in fact_line.lower() or "well pump" in fact_line.lower())

        live_ans_intel = _extract_rich_company_intel(plain_text="An actual person answers the phone 24/7/365 at Puddles Restoration!", is_restoration=True)
        self.assertTrue(live_ans_intel["has_live_answering_service"])
        ok_live, reason_live = qualify_buyer_lead(
            company_name="Puddles Restoration",
            website="https://puddlesrestoration.com",
            email="sam@puddlesrestoration.com",
            decision_maker="Sam",
            verification={"mx_valid": True, "status": "verified", "confidence": 96, "has_spf": True, "has_dmarc": True, "high_bounce_risk": False},
            site_info={"company_intel": live_ans_intel},
            review_count=40,
        )
        self.assertFalse(ok_live)
        self.assertEqual(reason_live, "already_has_247_live_answering")

        # 4. Lookalike Twin Engine learns from seeded/won client & boosts twins; LinkedIn DM assist produces 1-on-1 message
        cid = save_campaign("Water Rescue", "24/7 missed-call recovery", "Independent Plumbing & Well", "Athens, GA", '{"campaign_mode":"missed_call_restoration"}')
        lookalike_engine.add_best_client_seed(cid, company_name="Athens Plumbing & Well Service", website="https://athens-plum.vercel.app", notes="independent well pump and repipe shop")
        prof = lookalike_engine.build_lookalike_profile(cid)
        self.assertIn("Athens Plumbing & Well Service", prof["seed_companies"])
        twin_delta, twin_reason, twin_skip = lookalike_engine.score_lookalike_match(
            company_name="Sarasota Repipe & Well Pump",
            email="dan@sarasotawell.com",
            decision_maker="Dan",
            review_count=32,
            company_intel=intel,
            profile=prof,
        )
        self.assertFalse(twin_skip)
        self.assertGreater(twin_delta, 15.0)
        self.assertIn("Athens Plumbing", twin_reason)

        lid_mc = save_lead(cid, {
            "company_name": "Sarasota Well Co",
            "email": "dan@sarasotawell.com",
            "decision_maker": "Dan",
            "location": "Sarasota, FL",
            "company_intel": intel,
            "social_profiles": {"linkedin": "https://www.linkedin.com/company/sarasota-well"},
            "lead_score": 92,
        })
        mc_queue = get_ready_multichannel_queue(campaign_id=cid, limit=5)
        self.assertEqual(len(mc_queue), 1)
        self.assertIn("linkedin.com/company/sarasota-well", mc_queue[0]["linkedin_url"])
        mc_pack = build_linkedin_and_dm_copy({"company_name": "Sarasota Well Co", "decision_maker": "Dan", "company_intel": intel})
        self.assertIn("Hi Dan", mc_pack["linkedin_connection_note"])
        self.assertLessEqual(len(mc_pack["linkedin_connection_note"]), 275)

        # 5. Bare "No" is classified deterministically as POLITE_DECLINE (not_interested, human_handoff=0), never hot_deal_in_progress
        self.assertTrue(is_polite_decline_reply("No"))
        self.assertTrue(is_polite_decline_reply("Nope."))
        no_lid = save_lead(cid, {"company_name": "Martin Flood Co", "email": "robin@martinflood.com", "decision_maker": "Robin"})
        res_no = asyncio.run(reply_agent.analyze_and_respond(no_lid, "No", reply_from_email="robin@martinflood.com"))
        self.assertEqual(res_no["intent"], "POLITE_DECLINE")
        conn = get_connection()
        row_no = conn.execute("SELECT status, human_handoff FROM leads WHERE id = ?", (no_lid,)).fetchone()
        conn.close()
        self.assertEqual(row_no["status"], "not_interested")
        self.assertEqual(int(row_no["human_handoff"] or 0), 0)

        # 6. Batched Touch 1 writes multiple researched emails in ONE LLM call & Touch 2 rejects fake-reply hallucinations
        batch_specs = [
            {"company_name": "Sarasota Well Co", "city": "Sarasota", "decision_maker": "Dan", "company_intel": intel},
            {"company_name": "Apex Pipe Pros", "city": "Dallas", "decision_maker": "Tyler", "pitch_angle": "daytime Mon-Fri hours with form-only requests"},
        ]
        fake_batch_json = {
            "emails": [
                {"idx": 0, "subject": "sarasota well hours", "body": "Hi Dan,\n\nSaw Sarasota Well Co is family-owned operating since 2004 handling repiping and well pump calls Mon-Fri. When urgent leaks ring after 5pm while crews are out, homeowners hate waiting for callbacks. Adding a simple text step behind your current line grabs their address and damage photos straight to your dispatch cell automatically.\n\nWorth seeing a quick example on your phone?\n\n- Ansh"},
                {"idx": 1, "subject": "apex pipe intake", "body": "Hi Tyler,\n\nNoticed Apex Pipe Pros sends after-hours inquiries through a web contact form without an instant text option. When a burst pipe call arrives late while techs are busy, adding an immediate text behind your existing phone captures the homeowner address and damage photo upfront before they look elsewhere.\n\nOpen to seeing how that runs behind your current number?\n\n- Ansh"},
            ]
        }
        with patch("core.clean_copywriter.llm.generate_json", return_value=fake_batch_json) as mock_batch_llm:
            batch_out = asyncio.run(generate_touch1_batch(batch_specs))
        self.assertEqual(mock_batch_llm.call_count, 1)
        self.assertEqual(len(batch_out), 2)
        self.assertIn("2004", batch_out[0]["body"])
        self.assertIn("contact form", batch_out[1]["body"])

        save_outreach(lid_mc, "email", "sarasota well hours", "Hi Dan,\n\nQuick question.", step=1)
        with patch("core.llm_client.llm.generate_json", return_value={"body": "Hi Dan,\n\nI understand you've got 24/7 coverage and don't need another solution.\n\n- Ansh"}):
            fu2 = asyncio.run(sequence_manager.generate_just_in_time_followup({"id": lid_mc, "campaign_id": cid, "company_name": "Sarasota Well Co", "decision_maker": "Dan", "location": "Sarasota, FL", "subject": "sarasota well hours"}, 2, None, None))
        self.assertNotIn("i understand you've got", fu2["body"].lower())

    def test_60day_feb25_client_checkpoint_yes_continue_and_no_shutdown(self):
        """Verify Feb 25, 2027 Telegram Yes/No option prompt, Yes continuation, and No full shutdown."""
        from core.auto_scheduler import auto_scheduler
        from core.telegram_dot import telegram_dot
        from database import get_kill_switch_status, get_system_state, set_system_state

        cp0 = auto_scheduler.get_client_checkpoint_state(today_override="2027-02-24")
        self.assertEqual(cp0["date"], "2027-02-25")
        self.assertEqual(cp0["status"], "active")
        self.assertFalse(cp0["due_now"])
        self.assertFalse(asyncio.run(auto_scheduler._maybe_prompt_60d_client_checkpoint(today_override="2027-02-24")))

        sent_tg = []
        async def _cap_msg(chat_id, text, reply_markup=None):
            sent_tg.append({"chat_id": str(chat_id), "text": text, "reply_markup": reply_markup})
            return True

        with patch.object(telegram_dot, "default_reply_chat_id", return_value="1782280471"), \
             patch.object(telegram_dot, "send_message", side_effect=_cap_msg):
            prompted = asyncio.run(auto_scheduler._maybe_prompt_60d_client_checkpoint(today_override="2027-02-25"))
            self.assertTrue(prompted)
            # Duplicate call does not re-spam once awaiting_decision
            self.assertFalse(asyncio.run(auto_scheduler._maybe_prompt_60d_client_checkpoint(today_override="2027-02-25")))

        self.assertEqual(len(sent_tg), 1)
        self.assertIn("Did you get a client from this agent?", sent_tg[0]["text"])
        kb = sent_tg[0]["reply_markup"]["inline_keyboard"]
        self.assertEqual(kb[0][0]["callback_data"], "checkpoint:yes")
        self.assertEqual(kb[1][0]["callback_data"], "checkpoint:no")
        self.assertEqual(get_system_state("client_checkpoint_status"), "awaiting_decision")
        self.assertFalse(auto_scheduler.should_run_today())

        # Option A: Clicking inline Yes button keeps all operations running
        with patch.object(telegram_dot, "is_authorized", return_value=True), \
             patch.object(telegram_dot, "answer_callback", return_value=None), \
             patch.object(telegram_dot, "send_message", side_effect=_cap_msg):
            asyncio.run(telegram_dot.handle_callback_query({
                "id": "cb_yes",
                "data": "checkpoint:yes",
                "from": {"id": "1782280471"},
                "message": {"chat": {"id": "1782280471"}},
            }))
        self.assertEqual(get_system_state("client_checkpoint_status"), "continued_yes")
        self.assertFalse(get_kill_switch_status())
        self.assertTrue(auto_scheduler.should_run_today())

        # Option B: Re-arm awaiting_decision and reply typed "No" -> full shutdown
        set_system_state("client_checkpoint_status", "awaiting_decision")
        with patch.object(telegram_dot, "is_authorized", return_value=True), \
             patch.object(telegram_dot, "send_message", side_effect=_cap_msg), \
             patch.object(auto_scheduler, "perform_full_system_shutdown", wraps=auto_scheduler.perform_full_system_shutdown) as mock_shut:
            asyncio.run(telegram_dot.handle_message({
                "chat": {"id": "1782280471"},
                "from": {"id": "1782280471"},
                "text": "No",
            }))
        self.assertEqual(mock_shut.call_count, 1)
        self.assertEqual(get_system_state("client_checkpoint_status"), "shutdown_no")
        self.assertTrue(get_kill_switch_status())
        self.assertFalse(auto_scheduler.should_run_today())
        cycle_blocked = asyncio.run(auto_scheduler.trigger_cycle_now("manual"))
        self.assertEqual(cycle_blocked["status"], "paused_for_60d_checkpoint")

    def test_anti_cringe_name_typo_bounce_and_quota_guards(self):
        """Verify License/Experienced tokens blocked, typo/phone emails rejected while 247plumbing@ kept, cross-lead bounced email blocked, unverified 24/7 blocked, and zero canned catchline."""
        from core.clean_copywriter import _normalize_company_label, _safe_first_name, generate_dynamic_touch1, generate_touch1_batch
        from core.lead_replenisher import infer_owner_from_email, is_clean_lead_email
        from core.llm_client import llm
        from core.sales_qa_gate import sales_qa_gate
        from core.sequence_manager import sequence_manager
        from database import save_campaign, save_lead

        # 1. Cringe name tokens & multi-person names handled safely
        self.assertEqual(_safe_first_name("License"), "")
        self.assertEqual(_safe_first_name("Licenses"), "")
        self.assertEqual(_safe_first_name("Experienced Team"), "")
        self.assertEqual(_safe_first_name("Jose Sosa, Abriel Deedrick-Sosa"), "Jose")
        self.assertEqual(infer_owner_from_email("alexandria@joedebelak.com", "Joe Debelak"), "Alexandria")
        self.assertEqual(infer_owner_from_email("jadin@aquatechduluth.com", "Aquatech Duluth"), "Jadin")
        self.assertEqual(_normalize_company_label("Nhs Plumbing Andgas"), "Nhs Plumbing & Gas")
        self.assertEqual(_normalize_company_label("Jandn Plumbing Andgeneralcontracting"), "Jandn Plumbing & General Contracting")

        # 2. Broken scraped typos blocked without false-blocking real digit brands like 247plumbing@
        self.assertFalse(is_clean_lead_email("nfo@burkhardtheating.com", website_domain="burkhardtheating.com"))
        self.assertFalse(is_clean_lead_email("469-466-2424info@icsrecon.com", website_domain="icsrecon.com"))
        self.assertFalse(is_clean_lead_email("4694662424info@icsrecon.com", website_domain="icsrecon.com"))
        self.assertTrue(is_clean_lead_email("247plumbing@gmail.com"))

        # 3. QA Gate catches Hi License, Hi Experienced, stale boilerplate & unverified 24/7 claim
        qa_lic = sales_qa_gate.grade_email("quick q", "Hi License,\n\nWe help crews catch calls.\n\n- Ansh", step=1)
        self.assertFalse(qa_lic["passed"])
        qa_247 = sales_qa_gate.grade_email(
            "quick q",
            "Hi Erick,\n\nNoticed you advertise 24/7 emergency dispatch.\n\n- Ansh",
            step=1,
            company_intel={"claims_247": False},
        )
        self.assertFalse(qa_247["passed"])
        self.assertIn("hallucination:unverified_247_claim", qa_247["issues"])

        # 4. Deterministic fallback & exhausted-batch fallback never use stale catchphrase or burn extra LLM calls
        t1 = asyncio.run(generate_dynamic_touch1(
            company_name="Aquatech Duluth",
            city="Duluth, MN",
            decision_maker="License",
            offer="Missed-call SMS & photo intake",
            icp="Independent plumbers",
            company_intel={"services": ["sewer & drain clearing"], "ownership_note": "family-owned", "claims_247": False},
            skip_llm=True,
        ))
        self.assertTrue(t1["body"].startswith("Hey Aquatech Duluth team,"), t1["body"])
        self.assertNotIn("license", t1["body"].lower())
        self.assertNotIn("where catching the first call matters", t1["body"].lower())
        self.assertNotIn("24/7", t1["body"].lower())

        with patch("core.clean_copywriter.llm.generate_json", return_value={}) as mock_llm:
            out_batch = asyncio.run(generate_touch1_batch([
                {"company_name": "Nhs Plumbing Andgas", "city": "Charleston, SC", "decision_maker": "Nick"},
                {"company_name": "Daynight Plumbing", "city": "Austin, TX", "decision_maker": "License"},
            ]))
        self.assertEqual(mock_llm.call_count, 1)
        self.assertEqual(len(out_batch), 2)
        self.assertNotIn("Andgas", out_batch[0]["body"])
        self.assertNotIn("Hi License", out_batch[1]["body"])

        # 5. Cross-lead bounced email helper blocks duplicate bounced address on another lead row
        cid = save_campaign("Water Rescue QA", "Missed-call backup", "Plumbers", "Austin, TX", '{"campaign_mode":"missed_call_restoration"}')
        l1 = save_lead(cid, {"company_name": "Mueller One", "email": "deadmueller@gmail.com"})
        conn = get_connection()
        cur = conn.cursor()
        cur.execute("INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status) VALUES (?, 'email', 'q', 'b', 1, 'bounced')", (l1,))
        cur.execute("INSERT INTO leads (campaign_id, company_name, email, status) VALUES (?, 'Mueller Two', 'deadmueller@gmail.com', 'ready_for_outreach')", (cid,))
        l2 = cur.lastrowid
        conn.commit()
        bounced_set = sequence_manager._get_bounced_emails(cur)
        conn.close()
        self.assertIn("deadmueller@gmail.com", bounced_set)
        self.assertTrue(l2 > l1)

        # 6. Gemini backup caller passes native JSON config and skips thought parts cleanly
        captured_payloads = []
        class _FakeGemResp:
            status_code = 200
            text = ""
            def json(self):
                return {
                    "candidates": [{
                        "content": {
                            "parts": [
                                {"text": "internal thought trace", "thought": True},
                                {"text": '{"subject": "quick q", "body": "Hi there,"}'},
                            ]
                        }
                    }]
                }
        class _FakeGemClient:
            def __init__(self, *a, **kw): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def post(self, url, json=None, **kw):
                captured_payloads.append((url, json))
                return _FakeGemResp()

        with patch.object(llm, "gemini_key", "test-gem-key"), \
             patch("core.llm_client.httpx.AsyncClient", _FakeGemClient):
            gem_out = asyncio.run(llm._call_gemini("Write JSON", "System", json_mode=True))
        self.assertEqual(gem_out, '{"subject": "quick q", "body": "Hi there,"}')
        self.assertEqual(captured_payloads[0][1]["generationConfig"]["responseMimeType"], "application/json")

    def test_reel_general_b2b_stale_site_detector_and_multichannel_icp(self):
        """Verify outdated site detection (no viewport, old copyright, http://) and dynamic LinkedIn/email copy for non-restoration B2B campaigns like dental website redesign."""
        from core.clean_copywriter import generate_dynamic_touch1
        from core.lead_replenisher import _extract_factual_site_signal, _extract_rich_company_intel
        from core.multichannel_assist import build_linkedin_and_dm_copy
        from database import save_campaign, save_lead

        old_clinic_html = (
            "<html><head><title>Lone Star Smiles | Family & Cosmetic Dentistry</title></head>"
            "<body><table><tr><td>Welcome to Lone Star Smiles in Austin, TX. Dental implants &amp; veneers.</td></tr></table>"
            "<form><input type='text'/></form>"
            "<footer>Copyright 2018 Lone Star Smiles</footer></body></html>"
        )
        old_clinic_txt = "Lone Star Smiles Family Cosmetic Dentistry Dental implants veneers Austin TX Copyright 2018"
        intel = _extract_rich_company_intel(
            raw_html=old_clinic_html,
            plain_text=old_clinic_txt,
            url="http://lonestarsmiles.com",
            company_name="Lone Star Smiles",
            is_restoration=False,
        )
        self.assertTrue(intel["needs_site_redesign"])
        self.assertIn("site lacks a mobile viewport meta tag", intel["website_age_signals"])
        self.assertIn("footer copyright still reads 2018", intel["website_age_signals"])
        self.assertIn("loads over unencrypted http", intel["website_age_signals"])
        sig_txt = _extract_factual_site_signal(old_clinic_txt, domain="http://lonestarsmiles.com", raw_html=old_clinic_html, is_restoration=False)
        self.assertIn("viewport", sig_txt.lower())

        cid = save_campaign(
            "Dental Web Redesign TX",
            "Modern mobile-first website redesign + online patient booking for dental clinics",
            "Dental clinic owners in Texas with outdated websites",
            "Texas",
            '{"campaign_mode":"general_b2b"}',
        )
        lid = save_lead(cid, {
            "company_name": "Lone Star Smiles",
            "email": "drsmith@lonestarsmiles.com",
            "decision_maker": "Dr. Sarah Smith",
            "location": "Austin, TX",
            "company_intel": intel,
            "site_signal": sig_txt,
        })
        email_t1 = asyncio.run(generate_dynamic_touch1(
            company_name="Lone Star Smiles",
            city="Austin, TX",
            decision_maker="Dr. Sarah Smith",
            offer="Modern mobile-first website redesign + online patient booking for dental clinics",
            icp="Dental clinic owners in Texas with outdated websites",
            pitch_angle=sig_txt,
            campaign_mode="general_b2b",
            company_intel=intel,
            skip_llm=True,
        ))
        self.assertIn("mobile viewport", email_t1["body"].lower())
        self.assertNotIn("water damage", email_t1["body"].lower())
        self.assertNotIn("missed-call", email_t1["body"].lower())

        mc = build_linkedin_and_dm_copy({
            "id": lid,
            "campaign_id": cid,
            "company_name": "Lone Star Smiles",
            "decision_maker": "Dr. Sarah Smith",
            "location": "Austin, TX",
            "company_intel": intel,
            "site_signal": sig_txt,
        })
        self.assertIn("mobile viewport", mc["linkedin_connection_note"].lower())
        self.assertNotIn("leak call", mc["linkedin_connection_note"].lower())
        self.assertNotIn("damage photo", mc["social_dm"].lower())

    def test_regression_db_upserts_and_safe_mailer_delivery_guards(self):
        """Verify non-destructive upserts, SafeMailer reply exemption/5.2.2 isolation, and recovery guards."""
        from types import SimpleNamespace
        from database import save_campaign, save_dossier, save_funnel, save_lead, save_outreach
        from core.delivery_recovery import handle_delivery_failure, rescue_bounced_leads_batch
        from core.safe_mailer import safe_mailer

        cid = save_campaign("Offer A", "ICP A", "Texas", "Camp A", {"campaign_mode": "missed_call_restoration"})
        lid = save_lead(cid, {"company_name": "Acme Water", "website": "https://acmewater.com", "email": "", "decision_maker": "Owner"})
        # Backfill missing email and real decision_maker on same domain
        lid2 = save_lead(cid, {"company_name": "Acme Water", "website": "https://acmewater.com", "email": "mike@acmewater.com", "decision_maker": "Mike Jones"})
        self.assertEqual(lid, lid2)

        save_funnel(lid, "acme-water", "Old Head", "Old Sub", "<h1>1</h1>")
        conn = get_connection()
        conn.execute("UPDATE funnels SET visits = 7, booking_clicked = 2 WHERE lead_id = ?", (lid,))
        conn.execute("INSERT INTO dossiers (lead_id, company_summary, deal_outcome, deal_value, pipeline_stage, probability, activity_log) VALUES (?, 'Init', 'won', 596.0, 'won', 100, '[{\"type\":\"note\"}]')", (lid,))
        conn.commit()
        conn.close()

        save_funnel(lid, "new-slug-ignored", "New Head", "New Sub", "<h1>2</h1>")
        save_dossier(lid, {"company_summary": "Updated summary", "key_pain_points": ["p1"], "conversation_openers": [], "budget_tier": "Growth", "pricing_recommendation": {}, "objection_handlers": []})
        conn = get_connection()
        f_row = conn.execute("SELECT slug, headline, visits, booking_clicked FROM funnels WHERE lead_id = ?", (lid,)).fetchone()
        d_row = conn.execute("SELECT company_summary, deal_outcome, deal_value, pipeline_stage, probability, activity_log FROM dossiers WHERE lead_id = ?", (lid,)).fetchone()
        l_row = conn.execute("SELECT email, decision_maker FROM leads WHERE id = ?", (lid,)).fetchone()
        conn.close()
        self.assertEqual(l_row["email"], "mike@acmewater.com")
        self.assertEqual(l_row["decision_maker"], "Mike Jones")
        self.assertEqual(f_row["slug"], "acme-water")
        self.assertEqual(f_row["headline"], "New Head")
        self.assertEqual(f_row["visits"], 7)
        self.assertEqual(f_row["booking_clicked"], 2)
        self.assertEqual(d_row["company_summary"], "Updated summary")
        self.assertEqual(d_row["deal_outcome"], "won")
        self.assertEqual(float(d_row["deal_value"]), 596.0)
        self.assertEqual(d_row["pipeline_stage"], "won")

        # SafeMailer: reply exempt from 3-min rapid lock, 5.2.2 mailbox full doesn't quarantine account,
        # and snippet boundary matching avoids sibling prefix false positives
        conn = get_connection()
        conn.execute(
            "INSERT INTO email_accounts (email, smtp_host, smtp_port, smtp_user, smtp_password, status, health_status, first_send_date) "
            "VALUES ('sender@validb2b.io', 'smtp.gmail.com', 587, 'sender@validb2b.io', 'realpass123456', 'active', 'healthy', date('now', '-30 days'))"
        )
        acc_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.commit()
        conn.close()
        lid_h = save_lead(cid, {"company_name": "Volt Flow", "email": "alex@volt.example", "website": "https://volt.example"})
        lid_ok = save_lead(cid, {"company_name": "Balt Flow", "email": "balt@volt.example", "website": "https://baltvolt.example"})
        conn = get_connection()
        conn.execute("UPDATE leads SET human_handoff = 1 WHERE id = ?", (lid_h,))
        conn.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 'Hello', 'Body', 1, 'sent', CURRENT_TIMESTAMP)", (lid_ok, acc_id))
        conn.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, reply_snippet, sent_at) VALUES (?, ?, 'email', 'Re:', '', 99, 'replied', 'From alt@volt.example', CURRENT_TIMESTAMP)", (lid_h, acc_id))
        conn.commit()
        conn.close()

        class _OkSMTP:
            def __init__(self, *a, **kw): pass
            def starttls(self): pass
            def login(self, u, p): pass
            def send_message(self, m): pass
            def quit(self): pass

        class _FullMailboxSMTP(_OkSMTP):
            def send_message(self, m):
                import smtplib as _sm
                raise _sm.SMTPDataError(552, b"5.2.2 The email account that you tried to reach is over quota.")

        acc_mock = {"id": acc_id, "email": "sender@validb2b.io", "smtp_user": "sender@validb2b.io", "smtp_password": "realpass123456", "smtp_host": "smtp.gmail.com", "smtp_port": 587}
        with patch("core.safe_mailer.smtplib.SMTP", _OkSMTP), \
             patch("core.account_pool.account_pool.get_next_available_account", return_value=acc_mock):
            r_reply = asyncio.run(safe_mailer.send_plain_email("balt@volt.example", "Re: Hello", "Quick reply", is_reply=True))
            r_cold_fast = asyncio.run(safe_mailer.send_plain_email("balt@volt.example", "Hello again", "Body", is_reply=False))
            r_handoff_sub = asyncio.run(safe_mailer.send_plain_email("alt@volt.example", "Re:", "Body", is_reply=True))
        self.assertTrue(r_reply["success"])
        self.assertFalse(r_cold_fast["success"])
        self.assertIn("Rapid-fire", r_cold_fast["error"])
        self.assertFalse(r_handoff_sub["success"])
        self.assertIn("human handoff", r_handoff_sub["error"].lower())

        with patch("core.safe_mailer.smtplib.SMTP", _FullMailboxSMTP), \
             patch("core.account_pool.account_pool.get_next_available_account", return_value=acc_mock):
            r_522 = asyncio.run(safe_mailer.send_plain_email("fullbox@example.com", "Hi", "Body", is_reply=True))
        self.assertFalse(r_522["success"])
        conn = get_connection()
        acc_row = conn.execute("SELECT health_status, status FROM email_accounts WHERE id = ?", (acc_id,)).fetchone()
        conn.close()
        self.assertEqual(acc_row["status"], "active")
        self.assertEqual(acc_row["health_status"], "healthy")

        # handle_delivery_failure protects human_handoff=1 even with outreach_id=None on sender_blocked AND sender_quota_limit, plus preserves deal status on hard bounce
        res_ql = handle_delivery_failure(
            lead_id=lid_h, outreach_id=None, account_id=acc_id, sequence_step=1,
            to_email="alex@volt.example", raw_error="550 5.4.5 Daily user sending limit exceeded",
        )
        res_sb = handle_delivery_failure(
            lead_id=lid_h, outreach_id=None, account_id=acc_id, sequence_step=1,
            to_email="alex@volt.example", raw_error="550 5.7.1 Message rejected https://support.google.com/mail/answer/69585",
        )
        self.assertFalse(res_ql["suppressed"])
        self.assertFalse(res_ql["rerouted"])
        self.assertFalse(res_sb["suppressed"])
        self.assertFalse(res_sb["rerouted"])
        handle_delivery_failure(
            lead_id=lid_h, outreach_id=None, account_id=acc_id, sequence_step=1,
            to_email="alt2@volt.example", raw_error="550 5.1.1 user unknown",
        )
        conn = get_connection()
        st_h = conn.execute("SELECT status, human_handoff FROM leads WHERE id = ?", (lid_h,)).fetchone()
        blk_cnt = conn.execute("SELECT COUNT(*) FROM outreach WHERE lead_id = ? AND status = 'blocked'", (lid_h,)).fetchone()[0]
        conn.close()
        self.assertEqual(int(st_h["human_handoff"]), 1)
        self.assertNotEqual(st_h["status"], "bounced")
        self.assertGreaterEqual(blk_cnt, 1)

        # rescue_bounced_leads_batch marks previous 'bounced' outreach rows 'replaced_by_rescue'
        lid_b = save_lead(cid, {"company_name": "Rescue Test Co", "website": "https://rescuetestco.com", "email": "dead@rescuetestco.com"})
        conn = get_connection()
        conn.execute("UPDATE leads SET status = 'bounced' WHERE id = ?", (lid_b,))
        conn.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status) VALUES (?, ?, 'email', 'Hi', 'Body', 1, 'bounced')", (lid_b, acc_id))
        conn.commit()
        conn.close()
        with patch("core.hunter_engine.search_domain", return_value={"mx_valid": True, "emails": [{"email": "owner@rescuetestco.com", "confidence": 92, "status": "verified"}]}), \
             patch("core.lead_replenisher.verify_mx_detailed", return_value={"valid": True, "state": "valid"}), \
             patch("core.clean_copywriter.generate_dynamic_touch1", return_value={"subject": "Quick question", "body": "Hi there, quick note for Rescue Test Co.", "angle_tag": "rescue"}):
            asyncio.run(rescue_bounced_leads_batch(max_leads=5))
        conn = get_connection()
        old_b_cnt = conn.execute("SELECT COUNT(*) FROM outreach WHERE lead_id = ? AND status = 'bounced'", (lid_b,)).fetchone()[0]
        rep_cnt = conn.execute("SELECT COUNT(*) FROM outreach WHERE lead_id = ? AND status = 'replaced_by_rescue'", (lid_b,)).fetchone()[0]
        conn.close()
        self.assertEqual(old_b_cnt, 0)
        self.assertGreaterEqual(rep_cnt, 1)

    def test_regression_imap_reply_agent_and_hunter_guards(self):
        """Verify IMAP Junk Email quoting + subject 'failure' safety, ReplyAgent invoice/preview isolation, and Hunter text/MX guards."""
        from types import SimpleNamespace
        from core.hunter_engine import extract_emails_from_html
        from core.imap_poller import imap_poller
        from core.lead_replenisher import verify_mx_detailed
        from core.reply_agent import reply_agent
        from database import save_campaign, save_lead, save_outreach

        # Hunter: plain English 'at' must NOT extract 'us@acme.com', while '[at]/[dot]' DOES
        html_sample = "<p>Reach us at acme.com today, or email jane [at] acme [dot] com.</p>"
        extracted = extract_emails_from_html(html_sample, domain_filter="acme.com")
        self.assertNotIn("us@acme.com", extracted)
        self.assertIn("jane@acme.com", extracted)

        # SparkPost MX must NOT be rejected by parked-domain token match
        fake_mx_rec = SimpleNamespace(exchange="smtp.sparkpostmail.com.", preference=10)
        with patch("core.lead_replenisher.dns.resolver.resolve", return_value=[fake_mx_rec]), \
             patch("core.nominative_enricher.is_port_25_blocked", return_value=True):
            mx_res = verify_mx_detailed("bob@sparkcompany.com")
        self.assertTrue(mx_res["valid"])

        # IMAP poller: quotes spaces in folder name ('Junk Email') and doesn't treat 'sump pump failure' as bounce
        cid = save_campaign("Offer", "Plumbers", "Austin, TX", "Resto", {"campaign_mode": "missed_call_restoration"})
        lid = save_lead(cid, {"company_name": "Pump Pros", "email": "mike@pumppros.example"})
        save_outreach(lid, "email", "sump pump failure", "Hi Mike", step=1, status="sent", sent_at_now=True)
        conn_ip = get_connection()
        conn_ip.execute("UPDATE leads SET status = 'contacted' WHERE id = ?", (lid,))
        conn_ip.commit()
        conn_ip.close()

        selected_folders = []
        raw_reply_bytes = (
            b"From: Mike <mike@pumppros.example>\r\n"
            b"To: sender@test.com\r\n"
            b"Subject: Re: sump pump failure\r\n"
            b"Message-ID: <reply-pump-1@pumppros.example>\r\n"
            b"Content-Type: text/plain\r\n\r\n"
            b"Yes, we handle sump pump failures every week. How does your workflow help?\r\n"
        )

        class _FakeIMAP:
            def __init__(self, host, port, timeout=25): pass
            def login(self, u, p): return ("OK", [b"logged in"])
            def select(self, folder):
                selected_folders.append(folder)
                if folder == '"Junk Email"':
                    return ("OK", [b"0"])
                if folder == "INBOX":
                    return ("OK", [b"1"])
                return ("NO", [])
            def uid(self, cmd, *args):
                if cmd == "search":
                    return ("OK", [b"1"] if selected_folders[-1] == "INBOX" else [b""])
                if cmd == "fetch":
                    if "HEADER.FIELDS" in str(args):
                        return ("OK", [(b"1 (UID 1 BODY[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES)])", raw_reply_bytes.split(b"\r\n\r\n")[0])])
                    return ("OK", [(b"1 (UID 1 BODY[])", raw_reply_bytes)])
                return ("OK", [])
            def close(self): pass
            def logout(self): pass

        with patch("core.imap_poller.imaplib.IMAP4_SSL", _FakeIMAP), \
             patch("core.reply_agent.reply_agent.analyze_and_respond", return_value={"intent": "QUESTION", "recommended_response": "Sounds good"}):
            replies = asyncio.run(imap_poller.poll_account({
                "id": 99,
                "email": "sender@test.com",
                "smtp_user": "sender@test.com",
                "smtp_password": "pass",
                "smtp_host": "mail.customb2b.com",
                "imap_host": "mail.customb2b.com",
            }))
        self.assertIn('"Junk Email"', selected_folders)
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]["from_email"], "mike@pumppros.example")

        # ReplyAgent: money / invoice ask never hijacked by preview heuristic and forces NEEDS_HUMAN_REVIEW
        with patch("core.llm_client.llm.generate_json", return_value={"intent": "QUESTION", "is_hot_lead": True, "chosen_actions": ["BUILD_CUSTOM_INTAKE_MOCKUP"], "recommended_response": "Want to see a preview?", "reasoning": "test"}), \
             patch("core.llm_client.llm.generate_text", return_value=""):
            res_inv = asyncio.run(reply_agent.analyze_and_respond(lid, "Send the invoice so we can pay for live setup preview", reply_from_email="mike@pumppros.example", dry_run=True))
        self.assertEqual(res_inv["intent"], "NEEDS_HUMAN_REVIEW")
        self.assertTrue(res_inv["requires_human_handoff"])
        self.assertEqual(res_inv["executed_actions"], [])
        self.assertEqual(res_inv["response_draft"], "")

    def test_regression_lookalike_crm_and_telegram_dot_flows(self):
        """Verify non-restoration Lookalike/buyer gates, CRM stage handoff & $0 B2B preservation, and Telegram Dot campaign/reply fixes."""
        from core.auto_scheduler import auto_scheduler
        from core.crm_engine import crm_engine
        from core.lead_replenisher import qualify_buyer_lead
        from core.lookalike_engine import lookalike_engine
        from core.telegram_dot import telegram_dot
        from database import get_dot_approval, save_campaign, save_lead, save_outreach

        # Non-restoration lookalike + buyer gate
        b2b_cid = save_campaign("Outsourced Dev Pod", "SaaS CTOs hiring engineers", "Remote US", "B2B Dev", {"campaign_mode": "general_b2b"})
        prof = lookalike_engine.build_lookalike_profile(campaign_id=b2b_cid)
        self.assertEqual(prof["campaign_mode"], "general_b2b")
        self.assertFalse(prof["avoid_if_live_answering"])
        delta, _rsn, skip = lookalike_engine.score_lookalike_match(
            company_name="CloudScale SaaS",
            review_count=500,
            company_intel={"has_live_answering_service": True, "services": ["saas"]},
            profile=prof,
        )
        self.assertFalse(skip)
        q_ok, q_rsn = qualify_buyer_lead(
            company_name="CloudScale SaaS",
            website="https://cloudscalesaas.io",
            email="sales@cloudscalesaas.io",
            decision_maker="Jane Doe",
            verification={"mx_valid": True, "status": "likely_valid", "confidence": 75, "has_spf": True, "has_dmarc": True},
            site_info={"company_intel": {"has_live_answering_service": True}},
            review_count=750,
            is_restoration=False,
        )
        self.assertTrue(q_ok, msg=f"Expected general_b2b lead to qualify cleanly, got {q_rsn}")

        # CRM move_deal_stage: 'demo_booked' sets handoff & cancels drafted; 'won' preserves $0 B2B value & skips restoration provisioning
        b2b_lid = save_lead(b2b_cid, {"company_name": "CloudScale SaaS", "email": "cto@cloudscalesaas.io", "decision_maker": "Jane Doe"})
        save_outreach(b2b_lid, "email", "Touch 2", "Followup", step=2, status="drafted")
        mv1 = crm_engine.move_deal_stage(b2b_lid, "demo_booked")
        self.assertEqual(mv1["lead_status"], "meeting_booked")
        self.assertEqual(float(mv1["deal_value"]), 0.0)
        conn = get_connection()
        r_lead = conn.execute("SELECT human_handoff, status FROM leads WHERE id = ?", (b2b_lid,)).fetchone()
        r_out = conn.execute("SELECT status FROM outreach WHERE lead_id = ? AND sequence_step = 2", (b2b_lid,)).fetchone()
        conn.close()
        self.assertEqual(int(r_lead["human_handoff"]), 1)
        self.assertEqual(r_out["status"], "cancelled")

        with patch("service_delivery.provisioning_agent.ClientProvisioningAgent.provision_client") as mock_prov:
            mv2 = crm_engine.move_deal_stage(b2b_lid, "won")
        mock_prov.assert_not_called()
        self.assertEqual(float(mv2["deal_value"]), 0.0)

        # Telegram Dot: save_campaign parameter order, save_outreach sent reply, and multi-campaign /find target_location query
        async def _fake_send(*a, **kw): return True
        with patch.object(telegram_dot, "send_message", side_effect=_fake_send), \
             patch.object(telegram_dot, "_track_task", side_effect=lambda coro: coro.close()):
            asyncio.run(telegram_dot._execute_approved_action("12345", {
                "action_type": "create_campaign",
                "payload": {
                    "name": "Dentist Redesign TX",
                    "offer": "Mobile-first dentist websites",
                    "icp": "Dental clinic owners",
                    "location": "Austin, TX",
                    "strategy_json": {"campaign_mode": "general_b2b"},
                },
            }))
        conn = get_connection()
        c_new = conn.execute("SELECT name, offer_description, icp_description, target_location, strategy_json FROM campaigns ORDER BY id DESC LIMIT 1").fetchone()
        conn.close()
        self.assertEqual(c_new["name"], "Dentist Redesign TX")
        self.assertEqual(c_new["offer_description"], "Mobile-first dentist websites")
        self.assertEqual(c_new["icp_description"], "Dental clinic owners")
        self.assertEqual(c_new["target_location"], "Austin, TX")

        # Multiple active campaigns + /find hint should query target_location without sqlite OperationalError
        with patch.object(telegram_dot, "send_message", side_effect=_fake_send), \
             patch.object(telegram_dot, "_track_task", side_effect=lambda coro: coro.close()):
            asyncio.run(telegram_dot._queue_find_leads_from_text("12345", 10, "Austin dental"))

        # Telegram Dot approved email reply logs status='sent' with allow_replied=True
        conn = get_connection()
        conn.execute("UPDATE leads SET status = 'replied' WHERE id = ?", (b2b_lid,))
        conn.commit()
        conn.close()
        with patch("core.safe_mailer.safe_mailer.send_plain_email", return_value={"success": True, "account_id": None, "message_id": "<tg-rep-1>"}), \
             patch.object(telegram_dot, "send_message", side_effect=_fake_send):
            asyncio.run(telegram_dot._execute_approved_action("12345", {
                "action_type": "send_reply_email",
                "payload": {"lead_id": b2b_lid, "to_email": "cto@cloudscalesaas.io", "subject": "Re: Hi", "body": "Sent from Dot"},
            }))
        conn = get_connection()
        rep_row = conn.execute("SELECT status, sequence_step, message_id FROM outreach WHERE lead_id = ? AND sequence_step = 98 ORDER BY id DESC LIMIT 1", (b2b_lid,)).fetchone()
        conn.close()
        self.assertIsNotNone(rep_row)
        self.assertEqual(rep_row["status"], "sent")
        self.assertEqual(rep_row["message_id"], "<tg-rep-1>")
        auto_scheduler.stop()

    def test_regression_warmup_graduation_copy_commas_and_llm_providers(self):
        """Verify Day >28 accounts stop initiating warmup & cap cold+warmup, comma greetings don't duplicate, and new free LLM providers register cleanly."""
        from datetime import datetime, timedelta, timezone
        from core.account_pool import account_pool
        from core.clean_copywriter import _strip_leading_greeting, sanitize_body
        from core.domain_onboarder import get_llm_config_status
        from core.peer_warmup_engine import peer_warmup_engine

        conn = get_connection()
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        conn.execute(
            "INSERT INTO email_accounts (email, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, health_status, created_at) "
            "VALUES ('graduated@testdom.io', 'graduated@testdom.io', 'pw', 30, 1, 'active', 'healthy', datetime('now', '-40 days'))"
        )
        grad_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute("INSERT INTO leads (company_name, email, status) VALUES ('Grad Lead', 'gl@testdom.io', 'contacted')")
        gl_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        for d in range(32):
            ts = (now_utc - timedelta(days=d + 1)).strftime("%Y-%m-%d 12:00:00")
            conn.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'sent', 0, ?)",
                (gl_id, grad_id, ts),
            )
        # Put 30 cold sends today so combined cold+warmup cap must block additional warmup replies
        for i in range(30):
            conn.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, is_warmup, sent_at) VALUES (?, ?, 'email', ?, 'b', 1, 'sent', 0, CURRENT_TIMESTAMP)",
                (gl_id, grad_id, f"Subj {i}"),
            )
        conn.commit()
        conn.close()
        account_pool.invalidate_cache()

        grad_acc = account_pool.get_account_by_id(grad_id)
        self.assertTrue(account_pool.is_warmup_graduated(grad_acc))
        elig_ids = {a["id"] for a in peer_warmup_engine.get_warmup_eligible_accounts()}
        self.assertNotIn(grad_id, elig_ids)
        self.assertFalse(peer_warmup_engine.can_send_warmup_reply(grad_id))

        # Verify comma greeting fix & duplicate echo removal
        stripped = _strip_leading_greeting("Hey ARP Plumbing, Drains, Sewer team,\n\nWe help local crews.")
        self.assertEqual(stripped, "We help local crews.")
        cleaned = sanitize_body("Hey ARP Plumbing, Drains, Sewer team,\n\nDrains, Sewer team,\n\nQuick question here.\n\n- Ansh", sender_name="Ansh")
        self.assertNotIn("Drains, Sewer team,\n\nDrains, Sewer team,", cleaned)

        # Verify multi-provider LLM status lists Cerebras, NVIDIA, SambaNova, Mistral cleanly
        llm_st = get_llm_config_status()
        for p in ("groq", "gemini", "cerebras", "nvidia", "sambanova", "mistral", "openrouter"):
            self.assertIn(p, llm_st["providers"])

    def test_regression_nvidia_nim_slug_segmentation_and_intake_dedup(self):
        """Verify DP slug segmentation, off-niche filters, retired NIM model guard, and intake dedup regex."""
        from core.lead_replenisher import (
            _is_generic_brand,
            _is_relevant_trade_site,
            _segment_concatenated_slug,
        )
        from core.llm_client import LLMClient
        from core.sequence_manager import sequence_manager
        from scrapers.buying_signal_hunter import EXCLUDED_HOSTS

        # 1. Concatenated company domains never chop mid-surname state codes ('VA Ughn', 'FL Ynnco', 'Dar Inc')
        self.assertEqual(_segment_concatenated_slug("vaughnsepticsolution"), "Vaughn Septic Solution")
        self.assertEqual(_segment_concatenated_slug("allenspremiercleaning"), "Allens Premier Cleaning")
        self.assertEqual(_segment_concatenated_slug("darincleaningsolutions"), "Darin Cleaning Solutions")
        self.assertEqual(_segment_concatenated_slug("dayandnightplumbingsolutions"), "Day & Night Plumbing Solutions")
        self.assertEqual(_segment_concatenated_slug("essentialplumbingandelectric"), "Essential Plumbing & Electric")
        self.assertEqual(_segment_concatenated_slug("allinonecleaningrestoration"), "All In One Cleaning Restoration")
        self.assertEqual(_segment_concatenated_slug("corevalueco"), "Core Value")
        self.assertEqual(_segment_concatenated_slug("rwrestorationwa"), "RW Restoration WA")

        # 2. City-state generic service headings & water outage trackers rejected
        self.assertTrue(_is_generic_brand("Seattle, WA Plumber"))
        self.assertTrue(_is_generic_brand("Bangor, ME Reconstruction Contractor"))
        self.assertTrue(_is_generic_brand("Fort Wayne, IN Water Outage Today"))
        self.assertIn("trackoutages.com", EXCLUDED_HOSTS)
        self.assertFalse(_is_relevant_trade_site("Power and Water Outage Reports by US City", "trackoutages.com", "TrackOutages"))

        # 3. NVIDIA NIM client skips retired 410 models, passes enable_thinking=False for nemotron, strips <think>
        posted_payloads = []

        class _FakeResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload
                self.text = str(payload)
                self.headers = {}

            def json(self):
                return self._payload

        class _FakeAsyncClient:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, headers=None, json=None):
                posted_payloads.append(json)
                return _FakeResp(
                    200,
                    {"choices": [{"message": {"content": '<think>internal</think>{"ok": true}'}}]},
                )

        c = LLMClient()
        c.nvidia_key = "nvapi-test"
        c.nvidia_model = "meta/llama-3.3-70b-instruct"
        with patch("httpx.AsyncClient", _FakeAsyncClient):
            out = asyncio.run(c._call_nvidia("Return JSON", "System", json_mode=True))
        self.assertEqual(out, '{"ok": true}')
        self.assertTrue(posted_payloads)
        self.assertEqual(posted_payloads[0]["model"], "nvidia/nemotron-3.5-super-vl-120b-a12b")
        self.assertEqual(posted_payloads[0].get("chat_template_kwargs"), {"enable_thinking": False})

        # 4. Touch 4 deterministic closing fallback includes greeting consistently
        lead_stub = {
            "id": 999999,
            "company_name": "Acme Restoration",
            "location": "Dallas, TX",
            "campaign_id": None,
            "icp_description": "Water Damage Restoration Contractors",
            "offer_description": "24/7 Missed-Call SMS & Emergency Photo Recovery",
            "subject": "dallas dispatch",
            "body": "Initial note",
        }
        with patch("core.sequence_manager.get_connection") as mock_conn:
            m_cur = mock_conn.return_value.cursor.return_value
            m_cur.lastrowid = 1
            m_cur.description = [("id",), ("subject",), ("body",), ("sequence_step",), ("status",)]
            m_cur.fetchone.return_value = (1, "Re: dallas dispatch", "ok", 4, "drafted")
            draft_t4 = asyncio.run(sequence_manager.generate_just_in_time_followup(lead_stub, 4, None, None, skip_llm=True))
        self.assertIsNotNone(draft_t4)

        # 5. Counseling/therapy off-niche shields, mixed-case trade normalization, & subject stopword guard
        from core.clean_copywriter import sanitize_subject, _safe_first_name
        from core.lead_replenisher import _normalize_trade_company_name
        self.assertEqual(_safe_first_name("Hands"), "")
        self.assertEqual(_safe_first_name("Council"), "")
        self.assertEqual(_safe_first_name("Treasury"), "")
        self.assertEqual(_safe_first_name("Subscribe"), "")
        self.assertEqual(_safe_first_name("Meet"), "")
        self.assertEqual(_safe_first_name("Meet Matt"), "Matt")
        self.assertFalse(_is_relevant_trade_site("Restoration Counseling Amarillo Texas therapy appointments", "restorationcounselor.com", "Restoration Counseling"))
        self.assertFalse(_is_relevant_trade_site("Muscle Restoration Therapy sports massage clinic", "musclerestoration.com", "Muscle Restoration Therapy"))
        self.assertEqual(_normalize_trade_company_name("DRYPLUS RESTORATION water, mold"), "Dryplus Restoration")
        self.assertEqual(_normalize_trade_company_name("SHELTON CONTRACTING plumbing, Sewer"), "Shelton Contracting")
        self.assertEqual(_normalize_trade_company_name("Simply Plumbing Andgas"), "Simply Plumbing & Gas")
        self.assertEqual(sanitize_subject("", "All In One Cleaning Restoration"), "all in one after hours")

        # 6. Gemini thought-only protection & Groq retired-model skip
        class _MixedThoughtClient:
            def __init__(self, *a, **kw):
                self._calls = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, headers=None, json=None):
                self._calls.append((url, json))
                if "generativelanguage.googleapis.com" in url:
                    if "gemini-2.5-flash" in url:
                        return _FakeResp(200, {"candidates": [{"content": {"parts": [{"thought": True, "text": "internal trace"}]}}]})
                    return _FakeResp(200, {"candidates": [{"content": {"parts": [{"text": '{"ok": "clean"}'}] }}]})
                return _FakeResp(200, {"choices": [{"message": {"content": "groq clean"}}]})

        c2 = LLMClient()
        c2.gemini_key = "gkey-test"
        with patch("httpx.AsyncClient", _MixedThoughtClient):
            gem_out = asyncio.run(c2._call_gemini("Return JSON", "Sys", json_mode=True))
        self.assertEqual(gem_out, '{"ok": "clean"}')

        c3 = LLMClient()
        c3.groq_key = "grq-test"
        c3.groq_model = "llama-3.1-8b-instant"
        groq_urls_models = []

        class _GroqSkipClient:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, headers=None, json=None):
                groq_urls_models.append((json or {}).get("model"))
                return _FakeResp(200, {"choices": [{"message": {"content": "ok"}}]})

        with patch("httpx.AsyncClient", _GroqSkipClient):
            grq_out = asyncio.run(c3._call_groq("Hi", "Sys"))
        self.assertEqual(grq_out, "ok")
        self.assertTrue(groq_urls_models)
        self.assertNotIn("llama-3.1-8b-instant", groq_urls_models)

    def test_start_work_telegram_button_4touch_cap_and_parallel_fleet_scaling(self):
        """Verify Start Work button/command activates burst, Touch 4 archives leads without Step 5, and >20 accounts run in one wave."""
        from zoneinfo import ZoneInfo
        from core.account_pool import account_pool
        from core.sequence_manager import SequenceManager, sequence_manager
        from core.telegram_dot import telegram_dot
        from database import add_email_account, get_connection, get_kill_switch_status, get_system_state, save_campaign, save_lead, set_kill_switch

        # 1. Main menu has '▶ Start Work' ('dot:start_work') button
        kb = telegram_dot.main_menu_keyboard()
        buttons = [btn for row in kb["inline_keyboard"] for btn in row]
        self.assertTrue(any(b.get("callback_data") == "dot:start_work" and "Start Work" in b.get("text", "") for b in buttons))

        # 2. Seed 25 active accounts (> old max_wave=20 cap) + 25 ready Touch 1 leads so ALL 25 run in ONE parallel wave
        set_kill_switch(True)  # Start Work should auto-clear pause and unlock today's immediate burst
        cid = save_campaign("Scale Test", "24/7 Missed-Call SMS & Emergency Photo Recovery", "Water Damage Restoration", "Dallas, TX")
        acc_ids = []
        for idx in range(25):
            aid = add_email_account(f"w{idx}@scale{idx}.io", f"w{idx}@scale{idx}.io", "pw", daily_limit=30, is_warmup=0)
            acc_ids.append(aid)
            lid = save_lead(cid, {"company_name": f"Restore Shop {idx}", "email": f"owner{idx}@restoreshop{idx}.com", "decision_maker": "Owner", "location": "Dallas, TX", "lead_score": 95})
            conn_d = get_connection()
            conn_d.execute("INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status) VALUES (?, 'email', 'after hours note', ?, 1, 'drafted')", (lid, f"Hey Restore Shop {idx} team,\n\nWhen crews are out on water calls in Dallas, urgent callers rarely wait on voicemail.\n\nOur backup texts unanswered callers right away for their address and a damage photo.\n\nOpen to a quick look, or all set 24/7?\n\n- Ansh"))
            conn_d.commit()
            conn_d.close()

        # Also test Step 5 (1 initial + 4 follow-ups) -> completed_no_reply archival (zero Step 6 sent)
        l_done = save_lead(cid, {"company_name": "Four Followup Done Co", "email": "done@fourfollowups.com", "location": "Dallas, TX"})
        conn_a = get_connection()
        conn_a.execute(f"UPDATE email_accounts SET created_at = datetime('now', '-30 days') WHERE id IN ({','.join(str(x) for x in acc_ids)})")
        conn_a.execute("UPDATE leads SET status = 'contacted', assigned_account_id = ? WHERE id = ?", (acc_ids[0], l_done))
        conn_a.execute("INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 't5 dallas', 'closing note', 5, 'sent', datetime('now', '-6 days'))", (l_done, acc_ids[0]))
        conn_a.commit()
        conn_a.close()
        account_pool.invalidate_cache()

        # Verify Start Work local callback clears kill switch & sets today's burst state
        with patch("core.auto_scheduler.auto_scheduler.trigger_cycle_now", return_value={"status": "ok"}):
            cb_out = asyncio.run(telegram_dot.run_local_callback("dot:start_work"))
        self.assertFalse(get_kill_switch_status())
        self.assertTrue(any("Start Work Activated" in m.get("text", "") for m in cb_out))
        self.assertEqual(get_system_state("daily_immediate_burst_pt", ""), __import__("datetime").datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat())

        # Plain-English "start work" triggers the exact same handler cleanly
        with patch("core.auto_scheduler.auto_scheduler.trigger_cycle_now", return_value={"status": "ok"}):
            txt_out = asyncio.run(telegram_dot.run_local_command("start work"))
        self.assertTrue(any("Start Work Activated" in m.get("text", "") for m in txt_out))

        # Verify all 25 accounts send in parallel in ONE cycle, and l_done (at Step 5 = 4 follow-ups done) archives to completed_no_reply
        flush_calls = []
        async def _count_wait(*a, **kw):
            flush_calls.append(a)
            return None

        async def _ok_send(to_email, **kw):
            return {"success": True, "account_id": kw.get("preferred_account_id"), "message_id": f"<m_{to_email}>"}

        async def _no_poll(*a, **k):
            return {"new_replies_found": 0}

        with patch("core.sequence_manager.evaluate_prospect_send_timing", return_value={"allowed": True, "is_peak": True, "tier": 2, "reason": "Weekday morning"}), \
             patch("core.imap_poller.imap_poller.poll_all_accounts", side_effect=_no_poll), \
             patch("core.safe_mailer.safe_mailer.send_plain_email", side_effect=_ok_send), \
             patch("core.safe_mailer.safe_mailer.wait_human_delay", side_effect=_count_wait):
            res_cycle = asyncio.run(sequence_manager.run_daily_outreach_cycle())

        self.assertEqual(res_cycle["followups_sent"], 0)
        self.assertEqual(res_cycle["new_leads_contacted"], 25)
        self.assertEqual(len(flush_calls), 0)  # Single wave of all 25 accounts completed with zero extra mid-wave stalls

        conn_v = get_connection()
        st_done = conn_v.execute("SELECT status FROM leads WHERE id = ?", (l_done,)).fetchone()["status"]
        conn_v.close()
        self.assertEqual(st_done, "completed_no_reply")
        self.assertEqual(SequenceManager.CADENCE_INTERVALS.get(5), 4)
        self.assertIsNone(SequenceManager.CADENCE_INTERVALS.get(6))

    def test_all_20_cold_email_fixes_end_to_end(self):
        """Verify all 20 cold email deliverability, copy, timing, timezone booking, and backup failover fixes."""
        import zoneinfo
        from datetime import datetime, timedelta, timezone
        from core.account_pool import account_pool
        from core.clean_copywriter import generate_dynamic_touch1, sanitize_subject
        from core.hunter_engine import score_email_confidence
        from core.reply_agent import reply_agent
        from core.safe_mailer import safe_mailer
        from core.sales_qa_gate import sales_qa_gate
        from core.sequence_manager import SequenceManager
        from core.timezone_helper import evaluate_prospect_send_timing, suggest_two_exact_times_in_prospect_tz
        from database import add_email_account, get_connection, save_campaign, save_lead, save_outreach

        # Fixes #1, #2, #3: Hard max 30/inbox/day, 3-week (21d) wait for new inboxes, daily_limit > 30 clamped to 30
        a_new = add_email_account("new3wk@test20.io", "new3wk@test20.io", "pw", daily_limit=50, is_warmup=1)
        a_aged = add_email_account("aged30@test20.io", "aged30@test20.io", "pw", daily_limit=50, is_warmup=0)
        a_bkp = add_email_account("backup1@test20.io", "backup1@test20.io", "pw", daily_limit=30, is_warmup=0, is_backup=True)
        cid = save_campaign("Fix20", "Missed-call backup", "Water Damage Restoration", "Austin, TX")
        l_hist = save_lead(cid, {"company_name": "Hist Co", "email": "h@hist.io"})
        conn = get_connection()
        conn.execute("UPDATE email_accounts SET created_at = datetime('now', '-30 days') WHERE id IN (?, ?, ?)", (a_new, a_aged, a_bkp))
        now_u = datetime.now(timezone.utc)
        for d in range(1, 15):  # 15 active days < 21 days (3 weeks) -> must stay 0 cold emails!
            conn.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'sent', ?)",
                (l_hist, a_new, (now_u - timedelta(days=d)).strftime("%Y-%m-%d %H:%M:%S")),
            )
        conn.commit()
        acc_new_d = dict(conn.execute("SELECT * FROM email_accounts WHERE id = ?", (a_new,)).fetchone())
        acc_aged_d = dict(conn.execute("SELECT * FROM email_accounts WHERE id = ?", (a_aged,)).fetchone())
        acc_bkp_d = dict(conn.execute("SELECT * FROM email_accounts WHERE id = ?", (a_bkp,)).fetchone())
        conn.close()
        account_pool.invalidate_cache()
        self.assertEqual(account_pool.calculate_effective_limit(acc_new_d), 0)  # Day 15 < 21 -> 0 cold!
        self.assertEqual(account_pool.calculate_effective_limit(acc_aged_d), 30)  # Clamped strictly at 30 max!
        self.assertEqual(account_pool.calculate_effective_limit(acc_bkp_d), 0)  # Backup standby reserves 0 cold quota

        # Fix #4 & #5 & #8: 10-minute spacing (600s), Weekdays 5 AM - Noon only, Open Tracking OFF
        self.assertFalse(settings.OPEN_TRACKING_ENABLED)
        self.assertEqual(SequenceManager.compute_effective_cooldown_seconds(90, 3), 600)
        sat_am = datetime(2026, 12, 12, 9, 0, tzinfo=zoneinfo.ZoneInfo("America/Chicago"))
        mon_5am = datetime(2026, 12, 7, 5, 15, tzinfo=zoneinfo.ZoneInfo("America/Chicago"))
        mon_noon = datetime(2026, 12, 7, 12, 5, tzinfo=zoneinfo.ZoneInfo("America/Chicago"))
        with patch("core.timezone_helper.get_prospect_local_time", return_value=(sat_am, "America/Chicago")):
            self.assertFalse(evaluate_prospect_send_timing("Austin, TX")["allowed"])
        with patch("core.timezone_helper.get_prospect_local_time", return_value=(mon_5am, "America/Chicago")):
            self.assertTrue(evaluate_prospect_send_timing("Austin, TX")["allowed"])
        with patch("core.timezone_helper.get_prospect_local_time", return_value=(mon_noon, "America/Chicago")):
            self.assertFalse(evaluate_prospect_send_timing("Austin, TX")["allowed"])

        # Fixes #6, #7, #11, #12, #13, #14, #15, #16: Plain text, 0 links, lowercase town subject, real fact, fear first, 1/area, 1 easy ?, >=4 followups
        with patch("core.clean_copywriter.llm.generate_json", side_effect=RuntimeError("offline")):
            t1 = asyncio.run(generate_dynamic_touch1(
                company_name="LoneStar Restoration",
                city="Austin, TX",
                decision_maker="Mike Ross",
                pitch_angle="Noticed your site lists Mon-Fri office hours for flood cleanup.",
                company_intel={"office_hours": "Mon-Fri 8am-5pm", "services": ["flood cleanup"]},
                lead_idx=0,
            ))
        self.assertEqual(t1["subject"], t1["subject"].lower())
        self.assertIn("austin", t1["subject"])
        self.assertNotIn("http", t1["body"].lower())
        self.assertEqual(t1["body"].count("?"), 1)
        self.assertIn("one restoration company per area", t1["body"].lower())
        self.assertTrue("nothing changes" in t1["body"].lower() or "stays the same" in t1["body"].lower())
        self.assertEqual(sanitize_subject("QUICK CHECK!", "Acme Corp", city="Dallas, TX"), "quick check dallas")

        qa_url = sales_qa_gate.grade_email("austin calls", "Hi Mike,\n\nCheck https://bad.link out?\n\n- Ansh", step=1)
        self.assertFalse(qa_url["passed"])
        self.assertIn("cold_url_in_body", qa_url["issues"])
        qa_html = sales_qa_gate.grade_email("austin calls", "Hi Mike,\n\n<img src='x'>Open to chat?\n\n- Ansh", step=1)
        self.assertFalse(qa_html["passed"])

        # Fixes #9 & #10: Pre-flight verification, Hostinger unprobed role rejection, and <1% fleet bounce monitor
        c_host, st_host, _ = score_email_confidence(
            "info@mercerfloodsolutions.com",
            {"domain": "mercerfloodsolutions.com", "mx_valid": True, "provider": "Hostinger / Namecheap", "has_spf": True, "has_dmarc": True, "forwarding_mx": False},
            on_site=True,
            smtp_state="unprobed",
        )
        self.assertEqual(st_host, "risky_unverified")
        self.assertLessEqual(c_host, 50)
        res_bad_addr = asyncio.run(safe_mailer.send_plain_email("469-466-2424info@icsrecon.com", "test", "body"))
        self.assertFalse(res_bad_addr["success"])
        self.assertTrue(res_bad_addr["bounced"])
        self.assertIn("under_one_percent", account_pool.get_fleet_bounce_metrics())

        # Fixes #17, #18, #19: Two exact times (not a link) in prospect's timezone, booking same day
        reply_morning_ct_in_utc = datetime(2026, 12, 7, 15, 10, tzinfo=timezone.utc)  # 9:10 AM CT on Mon
        slots = suggest_two_exact_times_in_prospect_tz("Austin, TX", now_utc=reply_morning_ct_in_utc)
        self.assertTrue(slots["is_same_day"])
        self.assertEqual(slots["tz_abbr"], "CT")
        self.assertIn("today at", slots["slots_phrase"])
        self.assertNotIn("http", slots["slots_phrase"])

        l_meet = save_lead(cid, {"company_name": "LoneStar Restoration", "email": "mike@lonestar.io", "decision_maker": "Mike", "location": "Austin, TX"})
        save_outreach(l_meet, "email", "austin after hours", t1["body"], step=1, status="sent", sent_at_now=True)
        orig_cal = settings.CALCOM_LINK
        settings.CALCOM_LINK = "https://calendly.com/example/15min"
        try:
            with patch("core.reply_agent.llm.generate_json", side_effect=RuntimeError("offline")):
                rep_meet = asyncio.run(reply_agent.analyze_and_respond(
                    l_meet, "Sure, when can we talk on the phone?", reply_from_email="mike@lonestar.io", dry_run=True
                ))
            self.assertEqual(rep_meet["intent"], "MEETING_READY")
            self.assertNotIn("calendly.com", rep_meet["recommended_response"].lower())
            self.assertIn("CT", rep_meet["recommended_response"])
        finally:
            settings.CALCOM_LINK = orig_cal

        # Fix #20: Backup inbox auto-promotes to active when primary inbox is banned/paused
        promoted = account_pool.promote_backup_inbox_if_needed(failed_account_id=a_aged, reason="test_ban_failover")
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted["id"], a_bkp)
        bkp_now = account_pool.get_account_by_id(a_bkp)
        self.assertEqual(bkp_now["status"], "active")
        self.assertEqual(int(bkp_now.get("is_backup") or 0), 0)
        self.assertEqual(account_pool.calculate_effective_limit(bkp_now), 30)


class TestSocialOutreachAndWorkerCluster(unittest.TestCase):
    """End-to-end verification of Pillar 2 Mass Social Reachout, Safety Pacing & Worker Cluster."""

    def setUp(self):
        self.tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp_db_path = self.tmp_db.name
        self.tmp_db.close()
        self.orig_db_path = settings.DATABASE_PATH
        self.orig_tg_token = settings.TELEGRAM_BOT_TOKEN
        self.orig_tg_chat = settings.TELEGRAM_CHAT_ID
        settings.DATABASE_PATH = self.tmp_db_path
        settings.TELEGRAM_BOT_TOKEN = ""
        settings.TELEGRAM_CHAT_ID = ""
        init_db()

    def tearDown(self):
        settings.DATABASE_PATH = self.orig_db_path
        settings.TELEGRAM_BOT_TOKEN = self.orig_tg_token
        settings.TELEGRAM_CHAT_ID = self.orig_tg_chat
        if os.path.exists(self.tmp_db_path):
            try:
                os.unlink(self.tmp_db_path)
            except OSError:
                pass

    def test_social_pool_ceilings_timeouts_and_backup_promotion(self):
        from datetime import datetime, timezone
        from database import add_email_account, add_social_account
        from core.social_pool import social_pool

        # Email inbox 30/d ceiling must remain completely untouched & independent
        eid = add_email_account("sender@example.com", "sender@example.com", "apppass123456", is_warmup=0, daily_limit=30)
        conn = get_connection()
        conn.execute("UPDATE email_accounts SET status = 'active', created_at = datetime('now', '-30 days') WHERE id = ?", (eid,))
        conn.commit()
        conn.close()
        account_pool.invalidate_cache()
        self.assertEqual(account_pool.calculate_effective_limit(account_pool.get_account_by_id(eid)), 30)

        # Social accounts enforce platform-specific ceilings (FB Page = 0 cold DM!)
        ig_new = add_social_account("instagram", "ig_fresh", is_aged=False)
        ig_aged = add_social_account("instagram", "ig_aged", is_aged=True)
        ig_bkp = add_social_account("instagram", "ig_backup", is_aged=True, is_backup=True)
        fb_pg = add_social_account("facebook_page", "my_page", is_aged=True)
        li_aged = add_social_account("linkedin", "li_aged", is_aged=True)

        # Day-1 aged accounts start at 65% safety ramp (IG 12/d, LI 13/d)
        day1_summary = social_pool.get_pool_summary()
        day1_by_id = {a["id"]: a for a in day1_summary["accounts"]}
        self.assertEqual(day1_by_id[ig_new]["effective_dm_limit"], 0)
        self.assertEqual(day1_by_id[ig_aged]["effective_dm_limit"], 12)
        self.assertEqual(day1_by_id[li_aged]["effective_dm_limit"], 13)

        # After 5+ active days, aged accounts unlock full platform-safe ceilings (IG 18/d, LI 20/d, FB Page still 0/d)
        conn = get_connection()
        conn.execute(
            "UPDATE social_accounts SET first_active_date = date('now', '-5 days') WHERE id IN (?, ?)",
            (ig_aged, li_aged),
        )
        conn.commit()
        conn.close()

        summary = social_pool.get_pool_summary()
        by_id = {a["id"]: a for a in summary["accounts"]}
        self.assertLessEqual(by_id[ig_new]["effective_dm_limit"], 5)
        self.assertEqual(by_id[ig_aged]["effective_dm_limit"], 18)
        self.assertEqual(by_id[fb_pg]["effective_dm_limit"], 0)
        self.assertEqual(by_id[li_aged]["effective_dm_limit"], 20)

        # Burst timeout schedules cooldown_until (and break_until on burst threshold)
        t_res = social_pool.record_action_and_schedule_timeout(ig_aged)
        self.assertGreater(t_res["cooldown_seconds"], 0)
        refreshed = [a for a in social_pool.get_pool_summary()["accounts"] if a["id"] == ig_aged][0]
        chk = social_pool.is_account_ready_now(refreshed, action_category="dm")
        self.assertFalse(chk["ready"])
        self.assertIn(chk["reason"], ("cooldown", "human_break"))

        # CAPTCHA / checkpoint strictly pauses & auto-promotes backup (never attempts bypass)
        paused = social_pool.flag_account_needs_attention(ig_aged, "security_or_limit_prompt:verify your account")
        self.assertTrue(paused["paused"])
        self.assertIsNotNone(paused["promoted_backup"])
        self.assertEqual(paused["promoted_backup"]["id"], ig_bkp)

    def test_cross_channel_suppression_meta_one_msg_rule_and_self_serve_reply(self):
        from database import add_social_account, upsert_social_lead
        from core.social_sequence_manager import social_sequence_manager
        from core.social_reply_poller import social_reply_poller
        from scrapers.social_mass_hunter import sync_verified_social_from_email_leads

        # 1. Cross-channel dedupe: replied email leads + suppressed handles must NOT sync into social_leads
        conn = get_connection()
        conn.execute(
            "INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('C1', 'Offer', 'ICP', 'active')"
        )
        cid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            """
            INSERT INTO leads (campaign_id, company_name, email, status, social_profiles)
            VALUES (?, 'RepliedCo', 'a@replied.co', 'replied', '{"twitter":"https://x.com/repliedco"}')
            """,
            (cid,),
        )
        conn.execute(
            """
            INSERT INTO leads (campaign_id, company_name, email, status, social_profiles)
            VALUES (?, 'OptOutCo', 'a@optout.co', 'discovered', '{"twitter":"https://x.com/optoutco"}')
            """,
            (cid,),
        )
        conn.execute(
            "INSERT INTO suppression_list (email, reason) VALUES (?, ?)",
            ("a@optout.co", "email_opt_out"),
        )
        conn.execute(
            """
            INSERT INTO leads (campaign_id, company_name, email, status, social_profiles)
            VALUES (?, 'FreshCo', 'b@fresh.co', 'ready_for_outreach', '{"twitter":"https://x.com/freshco"}')
            """,
            (cid,),
        )
        conn.commit()
        conn.close()

        sync_res = sync_verified_social_from_email_leads(limit=50)
        self.assertGreaterEqual(sync_res["skipped_suppressed"], 1)
        self.assertEqual(sync_res["synced"], 1)
        conn = get_connection()
        replied_row = conn.execute("SELECT id FROM social_leads WHERE handle = 'repliedco'").fetchone()
        conn.close()
        self.assertIsNone(replied_row)

        # 2. Assisted wave creates Step 1 copy with ZERO links & enforces Instagram 1-msg-before-accept + FB 0 cold DMs
        add_social_account("instagram", "ig_ops", execution_mode="assisted", is_aged=True)
        add_social_account("facebook_page", "fb_ops", execution_mode="assisted", is_aged=True)
        ig_lid = upsert_social_lead({
            "platform": "instagram",
            "handle": "acme_store",
            "profile_url": "https://instagram.com/acme_store",
            "company_name": "Acme Store",
            "website": "https://acmestore.example",
            "pre_audit_summary": "no direct form/booking embed seen on entry page",
            "lead_score": 88,
        })
        upsert_social_lead({
            "platform": "facebook_page",
            "handle": "fb_cold_target",
            "profile_url": "https://facebook.com/fb_cold_target",
            "company_name": "FB Target",
            "lead_score": 95,
        })

        wave1 = asyncio.run(
            social_sequence_manager.run_social_wave(
                platforms=["instagram", "facebook_page"],
                limit_per_wave=10,
                enforce_daytime=False,
            )
        )
        self.assertEqual(wave1["queued_assisted"], 1)
        queue = social_sequence_manager.get_assisted_queue(limit=10)
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["platform"], "instagram")
        self.assertNotIn("http", queue[0]["message_body"].lower())

        # Mark Step 1 sent; while is_connected == 0, Step 2 on IG must wait (one_msg_before_accept)
        social_sequence_manager.mark_assisted_sent(queue[0]["id"])
        conn = get_connection()
        conn.execute("UPDATE social_leads SET next_action_at = '2020-01-01T00:00:00' WHERE id = ?", (ig_lid,))
        conn.commit()
        conn.close()
        wave2 = asyncio.run(social_sequence_manager.run_social_wave(platforms=["instagram"], limit_per_wave=10, enforce_daytime=False))
        self.assertEqual(wave2["queued_assisted"], 0)

        # 3. Inbound social reply -> halts sequence cleanly and returns live proof URL (self-serve checkout)
        rep = asyncio.run(
            social_reply_poller.handle_inbound_social_reply(
                ig_lid,
                "looks useful, how can i test this on my site?",
                app_base_url="https://flowsentinel.io",
                self_serve_only=True,
            )
        )
        self.assertTrue(rep["ok"])
        self.assertIn("https://flowsentinel.io/?url=", rep["proof_url"])
        self.assertIn("flowsentinel.io", rep["reply_draft"])

    def test_worker_cluster_http_routes_and_flowsentinel_preset(self):
        from fastapi.testclient import TestClient
        import app as main_app
        from database import add_social_account, upsert_social_lead
        from core.social_sequence_manager import social_sequence_manager
        from core.campaign_profile import create_flowsentinel_preset_campaign, resolve_campaign_profile

        cid = create_flowsentinel_preset_campaign("https://flowsentinel.io")
        prof = resolve_campaign_profile(campaign_id=cid)
        self.assertEqual(prof["mode"], "self_serve_saas")
        self.assertEqual(prof["conversion_goal"], "free_trial")
        self.assertEqual(prof["handoff_policy"], "self_serve_checkout")

        add_social_account("twitter", "x_growth_1", execution_mode="assisted", is_aged=True)
        upsert_social_lead({
            "platform": "twitter",
            "handle": "founder_jane",
            "profile_url": "https://x.com/founder_jane",
            "company_name": "JaneSaaS",
            "website": "https://janesaas.example",
            "lead_score": 90,
        })
        asyncio.run(social_sequence_manager.run_social_wave(platforms=["twitter"], limit_per_wave=5, enforce_daytime=False))

        client = TestClient(main_app.app)
        self.assertEqual(client.get("/social").status_code, 200)
        summary = client.get("/api/social/summary").json()
        self.assertTrue(summary["success"])
        self.assertEqual(summary["queued_assisted"], 1)

        # Lease and report job cleanly via distributed worker HTTP API
        lease = client.post(
            "/api/workers/lease-jobs",
            json={"worker_id": "worker-arm-1", "platforms": ["twitter"], "limit": 5},
        ).json()
        self.assertEqual(lease["count"], 1)
        out_id = lease["jobs"][0]["id"]
        rep = client.post(
            "/api/workers/report-result",
            json={"outreach_id": out_id, "success": True},
        ).json()
        self.assertEqual(rep["status"], "sent")
        wstat = client.get("/api/workers/status").json()
        self.assertEqual(wstat["online_workers"], 1)

    def test_liam_two_email_self_serve_link_first_flow(self):
        """Verify restoration demo replies put live interactive portal link FIRST, optional test number, short video second, and transparent self-serve pricing."""
        from core.reply_agent import reply_agent

        orig_portal = settings.PORTAL_PREVIEW_BASE_URL
        orig_demo_num = settings.DEMO_CALL_NUMBER
        orig_demo_url = settings.DEMO_VIDEO_URL
        orig_price = settings.OFFER_MONTHLY_PRICE
        orig_stripe = settings.STRIPE_PAYMENT_LINK

        settings.PORTAL_PREVIEW_BASE_URL = "https://athens-plum.vercel.app"
        settings.DEMO_CALL_NUMBER = "+17065550199"
        settings.DEMO_VIDEO_URL = "https://www.loom.com/share/shortclip123"
        settings.OFFER_MONTHLY_PRICE = "$39/mo"
        settings.STRIPE_PAYMENT_LINK = "https://pay.example/39mo"
        try:
            conn = get_connection()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('Restore', 'Missed-call capture', 'Water Damage', 'active')"
            )
            cid = cur.lastrowid
            cur.execute(
                "INSERT INTO leads (campaign_id, company_name, website, email, location, status) VALUES (?, 'Peach State Plumbing', 'https://peachstate.example', 'owner@peachstate.example', 'Athens, GA', 'contacted')",
                (cid,),
            )
            lid = cur.lastrowid
            cur.execute(
                "INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status) VALUES (?, 'email', 'peach state calls', 'hi', 1, 'sent')",
                (lid,),
            )
            conn.commit()
            conn.close()

            with patch("core.llm_client.llm.generate_json", side_effect=RuntimeError("offline")):
                res = asyncio.run(
                    reply_agent.analyze_and_respond(
                        lead_id=lid,
                        reply_text="Sure, send me the demo to try.",
                        reply_from_email="owner@peachstate.example",
                        reply_from_name="Mike",
                        dry_run=True,
                    )
                )

            self.assertEqual(res["executed_actions"][0], "BUILD_CUSTOM_INTAKE_MOCKUP")
            self.assertIn("ATTACH_DEMO_VIDEO", res["executed_actions"])
            body = res["recommended_response"]
            self.assertIn("https://athens-plum.vercel.app/?", body)
            self.assertIn("+17065550199", body)
            self.assertIn("$39/mo", body)
            self.assertIn("https://pay.example/39mo", body)
            self.assertLess(body.index("https://athens-plum.vercel.app/?"), body.index("https://www.loom.com/share/shortclip123"))
            self.assertNotIn("calendly.com", body.lower())
        finally:
            settings.PORTAL_PREVIEW_BASE_URL = orig_portal
            settings.DEMO_CALL_NUMBER = orig_demo_num
            settings.DEMO_VIDEO_URL = orig_demo_url
            settings.OFFER_MONTHLY_PRICE = orig_price
            settings.STRIPE_PAYMENT_LINK = orig_stripe

    def test_tiered_1_2_3_5_percent_bounce_shield_and_strict_checker_gate(self):
        """Verify 1% healthy / 2% edge / 3% domain cut to 1/day / >=5% cooked quarantine + strict pre-send checker gate."""
        from core.lead_replenisher import verify_email_before_send
        from core.safe_mailer import safe_mailer
        from database import add_email_account, save_campaign, save_lead

        cid = save_campaign("BounceShield", "24/7 intake", "Water Damage", "Austin, TX")
        lid = save_lead(cid, {"company_name": "Probe Co", "email": "ok@probeco.example"})

        # Shared custom domain '@shielddom.io': acc1 gets bounces while acc2 sits on same domain
        acc1 = add_email_account("sender1@shielddom.io", "sender1@shielddom.io", "pw", daily_limit=30, is_warmup=0)
        acc2 = add_email_account("sender2@shielddom.io", "sender2@shielddom.io", "pw", daily_limit=30, is_warmup=0)
        acc_bkp = add_email_account("bkp@cleanpool.io", "bkp@cleanpool.io", "pw", daily_limit=30, is_warmup=0, is_backup=True)

        conn = get_connection()
        conn.execute(
            "UPDATE email_accounts SET created_at = datetime('now', '-30 days'), health_reset_at = datetime('now', '-6 days') WHERE id IN (?, ?, ?)",
            (acc1, acc2, acc_bkp),
        )
        # Seed 99 clean sends + 1 bounce = 1.0% -> Tier 'healthy' (30/d)
        for _ in range(99):
            conn.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'sent', datetime('now', '-1 days'))",
                (lid, acc1),
            )
        conn.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'bounced', datetime('now', '-2 hours'))",
            (lid, acc1),
        )
        conn.commit()
        account_pool.invalidate_cache()
        self.assertEqual(account_pool.calculate_effective_limit(account_pool.get_account_by_id(acc1)), 30)

        # Add 2nd bounce (2/101 = 1.98% ~2% edge) -> Tier 'edge' (50% cut -> 15/d)
        conn.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'bounced', datetime('now', '-1 hours'))",
            (lid, acc1),
        )
        conn.commit()
        account_pool.invalidate_cache()
        g_edge = account_pool.evaluate_health_gate(account_pool.get_account_by_id(acc1))
        self.assertEqual(g_edge["bounce_tier"], "edge")
        self.assertEqual(account_pool.calculate_effective_limit(account_pool.get_account_by_id(acc1)), 15)

        # Add 3rd bounce (3/100 via trimming 2 sent or 4 total = >=3%) -> Tier 'cut_1_per_day' (strict 1/d on WHOLE domain + backup promoted)
        conn.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'bounced', datetime('now', '-30 minutes'))",
            (lid, acc1),
        )
        conn.execute(
            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'bounced', datetime('now', '-20 minutes'))",
            (lid, acc1),
        )
        conn.commit()
        account_pool.invalidate_cache()
        g_cut = account_pool.evaluate_health_gate(account_pool.get_account_by_id(acc1))
        self.assertEqual(g_cut["bounce_tier"], "cut_1_per_day")
        self.assertEqual(account_pool.calculate_effective_limit(account_pool.get_account_by_id(acc1)), 1)
        # Sibling inbox on the exact same '@shielddom.io' domain is ALSO cut to 1/day automatically!
        self.assertEqual(account_pool.calculate_effective_limit(account_pool.get_account_by_id(acc2)), 1)
        # Standby backup was auto-promoted to active!
        self.assertEqual(account_pool.get_account_by_id(acc_bkp)["status"], "active")

        # Add 2 more bounces (6/105 >= 5%) -> Tier 'cooked' (quarantined to warmup_only, effective_limit = 0)
        for _ in range(2):
            conn.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 's', 'b', 1, 'bounced', datetime('now', '-5 minutes'))",
                (lid, acc1),
            )
        conn.commit()
        conn.close()
        account_pool.invalidate_cache()
        g_cook = account_pool.evaluate_health_gate(account_pool.get_account_by_id(acc1))
        self.assertEqual(g_cook["bounce_tier"], "cooked")
        self.assertTrue(g_cook["critical"])
        self.assertEqual(account_pool.calculate_effective_limit(account_pool.get_account_by_id(acc1)), 0)

        # Strict Pre-Send Address Checker Gate ('Not valid, not sent')
        self.assertFalse(verify_email_before_send("user@mailinator.com")["valid"])
        self.assertFalse(verify_email_before_send("noreply@realcompany.com")["valid"])
        self.assertFalse(verify_email_before_send("joe@realcompany.com", stored_status="risky_catch_all")["valid"])
        self.assertFalse(verify_email_before_send("bad@realcompany.com", stored_status="invalid")["valid"])

        # Stored 'risky_catch_all' lead is blocked pre-flight by SafeMailer BEFORE touching SMTP
        lid_risky = save_lead(
            cid,
            {"company_name": "Risky Co", "email": "risky@riskyco.example", "email_verification_status": "risky_catch_all"},
        )
        self.assertGreater(lid_risky, 0)
        res_sm = asyncio.run(safe_mailer.send_plain_email("risky@riskyco.example", "test", "hello"))
        self.assertFalse(res_sm["success"])
        self.assertTrue(res_sm.get("preflight"))
        self.assertTrue(is_email_suppressed("risky@riskyco.example"))


if __name__ == "__main__":
    unittest.main()
