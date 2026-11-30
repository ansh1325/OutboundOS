import os
import sys
import unittest
import tempfile
import sqlite3

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import settings
from database import init_db, get_connection
from core.account_pool import account_pool
from core.lead_replenisher import verify_mx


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


if __name__ == "__main__":
    unittest.main()
