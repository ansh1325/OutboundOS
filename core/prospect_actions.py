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
        """Shares the campaign's walkthrough/proof URL and/or attaches video assets without fabricating restoration claims."""
        from core.campaign_profile import resolve_profile_for_lead
        prof = resolve_profile_for_lead(lead)
        company = ((lead or {}).get("company_name") or "").strip()
        proof_url = (prof.get("proof_url") or "").strip()
        ext_url = (
            proof_url
            if _is_public_url(proof_url)
            else ((settings.DEMO_VIDEO_URL or "").strip() if prof["is_restoration"] else "")
        )
        has_public_loom = _is_public_url(ext_url)

        if not prof["is_restoration"]:
            if has_public_loom:
                return {
                    "action": "ATTACH_DEMO_VIDEO",
                    "success": True,
                    "note": (
                        f"Share this relevant walkthrough / proof link naturally: {ext_url} "
                        f"for {company or 'their team'}. Keep tone brief, grounded in {prof['offer']}, and zero-pressure."
                    ),
                    "attachment": None,
                }
            return {"action": "ATTACH_DEMO_VIDEO", "success": False, "note": "", "attachment": None}

        video_path = BASE_DIR / "demo_video" / "25s_revenue_rescue_demo.webm"
        attachment = None
        if video_path.exists() and video_path.stat().st_size > 0:
            attachment = {
                "path": str(video_path),
                "filename": "missed_call_workflow_demo.webm",
                "mime_type": "video/webm",
            }

        if has_public_loom and attachment:
            return {
                "action": "ATTACH_DEMO_VIDEO",
                "success": True,
                "note": (
                    f"Share the Loom walkthrough link naturally: {ext_url} AND mention you also attached the short demo video file "
                    f"(missed_call_workflow_demo.webm). Explicitly state that we put this short walkthrough together for a local restoration business "
                    f"to show how the workflow handles missed calls -> automatic address & photo SMS -> crew alert. "
                    f"Keep the tone warm, brief, and human with ZERO pressure and NO uninvited call/Calendly push."
                ),
                "attachment": attachment,
            }

        if has_public_loom:
            return {
                "action": "ATTACH_DEMO_VIDEO",
                "success": True,
                "note": (
                    f"Share the Loom walkthrough link naturally: {ext_url} and explain that we put this quick walkthrough together "
                    f"for a local restoration business to showcase how the missed-call workflow runs in practice. "
                    f"Keep it brief, natural, and zero-pressure (NO call/Calendly push)."
                ),
                "attachment": None,
            }

        if attachment:
            return {
                "action": "ATTACH_DEMO_VIDEO",
                "success": True,
                "note": (
                    f"Mention that you attached the short walkthrough video file (missed_call_workflow_demo.webm) we recorded "
                    f"for a local restoration business to show how missed calls trigger the address/photo text and crew alert—keep it warm, "
                    f"brief, and zero-pressure for {company or 'their team'}."
                ),
                "attachment": attachment,
            }

        return {"action": "ATTACH_DEMO_VIDEO", "success": False, "note": "", "attachment": None}

    def build_custom_intake_mockup(self, lead: Dict[str, Any]) -> Dict[str, Any]:
        """Generates a self-contained campaign-aware HTML preview branded for the prospect's company."""
        from core.campaign_profile import resolve_profile_for_lead
        prof = resolve_profile_for_lead(lead)
        company = (lead.get("company_name") or ("Your Team" if not prof["is_restoration"] else "Your Restoration Team")).strip()
        city = (lead.get("location") or "Your Area").strip()
        phone = (lead.get("phone") or "").strip() or "(Primary Contact Line)"
        slug = _safe_slug(company, f"lead-{lead.get('id', 'preview')}")
        esc_co = html.escape(company)
        esc_city = html.escape(city)
        esc_phone = html.escape(phone)

        if not prof["is_restoration"]:
            esc_offer = html.escape(prof["offer"])
            esc_icp = html.escape(prof["icp"])
            esc_sender = html.escape(prof["sender_name"])
            if prof["is_job_search"]:
                title_lbl = f"{esc_co} &mdash; Technical Portfolio &amp; Fit Snapshot ({esc_sender})"
                h1_lbl = f"Relevant Systems &amp; Fit for {esc_co}"
                sub_lbl = f"Prepared by {esc_sender} &middot; {esc_offer}"
                left_card = f"<h2>Focus Area</h2><p class='muted'>{esc_icp}</p><div class='sms'><strong>Core Background:</strong><br>{esc_offer}</div>"
                right_card = f"<h2>Suggested Trial / Discussion Scope</h2><p class='muted'>Zero recruiting friction: happy to share repository links or tackle a scoped starter ticket for {esc_co}.</p>"
                note = f"Prepared a tailored HTML fit snapshot ({slug}_workflow_preview.html) for {company} summarizing relevant engineering work."
            else:
                title_lbl = f"{esc_co} &mdash; Tailored Workflow Preview"
                h1_lbl = f"Custom Workflow Preview: {esc_co}"
                sub_lbl = f"{esc_city} &middot; ICP Focus: {esc_icp}"
                left_card = f"<h2>Scope &amp; Offer</h2><div class='sms'><strong>Tailored Focus:</strong><br>{esc_offer}</div>"
                right_card = f"<h2>Expected Outcome</h2><p class='muted'>Designed for {esc_co} with minimal staff overhead and clear measurable handoff.</p>"
                note = f"Prepared a custom branded workflow preview ({slug}_workflow_preview.html) tailored to {company} around {prof['offer']}."
            generic_html = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title_lbl}</title>
