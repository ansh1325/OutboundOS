import asyncio
from core.clean_copywriter import generate_safe_sequence, sanitize_body, sanitize_subject
from core.safe_mailer import safe_mailer
from core.account_pool import account_pool
from database import get_connection

async def test_adaptive_copywriter():
    print("=" * 60)
    print("TEST 1: ADAPTIVE COPYWRITING & STRICT <100 WORDS ENFORCEMENT")
    print("=" * 60)

    # 1. Rich Data Scenario
    print("\n--- [CASE A] Rich Data Lead ---")
    rich_seq = await generate_safe_sequence(
        company_name="Vance Dental Wellness",
        website="https://vancedentalwellness.com",
        offer="Mobile Patient Intake Optimization & Instant Booking Funnel",
        detected_pain="Mobile page response time is 4.3 seconds causing 35% drop-off on booking form",
        decision_maker="Dr. Marcus Vance",
        icp="Private Dental Practices"
    )

    print(f"Subject ({len(rich_seq['subject'])} chars): {rich_seq['subject']}")
    assert 12 <= len(rich_seq['subject']) <= 45, f"Subject length invalid: {len(rich_seq['subject'])}"
    assert rich_seq['subject'] == rich_seq['subject'].lower(), "Subject must be lowercase"

    for step in range(1, 6):
        body = rich_seq[f"step_{step}"]
        words = body.split()
        word_count = len(words)
        print(f"\n[Touch {step}] ({word_count} words):\n{body}")
        assert word_count <= 100, f"Touch {step} exceeded 100 words! Count: {word_count}"
        if step == 1:
            assert "http://" not in body and "https://" not in body, "Touch 1 must contain ZERO links"
            assert "dr. marcus" in body.lower() or "vance" in body.lower() or "marcus" in body.lower(), "Should personalize greeting"

    # 2. Sparse Data Scenario
    print("\n--- [CASE B] Sparse Data Lead (Minimal Crawl / No Contact Name) ---")
    sparse_seq = await generate_safe_sequence(
        company_name="Apex Global Logistics",
        website="https://apexgl.com",
        offer="Automated Freight Intake & Instant Quote System",
        detected_pain="",  # Empty / sparse
        decision_maker=None, # Missing name
        icp="Freight Brokers"
    )

    print(f"Subject ({len(sparse_seq['subject'])} chars): {sparse_seq['subject']}")
    for step in range(1, 6):
        body = sparse_seq[f"step_{step}"]
        words = body.split()
        word_count = len(words)
        print(f"\n[Touch {step}] ({word_count} words):\n{body}")
        assert word_count <= 100, f"Touch {step} exceeded 100 words! Count: {word_count}"
        if step == 1:
            assert "http://" not in body and "https://" not in body, "Touch 1 must contain ZERO links"
            # Must not invent a fake name or hallucinate fake numbers
            assert "dr." not in body.lower() and "mr." not in body.lower()

    print("\n>>> All copywriter checks passed! Strict <= 100 words enforced, adaptive personalization verified.")

def test_daily_limits_and_capacity():
    print("\n" + "=" * 60)
    print("TEST 2: 30 EMAILS/DAY LIMIT & ACCOUNT POOL INTEGRITY")
    print("=" * 60)

    summary = account_pool.get_pool_summary()
    print(f"Total Accounts in Pool: {summary['total_accounts']}")
    print(f"Total Daily Pool Capacity: {summary['total_capacity_today']} emails/day")
    print(f"Sent Today: {summary['total_sent_today']}")
    print(f"Remaining Capacity: {summary['remaining_capacity']}")

    can_send = safe_mailer.can_send_today()
    print(f"Can Send Today check: {can_send}")

    # Theoretical Math Verification for 20 Accounts
    accounts_count = 20
    cap_per_account = 30
    daily_gross_sends = accounts_count * cap_per_account # 600 sends/day
    avg_touches_per_lead = 4.28 # In 5-touch sequence with 18% stop-on-reply before completion
    
    daily_fresh_leads = daily_gross_sends / avg_touches_per_lead
    monthly_fresh_leads_30d = daily_fresh_leads * 30
    monthly_fresh_leads_22d = daily_fresh_leads * 22

    print("\n--- [20 ACCOUNTS MATHEMATICAL BREAKDOWN] ---")
    print(f"- Accounts in Pool: {accounts_count}")
    print(f"- Safe Hard Cap: {cap_per_account} emails/day per inbox")
    print(f"- Daily Gross Outbound: {daily_gross_sends} emails/day (Followups + Day 1 combined)")
    print(f"- Average Touches per Lead (with Stop-on-Reply): {avg_touches_per_lead:.2f} emails")
    print(f"- Fresh New Decision-Makers Contacted Per Day: ~{daily_fresh_leads:.0f} leads/day")
    print(f"- Monthly Fresh Leads Contacted (30 Calendar Days): ~{monthly_fresh_leads_30d:.0f} unique leads/month")
    print(f"- Monthly Fresh Leads Contacted (22 Business Days): ~{monthly_fresh_leads_22d:.0f} unique leads/month")
    print(f"- Estimated Meeting Bookings (at 2.5% booking rate): ~{monthly_fresh_leads_30d * 0.025:.0f} sales calls/month")

if __name__ == "__main__":
    asyncio.run(test_adaptive_copywriter())
    test_daily_limits_and_capacity()

