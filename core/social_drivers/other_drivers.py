from typing import Any, Dict
from core.social_drivers import BaseSocialDriver


class FacebookPageDriver(BaseSocialDriver):
    """
    Facebook Page Messaging Driver:
    Per Meta policy, Pages CANNOT initiate unsolicited cold DMs.
    Only handles private replies to commenters (7d) or replies inside 24h inbound windows,
    routing page discovery cleanly into the Assisted /social cockpit.
    """

    platform = "facebook_page"
    login_url = "https://www.facebook.com/"

    async def warm_profile(self, account: Dict[str, Any], lead: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": False, "assisted_required": True, "reason": "fb_page_assisted_comment_funnel"}

    async def send_dm(self, account: Dict[str, Any], lead: Dict[str, Any], message_body: str) -> Dict[str, Any]:
        return {
            "ok": False,
            "cold_dm_blocked": True,
            "assisted_required": True,
            "reason": "facebook_page_cold_dm_disallowed_by_meta_policy",
        }


class RedditSocialDriver(BaseSocialDriver):
    platform = "reddit"
    login_url = "https://www.reddit.com/login/"

    async def warm_profile(self, account: Dict[str, Any], lead: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": False, "assisted_required": True, "reason": "reddit_assisted_thread_reply"}

    async def send_dm(self, account: Dict[str, Any], lead: Dict[str, Any], message_body: str) -> Dict[str, Any]:
        return {"ok": False, "assisted_required": True, "reason": "reddit_assisted_queue_safe_mode"}


class AssistedOnlyDriver(BaseSocialDriver):
    def __init__(self, platform: str) -> None:
        self.platform = platform
        self.login_url = f"https://www.{platform}.com/"

    async def send_dm(self, account: Dict[str, Any], lead: Dict[str, Any], message_body: str) -> Dict[str, Any]:
        return {"ok": False, "assisted_required": True, "reason": f"{self.platform}_assisted_only"}
