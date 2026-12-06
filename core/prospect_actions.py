import asyncio
import html
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode
import httpx
from config import BASE_DIR, settings


def _is_public_url(url: str) -> bool:
    u = (url or "").strip().lower()
    if not u.startswith(("http://", "https://")):
        return False
    return not any(host in u for host in ("localhost", "127.0.0.1", "0.0.0.0"))


def _safe_slug(text: str, fallback: str = "prospect") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:40]
    return slug or fallback


class ProspectActionEngine:
    """
    Executes concrete, value-adding micro-tasks on behalf of an engaged prospect
    to remove friction and earn a booked 15-minute meeting.
    Never invents analytics or attaches bloated scripts; works cleanly both offline
    via self-contained email attachments and online via PUBLIC_BASE_URL.
    """

    def _get_assets_dir(self) -> Path:
        db_path = Path(settings.DATABASE_PATH).resolve()
        out_dir = db_path.parent / "generated_assets"
        out_dir.mkdir(parents=True, exist_ok=True)
        return out_dir

    def _register_live_intake_client(self, slug: str, company_name: str, city: str, phone: str):
        """Registers the custom intake preview slug into service_delivery/clients.json only for production DB."""
        try:
            db_parent = Path(settings.DATABASE_PATH).resolve().parent
            if BASE_DIR not in db_parent.parents and db_parent != BASE_DIR:
                return
            clients_file = BASE_DIR / "service_delivery" / "clients.json"
            data = {}
            if clients_file.exists():
                data = json.loads(clients_file.read_text(encoding="utf-8"))
            if slug not in data:
                data[slug] = {
                    "company_name": company_name,
                    "city": city or "US",
                    "contractor_cell": phone or "(555) 010-2470",
                    "preview": True,
                }
                clients_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass

    async def _record_custom_demo_video(self, lead: Dict[str, Any]) -> Optional[Path]:
        """Records a short custom walkthrough video tailored specifically for the prospect's company."""
        company = (lead.get("company_name") or "").strip()
        city = (lead.get("location") or "Local Area").strip()
        phone = (lead.get("phone") or "").strip() or "(On-Call Line)"
        if not company:
            return None

        slug = _safe_slug(company, f"lead-{lead.get('id', 'demo')}")
        out_dir = self._get_assets_dir()
        target_path = out_dir / f"{slug}_custom_demo.webm"

        # Reuse cached custom recording generated within the last 7 days
        try:
            if target_path.exists() and target_path.stat().st_size > 10_000:
                if (time.time() - target_path.stat().st_mtime) < 7 * 86400:
                    return target_path
        except OSError:
            pass

        local_base = f"http://127.0.0.1:{getattr(settings, 'PORT', 8000)}"
        try:
            async with httpx.AsyncClient(timeout=1.5) as client:
                probe = await client.get(f"{local_base}/demo")
                if probe.status_code >= 400:
                    return None
        except Exception:
            return None

        self._register_live_intake_client(slug, company, city, phone)
        qs = urlencode({"company": company, "city": city, "slug": slug, "record": "1"})
        demo_url = f"{local_base}/demo?{qs}"
        rec_dir = out_dir / f"_rec_{slug}_{int(time.time())}"
        rec_dir.mkdir(parents=True, exist_ok=True)

        try:
            from playwright.async_api import async_playwright

            async def _do_record() -> Optional[Path]:
                async with async_playwright() as p:
                    browser = await p.chromium.launch(headless=True)
                    context = await browser.new_context(
                        viewport={"width": 1280, "height": 760},
                        record_video_dir=str(rec_dir),
                        record_video_size={"width": 1280, "height": 760},
                    )
                    page = await context.new_page()
                    await page.goto(demo_url, wait_until="domcontentloaded", timeout=10000)
                    await asyncio.sleep(3.2)
                    try:
                        await page.click("#tapSmsLinkBtn", timeout=3000)
                    except Exception:
                        await page.evaluate("window.openIntakeScreen && window.openIntakeScreen()")
                    await asyncio.sleep(3.8)
                    await page.evaluate("window.triggerContractorDispatch && window.triggerContractorDispatch()")
                    await asyncio.sleep(4.2)
                    video_obj = page.video
                    await context.close()
                    await browser.close()
                    if video_obj:
                        raw_vid = Path(await video_obj.path())
                        if raw_vid.exists() and raw_vid.stat().st_size > 5000:
                            shutil.copyfile(raw_vid, target_path)
                            return target_path
                return None

            return await asyncio.wait_for(_do_record(), timeout=25.0)
        except Exception as rec_err:
            print(f"[ProspectActions] Custom video recording notice ({company}): {rec_err}")
            return None
        finally:
            try:
                shutil.rmtree(rec_dir, ignore_errors=True)
            except Exception:
                pass

    async def prepare_demo_video(self, lead: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Generates a tailored custom demo video for the prospect when possible, falling back cleanly."""
        company = ((lead or {}).get("company_name") or "").strip()
        city = ((lead or {}).get("location") or "").strip()
        slug = _safe_slug(company, "prospect") if company else ""

        if lead and company:
            custom_video = await self._record_custom_demo_video(lead)
            if custom_video and custom_video.exists() and custom_video.stat().st_size > 0:
                pub_base = (settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
                url_hint = f" (or view directly: {pub_base}/custom-demo-video/{slug})" if _is_public_url(pub_base) else ""
                area_note = f" in {city}" if city else ""
                return {
                    "action": "ATTACH_DEMO_VIDEO",
                    "success": True,
                    "note": (
                        f"Generated and attached a custom demo video created specifically for {company}{area_note} "
                        f"({slug}_custom_demo.webm{url_hint}) showing their branded missed-call text, photo intake, and contractor alert, "
                        f"and remind them everything starts month-to-month backed by a 30-day money-back guarantee."
                    ),
                    "attachment": {
                        "path": str(custom_video),
                        "filename": f"{slug}_custom_demo.webm",
                        "mime_type": "video/webm",
                    },
                }

        ext_url = (settings.DEMO_VIDEO_URL or "").strip()
        if _is_public_url(ext_url):
            return {
                "action": "ATTACH_DEMO_VIDEO",
                "success": True,
                "note": f"Share this direct demo video link naturally: {ext_url} (shows the missed call -> 15-sec SMS -> homeowner photo -> instant dispatch alert flow), and note that we can also record a version branded specifically for {company or 'their team'}.",
                "attachment": None,
            }

        pub_base = (settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
        if _is_public_url(pub_base):
            demo_qs = f"?{urlencode({'company': company, 'city': city})}" if company else ""
            return {
                "action": "ATTACH_DEMO_VIDEO",
                "success": True,
                "note": f"Share these live tailored preview links naturally: {pub_base}/demo{demo_qs} and {pub_base}/demo-video",
                "attachment": None,
            }

        video_path = BASE_DIR / "demo_video" / "25s_revenue_rescue_demo.webm"
        if video_path.exists() and video_path.stat().st_size > 0:
            return {
                "action": "ATTACH_DEMO_VIDEO",
                "success": True,
                "note": f"Mention that you attached the short 25-second walkthrough video (revenue_rescue_25s_demo.webm) showing how a missed call triggers the automatic SMS, photo upload, and tap-to-call tech alert—and that you can also tailor the branding directly for {company or 'their team'} with a 30-day money-back guarantee.",
                "attachment": {
                    "path": str(video_path),
                    "filename": "revenue_rescue_25s_demo.webm",
                    "mime_type": "video/webm",
                },
            }

        return {"action": "ATTACH_DEMO_VIDEO", "success": False, "note": "", "attachment": None}

    def build_custom_intake_mockup(self, lead: Dict[str, Any]) -> Dict[str, Any]:
        """Generates a self-contained HTML mobile preview branded for the prospect's company."""
        company = (lead.get("company_name") or "Your Restoration Team").strip()
        city = (lead.get("location") or "Your Service Area").strip()
        phone = (lead.get("phone") or "").strip() or "(On-Call Dispatch Line)"
        slug = _safe_slug(company, f"lead-{lead.get('id', 'preview')}")

        self._register_live_intake_client(slug, company, city, phone)

        esc_co = html.escape(company)
        esc_city = html.escape(city)
        esc_phone = html.escape(phone)

        html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc_co} — 24/7 Missed-Call Emergency Intake Preview</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #0b1120; color: #e2e8f0; padding: 24px 16px; line-height: 1.5; }}
  .wrap {{ max-width: 780px; margin: 0 auto; display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 20px; }}
  .card {{ background: #111827; border: 1px solid #1e293b; border-radius: 18px; padding: 22px; }}
  .badge {{ display: inline-block; font-size: 11px; font-weight: 700; letter-spacing: 0.04em; text-transform: uppercase; color: #f87171; background: rgba(239,68,68,0.12); border: 1px solid rgba(239,68,68,0.28); padding: 4px 10px; border-radius: 999px; }}
  .ok-badge {{ color: #34d399; background: rgba(16,185,129,0.12); border-color: rgba(16,185,129,0.28); }}
  h1 {{ font-size: 20px; margin: 10px 0 4px; color: #ffffff; }}
  h2 {{ font-size: 16px; margin: 0 0 10px; color: #ffffff; }}
  .muted {{ color: #94a3b8; font-size: 13px; }}
  .field {{ margin-top: 12px; }}
  .label {{ display: block; font-size: 11px; font-weight: 700; text-transform: uppercase; color: #cbd5e1; margin-bottom: 5px; }}
  .input {{ width: 100%; background: #0f172a; border: 1px solid #334155; color: #f8fafc; border-radius: 10px; padding: 10px 12px; font-size: 13px; }}
  .upload {{ margin-top: 12px; border: 1px dashed #3b82f6; background: rgba(59,130,246,0.08); border-radius: 12px; padding: 14px; text-align: center; font-size: 13px; color: #93c5fd; }}
  .btn {{ display: block; width: 100%; text-align: center; margin-top: 14px; background: #2563eb; color: #fff; font-weight: 700; font-size: 14px; padding: 12px; border-radius: 12px; text-decoration: none; border: none; }}
  .sms {{ background: #0f172a; border: 1px solid #1e3a8a; border-radius: 12px; padding: 14px; font-size: 13px; color: #dbeafe; margin-bottom: 14px; }}
  .alert {{ background: #052e16; border: 1px solid #166534; border-radius: 12px; padding: 14px; font-size: 13px; color: #dcfce7; }}
  .footer {{ max-width: 780px; margin: 18px auto 0; text-align: center; color: #64748b; font-size: 12px; }}
</style>
</head>
<body>
  <div class="wrap">
    <div class="card">
      <span class="badge">Preview Built For {esc_co}</span>
      <h1>1-Tap Homeowner Intake</h1>
      <p class="muted">Service Area: {esc_city} &middot; Routed Behind: {esc_phone}</p>
      <div class="sms">
        <strong>Auto-SMS (~15s after missed call):</strong><br>
        "Hi, this is {esc_co}. Saw you just called—are you dealing with active water damage? Reply with your address or tap here to snap 1 quick photo so our on-call tech can prioritize you immediately."
      </div>
      <div class="field">
        <span class="label">Homeowner Callback Number</span>
        <input class="input" type="text" value="(Homeowner Cell Auto-Filled)" readonly>
      </div>
      <div class="field">
        <span class="label">Property Address</span>
        <input class="input" type="text" placeholder="e.g. 1420 Oak Ridge Dr, {esc_city}">
      </div>
      <div class="field">
        <span class="label">Water Issue</span>
        <input class="input" type="text" value="Burst Pipe / Standing Water">
      </div>
      <div class="upload">Tap to Snap Damage Photo (Optional — takes 10 sec)</div>
      <span class="btn">Dispatch On-Call Crew Now</span>
    </div>

    <div class="card">
      <span class="badge ok-badge">What Lands On Your Phone</span>
      <h2>Instant Dispatch Alert Preview</h2>
      <p class="muted">Delivered immediately to your on-call cell, dispatch email, or Jobber/webhook before the caller dials a competitor.</p>
      <div class="alert">
        <strong>NEW EMERGENCY WATER LEAD — {esc_co.upper()}</strong><br><br>
        <strong>Area:</strong> {esc_city}<br>
        <strong>Issue:</strong> Burst Pipe / Ceiling Leak<br>
        <strong>Photo:</strong> Attached directly by homeowner<br>
        <strong>Action:</strong> Tap-to-call callback while homeowner stays locked in
      </div>
      <p class="muted" style="margin-top: 14px;">
        Sits quietly behind your existing forwarding or answering service—zero new phone numbers for customers and zero new apps for crews.
      </p>
    </div>
  </div>
  <div class="footer">Custom mockup prepared specifically for {esc_co} ({esc_city}).</div>
</body>
</html>"""

        out_path = self._get_assets_dir() / f"{slug}_intake_preview.html"
        out_path.write_text(html_doc, encoding="utf-8")

        pub_base = (settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
        if _is_public_url(pub_base):
            note = f"Prepared a custom branded 1-tap intake preview for {company} at {pub_base}/intake/{slug} (and attached the offline preview file)."
        else:
            note = f"Prepared and attached a custom interactive HTML preview built specifically for {company} ({out_path.name}) so they can open it in any browser and see what homeowners and their dispatch tech see."

        return {
            "action": "BUILD_CUSTOM_INTAKE_MOCKUP",
            "success": True,
            "note": note,
            "attachment": {
                "path": str(out_path),
                "filename": f"{slug}_intake_preview.html",
                "mime_type": "text/html",
            },
        }

    async def run_site_intake_audit(self, lead: Dict[str, Any]) -> Dict[str, Any]:
        """Inspects the prospect's real website for observable after-hours / mobile intake signals."""
        company = (lead.get("company_name") or "Your Team").strip()
        website = (lead.get("website") or "").strip()
        slug = _safe_slug(company, f"lead-{lead.get('id', 'audit')}")

        if not website:
            return {"action": "RUN_SITE_INTAKE_AUDIT", "success": False, "note": "", "attachment": None}

        if not website.startswith(("http://", "https://")):
            website = "https://" + website

        observed: Dict[str, Any] = {
            "url": website,
            "reachable": False,
            "load_seconds": None,
            "has_viewport": False,
            "tel_links": 0,
            "form_count": 0,
            "has_after_hours_copy": False,
            "has_photo_upload_flow": False,
        }

        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(
                timeout=8.0,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0 (compatible; WorkflowIntakeCheck/1.0)"},
            ) as client:
                resp = await client.get(website)
                observed["load_seconds"] = round(time.monotonic() - t0, 2)
                if resp.status_code < 400 and resp.text:
                    observed["reachable"] = True
                    raw = resp.text
                    low = raw.lower()
                    observed["has_viewport"] = 'name="viewport"' in low or "name='viewport'" in low
                    observed["tel_links"] = len(re.findall(r'href=["\']tel:', low))
                    observed["form_count"] = len(re.findall(r"<form\b", low))
                    observed["has_after_hours_copy"] = any(
                        kw in low for kw in ("24/7", "24 hour", "after hours", "after-hours", "emergency")
                    )
                    observed["has_photo_upload_flow"] = ('type="file"' in low or "type='file'" in low) and (
                        "photo" in low or "damage" in low or "image" in low
                    )
        except Exception:
            observed["reachable"] = False

        if not observed["reachable"]:
            return {
                "action": "RUN_SITE_INTAKE_AUDIT",
                "success": False,
                "note": f"Could not reach live website ({website}) in real time—do NOT invent site metrics; explain in general workflow terms instead.",
                "attachment": None,
            }

        findings = [
            f"Site {website} responded in {observed['load_seconds']}s ({'HTTPS' if website.startswith('https://') else 'HTTP'}).",
            f"Mobile viewport meta tag: {'Present' if observed['has_viewport'] else 'Missing'}; clickable click-to-call (tel:) links found: {observed['tel_links']}.",
            f"Standard HTML forms found: {observed['form_count']}; interactive emergency photo-upload step on missed calls: {'Present' if observed['has_photo_upload_flow'] else 'Not detected'}.",
            f"24/7 emergency messaging visible on homepage: {'Yes' if observed['has_after_hours_copy'] else 'Not clearly visible'}.",
        ]

        esc_co = html.escape(company)
        esc_url = html.escape(website)
        list_items = "".join(f"<li>{html.escape(item)}</li>" for item in findings)
        audit_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Live Intake Check — {esc_co}</title>
<style>
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #0f172a; color: #e2e8f0; padding: 28px 16px; line-height: 1.6; }}
  .box {{ max-width: 680px; margin: 0 auto; background: #1e293b; border: 1px solid #334155; border-radius: 16px; padding: 26px; }}
  h1 {{ margin: 0 0 6px; font-size: 20px; color: #fff; }}
  .sub {{ color: #94a3b8; font-size: 13px; margin-bottom: 18px; }}
  ul {{ padding-left: 20px; margin: 0 0 18px; }}
  li {{ margin-bottom: 8px; }}
  .rec {{ background: #0f172a; border-left: 4px solid #3b82f6; padding: 14px 16px; border-radius: 8px; font-size: 14px; color: #cbd5e1; }}
</style>
</head>
<body>
  <div class="box">
    <h1>Live Intake & After-Hours Check: {esc_co}</h1>
    <div class="sub">Checked directly on {esc_url}</div>
    <ul>{list_items}</ul>
    <div class="rec">
      <strong>Practical Takeaway:</strong> Without touching your existing site or main phone number, missed/overflow callers automatically receive a ~15-second SMS with a 1-tap photo &amp; address capture link so your on-call tech receives complete job context immediately instead of losing unreturned form/voicemail leads.
    </div>
  </div>
</body>
</html>"""

        out_path = self._get_assets_dir() / f"{slug}_intake_audit.html"
        out_path.write_text(audit_html, encoding="utf-8")

        return {
            "action": "RUN_SITE_INTAKE_AUDIT",
            "success": True,
            "note": (
                f"Live audit findings observed on {website} (attach {out_path.name} and share 1-2 factual observations, NEVER invent unmeasured traffic/bounce %): "
                + " | ".join(findings)
            ),
            "attachment": {
                "path": str(out_path),
                "filename": f"{slug}_intake_audit.html",
                "mime_type": "text/html",
            },
        }

    def create_onepager_brief(self, lead: Dict[str, Any], include_pricing: bool = False) -> Dict[str, Any]:
        """Creates a partner-ready printable HTML summary tailored to the prospect."""
        company = (lead.get("company_name") or "Your Team").strip()
        city = (lead.get("location") or "Your Service Area").strip()
        slug = _safe_slug(company, f"lead-{lead.get('id', 'brief')}")
        esc_co = html.escape(company)
        esc_city = html.escape(city)

        pricing_block = ""
        if include_pricing:
            pricing_block = """
    <div class="section">
      <h2>Flexible Terms</h2>
      <p>$497 one-time setup + $99/month per dispatch line (no long-term lock-in, negotiable depending on truck/line volume).</p>
    </div>"""

        brief_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>24/7 Missed-Call Recovery Overview — {esc_co}</title>
<style>
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f8fafc; color: #0f172a; padding: 28px 16px; line-height: 1.6; }}
  .sheet {{ max-width: 700px; margin: 0 auto; background: #fff; border: 1px solid #cbd5e1; border-radius: 14px; padding: 28px; }}
  h1 {{ margin: 0 0 6px; font-size: 22px; }}
  h2 {{ margin: 0 0 6px; font-size: 15px; color: #1e40af; text-transform: uppercase; letter-spacing: 0.03em; }}
  .sub {{ color: #475569; font-size: 13px; margin-bottom: 20px; border-bottom: 1px solid #e2e8f0; padding-bottom: 12px; }}
  .section {{ margin-bottom: 16px; }}
  ul {{ margin: 6px 0 0; padding-left: 20px; }}
  li {{ margin-bottom: 6px; }}
</style>
</head>
<body>
  <div class="sheet">
    <h1>24/7 Missed-Call &amp; Photo Intake Overview</h1>
    <div class="sub">Prepared for {esc_co} ({esc_city}) &middot; ~48-Hour Deployment</div>
    <div class="section">
      <h2>How It Sits Behind Your Current Setup</h2>
      <ul>
        <li><strong>No Number Changes:</strong> Connects quietly to conditional call forwarding (busy / no-answer) behind your main line or answering service.</li>
        <li><strong>~15-Second Auto-SMS:</strong> Missed callers receive an instant text capturing their property address, water source, and a 1-tap damage photo.</li>
        <li><strong>Immediate Dispatch Alert:</strong> Everything arrives via SMS/email or Jobber/webhook to your on-call cell with tap-to-call.</li>
      </ul>
    </div>
    <div class="section">
      <h2>Zero Effort From Crew &amp; 30-Day Money-Back Guarantee</h2>
      <p>No app downloads for field techs, no scripts to learn, and live testing to your cell before turning it on. Everything runs month-to-month backed by a full 30-day money-back guarantee.</p>
    </div>{pricing_block}
  </div>
</body>
</html>"""

        out_path = self._get_assets_dir() / f"{slug}_workflow_overview.html"
        out_path.write_text(brief_html, encoding="utf-8")

        return {
            "action": "CREATE_ONEPAGER_WORKFLOW_BRIEF",
            "success": True,
            "note": f"Attached a clean written 1-page overview ({out_path.name}) tailored for {company} that can easily be forwarded to a partner or operations lead.",
            "attachment": {
                "path": str(out_path),
                "filename": f"{slug}_workflow_overview.html",
                "mime_type": "text/html",
            },
        }

    async def execute_actions(
        self,
        actions: List[str],
        lead: Dict[str, Any],
        include_pricing: bool = False,
        max_actions: int = 2,
    ) -> Dict[str, Any]:
        """Executes up to max_actions requested micro-tasks and gathers verified notes + attachments."""
        executed: List[str] = []
        notes: List[str] = []
        attachments: List[Dict[str, Any]] = []

        clean_actions = [a for a in (actions or []) if a and a != "NONE"][:max_actions]
        for action in clean_actions:
            res: Optional[Dict[str, Any]] = None
            if action == "ATTACH_DEMO_VIDEO":
                res = await self.prepare_demo_video(lead=lead)
            elif action == "BUILD_CUSTOM_INTAKE_MOCKUP":
                res = self.build_custom_intake_mockup(lead)
            elif action == "RUN_SITE_INTAKE_AUDIT":
                res = await self.run_site_intake_audit(lead)
            elif action == "CREATE_ONEPAGER_WORKFLOW_BRIEF":
                res = self.create_onepager_brief(lead, include_pricing=include_pricing)

            if res and res.get("success"):
                executed.append(action)
                if res.get("note"):
                    notes.append(res["note"])
                if res.get("attachment"):
                    attachments.append(res["attachment"])
            elif res and res.get("note"):
                notes.append(res["note"])

        return {
            "executed_actions": executed,
            "notes": notes,
            "attachments": attachments,
        }


prospect_actions = ProspectActionEngine()

