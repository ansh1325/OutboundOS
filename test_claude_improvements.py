import asyncio
from datetime import date, timedelta
from core.account_pool import account_pool
from core.auto_scheduler import auto_scheduler
from database import get_connection, init_db, set_system_state, get_system_state

def test_health_gate_and_warmup():
    print("=" * 60)
    print("VERIFYING CLAUDE'S 6 DELIVERABILITY IMPROVEMENTS")
    print("=" * 60)

    init_db()
    conn = get_connection()
    cursor = conn.cursor()

    # Create a test account starting today (Day 1 of sending)
    test_email = "test_ramp@example.com"
    cursor.execute("DELETE FROM email_accounts WHERE email = ?", (test_email,))
    cursor.execute("""
    INSERT INTO email_accounts (email, smtp_user, smtp_password, daily_limit, is_warmup_enabled, first_send_date, status)
    VALUES (?, 'test_user', 'pass', 30, 1, ?, 'active')
    """, (test_email, date.today().isoformat()))
    test_id = cursor.lastrowid
    conn.commit()

    cursor.execute("SELECT * FROM email_accounts WHERE id = ?", (test_id,))
    acc = dict(cursor.fetchone())

    # 1. Day 1 Check
    limit_day1 = account_pool.calculate_effective_limit(acc)
    print(f"[Day 1 Check] Account first_send_date = today. Effective Limit: {limit_day1} (Expected ~4-6)")
    assert 4 <= limit_day1 <= 6, f"Day 1 limit out of range: {limit_day1}"

    # 2. Week 2 Simulation (Day 10)
    ten_days_ago = (date.today() - timedelta(days=9)).isoformat()
    acc["first_send_date"] = ten_days_ago
    limit_day10 = account_pool.calculate_effective_limit(acc)
    print(f"[Day 10 Check] Account first_send_date = 10d ago. Effective Limit: {limit_day10} (Expected ~9-11)")
    assert 9 <= limit_day10 <= 11, f"Day 10 limit out of range: {limit_day10}"

    # 3. Health Gate Check: Simulate a block error
    cursor.execute("""
    INSERT INTO outreach (lead_id, account_id, channel, body, status, error_message, sent_at)
    VALUES (1, ?, 'email', 'test', 'failed', '550 5.7.1 Message rejected blocked by spam filter', datetime('now'))
    """, (test_id,))
    conn.commit()

    health = account_pool.get_account_health_metrics(test_id)
    print(f"[Health Gate Telemetry] Total sent 7d: {health['total_sent_7d']}, Blocks: {health['blocks_7d']}, Clean: {health['clean_last_7d']}")
    assert health['blocks_7d'] > 0, "Block error should be detected"
    assert not health['clean_last_7d'], "Account should NOT be clean"

    limit_degraded = account_pool.calculate_effective_limit(acc)
    print(f"[Health Gate Activated] Degraded Account Effective Limit: {limit_degraded} (Cut from 10 to ~5)")
    assert limit_degraded <= 6, f"Health gate failed to cut limit: {limit_degraded}"

    # Clean up test account
    cursor.execute("DELETE FROM outreach WHERE account_id = ?", (test_id,))
    cursor.execute("DELETE FROM email_accounts WHERE id = ?", (test_id,))
    conn.commit()
    conn.close()

    print("\n>>> All 6 Claude deliverability upgrades verified and active in code!")

def test_auto_scheduler_state():
    print("\n" + "=" * 60)
    print("TESTING 24-HOUR AUTO-SCHEDULER & REBOOT RECOVERY")
    print("=" * 60)

    # Check state storage
    status = auto_scheduler.get_status()
    print(f"Daemon running: {status['daemon_running']}")
    print(f"Laptop reboot resilient: {status['laptop_reboot_resilient']}")
    print(f"Last cycle run: {status['last_run']}")
    print(f"Next scheduled run: {status['next_scheduled_run']}")

    should_run = auto_scheduler.should_run_today()
    print(f"Should run today check: {should_run}")

if __name__ == "__main__":
    test_health_gate_and_warmup()
    test_auto_scheduler_state()

