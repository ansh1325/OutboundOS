import os
import sqlite3
import json
import threading
from contextlib import contextmanager
from datetime import datetime, date
from typing import Dict, Any, List, Optional
from config import settings

_conn_tls = threading.local()


class _SharedConnProxy:
    """Thin proxy around a thread-local SQLite connection whose .close() defers to the enclosing context."""

    def __init__(self, real_conn: sqlite3.Connection):
        self._real = real_conn

    def close(self):
        return None

    def __getattr__(self, name: str):
        return getattr(self._real, name)


def _open_raw_connection() -> sqlite3.Connection:
    db_dir = os.path.dirname(os.path.abspath(settings.DATABASE_PATH))
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(settings.DATABASE_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    # Set busy timeout BEFORE cache & FK pragmas so initial checks never fail immediately on brief locks
    conn.execute("PRAGMA busy_timeout = 30000")     # 30-second retry queue to eliminate 'database locked' errors
    conn.execute("PRAGMA cache_size = -64000")      # 64MB RAM in-memory cache for ultra-fast queries
    conn.execute("PRAGMA foreign_keys = ON")        # Maintain relational integrity
    return conn


def get_connection():
    depth = getattr(_conn_tls, "depth", 0)
    cur_conn = getattr(_conn_tls, "conn", None)
    cur_path = getattr(_conn_tls, "db_path", None)
    if depth > 0 and cur_conn is not None and cur_path == settings.DATABASE_PATH:
        return _SharedConnProxy(cur_conn)
    return _open_raw_connection()


@contextmanager
def shared_read_connection():
    """Reuses a single SQLite connection across high-fanout read loops (e.g., 1,000+ inbox summary)."""
    depth = getattr(_conn_tls, "depth", 0)
    if depth > 0 and getattr(_conn_tls, "conn", None) is not None and getattr(_conn_tls, "db_path", None) == settings.DATABASE_PATH:
        _conn_tls.depth = depth + 1
        try:
            yield _conn_tls.conn
        finally:
            _conn_tls.depth = max(0, getattr(_conn_tls, "depth", 1) - 1)
        return

    real_conn = _open_raw_connection()
    _conn_tls.conn = real_conn
    _conn_tls.db_path = settings.DATABASE_PATH
    _conn_tls.depth = 1
    try:
        yield real_conn
    finally:
        _conn_tls.depth = 0
        _conn_tls.conn = None
        _conn_tls.db_path = None
        try:
            real_conn.close()
        except Exception:
            pass

def init_db():
    conn = _open_raw_connection()
    conn.execute("PRAGMA journal_mode = WAL")       # Persist Write-Ahead Logging once cleanly on init
    conn.execute("PRAGMA synchronous = NORMAL")     # High write throughput with full crash safety
    cursor = conn.cursor()
    
    # Email Accounts Pool (Supports 20+ Gmail/Outlook accounts)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS email_accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT UNIQUE NOT NULL,
        display_name TEXT DEFAULT 'Growth Partner',
        smtp_host TEXT DEFAULT 'smtp.gmail.com',
        smtp_port INTEGER DEFAULT 587,
        smtp_user TEXT NOT NULL,
        smtp_password TEXT NOT NULL,
        daily_limit INTEGER DEFAULT 30,
        is_warmup_enabled INTEGER DEFAULT 1,
        status TEXT DEFAULT 'active',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # Campaigns table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS campaigns (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT,
        offer_description TEXT NOT NULL,
        icp_description TEXT NOT NULL,
        target_location TEXT,
        status TEXT DEFAULT 'active',
        strategy_json TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    
    # Leads table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS leads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        campaign_id INTEGER,
        company_name TEXT NOT NULL,
        website TEXT,
        email TEXT,
        phone TEXT,
        location TEXT,
        rating REAL DEFAULT 0,
        review_count INTEGER DEFAULT 0,
        social_profiles TEXT,
        status TEXT DEFAULT 'discovered',
        lead_score INTEGER DEFAULT 0,
        score_breakdown TEXT,
        assigned_account_id INTEGER,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(campaign_id) REFERENCES campaigns(id),
        FOREIGN KEY(assigned_account_id) REFERENCES email_accounts(id)
    );
    """)
    
    # Audits table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS audits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lead_id INTEGER UNIQUE,
        raw_markdown TEXT,
        page_load_seconds REAL,
        identified_pain_points TEXT,
        buying_signals TEXT,
        tech_stack TEXT,
        recommended_angle TEXT,
        audit_slug TEXT UNIQUE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(lead_id) REFERENCES leads(id)
    );
    """)
    
    # Funnels table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS funnels (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lead_id INTEGER UNIQUE,
        slug TEXT UNIQUE,
        headline TEXT,
        subheadline TEXT,
        html_content TEXT,
        visits INTEGER DEFAULT 0,
        booking_clicked INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(lead_id) REFERENCES leads(id)
    );
    """)
    
    # Outreach table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS outreach (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lead_id INTEGER,
        account_id INTEGER,
        channel TEXT NOT NULL,
        subject TEXT,
        body TEXT NOT NULL,
        sequence_step INTEGER DEFAULT 1,
        status TEXT DEFAULT 'drafted',
        sent_at TIMESTAMP,
        reply_snippet TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(lead_id) REFERENCES leads(id),
        FOREIGN KEY(account_id) REFERENCES email_accounts(id)
    );
    """)
    
    # Dossiers table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS dossiers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lead_id INTEGER UNIQUE,
        company_summary TEXT,
        key_pain_points TEXT,
        conversation_openers TEXT,
        budget_tier TEXT,
        pricing_recommendation TEXT,
        objection_handlers TEXT,
        meeting_notes TEXT,
        deal_outcome TEXT DEFAULT 'pending',
        deal_value REAL DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(lead_id) REFERENCES leads(id)
    );
    """)
    
    # Feedback loop table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS feedback_insights (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        campaign_id INTEGER,
        total_leads INTEGER DEFAULT 0,
        contacted_count INTEGER DEFAULT 0,
        replies_count INTEGER DEFAULT 0,
        won_count INTEGER DEFAULT 0,
        winning_patterns TEXT,
        learnings_summary TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # Inbound email deduplication table (guarantees incoming emails are processed exactly once)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS processed_inbox_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER,
        message_id TEXT UNIQUE,
        sender_email TEXT,
        subject TEXT,
        detected_intent TEXT,
        processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # Schema migration checks
    try:
        cursor.execute("ALTER TABLE outreach ADD COLUMN account_id INTEGER")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE leads ADD COLUMN assigned_account_id INTEGER")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE leads ADD COLUMN decision_maker TEXT")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE leads ADD COLUMN mx_valid INTEGER DEFAULT 1")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE outreach ADD COLUMN angle_tag TEXT")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE leads ADD COLUMN site_signal TEXT")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE leads ADD COLUMN human_handoff INTEGER DEFAULT 0")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE leads ADD COLUMN human_followup_count INTEGER DEFAULT 0")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE leads ADD COLUMN human_last_outbound_at TIMESTAMP")
    except Exception:
        pass
    try:
        cursor.execute("ALTER TABLE leads ADD COLUMN human_last_nudge_at TIMESTAMP")
    except Exception:
        pass

    # =========================================================================
    # HIGH-SCALE PERFORMANCE INDEXES (Optimized for 100,000+ leads & 20+ inboxes)
    # =========================================================================
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_leads_campaign_id ON leads(campaign_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_leads_campaign_status ON leads(campaign_id, status)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_leads_email ON leads(email)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_leads_assigned_account ON leads(assigned_account_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_leads_score ON leads(lead_score DESC)")

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_outreach_lead_step ON outreach(lead_id, sequence_step)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_outreach_status_sent ON outreach(status, sent_at)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_outreach_account_date ON outreach(account_id, status, sent_at)")

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_processed_msg_id ON processed_inbox_messages(message_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_processed_sender ON processed_inbox_messages(sender_email)")

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_email_accounts_status ON email_accounts(status)")
    
    # System State table (Stores persistent scheduler run timestamps across laptop shutdowns)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS system_state (
        key TEXT PRIMARY KEY,
        value TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # Dynamic Column Migrations for Deliverability Health & First-Send Tracking
    cursor.execute("PRAGMA table_info(email_accounts)")
    existing_acc_cols = [r["name"] for r in cursor.fetchall()]
    if "first_send_date" not in existing_acc_cols:
        cursor.execute("ALTER TABLE email_accounts ADD COLUMN first_send_date TEXT")
    if "health_status" not in existing_acc_cols:
        cursor.execute("ALTER TABLE email_accounts ADD COLUMN health_status TEXT DEFAULT 'healthy'")
    if "last_error_at" not in existing_acc_cols:
        cursor.execute("ALTER TABLE email_accounts ADD COLUMN last_error_at TIMESTAMP")
    if "last_error_message" not in existing_acc_cols:
        cursor.execute("ALTER TABLE email_accounts ADD COLUMN last_error_message TEXT")
    if "last_sent_at" not in existing_acc_cols:
        cursor.execute("ALTER TABLE email_accounts ADD COLUMN last_sent_at TIMESTAMP")
    if "health_reset_at" not in existing_acc_cols:
        cursor.execute("ALTER TABLE email_accounts ADD COLUMN health_reset_at TIMESTAMP")
    if "cooldown_until" not in existing_acc_cols:
        cursor.execute("ALTER TABLE email_accounts ADD COLUMN cooldown_until TIMESTAMP")
    if "account_tag" not in existing_acc_cols:
        cursor.execute("ALTER TABLE email_accounts ADD COLUMN account_tag TEXT DEFAULT 'general'")
    if "is_backup" not in existing_acc_cols:
        cursor.execute("ALTER TABLE email_accounts ADD COLUMN is_backup INTEGER DEFAULT 0")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_email_accounts_tag_status ON email_accounts(account_tag, status, is_backup)")

    cursor.execute("PRAGMA table_info(outreach)")
    existing_outreach_cols = [r["name"] for r in cursor.fetchall()]
    if "is_warmup" not in existing_outreach_cols:
        cursor.execute("ALTER TABLE outreach ADD COLUMN is_warmup INTEGER DEFAULT 0")
    if "error_message" not in existing_outreach_cols:
        cursor.execute("ALTER TABLE outreach ADD COLUMN error_message TEXT")
    if "message_id" not in existing_outreach_cols:
        cursor.execute("ALTER TABLE outreach ADD COLUMN message_id TEXT")
    if "action_taken" not in existing_outreach_cols:
        cursor.execute("ALTER TABLE outreach ADD COLUMN action_taken TEXT")
    if "retry_after" not in existing_outreach_cols:
        cursor.execute("ALTER TABLE outreach ADD COLUMN retry_after TIMESTAMP")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_outreach_status_retry ON outreach(status, retry_after)")

    # CRM / Hunter / Pipedrive / Close Workspace Migrations
    cursor.execute("PRAGMA table_info(leads)")
    existing_lead_cols = [r["name"] for r in cursor.fetchall()]
    for col_name, col_def in (
        ("email_confidence", "INTEGER DEFAULT 0"),
        ("email_verification_status", "TEXT DEFAULT ''"),
        ("domain_pattern", "TEXT DEFAULT ''"),
        ("next_action", "TEXT DEFAULT ''"),
        ("next_action_at", "TIMESTAMP"),
        ("custom_demo_url", "TEXT DEFAULT ''"),
        ("rescue_attempted_at", "TIMESTAMP"),
        ("company_intel", "TEXT DEFAULT ''"),
        ("cc_emails", "TEXT DEFAULT '[]'"),
        ("thread_group_key", "TEXT DEFAULT ''"),
    ):
        if col_name not in existing_lead_cols:
            cursor.execute(f"ALTER TABLE leads ADD COLUMN {col_name} {col_def}")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_leads_thread_group ON leads(campaign_id, thread_group_key)")

    cursor.execute("PRAGMA table_info(dossiers)")
    existing_dossier_cols = [r["name"] for r in cursor.fetchall()]
    for col_name, col_def in (
        ("activity_log", "TEXT DEFAULT '[]'"),
        ("pipeline_stage", "TEXT DEFAULT ''"),
        ("probability", "INTEGER DEFAULT 25"),
    ):
        if col_name not in existing_dossier_cols:
            cursor.execute(f"ALTER TABLE dossiers ADD COLUMN {col_name} {col_def}")

    # Permanent Suppression List table (Zero tolerance for sending to unsubscribed / bounced leads)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS suppression_list (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT UNIQUE NOT NULL,
        reason TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_suppression_email ON suppression_list(email)")

    # Second Brain Knowledge Store (Continuous Reinforcement Learning & Self-Improvement)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS second_brain_memory (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        category TEXT NOT NULL,
        content TEXT NOT NULL,
        sample_quote TEXT,
        performance_score REAL DEFAULT 1.0,
        times_applied INTEGER DEFAULT 0,
        campaign_id INTEGER,
        campaign_mode TEXT DEFAULT 'missed_call_restoration',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("PRAGMA table_info(second_brain_memory)")
    sb_cols = [r["name"] for r in cursor.fetchall()]
    if "campaign_id" not in sb_cols:
        cursor.execute("ALTER TABLE second_brain_memory ADD COLUMN campaign_id INTEGER")
    if "campaign_mode" not in sb_cols:
        cursor.execute("ALTER TABLE second_brain_memory ADD COLUMN campaign_mode TEXT DEFAULT 'missed_call_restoration'")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_second_brain_cat ON second_brain_memory(category)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_second_brain_scope ON second_brain_memory(campaign_id, campaign_mode)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_outreach_message_id ON outreach(message_id)")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS system_notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        message TEXT NOT NULL,
        channel TEXT NOT NULL,
        status TEXT DEFAULT 'unread',
        dedup_key TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("PRAGMA table_info(system_notifications)")
    notif_cols = [r["name"] for r in cursor.fetchall()]
    if "dedup_key" not in notif_cols:
        cursor.execute("ALTER TABLE system_notifications ADD COLUMN dedup_key TEXT")

    # Persistent Autonomous Dot Goals, Long-Term Memory & Interactive Approvals
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS agent_goals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id TEXT NOT NULL,
        goal_text TEXT NOT NULL,
        goal_type TEXT NOT NULL DEFAULT 'general',
        params_json TEXT DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'pending',
        result_summary TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        completed_at TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_agent_goals_status ON agent_goals(status)")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS dot_memory (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        source TEXT DEFAULT 'telegram',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS dot_approvals (
        approval_id TEXT PRIMARY KEY,
        chat_id TEXT NOT NULL,
        action_type TEXT NOT NULL,
        summary TEXT NOT NULL,
        payload_json TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        resolved_at TIMESTAMP
    );
    """)

    cursor.execute("INSERT OR IGNORE INTO system_state (key, value) VALUES ('client_checkpoint_date', '2027-02-25')")
    cursor.execute("INSERT OR IGNORE INTO system_state (key, value) VALUES ('client_checkpoint_status', 'active')")

    # =========================================================================
    # MULTI-PLATFORM SOCIAL REACHOUT POOL & DISTRIBUTED WORKER TABLES
    # Completely decoupled from email_accounts (<= 30/inbox/day Gmail rule intact)
    # =========================================================================
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS social_accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        platform TEXT NOT NULL,
        handle TEXT NOT NULL,
        display_name TEXT DEFAULT '',
        profile_url TEXT DEFAULT '',
        session_dir TEXT DEFAULT '',
        execution_mode TEXT NOT NULL DEFAULT 'assisted',
        is_aged INTEGER NOT NULL DEFAULT 0,
        is_backup INTEGER NOT NULL DEFAULT 0,
        account_tag TEXT NOT NULL DEFAULT 'general',
        status TEXT NOT NULL DEFAULT 'active',
        daily_dm_limit INTEGER NOT NULL DEFAULT 18,
        daily_engage_limit INTEGER NOT NULL DEFAULT 35,
        hourly_action_limit INTEGER NOT NULL DEFAULT 6,
        actions_in_burst INTEGER NOT NULL DEFAULT 0,
        window_start_utc TEXT,
        last_action_at TIMESTAMP,
        cooldown_until TIMESTAMP,
        break_until TIMESTAMP,
        cooldown_reason TEXT DEFAULT '',
        last_error_at TIMESTAMP,
        last_error_message TEXT DEFAULT '',
        first_active_date TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(platform, handle)
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_social_accounts_platform ON social_accounts(platform, status)")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS social_leads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        campaign_id INTEGER,
        linked_lead_id INTEGER,
        platform TEXT NOT NULL,
        handle TEXT NOT NULL,
        profile_url TEXT NOT NULL,
        display_name TEXT DEFAULT '',
        company_name TEXT DEFAULT '',
        website TEXT DEFAULT '',
        location TEXT DEFAULT 'United States',
        bio_text TEXT DEFAULT '',
        recent_post_snippet TEXT DEFAULT '',
        recent_post_url TEXT DEFAULT '',
        pre_audit_summary TEXT DEFAULT '',
        intent_signal TEXT DEFAULT '',
        lead_score INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'discovered',
        assigned_social_account_id INTEGER,
        is_connected INTEGER NOT NULL DEFAULT 0,
        human_handoff INTEGER NOT NULL DEFAULT 0,
        next_action_at TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(platform, handle)
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_social_leads_status ON social_leads(platform, status, lead_score DESC)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_social_leads_linked ON social_leads(linked_lead_id)")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS social_outreach (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        social_lead_id INTEGER NOT NULL,
        social_account_id INTEGER,
        platform TEXT NOT NULL,
        action_type TEXT NOT NULL,
        sequence_step INTEGER NOT NULL DEFAULT 1,
        message_body TEXT NOT NULL DEFAULT '',
        target_url TEXT DEFAULT '',
        execution_mode TEXT NOT NULL DEFAULT 'assisted',
        status TEXT NOT NULL DEFAULT 'drafted',
        angle_tag TEXT DEFAULT '',
        external_thread_id TEXT DEFAULT '',
        reply_snippet TEXT DEFAULT '',
        error_message TEXT DEFAULT '',
        sent_at TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(social_lead_id) REFERENCES social_leads(id) ON DELETE CASCADE,
        FOREIGN KEY(social_account_id) REFERENCES social_accounts(id) ON DELETE SET NULL
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_social_outreach_lead ON social_outreach(social_lead_id, sequence_step)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_social_outreach_acc_dt ON social_outreach(social_account_id, status, sent_at)")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS outreach_workers (
        worker_id TEXT PRIMARY KEY,
        hostname TEXT DEFAULT '',
        platforms_csv TEXT DEFAULT 'twitter,instagram,linkedin,facebook_page,reddit,email',
        max_concurrency INTEGER DEFAULT 2,
        leased_count INTEGER DEFAULT 0,
        status TEXT DEFAULT 'online',
        last_heartbeat_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS social_content_posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        campaign_id INTEGER,
        product_name TEXT NOT NULL,
        offer_summary TEXT DEFAULT '',
        target_audience TEXT DEFAULT '',
        platform TEXT NOT NULL,
        social_account_id INTEGER,
        hook_angle TEXT NOT NULL DEFAULT 'pain_demo',
        hook_line TEXT NOT NULL DEFAULT '',
        script_json TEXT DEFAULT '{}',
        caption TEXT DEFAULT '',
        hashtags TEXT DEFAULT '',
        trigger_keyword TEXT NOT NULL DEFAULT 'GUIDE',
        media_filename TEXT DEFAULT '',
        media_path TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'ready',
        scheduled_at TIMESTAMP,
        posted_at TIMESTAMP,
        views INTEGER NOT NULL DEFAULT 0,
        likes INTEGER NOT NULL DEFAULT 0,
        comments_count INTEGER NOT NULL DEFAULT 0,
        dm_triggers_sent INTEGER NOT NULL DEFAULT 0,
        conversions INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(social_account_id) REFERENCES social_accounts(id) ON DELETE SET NULL
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_social_content_plat_status ON social_content_posts(platform, status, created_at DESC)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_social_content_hook ON social_content_posts(hook_angle, conversions DESC)")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS social_content_comments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_id INTEGER NOT NULL,
        author_handle TEXT NOT NULL,
        comment_text TEXT NOT NULL,
        matched_keyword TEXT DEFAULT '',
        ai_reply_text TEXT DEFAULT '',
        reply_status TEXT NOT NULL DEFAULT 'queued',
        dm_queued INTEGER NOT NULL DEFAULT 0,
        social_lead_id INTEGER,
        social_outreach_id INTEGER,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(post_id) REFERENCES social_content_posts(id) ON DELETE CASCADE,
        FOREIGN KEY(social_lead_id) REFERENCES social_leads(id) ON DELETE SET NULL
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_social_content_comments_post ON social_content_comments(post_id, created_at DESC)")

    conn.commit()
    conn.close()


