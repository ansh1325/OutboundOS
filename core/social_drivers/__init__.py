from typing import Any, Dict, List


class BaseSocialDriver:
    """Uniform interface across social platform automation & assisted fallback drivers."""

    platform: str = "generic"
    login_url: str = "https://example.com"

    def get_login_url(self) -> str:
        return self.login_url

    async def warm_profile(self, account: Dict[str, Any], lead: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": False, "assisted_required": True, "reason": "driver_not_implemented"}

    async def send_dm(self, account: Dict[str, Any], lead: Dict[str, Any], message_body: str) -> Dict[str, Any]:
        return {"ok": False, "assisted_required": True, "reason": "driver_not_implemented"}

    async def fetch_inbox_replies(self, account: Dict[str, Any], limit: int = 10) -> List[Dict[str, Any]]:
        return []


def get_driver_for_platform(platform: str) -> BaseSocialDriver:
    from core.social_pool import normalize_platform
    from core.social_drivers.x_driver import XSocialDriver
    from core.social_drivers.instagram_driver import InstagramSocialDriver
    from core.social_drivers.linkedin_driver import LinkedInSocialDriver
    from core.social_drivers.other_drivers import FacebookPageDriver, RedditSocialDriver, AssistedOnlyDriver

    plat = normalize_platform(platform)
    if plat == "twitter":
        return XSocialDriver()
    if plat == "instagram":
        return InstagramSocialDriver()
    if plat == "linkedin":
        return LinkedInSocialDriver()
    if plat == "facebook_page":
        return FacebookPageDriver()
    if plat == "reddit":
        return RedditSocialDriver()
    return AssistedOnlyDriver(plat)