<style>body{{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:#0b1120;color:#e2e8f0;padding:24px 16px;line-height:1.5}}.wrap{{max-width:780px;margin:0 auto;display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:20px}}.card{{background:#111827;border:1px solid #1e293b;border-radius:18px;padding:22px}}h1{{font-size:20px;margin:10px 0 4px;color:#fff}}h2{{font-size:16px;margin:0 0 10px;color:#fff}}.muted{{color:#94a3b8;font-size:13px}}.sms{{background:#0f172a;border:1px solid #1e3a8a;border-radius:12px;padding:14px;font-size:13px;color:#dbeafe}}.footer{{max-width:780px;margin:18px auto 0;text-align:center;color:#64748b;font-size:12px}}</style>
</head><body>
<div class="wrap"><div class="card"><h1>{h1_lbl}</h1><p class="muted">{sub_lbl}</p>{left_card}</div><div class="card">{right_card}</div></div>
<div class="footer">Prepared specifically for {esc_co} by {esc_sender}.</div></body></html>"""
            out_path = self._get_assets_dir() / f"{slug}_workflow_preview.html"
            out_path.write_text(generic_html, encoding="utf-8")
            return {
                "action": "BUILD_CUSTOM_INTAKE_MOCKUP",
                "success": True,
                "note": note,
                "attachment": {"path": str(out_path), "filename": f"{slug}_workflow_preview.html", "mime_type": "text/html"},
            }

        self._register_live_intake_client(slug, company, city, phone)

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

        portal_base = (getattr(settings, "PORTAL_PREVIEW_BASE_URL", "") or "").strip().rstrip("/")
        pub_base = (settings.PUBLIC_BASE_URL or "").strip().rstrip("/")
        demo_num = (getattr(settings, "DEMO_CALL_NUMBER", "") or "").strip()
        call_bit = f" Live test number to dial and experience it on your phone: {demo_num}." if demo_num else ""
        if _is_public_url(portal_base):
            act_qs = urlencode({"company": company, "city": city})
            note = f"LIVE INTERACTIVE LINK FIRST — Prepared a working mobile intake system you can tap and test right now for {company}: {portal_base}/?{act_qs}.{call_bit} (Plus attached interactive HTML preview.)"
        elif _is_public_url(pub_base):
            act_qs = urlencode({"company": company, "city": city})
            note = f"LIVE INTERACTIVE LINK FIRST — Prepared a custom branded 1-tap intake & trial activation link for {company} at {pub_base}/activate/{slug}?{act_qs}.{call_bit} (Plus attached interactive HTML preview.)"
        else:
            note = f"Prepared and attached a custom interactive HTML preview built specifically for {company} ({out_path.name}) so they can open it in any browser and see what homeowners and their dispatch tech see.{call_bit}"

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
        """Inspects the prospect's real website for observable conversion, mobile, or intake signals."""
        from core.campaign_profile import resolve_profile_for_lead
        prof = resolve_profile_for_lead(lead)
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

        if prof["is_restoration"]:
            findings = [
                f"Site {website} responded in {observed['load_seconds']}s ({'HTTPS' if website.startswith('https://') else 'HTTP'}).",
                f"Mobile viewport meta tag: {'Present' if observed['has_viewport'] else 'Missing'}; clickable click-to-call (tel:) links found: {observed['tel_links']}.",
                f"Standard HTML forms found: {observed['form_count']}; interactive emergency photo-upload step on missed calls: {'Present' if observed['has_photo_upload_flow'] else 'Not detected'}.",
                f"24/7 emergency messaging visible on homepage: {'Yes' if observed['has_after_hours_copy'] else 'Not clearly visible'}.",
            ]
            takeaway_html = "Without touching your existing site or main phone number, missed/overflow callers automatically receive a ~15-second SMS with a 1-tap photo &amp; address capture link so your on-call tech receives complete job context immediately instead of losing unreturned form/voicemail leads."
        else:
            findings = [
                f"Site {website} responded in {observed['load_seconds']}s ({'HTTPS' if website.startswith('https://') else 'HTTP'}).",
                f"Mobile viewport meta tag: {'Present' if observed['has_viewport'] else 'Missing'}; contact/call links found: {observed['tel_links']}.",
                f"Interactive web forms detected: {observed['form_count']}.",
            ]
            takeaway_html = f"Observed public site footprint for {html.escape(company)} aligned with campaign focus: {html.escape(prof['offer'])}."

        esc_co = html.escape(company)
        esc_url = html.escape(website)
        list_items = "".join(f"<li>{html.escape(item)}</li>" for item in findings)
        audit_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Live Site Check — {esc_co}</title>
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
    <h1>Live Site Check: {esc_co}</h1>
    <div class="sub">Checked directly on {esc_url}</div>
    <ul>{list_items}</ul>
    <div class="rec">
      <strong>Practical Takeaway:</strong> {takeaway_html}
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
        """Creates a campaign-aware printable HTML summary tailored to the prospect."""
        from core.campaign_profile import resolve_profile_for_lead
        prof = resolve_profile_for_lead(lead)
        company = (lead.get("company_name") or "Your Team").strip()
        city = (lead.get("location") or "Global").strip()
        slug = _safe_slug(company, f"lead-{lead.get('id', 'brief')}")
        esc_co = html.escape(company)
        esc_city = html.escape(city)

        if not prof["is_restoration"]:
            esc_offer = html.escape(prof["offer"])
            esc_icp = html.escape(prof["icp"])
            esc_sender = html.escape(prof["sender_name"])
            brief_title = f"Profile &amp; Work Overview — {esc_co}" if prof["is_job_search"] else f"Brief Workflow Overview — {esc_co}"
            brief_html = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{brief_title}</title>
<style>body{{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:#f8fafc;color:#0f172a;padding:28px 16px;line-height:1.6}}.sheet{{max-width:700px;margin:0 auto;background:#fff;border:1px solid #cbd5e1;border-radius:14px;padding:28px}}h1{{margin:0 0 6px;font-size:22px}}h2{{margin:0 0 6px;font-size:15px;color:#1e40af;text-transform:uppercase;letter-spacing:0.03em}}.sub{{color:#475569;font-size:13px;margin-bottom:20px;border-bottom:1px solid #e2e8f0;padding-bottom:12px}}.section{{margin-bottom:16px}}</style>
</head><body><div class="sheet">
<h1>{brief_title}</h1>
<div class="sub">Prepared for {esc_co} ({esc_city}) &middot; By {esc_sender}</div>
<div class="section"><h2>Focus</h2><p>{esc_offer}</p></div>
<div class="section"><h2>Target Fit</h2><p>{esc_icp}</p></div>
</div></body></html>"""
            out_path = self._get_assets_dir() / f"{slug}_overview.html"
            out_path.write_text(brief_html, encoding="utf-8")
            return {
                "action": "CREATE_ONEPAGER_WORKFLOW_BRIEF",
                "success": True,
                "note": f"Attached a concise 1-page overview ({out_path.name}) tailored for {company}.",
                "attachment": {"path": str(out_path), "filename": f"{slug}_overview.html", "mime_type": "text/html"},
            }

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