def _safe_json_loads(raw: Any, default: Any):
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        if isinstance(default, dict) and isinstance(raw, str):
            return {"standard": raw}
        return default


def resolve_campaign_id(campaign_id: Optional[int] = None) -> int:
    """Returns requested campaign_id if valid, else active campaign or auto-created default campaign (never FK-fails)."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if campaign_id is not None:
            row = cursor.execute("SELECT id FROM campaigns WHERE id = ? LIMIT 1", (campaign_id,)).fetchone()
            if row:
                return int(row["id"])
        row = cursor.execute("SELECT id FROM campaigns WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
        if row:
            return int(row["id"])
        row = cursor.execute("SELECT id FROM campaigns ORDER BY id DESC LIMIT 1").fetchone()
        if row:
            return int(row["id"])
        cursor.execute("""
        INSERT INTO campaigns (name, offer_description, icp_description, target_location, strategy_json)
        VALUES ('Water Rescue Automation', '24/7 Missed-Call Recovery & Emergency Photo Intake', 'US Water Damage Restoration', 'United States', '{}')
        """)
        conn.commit()
        return int(cursor.lastrowid)
    finally:
        conn.close()


def get_system_state(key: str, default: str = "") -> str:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM system_state WHERE key = ?", (key,))
        row = cursor.fetchone()
        return row["value"] if row else default
    finally:
        conn.close()


def set_system_state(key: str, value: str):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO system_state (key, value, updated_at) 
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP
        """, (key, value))
        conn.commit()
    finally:
        conn.close()


