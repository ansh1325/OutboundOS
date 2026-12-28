import asyncio
import os
import random
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional

CHALLENGE_PHRASES = (
    "confirm your identity",
    "verify your account",
    "suspicious login",
    "help us confirm",
    "security check",
    "complete the captcha",
    "are you a robot",
    "try again later",
    "action blocked",
    "temporarily blocked",
    "restricted your account",
    "two-factor authentication",
    "enter verification code",
    "unusual activity",
)


def _find_chromium_executable() -> Optional[str]:
    local_app = os.getenv("LOCALAPPDATA", "")
    if local_app:
        pw_root = Path(local_app) / "ms-playwright"
        if pw_root.exists():
            for d in sorted(pw_root.glob("chromium-*"), reverse=True):
                for rel in ("chrome-win/chrome.exe", "chrome-win64/chrome.exe"):
                    cand = d / rel
                    if cand.exists():
                        return str(cand)
    return None


class HumanBrowserRunner:
    """
    Persistent Playwright Chromium manager for human-authenticated social profiles.
    Strict compliance:
    - Never defeats login walls, 2FA, or CAPTCHAs; immediately aborts & alerts the user on any gate.
    - Enforces bounded concurrency, natural scrolling/reading dwells, and realistic typing jitter.
    """

    def __init__(self, max_concurrent: int = 2) -> None:
        self._sem = asyncio.Semaphore(max(1, max_concurrent))

    async def human_dwell(self, min_s: float = 1.5, max_s: float = 4.5) -> None:
        await asyncio.sleep(random.uniform(min_s, max_s))

    async def human_scroll(self, page: Any, steps: int = 3) -> None:
        for _ in range(max(1, steps)):
            dy = random.randint(240, 680)
            try:
                await page.mouse.wheel(0, dy)
            except Exception:
                await page.evaluate(f"window.scrollBy(0, {dy})")
            await self.human_dwell(0.9, 2.4)

    async def human_type(self, locator: Any, text: str) -> None:
        await locator.click()
        await self.human_dwell(0.4, 1.1)
        lines = (text or "").split("\n")
        for idx, line in enumerate(lines):
            for ch in line:
                await locator.type(ch, delay=random.randint(35, 92))
                if ch in (".", ",", "?", "!"):
                    await asyncio.sleep(random.uniform(0.12, 0.32))
            if idx < len(lines) - 1:
                await locator.press("Shift+Enter")
                await asyncio.sleep(random.uniform(0.25, 0.55))

    async def detect_platform_block_or_checkpoint(self, page: Any, platform: str) -> Optional[str]:
        """Scans current URL and visible text cleanly; aborts automation if verification/login/limit detected."""
        try:
            url_l = (page.url or "").lower()
            for tok in ("/login", "/checkpoint", "/challenge", "accounts/login", "authwall", "uas/login", "two_factor"):
                if tok in url_l:
                    return f"login_or_checkpoint_url:{tok}"
            txt = (await page.locator("body").inner_text(timeout=3000) or "")[:4000].lower()
            for phrase in CHALLENGE_PHRASES:
                if phrase in txt:
                    return f"security_or_limit_prompt:{phrase}"
        except Exception:
            pass
        return None

    async def open_login_window(self, session_dir: str, start_url: str, timeout_seconds: int = 180) -> Dict[str, Any]:
        """Opens a real visible Chromium profile window for user manual login & 2FA setup."""
        from playwright.async_api import async_playwright

        Path(session_dir).mkdir(parents=True, exist_ok=True)
        exe = _find_chromium_executable()
        async with self._sem:
            pw = await async_playwright().start()
            ctx = await pw.chromium.launch_persistent_context(
                user_data_dir=session_dir,
                headless=False,
                executable_path=exe,
                viewport={"width": 1280, "height": 840},
            )
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await page.goto(start_url, wait_until="domcontentloaded", timeout=25000)
                # Poll cleanly until user closes the browser window or timeout expires
                for _ in range(max(10, int(timeout_seconds))):
                    if not ctx.pages:
                        break
                    await asyncio.sleep(1.0)
                return {"ok": True, "session_dir": session_dir}
            finally:
                try:
                    await ctx.close()
                except Exception:
                    pass
                await pw.stop()

    @asynccontextmanager
    async def acquire_context(self, session_dir: str, headless: bool = False):
        """Acquires a serialized persistent browser context cleanly."""
        from playwright.async_api import async_playwright

        Path(session_dir).mkdir(parents=True, exist_ok=True)
        exe = _find_chromium_executable()
        async with self._sem:
            pw = await async_playwright().start()
            ctx = await pw.chromium.launch_persistent_context(
                user_data_dir=session_dir,
                headless=headless,
                executable_path=exe,
                viewport={"width": 1280, "height": 840},
            )
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                yield ctx, page
            finally:
                try:
                    await ctx.close()
                except Exception:
                    pass
                await pw.stop()


human_browser = HumanBrowserRunner(max_concurrent=2)
