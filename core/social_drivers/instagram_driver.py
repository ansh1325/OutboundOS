from typing import Any, Dict, List
from core.human_browser import human_browser
from core.social_drivers import BaseSocialDriver


class InstagramSocialDriver(BaseSocialDriver):
    platform = "instagram"
    login_url = "https://www.instagram.com/accounts/login/"

    async def warm_profile(self, account: Dict[str, Any], lead: Dict[str, Any]) -> Dict[str, Any]:
        sess_dir = (account.get("session_dir") or "").strip()
        target_url = (lead.get("profile_url") or "").strip()
        if not sess_dir or not target_url:
            return {"ok": False, "assisted_required": True, "reason": "missing_session_or_url"}

        async with human_browser.acquire_context(sess_dir, headless=False) as (_ctx, page):
            await page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
            await human_browser.human_dwell(2.2, 4.5)
            chk = await human_browser.detect_platform_block_or_checkpoint(page, self.platform)
            if chk:
                return {"ok": False, "needs_attention": True, "reason": chk}

            await human_browser.human_scroll(page, steps=2)
            # Visit first grid post and like once naturally
            liked = False
            try:
                post_link = page.locator("article a[href*='/p/'], main a[href*='/p/']").first
                if await post_link.count():
                    await post_link.click()
                    await human_browser.human_dwell(2.0, 3.8)
                    like_svg = page.locator("svg[aria-label='Like']").first
                    if await like_svg.count():
                        await like_svg.click()
                        liked = True
                        await human_browser.human_dwell(1.2, 2.5)
            except Exception:
                pass
            return {"ok": True, "action": "warm_profile_like" if liked else "warm_profile_visit"}

    async def send_dm(self, account: Dict[str, Any], lead: Dict[str, Any], message_body: str) -> Dict[str, Any]:
        sess_dir = (account.get("session_dir") or "").strip()
        target_url = (lead.get("profile_url") or "").strip()
        if not sess_dir or not target_url:
            return {"ok": False, "assisted_required": True, "reason": "missing_session_or_url"}

        async with human_browser.acquire_context(sess_dir, headless=False) as (_ctx, page):
            await page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
            await human_browser.human_dwell(2.5, 4.5)
            chk = await human_browser.detect_platform_block_or_checkpoint(page, self.platform)
            if chk:
                return {"ok": False, "needs_attention": True, "reason": chk}

            msg_btn = page.locator("div[role='button']:has-text('Message'), button:has-text('Message')").first
            if not await msg_btn.count():
                return {"ok": False, "dm_unavailable": True, "assisted_required": True, "reason": "ig_message_button_unavailable"}

            await msg_btn.click()
            await human_browser.human_dwell(2.0, 4.0)
            chk2 = await human_browser.detect_platform_block_or_checkpoint(page, self.platform)
            if chk2:
                return {"ok": False, "needs_attention": True, "reason": chk2}

            box = page.locator("div[role='textbox'][contenteditable='true'], textarea[placeholder*='Message']").first
            if not await box.count():
                return {"ok": False, "assisted_required": True, "reason": "ig_dm_box_not_found"}

            await human_browser.human_type(box, message_body)
            await human_browser.human_dwell(0.9, 2.0)
            await box.press("Enter")
            await human_browser.human_dwell(1.8, 3.2)
            return {"ok": True, "action": "dm"}

    async def fetch_inbox_replies(self, account: Dict[str, Any], limit: int = 10) -> List[Dict[str, Any]]:
        sess_dir = (account.get("session_dir") or "").strip()
        if not sess_dir:
            return []
        found: List[Dict[str, Any]] = []
        async with human_browser.acquire_context(sess_dir, headless=False) as (_ctx, page):
            await page.goto("https://www.instagram.com/direct/inbox/", wait_until="domcontentloaded", timeout=25000)
            await human_browser.human_dwell(2.5, 4.5)
            if await human_browser.detect_platform_block_or_checkpoint(page, self.platform):
                return []
            items = page.locator("div[role='listitem']")
            n = min(limit, await items.count())
            for idx in range(n):
                txt = (await items.nth(idx).inner_text(timeout=2000) or "").strip()
                if txt:
                    found.append({"platform": self.platform, "snippet": txt[:300]})
        return found