def update_account_warmup_settings(account_id: int, is_warmup: int, is_brand_new: bool = True):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if is_brand_new:
            cursor.execute("""
            UPDATE email_accounts 
            SET is_warmup_enabled = ?, created_at = CURRENT_TIMESTAMP 
            WHERE id = ?
            """, (is_warmup, account_id))
        else:
            cursor.execute("UPDATE email_accounts SET is_warmup_enabled = ? WHERE id = ?", (is_warmup, account_id))
        conn.commit()
    finally:
        conn.close()


def add_email_account(email: str, smtp_user: str, smtp_pass: str, smtp_host: str = "smtp.gmail.com", smtp_port: int = 587, name: str = "Growth Partner", is_warmup: int = 1, daily_limit: int = 30, account_tag: str = "general", is_backup: bool = False) -> int:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        clean_email = email.strip().lower()
        clean_tag = (account_tag or "general").strip().lower() or "general"
        clamped_limit = min(30, max(1, int(daily_limit or 30)))
        status_val = "backup" if is_backup else "active"
        backup_flag = 1 if is_backup else 0
        if smtp_host == "smtp.gmail.com" and any(prov in clean_email for prov in ("outlook", "hotmail", "live.com", "msn.com")):
            smtp_host = "smtp-mail.outlook.com"
        cursor.execute("""
        INSERT INTO email_accounts (email, display_name, smtp_host, smtp_port, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, health_status, last_error_message, account_tag, is_backup)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'healthy', NULL, ?, ?)
        ON CONFLICT(email) DO UPDATE SET
            display_name = excluded.display_name,
            smtp_host = excluded.smtp_host,
            smtp_port = excluded.smtp_port,
            smtp_user = excluded.smtp_user,
            smtp_password = excluded.smtp_password,
            daily_limit = excluded.daily_limit,
            is_warmup_enabled = excluded.is_warmup_enabled,
            status = excluded.status,
            health_status = 'healthy',
            cooldown_until = NULL,
            last_error_at = NULL,
            health_reset_at = CURRENT_TIMESTAMP,
            last_error_message = NULL,
            account_tag = excluded.account_tag,
            is_backup = excluded.is_backup
        """, (clean_email, name, smtp_host, smtp_port, smtp_user.strip(), smtp_pass, clamped_limit, is_warmup, status_val, clean_tag, backup_flag))
        cursor.execute("SELECT id FROM email_accounts WHERE LOWER(email) = ?", (clean_email,))
        row = cursor.fetchone()
        acc_id = row["id"] if row else cursor.lastrowid
        conn.commit()
        return acc_id
    finally:
        conn.close()


