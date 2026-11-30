import asyncio
from database import (
    init_db, is_email_suppressed, add_to_suppression_list,
    get_kill_switch_status, set_kill_switch
)
from core.safe_mailer import safe_mailer
from core.clean_copywriter import sanitize_body

def test_guardrails():
    print("=" * 60)
    print("TESTING CLAUDE'S HARD CODE-LEVEL GUARDRAILS")
    print("=" * 60)

    init_db()

    # 1. Fact-Checker & Hallucination Scrubber Test
    raw_bad_text = "I saw prospective patients have to fill out 8 fields and click through 3 subpages."
    cleaned = sanitize_body(raw_bad_text)
    print("\n[Fact-Checker Guardrail]:")
    print("Raw:    ", raw_bad_text)
    print("Cleaned:", cleaned)
    assert "8 fields" not in cleaned, "Hallucinated field count was not scrubbed!"
    assert "3 subpages" not in cleaned, "Hallucinated subpage count was not scrubbed!"
    print(">>> Fact-checker / hallucination scrubber verified!")

    # 2. Permanent Suppression List Test
    test_suppressed_email = "unsubscribe_test@domain.com"
    add_to_suppression_list(test_suppressed_email, reason="unsubscribed_by_prospect")
    is_supp = is_email_suppressed(test_suppressed_email)
    print(f"\n[Suppression List Guardrail]: Is {test_suppressed_email} blocked? -> {is_supp}")
    assert is_supp is True, "Suppression list check failed!"

    # 3. Emergency Kill Switch Test
    print("\n[Emergency Kill Switch Test]:")
    set_kill_switch(False)
    assert get_kill_switch_status() is False
    assert safe_mailer.can_send_today() is True

    # Activate kill switch
    set_kill_switch(True)
    assert get_kill_switch_status() is True
    can_send_blocked = safe_mailer.can_send_today()
    print(f"Kill Switch ACTIVE -> safe_mailer.can_send_today() = {can_send_blocked}")
    assert can_send_blocked is False, "Kill switch failed to halt sending!"

    # Deactivate kill switch
    set_kill_switch(False)
    assert safe_mailer.can_send_today() is True
    print(">>> Emergency Kill Switch verified! Halts all sending with 0 exceptions.")

    print("\n" + "=" * 60)
    print("ALL CLAUDE CODE-LEVEL GUARDRAILS VERIFIED & ACTIVE!")
    print("=" * 60)

if __name__ == "__main__":
    test_guardrails()

