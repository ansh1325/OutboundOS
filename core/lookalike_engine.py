import json
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from database import get_connection


class LookalikeEngine:
    """
    Best-Client Lookalike Twin Engine:
    Learns firmographic & conversion DNA from your actual winning clients / warm deals
    (plus any explicit best-client examples saved via strategy_json or `/lookalike`)
    and scores + prioritizes twin companies most likely to convert while filtering
    out already-staffed 24/7 call centers and Podium/Intercom-heavy shops.
    """

    DEFAULT_RESTORATION_SUBNICHES = [
        "plumbing & well service",
        "independent emergency plumbing",
        "water damage mitigation",
        "basement waterproofing & drain",
        "sewer, septic & pump repair",
    ]

    @staticmethod
    def _parse_intel(raw_intel: Any) -> Dict[str, Any]:
        if isinstance(raw_intel, dict):
            return dict(raw_intel)
        if isinstance(raw_intel, str) and raw_intel.strip():
            try:
                parsed = json.loads(raw_intel)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        return {}

    def add_best_client_seed(
        self,
        campaign_id: int,
        *,
        company_name: str,
        website: str = "",
        notes: str = "",
    ) -> Dict[str, Any]:
        """Stores an explicit best-client lookalike seed in campaign strategy_json."""
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT strategy_json FROM campaigns WHERE id = ?",
                (campaign_id,),
            ).fetchone()
            strat: Dict[str, Any] = {}
            if row and row["strategy_json"]:
                try:
                    loaded = json.loads(row["strategy_json"])
                    if isinstance(loaded, dict):
                        strat = loaded
                except Exception:
                    strat = {}
            seeds = list(strat.get("best_clients") or [])
            entry = {
                "company_name": (company_name or "").strip(),
                "website": (website or "").strip(),
                "notes": (notes or "").strip(),
            }
            norm_co = entry["company_name"].lower()
            seeds = [s for s in seeds if (s.get("company_name") or "").strip().lower() != norm_co]
            seeds.insert(0, entry)
            strat["best_clients"] = seeds[:10]
            conn.execute(
                "UPDATE campaigns SET strategy_json = ? WHERE id = ?",
                (json.dumps(strat), campaign_id),
            )
            conn.commit()
            return entry
        finally:
            conn.close()

    def build_lookalike_profile(self, campaign_id: Optional[int] = None) -> Dict[str, Any]:
        """
        Synthesizes winning client DNA from:
        1. Explicit `strategy_json['best_clients']` seeds
        2. Real converted/warm CRM leads (excluding auto-acks and 'not_interested' declines)
        """
        conn = get_connection()
        try:
            seeds: List[Dict[str, Any]] = []
            camp_mode = "missed_call_restoration"
            if campaign_id is not None:
                c_row = conn.execute(
                    "SELECT * FROM campaigns WHERE id = ?",
                    (campaign_id,),
                ).fetchone()
                if c_row:
                    c_dict = dict(c_row)
                    try:
                        from core.campaign_profile import resolve_campaign_profile
                        prof_resolved = resolve_campaign_profile(campaign=c_dict, campaign_id=campaign_id)
                        camp_mode = prof_resolved["mode"]
                    except Exception:
                        pass
                    try:
                        st = json.loads(c_dict.get("strategy_json") or "{}")
                        if isinstance(st, dict):
                            seeds.extend(st.get("best_clients") or [])
                    except Exception:
                        pass

            camp_filter = "AND campaign_id = ?" if campaign_id is not None else ""
            params = (campaign_id,) if campaign_id is not None else ()
            winners = conn.execute(
                f"""
                SELECT id, company_name, website, email, location, review_count,
                       COALESCE(decision_maker, '') AS decision_maker,
                       COALESCE(site_signal, '') AS site_signal,
                       COALESCE(company_intel, '') AS company_intel,
                       status
                FROM leads
                WHERE status IN ('won', 'meeting_booked', 'trial_active', 'hot_deal_in_progress')
                  {camp_filter}
                  AND NOT EXISTS (
                      SELECT 1 FROM outreach o
                      WHERE o.lead_id = leads.id AND o.sequence_step = 99
                        AND (
                            LOWER(TRIM(COALESCE(o.reply_snippet, ''))) IN ('no', 'no.', 'nope', 'nah', 'stop')
                            OR COALESCE(o.action_taken, '') IN ('AUTO_TICKET_ACK', 'AUTO_FORM_ACK', 'OUT_OF_OFFICE')
                        )
                  )
                ORDER BY CASE status WHEN 'won' THEN 0 WHEN 'meeting_booked' THEN 1 WHEN 'trial_active' THEN 2 ELSE 3 END, id DESC
                LIMIT 12
                """,
                params,
            ).fetchall()
            win_rows = [dict(r) for r in winners]
        finally:
            conn.close()

        seed_names = [s.get("company_name", "") for s in seeds if s.get("company_name")]
        extracted_services: List[str] = []
        review_counts: List[int] = []
        for w in win_rows:
            co = (w.get("company_name") or "").strip()
            if co and co not in seed_names:
                seed_names.append(co)
            rc = int(w.get("review_count") or 0)
            if rc > 0:
                review_counts.append(rc)
            intel = self._parse_intel(w.get("company_intel"))
            for sv in intel.get("services") or []:
                sl = str(sv).strip().lower()
                if sl and sl not in extracted_services:
                    extracted_services.append(sl)
            blob_w = f"{co} {w.get('site_signal', '')}".lower()
            for kw in ("well", "plumbing", "septic", "water heater", "drain", "repipe", "water damage", "mitigation", "mold", "crawl space", "waterproofing", "flood", "sewage"):
                if kw in blob_w and kw not in extracted_services:
                    extracted_services.append(kw)

        for s in seeds:
            notes_low = f"{s.get('company_name', '')} {s.get('notes', '')}".lower()
            for kw in ("well", "plumbing", "septic", "water heater", "drain", "repipe", "water damage", "mitigation", "mold", "crawl space", "waterproofing", "flood", "saas", "agency", "clinic"):
                if kw in notes_low and kw not in extracted_services:
                    extracted_services.append(kw)

        min_rev = 5
        max_rev = 180
        if review_counts:
            avg_rev = sum(review_counts) / len(review_counts)
            max_rev = max(120, min(260, int(avg_rev * 2.2) + 40))

        return {
            "campaign_mode": camp_mode,
            "seed_companies": seed_names[:6],
            "winning_keywords": extracted_services[:8] or (self.DEFAULT_RESTORATION_SUBNICHES if camp_mode == "missed_call_restoration" else []),
            "ideal_review_min": min_rev,
            "ideal_review_max": max_rev,
            "best_client_examples": seeds,
            "avoid_if_live_answering": (camp_mode == "missed_call_restoration"),
        }

    def score_lookalike_match(
        self,
        *,
        company_name: str = "",
        email: str = "",
        decision_maker: str = "",
        review_count: int = 0,
        company_intel: Optional[Dict[str, Any]] = None,
        site_signals_meta: Optional[Dict[str, Any]] = None,
        profile: Optional[Dict[str, Any]] = None,
    ) -> Tuple[float, str, bool]:
        """
        Scores how closely a prospect matches our best-client DNA:
        Returns (delta_points, human_reason, should_skip_wrong_fit).
        """
        prof = profile or {}
        camp_mode = str(prof.get("campaign_mode") or "missed_call_restoration")
        is_restoration = (camp_mode == "missed_call_restoration")
        intel = self._parse_intel(company_intel)
        meta = dict(site_signals_meta or {})

        if is_restoration and intel.get("has_live_answering_service"):
            return -35.0, "Already advertises 24/7 live human receptionist/answering service", True

        score_delta = 0.0
        reasons: List[str] = []

        if is_restoration:
            if meta.get("has_chat_or_sms_widget") or intel.get("has_chat_or_sms_widget"):
                score_delta -= 14.0
                reasons.append("already has webchat/SMS widget")
            elif intel.get("intake_gap") in ("form_only_intake", "daytime_hours_voicemail", "emergency_no_text_backup"):
                score_delta += 8.0
                reasons.append(f"clear gap ({intel['intake_gap'].replace('_', ' ')})")

        rev = int(review_count or 0)
        lo_r = int(prof.get("ideal_review_min") or 5)
        hi_r = int(prof.get("ideal_review_max") or 180)
        if lo_r <= rev <= hi_r:
            score_delta += 7.0
            reasons.append(f"sweet-spot SMB size ({rev} reviews)")
        elif is_restoration and rev >= 400:
            score_delta -= 12.0

        em = (email or "").strip().lower()
        dom = em.split("@", 1)[1] if "@" in em else ""
        if em and dom and not any(em.startswith(p) for p in ("info@", "contact@", "office@", "support@", "admin@", "sales@", "service@")):
            score_delta += 6.0
            reasons.append("direct person mailbox")

        dm_low = (decision_maker or "").strip().lower()
        if dm_low and dm_low not in ("owner", "team", "unknown", "", "hiring team"):
            score_delta += 4.0

        if intel.get("ownership_note") or intel.get("years_or_founded"):
            score_delta += 5.0
            reasons.append("independent owner-operated story")

        kws = [k.lower() for k in (prof.get("winning_keywords") or [])]
        svc_blob = " ".join(
            [str(company_name or "").lower()] + [str(x).lower() for x in (intel.get("services") or [])]
        )
        matched_kws = [k for k in kws if k in svc_blob][:2]
        if matched_kws:
            score_delta += 6.0
            seed_lbl = (prof.get("seed_companies") or ["best client"])[0]
            reasons.insert(0, f"twin match to {seed_lbl} ({', '.join(matched_kws)})")

        return round(score_delta, 1), "; ".join(reasons[:3]) or "standard ICP baseline", False


lookalike_engine = LookalikeEngine()