def bulk_upsert_email_accounts(accounts: List[Dict[str, Any]]) -> List[int]:
    """Single-transaction bulk upsert enabling 100-1000+ email accounts without lock churn."""
    if not accounts:
        return []
    conn = get_connection()
    try:
        cursor = conn.cursor()
        emails_ordered: List[str] = []
        rows_to_upsert = []
        for acc in accounts:
            clean_email = str(acc.get("email") or "").strip().lower()
            if not clean_email or "@" not in clean_email:
                continue
            clean_tag = (str(acc.get("account_tag") or "general").strip().lower() or "general")
            clamped_limit = min(30, max(1, int(acc.get("daily_limit") or 30)))
            is_backup = bool(acc.get("is_backup"))
            status_val = "backup" if is_backup else "active"
            backup_flag = 1 if is_backup else 0
            smtp_host = str(acc.get("smtp_host") or "smtp.gmail.com").strip()
            if smtp_host == "smtp.gmail.com" and any(prov in clean_email for prov in ("outlook", "hotmail", "live.com", "msn.com")):
                smtp_host = "smtp-mail.outlook.com"
            smtp_port = int(acc.get("smtp_port") or 587)
            smtp_user = str(acc.get("smtp_user") or clean_email).strip()
            smtp_pass = str(acc.get("smtp_password") or acc.get("smtp_pass") or "")
            name = str(acc.get("display_name") or acc.get("name") or "").strip()
            is_warmup = int(acc.get("is_warmup") if acc.get("is_warmup") is not None else 1)
            emails_ordered.append(clean_email)
            rows_to_upsert.append((
                clean_email, name, smtp_host, smtp_port, smtp_user, smtp_pass,
                clamped_limit, is_warmup, status_val, clean_tag, backup_flag,
            ))
        if rows_to_upsert:
            cursor.executemany("""
            INSERT INTO email_accounts (email, display_name, smtp_host, smtp_port, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, health_status, last_error_message, account_tag, is_backup)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'healthy', NULL, ?, ?)
            ON CONFLICT(email) DO UPDATE SET
                display_name = excluded.display_name,
                smtp_host = excluded.smtp_host,
                smtp_port = excluded.smtp_port,
                smtp_user = excluded.smtp_user,
                smtp_password = excluded.smtp_password,
                daily_limit = excluded.daily_limit,
                is_warmup_enabled = excluded.is_warmup_enabled,
                status = excluded.status,
                health_status = 'healthy',
                cooldown_until = NULL,
                last_error_at = NULL,
                health_reset_at = CURRENT_TIMESTAMP,
                last_error_message = NULL,
                account_tag = excluded.account_tag,
                is_backup = excluded.is_backup
            """, rows_to_upsert)
            conn.commit()
        if not emails_ordered:
            return []
        ph = ",".join("?" for _ in emails_ordered)
        found = cursor.execute(
            f"SELECT id, LOWER(email) AS em FROM email_accounts WHERE LOWER(email) IN ({ph})",
            emails_ordered,
        ).fetchall()
        id_map = {r["em"]: int(r["id"]) for r in found}
        return [id_map[em] for em in emails_ordered if em in id_map]
    finally:
        conn.close()


