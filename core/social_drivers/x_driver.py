from typing import Any, Dict, List
from core.human_browser import human_browser
from core.social_drivers import BaseSocialDriver


class XSocialDriver(BaseSocialDriver):
    platform = "twitter"
    login_url = "https://x.com/i/flow/login"

    async def warm_profile(self, account: Dict[str, Any], lead: Dict[str, Any]) -> Dict[str, Any]:
        sess_dir = (account.get("session_dir") or "").strip()
        target_url = (lead.get("profile_url") or "").strip()
        if not sess_dir or not target_url:
            return {"ok": False, "assisted_required": True, "reason": "missing_session_or_url"}

        async with human_browser.acquire_context(sess_dir, headless=False) as (_ctx, page):
            await page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
            await human_browser.human_dwell(2.0, 4.0)
            chk = await human_browser.detect_platform_block_or_checkpoint(page, self.platform)
            if chk:
                return {"ok": False, "needs_attention": True, "reason": chk}

            await human_browser.human_scroll(page, steps=2)
            recent_snippet = ""
            try:
                tweet_loc = page.locator("article [data-testid='tweetText']").first
                if await tweet_loc.count():
                    recent_snippet = (await tweet_loc.inner_text(timeout=2500) or "")[:240]
                like_btn = page.locator("article button[data-testid='like']").first
                if await like_btn.count():
                    await like_btn.click()
                    await human_browser.human_dwell(1.2, 2.5)
            except Exception:
                pass
            return {"ok": True, "action": "warm_profile_like", "recent_post_snippet": recent_snippet}

    async def send_dm(self, account: Dict[str, Any], lead: Dict[str, Any], message_body: str) -> Dict[str, Any]:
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

            await human_browser.human_scroll(page, steps=1)
            dm_btn = page.locator("button[data-testid='sendDMFromProfile']").first
            if not await dm_btn.count():
                return {"ok": False, "dm_unavailable": True, "assisted_required": True, "reason": "dm_closed_for_non_followers"}

            await dm_btn.click()
            await human_browser.human_dwell(1.5, 3.0)
            chk2 = await human_browser.detect_platform_block_or_checkpoint(page, self.platform)
            if chk2:
                return {"ok": False, "needs_attention": True, "reason": chk2}

            box = page.locator("[data-testid='dmComposerTextInput']").first
            if not await box.count():
                return {"ok": False, "assisted_required": True, "reason": "dm_composer_not_found"}

            await human_browser.human_type(box, message_body)
            await human_browser.human_dwell(0.8, 1.8)
            send_btn = page.locator("[data-testid='dmComposerSendButton']").first
            if not await send_btn.count():
                return {"ok": False, "assisted_required": True, "reason": "send_button_not_found"}
            await send_btn.click()
            await human_browser.human_dwell(1.5, 3.0)
            return {"ok": True, "action": "dm"}

    async def fetch_inbox_replies(self, account: Dict[str, Any], limit: int = 10) -> List[Dict[str, Any]]:
        sess_dir = (account.get("session_dir") or "").strip()
        if not sess_dir:
            return []
        found: List[Dict[str, Any]] = []
        async with human_browser.acquire_context(sess_dir, headless=False) as (_ctx, page):
            await page.goto("https://x.com/messages", wait_until="domcontentloaded", timeout=25000)
            await human_browser.human_dwell(2.5, 4.0)
            if await human_browser.detect_platform_block_or_checkpoint(page, self.platform):
                return []
            convos = page.locator("[data-testid='conversation']")
            n = min(limit, await convos.count())
            for idx in range(n):
                txt = (await convos.nth(idx).inner_text(timeout=2000) or "").strip()
                if txt:
                    found.append({"platform": self.platform, "snippet": txt[:300]})
        return found
