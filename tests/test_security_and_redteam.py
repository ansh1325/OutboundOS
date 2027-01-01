import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

from app import _verify_worker_secret, app
from config import settings
from core.account_pool import account_pool
from database import get_connection, init_db
from scrapers.crawl_engine import _is_safe_public_crawl_url


@contextmanager
def isolated_sec_db():
    prev_db = settings.DATABASE_PATH
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        settings.DATABASE_PATH = str(Path(tmpdir) / "test_redteam.db")
        account_pool.invalidate_cache()
        init_db()
        try:
            yield tmpdir
        finally:
            account_pool.invalidate_cache()
            settings.DATABASE_PATH = prev_db


class TestSecurityAndRedTeamRegressions(unittest.TestCase):
    def test_security_headers_and_fail_closed_worker_auth(self):
        with isolated_sec_db():
            client = TestClient(app)
            r = client.get("/")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(r.headers.get("x-frame-options"), "SAMEORIGIN")
            self.assertIn("strict-origin-when-cross-origin", r.headers.get("referrer-policy", ""))

            # Remote caller must be rejected even if OUTBOUND_WORKER_SECRET is unset
            with patch.dict(os.environ, {"OUTBOUND_WORKER_SECRET": "", "CRON_SECRET": ""}):
                remote_req = SimpleNamespace(headers={}, client=SimpleNamespace(host="203.0.113.50"))
                with self.assertRaises(HTTPException) as ctx:
                    _verify_worker_secret(remote_req)
                self.assertEqual(ctx.exception.status_code, 401)

            # Secret mismatch returns 401 even from localhost
            with patch.dict(os.environ, {"OUTBOUND_WORKER_SECRET": "top_secret_worker"}):
                bad_req = client.post("/api/workers/register", json={"worker_id": "w1"}, headers={"x-worker-secret": "wrong"})
                self.assertEqual(bad_req.status_code, 401)
                good_req = client.post("/api/workers/register", json={"worker_id": "w1"}, headers={"x-worker-secret": "top_secret_worker"})
                self.assertEqual(good_req.status_code, 200)

            # Twilio webhook signature validation fails closed when VERIFY_TWILIO_SIGNATURE=1
            from service_delivery.emergency_intake_app import app as intake_app
            intake_client = TestClient(intake_app)
            with patch.dict(os.environ, {"VERIFY_TWILIO_SIGNATURE": "1", "TWILIO_AUTH_TOKEN": "tw_secret_123"}):
                forged_tw = intake_client.post(
                    "/webhook/twilio/voice/test-demo?mode=missed",
                    data={"From": "+17065550199"},
                    headers={"x-twilio-signature": "invalid_sig"},
                )
                self.assertEqual(forged_tw.status_code, 403)

    def test_crawl_ssrf_shield_and_intake_upload_magic_bytes(self):
        self.assertFalse(_is_safe_public_crawl_url("http://127.0.0.1:8000"))
        self.assertFalse(_is_safe_public_crawl_url("http://169.254.169.254/latest/meta-data"))
        self.assertFalse(_is_safe_public_crawl_url("http://[::1]/"))
        self.assertFalse(_is_safe_public_crawl_url("http://localhost./"))
        self.assertFalse(_is_safe_public_crawl_url("file:///etc/passwd"))
        self.assertTrue(_is_safe_public_crawl_url("https://1.1.1.1/"))

        with isolated_sec_db():
            client = TestClient(app)
            # XSS in intake company/phone params must be escaped cleanly
            xss_page = client.get("/intake/test-demo?company=%3Cscript%3Ealert(1)%3C%2Fscript%3E")
            self.assertEqual(xss_page.status_code, 200)
            self.assertNotIn("<script>alert(1)</script>", xss_page.text)

            # Polyglot / fake HTML renamed to .jpg must be rejected cleanly with HTTP 400
            forged = client.post(
                "/api/intake/submit/test-demo",
                data={"phone": "555-234-5678", "address": "100 Main St", "water_source": "Burst Pipe / Plumbing Leak"},
                files={"damage_photo": ("evil.jpg", b"<html><script>alert(1)</script></html>", "image/jpeg")},
            )
            self.assertEqual(forged.status_code, 400)

            # Authentic JPEG magic bytes succeed
            real_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
            good_up = client.post(
                "/api/intake/submit/test-demo",
                data={"phone": "555-234-5678", "address": "100 Main St", "water_source": "Burst Pipe / Plumbing Leak"},
                files={"damage_photo": ("pipe.jpg", real_jpg, "image/jpeg")},
            )
            self.assertEqual(good_up.status_code, 200)

    def test_template_xss_guards_and_4step_sequence_cap(self):
        with isolated_sec_db():
            conn = get_connection()
            try:
                cur = conn.cursor()
                cur.execute(
                    "INSERT INTO campaigns (name, offer_description, icp_description, status) VALUES ('C1', '24/7 Missed Call Rescue', 'Plumbing', 'active')"
                )
                cid = int(cur.lastrowid)
                cur.execute(
                    "INSERT INTO leads (campaign_id, company_name, email, website, status) VALUES (?, 'Acme Plumb', 'owner@acmeplumb.example', 'https://acmeplumb.example', 'discovered')",
                    (cid,),
                )
                lid = int(cur.lastrowid)
                conn.commit()
            finally:
                conn.close()

            client = TestClient(app)
            seq_resp = client.get(f"/api/lead/{lid}/sequence")
            self.assertEqual(seq_resp.status_code, 200)
            steps = seq_resp.json()["steps"]
            self.assertEqual(len(steps), 4)
            self.assertEqual(steps[-1]["step"], 4)

            dot_html = client.get("/dot").text
            self.assertIn("function esc(s)", dot_html)
            self.assertIn("esc(st.bot_username", dot_html)

            social_html = client.get("/social").text
            self.assertIn("function safeUrl(raw)", social_html)
            self.assertIn("esc(safeUrl(l.profile_url))", social_html)

    def test_browser_e2e_desktop_mobile_zero_overflow_and_errors(self):
        with isolated_sec_db() as tmpdir:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]

            env = dict(os.environ)
            env["DATABASE_PATH"] = settings.DATABASE_PATH
            env["PORT"] = str(port)
            env["HOST"] = "127.0.0.1"
            srv = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port)],
                cwd=str(Path(__file__).resolve().parent.parent),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            base_url = f"http://127.0.0.1:{port}"
            try:
                import urllib.request
                deadline = time.time() + 45
                while time.time() < deadline:
                    try:
                        if urllib.request.urlopen(f"{base_url}/", timeout=2).status == 200:
                            break
                    except Exception:
                        time.sleep(0.25)
                else:
                    self.fail("OutboundOS test server did not boot in time")

                routes = ["/", "/campaigns", "/social", "/dot", "/crm", "/followups", "/chat", "/intake/test-demo"]
                shot_dir = os.getenv("E2E_SCREENSHOT_DIR", "")
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    try:
                        for vp_name, vp in (("desktop", {"width": 1440, "height": 900}), ("mobile", {"width": 390, "height": 844})):
                            ctx = browser.new_context(viewport=vp)
                            page = ctx.new_page()
                            page_errors = []
                            server_errors = []
                            page.on("pageerror", lambda e: page_errors.append(str(e)))
                            page.on("response", lambda r: server_errors.append(f"{r.status} {r.url}") if r.status >= 500 else None)
                            for rt in routes:
                                page.goto(f"{base_url}{rt}", wait_until="domcontentloaded", timeout=45000)
                                page.wait_for_timeout(300)
                                overflow = page.evaluate("({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })")
                                self.assertLessEqual(
                                    overflow["sw"],
                                    overflow["iw"] + 2,
                                    f"Horizontal overflow on {rt} ({vp_name}): {overflow}",
                                )
                                if rt == "/crm":
                                    page.click("#tab-blood")
                                    page.wait_for_timeout(350)
                                    visible = page.evaluate("(!document.getElementById('view-blood').classList.contains('hidden'))")
                                    self.assertTrue(visible, f"Blood Browser tab view did not open ({vp_name})")
                                    overflow_bb = page.evaluate("({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })")
                                    self.assertLessEqual(
                                        overflow_bb["sw"],
                                        overflow_bb["iw"] + 2,
                                        f"Horizontal overflow on /crm#blood ({vp_name}): {overflow_bb}",
                                    )
                                if rt == "/campaigns":
                                    has_saas_opt = page.evaluate("Boolean(document.querySelector('#ruleAudienceType option[value=\"self_serve_saas\"]'))")
                                    has_strict_new = page.evaluate("Boolean(document.getElementById('newCampStrictPool'))")
                                    self.assertTrue(has_saas_opt, "Missing self_serve_saas audience option in /campaigns")
                                    self.assertTrue(has_strict_new, "Missing strict isolation toggle in New Campaign modal")
                                if shot_dir and rt in ("/", "/social"):
                                    Path(shot_dir).mkdir(parents=True, exist_ok=True)
                                    slug = "root" if rt == "/" else rt.strip("/")
                                    page.screenshot(path=str(Path(shot_dir) / f"ob_{vp_name}_{slug}.png"))
                            self.assertEqual(page_errors, [], f"Page JS errors ({vp_name}): {page_errors}")
                            self.assertEqual(server_errors, [], f"HTTP 5xx responses ({vp_name}): {server_errors}")
                            ctx.close()
                    finally:
                        browser.close()
            finally:
                srv.terminate()
                try:
                    srv.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    srv.kill()


if __name__ == "__main__":
    unittest.main()