def bulk_tag_email_accounts(
    account_ids: Optional[List[int]] = None,
    account_tag: str = "general",
    from_tag: Optional[str] = None,
    is_backup: Optional[bool] = None,
) -> int:
    """Bulk updates account_tag (and optional backup status) across arbitrary sets of accounts."""
    clean_tag = (account_tag or "general").strip().lower() or "general"
    conn = get_connection()
    try:
        cur = conn.cursor()
        sets = ["account_tag = ?"]
        params: List[Any] = [clean_tag]
        if is_backup is not None:
            sets.append("is_backup = ?")
            sets.append("status = ?")
            params.append(1 if is_backup else 0)
            params.append("backup" if is_backup else "active")
        where_parts: List[str] = []
        if account_ids:
            clean_ids = [int(x) for x in account_ids]
            ph = ",".join("?" for _ in clean_ids)
            where_parts.append(f"id IN ({ph})")
            params.extend(clean_ids)
        elif from_tag is not None:
            where_parts.append("LOWER(COALESCE(account_tag, 'general')) = ?")
            params.append((from_tag or "general").strip().lower())
        else:
            return 0
        sql = f"UPDATE email_accounts SET {', '.join(sets)} WHERE {' AND '.join(where_parts)}"
        cur.execute(sql, params)
        updated = cur.rowcount or 0
        conn.commit()
        return int(updated)
    finally:
        conn.close()


def get_all_email_accounts() -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id, email, display_name, smtp_host, smtp_port, daily_limit, is_warmup_enabled, status, COALESCE(is_backup, 0) AS is_backup, COALESCE(account_tag, 'general') AS account_tag, created_at FROM email_accounts")
        return [dict(r) for r in cursor.fetchall()]
    finally:
        conn.close()


def save_campaign(offer: str, icp: str, location: str, name: str = "", strategy: dict = None) -> int:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO campaigns (name, offer_description, icp_description, target_location, strategy_json)
        VALUES (?, ?, ?, ?, ?)
        """, (name or f"Campaign: {offer[:30]}", offer, icp, location, json.dumps(strategy or {})))
        campaign_id = cursor.lastrowid
        conn.commit()
        return campaign_id
    finally:
        conn.close()

def _normalize_website_host(url: str) -> str:
    if not url:
        return ""
    host = url.strip().lower()
    for prefix in ("https://", "http://"):
        if host.startswith(prefix):
            host = host[len(prefix):]
    if host.startswith("www."):
        host = host[4:]
    return host.split("/")[0].split("?")[0].strip()


def save_lead(campaign_id: int, lead_data: dict) -> int:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        lead_email = (lead_data.get("email") or "").strip().lower()
        website = (lead_data.get("website") or "").strip()
        website_host = _normalize_website_host(website)
        company_name = (lead_data.get("company_name") or "").strip()

        existing_id = None
        if lead_email:
            cursor.execute(
                "SELECT id FROM leads WHERE campaign_id = ? AND LOWER(TRIM(COALESCE(email, ''))) = ? LIMIT 1",
                (campaign_id, lead_email),
            )
            row = cursor.fetchone()
            if row:
                existing_id = row["id"]

        if existing_id is None and website_host:
            host_root = ".".join(website_host.split(".")[-2:]) if "." in website_host else website_host
            cursor.execute(
                "SELECT id, website FROM leads WHERE campaign_id = ? AND website IS NOT NULL AND website != '' AND LOWER(website) LIKE ?",
                (campaign_id, f"%{host_root}%"),
            )
            for cand in cursor.fetchall():
                if _normalize_website_host(cand["website"]) == website_host:
                    existing_id = cand["id"]
                    break

        if existing_id is None and company_name:
            cursor.execute(
                "SELECT id, email, website FROM leads WHERE campaign_id = ? AND LOWER(TRIM(company_name)) = LOWER(?) LIMIT 1",
                (campaign_id, company_name),
            )
            row = cursor.fetchone()
            if row and (not lead_email and not website_host or (not row["email"] and not row["website"])):
                existing_id = row["id"]

        if existing_id is not None:
            lead_id = existing_id
            raw_intel_up = lead_data.get("company_intel") or ""
            intel_up_str = json.dumps(raw_intel_up) if isinstance(raw_intel_up, (dict, list)) else str(raw_intel_up)
            cursor.execute("""
            UPDATE leads
            SET website = COALESCE(NULLIF(TRIM(website), ''), ?),
                email = COALESCE(NULLIF(TRIM(email), ''), ?),
                phone = COALESCE(NULLIF(TRIM(phone), ''), ?),
                location = COALESCE(NULLIF(TRIM(location), ''), ?),
                decision_maker = CASE
                    WHEN NULLIF(TRIM(decision_maker), '') IS NULL OR LOWER(TRIM(decision_maker)) IN ('owner', 'team', 'unknown')
                    THEN COALESCE(NULLIF(TRIM(?), ''), decision_maker)
                    ELSE decision_maker
                END,
                site_signal = COALESCE(NULLIF(TRIM(site_signal), ''), ?),
                company_intel = COALESCE(NULLIF(TRIM(company_intel), ''), ?),
                email_confidence = CASE WHEN COALESCE(email_confidence, 0) = 0 THEN ? ELSE email_confidence END,
                email_verification_status = COALESCE(NULLIF(TRIM(email_verification_status), ''), ?)
            WHERE id = ?
            """, (
                website,
                lead_email or lead_data.get("email", ""),
                lead_data.get("phone", ""),
                lead_data.get("location", ""),
                lead_data.get("decision_maker", ""),
                (lead_data.get("site_signal") or lead_data.get("pitch_angle") or "")[:450],
                intel_up_str[:2500],
                int(lead_data.get("email_confidence") or 0),
                str(lead_data.get("email_verification_status") or ""),
                lead_id,
            ))
        else:
            raw_intel = lead_data.get("company_intel") or ""
            intel_str = json.dumps(raw_intel) if isinstance(raw_intel, (dict, list)) else str(raw_intel)
            cursor.execute("""
            INSERT INTO leads (
                campaign_id, company_name, website, email, phone, location, rating, review_count,
                social_profiles, lead_score, decision_maker, mx_valid, site_signal,
                email_confidence, email_verification_status, domain_pattern, company_intel
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                campaign_id,
                company_name or "Unknown",
                website,
                lead_email or lead_data.get("email", ""),
                lead_data.get("phone", ""),
                lead_data.get("location", ""),
                lead_data.get("rating", 0.0),
                lead_data.get("review_count", 0),
                json.dumps(lead_data.get("social_profiles", {})),
                lead_data.get("lead_score", 0),
                lead_data.get("decision_maker", ""),
                1 if lead_data.get("mx_valid", True) else 0,
                (lead_data.get("site_signal") or lead_data.get("pitch_angle") or "")[:450],
                int(lead_data.get("email_confidence") or 0),
                str(lead_data.get("email_verification_status") or ""),
                str(lead_data.get("domain_pattern") or ""),
                intel_str[:2500],
            ))
            lead_id = cursor.lastrowid

        conn.commit()
        return lead_id
    finally:
        conn.close()

def update_lead_status(lead_id: int, status: str, lead_score: Optional[int] = None, score_breakdown: Optional[dict] = None):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if lead_score is not None:
            cursor.execute("""
            UPDATE leads SET status = ?, lead_score = ?, score_breakdown = ? WHERE id = ?
            """, (status, lead_score, json.dumps(score_breakdown or {}), lead_id))
        else:
            cursor.execute("UPDATE leads SET status = ? WHERE id = ?", (status, lead_id))
        conn.commit()
    finally:
        conn.close()


