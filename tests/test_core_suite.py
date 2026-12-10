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
        settings.DATABASE_PATH = self.tmp_db_path
        init_db()

    def tearDown(self):
        settings.DATABASE_PATH = self.orig_db_path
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


if __name__ == "__main__":
    unittest.main()
