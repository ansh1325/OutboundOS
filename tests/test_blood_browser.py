import asyncio
import json
import socket
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import app
from config import settings
from core.account_pool import account_pool
from core.blood_browser import (
    BloodBrowserEngine,
    _get_capture_root,
    find_blood_browser_binary,
    get_capture_file,
    normalize_public_url,
)
from database import get_connection, init_db
from scrapers.crawl_engine import crawl_website


def _fake_public_dns(host, *args, **kwargs):
    clean = (host or "").strip().lower()
    if clean in ("127.0.0.1", "localhost", "::1") or clean.startswith("169.254.") or clean.startswith("10."):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (clean if clean != "localhost" else "127.0.0.1", 0))]
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]


@contextmanager
def isolated_bb_db():
    prev_db = settings.DATABASE_PATH
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        settings.DATABASE_PATH = str(Path(tmpdir) / "test_blood_browser.db")
        account_pool.invalidate_cache()
        init_db()
        try:
            yield tmpdir
        finally:
            account_pool.invalidate_cache()
            settings.DATABASE_PATH = prev_db


class TestBloodBrowserIntegration(unittest.TestCase):
    def test_binary_discovery_and_doctor_status(self):
        bin_path = find_blood_browser_binary()
        self.assertIsNotNone(bin_path, "blood-browser binary must be installed under repos/blood-browser/bin")
        self.assertTrue(bin_path.is_file())

        eng = BloodBrowserEngine()
        st = eng.get_status(force_refresh=True)
        self.assertTrue(st["installed"])
        self.assertTrue(st["ready"])
        self.assertIn("blood-browser", (st.get("version") or "").lower())
        self.assertIn("contacts", st.get("presets", []))

    def test_ssrf_and_cli_injection_blocked(self):
        eng = BloodBrowserEngine()
        bad_urls = [
            "",
            "http://127.0.0.1:8000/admin",
            "http://localhost/internal",
            "http://169.254.169.254/latest/meta-data",
            "http://[::1]/",
            "http://10.0.0.5/secret",
            "file:///C:/Windows/win.ini",
            "--allow-private-networks https://example.com",
            "https://example.com\n--proxy=evil",
        ]
        for bad in bad_urls:
            with self.assertRaises(ValueError, msg=f"Expected SSRF/validation block for {bad!r}"):
                normalize_public_url(bad)

        # Ensure batch_command rejects unsafe URLs cleanly without invoking subprocess
        with patch.object(eng, "_run_cli_sync") as mock_cli:
            out = asyncio.run(eng.batch_command("markdown", ["http://127.0.0.1:8000", "http://169.254.169.254/"]))
            mock_cli.assert_not_called()
            self.assertEqual(len(out), 2)
            self.assertFalse(out[0]["ok"])
            self.assertIn("Blocked", out[0]["error"])

    def test_capture_file_traversal_guard(self):
        with isolated_bb_db():
            root = _get_capture_root()
            valid = root / "bb_12345_abcdef.png"
            valid.write_bytes(b"\x89PNG\r\n\x1a\n")

            resolved = get_capture_file("bb_12345_abcdef.png")
            self.assertEqual(resolved, valid.resolve())

            for bad_name in ("../../app.py", "../test.png", "sub/file.png", "evil.exe", "", "..\\secret.png"):
                with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad_name!r}"):
                    get_capture_file(bad_name)

            with self.assertRaises(FileNotFoundError):
                get_capture_file("bb_missing_123456.png")

    def test_live_cli_render_with_inline_html(self):
        """Executes the real blood-browser.exe engine offline via --html to verify JS DOM + JSONL extraction."""
        eng = BloodBrowserEngine()
        html = (
            "<!doctype html><html><head><title>Apex Water Pros | Austin TX</title>"
            "<script type='application/ld+json'>"
            "{\"@context\":\"https://schema.org\",\"@type\":\"LocalBusiness\",\"name\":\"Apex Water Pros\","
            "\"founder\":{\"@type\":\"Person\",\"name\":\"Sarah Jenkins\"},\"telephone\":\"+1-512-555-0192\"}"
            "</script></head><body>"
            "<h1>24/7 Emergency Restoration</h1>"
            "<a href='mailto:sarah@apexwaterpros.org'>Email Sarah</a>"
            "<a href='https://linkedin.com/company/apexwaterpros'>LinkedIn</a>"
            "<a href='/contact'>Contact Us</a>"
            "<script>window.__rendered = true;</script>"
            "</body></html>"
        )
        with patch("scrapers.crawl_engine.socket.getaddrinfo", side_effect=_fake_public_dns):
            res = asyncio.run(eng.batch_render_with_intel(
                ["https://apexwaterpros.org/"],
                concurrency=1,
                timeout_ms=15000,
                extra_flags=["--html", html],
            ))
        self.assertEqual(len(res), 1)
        self.assertTrue(res[0]["ok"], f"Live blood-browser render failed: {res[0]}")
        intel = eng._extract_contacts_from_page_record(res[0])
        self.assertEqual(intel["company_name"], "Apex Water Pros")
        self.assertEqual(intel["decision_maker"], "Sarah Jenkins")
        self.assertIn("sarah@apexwaterpros.org", intel["emails"])
        self.assertTrue(any("512" in p for p in intel["phones"]))
        self.assertIn("linkedin", intel["socials"])
        self.assertTrue(any("/contact" in u for u in intel["contact_links"]))

    def test_harvest_unlimited_leads_multi_wave_dedup_mx_and_db_save(self):
        with isolated_bb_db():
            eng = BloodBrowserEngine()

            def fake_cli_sync(args, timeout_seconds=45):
                # Distinguish directory expansion, Wave-1 homepage, and Wave-2 /contact hops
                urls = [a for a in args if a.startswith("http")]
                lines = []
                for idx, u in enumerate(urls, start=1):
                    if "clutch.co" in u:
                        lines.append(json.dumps({
                            "url": u,
                            "status": 200,
                            "title": "Top Roofers Directory",
                            "data": {
                                "markdown": "Directory listing",
                                "text": "Directory listing",
                                "data": {
                                    "external_links": [
                                        {"href": "https://alpharoof.org", "text": "Alpha Roofers"},
                                        {"href": "https://betabuild.org", "text": "Beta Build"},
                                        {"href": "https://blockedcf.org", "text": "Blocked Site"},
                                    ],
                                    "contact_links": [],
                                    "mailto": [],
                                    "tel": [],
                                    "socials": {},
                                    "json_ld": [],
                                    "meta": {},
                                    "headings": [],
                                },
                            },
                            "request_id": str(idx),
                        }))
                    elif "alpharoof.org/contact" in u:
                        lines.append(json.dumps({
                            "url": u,
                            "status": 200,
                            "title": "Contact Alpha Roofers",
                            "data": {
                                "markdown": "Founder Mike Vance - Reach mike [at] alpharoof.org",
                                "text": "Founder Mike Vance - Reach mike [at] alpharoof.org or call (512) 555-0101",
                                "data": {
                                    "mailto": ["mike@alpharoof.org"],
                                    "tel": ["+15125550101"],
                                    "socials": {"linkedin": "https://linkedin.com/in/mikevance-alpha"},
                                    "json_ld": [],
                                    "meta": {},
                                    "contact_links": [],
                                    "external_links": [],
                                    "headings": ["Contact Alpha"],
                                },
                            },
                            "request_id": str(idx),
                        }))
                    elif "alpharoof.org" in u:
                        lines.append(json.dumps({
                            "url": u,
                            "status": 200,
                            "title": "Alpha Roofers | Austin",
                            "data": {
                                "markdown": "Commercial roofing experts",
                                "text": "Commercial roofing experts",
                                "data": {
                                    "mailto": [],
                                    "tel": [],
                                    "socials": {"instagram": "https://instagram.com/alpharoofaustin"},
                                    "json_ld": [],
                                    "meta": {"description": "24/7 storm roof repair"},
                                    "contact_links": ["https://alpharoof.org/contact"],
                                    "external_links": [],
                                    "headings": ["Alpha Roofers"],
                                },
                            },
                            "request_id": str(idx),
                        }))
                    elif "betabuild.org/contact" in u:
                        lines.append(json.dumps({
                            "url": u,
                            "status": 404,
                            "title": "Not Found",
                            "data": {"markdown": "", "text": "", "data": {"mailto": [], "tel": [], "socials": {}, "json_ld": [], "meta": {}, "contact_links": [], "external_links": [], "headings": []}},
                            "request_id": str(idx),
                        }))
                    elif "betabuild.org" in u:
                        # Invalid MX domain BUT has phone -> should keep phone lead and strip bad email!
                        lines.append(json.dumps({
                            "url": u,
                            "status": 200,
                            "title": "Beta Build Co",
                            "data": {
                                "markdown": "Call (512) 555-0202",
                                "text": "Call (512) 555-0202 Email: info@betabuild.org",
                                "data": {
                                    "mailto": ["info@betabuild.org"],
                                    "tel": ["+15125550202"],
                                    "socials": {},
                                    "json_ld": [],
                                    "meta": {},
                                    "contact_links": [],
                                    "external_links": [],
                                    "headings": ["Beta Build"],
                                },
                            },
                            "request_id": str(idx),
                        }))
                    elif "blockedcf.org" in u:
                        lines.append(json.dumps({
                            "url": u,
                            "status": 403,
                            "title": "Just a moment...",
                            "data": {
                                "markdown": "Just a moment... Checking if the site connection is secure (Cloudflare)",
                                "text": "Just a moment... verify you are human",
                                "data": {"mailto": [], "tel": [], "socials": {}, "json_ld": [], "meta": {}, "contact_links": [], "external_links": [], "headings": []},
                            },
                            "request_id": str(idx),
                        }))
                return 0, "\n".join(lines) + "\n", ""

            def fake_mx(email: str):
                if email.endswith("@alpharoof.org"):
                    return {"valid": True, "primary_mx": "aspmx.l.google.com", "mx_hosts": ["aspmx.l.google.com"]}
                return {"valid": False, "reason": "Null/invalid MX record (RFC 7505)"}

            with patch("scrapers.crawl_engine.socket.getaddrinfo", side_effect=_fake_public_dns), \
                 patch("scrapers.lead_discovery.search_osm_leads", new=AsyncMock(return_value=[])), \
                 patch("scrapers.lead_discovery.ddg_search_clean", new=AsyncMock(return_value=[])), \
                 patch("core.human_lead_finder.verify_domain_mx", side_effect=fake_mx), \
                 patch.object(eng, "_run_cli_sync", side_effect=fake_cli_sync):

                res = asyncio.run(eng.harvest_unlimited_leads(
                    niche="roofers",
                    location="Austin, TX",
                    target_count=10,
                    concurrency=4,
                    verify_mx=True,
                    deep_contact_hop=True,
                    save_to_campaign_id=0,
                    sync_social=True,
                    extra_seed_urls=["https://clutch.co/roofers/austin"],
                ))

            self.assertTrue(res["success"])
            self.assertEqual(res["discovered_domains"], 3)
            self.assertEqual(res["crawled_contact_hops"], 2)  # alpharoof.org/contact + betabuild.org/contact fallback
            self.assertEqual(res["qualified_count"], 2)  # blockedcf skipped cleanly!

            alpha = next(l for l in res["leads"] if l["host"] == "alpharoof.org")
            beta = next(l for l in res["leads"] if l["host"] == "betabuild.org")
            self.assertEqual(alpha["email"], "mike@alpharoof.org")
            self.assertTrue(alpha["mx_valid"])
            self.assertIn("linkedin", alpha["socials"])
            self.assertIn("instagram", alpha["socials"])
            # Bad MX domain stripped unverified email while preserving phone contact
            self.assertEqual(beta["email"], "")
            self.assertTrue(beta["phone"])

            conn = get_connection()
            try:
                lead_cnt = conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
                social_cnt = conn.execute("SELECT COUNT(*) FROM social_leads").fetchone()[0]
                self.assertEqual(lead_cnt, 2)
                self.assertEqual(social_cnt, 2)  # instagram + linkedin for alpharoof
            finally:
                conn.close()

    def test_crawl_website_blood_browser_primary_and_fallback(self):
        fake_bb = {
            "success": True,
            "url": "https://fastsite.org/",
            "load_seconds": 0.42,
            "markdown": "# Fast Site\nClean JS markdown",
            "title": "Fast Site",
            "description": "Fast",
            "status_code": 200,
            "internal_links_count": 3,
            "external_links": ["https://linkedin.com/company/fast"],
            "engine": "blood-browser",
        }
        with patch("scrapers.crawl_engine.socket.getaddrinfo", side_effect=_fake_public_dns), \
             patch("core.blood_browser.find_blood_browser_binary", return_value=Path("blood-browser.exe")), \
             patch("core.blood_browser.blood_browser.fetch_for_crawler", new=AsyncMock(return_value=fake_bb)):
            res = asyncio.run(crawl_website("https://fastsite.org/"))
            self.assertTrue(res["success"])
            self.assertEqual(res["engine"], "blood-browser")
            self.assertEqual(res["external_links"], ["https://linkedin.com/company/fast"])

        # Fallback path if BloodBrowser fails
        fail_bb = {"success": False, "url": "https://fallback.org/", "error": "timeout"}
        with patch("scrapers.crawl_engine.socket.getaddrinfo", side_effect=_fake_public_dns), \
             patch("core.blood_browser.find_blood_browser_binary", return_value=Path("blood-browser.exe")), \
             patch("core.blood_browser.blood_browser.fetch_for_crawler", new=AsyncMock(return_value=fail_bb)), \
             patch("scrapers.crawl_engine.AsyncWebCrawler", side_effect=RuntimeError("skip real browser")):
            res2 = asyncio.run(crawl_website("https://fallback.org/"))
            self.assertFalse(res2["success"])
            self.assertIn("skip real browser", res2["error"])

    def test_http_routes_and_crm_tab_security(self):
        with isolated_bb_db():
            client = TestClient(app)

            st = client.get("/api/blood-browser/status")
            self.assertEqual(st.status_code, 200)
            self.assertTrue(st.json()["ready"])

            # SSRF guard on inspect / harvest / screenshot routes
            bad_insp = client.post("/api/blood-browser/inspect", json={"url": "http://127.0.0.1:8000"})
            self.assertEqual(bad_insp.status_code, 400)

            bad_shot = client.post("/api/blood-browser/screenshot", json={"url": "http://169.254.169.254/latest"})
            self.assertEqual(bad_shot.status_code, 400)

            bad_harv = client.post("/api/blood-browser/harvest", json={"niche": "roofers", "extra_seed_urls": ["http://10.0.0.1/"]})
            self.assertEqual(bad_harv.status_code, 400)

            empty_harv = client.post("/api/blood-browser/harvest", json={"niche": "  "})
            self.assertEqual(empty_harv.status_code, 400)

            # Path traversal rejected on capture media route
            bad_media = client.get("/api/blood-browser/media/..%2F..%2Fapp.py")
            self.assertIn(bad_media.status_code, (400, 404))

            # CRM page includes Blood Browser tab and panel cleanly
            crm = client.get("/crm")
            self.assertEqual(crm.status_code, 200)
            self.assertIn("tab-blood", crm.text)
            self.assertIn("view-blood", crm.text)
            self.assertIn("runBloodHarvest", crm.text)

    def test_replenisher_and_hunter_rescue_js_spa_via_blood_browser(self):
        from core.hunter_engine import search_domain
        from core.lead_replenisher import fetch_site_details

        spa_shell_html = "<html><body><div id='root'></div><script src='/bundle.js'></script></body></html>"
        rendered_js_html = (
            "<html><head><title>RapidFlood Restore | Dallas TX</title></head>"
            "<body><h1>24/7 Emergency Water Damage Restoration &amp; Flood Cleanup</h1>"
            "<p>Founder Jordan Hayes - Email <a href='mailto:jordan@rapidflood.com'>jordan@rapidflood.com</a> or (214) 555-0144.</p>"
            "</body></html>"
        )

        class _SpaResp:
            status_code = 200
            text = spa_shell_html
            url = "https://rapidflood.com/"

        class _SpaClient:
            def __init__(self, *a, **kw): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def get(self, *a, **kw): return _SpaResp()

        dns_ok = {
            "domain": "rapidflood.com",
            "mx_valid": True,
            "mx_host": "aspmx.l.google.com",
            "provider": "Google Workspace",
            "has_spf": True,
            "has_dmarc": True,
            "self_hosted_mx": False,
            "forwarding_mx": False,
        }

        with patch("core.lead_replenisher.httpx.AsyncClient", _SpaClient), \
             patch("core.hunter_engine.httpx.AsyncClient", _SpaClient), \
             patch("core.hunter_engine.inspect_domain_dns", return_value=dns_ok), \
             patch("core.hunter_engine._probe_smtp_candidates", return_value={
                 "verified_email": "jordan@rapidflood.com",
                 "verified_emails": ["jordan@rapidflood.com"],
                 "rejected_emails": [],
                 "is_catch_all": False,
             }), \
             patch("core.blood_browser.find_blood_browser_binary", return_value=Path("blood-browser.exe")), \
             patch("core.blood_browser.blood_browser.batch_fetch_html", new=AsyncMock(return_value=[rendered_js_html])) as mock_bb:

            det = asyncio.run(fetch_site_details("https://rapidflood.com/", require_water_icp=True))
            self.assertEqual(det["email"], "jordan@rapidflood.com")
            self.assertTrue(det["email_on_site"])

            dom_res = asyncio.run(search_domain("https://rapidflood.com/"))
            self.assertEqual(dom_res["recommended_email"], "jordan@rapidflood.com")
            self.assertGreaterEqual(mock_bb.await_count, 2)

    def test_apollo_batch_social_preaudit_and_telegram_dot_blood_integration(self):
        from core.apollo_engine import apollo_engine
        from core.telegram_dot import telegram_dot
        from scrapers.social_mass_hunter import hunt_social_mass_leads, quick_site_pre_audit

        with isolated_bb_db():
            # 1) Apollo batch extraction uses BloodBrowser first without booting Chromium when resolved
            apollo_html = (
                "<html><head><title>Crest Roofing</title></head><body>"
                "<p>Founder Mason Reid - Email <a href='mailto:mason@crestroofing.com'>mason@crestroofing.com</a></p>"
                "<a href='https://instagram.com/crestroofing'>IG</a></body></html>"
            )
            bb_batch_records = [
                {"url": "https://crestroofing.com/", "ok": True, "title": "Crest Roofing", "content": apollo_html},
                {"url": "https://crestroofing.com/contact", "ok": True, "title": "Contact", "content": apollo_html},
            ]
            with patch("core.blood_browser.find_blood_browser_binary", return_value=Path("blood-browser.exe")), \
                 patch("core.blood_browser.blood_browser.batch_command", new=AsyncMock(return_value=bb_batch_records)):
                ap_map = asyncio.run(apollo_engine.playwright_extract_contacts_batch(["https://crestroofing.com/"], require_water_icp=False))
            self.assertIn("https://crestroofing.com/", ap_map)
            rec = ap_map["https://crestroofing.com/"]
            self.assertTrue(rec["reachable"])
            self.assertEqual(rec["email"], "mason@crestroofing.com")
            self.assertEqual(rec["decision_maker"], "Mason Reid")
            self.assertIn("instagram", rec["social_profiles"])

            # 2) SocialMassHunter quick_site_pre_audit blocks SSRF + rescues React/SPA sites via BloodBrowser
            with patch("scrapers.crawl_engine.socket.getaddrinfo", side_effect=_fake_public_dns):
                self.assertEqual(asyncio.run(quick_site_pre_audit("http://127.0.0.1:8000/")), "")

            class _EmptySpaClient:
                def __init__(self, *a, **kw): pass
                async def __aenter__(self): return self
                async def __aexit__(self, *a): return False
                async def get(self, *a, **kw):
                    return type("R", (), {"status_code": 200, "text": "<div id='root'></div>"})()

            with patch("scrapers.crawl_engine.socket.getaddrinfo", side_effect=_fake_public_dns), \
                 patch("scrapers.social_mass_hunter.httpx.AsyncClient", _EmptySpaClient), \
                 patch("core.blood_browser.find_blood_browser_binary", return_value=Path("blood-browser.exe")), \
                 patch("core.blood_browser.blood_browser.batch_fetch_html", new=AsyncMock(return_value=[
                     "<html><head><meta name='viewport' content='width=device-width'></head><body><h1>Hello</h1></body></html>"
                 ])):
                audit_note = asyncio.run(quick_site_pre_audit("https://crestroofing.com/"))
            self.assertIn("no direct form/booking embed seen on entry page", audit_note)

            # 3) hunt_social_mass_leads ingests live BloodBrowser website social handles
            fake_harvest = {
                "success": True,
                "leads": [{
                    "company_name": "Crest Roofing",
                    "decision_maker": "Mason Reid",
                    "website": "https://crestroofing.com",
                    "location": "Dallas, TX",
                    "socials": {"instagram": "https://instagram.com/crestroofing"},
                    "site_signal": "BloodBrowser match",
                    "lead_score": 88,
                }],
            }
            with patch("scrapers.social_mass_hunter.hunt_x_recent_signals", new=AsyncMock(return_value=[])), \
                 patch("scrapers.social_mass_hunter.hunt_linkedin_90d_active", new=AsyncMock(return_value=[])), \
                 patch("scrapers.social_mass_hunter.hunt_reddit_intent_threads", new=AsyncMock(return_value=[])), \
                 patch("scrapers.social_mass_hunter.hunt_social_bio_leads", new=AsyncMock(return_value=[])), \
                 patch("core.blood_browser.find_blood_browser_binary", return_value=Path("blood-browser.exe")), \
                 patch("core.blood_browser.blood_browser.harvest_unlimited_leads", new=AsyncMock(return_value=fake_harvest)):
                mass_res = asyncio.run(hunt_social_mass_leads("roofing", "Dallas, TX", limit=10, run_pre_audit=False))
            self.assertEqual(mass_res["added"], 1)
            self.assertEqual(mass_res["by_platform"].get("instagram"), 1)

            # 4) Telegram Dot /scrape and /inspect execute cleanly via /api/dot/command
            with patch("core.blood_browser.blood_browser.harvest_unlimited_leads", new=AsyncMock(return_value={
                "elapsed_seconds": 1.2,
                "discovered_domains": 4,
                "qualified_count": 2,
                "emails_found": 2,
                "phones_found": 1,
                "social_profiles_found": 1,
                "saved_lead_ids": [1, 2],
                "saved_social_ids": [1],
                "leads": [{"company_name": "Crest Roofing", "email": "mason@crestroofing.com", "decision_maker": "Mason Reid"}],
            })), patch("core.blood_browser.blood_browser.inspect_url", new=AsyncMock(return_value={
                "url": "https://crestroofing.com/",
                "status": 200,
                "tables": [],
                "intel": {
                    "company_name": "Crest Roofing",
                    "decision_maker": "Mason Reid",
                    "emails": ["mason@crestroofing.com"],
                    "phones": [],
                    "socials": {"instagram": "https://instagram.com/crestroofing"},
                    "json_ld_count": 1,
                },
            })), patch("scrapers.crawl_engine.socket.getaddrinfo", side_effect=_fake_public_dns):
                res_sc = asyncio.run(telegram_dot.run_local_command("/scrape 25 roofing | Dallas"))
                self.assertIn("BloodBrowser Scrape Complete", "\n".join(m.get("text", "") for m in res_sc))
                res_in = asyncio.run(telegram_dot.run_local_command("/inspect https://crestroofing.com"))
                self.assertIn("BloodBrowser Inspect", "\n".join(m.get("text", "") for m in res_in))

            # 5) Dashboard & CRM nav expose BloodBrowser links cleanly
            client = TestClient(app)
            dash = client.get("/")
            self.assertEqual(dash.status_code, 200)
            self.assertIn("/crm#blood", dash.text)

    def test_all_capabilities_actions_eval_tables_links_metadata_pdf_and_routes(self):
        """Exercises real blood-browser.exe capabilities: --actions (fill+click), eval, extract, tables, links, metadata, render, PDF, and REST endpoints."""
        from core.blood_browser import blood_browser

        with isolated_bb_db():
            # 1) Ordered --actions (including fill->type normalization) + extract + eval on live HTML
            interactive_html = (
                "<!doctype html><html><head><title>Pricing &amp; Plans</title>"
                "<meta name='description' content='Transparent B2B pricing'></head><body>"
                "<h1>Plans</h1><form><input id='promo'><button type='button' "
                "onclick=\"document.body.setAttribute('data-code', document.getElementById('promo').value)\">Apply</button></form>"
                "<table><tr><th>Tier</th><th>Price</th></tr><tr><td>Starter</td><td>$39</td></tr></table>"
                "<a href='/docs'>Docs</a><a href='https://iana.org/'>IANA</a>"
                "</body></html>"
            )

            ev_res = asyncio.run(blood_browser.run_capability(
                "eval",
                html_literal=interactive_html,
                actions=[{"fill": "#promo", "value": "LAUNCH20"}, {"click": "button"}],
                script="document.body.getAttribute('data-code')",
            ))
            self.assertTrue(ev_res["success"])
            self.assertEqual(ev_res["results"][0]["data"], "LAUNCH20")

            ext_res = asyncio.run(blood_browser.run_capability(
                "extract",
                html_literal=interactive_html,
                spec={"title": "h1", "rows": {"selector": "table tr", "all": True}},
            ))
            self.assertTrue(ext_res["success"])
            self.assertEqual(ext_res["results"][0]["data"]["title"], "Plans")

            tbl_res = asyncio.run(blood_browser.run_capability(
                "tables",
                html_literal=interactive_html,
                format_opt="csv",
            ))
            self.assertTrue(tbl_res["success"])
            self.assertIn("Tier,Price", tbl_res["results"][0]["content"])

            lnk_res = asyncio.run(blood_browser.run_capability("links", html_literal=interactive_html))
            self.assertTrue(lnk_res["success"])
            self.assertTrue(any("iana.org" in item["url"] for item in lnk_res["results"][0]["data"]))

            meta_res = asyncio.run(blood_browser.run_capability("metadata", html_literal=interactive_html))
            self.assertTrue(meta_res["success"])
            self.assertEqual(meta_res["results"][0]["data"]["title"], "Pricing & Plans")

            # 2) Live PDF generation + safe download via /api/blood-browser/media/{filename}
            pdf_out = asyncio.run(blood_browser.export_pdf(html_literal=interactive_html, paper="A4", print_background=True))
            self.assertTrue(pdf_out["success"])
            self.assertGreater(pdf_out["bytes"], 1000)

            client = TestClient(app)
            dl = client.get(pdf_out["media_url"])
            self.assertEqual(dl.status_code, 200)
            self.assertEqual(dl.headers.get("content-type"), "application/pdf")

            # 3) REST routes /api/blood-browser/run & /pdf enforce SSRF and serve valid HTML requests
            self.assertEqual(client.post("/api/blood-browser/run", json={"command": "eval", "urls": ["http://127.0.0.1:8000"], "script": "1+1"}).status_code, 400)
            self.assertEqual(client.post("/api/blood-browser/pdf", json={"url": "http://169.254.169.254/latest"}).status_code, 400)

            r_eval = client.post("/api/blood-browser/run", json={"command": "eval", "html": "<p>Hi</p>", "script": "2 + 40"})
            self.assertEqual(r_eval.status_code, 200)
            self.assertEqual(r_eval.json()["results"][0]["data"], 42)

            r_pdf = client.post("/api/blood-browser/pdf", json={"html": "<h1>Live API PDF</h1>"})
            self.assertEqual(r_pdf.status_code, 200)
            self.assertGreater(r_pdf.json()["bytes"], 1000)

    def test_mcp_stdio_server_initialize_list_and_call(self):
        """Spawns core/blood_browser_mcp.py over real stdio JSON-RPC and verifies initialize, tools/list (all 12 tools), and live tool calls."""
        import subprocess
        import sys

        script = str(Path(__file__).resolve().parent.parent / "core" / "blood_browser_mcp.py")
        payload = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "bb_doctor", "arguments": {}}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "bb_eval", "arguments": {"html": "<b>7</b>", "script": "Number(document.querySelector('b').textContent) * 6"}}}),
        ]) + "\n"

        proc = subprocess.run(
            [sys.executable, script],
            input=payload,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        msgs = [json.loads(line) for line in proc.stdout.splitlines() if line.strip().startswith("{")]
        by_id = {m.get("id"): m for m in msgs}

        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "blood-browser")
        tool_names = [t["name"] for t in by_id[2]["result"]["tools"]]
        for expected in (
            "bb_doctor", "bb_render", "bb_markdown", "bb_extract", "bb_eval",
            "bb_links", "bb_metadata", "bb_tables", "bb_screenshot", "bb_pdf",
            "bb_inspect_lead_page", "bb_harvest_leads",
        ):
            self.assertIn(expected, tool_names)

        self.assertFalse(by_id[3]["result"]["isError"])
        doc_data = json.loads(by_id[3]["result"]["content"][0]["text"])
        self.assertTrue(doc_data["ready"])

        self.assertFalse(by_id[4]["result"]["isError"])
        eval_data = json.loads(by_id[4]["result"]["content"][0]["text"])
        self.assertEqual(eval_data["results"][0]["data"], 42)


if __name__ == "__main__":
    unittest.main()