def save_audit(lead_id: int, audit_data: dict) -> int:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT OR REPLACE INTO audits (lead_id, raw_markdown, page_load_seconds, identified_pain_points, buying_signals, tech_stack, recommended_angle, audit_slug)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            lead_id,
            audit_data.get("raw_markdown", ""),
            audit_data.get("page_load_seconds", 0.0),
            json.dumps(audit_data.get("identified_pain_points", [])),
            json.dumps(audit_data.get("buying_signals", [])),
            json.dumps(audit_data.get("tech_stack", [])),
            audit_data.get("recommended_angle", ""),
            audit_data.get("audit_slug", f"audit-lead-{lead_id}")
        ))
        audit_id = cursor.lastrowid
        conn.commit()
        return audit_id
    finally:
        conn.close()


def save_funnel(lead_id: int, slug: str, headline: str, subheadline: str, html_content: str):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO funnels (lead_id, slug, headline, subheadline, html_content)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(lead_id) DO UPDATE SET
            slug = COALESCE(NULLIF(funnels.slug, ''), excluded.slug),
            headline = excluded.headline,
            subheadline = excluded.subheadline,
            html_content = excluded.html_content
        """, (lead_id, slug, headline, subheadline, html_content))
        conn.commit()
    finally:
        conn.close()


def save_outreach(
    lead_id: int,
    channel: str,
    subject: str,
    body: str,
    step: int = 1,
    account_id: Optional[int] = None,
    angle_tag: Optional[str] = None,
    status: str = "drafted",
    allow_replied: bool = False,
    sent_at_now: bool = False,
    message_id: Optional[str] = None,
):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT email, status FROM leads WHERE id = ?", (lead_id,))
        lead_row = cursor.fetchone()
        if lead_row:
            blocked_lead_statuses = ("bounced", "unsubscribed") if allow_replied else ("bounced", "unsubscribed", "replied")
            if lead_row["status"] in blocked_lead_statuses:
                return None
            lead_email = (lead_row["email"] or "").strip().lower()
            if lead_email:
                cursor.execute("SELECT 1 FROM suppression_list WHERE LOWER(email) = ?", (lead_email,))
                if cursor.fetchone():
                    return None

        if status in ("sent", "drafted") and int(step or 0) < 98:
            cursor.execute("""
            SELECT id FROM outreach
            WHERE lead_id = ? AND sequence_step = ? AND status IN ('sent', 'drafted')
            LIMIT 1
            """, (lead_id, step))
            if cursor.fetchone():
                return None

        if sent_at_now:
            cursor.execute("""
            INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, sent_at, account_id, angle_tag, message_id)
            VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?)
            """, (lead_id, channel, subject, body, step, status, account_id, angle_tag, message_id))
        else:
            cursor.execute("""
            INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status, account_id, angle_tag, message_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (lead_id, channel, subject, body, step, status, account_id, angle_tag, message_id))
        outreach_id = cursor.lastrowid
        conn.commit()
        return outreach_id
    finally:
        conn.close()


def save_dossier(lead_id: int, dossier: dict):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO dossiers (lead_id, company_summary, key_pain_points, conversation_openers, budget_tier, pricing_recommendation, objection_handlers)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(lead_id) DO UPDATE SET
            company_summary = excluded.company_summary,
            key_pain_points = excluded.key_pain_points,
            conversation_openers = excluded.conversation_openers,
            budget_tier = excluded.budget_tier,
            pricing_recommendation = excluded.pricing_recommendation,
            objection_handlers = excluded.objection_handlers
        """, (
            lead_id,
            dossier.get("company_summary", ""),
            json.dumps(dossier.get("key_pain_points", [])),
            json.dumps(dossier.get("conversation_openers", [])),
            dossier.get("budget_tier", "Mid-tier"),
            json.dumps(dossier.get("pricing_recommendation", {})),
            json.dumps(dossier.get("objection_handlers", []))
        ))
        conn.commit()
    finally:
        conn.close()


def get_campaign_leads(campaign_id: int) -> List[Dict[str, Any]]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT l.*, a.audit_slug, a.recommended_angle, f.slug as funnel_slug, d.id as has_dossier
        FROM leads l
        LEFT JOIN audits a ON l.id = a.lead_id
        LEFT JOIN funnels f ON l.id = f.lead_id
        LEFT JOIN dossiers d ON l.id = d.lead_id
        WHERE l.campaign_id = ?
        ORDER BY l.lead_score DESC, l.created_at DESC
        """, (campaign_id,))
        return [dict(r) for r in cursor.fetchall()]
    finally:
        conn.close()


def get_lead_details(lead_id: int) -> Optional[Dict[str, Any]]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT l.*, c.offer_description, c.icp_description, c.target_location
        FROM leads l
        JOIN campaigns c ON l.campaign_id = c.id
        WHERE l.id = ?
        """, (lead_id,))
        lead_row = cursor.fetchone()
        if not lead_row:
            return None
        lead = dict(lead_row)

        cursor.execute("SELECT * FROM audits WHERE lead_id = ?", (lead_id,))
        audit_row = cursor.fetchone()
        lead["audit"] = dict(audit_row) if audit_row else None
        if lead["audit"]:
            lead["audit"]["identified_pain_points"] = _safe_json_loads(lead["audit"].get("identified_pain_points"), [])
            lead["audit"]["buying_signals"] = _safe_json_loads(lead["audit"].get("buying_signals"), [])
            lead["audit"]["tech_stack"] = _safe_json_loads(lead["audit"].get("tech_stack"), [])

        cursor.execute("SELECT * FROM funnels WHERE lead_id = ?", (lead_id,))
        funnel_row = cursor.fetchone()
        lead["funnel"] = dict(funnel_row) if funnel_row else None

        cursor.execute("SELECT * FROM outreach WHERE lead_id = ? ORDER BY sequence_step ASC", (lead_id,))
        lead["outreach"] = [dict(r) for r in cursor.fetchall()]

        cursor.execute("SELECT * FROM dossiers WHERE lead_id = ?", (lead_id,))
        dossier_row = cursor.fetchone()
        lead["dossier"] = dict(dossier_row) if dossier_row else None
        if lead["dossier"]:
            lead["dossier"]["key_pain_points"] = _safe_json_loads(lead["dossier"].get("key_pain_points"), [])
            lead["dossier"]["conversation_openers"] = _safe_json_loads(lead["dossier"].get("conversation_openers"), [])
            lead["dossier"]["pricing_recommendation"] = _safe_json_loads(lead["dossier"].get("pricing_recommendation"), {})
            lead["dossier"]["objection_handlers"] = _safe_json_loads(lead["dossier"].get("objection_handlers"), [])
        return lead
    finally:
        conn.close()

init_db()

def is_email_suppressed(email: str) -> bool:
    """Checks if an email is in the permanent suppression list."""
    if not email:
        return True
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM suppression_list WHERE LOWER(email) = LOWER(?)", (email.strip(),))
        row = cursor.fetchone()
        return bool(row)
    finally:
        conn.close()

def add_to_suppression_list(email: str, reason: str = "unsubscribe", conn=None):
    """Adds an email to the permanent suppression list and blocks future outreach."""
    if not email:
        return
    close_conn = False
    if conn is None:
        conn = get_connection()
        close_conn = True
    try:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT OR IGNORE INTO suppression_list (email, reason) 
        VALUES (LOWER(?), ?)
        """, (email.strip(), reason))
        if close_conn:
            conn.commit()
    finally:
        if close_conn:
            conn.close()

