"""
AI Short-Form Content, Cross-Account Engagement & Comment-to-DM Engine
====================================================================
Multi-platform autonomous content factory embedded inside OutboundOS:
1. Generates vertical (9:16) Reel / YouTube Short / TikTok / X video scripts & captions.
2. Renders real multi-scene animated 9:16 GIF teasers using Pillow (zero external paid APIs).
3. Distributes content batches across up to 100+ isolated social accounts.
4. Coordinates safe cross-account engagement waves respecting social_pool daily/hourly caps.
5. Processes public comments + keyword Comment-to-DM triggers into social_leads & social_outreach.
6. Runs a closed-loop SecondBrainOS learner (`campaign_mode='social_content'`) that keeps winning
   hooks and prunes low-engagement angles based on views, comments, DM triggers, and conversions.
"""

from __future__ import annotations

import json
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image, ImageDraw, ImageFont

from config import settings
from core.llm_client import llm
from core.social_pool import normalize_platform, social_pool
from database import get_connection, is_social_lead_suppressed, resolve_campaign_id, upsert_social_lead


CONTENT_PLATFORMS = (
    "instagram",
    "youtube_shorts",
    "tiktok",
    "twitter",
    "linkedin",
    "facebook_page",
    "reddit",
    "skool",
)

NO_PRIVATE_DM_PLATFORMS = ("youtube_shorts",)

DEFAULT_HOOK_ANGLES = (
    "pain_demo",
    "live_proof_speed",
    "broken_competitor",
    "founder_breakdown",
    "before_after_audit",
)

PEER_COMMENT_TEMPLATES = (
    "Tested the instant demo link earlier — wild how clean the setup is.",
    "Silent lead leaks happen constantly right after site deploys, huge fix.",
    "Sending this breakdown to our ops team right now.",
    "Love that prospects can test it in under 25 seconds without booking a call.",
    "Most monitoring pings green while forms still fail — super practical angle.",
    "Clean workflow. Commenting {kw} to bookmark the walkthrough.",
)

OPT_OUT_TERMS = (
    "stop",
    "unsubscribe",
    "remove me",
    "do not message",
    "don't message",
    "leave me alone",
    "opt out",
)


def _normalize_content_platform(platform: str) -> str:
    p = (platform or "instagram").strip().lower()
    if p in ("yt", "youtube", "shorts", "youtube_short", "youtube_shorts"):
        return "youtube_shorts"
    if p in ("ig", "reels", "ig_reels"):
        return "instagram"
    if p in ("tt", "tik_tok"):
        return "tiktok"
    return normalize_platform(p)


def _get_social_media_root() -> Path:
    """Keeps rendered social video/GIF teasers isolated next to the active SQLite DB."""
    db_path = Path(settings.DATABASE_PATH).resolve()
    root = db_path.parent / "social_media"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_filename(name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9._-]+", "_", (name or "").strip())
    return clean.strip("._") or "reel_teaser.gif"


def _ensure_second_brain_table() -> None:
    """Guarantees second_brain_memory exists even on freshly initialized temp DBs."""
    conn = get_connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS second_brain_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                content TEXT NOT NULL,
                sample_quote TEXT,
                performance_score REAL DEFAULT 1.0,
                campaign_id INTEGER,
                campaign_mode TEXT DEFAULT 'missed_call_restoration',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        for col_sql in (
            "ALTER TABLE second_brain_memory ADD COLUMN campaign_id INTEGER",
            "ALTER TABLE second_brain_memory ADD COLUMN campaign_mode TEXT DEFAULT 'missed_call_restoration'",
        ):
            try:
                conn.execute(col_sql)
            except Exception:
                pass
        conn.commit()
    finally:
        conn.close()


