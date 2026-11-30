import re
from typing import Dict, Any, List, Optional

def inspect_social_reach(
    company_name: str, 
    website: str = "", 
    external_links: Optional[List[str]] = None,
    page_text: str = ""
) -> Dict[str, Any]:
    """
    Leverages Agent-Reach discovery logic to inspect genuine multi-channel footprint:
    - Extracts verified LinkedIn, Instagram, Facebook, Twitter/X, and YouTube profiles from real site links
    - Calculates a Reachability Score based on active channels
    - Avoids fabricated links
    """
    links = external_links or []
    full_text = (page_text or "") + " " + " ".join(links)
    
    profiles = {
        "linkedin": "",
        "instagram": "",
        "facebook": "",
        "twitter": "",
        "youtube": ""
    }

    # Extract real social profiles from links and text
    for link in links:
        l_lower = link.lower()
        if "linkedin.com/company/" in l_lower or "linkedin.com/in/" in l_lower:
            if not profiles["linkedin"]:
                profiles["linkedin"] = link
        elif "instagram.com/" in l_lower and not any(skip in l_lower for skip in ["/p/", "/explore/", "/reels/"]):
            if not profiles["instagram"]:
                profiles["instagram"] = link
        elif "facebook.com/" in l_lower and not any(skip in l_lower for skip in ["/sharer", "/plugins", "/tr"]):
            if not profiles["facebook"]:
                profiles["facebook"] = link
        elif ("twitter.com/" in l_lower or "x.com/" in l_lower) and "/intent/" not in l_lower:
            if not profiles["twitter"]:
                profiles["twitter"] = link
        elif ("youtube.com/" in l_lower or "youtu.be/" in l_lower) and "/watch" not in l_lower:
            if not profiles["youtube"]:
                profiles["youtube"] = link

    # Calculate active channel count
    active_channels = [k for k, v in profiles.items() if v]
    reach_score = min(100, len(active_channels) * 25)

    return {
        "profiles": profiles,
        "active_channels": active_channels,
        "reach_score": reach_score,
        "has_active_social_links": len(active_channels) > 0,
        "channel_summary": f"{len(active_channels)} verified social channel(s) detected: {', '.join(active_channels) if active_channels else 'None detected directly on site'}"
    }