def remove_from_suppression_list(email: str, reasons: Optional[tuple] = None, conn=None) -> int:
    """Removes a falsely suppressed email (optionally filtered by reason) and returns rows deleted."""
    if not email:
        return 0
    close_conn = False
    if conn is None:
        conn = get_connection()
        close_conn = True
    try:
        cursor = conn.cursor()
        if reasons:
            placeholders = ",".join("?" for _ in reasons)
            cursor.execute(
                f"DELETE FROM suppression_list WHERE LOWER(TRIM(email)) = LOWER(TRIM(?)) AND reason IN ({placeholders})",
                (email.strip(), *reasons),
            )
        else:
            cursor.execute("DELETE FROM suppression_list WHERE LOWER(TRIM(email)) = LOWER(TRIM(?))", (email.strip(),))
        deleted = int(cursor.rowcount or 0)
        if close_conn:
            conn.commit()
        return deleted
    finally:
        if close_conn:
            conn.close()

def get_kill_switch_status() -> bool:
    """Returns True if the Emergency Kill Switch is ACTIVE (all sending halted)."""
    val = get_system_state("emergency_kill_switch", "0")
    return val in ("1", "true", "True")

def set_kill_switch(is_active: bool):
    """Sets the Emergency Kill Switch state."""
    set_system_state("emergency_kill_switch", "1" if is_active else "0")


def create_agent_goal(
    chat_id: str,
    goal_text: str,
    goal_type: str = "general",
    params: Optional[Dict[str, Any]] = None,
    status: str = "pending",
) -> int:
    """Persists a new background Dot goal submitted via Telegram or API."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO agent_goals (chat_id, goal_text, goal_type, params_json, status)
            VALUES (?, ?, ?, ?, ?)
            """,
            (str(chat_id), goal_text.strip(), goal_type, json.dumps(params or {}), status),
        )
        conn.commit()
        return int(cursor.lastrowid)
    finally:
        conn.close()


def update_agent_goal(goal_id: int, status: str, result_summary: str = "") -> None:
    """Updates an autonomous Dot goal status and optional result summary."""
    conn = get_connection()
    try:
        completed_clause = ", completed_at = CURRENT_TIMESTAMP" if status in ("completed", "failed", "cancelled") else ""
        conn.execute(
            f"""
            UPDATE agent_goals
            SET status = ?, result_summary = ?, updated_at = CURRENT_TIMESTAMP {completed_clause}
            WHERE id = ?
            """,
            (status, (result_summary or "")[:1500], int(goal_id)),
        )
        conn.commit()
    finally:
        conn.close()


def get_recent_agent_goals(limit: int = 12) -> List[Dict[str, Any]]:
    """Returns recent Dot goals ordered newest first."""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM agent_goals ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["params"] = _safe_json_loads(d.get("params_json"), {})
            out.append(d)
        return out
    finally:
        conn.close()


def set_dot_memory(key: str, value: str, source: str = "telegram") -> None:
    """Stores or updates a standing rule/preference in persistent Dot memory."""
    clean_key = (key or "").strip()[:120]
    if not clean_key:
        return
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO dot_memory (key, value, source, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                source = excluded.source,
                updated_at = CURRENT_TIMESTAMP
            """,
            (clean_key, (value or "").strip()[:1000], source),
        )
        conn.commit()
    finally:
        conn.close()


def get_dot_memories(limit: int = 20) -> List[Dict[str, Any]]:
    """Returns persisted Dot rules and preferences ordered most recent first."""
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT key, value, source, updated_at FROM dot_memory ORDER BY updated_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def create_dot_approval(
    approval_id: str,
    chat_id: str,
    action_type: str,
    summary: str,
    payload: Optional[Dict[str, Any]] = None,
) -> None:
    """Creates a pending human-in-the-loop approval record for an inline Telegram button prompt."""
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO dot_approvals (approval_id, chat_id, action_type, summary, payload_json, status)
            VALUES (?, ?, ?, ?, ?, 'pending')
            """,
            (approval_id, str(chat_id), action_type, summary[:500], json.dumps(payload or {})),
        )
        conn.commit()
    finally:
        conn.close()


def get_dot_approval(approval_id: str) -> Optional[Dict[str, Any]]:
    """Fetches a Dot approval record with decoded payload JSON."""
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM dot_approvals WHERE approval_id = ?", (approval_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["payload"] = _safe_json_loads(d.get("payload_json"), {})
        return d
    finally:
        conn.close()


def resolve_dot_approval(approval_id: str, status: str = "approved") -> bool:
    """Marks a pending approval as approved/rejected atomically, returning True if updated from pending."""
    conn = get_connection()
    try:
        cur = conn.execute(
            """
            UPDATE dot_approvals
            SET status = ?, resolved_at = CURRENT_TIMESTAMP
            WHERE approval_id = ? AND status = 'pending'
            """,
            (status, approval_id),
        )
        conn.commit()
        return int(cur.rowcount or 0) > 0
    finally:
        conn.close()


def get_social_pause_status() -> bool:
    """Returns True when social outreach is paused independently of email outreach."""
    return get_system_state("social_outreach_paused", "0") in ("1", "true", "True")


def set_social_pause_status(paused: bool) -> None:
    """Pauses or resumes the Mass Social Reachout Agent independently of Gmail."""
    set_system_state("social_outreach_paused", "1" if paused else "0")


