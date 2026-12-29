import asyncio
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import app
from config import settings
from core.account_pool import account_pool
from core.social_content_engine import (
    bulk_add_social_accounts,
    evolve_social_content_brain,
    generate_content_batch,
    get_content_media_file,
    handle_post_comment,
    record_post_metrics,
    run_cross_account_engagement_wave,
    run_scheduled_post_and_engagement_cycle,
)
from core.social_copywriter import build_social_touch_copy, validate_social_copy
from database import get_connection, init_db


@contextmanager
def isolated_social_db():
    prev_db = settings.DATABASE_PATH
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        settings.DATABASE_PATH = str(Path(tmpdir) / "test_social_content.db")
        account_pool.invalidate_cache()
        init_db()
        try:
            yield tmpdir
        finally:
            account_pool.invalidate_cache()
            settings.DATABASE_PATH = prev_db


class TestSocialContentEngine(unittest.TestCase):
    def test_bulk_30_accounts_reel_gif_and_cross_engagement(self):
        with isolated_social_db():
            handles = ", ".join(f"reel_acc_{i:02d}" for i in range(1, 31))
            bulk_res = bulk_add_social_accounts(
                platform="instagram",
                handles_raw=handles,
                execution_mode="assisted",
                is_aged=True,
            )
            self.assertEqual(bulk_res["added_count"], 30)
            self.assertEqual(bulk_res["platform"], "instagram")

            with patch("core.social_content_engine.llm.generate_json", new=AsyncMock(side_effect=RuntimeError("offline"))):
                batch = asyncio.run(
                    generate_content_batch(
                        product_name="FlowSentinel",
                        offer_summary="25s silent checkout & form drop monitor",
                        target_audience="DTC Brands",
                        platforms=["instagram", "youtube_shorts"],
                        hook_angle="pain_demo",
                        trigger_keyword="GUIDE",
                        max_accounts=10,
                        render_video=True,
                    )
                )

            self.assertGreaterEqual(batch["created_count"], 5)
            first_post = batch["posts"][0]
            media_path = get_content_media_file(first_post["media_filename"])
            raw = media_path.read_bytes()
            self.assertTrue(raw.startswith(b"GIF89a") or raw.startswith(b"GIF87a"))

            wave = run_cross_account_engagement_wave(
                post_id=first_post["id"],
                max_peer_actions=6,
                include_comments=True,
                simulate_execute=True,
            )
            self.assertEqual(wave["peer_actions_count"], 6)

            # Re-running wave never duplicates the same sibling handle on the same post
            wave2 = run_cross_account_engagement_wave(
                post_id=first_post["id"],
                max_peer_actions=30,
                include_comments=True,
                simulate_execute=True,
            )
            self.assertLessEqual(wave2["peer_actions_count"], 24)

    def test_comment_to_dm_and_opt_out_suppression(self):
        with isolated_social_db():
            bulk_add_social_accounts("instagram", "fs_ig_01, fs_ig_02", is_aged=True)
            with patch("core.social_content_engine.llm.generate_json", new=AsyncMock(side_effect=RuntimeError("offline"))):
                batch = asyncio.run(
                    generate_content_batch(
                        product_name="FlowSentinel",
                        offer_summary="Live form break checker",
                        platforms=["instagram", "youtube_shorts"],
                        trigger_keyword="FLOW",
                        max_accounts=4,
                        render_video=False,
                    )
                )

            ig_post = next(p for p in batch["posts"] if p["platform"] == "instagram")
            yt_post = next(p for p in batch["posts"] if p["platform"] == "youtube_shorts")

            res_ig = handle_post_comment(
                post_id=ig_post["id"],
                author_handle="@founder_jane",
                comment_text="FLOW please!",
                app_base_url="https://flowsentinel.io",
            )
            self.assertTrue(res_ig["dm_queued"])
            self.assertIsNotNone(res_ig["social_lead_id"])
            self.assertIsNotNone(res_ig["social_outreach_id"])
            self.assertIn("flowsentinel.io", res_ig["proof_link"])

            res_yt = handle_post_comment(
                post_id=yt_post["id"],
                author_handle="@yt_builder",
                comment_text="FLOW",
                app_base_url="https://flowsentinel.io",
            )
            self.assertFalse(res_yt["dm_queued"])
            self.assertIn("https://flowsentinel.io", res_yt["public_reply"])

            res_stop = handle_post_comment(
                post_id=ig_post["id"],
                author_handle="@founder_jane",
                comment_text="STOP do not message me",
            )
            self.assertEqual(res_stop["status"], "suppressed")
            self.assertFalse(res_stop["dm_queued"])

    def test_self_improving_content_brain_and_api_routes(self):
        with isolated_social_db():
            client = TestClient(app)
            bulk_resp = client.post(
                "/api/social/accounts/bulk",
                json={
                    "platform": "instagram",
                    "handles_raw": "pod_1\npod_2\npod_3",
                    "is_aged": True,
                },
            )
            self.assertEqual(bulk_resp.status_code, 200)
            self.assertEqual(bulk_resp.json()["added_count"], 3)

            with patch("core.social_content_engine.llm.generate_json", new=AsyncMock(side_effect=RuntimeError("offline"))):
                gen1 = client.post(
                    "/api/social/content/generate",
                    json={
                        "product_name": "FlowSentinel",
                        "offer_summary": "25s form & DMARC test",
                        "platforms": ["instagram"],
                        "hook_angle": "live_proof_speed",
                        "trigger_keyword": "GUIDE",
                        "max_accounts": 1,
                        "render_video": True,
                    },
                )
                gen2 = client.post(
                    "/api/social/content/generate",
                    json={
                        "product_name": "FlowSentinel",
                        "offer_summary": "25s form & DMARC test",
                        "platforms": ["instagram"],
                        "hook_angle": "broken_competitor",
                        "trigger_keyword": "GUIDE",
                        "max_accounts": 1,
                        "render_video": False,
                    },
                )

            p1 = gen1.json()["posts"][0]
            p2 = gen2.json()["posts"][0]

            # p1 performs strongly; p2 underperforms
            client.post(f"/api/social/content/{p1['id']}/metrics", json={"views": 1200, "likes": 180, "comments_count": 45, "dm_triggers_sent": 32, "conversions": 6, "status": "posted"})
            client.post(f"/api/social/content/{p2['id']}/metrics", json={"views": 900, "likes": 8, "comments_count": 0, "dm_triggers_sent": 0, "conversions": 0, "status": "posted"})

            ev_resp = client.post("/api/social/content/evolve", json={"min_views": 30})
            self.assertEqual(ev_resp.status_code, 200)
            ev_data = ev_resp.json()
            self.assertEqual(ev_data["winners"][0]["hook_angle"], "live_proof_speed")
            self.assertEqual(ev_data["pruned"][0]["hook_angle"], "broken_competitor")

            # Verify DM copywriter consumes learned hook tag & stays compliant
            dm_pack = build_social_touch_copy(
                {"platform": "twitter", "handle": "test_user", "company_name": "Acme"},
                step=1,
                offer_mode="flowsentinel",
            )
            ok_copy, reason = validate_social_copy(dm_pack["message_body"], 1, "twitter")
            self.assertTrue(ok_copy, msg=reason)
            self.assertEqual(dm_pack["angle_tag"], "flowsentinel_learned_q")

            # Verify media endpoint, posts listing, scheduler helper, and /social page
            media_resp = client.get(p1["media_url"])
            self.assertEqual(media_resp.status_code, 200)
            self.assertTrue(media_resp.content.startswith(b"GIF89a"))

            sched_res = run_scheduled_post_and_engagement_cycle(max_posts_per_cycle=5, max_peer_actions_per_post=2)
            self.assertGreaterEqual(sched_res["evolved_buckets"], 1)

            posts_resp = client.get("/api/social/content/posts")
            self.assertEqual(posts_resp.status_code, 200)
            self.assertTrue(posts_resp.json()["learnings"]["winners"])

            page_resp = client.get("/social")
            self.assertEqual(page_resp.status_code, 200)
            self.assertIn("AI Reels &amp; YouTube Shorts Factory", page_resp.text)


if __name__ == "__main__":
    unittest.main()
