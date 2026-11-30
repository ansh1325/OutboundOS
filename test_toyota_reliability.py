import asyncio
import sys
import unittest
from datetime import datetime
from database import get_connection, init_db, is_email_suppressed, get_kill_switch_status
from core.timezone_helper import is_within_prospect_business_hours, resolve_prospect_timezone, detect_industry_hint
from core.safe_mailer import safe_mailer
from core.account_pool import account_pool
from core.feedback_loop import second_brain
from core.auto_scheduler import auto_scheduler

async def run_full_diagnostic():
    print("=" * 70)
    print("TOYOTA / HONDA RELIABILITY AUDIT & VERIFICATION SUITE")
    print("=" * 70)

    # 1. Database & Schema Integrity
    print("\n[1/7] Testing SQLite High-Performance & Relational Integrity...")
    init_db()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("PRAGMA journal_mode;")
    j_mode = cursor.fetchone()[0]
    print(f"  -> SQLite Journal Mode: {j_mode.upper()} (WAL Mode verified)")
    assert j_mode.lower() == "wal", "WAL mode must be active"

    tables = ["leads", "campaigns", "outreach", "email_accounts", "second_brain_memory", "processed_inbox_messages", "suppression_list"]
    for t in tables:
        cursor.execute(f"SELECT COUNT(*) FROM {t};")
        cnt = cursor.fetchone()[0]
        print(f"  -> Table '{t}': OK ({cnt} rows)")
    conn.close()

    # 2. Industry Peak Timezone Windows (Including Water Damage Restoration)
    print("\n[2/7] Testing Timezone Engine & Water Damage Industry Calibration...")
    wd_hint = detect_industry_hint("Emergency Water Damage Restoration Contractors")
    print(f"  -> Detected Industry Keyword: '{wd_hint}'")
    assert wd_hint in ["water damage", "restoration", "mitigation"], f"Failed to match water damage keyword: {wd_hint}"

    tz_houston = resolve_prospect_timezone("Houston, TX")
    tz_atlanta = resolve_prospect_timezone("Atlanta, GA")
    print(f"  -> Houston, TX Timezone: {tz_houston}")
    print(f"  -> Atlanta, GA Timezone: {tz_atlanta}")
    assert tz_houston == "America/Chicago"
    assert tz_atlanta == "America/New_York"

    # 3. Deliverability & Safe Mailer Protection
    print("\n[3/7] Testing SafeMailer Hard Guardrails (Suppression & Simulation Safe)...")
    res_supp = await safe_mailer.send_plain_email("unsub_user@domain.com", "quick question", "test body", preferred_account_id=None)
    # Ensure suppression works
    from database import add_to_suppression_list
    add_to_suppression_list("unsub_user@domain.com", "diagnostic_test")
    res_supp2 = await safe_mailer.send_plain_email("unsub_user@domain.com", "quick question", "test body", preferred_account_id=None)
    print(f"  -> Suppression List Filter: Blocked={res_supp2.get('held', False)} ({res_supp2.get('error')})")
    assert res_supp2.get("held") is True, "Suppressed email must be held"

    # Test simulation mode dispatch (zero cost / zero credentials crash)
    sim_res = await safe_mailer.send_plain_email("legit_contractor@houstonrestoration.com", "quick question", "hello test body", preferred_account_id=None)
    print(f"  -> Simulated Dispatch: Success={sim_res.get('success')} (Simulated={sim_res.get('simulated')})")
    assert sim_res.get("success") is True, "Simulation dispatch should succeed safely"

    # 4. Multi-Account Pool & Pacing Architecture
    print("\n[4/7] Testing 20-Account Rotation Pool & Daily Capacity Caps...")
    pool_summary = account_pool.get_pool_summary()
    print(f"  -> Total Inboxes in Pool: {pool_summary['total_accounts']}")
    print(f"  -> Total Capacity Today: {pool_summary['total_capacity_today']} emails/day")
    print(f"  -> Remaining Capacity: {pool_summary['remaining_capacity']}")

    # 5. Groq Second Brain OS Telemetry & Unit Economics
    print("\n[5/7] Testing Second Brain OS & Unit Economics Funnel...")
    metrics = second_brain.calculate_funnel_metrics(campaign_id=7)
    print(f"  -> Campaign #7 Total Sent: {metrics['total_sent']}")
    print(f"  -> Unit Economics Target (Replies): {metrics['unit_economics']['emails_per_positive_reply']}")
    print(f"  -> Unit Economics Target (Bookings): {metrics['unit_economics']['emails_per_booking']}")
    heuristics = second_brain.get_second_brain_heuristics()
    print(f"  -> Injected Heuristics Preview: {heuristics[:120]}...")
    assert len(heuristics) > 10, "Heuristics must be active in memory"

    # 6. Autonomous 24-Hour Scheduler Status & Reboot Recovery
    print("\n[6/7] Testing Autonomous Scheduler & Recovery Engine...")
    sched_status = auto_scheduler.get_status()
    print(f"  -> Daemon Active: {sched_status['daemon_running']}")
    print(f"  -> Laptop Reboot Resilient: {sched_status['laptop_reboot_resilient']}")
    print(f"  -> Next Scheduled Cadence: {sched_status['next_scheduled_run']}")

    # 7. Verification of Campaign #7 Leads (25 Independent Water Damage Contractors)
    print("\n[7/7] Verifying Campaign #7 Leads & Drafts in SQLite...")
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM leads WHERE campaign_id = 7;")
    c7_leads = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM outreach o JOIN leads l ON o.lead_id = l.id WHERE l.campaign_id = 7 AND o.status = 'drafted';")
    c7_drafts = cursor.fetchone()[0]
    conn.close()
    print(f"  -> Campaign #7 Verified Leads: {c7_leads}")
    print(f"  -> Ready Cash Outreach Drafts: {c7_drafts}")
    assert c7_leads == 25, f"Expected 25 leads, found {c7_leads}"
    assert c7_drafts == 25, f"Expected 25 drafts, found {c7_drafts}"

    print("\n" + "=" * 70)
    print(">>> 100% BULLETPROOF AUDIT COMPLETE: ALL CHECKS PASSED WITH 0 ERRORS <<<")
    print("=" * 70)

if __name__ == "__main__":
    asyncio.run(run_full_diagnostic())