def add_social_account(
    platform: str,
    handle: str,
    display_name: str = "",
    profile_url: str = "",
    execution_mode: str = "assisted",
    is_aged: bool = False,
    is_backup: bool = False,
    account_tag: str = "general",
    daily_dm_limit: Optional[int] = None,
    daily_engage_limit: Optional[int] = None,
    hourly_action_limit: Optional[int] = None,
) -> int:
    """Registers or updates a social account cleanly isolated from email_accounts limits."""
    from config import BASE_DIR

    plat = (platform or "").strip().lower()
    if plat == "x":
        plat = "twitter"
    elif plat == "fb":
        plat = "facebook_page"
    elif plat in ("yt", "youtube", "shorts"):
        plat = "youtube_shorts"
    clean_handle = (handle or "").strip().lstrip("@").lower()
    if not plat or not clean_handle:
        raise ValueError("platform and handle are required")

    default_caps = {
        "instagram": (18, 40, 6),
        "linkedin": (20, 35, 6),
        "twitter": (18, 40, 8),
        "facebook_page": (0, 35, 12),
        "youtube_shorts": (0, 25, 6),
        "tiktok": (10, 30, 6),
        "reddit": (15, 25, 5),
        "skool": (12, 20, 5),
    }
    def_dm, def_eng, def_hr = default_caps.get(plat, (15, 30, 6))
    eff_dm = def_dm if daily_dm_limit is None else max(0, int(daily_dm_limit))
    if plat in ("facebook_page", "youtube_shorts"):
        # Meta Pages and Shorts do not allow unsolicited cold DMs; inbound/comments only
        eff_dm = 0
    eff_eng = def_eng if daily_engage_limit is None else max(1, int(daily_engage_limit))
    eff_hr = def_hr if hourly_action_limit is None else max(1, int(hourly_action_limit))

    mode = execution_mode if execution_mode in ("browser_auto", "assisted") else "assisted"
    status_val = "backup" if is_backup else "active"
    safe_dir_name = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in f"{plat}_{clean_handle}")
    sess_dir = str((BASE_DIR / "data" / "social_sessions" / safe_dir_name).resolve())

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO social_accounts (
                platform, handle, display_name, profile_url, session_dir, execution_mode,
                is_aged, is_backup, account_tag, status, daily_dm_limit, daily_engage_limit,
                hourly_action_limit, first_active_date
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, DATE('now'))
            ON CONFLICT(platform, handle) DO UPDATE SET
                display_name = excluded.display_name,
                profile_url = CASE WHEN excluded.profile_url != '' THEN excluded.profile_url ELSE social_accounts.profile_url END,
                execution_mode = excluded.execution_mode,
                is_aged = excluded.is_aged,
                is_backup = excluded.is_backup,
                account_tag = excluded.account_tag,
                status = excluded.status,
                daily_dm_limit = excluded.daily_dm_limit,
                daily_engage_limit = excluded.daily_engage_limit,
                hourly_action_limit = excluded.hourly_action_limit,
                last_error_message = ''
            """,
            (
                plat,
                clean_handle,
                (display_name or clean_handle).strip(),
                (profile_url or "").strip(),
                sess_dir,
                mode,
                1 if is_aged else 0,
                1 if is_backup else 0,
                (account_tag or "general").strip().lower() or "general",
                status_val,
                eff_dm,
                eff_eng,
                eff_hr,
            ),
        )
        row = cur.execute(
            "SELECT id FROM social_accounts WHERE platform = ? AND handle = ? LIMIT 1",
            (plat, clean_handle),
        ).fetchone()
        conn.commit()
        return int(row["id"])
    finally:
        conn.close()


def get_all_social_accounts(platform: Optional[str] = None) -> List[Dict[str, Any]]:
    """Lists all social accounts optionally filtered by platform."""
    conn = get_connection()
    try:
        if platform:
            plat = platform.strip().lower()
            rows = conn.execute("SELECT * FROM social_accounts WHERE platform = ? ORDER BY id ASC", (plat,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM social_accounts ORDER BY platform ASC, id ASC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def is_social_lead_suppressed(
    profile_url: str = "",
    handle: str = "",
    platform: str = "",
    linked_lead_id: Optional[int] = None,
) -> bool:
    """
    Blocks social outreach if this prospect opted out on social OR if their linked email lead
    already replied, booked, unsubscribed, or entered suppression_list.
    """
    conn = get_connection()
    try:
        if linked_lead_id:
            lrow = conn.execute(
                "SELECT email, status, COALESCE(human_handoff, 0) AS hh FROM leads WHERE id = ? LIMIT 1",
                (int(linked_lead_id),),
            ).fetchone()
            if lrow:
                st = (lrow["status"] or "").lower()
                if lrow["hh"] == 1 or st in (
                    "replied",
                    "hot_deal_in_progress",
                    "meeting_booked",
                    "won",
                    "unsubscribed",
                    "not_interested",
                    "trial_active",
                ):
                    return True
                if lrow["email"]:
                    sup = conn.execute(
                        "SELECT 1 FROM suppression_list WHERE LOWER(TRIM(email)) = LOWER(TRIM(?)) LIMIT 1",
                        (lrow["email"],),
                    ).fetchone()
                    if sup:
                        return True

        clean_url = (profile_url or "").strip().lower()
        clean_handle = (handle or "").strip().lstrip("@").lower()
        clean_plat = (platform or "").strip().lower()
        if clean_url:
            srow = conn.execute(
                "SELECT status FROM social_leads WHERE LOWER(profile_url) = ? LIMIT 1",
                (clean_url,),
            ).fetchone()
            if srow and srow["status"] in ("opted_out", "replied", "hot_deal_in_progress", "meeting_booked", "won"):
                return True
        if clean_handle and clean_plat:
            srow2 = conn.execute(
                "SELECT status FROM social_leads WHERE platform = ? AND handle = ? LIMIT 1",
                (clean_plat, clean_handle),
            ).fetchone()
            if srow2 and srow2["status"] in ("opted_out", "replied", "hot_deal_in_progress", "meeting_booked", "won"):
                return True
        return False
    finally:
        conn.close()


def upsert_social_lead(data: Dict[str, Any]) -> int:
    """Inserts or updates a social-first lead cleanly without requiring an email address."""
    plat = (data.get("platform") or "").strip().lower()
    if plat == "x":
        plat = "twitter"
    if plat == "fb":
        plat = "facebook_page"
    handle = (data.get("handle") or "").strip().lstrip("@").lower()
    profile_url = (data.get("profile_url") or "").strip()
    if not plat or not handle or not profile_url:
        raise ValueError("platform, handle, and profile_url required")

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO social_leads (
                campaign_id, linked_lead_id, platform, handle, profile_url,
                display_name, company_name, website, location, bio_text,
                recent_post_snippet, recent_post_url, pre_audit_summary,
                intent_signal, lead_score, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(platform, handle) DO UPDATE SET
                website = CASE WHEN excluded.website != '' THEN excluded.website ELSE social_leads.website END,
                company_name = CASE WHEN excluded.company_name != '' THEN excluded.company_name ELSE social_leads.company_name END,
                pre_audit_summary = CASE WHEN excluded.pre_audit_summary != '' THEN excluded.pre_audit_summary ELSE social_leads.pre_audit_summary END,
                recent_post_snippet = CASE WHEN excluded.recent_post_snippet != '' THEN excluded.recent_post_snippet ELSE social_leads.recent_post_snippet END,
                lead_score = MAX(social_leads.lead_score, excluded.lead_score),
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                data.get("campaign_id"),
                data.get("linked_lead_id"),
                plat,
                handle,
                profile_url,
                (data.get("display_name") or "").strip()[:80],
                (data.get("company_name") or "").strip()[:80],
                (data.get("website") or "").strip()[:300],
                (data.get("location") or "United States").strip()[:80],
                (data.get("bio_text") or "").strip()[:400],
                (data.get("recent_post_snippet") or "").strip()[:300],
                (data.get("recent_post_url") or "").strip()[:300],
                (data.get("pre_audit_summary") or "").strip()[:300],
                (data.get("intent_signal") or "").strip()[:250],
                int(data.get("lead_score") or 50),
                data.get("status") or "discovered",
            ),
        )
        row = cur.execute(
            "SELECT id FROM social_leads WHERE platform = ? AND handle = ? LIMIT 1",
            (plat, handle),
        ).fetchone()
        conn.commit()
        return int(row["id"])
    finally:
        conn.close()