def _wrap_lines(text: str, max_chars: int = 24, max_lines: int = 5) -> List[str]:
    words = re.sub(r"\s+", " ", (text or "").strip()).split()
    if not words:
        return [""]
    lines: List[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip() if cur else w
        if len(cand) <= max_chars:
            cur = cand
        else:
            if cur:
                lines.append(cur)
            cur = w[:max_chars]
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return lines[:max_lines]


def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = (
        ["C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
        if bold
        else ["C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    )
    for fp in candidates:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def render_vertical_teaser_gif(
    product_name: str,
    hook_line: str,
    scenes: List[str],
    trigger_keyword: str,
    platform: str,
    filename_stem: str = "",
) -> Dict[str, str]:
    """
    Renders a crisp 9:16 (540x960) 4-scene animated GIF Reel / Short teaser using Pillow.
    Returns {"filename": ..., "path": ..., "url": ...}.
    """
    media_root = _get_social_media_root()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    stem = _safe_filename(filename_stem or f"{platform}_{product_name}_{stamp}")
    if not stem.lower().endswith(".gif"):
        stem = f"{stem}.gif"
    out_path = media_root / stem

    width, height = 540, 960
    f_badge = _load_font(20, bold=True)
    f_title = _load_font(40, bold=True)
    f_body = _load_font(30, bold=False)
    f_cta = _load_font(32, bold=True)
    f_sub = _load_font(22, bold=False)

    kw = (trigger_keyword or "GUIDE").strip().upper()
    clean_scenes = [str(s).strip() for s in (scenes or []) if str(s).strip()]
    while len(clean_scenes) < 4:
        defaults = [
            hook_line or f"Why teams switch to {product_name}",
            "Manual outreach & silent errors quietly cost deals daily",
            "Run a live instant check in under 25 seconds — zero calls needed",
            f'Comment "{kw}" below for instant self-serve access',
        ]
        clean_scenes.append(defaults[len(clean_scenes)])

    palettes = [
        ((15, 23, 42), (168, 85, 247), "01 / HOOK"),
        ((17, 24, 39), (244, 63, 94), "02 / BOTTLENECK"),
        ((15, 23, 42), (16, 185, 129), "03 / LIVE PROOF"),
        ((24, 24, 37), (59, 130, 246), "04 / COMMENT-TO-DM"),
    ]

    frames: List[Image.Image] = []
    for idx in range(4):
        bg, accent, step_label = palettes[idx]
        img = Image.new("RGB", (width, height), color=bg)
        draw = ImageDraw.Draw(img)

        # Subtle vertical card framing & progress bars at top
        for bar_i in range(4):
            x0 = 36 + bar_i * 120
            x1 = x0 + 106
            bar_color = accent if bar_i <= idx else (51, 65, 85)
            draw.rounded_rectangle([x0, 34, x1, 44], radius=4, fill=bar_color)

        draw.rounded_rectangle([36, 72, 290, 114], radius=16, fill=accent)
        draw.text((54, 81), f"{platform.upper()[:14]} • {step_label}", fill=(255, 255, 255), font=f_badge)

        draw.text((40, 145), product_name[:28], fill=(148, 163, 184), font=f_sub)

        # Headline card
        draw.rounded_rectangle([32, 200, width - 32, 660], radius=28, fill=(30, 41, 59), outline=accent, width=3)
        headline = hook_line if idx == 0 else clean_scenes[idx]
        lines = _wrap_lines(headline, max_chars=21, max_lines=6)
        y = 250
        for ln in lines:
            draw.text((62, y), ln, fill=(248, 250, 252), font=f_title if idx == 0 else f_body)
            y += 56

        # Bottom CTA pill
        draw.rounded_rectangle([36, 720, width - 36, 860], radius=22, fill=(17, 24, 39), outline=accent, width=2)
        draw.text((60, 746), f'COMMENT "{kw}"', fill=accent, font=f_cta)
        draw.text((60, 798), "Get the instant self-serve proof link in DM", fill=(203, 213, 225), font=f_sub)

        frames.append(img.convert("P", palette=Image.ADAPTIVE))

    frames[0].save(
        out_path,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=[1700, 1900, 2000, 2300],
        loop=0,
        optimize=False,
    )
    return {
        "filename": stem,
        "path": str(out_path),
        "url": f"/api/social/content/media/{stem}",
    }


def _get_content_learnings(campaign_id: Optional[int] = None) -> Dict[str, List[str]]:
    _ensure_second_brain_table()
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT category, content
            FROM second_brain_memory
            WHERE campaign_mode = 'social_content'
              AND (campaign_id IS NULL OR campaign_id = ?)
            ORDER BY performance_score DESC, id DESC
            LIMIT 12
            """,
            (campaign_id,),
        ).fetchall()
    finally:
        conn.close()

    winners: List[str] = []
    pruned: List[str] = []
    for r in rows:
        cat = (r["category"] or "").lower()
        txt = (r["content"] or "").strip()
        if not txt:
            continue
        if cat == "winning_hook":
            winners.append(txt)
        elif cat == "pruned_pattern":
            pruned.append(txt)
    return {"winners": winners[:4], "pruned": pruned[:4]}


async def _generate_script_with_llm(
    product_name: str,
    offer_summary: str,
    target_audience: str,
    platform: str,
    hook_angle: str,
    trigger_keyword: str,
    learnings: Dict[str, List[str]],
) -> Dict[str, Any]:
    kw = (trigger_keyword or "GUIDE").strip().upper()
    winners_txt = "; ".join(learnings.get("winners") or []) or "None yet — test bold pain contrast"
    pruned_txt = "; ".join(learnings.get("pruned") or []) or "None"

    prompt = f"""
Create one high-converting short-form vertical video script (Reel / YouTube Short / TikTok / X clip).

Product: {product_name}
Offer: {offer_summary}
Target Audience: {target_audience}
Platform: {platform}
Hook Angle: {hook_angle}
Comment Trigger Keyword: {kw}
Winning Past Hooks (reuse principles): {winners_txt}
Weak Patterns to Avoid: {pruned_txt}

Rules:
- Spoken length <= 30 seconds, punchy conversational sentences, zero buzzword fluff ("game-changer", "revolutionize").
- Scene 1 opens immediately on a relatable pain or concrete proof hook in under 12 words.
- Final beat gives a crisp Comment-to-DM CTA: Comment "{kw}" and I'll send the live instant check link.

Return valid JSON with EXACT keys:
- "hook_line": string (<= 85 chars)
- "scenes": list of 4 short strings (<= 95 chars each)
- "voiceover_script": string (<= 450 chars)
- "caption": string (<= 280 chars)
- "hashtags": string (3 to 5 relevant hashtags)
"""
    sys_prompt = "You write crisp, direct short-form B2B SaaS Reels and YouTube Shorts scripts. Return valid JSON."

    try:
        res = await llm.generate_json(prompt, sys_prompt, priority="normal")
        if isinstance(res, dict) and res.get("hook_line"):
            scenes = res.get("scenes") if isinstance(res.get("scenes"), list) else []
            return {
                "hook_line": str(res.get("hook_line"))[:140],
                "scenes": [str(s)[:120] for s in scenes[:4]],
                "voiceover_script": str(res.get("voiceover_script") or "")[:600],
                "caption": str(res.get("caption") or "")[:400],
                "hashtags": str(res.get("hashtags") or "#SaaS #Automation #AI")[:140],
            }
    except Exception:
        pass

    fallback_hooks = {
        "pain_demo": f"{target_audience}: silent form drops cost leads daily",
        "live_proof_speed": f"Test your {product_name} workflow in 25 seconds — no calls",
        "broken_competitor": "Ping says 200 OK while checkout still leaks leads",
        "founder_breakdown": f"How {product_name} automates lead capture 24/7",
        "before_after_audit": "Before vs After: instant proof instead of blind guesswork",
    }
    hook = fallback_hooks.get(hook_angle, f"{product_name}: automate what leaks conversions")
    return {
        "hook_line": hook[:120],
        "scenes": [
            hook[:95],
            f"{offer_summary}"[:95] or f"Built specifically for {target_audience}"[:95],
            "Zero sales calls: run an instant 25-second live test yourself",
            f'Comment "{kw}" below to get the self-serve demo link in DM',
        ],
        "voiceover_script": (
            f"{hook}. {offer_summary}. Instead of sitting on a pitch call, prospects test it live in under 25 seconds. "
            f'Comment "{kw}" and I will DM you the instant link.'
        )[:550],
        "caption": f'{hook} — comment "{kw}" and I will send the live instant check link.',
        "hashtags": "#Automation #SaaS #LeadGen #Growth #B2B",
    }


async def generate_content_batch(
    product_name: str,
    offer_summary: str,
    target_audience: str = "Founders & Service Operators",
    platforms: Optional[List[str]] = None,
    hook_angle: Optional[str] = None,
    trigger_keyword: str = "GUIDE",
    campaign_id: Optional[int] = None,
    max_accounts: int = 25,
    render_video: bool = True,
) -> Dict[str, Any]:
    """
    Creates AI Reels / YouTube Shorts scripts + 9:16 GIF teasers and distributes posts
    across connected multi-platform social accounts (scaling up to 100+ accounts cleanly).
    """
    cid = resolve_campaign_id(campaign_id)
    plat_list = [_normalize_content_platform(p) for p in (platforms or ["instagram", "youtube_shorts", "twitter", "linkedin"])]
    plat_list = [p for p in dict.fromkeys(plat_list) if p in CONTENT_PLATFORMS] or ["instagram"]
    kw = re.sub(r"[^A-Za-z0-9_-]+", "", (trigger_keyword or "GUIDE").strip().upper())[:24] or "GUIDE"
    learnings = _get_content_learnings(campaign_id=cid)

    conn = get_connection()
    try:
        acc_rows = conn.execute(
            """
            SELECT * FROM social_accounts
            WHERE status = 'active' AND COALESCE(is_backup, 0) = 0
            ORDER BY is_aged DESC, id ASC
            """
        ).fetchall()
        accounts_by_plat: Dict[str, List[Dict[str, Any]]] = {}
        for r in acc_rows:
            d = dict(r)
            p = _normalize_content_platform(d.get("platform") or "")
            accounts_by_plat.setdefault(p, []).append(d)
    finally:
        conn.close()

    # Build target slots: assign across up to max_accounts matched accounts, or 1 ready template per requested platform
    slots: List[Dict[str, Any]] = []
    cap = max(1, min(int(max_accounts or 25), 250))
    for plat in plat_list:
        matched = accounts_by_plat.get(plat, [])
        if matched:
            for idx, acc in enumerate(matched):
                if len(slots) >= cap:
                    break
                slots.append({"platform": plat, "account": acc, "offset_idx": idx})
        else:
            if len(slots) < cap:
                slots.append({"platform": plat, "account": None, "offset_idx": 0})

    created_posts: List[Dict[str, Any]] = []
    script_cache: Dict[str, Dict[str, Any]] = {}
    media_cache: Dict[str, Dict[str, str]] = {}
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    conn = get_connection()
    try:
        for i, slot in enumerate(slots):
            plat = slot["platform"]
            acc = slot["account"]
            chosen_angle = (hook_angle or DEFAULT_HOOK_ANGLES[i % len(DEFAULT_HOOK_ANGLES)]).strip()
            cache_key = f"{plat}:{chosen_angle}"
            if cache_key not in script_cache:
                script_cache[cache_key] = await _generate_script_with_llm(
                    product_name=product_name,
                    offer_summary=offer_summary,
                    target_audience=target_audience,
                    platform=plat,
                    hook_angle=chosen_angle,
                    trigger_keyword=kw,
                    learnings=learnings,
                )
            script = script_cache[cache_key]

            media_info = {"filename": "", "path": "", "url": ""}
            if render_video:
                mkey = f"{plat}:{chosen_angle}"
                if mkey not in media_cache:
                    media_cache[mkey] = render_vertical_teaser_gif(
                        product_name=product_name,
                        hook_line=script["hook_line"],
                        scenes=script["scenes"],
                        trigger_keyword=kw,
                        platform=plat,
                        filename_stem=f"{plat}_{chosen_angle}_{now.strftime('%Y%m%d%H%M%S')}_{i}",
                    )
                media_info = media_cache[mkey]

            stagger_mins = int(slot["offset_idx"]) * random.randint(18, 42)
            sched_at = (now + timedelta(minutes=stagger_mins)).isoformat()
            status_val = "scheduled" if acc else "ready"
            acc_id = acc["id"] if acc else None

            cur = conn.execute(
                """
                INSERT INTO social_content_posts (
                    campaign_id, product_name, offer_summary, target_audience,
                    platform, social_account_id, hook_angle, hook_line, script_json,
                    caption, hashtags, trigger_keyword, media_filename, media_path,
                    status, scheduled_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cid,
                    product_name.strip()[:120],
                    offer_summary.strip()[:300],
                    target_audience.strip()[:140],
                    plat,
                    acc_id,
                    chosen_angle[:60],
                    script["hook_line"][:220],
                    json.dumps(script),
                    script["caption"][:450],
                    script["hashtags"][:160],
                    kw,
                    media_info["filename"],
                    media_info["path"],
                    status_val,
                    sched_at,
                ),
            )
            post_id = int(cur.lastrowid)
            created_posts.append(
                {
                    "id": post_id,
                    "platform": plat,
                    "account_id": acc_id,
                    "account_handle": acc["handle"] if acc else None,
                    "hook_angle": chosen_angle,
                    "hook_line": script["hook_line"],
                    "trigger_keyword": kw,
                    "media_filename": media_info["filename"],
                    "media_url": media_info["url"],
                    "status": status_val,
                    "scheduled_at": sched_at,
                }
            )
        conn.commit()
    finally:
        conn.close()

    return {
        "created_count": len(created_posts),
        "platforms": plat_list,
        "trigger_keyword": kw,
        "posts": created_posts,
        "learnings_applied": learnings,
    }


def _count_content_engagements_today(account_id: int) -> int:
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM social_content_comments
            WHERE author_handle IN (
                SELECT '@' || handle FROM social_accounts WHERE id = ?
                UNION SELECT handle FROM social_accounts WHERE id = ?
            )
            AND created_at >= DATETIME('now', '-24 hours')
            """,
            (account_id, account_id),
        ).fetchone()
        return int((row["cnt"] if row else 0) or 0)
    finally:
        conn.close()


def run_cross_account_engagement_wave(
    post_id: int,
    max_peer_actions: int = 8,
    include_comments: bool = True,
    simulate_execute: bool = True,
) -> Dict[str, Any]:
    """
    Coordinates safe peer interactions (likes + varied comments) from sibling accounts
    on the same platform cleanly inside social_pool daily engagement limits & timeouts.
    """
    conn = get_connection()
    try:
        post_row = conn.execute("SELECT * FROM social_content_posts WHERE id = ? LIMIT 1", (int(post_id),)).fetchone()
        if not post_row:
            raise ValueError(f"Content post #{post_id} not found")
        post = dict(post_row)
        plat = _normalize_content_platform(post["platform"])

        peer_rows = conn.execute(
            """
            SELECT * FROM social_accounts
            WHERE platform = ?
              AND status = 'active'
              AND COALESCE(is_backup, 0) = 0
              AND (? IS NULL OR id != ?)
            ORDER BY id ASC
            """,
            (plat, post.get("social_account_id"), post.get("social_account_id")),
        ).fetchall()
    finally:
        conn.close()

    actions_created: List[Dict[str, Any]] = []
    skipped_cap = 0
    kw = (post.get("trigger_keyword") or "GUIDE").upper()
    eligible_peers: List[Dict[str, Any]] = []

    for pr in peer_rows:
        if len(eligible_peers) >= max(1, int(max_peer_actions)):
            break
        acc = dict(pr)
        chk = social_pool.is_account_ready_now(acc, action_category="engage")
        if not chk.get("ready"):
            skipped_cap += 1
            continue
        eff_eng = social_pool.calculate_effective_engage_limit(acc)
        already_eng = int(chk.get("counts", {}).get("engage_today", 0)) + _count_content_engagements_today(acc["id"])
        if already_eng >= eff_eng:
            skipped_cap += 1
            continue
        eligible_peers.append(acc)

    acted_account_ids: List[int] = []
    conn = get_connection()
    try:
        for acc in eligible_peers:
            if len(actions_created) >= max(1, int(max_peer_actions)):
                break
            peer_handle = acc["handle"]
            dup = conn.execute(
                "SELECT 1 FROM social_content_comments WHERE post_id = ? AND LOWER(author_handle) = ? LIMIT 1",
                (post["id"], peer_handle.lower()),
            ).fetchone()
            if dup:
                continue

            comment_txt = random.choice(PEER_COMMENT_TEMPLATES).format(kw=kw) if include_comments else ""
            reply_st = "sent_peer" if (simulate_execute and comment_txt) else ("liked_only" if simulate_execute else "queued_peer")
            if comment_txt:
                conn.execute(
                    """
                    INSERT INTO social_content_comments (post_id, author_handle, comment_text, matched_keyword, ai_reply_text, reply_status)
                    VALUES (?, ?, ?, '', '', ?)
                    """,
                    (post["id"], peer_handle, comment_txt, reply_st),
                )

            if simulate_execute:
                conn.execute(
                    """
                    UPDATE social_content_posts
                    SET likes = likes + 1,
                        comments_count = comments_count + ?,
                        views = views + ?
                    WHERE id = ?
                    """,
                    (1 if comment_txt else 0, random.randint(15, 45), post["id"]),
                )
                acted_account_ids.append(acc["id"])

            actions_created.append(
                {
                    "account_id": acc["id"],
                    "handle": peer_handle,
                    "platform": plat,
                    "comment": comment_txt,
                    "status": reply_st,
                }
            )
        conn.commit()
    finally:
        conn.close()

    for acc_id in acted_account_ids:
        social_pool.record_action_and_schedule_timeout(acc_id)

    return {
        "post_id": post["id"],
        "platform": plat,
        "peer_actions_count": len(actions_created),
        "skipped_due_to_cap": skipped_cap,
        "actions": actions_created,
    }


def _build_profile_url(platform: str, handle: str) -> str:
    h = (handle or "").strip().lstrip("@")
    base_map = {
        "instagram": f"https://www.instagram.com/{h}/",
        "twitter": f"https://x.com/{h}",
        "linkedin": f"https://www.linkedin.com/in/{h}/",
        "tiktok": f"https://www.tiktok.com/@{h}",
        "youtube_shorts": f"https://www.youtube.com/@{h}",
        "facebook_page": f"https://www.facebook.com/{h}",
        "reddit": f"https://www.reddit.com/user/{h}/",
        "skool": f"https://www.skool.com/@{h}",
    }
    return base_map.get(platform, f"https://x.com/{h}")


def handle_post_comment(
    post_id: int,
    author_handle: str,
    comment_text: str,
    app_base_url: str = "",
) -> Dict[str, Any]:
    """
    Processes a prospect's public comment on a post/Reel/Short:
    - Detects trigger keyword or buying question.
    - Stops if opt-out/suppressed.
    - Generates concise public comment reply.
    - Upserts commenter into social_leads & queues self-serve Comment-to-DM proof link in social_outreach
      (for platforms supporting DMs/comment-replies; YouTube Shorts embeds direct proof info in public reply).
    """
    clean_handle = (author_handle or "").strip().lstrip("@").lower()
    if not clean_handle:
        raise ValueError("author_handle is required")
    body_txt = (comment_text or "").strip()
    if not body_txt:
        raise ValueError("comment_text is required")

    conn = get_connection()
    try:
        prow = conn.execute("SELECT * FROM social_content_posts WHERE id = ? LIMIT 1", (int(post_id),)).fetchone()
        if not prow:
            raise ValueError(f"Content post #{post_id} not found")
        post = dict(prow)
    finally:
        conn.close()

    plat = _normalize_content_platform(post["platform"])
    prof_url = _build_profile_url(plat, clean_handle)
    kw = (post.get("trigger_keyword") or "GUIDE").strip().upper()
    lower_txt = body_txt.lower()
    proof_base = (app_base_url or settings.PORTAL_PREVIEW_BASE_URL or "https://flowsentinel.io").strip().rstrip("/")
    proof_link = f"{proof_base}/?ref=reel_{post['id']}_{clean_handle}"

    if any(term in lower_txt for term in OPT_OUT_TERMS) or is_social_lead_suppressed(
        profile_url=prof_url, handle=clean_handle, platform=plat
    ):
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO social_content_comments (post_id, author_handle, comment_text, matched_keyword, ai_reply_text, reply_status, dm_queued)
                VALUES (?, ?, ?, '', '', 'suppressed', 0)
                """,
                (post["id"], clean_handle, body_txt[:400]),
            )
            conn.execute("UPDATE social_content_posts SET comments_count = comments_count + 1 WHERE id = ?", (post["id"],))
            conn.commit()
        finally:
            conn.close()
        return {"status": "suppressed", "dm_queued": False, "public_reply": ""}

    kw_matched = kw.lower() in lower_txt or any(t in lower_txt for t in ("send", "link", "demo", "how", "try", "price", "interested", "?"))
    matched_label = kw if kw.lower() in lower_txt else ("intent_question" if kw_matched else "")

    social_lead_id: Optional[int] = None
    outreach_id: Optional[int] = None
    dm_queued = False

    if kw_matched:
        social_lead_id = upsert_social_lead(
            {
                "campaign_id": post.get("campaign_id"),
                "platform": plat,
                "handle": clean_handle,
                "profile_url": prof_url,
                "display_name": clean_handle,
                "intent_signal": f"Commented '{body_txt[:80]}' on {post['hook_angle']} ({post['product_name']})",
                "lead_score": 88 if kw.lower() in lower_txt else 75,
                "status": "discovered",
            }
        )

        if plat in NO_PRIVATE_DM_PLATFORMS:
            public_reply = (
                f"Here is the 25-sec self-serve {post['product_name']} test link (zero calls): {proof_link}"
            )
        else:
            public_reply = f"Sent the {post['product_name']} walkthrough link to your DMs just now!"
            dm_text = (
                f"hey @{clean_handle} — saw your comment on the {post['product_name']} clip. "
                f"here's the 25-sec self-serve test link (nothing to install): {proof_link}"
            )
            action_type = "comment_dm" if plat == "facebook_page" else "dm"
            conn = get_connection()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO social_outreach (
                        social_lead_id, social_account_id, platform, action_type, sequence_step,
                        message_body, target_url, execution_mode, status, angle_tag
                    )
                    VALUES (?, ?, ?, ?, 1, ?, ?, 'assisted', 'queued_assisted', ?)
                    """,
                    (
                        social_lead_id,
                        post.get("social_account_id"),
                        plat,
                        action_type,
                        dm_text[:450],
                        prof_url,
                        f"comment_to_dm_{kw.lower()}",
                    ),
                )
                outreach_id = int(cur.lastrowid)
                dm_queued = True
                conn.commit()
            finally:
                conn.close()
    else:
        public_reply = f'Appreciate you watching — drop "{kw}" anytime if you want the live 25-sec test link.'

    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO social_content_comments (
                post_id, author_handle, comment_text, matched_keyword, ai_reply_text,
                reply_status, dm_queued, social_lead_id, social_outreach_id
            )
            VALUES (?, ?, ?, ?, ?, 'ready', ?, ?, ?)
            """,
            (
                post["id"],
                clean_handle,
                body_txt[:400],
                matched_label,
                public_reply[:350],
                1 if dm_queued else 0,
                social_lead_id,
                outreach_id,
            ),
        )
        conn.execute(
            """
            UPDATE social_content_posts
            SET comments_count = comments_count + 1,
                dm_triggers_sent = dm_triggers_sent + ?
            WHERE id = ?
            """,
            (1 if dm_queued else 0, post["id"]),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "status": "processed",
        "post_id": post["id"],
        "platform": plat,
        "matched_keyword": matched_label,
        "public_reply": public_reply,
        "dm_queued": dm_queued,
        "social_lead_id": social_lead_id,
        "social_outreach_id": outreach_id,
        "proof_link": proof_link,
    }


def record_post_metrics(
    post_id: int,
    views: Optional[int] = None,
    likes: Optional[int] = None,
    comments_count: Optional[int] = None,
    dm_triggers_sent: Optional[int] = None,
    conversions: Optional[int] = None,
    status: Optional[str] = None,
) -> Dict[str, Any]:
    """Updates real-world or test telemetry on a published Reel/Short/post cleanly."""
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM social_content_posts WHERE id = ? LIMIT 1", (int(post_id),)).fetchone()
        if not row:
            raise ValueError(f"Content post #{post_id} not found")
        cur_d = dict(row)
        new_views = max(0, int(views)) if views is not None else int(cur_d["views"])
        new_likes = max(0, int(likes)) if likes is not None else int(cur_d["likes"])
        new_comments = max(0, int(comments_count)) if comments_count is not None else int(cur_d["comments_count"])
        new_dms = max(0, int(dm_triggers_sent)) if dm_triggers_sent is not None else int(cur_d["dm_triggers_sent"])
        new_conv = max(0, int(conversions)) if conversions is not None else int(cur_d["conversions"])
        new_status = (status or cur_d["status"]).strip().lower()
        posted_sql = ", posted_at = COALESCE(posted_at, CURRENT_TIMESTAMP)" if new_status == "posted" else ""

        conn.execute(
            f"""
            UPDATE social_content_posts
            SET views = ?, likes = ?, comments_count = ?, dm_triggers_sent = ?, conversions = ?, status = ?
                {posted_sql}
            WHERE id = ?
            """,
            (new_views, new_likes, new_comments, new_dms, new_conv, new_status, int(post_id)),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM social_content_posts WHERE id = ? LIMIT 1", (int(post_id),)).fetchone()
        return dict(updated)
    finally:
        conn.close()


def evolve_social_content_brain(min_views: int = 50, campaign_id: Optional[int] = None) -> Dict[str, Any]:
    """
    Closed-loop learner: ranks hook angles across views/engagement/DM-triggers/conversions
    and persists winning hooks + pruned weak angles in second_brain_memory (`campaign_mode='social_content'`).
    """
    _ensure_second_brain_table()
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT hook_angle,
                   platform,
                   COUNT(*) AS posts_cnt,
                   SUM(views) AS total_views,
                   SUM(likes) AS total_likes,
                   SUM(comments_count) AS total_comments,
                   SUM(dm_triggers_sent) AS total_dms,
                   SUM(conversions) AS total_conv,
                   MAX(hook_line) AS sample_hook
            FROM social_content_posts
            WHERE (? IS NULL OR campaign_id = ?)
            GROUP BY hook_angle, platform
            """,
            (campaign_id, campaign_id),
        ).fetchall()
    finally:
        conn.close()

    scored: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        views = max(int(d["total_views"] or 0), 0)
        if views < int(min_views):
            continue
        weighted = (
            int(d["total_conv"] or 0) * 30.0
            + int(d["total_dms"] or 0) * 6.0
            + int(d["total_comments"] or 0) * 2.5
            + int(d["total_likes"] or 0) * 1.0
        )
        score_per_1k = round((weighted / max(views, 1)) * 1000.0, 2)
        d["score_per_1k"] = score_per_1k
        scored.append(d)

    scored.sort(key=lambda x: (x["score_per_1k"], x["total_conv"], x["total_dms"]), reverse=True)
    top_n = 1 if len(scored) <= 3 else 2
    winners = [s for s in scored[:top_n] if s["score_per_1k"] > 0]
    top_score = winners[0]["score_per_1k"] if winners else 0.0
    weak = [
        s
        for s in scored[-2:]
        if s not in winners and (s["score_per_1k"] == 0.0 or (top_score > 0 and s["score_per_1k"] <= top_score * 0.5))
    ]

    conn = get_connection()
    try:
        # Keep second_brain_memory clean and up-to-date for social_content mode
        if campaign_id is not None:
            conn.execute(
                "DELETE FROM second_brain_memory WHERE campaign_mode = 'social_content' AND campaign_id = ?",
                (campaign_id,),
            )
        else:
            conn.execute("DELETE FROM second_brain_memory WHERE campaign_mode = 'social_content' AND campaign_id IS NULL")

        for w in winners:
            msg = (
                f"Angle '{w['hook_angle']}' on {w['platform']} leads with score {w['score_per_1k']}/1k views "
                f"({w['total_dms']} DM triggers, {w['total_conv']} conversions)."
            )
            conn.execute(
                """
                INSERT INTO second_brain_memory (category, content, sample_quote, performance_score, campaign_id, campaign_mode)
                VALUES ('winning_hook', ?, ?, ?, ?, 'social_content')
                """,
                (msg, (w.get("sample_hook") or "")[:180], min(3.0, max(1.1, w["score_per_1k"] / 100.0)), campaign_id),
            )

        for l in weak:
            msg = (
                f"Prune low-response angle '{l['hook_angle']}' on {l['platform']} "
                f"(score {l['score_per_1k']}/1k across {l['total_views']} views)."
            )
            conn.execute(
                """
                INSERT INTO second_brain_memory (category, content, sample_quote, performance_score, campaign_id, campaign_mode)
                VALUES ('pruned_pattern', ?, ?, 0.0, ?, 'social_content')
                """,
                (msg, (l.get("sample_hook") or "")[:180], campaign_id),
            )
        conn.commit()
    finally:
        conn.close()

    return {
        "evaluated_buckets": len(scored),
        "winners": winners,
        "pruned": weak,
    }


def list_content_posts(platform: Optional[str] = None, limit: int = 50) -> Dict[str, Any]:
    conn = get_connection()
    try:
        if platform:
            plat = _normalize_content_platform(platform)
            rows = conn.execute(
                """
                SELECT p.*, sa.handle AS account_handle
                FROM social_content_posts p
                LEFT JOIN social_accounts sa ON sa.id = p.social_account_id
                WHERE p.platform = ?
                ORDER BY p.id DESC
                LIMIT ?
                """,
                (plat, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT p.*, sa.handle AS account_handle
                FROM social_content_posts p
                LEFT JOIN social_accounts sa ON sa.id = p.social_account_id
                ORDER BY p.id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()

        posts = []
        for r in rows:
            d = dict(r)
            try:
                d["script"] = json.loads(d.get("script_json") or "{}")
            except Exception:
                d["script"] = {}
            d["media_url"] = f"/api/social/content/media/{d['media_filename']}" if d.get("media_filename") else ""
            posts.append(d)

        comments_rows = conn.execute(
            "SELECT * FROM social_content_comments ORDER BY id DESC LIMIT 40"
        ).fetchall()
        totals_row = conn.execute(
            """
            SELECT COUNT(*) AS posts_total,
                   COALESCE(SUM(views), 0) AS views_total,
                   COALESCE(SUM(likes), 0) AS likes_total,
                   COALESCE(SUM(comments_count), 0) AS comments_total,
                   COALESCE(SUM(dm_triggers_sent), 0) AS dm_triggers_total,
                   COALESCE(SUM(conversions), 0) AS conversions_total
            FROM social_content_posts
            """
        ).fetchone()
    finally:
        conn.close()

    return {
        "posts": posts,
        "recent_comments": [dict(c) for c in comments_rows],
        "totals": dict(totals_row) if totals_row else {},
        "learnings": _get_content_learnings(),
    }


def get_content_media_file(filename: str) -> Path:
    safe_name = _safe_filename(filename)
    target = (_get_social_media_root() / safe_name).resolve()
    media_root = _get_social_media_root().resolve()
    if media_root not in target.parents:
        raise ValueError("Invalid media path")
    if not target.exists():
        raise FileNotFoundError(safe_name)
    return target


def bulk_add_social_accounts(
    platform: str,
    handles_raw: str,
    execution_mode: str = "assisted",
    is_aged: bool = False,
    is_backup: bool = False,
    account_tag: str = "general",
    daily_dm_limit: Optional[int] = None,
) -> Dict[str, Any]:
    """Registers dozens/100+ social handles cleanly from a newline/comma list."""
    from database import add_social_account
    plat = _normalize_content_platform(platform)
    if plat not in CONTENT_PLATFORMS:
        raise ValueError(f"Unsupported social platform: {platform}")
    raw_items = [h.strip().lstrip("@") for h in re.split(r"[\s,;]+", handles_raw or "") if h.strip()]
    unique_handles = list(dict.fromkeys([h for h in raw_items if h]))[:250]
    created_ids: List[int] = []
    for handle in unique_handles:
        acc_id = add_social_account(
            platform=plat,
            handle=handle,
            display_name=handle,
            execution_mode="browser_auto" if execution_mode == "browser_auto" else "assisted",
            is_aged=bool(is_aged),
            is_backup=bool(is_backup),
            account_tag=account_tag or "general",
            daily_dm_limit=daily_dm_limit,
        )
        created_ids.append(acc_id)
    return {"platform": plat, "added_count": len(created_ids), "account_ids": created_ids}


def run_scheduled_post_and_engagement_cycle(
    max_posts_per_cycle: int = 6,
    max_peer_actions_per_post: int = 4,
) -> Dict[str, Any]:
    """
    Autonomous daemon step: promotes due scheduled Reels/Shorts/posts, runs safe peer
    cross-engagement waves across healthy sibling accounts, and updates SecondBrain hooks.
    """
    now_iso = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    conn = get_connection()
    due_ids: List[int] = []
    try:
        rows = conn.execute(
            """
            SELECT id FROM social_content_posts
            WHERE status = 'scheduled' AND (scheduled_at IS NULL OR scheduled_at <= ?)
            ORDER BY id ASC
            LIMIT ?
            """,
            (now_iso, max(1, int(max_posts_per_cycle))),
        ).fetchall()
        due_ids = [int(r["id"]) for r in rows]
        for pid in due_ids:
            conn.execute(
                """
                UPDATE social_content_posts
                SET status = 'queued_post',
                    posted_at = COALESCE(posted_at, CURRENT_TIMESTAMP)
                WHERE id = ?
                """,
                (pid,),
            )
        conn.commit()
    finally:
        conn.close()

    total_peer_actions = 0
    for pid in due_ids:
        try:
            wave = run_cross_account_engagement_wave(
                post_id=pid,
                max_peer_actions=max_peer_actions_per_post,
                include_comments=True,
                simulate_execute=True,
            )
            total_peer_actions += int(wave.get("peer_actions_count") or 0)
        except Exception:
            pass

    brain_res = evolve_social_content_brain(min_views=30)
    return {
        "promoted_posts": len(due_ids),
        "peer_actions": total_peer_actions,
        "evolved_buckets": brain_res.get("evaluated_buckets", 0),
    }

