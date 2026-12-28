from typing import Any, Dict, List
from core.human_browser import human_browser
from core.social_drivers import BaseSocialDriver


class LinkedInSocialDriver(BaseSocialDriver):
    platform = "linkedin"
    login_url = "https://www.linkedin.com/login"

    async def warm_profile(self, account: Dict[str, Any], lead: Dict[str, Any]) -> Dict[str, Any]:
        sess_dir = (account.get("session_dir") or "").strip()
        target_url = (lead.get("profile_url") or "").strip()
        if not sess_dir or not target_url:
            return {"ok": False, "assisted_required": True, "reason": "missing_session_or_url"}

        async with human_browser.acquire_context(sess_dir, headless=False) as (_ctx, page):
            await page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
            await human_browser.human_dwell(2.5, 5.0)
            chk = await human_browser.detect_platform_block_or_checkpoint(page, self.platform)
            if chk:
                return {"ok": False, "needs_attention": True, "reason": chk}

            await human_browser.human_scroll(page, steps=3)
            return {"ok": True, "action": "warm_profile_visit"}

    async def send_dm(self, account: Dict[str, Any], lead: Dict[str, Any], message_body: str) -> Dict[str, Any]:
        sess_dir = (account.get("session_dir") or "").strip()
        target_url = (lead.get("profile_url") or "").strip()
        if not sess_dir or not target_url:
            return {"ok": False, "assisted_required": True, "reason": "missing_session_or_url"}

        async with human_browser.acquire_context(sess_dir, headless=False) as (_ctx, page):
            await page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
            await human_browser.human_dwell(2.5, 4.8)
            chk = await human_browser.detect_platform_block_or_checkpoint(page, self.platform)
            if chk:
                return {"ok": False, "needs_attention": True, "reason": chk}

            # If already connected / direct message open
            if int(lead.get("is_connected") or 0) == 1:
                msg_btn = page.locator("main button:has-text('Message')").first
                if await msg_btn.count():
                    await msg_btn.click()
                    await human_browser.human_dwell(1.5, 3.0)
                    box = page.locator("div.msg-form__contenteditable[contenteditable='true']").first
                    if await box.count():
                        await human_browser.human_type(box, message_body)
                        send_btn = page.locator("button.msg-form__send-button").first
                        if await send_btn.count():
                            await send_btn.click()
                            await human_browser.human_dwell(1.5, 3.0)
                            return {"ok": True, "action": "dm"}

            # Unconnected profile: Connect -> Add a note (<= 275 chars)
            conn_btn = page.locator("main button:has-text('Connect')").first
            if not await conn_btn.count():
                return {"ok": False, "assisted_required": True, "reason": "linkedin_connect_or_message_manual"}

            await conn_btn.click()
            await human_browser.human_dwell(1.2, 2.5)
            add_note_btn = page.locator("button:has-text('Add a note')").first
            if await add_note_btn.count():
                await add_note_btn.click()
                await human_browser.human_dwell(1.0, 2.0)
                note_box = page.locator("textarea[name='message']").first
                if await note_box.count():
                    await human_browser.human_type(note_box, message_body[:275])
                    send_inv = page.locator("button:has-text('Send')").first
                    if await send_inv.count():
                        await send_inv.click()
                        await human_browser.human_dwell(1.5, 3.0)
                        return {"ok": True, "action": "connect_note"}

            return {"ok": False, "assisted_required": True, "reason": "linkedin_note_modal_not_matched"}

    async def fetch_inbox_replies(self, account: Dict[str, Any], limit: int = 10) -> List[Dict[str, Any]]:
        sess_dir = (account.get("session_dir") or "").strip()
        if not sess_dir:
            return []
        found: List[Dict[str, Any]] = []
        async with human_browser.acquire_context(sess_dir, headless=False) as (_ctx, page):
            await page.goto("https://www.linkedin.com/messaging/", wait_until="domcontentloaded", timeout=25000)
            await human_browser.human_dwell(2.5, 4.0)
            if await human_browser.detect_platform_block_or_checkpoint(page, self.platform):
                return []
            items = page.locator("li.msg-conversation-listitem")
            n = min(limit, await items.count())
            for idx in range(n):
                txt = (await items.nth(idx).inner_text(timeout=2000) or "").strip()
                if txt:
                    found.append({"platform": self.platform, "snippet": txt[:300]})
        return found
