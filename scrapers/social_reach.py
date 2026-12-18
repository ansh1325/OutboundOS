import re
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
from urllib.parse import urljoin


def extract_social_profiles_from_html(html_src: str, base_url: str = "") -> Dict[str, str]:
    """Extracts verified LinkedIn, X/Twitter, Instagram, Facebook, and YouTube URLs directly from site HTML."""
    profiles = {
        "linkedin": "",
        "instagram": "",
        "facebook": "",
        "twitter": "",
        "youtube": "",
    }
    if not html_src:
        return profiles

    raw_links = re.findall(r'href=["\'](https?://[^"\'\s<>]+)["\']', html_src, re.IGNORECASE)
    if base_url:
        for rel in re.findall(r'href=["\'](/[^"\'\s<>]+)["\']', html_src, re.IGNORECASE):
            if any(s in rel.lower() for s in ("linkedin.com", "twitter.com", "x.com", "instagram.com", "facebook.com")):
                raw_links.append(urljoin(base_url, rel))

    for link in raw_links:
        l_clean = link.split("?")[0].rstrip("/").strip()
        l_low = l_clean.lower()
        if ("linkedin.com/company/" in l_low or "linkedin.com/in/" in l_low) and not profiles["linkedin"]:
            profiles["linkedin"] = l_clean
        elif ("x.com/" in l_low or "twitter.com/" in l_low) and not any(
            skip in l_low for skip in ("/intent/", "/share", "/search", "/i/", "/home", "/hashtag")
        ) and not profiles["twitter"]:
            profiles["twitter"] = l_clean
        elif "instagram.com/" in l_low and not any(skip in l_low for skip in ("/p/", "/explore/", "/reels/")) and not profiles["instagram"]:
            profiles["instagram"] = l_clean
        elif "facebook.com/" in l_low and not any(skip in l_low for skip in ("/sharer", "/plugins", "/tr", "/events")) and not profiles["facebook"]:
            profiles["facebook"] = l_clean
        elif ("youtube.com/" in l_low or "youtu.be/" in l_low) and "/watch" not in l_low and not profiles["youtube"]:
            profiles["youtube"] = l_clean

    return profiles


def detect_website_recency(html_src: str, text: str = "", current_year: Optional[int] = None) -> Dict[str, Any]:
    """
    Scores website/content freshness (Nick Saraev 30-90d activity principle):
    - Rewards explicit recent timestamps (2025/2026 articles, modified_time, 24/7 dispatch)
    - Flags visibly abandoned sites (e.g. old copyright years with zero recent date markers)
    """
    yr = int(current_year or datetime.now(timezone.utc).year)
    blob = f"{html_src[:40000]} {text[:4000]}".lower()

    recent_years = {str(yr), str(yr - 1)}
    meta_dates = re.findall(r'(?:datetime|published_time|modified_time|datemodified|datepublished)["\':=\s>]+(20\d{2}-\d{2}-\d{2})', blob)
    recent_90d = False
    now_dt = datetime.now(timezone.utc).date()
    for d_str in meta_dates:
        try:
            d_obj = datetime.strptime(d_str, "%Y-%m-%d").date()
            if abs((now_dt - d_obj).days) <= 95:
                recent_90d = True
                break
        except Exception:
            continue

    has_current_year = any(y in blob for y in recent_years)
    copy_years = [int(y) for y in re.findall(r"(?:copyright|©)\s*(20\d{2})", blob)]
    stale_only = bool(copy_years and max(copy_years) <= yr - 3 and not recent_90d and str(yr) not in blob and str(yr - 1) not in blob)

    recency_bonus = 0
    signal = ""
    if recent_90d:
        recency_bonus = 10
        signal = "Verified 90-day live site activity"
    elif any(tok in blob for tok in (f"copyright {yr}", f"© {yr}", f"©{yr}")) or str(yr) in blob:
        recency_bonus = 6
        signal = f"Active {yr} web presence"
    elif has_current_year:
        recency_bonus = 3
        signal = f"Active {yr - 1}/{yr} presence"
    elif stale_only:
        recency_bonus = -10
        signal = f"Stale footer copyright ({max(copy_years)})"

    return {
        "active_90d": recent_90d or (str(yr) in blob),
        "stale_site": stale_only,
        "recency_score_delta": recency_bonus,
        "recency_signal": signal,
    }


def inspect_social_reach(
    company_name: str,
    website: str = "",
    external_links: Optional[List[str]] = None,
    page_text: str = "",
    html_src: str = "",
) -> Dict[str, Any]:
    """
    Inspects genuine multi-channel footprint (LinkedIn, X/Twitter, Instagram, Facebook, YouTube)
    strictly from verified website links and metadata without fabricating profiles.
    """
    profiles = extract_social_profiles_from_html(html_src, base_url=website) if html_src else {
        "linkedin": "",
        "instagram": "",
        "facebook": "",
        "twitter": "",
        "youtube": "",
    }
    links = external_links or []

    for link in links:
        l_lower = (link or "").lower()
        if ("linkedin.com/company/" in l_lower or "linkedin.com/in/" in l_lower) and not profiles["linkedin"]:
            profiles["linkedin"] = link
        elif "instagram.com/" in l_lower and not any(skip in l_lower for skip in ["/p/", "/explore/", "/reels/"]) and not profiles["instagram"]:
            profiles["instagram"] = link
        elif "facebook.com/" in l_lower and not any(skip in l_lower for skip in ["/sharer", "/plugins", "/tr"]) and not profiles["facebook"]:
            profiles["facebook"] = link
        elif ("twitter.com/" in l_lower or "x.com/" in l_lower) and "/intent/" not in l_lower and not profiles["twitter"]:
            profiles["twitter"] = link
        elif ("youtube.com/" in l_lower or "youtu.be/" in l_lower) and "/watch" not in l_lower and not profiles["youtube"]:
            profiles["youtube"] = link

    active_channels = [k for k, v in profiles.items() if v]
    reach_score = min(100, len(active_channels) * 25)

    return {
        "profiles": profiles,
        "active_channels": active_channels,
        "reach_score": reach_score,
        "has_active_social_links": len(active_channels) > 0,
        "channel_summary": f"{len(active_channels)} verified social channel(s) detected: {', '.join(active_channels) if active_channels else 'None detected directly on site'}",
    }
