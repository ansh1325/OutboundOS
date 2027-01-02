import asyncio
import email
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from email import policy
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app
from config import settings
from core.account_pool import account_pool
from core.campaign_analytics import campaign_analytics
from core.campaign_media import (
    AUDIENCE_PRESETS,
    extract_campaign_rules,
    resolve_media_for_step,
)
from core.imap_poller import imap_poller
from core.safe_mailer import safe_mailer
from core.sequence_manager import sequence_manager
from database import get_connection, init_db


TINY_GIF89A = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00"
    b"!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00"
    b"\x00\x02\x02D\x01\x00;"
)


@contextmanager
def isolated_temp_db():
    prev_db = settings.DATABASE_PATH
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        settings.DATABASE_PATH = str(Path(tmpdir) / "test_campaigns_suite.db")
        account_pool.invalidate_cache()
        init_db()
        try:
            yield tmpdir
        finally:
            account_pool.invalidate_cache()
            settings.DATABASE_PATH = prev_db


class TestCampaignsAnalyticsAndMedia(unittest.TestCase):
    def test_unlimited_account_scaling_bulk_upsert_and_pool_tags(self):
        with isolated_temp_db():
            client = TestClient(app)
            bulk_accounts = [
                {
                    "email": f"sender{i}@outreach{i % 25}.com",
                    "smtp_user": f"sender{i}@outreach{i % 25}.com",
                    "smtp_password": "app-password-secret",
                    "smtp_host": "smtp.gmail.com",
                    "smtp_port": 587,
                    "display_name": f"Sender {i}",
                    "is_warmup": 0,
                    "daily_limit": 30,
                    "account_tag": "saas" if i < 150 else "ecom",
                    "is_backup": (i >= 240),
                }
                for i in range(250)
            ]
            res = client.post("/api/accounts/bulk", json={"accounts": bulk_accounts})
            self.assertEqual(res.status_code, 200)
            data = res.json()
            self.assertTrue(data["success"])
            self.assertEqual(data["count"], 250)

            # Force created_at aged so all non-backup accounts expose full capacity cleanly
            conn = get_connection()
            conn.execute("UPDATE email_accounts SET created_at = '2025-01-01 00:00:00'")
            conn.commit()
            conn.close()
            account_pool.invalidate_cache()

            all_stats = client.get("/api/pool-stats?limit=50&offset=0").json()
            self.assertEqual(all_stats["filtered_account_count"], 250)
            self.assertEqual(len(all_stats["accounts"]), 50)
            self.assertIn("saas", all_stats["tag_breakdown"])
            self.assertEqual(all_stats["tag_breakdown"]["saas"]["active"], 150)
            self.assertEqual(all_stats["tag_breakdown"]["ecom"]["active"], 90)
            self.assertEqual(all_stats["tag_breakdown"]["ecom"]["backup"], 10)
            self.assertGreaterEqual(all_stats["total_capacity_today"], 240 * 28)

            stats_saas = client.get("/api/pool-stats?tag=saas&limit=50&offset=0").json()
            self.assertEqual(stats_saas["filtered_account_count"], 150)
            self.assertEqual(len(stats_saas["accounts"]), 50)

            # Bulk re-tag ecom -> retail cleanly
            retag = client.post(
                "/api/accounts/bulk-tag",
                json={"from_tag": "ecom", "account_tag": "retail"},
            )
            self.assertEqual(retag.status_code, 200)
            self.assertEqual(retag.json()["updated_count"], 100)

            full_stats = client.get("/api/pool-stats?summary_only=true").json()
            self.assertEqual(full_stats["total_accounts"], 250)
            self.assertEqual(len(full_stats["accounts"]), 0)
            self.assertIn("retail", full_stats["tag_breakdown"])
            self.assertEqual(full_stats["tag_breakdown"]["retail"]["total"], 100)

            # Verify IMAP poller concurrency scales cleanly across 40 active accounts
            polled_seen = []

            async def _fake_poll(acc):
                polled_seen.append(acc["id"])
                return []

            with patch.object(imap_poller, "poll_account", side_effect=_fake_poll):
                conn = get_connection()
                conn.execute("UPDATE email_accounts SET status = 'paused' WHERE id > 40")
                conn.commit()
                conn.close()
                poll_out = asyncio.run(imap_poller.poll_all_accounts(skip_if_recent_seconds=0.0))
            self.assertEqual(poll_out["accounts_checked"], 40)
            self.assertEqual(len(polled_seen), 40)

    def test_campaign_personas_rules_copy_injection_and_daily_cap(self):
        with isolated_temp_db():
            client = TestClient(app)

            # Create specialized SaaS campaign with custom copy rules, followups=2, daily_cap=1, min_score=75
            create_res = client.post(
                "/api/campaigns",
                json={
                    "name": "SaaS Churn Shield",
                    "audience_type": "saas_founders",
                    "offer_description": "Automated SaaS Trial Recovery Engine",
                    "icp_description": "B2B SaaS Founders",
                    "target_location": "Austin, TX",
                    "account_tag": "saas",
                    "strict_inbox_isolation": True,
                    "followups_per_lead": 2,
                    "daily_cap_override": 1,
                    "min_lead_score": 75,
                    "custom_copy_rules": "Mention SOC2-free zero-install setup in sentence 2.",
                    "media_enabled": True,
                    "builtin_media_assets": ["outboundos-demo.gif"],
                },
            )
            self.assertEqual(create_res.status_code, 200)
            cid = create_res.json()["campaign_id"]
            rules = extract_campaign_rules(create_res.json()["rules"])
            self.assertEqual(rules["audience_type"], "saas_founders")
            self.assertEqual(rules["followups_per_lead"], 2)
            self.assertEqual(rules["max_cold_touches"], 3)
            self.assertEqual(rules["daily_cap_override"], 1)
            self.assertEqual(rules["min_lead_score"], 75)
            self.assertIn("outboundos-demo.gif", rules["media_files"])

            # Patch rules live
            patch_res = client.patch(
                f"/api/campaigns/{cid}/rules",
                json={
                    "followups_per_lead": 3,
                    "min_lead_score": 70,
                    "custom_copy_rules": "Highlight 1-click webhook setup and keep under 70 words.",
                },
            )
            self.assertEqual(patch_res.status_code, 200)
            self.assertEqual(patch_res.json()["rules"]["max_cold_touches"], 4)
            self.assertEqual(patch_res.json()["rules"]["min_lead_score"], 70)

            # Verify custom copy rules flow into generate_dynamic_touch1 & followups
            seen_prompts = []

            async def _fake_llm_json(prompt, system_prompt=""):
                seen_prompts.append(prompt)
                return {
                    "subject": "quick q austin",
                    "body": "Hi Sam,\n\nSaw Acme Cloud ships developer billing tools in Austin. It runs via 1-click webhook setup with zero app installs and we partner with one company per area.\n\nOpen to a quick look?\n\n- Ansh",
                }

            from core import clean_copywriter
            with patch.object(clean_copywriter.llm, "generate_json", side_effect=_fake_llm_json):
                t1 = asyncio.run(
                    clean_copywriter.generate_dynamic_touch1(
                        company_name="Acme Cloud",
                        city="Austin, TX",
                        decision_maker="Sam",
                        offer="Automated SaaS Trial Recovery",
                        icp="B2B SaaS Founders",
                        strategy_json=patch_res.json()["rules"],
                    )
                )
            self.assertTrue(any("Highlight 1-click webhook setup" in p for p in seen_prompts))
            self.assertIn("quick q austin", t1["subject"])

            # Verify daily_cap_override=1 & min_lead_score=70 enforce strictly during run_daily_outreach_cycle
            conn = get_connection()
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, account_tag, created_at)
                VALUES ('alex@saasout.io', 'Alex', 'alex@saasout.io', 'pw', 30, 0, 'active', 'saas', '2025-01-01 00:00:00')
                """
            )
            acc_id = cur.lastrowid
            # Lead 1: score 50 (< min_lead_score 70 -> skipped!)
            # Lead 2: score 90 -> sent!
            # Lead 3: score 85 -> held because daily_cap_override=1!
            leads_seed = [
                ("LowFit Software", "founder@lowfit.io", 50),
                ("HighFit SaaS", "ceo@highfit.io", 90),
                ("SecondFit SaaS", "cto@secondfit.io", 85),
            ]
            for name, mail, sc in leads_seed:
                cur.execute(
                    """
                    INSERT INTO leads (campaign_id, company_name, website, email, location, status, lead_score, email_verification_status, email_confidence)
                    VALUES (?, ?, ?, ?, 'Austin, TX', 'ready_for_outreach', ?, 'verified', 95)
                    """,
                    (cid, name, f"https://{mail.split('@')[1]}", mail, sc),
                )
                lid = cur.lastrowid
                cur.execute(
                    """
                    INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status)
                    VALUES (?, 'email', 'quick q austin', ?, 1, 'drafted')
                    """,
                    (
                        lid,
                        f"Hi there,\n\nSaw {name} offers cloud tools around Austin. Nothing disrupts your current stack and we only partner with one team per area.\n\nOpen to seeing a quick example?\n\n- Ansh",
                    ),
                )
            conn.commit()
            conn.close()
            account_pool.invalidate_cache()

            sent_calls = []

            async def _fake_send_email(**kwargs):
                sent_calls.append(kwargs)
                return {"success": True, "account_id": acc_id, "message_id": f"<msg-{len(sent_calls)}@saasout.io>"}

            from core import sequence_manager as sm_mod
            with patch.object(sm_mod.safe_mailer, "send_plain_email", side_effect=_fake_send_email), \
                 patch.object(sm_mod.safe_mailer, "wait_human_delay", return_value=None), \
                 patch.object(imap_poller, "poll_all_accounts", return_value={"new_replies_found": 0}), \
                 patch.object(sequence_manager, "_is_immediate_full_day_burst", return_value=True), \
                 patch("core.sequence_manager.evaluate_prospect_send_timing", return_value={"allowed": True, "is_peak": True, "tier": 2, "reason": "Test peak"}), \
                 patch("core.sequence_manager.should_hold_for_audience_peak", return_value=(False, "Test peak")):
                cycle_res = asyncio.run(sequence_manager.run_daily_outreach_cycle())

            self.assertEqual(cycle_res["new_leads_contacted"], 1)
            self.assertEqual(len(sent_calls), 1)
            self.assertEqual(sent_calls[0]["to_email"], "ceo@highfit.io")

    def test_campaign_analytics_funnel_and_conversion_rates(self):
        with isolated_temp_db():
            client = TestClient(app)
            c1 = client.post(
                "/api/campaigns",
                json={
                    "name": "Plumbing Emergency Capture",
                    "audience_type": "local_trades",
                    "offer_description": "Missed call photo capture",
                    "icp_description": "Plumbing shops",
                },
            ).json()["campaign_id"]
            c2 = client.post(
                "/api/campaigns",
                json={
                    "name": "Agency Partner Growth",
                    "audience_type": "agencies_consultants",
                    "offer_description": "White-label pipeline",
                    "icp_description": "Marketing agencies",
                    "account_tag": "agency",
                },
            ).json()["campaign_id"]

            conn = get_connection()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, created_at) "
                "VALUES ('ops@testmail.io', 'Ansh', 'ops@testmail.io', 'pw', 30, 0, 'active', '2025-01-01 00:00:00')"
            )
            acc_id = cur.lastrowid

            # Seed 10 leads in Campaign 1 (8 contacted statuses + 2 ready)
            statuses_c1 = [
                "ready_for_outreach",
                "ready_for_outreach",
                "contacted",
                "contacted",
                "completed_no_reply",
                "bounced",
                "unsubscribed",
                "replied",        # human reply
                "replied",        # will mark as AUTO_TICKET_ACK -> must NOT count as human reply!
                "meeting_booked", # positive + conversion + human reply
                "won",            # positive + conversion + human reply
            ]
            for idx, st in enumerate(statuses_c1):
                em = f"lead{idx}@plumb{idx}.com"
                cur.execute(
                    "INSERT INTO leads (campaign_id, company_name, email, status, assigned_account_id) VALUES (?, ?, ?, ?, ?)",
                    (c1, f"Plumb {idx}", em, st, acc_id),
                )
                lid = cur.lastrowid
                if st not in ("ready_for_outreach",):
                    o_stat = "bounced" if st == "bounced" else "sent"
                    cur.execute(
                        "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, angle_tag, sent_at) "
                        "VALUES (?, ?, 'email', ?, 'Body text', 1, ?, ?, CURRENT_TIMESTAMP)",
                        (lid, acc_id, f"quick q town {idx % 2}", o_stat, "live_preview_page" if idx >= 7 else "pain_question"),
                    )
                    if st == "won":
                        cur.execute(
                            "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) "
                            "VALUES (?, ?, 'email', 'Re: quick q town', 'Followup', 2, 'sent', CURRENT_TIMESTAMP)",
                            (lid, acc_id),
                        )
                        cur.execute("INSERT INTO dossiers (lead_id, deal_value) VALUES (?, ?)", (lid, 499.0))
                    elif st == "meeting_booked":
                        cur.execute("INSERT INTO dossiers (lead_id, deal_value) VALUES (?, ?)", (lid, 199.0))
                if idx == 8:  # auto ticket ack should be filtered out of human replies
                    cur.execute(
                        "INSERT INTO processed_inbox_messages (message_id, account_id, sender_email, detected_intent) "
                        "VALUES ('auto-msg-1', ?, ?, 'AUTO_TICKET_ACK')",
                        (acc_id, em),
                    )
            conn.commit()
            conn.close()
            account_pool.invalidate_cache()

            res = client.get("/api/campaigns/analytics")
            self.assertEqual(res.status_code, 200)
            payload = res.json()
            self.assertTrue(payload["success"])
            c1_data = next(c for c in payload["campaigns"] if c["id"] == c1)
            c2_data = next(c for c in payload["campaigns"] if c["id"] == c2)
            self.assertEqual(c2_data["funnel"]["total_leads"], 0)

            # 9 contacted leads (2 ready excluded)
            self.assertEqual(c1_data["funnel"]["contacted"], 9)
            self.assertEqual(c1_data["funnel"]["ready_queue"], 2)
            # 3 human replies (idx 7 replied, idx 9 meeting_booked, idx 10 won; idx 8 AUTO_TICKET_ACK excluded!)
            self.assertEqual(c1_data["funnel"]["replied"], 3)
            self.assertEqual(c1_data["funnel"]["auto_acks_filtered"], 1)
            self.assertEqual(c1_data["funnel"]["positive_interested"], 2)
            self.assertEqual(c1_data["funnel"]["conversions"], 2)
            self.assertEqual(c1_data["funnel"]["won_deals"], 1)
            self.assertEqual(c1_data["revenue_usd"], 698.0)

            # Emails: 9 touch1 (8 sent + 1 bounced) + 1 touch2 (sent) = 9 sent, 1 bounced, 10 attempted -> 90.0% delivery
            self.assertEqual(c1_data["emails"]["sent"], 9)
            self.assertEqual(c1_data["emails"]["bounced"], 1)
            self.assertEqual(c1_data["rates"]["delivery_rate_pct"], 90.0)
            self.assertEqual(c1_data["rates"]["reply_rate_pct"], 33.33)
            self.assertEqual(c1_data["rates"]["conversion_rate_pct"], 22.22)
            self.assertEqual(c1_data["rates"]["bounce_rate_pct"], 11.11)

            detail = client.get(f"/api/campaigns/{c1}/analytics")
            self.assertEqual(detail.status_code, 200)
            self.assertTrue(len(detail.json()["top_subjects"]) >= 1)

    def test_auto_gif_and_image_sending_inline_and_attachment_and_touch1_guard(self):
        with isolated_temp_db():
            client = TestClient(app)
            cid = client.post(
                "/api/campaigns",
                json={
                    "name": "Visual Demo Outreach",
                    "audience_type": "saas_founders",
                    "offer_description": "Interactive product walkthrough",
                    "icp_description": "B2B Founders",
                },
            ).json()["campaign_id"]

            # 1. Fake/corrupt GIF bytes must be rejected with HTTP 400
            bad_up = client.post(
                f"/api/campaigns/{cid}/media",
                files={"file": ("evil.gif", b"not-a-real-gif-payload", "image/gif")},
            )
            self.assertEqual(bad_up.status_code, 400)

            # 2. Valid GIF upload succeeds & enables media cleanly on Touch 2 & 3 by default
            ok_up = client.post(
                f"/api/campaigns/{cid}/media",
                files={"file": ("product-walkthrough.gif", TINY_GIF89A, "image/gif")},
                data={"enable_media": "true"},
            )
            self.assertEqual(ok_up.status_code, 200)
            up_json = ok_up.json()
            self.assertEqual(up_json["file"]["filename"], "product-walkthrough.gif")
            self.assertTrue(up_json["rules"]["media_enabled"])
            self.assertEqual(up_json["rules"]["media_steps"], [2, 3])

            # 3. Also attach built-in demo photo
            bi_res = client.post(
                f"/api/campaigns/{cid}/media/builtin",
                json={"asset_name": "sample_burst_pipe.jpg", "enable_media": True},
            )
            self.assertEqual(bi_res.status_code, 200)

            # 4. Serve uploaded GIF over HTTP & test /campaigns UI + /static GIF demo
            file_get = client.get(f"/api/campaigns/{cid}/media/file/product-walkthrough.gif")
            self.assertEqual(file_get.status_code, 200)
            self.assertEqual(file_get.content, TINY_GIF89A)
            ui_page = client.get("/campaigns")
            self.assertEqual(ui_page.status_code, 200)
            self.assertIn("Campaigns, Rules &amp; Analytics", ui_page.text)
            static_gif = client.get("/static/screenshots/outboundos-demo.gif")
            self.assertEqual(static_gif.status_code, 200)

            # 5. Touch 1 default safeguard: resolve_media_for_step(step=1) returns disabled unless opted-in
            rules_now = up_json["rules"]
            m_step1 = resolve_media_for_step(cid, rules_now, step=1)
            self.assertFalse(m_step1["enabled"])
            self.assertEqual(m_step1["attachments"], [])

            m_step2 = resolve_media_for_step(cid, rules_now, step=2)
            self.assertTrue(m_step2["enabled"])
            self.assertGreaterEqual(len(m_step2["attachments"]), 1)

            # 6. Verify SafeMailer builds authentic multipart/related inline GIF + multipart/mixed attachment + plain Touch 1
            conn = get_connection()
            for idx_acc in range(1, 4):
                conn.execute(
                    "INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, created_at) "
                    "VALUES (?, 'Ansh', ?, 'pw', 30, 0, 'active', '2025-01-01 00:00:00')",
                    (f"media{idx_acc}@senderdemo.com", f"media{idx_acc}@senderdemo.com"),
                )
            conn.commit()
            conn.close()
            account_pool.invalidate_cache()

            captured_raw_msgs = []

            class _CaptureSMTP:
                def __init__(self, *args, **kwargs):
                    pass
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False
                def ehlo(self):
                    pass
                def starttls(self, *args, **kwargs):
                    pass
                def login(self, *args):
                    pass
                def send_message(self, msg, *args, **kwargs):
                    captured_raw_msgs.append(msg.as_string())
                def sendmail(self, from_addr, to_addrs, msg_str):
                    captured_raw_msgs.append(msg_str)
                def quit(self):
                    pass

            att_inline = [
                {**a, "allow_on_cold": True, "media_mode": "inline", "caption": "Walkthrough GIF"}
                for a in m_step2["attachments"]
            ]
            att_mixed = [
                {**a, "allow_on_cold": True, "media_mode": "attachment"}
                for a in m_step2["attachments"]
            ]

            with patch("core.lead_replenisher.verify_email_before_send", return_value={"valid": True, "state": "valid", "status": "verified", "reason": "mx_ok", "confidence": 95}), \
                 patch("core.safe_mailer.verify_mx_detailed", return_value={"valid": True, "mx_records": ["mx.gmail.com"]}), \
                 patch("smtplib.SMTP", _CaptureSMTP):
                res_inline = asyncio.run(
                    safe_mailer.send_plain_email(
                        to_email="founder@acmesaas.io",
                        subject="Re: quick walkthrough",
                        body="Hi Alex,\n\nAttached our live 15-second walkthrough below.\n\nWorth a look?\n\n- Ansh",
                        attachments=att_inline,
                    )
                )
                res_mixed = asyncio.run(
                    safe_mailer.send_plain_email(
                        to_email="founder3@acmesaas.io",
                        subject="Re: screenshot sample",
                        body="Hi Priya,\n\nAttached the walkthrough GIF and image.\n\n- Ansh",
                        attachments=att_mixed,
                    )
                )
                res_plain = asyncio.run(
                    safe_mailer.send_plain_email(
                        to_email="founder2@acmesaas.io",
                        subject="quick q austin",
                        body="Hi Jordan,\n\nQuick note here.\n\n- Ansh",
                        attachments=m_step2["attachments"],  # missing allow_on_cold -> must be stripped!
                    )
                )
            self.assertTrue(res_inline["success"])
            self.assertTrue(res_mixed["success"])
            self.assertTrue(res_plain["success"])
            self.assertEqual(len(captured_raw_msgs), 3)

            parsed_inline = email.message_from_string(captured_raw_msgs[0], policy=policy.default)
            self.assertEqual(parsed_inline.get_content_type(), "multipart/related")
            parts_info = [(p.get_content_type(), p.get("Content-ID"), p.get_filename()) for p in parsed_inline.walk()]
            mime_types = [pt[0] for pt in parts_info]
            self.assertIn("text/plain", mime_types)
            self.assertIn("text/html", mime_types)
            self.assertIn("image/gif", mime_types)
            html_part = next(p for p in parsed_inline.walk() if p.get_content_type() == "text/html")
            html_str = html_part.get_content()
            self.assertIn("cid:outbound_media_", html_str)
            self.assertNotIn("http://", html_str)
            self.assertNotIn("https://", html_str)

            parsed_mixed = email.message_from_string(captured_raw_msgs[1], policy=policy.default)
            self.assertEqual(parsed_mixed.get_content_type(), "multipart/mixed")
            self.assertTrue(any(p.get_content_type() == "image/gif" for p in parsed_mixed.walk()))

            parsed_plain = email.message_from_string(captured_raw_msgs[2], policy=policy.default)
            self.assertEqual(parsed_plain.get_content_type(), "text/plain")

            # 8. Delete media file cleans up vault & strategy_json
            del_res = client.delete(f"/api/campaigns/{cid}/media/product-walkthrough.gif")
            self.assertEqual(del_res.status_code, 200)
            self.assertTrue(del_res.json()["deleted"])

    def test_dns_auth_audit_mx_spf_dkim_dmarc_and_fixes(self):
        with isolated_temp_db():
            client = TestClient(app)

            class _FakeRdata:
                def __init__(self, txt="", ex="", pref=10, tgt=""):
                    self._txt = txt
                    self.exchange = ex
                    self.preference = pref
                    self.target = tgt
                def __str__(self):
                    return self._txt or self.exchange or self.target

            def _mock_resolve(qname, rdtype="TXT", lifetime=3.0):
                q = str(qname).lower()
                if q == "readyco.io" and rdtype == "MX":
                    return [_FakeRdata(ex="aspmx.l.google.com.")]
                if q == "readyco.io" and rdtype == "TXT":
                    return [_FakeRdata(txt='"v=spf1 include:_spf.google.com ~all"')]
                if q == "google._domainkey.readyco.io" and rdtype == "TXT":
                    return [_FakeRdata(txt='"v=DKIM1; k=rsa; p=MIIBIjANBgkq"')]
                if q == "_dmarc.readyco.io" and rdtype == "TXT":
                    return [_FakeRdata(txt='"v=DMARC1; p=quarantine; rua=mailto:dmarc@readyco.io"')]
                if q == "partialco.io" and rdtype == "MX":
                    return [_FakeRdata(ex="partialco-io.mail.protection.outlook.com.")]
                if q == "partialco.io" and rdtype == "TXT":
                    return [_FakeRdata(txt='"v=spf1 include:spf.protection.outlook.com ~all"')]
                raise Exception("NXDOMAIN")

            with patch("dns.resolver.resolve", side_effect=_mock_resolve):
                r_ok = client.get("/api/domains/dns-audit?domain=readyco.io").json()
                self.assertEqual(r_ok["domains_checked"], 1)
                self.assertTrue(r_ok["all_ready"])
                item_ok = r_ok["results"][0]
                self.assertTrue(item_ok["mx"])
                self.assertTrue(item_ok["spf"])
                self.assertTrue(item_ok["dkim"])
                self.assertTrue(item_ok["dmarc"])
                self.assertEqual(item_ok["score"], 100)
                self.assertEqual(item_ok["fixes"], [])

                r_bad = client.get("/api/domains/dns-audit?domain=partialco.io").json()
                self.assertFalse(r_bad["all_ready"])
                item_bad = r_bad["results"][0]
                self.assertTrue(item_bad["mx"])
                self.assertTrue(item_bad["spf"])
                self.assertFalse(item_bad["dkim"])
                self.assertFalse(item_bad["dmarc"])
                self.assertEqual(item_bad["score"], 50)
                fix_types = " ".join(f["record_type"] for f in item_bad["fixes"])
                self.assertIn("DKIM", fix_types)
                self.assertIn("DMARC", fix_types)

    def test_bulk_email_permutator_and_4_stakeholder_discovery(self):
        with isolated_temp_db():
            client = TestClient(app)
            cid = client.post(
                "/api/campaigns",
                json={
                    "name": "Enterprise Shopify ABM",
                    "audience_type": "enterprise_abm",
                    "offer_description": "Automated Checkout Ops Automation",
                    "icp_description": "VP Growth & RevOps at Enterprise SaaS",
                    "proof_of_work": "Built live intake routing demo tested across multi-team workflows",
                },
            ).json()["campaign_id"]

            from core.apollo_engine import apollo_engine

            async def _mock_enrich(dom, full_name="", company_name=""):
                low = full_name.lower()
                if "jane doe" in low:
                    return {"email": f"jane.doe@{dom}", "decision_maker": full_name, "method": "smtp_nominative_verified"}
                return {"email": "", "decision_maker": full_name, "method": "no_verified_email"}

            async def _mock_find_dm(first, last, dom, full_name=""):
                if first.lower() == "alex":
                    return {"email": None, "method": "catch_all_domain"}
                return {"email": None, "method": "no_pattern_matched"}

            with patch("core.hunter_engine.inspect_domain_dns", return_value={"mx_valid": True, "mx_host": "mx.acme.com", "provider": "Google Workspace"}), \
                 patch.object(apollo_engine, "enrich_person_email", side_effect=_mock_enrich), \
                 patch("core.nominative_enricher.find_decision_maker_email", side_effect=_mock_find_dm):
                perm_res = client.post(
                    "/api/hunter/permute-verify",
                    json={
                        "domain": "bigcorp.com",
                        "raw_names": "Jane Doe, VP Growth\nAlex Kim, Head of RevOps",
                    },
                )
            self.assertEqual(perm_res.status_code, 200)
            p_json = perm_res.json()
            self.assertEqual(p_json["verified_count"], 1)
            self.assertEqual(p_json["results"][0]["email"], "jane.doe@bigcorp.com")
            self.assertIn("jdoe@bigcorp.com", p_json["results"][0]["candidates"])
            self.assertEqual(p_json["results"][1]["verification_status"], "risky_catch_all")
            self.assertEqual(p_json["results"][1]["email"], "")

            fake_dom_res = {
                "domain": "bigcorp.com",
                "mx_valid": True,
                "provider": "Google Workspace",
                "owner_detected": "Jane Doe",
                "emails": [
                    {"email": "jane.doe@bigcorp.com", "type": "personal", "source": "website", "confidence": 95, "status": "verified"},
                    {"email": "alex.kim@bigcorp.com", "type": "personal", "source": "website", "confidence": 92, "status": "verified"},
                    {"email": "maya.patel@bigcorp.com", "type": "personal", "source": "pattern", "confidence": 85, "status": "likely_valid"},
                    {"email": "chris.lee@bigcorp.com", "type": "personal", "source": "pattern", "confidence": 84, "status": "likely_valid"},
                ],
            }
            with patch("core.hunter_engine.search_domain", return_value=fake_dom_res):
                st_res = client.post(
                    "/api/hunter/stakeholders",
                    json={
                        "domain": "bigcorp.com",
                        "company_name": "BigCorp",
                        "limit": 4,
                        "save_to_campaign_id": cid,
                        "thread_mode": "separate",
                    },
                )
            self.assertEqual(st_res.status_code, 200)
            st_data = st_res.json()
            self.assertEqual(st_data["total_found"], 4)
            self.assertEqual(len(st_data["cc_candidates"]), 3)
            self.assertEqual(len(st_data["saved_lead_ids"]), 4)

    def test_enterprise_multi_thread_cc_chain_proof_of_work_and_sibling_stop(self):
        with isolated_temp_db():
            client = TestClient(app)
            cid = client.post(
                "/api/campaigns",
                json={
                    "name": "Enterprise CC Test",
                    "audience_type": "enterprise_abm",
                    "offer_description": "Automated RevOps Intake",
                    "icp_description": "VP RevOps at SaaS",
                    "account_tag": "enterprise",
                    "proof_of_work": "Shipped a 48-hour dispatch integration handling live inbound routing",
                    "multi_thread_enabled": True,
                    "multi_thread_mode": "cc_chain",
                    "multi_thread_max_contacts": 4,
                },
            ).json()["campaign_id"]

            # 1. Verify Proof of Work surfaces cleanly in generated copy
            from core import clean_copywriter
            t1_fb = asyncio.run(
                clean_copywriter.generate_dynamic_touch1(
                    company_name="Shopify Labs",
                    city="Ottawa, ON",
                    decision_maker="Jane Doe",
                    offer="Automated RevOps Intake",
                    icp="VP RevOps at SaaS",
                    strategy_json={"proof_of_work": "Shipped a 48-hour dispatch integration"},
                    skip_llm=True,
                )
            )
            self.assertIn("Shipped a 48-hour dispatch integration", t1_fb["body"])

            # 2. Verify SafeMailer sends To + verified CCs (max 3 CCs = 4 total people) while dropping suppressed CC
            from database import add_to_suppression_list
            add_to_suppression_list("optedout@bigcorp.com", reason="unsubscribe")

            conn = get_connection()
            conn.execute(
                "INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, created_at) "
                "VALUES ('rep@entmail.io', 'Ansh', 'rep@entmail.io', 'pw', 30, 0, 'active', '2025-01-01 00:00:00')"
            )
            conn.commit()
            conn.close()
            account_pool.invalidate_cache()

            captured_msgs = []

            class _CaptureCCSMTP:
                def __init__(self, *args, **kwargs):
                    pass
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False
                def ehlo(self):
                    pass
                def starttls(self, *args, **kwargs):
                    pass
                def login(self, *args):
                    pass
                def send_message(self, msg, *args, **kwargs):
                    captured_msgs.append(msg)
                def quit(self):
                    pass

            with patch("core.lead_replenisher.verify_email_before_send", return_value={"valid": True, "state": "valid", "status": "verified", "reason": "mx_ok", "confidence": 95}), \
                 patch("smtplib.SMTP", _CaptureCCSMTP):
                cc_send = asyncio.run(
                    safe_mailer.send_plain_email(
                        to_email="jane.doe@bigcorp.com",
                        subject="shopify revops workflow",
                        body="Hi Jane,\n\nSharing our proof of work note.\n\n- Ansh",
                        cc_emails=["alex.kim@bigcorp.com", "optedout@bigcorp.com", "maya.patel@bigcorp.com", "chris.lee@bigcorp.com"],
                    )
                )
            self.assertTrue(cc_send["success"])
            cc_header = captured_msgs[0]["Cc"] or ""
            self.assertIn("alex.kim@bigcorp.com", cc_header)
            self.assertIn("maya.patel@bigcorp.com", cc_header)
            self.assertIn("chris.lee@bigcorp.com", cc_header)
            self.assertNotIn("optedout@bigcorp.com", cc_header)

            # 3. Verify sibling stop-on-reply stops other contacts in the same company group once one replies
            conn = get_connection()
            cur = conn.cursor()
            tkey = f"cid:{cid}:domain:bigcorp.com"
            cur.execute(
                "INSERT INTO leads (campaign_id, company_name, email, status, thread_group_key) VALUES (?, 'BigCorp', 'jane.doe@bigcorp.com', 'replied', ?)",
                (cid, tkey),
            )
            jane_id = cur.lastrowid
            cur.execute(
                "INSERT INTO leads (campaign_id, company_name, email, status, thread_group_key) VALUES (?, 'BigCorp', 'alex.kim@bigcorp.com', 'contacted', ?)",
                (cid, tkey),
            )
            alex_id = cur.lastrowid
            conn.commit()
            self.assertTrue(sequence_manager._has_replied_company_sibling(cur, cid, tkey, alex_id))
            self.assertFalse(sequence_manager._has_replied_company_sibling(cur, cid, tkey, jane_id))
            conn.close()

    def test_100k_day_3334_inbox_scale_sharding_and_worker_email_leases(self):
        with isolated_temp_db():
            import time as _t
            from database import bulk_upsert_email_accounts

            # Provision 3,334 aged custom-domain accounts (3,334 * 30 = 100,020 emails/day capacity)
            accs = [
                {
                    "email": f"u{i}@domain{i // 3}.io",
                    "smtp_user": f"u{i}@domain{i // 3}.io",
                    "smtp_password": "pw",
                    "daily_limit": 30,
                    "is_warmup": 0,
                    "account_tag": "enterprise" if i < 2000 else "saas",
                }
                for i in range(3334)
            ]
            t0 = _t.perf_counter()
            bulk_upsert_email_accounts(accs)
            t_ins = _t.perf_counter() - t0
            self.assertLess(t_ins, 3.0)

            conn = get_connection()
            conn.execute("UPDATE email_accounts SET created_at = '2025-01-01 00:00:00'")
            conn.commit()
            conn.close()
            account_pool.invalidate_cache()

            t1 = _t.perf_counter()
            summary = account_pool.get_pool_summary(use_cache=False)
            t_sum = _t.perf_counter() - t1
            self.assertEqual(summary["total_accounts"], 3334)
            self.assertGreaterEqual(summary["total_capacity_today"], 100020)
            self.assertLess(t_sum, 3.0)

            t2 = _t.perf_counter()
            picked = account_pool.get_next_available_account()
            t_pick = _t.perf_counter() - t2
            self.assertIsNotNone(picked)
            self.assertLess(t_pick, 1.0)

            # Verify WORKER_SHARD_TOTAL partitions cleanly with disjoint sets summing to 3,334
            prev_tot, prev_idx = settings.WORKER_SHARD_TOTAL, settings.WORKER_SHARD_INDEX
            try:
                settings.WORKER_SHARD_TOTAL = 4
                shard_counts = []
                for idx_s in range(4):
                    settings.WORKER_SHARD_INDEX = idx_s
                    account_pool.invalidate_cache()
                    s_sh = account_pool.get_pool_summary(use_cache=False)
                    shard_counts.append(s_sh["total_accounts"])
                self.assertEqual(sum(shard_counts), 3334)
            finally:
                settings.WORKER_SHARD_TOTAL = prev_tot
                settings.WORKER_SHARD_INDEX = prev_idx
                account_pool.invalidate_cache()

            # Verify horizontal remote email worker lease + report lifecycle
            client = TestClient(app)
            cid = client.post(
                "/api/campaigns",
                json={
                    "name": "100k Remote Worker Campaign",
                    "audience_type": "saas_founders",
                    "offer_description": "Automated Revenue Engine",
                    "icp_description": "SaaS Founders",
                },
            ).json()["campaign_id"]
            conn = get_connection()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO leads (campaign_id, company_name, email, status, lead_score) VALUES (?, 'RemoteCo', 'cto@remoteco.io', 'ready_for_outreach', 95)",
                (cid,),
            )
            lid = cur.lastrowid
            cur.execute(
                "INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status) VALUES (?, 'email', 'quick q', 'Hi there...', 1, 'drafted')",
                (lid,),
            )
            oid = cur.lastrowid
            conn.commit()
            conn.close()

            lease_res = client.post("/api/workers/lease-email-jobs", json={"worker_id": "vps-east-1", "limit": 10})
            self.assertEqual(lease_res.status_code, 200)
            self.assertEqual(lease_res.json()["count"], 1)
            self.assertEqual(lease_res.json()["jobs"][0]["outreach_id"], oid)

            rep_res = client.post(
                "/api/workers/report-email-result",
                json={"outreach_id": oid, "success": True, "account_id": 1, "message_id": "<worker-1@domain0.io>"},
            )
            self.assertEqual(rep_res.status_code, 200)
            conn = get_connection()
            lead_row = conn.execute("SELECT status FROM leads WHERE id = ?", (lid,)).fetchone()
            out_row = conn.execute("SELECT status, message_id FROM outreach WHERE id = ?", (oid,)).fetchone()
            conn.close()
            self.assertEqual(lead_row["status"], "contacted")
            self.assertEqual(out_row["status"], "sent")
            self.assertEqual(out_row["message_id"], "<worker-1@domain0.io>")

    def test_autonomous_warm_closer_nudges_stalled_replied_leads_and_respects_cap(self):
        with isolated_temp_db():
            client = TestClient(app)
            cid = client.post(
                "/api/campaigns",
                json={
                    "name": "Warm Closer Campaign",
                    "audience_type": "saas_founders",
                    "offer_description": "Automated SaaS Demo",
                    "icp_description": "Founders",
                },
            ).json()["campaign_id"]

            conn = get_connection()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, created_at) "
                "VALUES ('closer@warmdom.io', 'Ansh', 'closer@warmdom.io', 'pw', 30, 0, 'active', '2025-01-01 00:00:00')"
            )
            acc_id = cur.lastrowid
            # Stalled warm lead (replied + agent replied 60h ago -> due for Nudge #1!)
            cur.execute(
                "INSERT INTO leads (campaign_id, company_name, email, status, assigned_account_id, human_handoff) "
                "VALUES (?, 'WarmSaaS', 'founder@warmsaas.io', 'replied', ?, 0)",
                (cid, acc_id),
            )
            lid_warm = cur.lastrowid
            cur.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) "
                "VALUES (?, ?, 'email', 'Re: demo link', 'Here is the link', 99, 'sent', datetime('now', '-60 hours'))",
                (lid_warm, acc_id),
            )
            # Handoff-locked lead (human_handoff=1 -> must NEVER be nudged!)
            cur.execute(
                "INSERT INTO leads (campaign_id, company_name, email, status, assigned_account_id, human_handoff) "
                "VALUES (?, 'HandoffCo', 'ceo@handoff.io', 'hot_deal_in_progress', ?, 1)",
                (cid, acc_id),
            )
            lid_hh = cur.lastrowid
            cur.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) "
                "VALUES (?, ?, 'email', 'Re: invoice', 'Waiting on you', 99, 'sent', datetime('now', '-60 hours'))",
                (lid_hh, acc_id),
            )
            conn.commit()
            conn.close()
            account_pool.invalidate_cache()

            sent_nudges = []

            async def _fake_send(**kwargs):
                sent_nudges.append(kwargs)
                return {"success": True, "account_id": acc_id, "message_id": f"<nudge-{len(sent_nudges)}@warmdom.io>"}

            from core.reply_agent import reply_agent
            with patch("core.safe_mailer.safe_mailer.send_plain_email", side_effect=_fake_send):
                r1 = asyncio.run(reply_agent.follow_up_stalled_warm_prospects(max_per_sweep=10))
                self.assertEqual(r1["nudged"], 1)
                self.assertEqual(len(sent_nudges), 1)
                self.assertEqual(sent_nudges[0]["to_email"], "founder@warmsaas.io")
                # Immediate second sweep must NOT double-nudge within cooldown window
                r2 = asyncio.run(reply_agent.follow_up_stalled_warm_prospects(max_per_sweep=10))
                self.assertEqual(r2["nudged"], 0)

    def test_separate_campaign_launch_hunter_pool_isolation_and_self_serve_saas(self):
        with isolated_temp_db():
            client = TestClient(app)
            hunter_calls = []

            async def _fake_run_pipeline(*args, **kwargs):
                hunter_calls.append({"args": args, "kwargs": kwargs})
                return {"status": "ok"}

            with patch("core.orchestrator.GTMOrchestrator.run_pipeline", side_effect=_fake_run_pipeline):
                resp = client.post(
                    "/api/campaigns",
                    json={
                        "name": "DevTools Self-Serve",
                        "audience_type": "self_serve_saas",
                        "campaign_mode": "self_serve_saas",
                        "offer_description": "Zero-script funnel & DMARC alert monitors",
                        "icp_description": "SaaS Founders & DevTools Teams",
                        "target_location": "United States",
                        "account_tag": "saas",
                        "strict_inbox_isolation": True,
                        "followups_per_lead": 2,
                        "conversion_goal": "free_trial",
                        "trial_url": "https://flowsentinel.io/signup",
                        "launch_hunter": True,
                    },
                )
            self.assertEqual(resp.status_code, 200)
            cid = resp.json()["campaign_id"]
            self.assertEqual(len(hunter_calls), 1)
            self.assertEqual(hunter_calls[0]["kwargs"].get("existing_campaign_id"), cid)

            # Verify bidirectional pool isolation: general campaign never steals 'saas' inboxes,
            # and strict 'saas' never spills into 'general' inboxes
            conn = get_connection()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, account_tag, created_at) "
                "VALUES ('gen@agency.io', 'Ansh', 'gen@agency.io', 'pw', 30, 0, 'active', 'general', '2025-01-01 00:00:00')"
            )
            gen_id = cur.lastrowid
            cur.execute(
                "INSERT INTO email_accounts (email, display_name, smtp_user, smtp_password, daily_limit, is_warmup_enabled, status, account_tag, created_at) "
                "VALUES ('saas1@devmail.io', 'Ansh', 'saas1@devmail.io', 'pw', 30, 0, 'active', 'saas', '2025-01-01 00:00:00')"
            )
            saas_id = cur.lastrowid
            cur.execute(
                "INSERT INTO leads (campaign_id, company_name, email, website, decision_maker, location, status) "
                "VALUES (?, 'Acme SaaS', 'founder@acmesaas.io', 'https://acmesaas.io', 'Maya Lin', 'Austin, TX', 'discovered')",
                (cid,),
            )
            lid = cur.lastrowid
            conn.commit()
            conn.close()
            account_pool.invalidate_cache()

            # Untagged general pool must pick gen_id, never saas_id
            picked_gen = account_pool.get_next_available_account(account_tag=None, allow_shared_fallback=True)
            self.assertEqual(picked_gen["id"], gen_id)
            # Strict saas pool picks saas_id; when saas_id excluded, must NOT fall back to gen_id
            picked_saas = account_pool.get_next_available_account(account_tag="saas", allow_shared_fallback=False)
            self.assertEqual(picked_saas["id"], saas_id)
            picked_saas_excl = account_pool.get_next_available_account(
                exclude_account_ids={saas_id},
                account_tag="saas",
                allow_shared_fallback=False,
            )
            self.assertIsNone(picked_saas_excl)
            self.assertFalse(
                safe_mailer.can_send_today(account_id=gen_id, account_tag="saas", allow_shared_fallback=False)
            )

            # Sequence endpoint honors followups_per_lead=2 => 3 touches (1 initial + 2 follow-ups)
            seq_resp = client.get(f"/api/lead/{lid}/sequence")
            self.assertEqual(seq_resp.status_code, 200)
            self.assertEqual(len(seq_resp.json()["steps"]), 3)

            # self_serve_saas copywriter avoids restoration leak and feeds trial_active into RevOps
            from core.clean_copywriter import generate_safe_sequence
            seq_gen = asyncio.run(
                generate_safe_sequence(
                    company_name="Acme SaaS",
                    website="https://acmesaas.io",
                    offer="Zero-script funnel & DMARC alert monitors",
                    detected_pain="Stripe checkout link on pricing page",
                    decision_maker="Maya Lin",
                    icp="SaaS Founders",
                    location="Austin, TX",
                    campaign_id=cid,
                )
            )
            self.assertNotIn("water damage", seq_gen["step_1"].lower())
            self.assertNotIn("restoration", seq_gen["step_1"].lower())

            conn = get_connection()
            cur = conn.cursor()
            cur.execute("UPDATE leads SET status = 'trial_active' WHERE id = ?", (lid,))
            cur.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, angle_tag, sent_at) "
                "VALUES (?, ?, 'email', 'acme saas check', 'body', 1, 'sent', 'saas_hook_q1', CURRENT_TIMESTAMP)",
                (lid, saas_id),
            )
            for idx_r in range(1, 10):
                cur.execute(
                    "INSERT INTO leads (campaign_id, company_name, email, status) VALUES (?, ?, ?, ?)",
                    (cid, f"TrialCo {idx_r}", f"u{idx_r}@trialco{idx_r}.io", "trial_active" if idx_r == 1 else "contacted"),
                )
                l_tmp = cur.lastrowid
                cur.execute(
                    "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, angle_tag, sent_at) "
                    "VALUES (?, ?, 'email', 'check', 'body', 1, 'sent', 'saas_hook_q1', CURRENT_TIMESTAMP)",
                    (l_tmp, saas_id),
                )
            conn.commit()
            conn.close()
            from core.revops_intel import revops_intel
            win_angle = revops_intel.get_winning_angle(campaign_id=cid)
            self.assertEqual(win_angle, "saas_hook_q1")
            self.assertIsNone(revops_intel.get_winning_angle(campaign_id=cid + 999))

    def test_blood_browser_ddg_harvest_worker_lease_recovery_safemailer_and_pacific_checkpoint(self):
        with isolated_temp_db():
            # 1. BloodBrowserEngine.harvest_unlimited_leads calls sync ddg_search_clean safely via thread
            from core.blood_browser import BloodBrowserEngine
            bb = BloodBrowserEngine()
            fake_results = [{"href": "https://cleanb2b.io", "title": "Clean B2B Corp", "body": "B2B SaaS workflows"}]
            fake_scraped = {
                "ok": True,
                "url": "https://cleanb2b.io",
                "title": "Clean B2B Corp",
                "emails": ["founder@cleanb2b.io"],
                "phones": [],
                "social_links": {},
                "snippet": "Workflow automation",
                "tech_hints": ["next.js"],
            }
            fake_record = {
                "ok": True,
                "url": "https://cleanb2b.io",
                "status": 200,
                "title": "Clean B2B Corp",
                "data": {
                    "markdown": "Clean B2B Corp — Reach founder@cleanb2b.io",
                    "text": "Clean B2B Corp founder@cleanb2b.io",
                    "data": {
                        "mailto": ["founder@cleanb2b.io"],
                        "tel": [],
                        "socials": {},
                        "json_ld": [],
                        "meta": {"description": "B2B workflow automation"},
                        "contact_links": [],
                        "external_links": [],
                        "headings": ["Clean B2B Corp"],
                    },
                },
            }
            with patch("scrapers.crawl_engine.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
                 patch("core.blood_browser.find_blood_browser_binary", return_value=Path("blood-browser.exe")), \
                 patch("scrapers.lead_discovery.search_osm_leads", return_value=[]), \
                 patch("scrapers.lead_discovery.ddg_search_clean", return_value=fake_results), \
                 patch.object(bb, "batch_render_with_intel", return_value=[fake_record]), \
                 patch("core.human_lead_finder.verify_domain_mx", return_value={"valid": True, "primary_mx": "mx.cleanb2b.io", "mx_hosts": ["mx.cleanb2b.io"]}):
                harvested = asyncio.run(
                    bb.harvest_unlimited_leads("saas automation", "Austin TX", target_count=5, deep_contact_hop=False, extra_seed_urls=["https://cleanb2b.io"])
                )
            self.assertTrue(harvested["success"])
            self.assertEqual(len(harvested["leads"]), 1)
            self.assertEqual(harvested["leads"][0]["email"], "founder@cleanb2b.io")

            # 2. WorkerClusterManager atomic leasing & stale lease recovery
            from core.worker_cluster import worker_cluster
            conn = get_connection()
            cur = conn.cursor()
            cur.execute("INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('WC', 'Offer', 'ICP', 'active')")
            w_cid = cur.lastrowid
            cur.execute(
                "INSERT INTO leads (campaign_id, company_name, email, status, lead_score) VALUES (?, 'LeadCo', 'hi@leadco.io', 'ready_for_outreach', 90)",
                (w_cid,),
            )
            w_lid = cur.lastrowid
            cur.execute(
                "INSERT INTO outreach (lead_id, channel, subject, body, sequence_step, status) VALUES (?, 'email', 'hello', 'body', 1, 'drafted')",
                (w_lid,),
            )
            w_oid = cur.lastrowid
            conn.commit()
            conn.close()

            lease_a = worker_cluster.lease_email_jobs("worker-A", limit=10, campaign_id=w_cid)
            lease_b = worker_cluster.lease_email_jobs("worker-B", limit=10, campaign_id=w_cid)
            self.assertEqual(len(lease_a), 1)
            self.assertEqual(len(lease_b), 0)

            # Simulate abandoned lease >15 mins ago -> reclaimed cleanly on next lease call
            conn = get_connection()
            conn.execute("UPDATE outreach SET action_taken = 'leased:worker-A@100' WHERE id = ?", (w_oid,))
            conn.commit()
            conn.close()
            lease_reclaimed = worker_cluster.lease_email_jobs("worker-C", limit=10, campaign_id=w_cid)
            self.assertEqual(len(lease_reclaimed), 1)
            self.assertEqual(lease_reclaimed[0]["outreach_id"], w_oid)

            # 3. SafeMailer pre-send safety guard fails closed on SQL error (does not bypass handoff!)
            with patch("core.safe_mailer.get_connection", side_effect=RuntimeError("db_locked")):
                res_fc = asyncio.run(safe_mailer.send_plain_email("lead@leadco.io", "hi", "body", is_reply=False))
            self.assertFalse(res_fc.get("success"))
            self.assertTrue(res_fc.get("held"))

            # 4. AutoScheduler Pacific TZ checkpoint cutoff (2027-02-24 -> False, 2027-02-25 -> True)
            from core.auto_scheduler import auto_scheduler
            self.assertFalse(auto_scheduler.get_client_checkpoint_state(today_override="2027-02-24")["due_now"])
            self.assertTrue(auto_scheduler.get_client_checkpoint_state(today_override="2027-02-25")["due_now"])

    def test_new_year_2027_owner_only_timezone_image_long_copy_and_reply_notify(self):
        with isolated_temp_db():
            from datetime import datetime
            from zoneinfo import ZoneInfo
            import json as _json
            from core.lead_replenisher import is_personal_owner_email, qualify_buyer_lead
            from core.timezone_helper import evaluate_prospect_send_timing
            from core.clean_copywriter import generate_dynamic_touch1
            from core.campaign_media import save_campaign_media_file, resolve_media_for_step, merge_campaign_rules
            from core.sales_qa_gate import sales_qa_gate
            from core.safe_mailer import safe_mailer
            from core.reply_agent import reply_agent

            # 1. Strict personal owner email gate rejects business/role emails & accepts real owners
            self.assertTrue(is_personal_owner_email("john@summitdental.com", decision_maker="John Miller"))
            self.assertTrue(is_personal_owner_email("sarah.chen@brightagency.co", decision_maker="Sarah Chen"))
            self.assertTrue(is_personal_owner_email("john.miller@gmail.com", decision_maker="John Miller"))
            self.assertFalse(is_personal_owner_email("info@summitdental.com", decision_maker="John Miller"))
            self.assertFalse(is_personal_owner_email("contact@brightagency.co", decision_maker="Sarah Chen"))
            self.assertFalse(is_personal_owner_email("sales@acme.com", decision_maker="Owner"))
            self.assertFalse(is_personal_owner_email("abcroofing@gmail.com", decision_maker="Owner"))
            self.assertFalse(is_personal_owner_email("247plumbing@acme.com", decision_maker="John"))

            ok_p, r_p = qualify_buyer_lead(
                company_name="Summit Dental",
                website="https://summitdental.com",
                email="john@summitdental.com",
                decision_maker="John Miller",
                verification={"mx_valid": True, "status": "likely_valid", "confidence": 82, "has_spf": True, "has_dmarc": True},
                is_restoration=False,
                strict_person_only=True,
            )
            self.assertTrue(ok_p, r_p)
            bad_b, r_b = qualify_buyer_lead(
                company_name="Summit Dental",
                website="https://summitdental.com",
                email="info@summitdental.com",
                decision_maker="John Miller",
                verification={"mx_valid": True, "status": "verified", "confidence": 95, "has_spf": True, "has_dmarc": True},
                is_restoration=False,
                strict_person_only=True,
            )
            self.assertFalse(bad_b)
            self.assertEqual(r_b, "non_personal_business_email")

            # 2. New Year timezone gate blocks before midnight Jan 1 local & unlocks after Jan 1 starts
            ny_strat = merge_campaign_rules({}, {
                "campaign_mode": "general_b2b",
                "new_year_2027": True,
                "strict_person_email_only": True,
                "notify_all_replies": True,
                "not_before_local": "2027-01-01T00:00:00",
                "allow_long_copy": True,
                "max_body_words": 220,
                "preserve_subject_case": True,
                "send_windows": [[5.0, 22.0]],
                "followups_per_lead": 4,
                "one_company_per_area": False,
                "media_enabled": True,
                "media_mode": "inline",
                "media_steps": [1],
                "media_files": ["happy_new_year_2027.jpg"],
                "media_caption": "Happy New Year 2027!",
            })
            ny_strat_json = _json.dumps(ny_strat)

            with patch("core.timezone_helper.get_prospect_local_time", return_value=(datetime(2026, 12, 31, 23, 30, tzinfo=ZoneInfo("America/Los_Angeles")), "America/Los_Angeles")):
                pre_ny = evaluate_prospect_send_timing("Los Angeles, CA", strategy_json=ny_strat_json)
                self.assertFalse(pre_ny["allowed"])
                self.assertEqual(pre_ny["tier"], 0)

            with patch("core.timezone_helper.get_prospect_local_time", return_value=(datetime(2027, 1, 1, 9, 30, tzinfo=ZoneInfo("Europe/London")), "Europe/London")):
                post_ny = evaluate_prospect_send_timing("London, UK", strategy_json=ny_strat_json)
                self.assertTrue(post_ny["allowed"])
                self.assertEqual(post_ny["tier"], 2)

            # 3. Warm long-form Happy New Year copy + Touch 1 inline JPEG image + notify on any reply
            t1 = asyncio.run(
                generate_dynamic_touch1(
                    company_name="Summit Dental",
                    city="Austin, TX",
                    decision_maker="John Miller",
                    offer="AI Consulting & Custom Business Automation",
                    icp="Business Owners",
                    strategy_json=ny_strat_json,
                    skip_llm=True,
                )
            )
            self.assertIn("Happy New Year", t1["subject"])
            self.assertIn("John", t1["subject"])
            self.assertIn("Summit Dental", t1["body"])
            self.assertIn("Computer Science", t1["body"])
            self.assertIn("AI consultant", t1["body"])
            self.assertIn("first 5", t1["body"].lower())
            self.assertIn("no cost", t1["body"].lower())
            self.assertGreater(len(t1["body"].split()), 80)

            qa_subj, qa_body, qa_rep = asyncio.run(
                sales_qa_gate.ensure_send_ready(
                    t1["subject"],
                    t1["body"],
                    step=1,
                    company_name="Summit Dental",
                    mode="general_b2b",
                    max_words_override=220,
                    preserve_subject_case=True,
                    max_exclamations=2,
                )
            )
            self.assertTrue(qa_rep["passed"], qa_rep)
            self.assertIn("Happy New Year", qa_subj)

            # Attach real JPEG bytes for Touch 1 inline image verification
            conn = get_connection()
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO campaigns (name, offer_description, icp_description, target_location, status, strategy_json) VALUES (?, ?, ?, ?, 'active', ?)",
                ("NY2027 AI Owners", "AI Consulting", "Business Owners", "Austin, TX", ny_strat_json),
            )
            ny_cid = cur.lastrowid
            cur.execute(
                "INSERT INTO leads (campaign_id, company_name, email, decision_maker, location, status, lead_score) VALUES (?, ?, ?, ?, ?, 'contacted', 95)",
                (ny_cid, "Summit Dental", "john@summitdental.com", "John Miller", "Austin, TX"),
            )
            ny_lid = cur.lastrowid
            cur.execute(
                "INSERT INTO email_accounts (email, display_name, smtp_host, smtp_port, smtp_user, smtp_password, status, daily_limit, is_warmup_enabled, first_send_date, created_at) VALUES ('sender@testny.io', 'Ansh', 'smtp.gmail.com', 587, 'sender@testny.io', 'real_app_pass_ny2027', 'active', 30, 0, '2025-01-01', '2025-01-01 00:00:00')"
            )
            conn.commit()
            conn.close()
            account_pool.invalidate_cache()

            tiny_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
            save_campaign_media_file(ny_cid, "happy_new_year_2027.jpg", tiny_jpg)
            m_t1 = resolve_media_for_step(ny_cid, ny_strat_json, step=1)
            self.assertTrue(m_t1["enabled"])
            att_t1 = [{**a, "allow_on_cold": True, "media_mode": "inline", "caption": "Happy New Year 2027!"} for a in m_t1["attachments"]]

            captured_msgs = []
            class _FakeSMTPNY:
                def __init__(self, *a, **kw): pass
                def ehlo(self): pass
                def starttls(self, *a, **kw): pass
                def login(self, u, p): pass
                def send_message(self, msg, *a, **kw): captured_msgs.append(msg.as_string())
                def sendmail(self, s, r, msg_str): captured_msgs.append(msg_str)
                def quit(self): pass

            with patch("smtplib.SMTP", _FakeSMTPNY), \
                 patch("core.safe_mailer.verify_mx_detailed", return_value={"valid": True, "mx_records": ["mx.summitdental.com"]}), \
                 patch("core.lead_replenisher.verify_email_before_send", return_value={"valid": True, "state": "valid", "status": "verified", "reason": "mx_ok", "confidence": 95}):
                send_res = asyncio.run(safe_mailer.send_plain_email("john@summitdental.com", qa_subj, qa_body, attachments=att_t1))
            self.assertTrue(send_res["success"], send_res)
            self.assertEqual(len(captured_msgs), 1)
            parsed_ny = email.message_from_string(captured_msgs[0], policy=policy.default)
            ny_html = next(p for p in parsed_ny.walk() if p.get_content_type() == "text/html").get_content()
            self.assertIn("cid:outbound_media_", ny_html)
            self.assertIn("Happy New Year 2027", ny_html)
            self.assertIn("image/jpeg", captured_msgs[0])

            # 4. Any casual reply notifies Telegram immediately when notify_all_replies=True
            dispatched_alerts = []
            async def _fake_alert(**kwargs):
                dispatched_alerts.append(kwargs)
                return True

            async def _run_ny_reply():
                with patch("core.reply_agent.llm.generate_json", return_value={
                    "intent": "ACKNOWLEDGEMENT",
                    "requires_human_handoff": False,
                    "chosen_actions": ["NONE"],
                    "recommended_response": "Happy New Year John! Happy to learn about one manual bottleneck anytime.\n\n- Ansh",
                    "send_ok": True,
                }), \
                     patch("core.notifier.notifier.dispatch_hot_lead_alert", side_effect=_fake_alert), \
                     patch("core.reply_agent.settings.AUTO_REPLY_ENABLED", False):
                    await reply_agent.analyze_and_respond(ny_lid, "Thanks, Happy New Year 2027 to you too!")
                if reply_agent._background_tasks:
                    await asyncio.gather(*list(reply_agent._background_tasks), return_exceptions=True)

            asyncio.run(_run_ny_reply())
            self.assertEqual(len(dispatched_alerts), 1)
            self.assertIn("Happy New Year 2027 to you too", dispatched_alerts[0]["prospect_reply"])

    def test_weekend_override_pc_suffix_and_disable_peer_warmup(self):
        """Ensure allow_weekends unlocks Sat/Sun, ', PC' firms pass _is_generic_brand, and disable_peer_warmup skips P2P warmup."""
        with isolated_temp_db():
            from datetime import datetime
            from zoneinfo import ZoneInfo
            from core.lead_replenisher import _is_generic_brand
            from core.timezone_helper import evaluate_prospect_send_timing
            from core.auto_scheduler import AutoScheduler
            from database import set_system_state

            # 1. Legal suffixes ', PC' / ', PA' / ', LP' must not be skipped as 'City, ST'
            self.assertFalse(_is_generic_brand("Borsberry Law Offices, PC"))
            self.assertFalse(_is_generic_brand("Hillin and Company, PC"))
            self.assertFalse(_is_generic_brand("Smith Consulting, PA"))

            # 2. Saturday & Sunday unlocked when allow_weekends=True, blocked by default
            sat_ny = datetime(2027, 1, 2, 11, 30, tzinfo=ZoneInfo("America/New_York"))
            sun_ny = datetime(2027, 1, 3, 14, 15, tzinfo=ZoneInfo("America/New_York"))
            strat_wknd = json.dumps({
                "campaign_mode": "general_b2b",
                "allow_weekends": True,
                "allow_sundays": True,
                "send_windows": [[5.0, 22.0]],
                "not_before_local": "2027-01-01T00:00:00",
            })
            strat_wkday = json.dumps({"campaign_mode": "general_b2b", "allow_weekends": False, "allow_sundays": False})

            with patch("core.timezone_helper.get_prospect_local_time", return_value=(sat_ny, "America/New_York")):
                self.assertTrue(evaluate_prospect_send_timing("New York, NY", strategy_json=strat_wknd)["allowed"])
                self.assertFalse(evaluate_prospect_send_timing("New York, NY", strategy_json=strat_wkday)["allowed"])
            with patch("core.timezone_helper.get_prospect_local_time", return_value=(sun_ny, "America/New_York")):
                self.assertTrue(evaluate_prospect_send_timing("New York, NY", strategy_json=strat_wknd)["allowed"])
                self.assertFalse(evaluate_prospect_send_timing("New York, NY", strategy_json=strat_wkday)["allowed"])

            # 3. disable_peer_warmup=1 suppresses peer warmup checks cleanly
            sched = AutoScheduler()
            self.assertFalse(sched._is_peer_warmup_disabled())
            set_system_state("disable_peer_warmup", "1")
            self.assertTrue(sched._is_peer_warmup_disabled())
            self.assertFalse(asyncio.run(sched._maybe_send_warmup_report()))

    def test_exchange_policy_healthgate_30_cap_and_custom_window_end(self):
        """Ensure Exchange group/tenant rejects don't penalize senders, high-volume single blocks keep 30/d, and custom 22:00 windows aren't clipped to 20:30."""
        with isolated_temp_db():
            from core.account_pool import account_pool
            from core.delivery_recovery import classify_delivery_failure
            from core.timezone_helper import parse_custom_send_windows
            from database import add_email_account, get_connection, save_campaign, save_lead

            grp = classify_delivery_failure(
                "Diagnostic-Code: smtp;550 5.7.133 RESOLVER.RST.SenderNotAuthenticatedForGroup; authentication required; Delivery restriction check failed",
                via_imap=True,
            )
            self.assertEqual(grp["category"], "recipient_hard_bounce")
            self.assertFalse(grp["should_rescue_alt_email"])

            unlic = classify_delivery_failure(
                "Diagnostic-Code: smtp;550 5.4.300 Message expired -> 451 4.4.4 Mail received as unauthenticated, incoming to a recipient domain configured in a hosted tenant which has no mail-enabled subscriptions",
                via_imap=True,
            )
            self.assertEqual(unlic["category"], "recipient_hard_bounce")
            self.assertFalse(unlic["should_rescue_alt_email"])

            self.assertEqual(parse_custom_send_windows(json.dumps({"send_windows": [[5.0, 22.0]]})), [(5.0, 22.0)])

            cid = save_campaign("Test Co", "Offer", "ICP", "Austin, TX")
            lid = save_lead(cid, {"company_name": "Acme", "email": "owner@acme.com", "location": "Austin, TX"})
            aid_hv = add_email_account("hv@gmail.com", "hv@gmail.com", "pw", daily_limit=30, is_warmup=0)
            aid_lv = add_email_account("lv@gmail.com", "lv@gmail.com", "pw", daily_limit=30, is_warmup=0)
            conn = get_connection()
            conn.execute("UPDATE email_accounts SET created_at = datetime('now', '-30 days') WHERE id IN (?, ?)", (aid_hv, aid_lv))
            for _ in range(80):
                conn.execute(
                    "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 'q', 'b', 1, 'sent', datetime('now', '-1 days'))",
                    (lid, aid_hv),
                )
            conn.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, error_message, sent_at) VALUES (?, ?, 'email', 'q', 'b', 1, 'blocked', '550 5.7.1 blocked', datetime('now', '-10 hours'))",
                (lid, aid_hv),
            )
            for _ in range(10):
                conn.execute(
                    "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, sent_at) VALUES (?, ?, 'email', 'q', 'b', 1, 'sent', datetime('now', '-1 days'))",
                    (lid, aid_lv),
                )
            conn.execute(
                "INSERT INTO outreach (lead_id, account_id, channel, subject, body, sequence_step, status, error_message, sent_at) VALUES (?, ?, 'email', 'q', 'b', 1, 'blocked', '550 5.7.1 blocked', datetime('now', '-2 hours'))",
                (lid, aid_lv),
            )
            conn.commit()
            conn.close()

            account_pool.invalidate_cache()
            self.assertEqual(account_pool.calculate_effective_limit(account_pool.get_account_by_id(aid_hv)), 30)
            self.assertEqual(account_pool.calculate_effective_limit(account_pool.get_account_by_id(aid_lv)), 15)

    def test_quiet_mode_global_qlever_and_campaign_completion_notification(self):
        """Ensure quiet_mode silences 12h pings, global B2B invokes QLever, and finished campaigns trigger completion alerts."""
        with isolated_temp_db():
            from datetime import datetime, timedelta
            from zoneinfo import ZoneInfo
            from core.auto_scheduler import AutoScheduler, PACIFIC_TZ
            from core.lead_replenisher import lead_replenisher
            from database import add_email_account, get_connection, get_system_state, save_campaign, save_lead, save_outreach, set_system_state

            # 1. Quiet mode silences periodic 12h Telegram check-ins & disable_peer_warmup removes warmup lines from summaries
            sched = AutoScheduler()
            set_system_state("quiet_mode", "1")
            set_system_state("disable_peer_warmup", "1")
            self.assertTrue(sched._is_quiet_mode())
            self.assertFalse(asyncio.run(sched._maybe_send_periodic_report()))
            from core.notifier import notifier
            digest_msgs = []
            async def _cap_dg(txt, **kw):
                digest_msgs.append(txt)
                return True
            with patch("core.notifier.notifier.send_telegram_alert", side_effect=_cap_dg):
                asyncio.run(notifier.send_daily_digest({"window_hours": 12, "emails_sent_window": 10, "warmups_window": 0, "warmups_today": 0}))
            self.assertEqual(len(digest_msgs), 1)
            self.assertNotIn("Warmup", digest_msgs[0])

            # 2. Campaign past replenish_until_date stops auto-replenishment and fires completion alert once 0 ready & 0 pending followups remain
            yesterday_pt = (datetime.now(PACIFIC_TZ).date() - timedelta(days=1)).isoformat()
            cid = save_campaign(
                offer="Custom AI",
                icp="Independent Owners",
                location="United States, UK, Canada, Australia",
                name="2027 New Year AI Consulting",
                strategy={"allow_global_tlds": True, "replenish_until_date": yesterday_pt, "followups_per_lead": 4},
            )
            acc_id = add_email_account("s1@gmail.com", "s1@gmail.com", "pw", daily_limit=30, is_warmup=0)
            lid = save_lead(cid, {"company_name": "Alpha Law", "email": "john@alphalaw.com", "location": "Austin, TX"})
            oid = save_outreach(lid, "email", "happy new year", "body", step=1, status="sent", account_id=acc_id, sent_at_now=True)
            self.assertGreater(oid, 0)
            conn = get_connection()
            conn.execute("UPDATE leads SET status = 'completed_no_reply' WHERE id = ?", (lid,))
            conn.commit()
            conn.close()

            # Past replenish_until_date -> replenisher must skip seeding new leads
            rep_added = asyncio.run(sched._run_replenish_if_due(datetime.now().isoformat()))
            self.assertEqual(rep_added, 0)

            tg_alerts = []
            email_alerts = []

            async def _fake_tg(txt, dedup_key=None, dedup_hours=4.0):
                tg_alerts.append((dedup_key, txt))
                return True

            async def _fake_em(subj, body):
                email_alerts.append((subj, body))
                return True

            with patch("core.notifier.notifier.send_telegram_alert", side_effect=_fake_tg), \
                 patch("core.notifier.notifier.send_personal_email_alert", side_effect=_fake_em):
                n = asyncio.run(sched._maybe_notify_campaign_milestones())
            self.assertEqual(n, 2)
            self.assertEqual([k for k, _ in tg_alerts], [f"camp_intake_done_{cid}", f"camp_completed_{cid}"])
            self.assertEqual(len(email_alerts), 1)
            conn = get_connection()
            c_stat = conn.execute("SELECT status FROM campaigns WHERE id = ?", (cid,)).fetchone()["status"]
            conn.close()
            self.assertEqual(c_stat, "completed")
            self.assertEqual(get_system_state(f"camp_completed_{cid}", ""), datetime.now(PACIFIC_TZ).date().isoformat())

            # 3. allow_global=True still invokes search_qlever_businesses inside replenish_leads
            cid_gl = save_campaign(
                offer="AI",
                icp="Independent Owners",
                location="United States, UK, Canada, Australia",
                name="Global Owners",
                strategy={"allow_global_tlds": True, "strict_person_email_only": True},
            )
            ql_calls = []

            async def _fake_ql(**kwargs):
                ql_calls.append(kwargs)
                return []

            async def _fake_empty(*args, **kwargs):
                return []

            with patch("scrapers.lead_discovery.search_qlever_businesses", side_effect=_fake_ql), \
                 patch("scrapers.buying_signal_hunter.hunt_buying_signal_leads", side_effect=_fake_empty), \
                 patch("scrapers.intent_hunter.hunt_hiring_intent_leads", side_effect=_fake_empty), \
                 patch("scrapers.social_bio_hunter.hunt_social_bio_leads", side_effect=_fake_empty), \
                 patch("core.blood_browser.find_blood_browser_binary", return_value=None), \
                 patch("scrapers.lead_discovery.search_osm_leads", side_effect=_fake_empty), \
                 patch("core.lead_replenisher._ddg_search", return_value=[]):
                asyncio.run(lead_replenisher.replenish_leads(campaign_id=cid_gl, target_count=5))
            self.assertGreaterEqual(len(ql_calls), 1)
            self.assertTrue(ql_calls[0]["allow_global"])


if __name__ == "__main__":
    unittest.main()
