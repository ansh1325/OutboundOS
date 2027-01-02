import asyncio
import os
import sys
from datetime import datetime, date, timedelta, timezone
from typing import Dict, Any, List, Optional
from zoneinfo import ZoneInfo
from database import get_connection, get_system_state, set_system_state
from core.sequence_manager import sequence_manager

PACIFIC_TZ = ZoneInfo("America/Los_Angeles")


class AutoScheduler:
    """
    Autonomous 24-Hour Outreach Daemon:
    - Runs continuously in the background without manual button clicking.
    - Reboot / Shutdown Resilient: If laptop is shut down, detects missed days
      the moment the laptop/app turns on and immediately triggers catch-up!
    - Business-Hour Resilient: If woken during US nighttime (e.g. India daytime),
      throttles warmup/replenishment to once/day while retrying cold sends every 15m
      until US prospect business hours open.
    """

    def __init__(self):
        self._task: Optional[asyncio.Task] = None
        self._imap_task: Optional[asyncio.Task] = None
        self._replenish_task: Optional[asyncio.Task] = None
        self._replenish_lock: asyncio.Lock = asyncio.Lock()
        self._telegram_task: Optional[asyncio.Task] = None
        self._cycle_lock: asyncio.Lock = asyncio.Lock()
        self._is_active: bool = False
        self._check_interval_seconds: int = 900  # Retry every 15 mins while waiting for US hours
        self._held_retry_until: Optional[datetime] = None

    def start(self):
        """Starts the autonomous background scheduling, inbox polling, and Telegram Dot loops."""
        try:
            from core.power_manager import enable_always_on
            enable_always_on()
        except Exception:
            pass
        self._is_active = True
        if not self._task or self._task.done():
            self._task = asyncio.create_task(self._scheduler_loop())
        if not self._imap_task or self._imap_task.done():
            self._imap_task = asyncio.create_task(self._imap_loop())
        try:
            from core.telegram_dot import telegram_dot
            if telegram_dot.token and "unittest" not in sys.modules and not os.getenv("PYTEST_CURRENT_TEST"):
                if not self._telegram_task or self._telegram_task.done():
                    self._telegram_task = asyncio.create_task(telegram_dot.run_polling_loop())
        except Exception as exc:
            print(f"[AutoScheduler] TelegramDot start notice: {exc}")
        print("[AutoScheduler] 24-Hour autonomous outreach daemon started.")

    def stop(self):
        """Stops the scheduler, inbox polling, and Telegram Dot loops."""
        self._is_active = False
        try:
            from core.power_manager import disable_always_on
            disable_always_on()
        except Exception:
            pass
        try:
            from core.telegram_dot import telegram_dot
            telegram_dot.stop()
        except Exception:
            pass
        for t_attr in ("_task", "_imap_task", "_telegram_task", "_active_cycle_task", "_bg_jobs_task", "_warmup_sweep_task"):
            task_obj = getattr(self, t_attr, None)
            if task_obj and not task_obj.done():
                task_obj.cancel()
        print("[AutoScheduler] Daemon paused.")

    def request_early_cycle(self, reason: str = "account_pool_updated"):
        """Wakes up an active daemon cycle promptly when new accounts are added or resumed."""
        if not self._is_active:
            return
        self._held_retry_until = None
        if not self._cycle_lock.locked() and (
            not getattr(self, "_active_cycle_task", None) or self._active_cycle_task.done()
        ):
            self._active_cycle_task = asyncio.create_task(self.trigger_cycle_now(trigger_source=reason))

    @staticmethod
    def _hours_since_state(state_key: str, min_hours: float = 20.0) -> bool:
        """Returns True if state_key was never set, fell on an earlier Pacific date, or >= min_hours elapsed."""
        last_str = get_system_state(state_key, "")
        if not last_str:
            return True
        try:
            last_dt = datetime.fromisoformat(last_str.replace("Z", "+00:00"))
            now_local = datetime.now()
            if last_dt.tzinfo is None:
                # Existing timestamps in system_state were saved in machine-local time
                elapsed = (now_local - last_dt).total_seconds()
                last_pt = last_dt.astimezone(PACIFIC_TZ).date()
                now_pt = datetime.now(PACIFIC_TZ).date()
            else:
                elapsed = (datetime.now(timezone.utc) - last_dt.astimezone(timezone.utc)).total_seconds()
                last_pt = last_dt.astimezone(PACIFIC_TZ).date()
                now_pt = datetime.now(PACIFIC_TZ).date()
            return now_pt > last_pt or elapsed >= (min_hours * 3600.0)
        except Exception:
            return True

    DEFAULT_CLIENT_CHECKPOINT_DATE = "2027-02-25"

    def get_client_checkpoint_state(self, today_override: Optional[str] = None) -> Dict[str, Any]:
        """Returns persistent 60-day Feb 25, 2027 client checkpoint status."""
        cp_date = (get_system_state("client_checkpoint_date", self.DEFAULT_CLIENT_CHECKPOINT_DATE) or self.DEFAULT_CLIENT_CHECKPOINT_DATE).strip()
        cp_status = (get_system_state("client_checkpoint_status", "active") or "active").strip().lower()
        today_iso = (today_override or datetime.now(PACIFIC_TZ).date().isoformat()).strip()
        return {
            "date": cp_date,
            "status": cp_status,
            "due_now": bool(today_iso >= cp_date),
            "prompt_sent_at": (get_system_state("client_checkpoint_prompt_sent_at", "") or "").strip(),
            "answered_at": (get_system_state("client_checkpoint_answered_at", "") or "").strip(),
        }

    def perform_full_system_shutdown(self) -> bool:
        """
        Permanently stops all OutboundOS operations cleanly:
        sets kill switch + agent_stopped.flag, ends watchdog scheduled task & kills daemon processes.
        """
        import subprocess
        from pathlib import Path
        from config import BASE_DIR
        from database import set_kill_switch

        set_kill_switch(True)
        set_system_state("client_checkpoint_status", "shutdown_no")
        self.stop()

        if "unittest" not in sys.modules and not os.getenv("PYTEST_CURRENT_TEST"):
            log_dir = BASE_DIR / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            stop_flag = log_dir / "agent_stopped.flag"
            stop_flag.write_text(
                f"60d checkpoint No answer ({datetime.now().strftime('%Y-%m-%d %H:%M:%S')})",
                encoding="utf-8",
            )
            runner = BASE_DIR / "run_daemon.pyw"
            venv_py = BASE_DIR / ".venv" / "Scripts" / "python.exe"
            py_exe = str(venv_py if venv_py.exists() else Path(sys.executable))
            if runner.exists():
                flags = 0
                if sys.platform == "win32":
                    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                try:
                    subprocess.Popen(
                        [py_exe, "-c", f"import time, subprocess; time.sleep(1.0); subprocess.run([{py_exe!r}, {str(runner)!r}, '--stop'], check=False, creationflags={flags})"],
                        cwd=str(BASE_DIR),
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=flags,
                        close_fds=True,
                    )
                except Exception as exc:
                    print(f"[AutoScheduler] Full stop launcher notice: {exc}")
        return True

    async def _maybe_prompt_60d_client_checkpoint(self, today_override: Optional[str] = None) -> bool:
        """
        On or after Feb 25, 2027 (day after the Feb 24 60-day cutoff), holds further automated outreach
        and asks the user via Telegram inline options whether the agent got a client (Yes/No).
        """
        cp = self.get_client_checkpoint_state(today_override=today_override)
        if not cp["due_now"] or cp["status"] != "active":
            return False

        conn = get_connection()
        try:
            row = conn.execute(
                """
                SELECT COUNT(DISTINCT lead_id) AS biz_cnt,
                       COUNT(*) AS total_sent
                FROM outreach
                WHERE status = 'sent' AND COALESCE(is_warmup, 0) = 0
                """
            ).fetchone()
            won_cnt = int(
                (conn.execute("SELECT COUNT(*) FROM leads WHERE status IN ('won', 'meeting_booked', 'trial_active')").fetchone() or [0])[0] or 0
            )
        finally:
            conn.close()

        biz_cnt = int((row["biz_cnt"] if row else 0) or 0)
        total_sent = int((row["total_sent"] if row else 0) or 0)

        from core.telegram_dot import telegram_dot
        chat_id = telegram_dot.default_reply_chat_id()
        if not chat_id:
            return False

        msg_txt = (
            f"📊 60-Day Client Check ({cp['date']})\n\n"
            f"Your 60-day outreach window through Feb 24 has reached {biz_cnt:,} businesses "
            f"({total_sent:,} total cold emails, CRM wins/bookings: {won_cnt}).\n\n"
            f"Did you get a client from this agent?\n"
            f"• Tap Yes — all operations keep running normally\n"
            f"• Tap No — shuts down all agent operations today\n\n"
            f"(Tap a button below or reply Yes / No.)"
        )
        markup = {
            "inline_keyboard": [
                [{"text": "✅ Yes — Got a Client (Continue)", "callback_data": "checkpoint:yes"}],
                [{"text": "🛑 No — No Client (Shut Everything Down)", "callback_data": "checkpoint:no"}],
            ]
        }
        sent_ok = await telegram_dot.send_message(chat_id, msg_txt, reply_markup=markup)
        if sent_ok:
            set_system_state("client_checkpoint_status", "awaiting_decision")
            set_system_state("client_checkpoint_prompt_sent_at", datetime.now().isoformat())
            print(f"[AutoScheduler] Sent 60-day client checkpoint prompt ({cp['date']}); waiting for Yes/No decision.")
            return True
        return False

    async def resolve_60d_client_checkpoint(self, answer: str, chat_id: str = "") -> Dict[str, Any]:
        """Executes user decision ('yes' = keep operations running, 'no' = shut down all operations)."""
        from pathlib import Path
        from config import BASE_DIR
        from database import set_kill_switch
        from core.telegram_dot import telegram_dot

        norm = (answer or "").strip().lower()
        is_yes = norm in ("yes", "y", "yeah", "yep", "continue")
        is_no = norm in ("no", "n", "nope", "nah", "shutdown", "shut down", "stop")
        target_chat = chat_id or telegram_dot.default_reply_chat_id()

        if is_yes:
            set_system_state("client_checkpoint_status", "continued_yes")
            set_system_state("client_checkpoint_answered_at", datetime.now().isoformat())
            set_kill_switch(False)
            if "unittest" not in sys.modules and not os.getenv("PYTEST_CURRENT_TEST"):
                stop_flag = Path(BASE_DIR) / "logs" / "agent_stopped.flag"
                try:
                    stop_flag.unlink(missing_ok=True)
                except OSError:
                    pass
            if target_chat:
                await telegram_dot.send_message(
                    target_chat,
                    "✅ Answer saved: YES — Got a client!\nAll OutboundOS outreach, follow-ups, inbox polling, and lead finding will continue running as normal.",
                    reply_markup=telegram_dot.main_menu_keyboard(),
                )
            self.request_early_cycle("client_checkpoint_yes")
            return {"status": "continued_yes"}

        if is_no:
            set_system_state("client_checkpoint_status", "shutdown_no")
            set_system_state("client_checkpoint_answered_at", datetime.now().isoformat())
            set_kill_switch(True)
            if target_chat:
                await telegram_dot.send_message(
                    target_chat,
                    "🛑 Answer saved: NO — Shutting down.\nShutting down all OutboundOS sending, lead hunting, inbox polling, and background tasks now.",
                )
            self.perform_full_system_shutdown()
            return {"status": "shutdown_no"}

        return {"status": "invalid_answer"}

    def should_run_today(self) -> bool:
        """
        Determines if an outreach cycle should run:
        1. Always runs if US Pacific calendar day has rolled over.
        2. If same Pacific day, checks if active pool has remaining sending capacity (> 0)
           and at least 20 minutes elapsed since the last batch, dispatching paced waves throughout the day!
        3. Failsafe: runs if >= 20 hours elapsed.
        """
        last_str = get_system_state("last_daily_cycle_run", "")
        from database import get_kill_switch_status
        if get_kill_switch_status():
            return False
        cp = self.get_client_checkpoint_state()
        if cp["status"] in ("awaiting_decision", "shutdown_no", "shutdown_no_client"):
            return False
        if cp["due_now"] and cp["status"] == "active":
            return False
        if not last_str:
            return True
        try:
            last_dt = datetime.fromisoformat(last_str.replace("Z", "+00:00"))
            now_local = datetime.now()
            if last_dt.tzinfo is None:
                elapsed_minutes = (now_local - last_dt).total_seconds() / 60.0
                last_pt = last_dt.astimezone(PACIFIC_TZ).date()
            else:
                elapsed_minutes = (datetime.now(timezone.utc) - last_dt.astimezone(timezone.utc)).total_seconds() / 60.0
                last_pt = last_dt.astimezone(PACIFIC_TZ).date()
            now_pt = datetime.now(PACIFIC_TZ).date()

            # Date rolled over in US Pacific -> run new day cycle
            if now_pt > last_pt:
                return True

            # If same day, check if pool still has remaining quota and wave retry pacing elapsed
            try:
                from core.account_pool import account_pool
                pool_summary = account_pool.get_pool_summary()
            except Exception as pool_err:
                print(f"[AutoScheduler] Fail-closed: pool summary check failed ({pool_err}); deferring wave.")
                return False
            min_wave_gap = 0.65 if self._held_retry_until is not None else 3.0
            if pool_summary.get("remaining_capacity", 0) > 0 and elapsed_minutes >= min_wave_gap:
                return True

            return elapsed_minutes >= (20.0 * 60.0)
        except Exception as sched_err:
            print(f"[AutoScheduler] Fail-closed: should_run_today parse error ({sched_err}).")
            return False

    @staticmethod
    def _elapsed_hours_since(state_key: str, min_hours: float = 6.0) -> bool:
        """Returns True strictly when state_key is empty or >= min_hours elapsed in real wall-clock time."""
        last_str = get_system_state(state_key, "")
        if not last_str:
            return True
        try:
            last_dt = datetime.fromisoformat(last_str.replace("Z", "+00:00"))
            if last_dt.tzinfo is None:
                elapsed = (datetime.now() - last_dt).total_seconds()
            else:
                elapsed = (datetime.now(timezone.utc) - last_dt.astimezone(timezone.utc)).total_seconds()
            return elapsed >= (min_hours * 3600.0)
        except Exception:
            return True

    async def _maybe_send_yesterday_wrapup(self) -> bool:
        """Sends a concise Telegram summary when a Pacific day rolls over before reaching 0 remaining quota (e.g. laptop slept overnight)."""
        today_pt_date = datetime.now(PACIFIC_TZ).date()
        today_pt = today_pt_date.isoformat()
        prev_pt = (get_system_state("last_active_pt_date", "") or "").strip()
        if not prev_pt:
            set_system_state("last_active_pt_date", today_pt)
            return False
        if prev_pt >= today_pt:
            return False
        if (
            get_system_state("last_daily_complete_pt_date", "") == prev_pt
            or get_system_state("last_daily_wrapup_pt_date", "") == prev_pt
        ):
            set_system_state("last_active_pt_date", today_pt)
            return False
        try:
            prev_date = date.fromisoformat(prev_pt)
        except ValueError:
            set_system_state("last_active_pt_date", today_pt)
            return False

        next_date = prev_date + timedelta(days=1)
        start_utc = (
            datetime(prev_date.year, prev_date.month, prev_date.day, tzinfo=PACIFIC_TZ)
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
            .strftime("%Y-%m-%d %H:%M:%S")
        )
        end_utc = (
            datetime(next_date.year, next_date.month, next_date.day, tzinfo=PACIFIC_TZ)
            .astimezone(timezone.utc)
            .replace(tzinfo=None)
            .strftime("%Y-%m-%d %H:%M:%S")
        )
        conn = get_connection()
        try:
            row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN COALESCE(is_warmup, 0) = 0 THEN 1 ELSE 0 END) AS cold_sent,
                    SUM(CASE WHEN COALESCE(is_warmup, 0) = 1 THEN 1 ELSE 0 END) AS warmup_sent,
                    COUNT(DISTINCT CASE WHEN COALESCE(is_warmup, 0) = 0 THEN account_id END) AS active_inboxes
                FROM outreach
                WHERE status = 'sent' AND sent_at >= ? AND sent_at < ?
                """,
                (start_utc, end_utc),
            ).fetchone()
        finally:
            conn.close()

        cold_sent = int((row["cold_sent"] if row and row["cold_sent"] else 0) or 0)
        warmup_sent = int((row["warmup_sent"] if row and row["warmup_sent"] else 0) or 0)
        active_inboxes = int((row["active_inboxes"] if row and row["active_inboxes"] else 0) or 0)
        if cold_sent <= 0 and warmup_sent <= 0:
            set_system_state("last_daily_wrapup_pt_date", prev_pt)
            set_system_state("last_active_pt_date", today_pt)
            return False

        try:
            from core.notifier import notifier
            warmup_note = f" (+ <b>{warmup_sent}</b> warmup sends)" if (warmup_sent > 0 and not self._is_peer_warmup_disabled()) else ""
            wrap_msg = (
                f"📊 <b>Daily Work Summary ({prev_pt})</b>\n\n"
                f"Completed <b>{cold_sent}</b> outreach email(s) across <b>{active_inboxes}</b> inbox(es)"
                f"{warmup_note} before Pacific midnight rollover."
            )
            if await notifier.send_telegram_alert(wrap_msg):
                set_system_state("last_daily_wrapup_pt_date", prev_pt)
                set_system_state("last_active_pt_date", today_pt)
                print(f"[AutoScheduler] Daily rollover wrap-up delivered for {prev_pt}: cold={cold_sent}, warmup={warmup_sent}.")
                return True
        except Exception as e:
            print(f"[AutoScheduler] Daily rollover wrap-up notice: {e}")
        return False

    def _is_quiet_mode(self) -> bool:
        return (get_system_state("quiet_mode", "0") or "").strip().lower() in ("1", "true", "yes")

    async def _maybe_send_periodic_report(self) -> bool:
        """Sends a 12-hour progress summary on Telegram unless quiet_mode is active."""
        if self._is_quiet_mode():
            return False
        if not self._elapsed_hours_since("last_6h_report_run", min_hours=12.0):
            return False
        try:
            from core.notifier import notifier
            summary = notifier.build_daily_digest_summary(window_hours=12)
            has_activity = any(
                int(summary.get(k, 0) or 0) > 0
                for k in ("emails_sent_window", "warmups_window", "replies_sent_window", "rerouted_window", "rescued_window")
            )
            if not has_activity:
                now_str = datetime.now().isoformat()
                set_system_state("last_6h_report_run", now_str)
                return False
            if await notifier.send_daily_digest(summary):
                now_str = datetime.now().isoformat()
                set_system_state("last_6h_report_run", now_str)
                set_system_state("last_digest_run", now_str)
                print(
                    f"[AutoScheduler] 12h Telegram progress report delivered: "
                    f"12h_sent={summary.get('emails_sent_window')} (new={summary.get('new_leads_sent_window')}, fu={summary.get('followups_sent_window')}), "
                    f"today={summary.get('sent_today')}, replied={summary.get('total_replied')}"
                )
                return True
        except Exception as e:
            print(f"[AutoScheduler] 12h report notice: {e}")
        return False

    def _is_peer_warmup_disabled(self) -> bool:
        try:
            from config import settings
            if getattr(settings, "AUTO_WARMUP_ENABLED", True) is False:
                return True
        except Exception:
            pass
        return (get_system_state("disable_peer_warmup", "0") or "").strip().lower() in ("1", "true", "yes")

    async def _maybe_send_warmup_report(self) -> bool:
        """Sends a daily (once every 24h) Warmup report only when warmup is enabled and accounts are warming."""
        if self._is_peer_warmup_disabled():
            return False
        if not self._elapsed_hours_since("last_warmup_report_run", min_hours=24.0):
            return False
        try:
            from core.notifier import notifier
            summary = notifier.build_warmup_report_summary(window_hours=24)
            if not summary.get("inboxes"):
                set_system_state("last_warmup_report_run", datetime.now().isoformat())
                return False
            if await notifier.send_warmup_daily_report(summary):
                set_system_state("last_warmup_report_run", datetime.now().isoformat())
                print(
                    f"[AutoScheduler] 24h Warmup Telegram report delivered: "
                    f"24h_warmups={summary.get('warmup_24h_total')}, inboxes={len(summary.get('inboxes', []))}"
                )
                return True
        except Exception as e:
            print(f"[AutoScheduler] 24h warmup report notice: {e}")
        return False

    def _get_active_campaign_ids(self) -> List[int]:
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM campaigns WHERE status = 'active' ORDER BY id DESC")
            return [int(r["id"]) for r in cursor.fetchall()]
        finally:
            conn.close()

    def _get_primary_active_campaign_id(self) -> Optional[int]:
        ids = self._get_active_campaign_ids()
        return ids[0] if ids else None

    async def trigger_cycle_now(self, trigger_source: str = "auto") -> Dict[str, Any]:
        """Executes warmup, lead replenishment (buffer-aware), cold sequence dispatch, and recovery."""
        cp_chk = self.get_client_checkpoint_state()
        if cp_chk["status"] in ("awaiting_decision", "shutdown_no", "shutdown_no_client") or (cp_chk["due_now"] and cp_chk["status"] == "active"):
            await self._maybe_prompt_60d_client_checkpoint()
            return {"status": "paused_for_60d_checkpoint", "checkpoint": self.get_client_checkpoint_state()}
        if self._cycle_lock.locked():
            return {"status": "already_running", "trigger": trigger_source}

        async with self._cycle_lock:
            print(f"[AutoScheduler] Executing daily cycle (Trigger: {trigger_source})...")
            await self._maybe_send_yesterday_wrapup()
            # Auto-activate today's full-day parallel burst so daily work runs automatically every day
            try:
                from database import get_kill_switch_status as _get_ks
                if not _get_ks():
                    today_pt = datetime.now(PACIFIC_TZ).date().isoformat()
                    if get_system_state("daily_immediate_burst_pt", "") != today_pt:
                        set_system_state("daily_immediate_burst_pt", today_pt)
            except Exception:
                pass
            now_local = datetime.now()
            now_str = now_local.isoformat()

            # 0. Autonomous Account Pool Self-Healing (5.4.5 rolling limit reset ONLY on active accounts)
            try:
                conn_sh = get_connection()
                try:
                    cur_sh = conn_sh.cursor()
                    cur_sh.execute("""
                    UPDATE email_accounts
                    SET health_status = 'healthy',
                        last_error_message = NULL
                    WHERE status = 'active'
                      AND (last_error_message LIKE '%limit reached%' OR last_error_message LIKE '%5.4.5%')
                      AND (last_error_at IS NULL OR last_error_at <= datetime('now', '-20 hours'))
                    """)
                    conn_sh.commit()
                finally:
                    conn_sh.close()
                from core.account_pool import account_pool
                account_pool.check_and_resume_cooldown_accounts()
                account_pool.invalidate_cache()
            except Exception as e:
                print(f"[AutoScheduler] Account self-healing notice: {e}")

            # 1. Peer-to-peer warmup round (skipped cleanly when user disables warmup)
            if (not self._is_peer_warmup_disabled()) and self._hours_since_state("last_warmup_run", min_hours=4.0):
                from core.peer_warmup_engine import peer_warmup_engine
                try:
                    warmup_res = await peer_warmup_engine.execute_p2p_warmup_round()
                    set_system_state("last_warmup_run", now_str)
                    print(f"[AutoScheduler] Peer warmup round completed: {warmup_res}")
                except Exception as e:
                    print(f"[AutoScheduler] Warmup round warning: {e}")

            # 2. Dispatch ready emails FIRST; only block on replenisher when buffer is critically low (<15)
            #    so active 4-min waves finish all daily sends within <=150 mins without stalling on web scrapes.
            res = await sequence_manager.run_daily_outreach_cycle()

            from core.lead_replenisher import lead_replenisher as _lr_now
            _cids_now = self._get_active_campaign_ids()
            _min_buf_now = min((_lr_now.get_uncontacted_lead_count(cid) for cid in _cids_now), default=0) if _cids_now else 0
            added_this_wave = 0
            if _min_buf_now < 15:
                added_this_wave = await self._run_replenish_if_due(now_str)
            elif not self._replenish_task or self._replenish_task.done():
                self._replenish_task = asyncio.create_task(self._run_replenish_if_due(now_str))

            # 3. Immediately dispatch newly replenished Touch 1 leads in the same wave
            if added_this_wave > 0 and account_pool.get_pool_summary(use_cache=False).get("remaining_capacity", 0) > 0:
                res2 = await sequence_manager.run_daily_outreach_cycle()
                res["followups_sent"] = res.get("followups_sent", 0) + res2.get("followups_sent", 0)
                res["new_leads_contacted"] = res.get("new_leads_contacted", 0) + res2.get("new_leads_contacted", 0)
                res["held_outside_hours"] = res2.get("held_outside_hours", res.get("held_outside_hours", 0))
                res["held_cooldown"] = res2.get("held_cooldown", res.get("held_cooldown", 0))
                res["total_sent_today"] = res2.get("total_sent_today", res.get("total_sent_today", 0))
                res["remaining_daily_capacity"] = res2.get("remaining_daily_capacity", res.get("remaining_daily_capacity", 0))

            sent_count = res.get("followups_sent", 0) + res.get("new_leads_contacted", 0)
            held_outside = res.get("held_outside_hours", 0)
            held_cooldown = res.get("held_cooldown", 0)
            remaining_after = res.get("remaining_daily_capacity", 0)

            set_system_state("last_daily_cycle_run", now_str)
            set_system_state("last_cycle_stats", str(res))
            # Preserve per-account 10-minute spacing (600s) and retry cleanly within weekday windows
            if (sent_count > 0 or held_cooldown > 0) and remaining_after > 0:
                eff_cd = int(res.get("effective_cooldown_seconds") or 600)
                min_wait = account_pool.get_min_wait_for_available_account(min_cooldown_seconds=eff_cd)
                max_wait = max(630, eff_cd + 30)
                min_floor = 90
                if min_wait is not None and min_wait > min_floor:
                    retry_secs = max(min_floor, min(max_wait, int(min_wait) + 2))
                elif held_cooldown > 0 and sent_count == 0:
                    retry_secs = max(min_floor, min(max_wait, eff_cd))
                else:
                    retry_secs = min_floor
                self._held_retry_until = datetime.now() + timedelta(seconds=retry_secs)
                print(f"[AutoScheduler] Wave dispatched {sent_count} email(s) (Cooldown-queued: {held_cooldown}, Remaining capacity: {remaining_after}). Next wave in {retry_secs}s.")
            elif held_outside > 0 and remaining_after > 0:
                # Prospects waiting for audience-custom peak reply windows or US business hours
                self._held_retry_until = datetime.now() + timedelta(minutes=8)
                print(f"[AutoScheduler] {held_outside} prospect(s) held for audience peak reply windows (Remaining capacity: {remaining_after}). Retrying in 8 mins.")
                try:
                    pt_now_ev = datetime.now(PACIFIC_TZ)
                    today_pt_ev = pt_now_ev.date().isoformat()
                    tot_ev = int(res.get("total_sent_today", 0) or 0)
                    if pt_now_ev.hour >= 19 and tot_ev > 0 and get_system_state("last_daily_complete_pt_date", "") != today_pt_ev:
                        from core.notifier import notifier
                        ev_msg = (
                            f"✅ <b>Today's Work Done ({today_pt_ev})</b>\n\n"
                            f"Sent <b>{tot_ev}</b> cold outreach email(s) across <b>{res.get('accounts_in_pool', 0)}</b> inbox(es) today "
                            f"(remaining leads held until tomorrow's local window)."
                        )
                        if await notifier.send_telegram_alert(ev_msg):
                            set_system_state("last_daily_complete_pt_date", today_pt_ev)
                            set_system_state("last_daily_wrapup_pt_date", today_pt_ev)
                    elif pt_now_ev.hour >= 20 and tot_ev == 0 and get_system_state("last_daily_idle_alert_pt_date", "") != today_pt_ev:
                        from core.notifier import notifier
                        idle_msg = (
                            f"ℹ️ <b>Daily Status ({today_pt_ev})</b>\n\n"
                            f"Sent <b>0</b> cold email(s) today — {held_outside} prospect(s) held outside send window (capacity: {remaining_after})."
                        )
                        if await notifier.send_telegram_alert(idle_msg):
                            set_system_state("last_daily_idle_alert_pt_date", today_pt_ev)
                except Exception as ev_err:
                    print(f"[AutoScheduler] Evening summary notice: {ev_err}")
            elif remaining_after > 0:
                # Capacity remains today (e.g. replenisher reservoir ran thin); check again promptly
                self._held_retry_until = datetime.now() + timedelta(minutes=4)
                print(f"[AutoScheduler] Capacity remains today ({remaining_after}); retrying lead replenishment & dispatch in 4 mins.")
            else:
                self._held_retry_until = None
                print(f"[AutoScheduler] Daily cycle 100% completed! Next run scheduled after Pacific midnight / 24h.")
                try:
                    today_pt = datetime.now(PACIFIC_TZ).date().isoformat()
                    if get_system_state("last_daily_complete_pt_date", "") != today_pt and res.get("total_sent_today", 0) > 0:
                        from core.notifier import notifier
                        done_msg = (
                            f"✅ <b>Today's Work Done ({today_pt})</b>\n\n"
                            f"Sent all <b>{res.get('total_sent_today', 0)}</b> cold outreach email(s) across "
                            f"<b>{res.get('accounts_in_pool', 0)}</b> inbox(es). Daily quota 100% completed."
                        )
                        if await notifier.send_telegram_alert(done_msg):
                            set_system_state("last_daily_complete_pt_date", today_pt)
                            set_system_state("last_daily_wrapup_pt_date", today_pt)
                except Exception as comp_err:
                    print(f"[AutoScheduler] Completion Telegram notice: {comp_err}")

            # 3b-4: Autonomous Reactivation, Human Followups, Bounce Rescue & SecondBrain
            await self._run_autonomous_background_jobs(now_str)

            # 5. Autonomous 6-Hour Telegram Progress Check-In (also covered continuously by _scheduler_loop)
            await self._maybe_send_periodic_report()

            return res

    async def _run_replenish_if_due(self, now_str: str) -> int:
        """Maintains a campaign-scaled lead reservoir proportioned linearly to each campaign's active inbox fleet."""
        if self._replenish_lock.locked():
            return 0
        from core.lead_replenisher import lead_replenisher
        from core.account_pool import account_pool
        from core.campaign_profile import resolve_profile_for_lead
        async with self._replenish_lock:
            try:
                camp_ids = self._get_active_campaign_ids()
                if not camp_ids:
                    return 0

                camp_plans = []
                any_low = False
                any_critical = False
                today_pt_iso = datetime.now(PACIFIC_TZ).date().isoformat()
                for cid in camp_ids:
                    prof = resolve_profile_for_lead({"campaign_id": cid}, campaign_id=cid)
                    rep_until = str((prof.get("strategy") or {}).get("replenish_until_date") or "").strip()[:10]
                    if rep_until and today_pt_iso > rep_until:
                        continue
                    allow_shared = not bool(prof["strategy"].get("strict_inbox_isolation"))
                    scoped_sum = account_pool.get_pool_summary(
                        allowed_account_ids=prof["allowed_account_ids"],
                        account_tag=prof["account_tag"],
                        allow_shared_fallback=allow_shared,
                    )
                    pool_daily = scoped_sum.get("total_capacity_today", 0) or 30
                    pool_rem = scoped_sum.get("remaining_capacity", 0)
                    if len(camp_ids) > 1 and not prof["allowed_account_ids"] and not prof["account_tag"]:
                        pool_daily = max(20, pool_daily // len(camp_ids))
                        pool_rem = pool_rem // len(camp_ids)
                    camp_threshold = max(20, min(max(pool_daily, pool_rem) * 2, pool_daily + max(40, pool_daily // 4)))
                    current_buf = lead_replenisher.get_uncontacted_lead_count(cid)
                    if current_buf < min(30, max(15, pool_daily // 2)):
                        any_critical = True
                    if current_buf < camp_threshold:
                        any_low = True
                    camp_plans.append((cid, camp_threshold, current_buf))

                is_daily_due = self._hours_since_state("last_replenish_run", min_hours=20.0)
                min_buf_ratio = min((cb / max(1, ct)) for _, ct, cb in camp_plans) if camp_plans else 0.0
                min_gap_hrs = 0.05 if any_critical else (4.0 if min_buf_ratio >= 0.7 else 0.5)
                should_replenish = is_daily_due or any_critical or (
                    any_low and min_buf_ratio < 0.75 and self._hours_since_state("last_replenish_run", min_hours=min_gap_hrs)
                )
                if not should_replenish:
                    return 0
                prev_replenish = (get_system_state("last_replenish_run", "") or "").strip()
                set_system_state("last_replenish_run", now_str)
                total_added = 0
                for cid, camp_threshold, current_buf in camp_plans:
                    if current_buf >= camp_threshold and not is_daily_due:
                        continue
                    deficit = max(15, camp_threshold - current_buf)
                    dynamic_batch = max(15, min(300, deficit))
                    wave_timeout = min(300.0, max(110.0, float(dynamic_batch) * 2.0))
                    replenish_res = await asyncio.wait_for(
                        lead_replenisher.ensure_lead_buffer(
                            campaign_id=cid,
                            min_buffer=camp_threshold,
                            batch_size=dynamic_batch,
                        ),
                        timeout=wave_timeout,
                    )
                    added = int(replenish_res.get("added", 0) or 0)
                    if added > 0:
                        total_added += added
                        print(f"[AutoScheduler] Lead replenishment (campaign #{cid}): +{added} fresh leads added to reservoir (target buffer={camp_threshold}).")
                set_system_state("last_replenish_run", datetime.now().isoformat())
                return total_added
            except asyncio.TimeoutError:
                set_system_state("last_replenish_run", datetime.now().isoformat())
                print("[AutoScheduler] Lead replenishment wave timeboxed cleanly; wrapping.")
            except Exception as e:
                if total_added == 0:
                    set_system_state("last_replenish_run", prev_replenish)
                else:
                    set_system_state("last_replenish_run", datetime.now().isoformat())
                print(f"[AutoScheduler] Lead replenishment notice: {e}")
            return 0

    async def _run_autonomous_background_jobs(self, now_str: str, include_warmup_and_replenish: bool = False):
        """Runs quota-independent self-healing (warmup, bounce rescue, reactivation, SecondBrain, lead buffer)."""
        cp_bg = self.get_client_checkpoint_state()
        if cp_bg["status"] in ("awaiting_decision", "shutdown_no", "shutdown_no_client") or (cp_bg["due_now"] and cp_bg["status"] == "active"):
            return
        if include_warmup_and_replenish:
            if (not self._is_peer_warmup_disabled()) and self._hours_since_state("last_warmup_run", min_hours=4.0):
                try:
                    from core.peer_warmup_engine import peer_warmup_engine
                    warmup_res = await peer_warmup_engine.execute_p2p_warmup_round()
                    set_system_state("last_warmup_run", now_str)
                    print(f"[AutoScheduler] Peer warmup round completed: {warmup_res}")
                except Exception as e:
                    print(f"[AutoScheduler] Warmup round warning: {e}")
            from core.lead_replenisher import lead_replenisher
            cids = self._get_active_campaign_ids()
            min_buf = min((lead_replenisher.get_uncontacted_lead_count(cid) for cid in cids), default=0) if cids else 0
            if min_buf < 15:
                await self._run_replenish_if_due(now_str)
            elif not self._replenish_task or self._replenish_task.done():
                self._replenish_task = asyncio.create_task(self._run_replenish_if_due(now_str))

        if self._hours_since_state("last_reactivation_run", min_hours=2.0):
            try:
                from core.reactivation_agent import reactivation_agent
                react_res = await reactivation_agent.sweep_and_reactivate_leads()
                set_system_state("last_reactivation_run", now_str)
                if react_res.get("reactivated_count", 0) > 0:
                    print(f"[AutoScheduler] Reactivated {react_res['reactivated_count']} stalled lead(s).")
            except Exception as e:
                print(f"[AutoScheduler] Reactivation sweep notice: {e}")

        if self._hours_since_state("last_warm_closer_nudge_run", min_hours=6.0):
            try:
                from core.reply_agent import reply_agent
                nudge_res = await reply_agent.follow_up_stalled_warm_prospects(max_per_sweep=15)
                set_system_state("last_warm_closer_nudge_run", now_str)
                if nudge_res.get("nudged", 0) > 0:
                    print(f"[AutoScheduler] WarmCloser nudged {nudge_res['nudged']} stalled interested prospect(s).")
            except Exception as wc_err:
                print(f"[AutoScheduler] WarmCloser sweep notice: {wc_err}")

        try:
            from core.human_followup_tracker import human_followup_tracker
            hf_res = await human_followup_tracker.check_and_notify_due_followups()
            if hf_res.get("notified", 0) > 0:
                print(f"[AutoScheduler] Sent {hf_res['notified']} human follow-up reminder(s) via Telegram.")
        except Exception as e:
            print(f"[AutoScheduler] Human follow-up tracker notice: {e}")

        try:
            from core.delivery_recovery import heal_misclassified_deliveries_once, repair_orphaned_pipeline_leads, rescue_bounced_leads_batch
            heal_misclassified_deliveries_once()
            repair_orphaned_pipeline_leads()
            if self._hours_since_state("last_bounce_rescue_run", min_hours=1.5):
                rescue_res = await asyncio.wait_for(rescue_bounced_leads_batch(max_leads=5), timeout=45.0)
                set_system_state("last_bounce_rescue_run", now_str)
                if rescue_res.get("rescued", 0) > 0:
                    print(f"[AutoScheduler] BounceRescue recovered {rescue_res['rescued']} alternative contact(s).")
        except asyncio.TimeoutError:
            set_system_state("last_bounce_rescue_run", now_str)
            print("[AutoScheduler] BounceRescue wave timeboxed cleanly (45s).")
        except Exception as e:
            print(f"[AutoScheduler] BounceRescue notice: {e}")

        if self._hours_since_state("last_brain_run", min_hours=20.0):
            try:
                from core.feedback_loop import second_brain
                for cid in (self._get_active_campaign_ids() or [self._get_primary_active_campaign_id()]):
                    if not cid:
                        continue
                    brain_insights = await second_brain.evolve_second_brain(campaign_id=cid)
                    if not brain_insights.get("skipped"):
                        print(f"[AutoScheduler] Second Brain self-improvement (campaign #{cid}) completed: {brain_insights.get('metrics', {}).get('unit_economics', {})}")
                set_system_state("last_brain_run", now_str)
            except Exception as e:
                print(f"[AutoScheduler] Second Brain evolution notice: {e}")

        await self._maybe_notify_campaign_milestones()

    async def _maybe_notify_campaign_milestones(self) -> int:
        """Notifies Telegram & alert email when a campaign finishes new-lead intake or completes all outreach & follow-ups."""
        from core.campaign_profile import parse_strategy_dict
        from core.campaign_media import extract_campaign_rules
        from core.notifier import notifier
        import html as _html

        notified = 0
        today_pt_iso = datetime.now(PACIFIC_TZ).date().isoformat()
        conn = get_connection()
        try:
            camps = [dict(r) for r in conn.execute("SELECT * FROM campaigns WHERE status = 'active' ORDER BY id ASC").fetchall()]
            for camp in camps:
                cid = int(camp["id"])
                strat = parse_strategy_dict(camp.get("strategy_json"))
                rules = extract_campaign_rules(strat)
                rep_until = str(strat.get("replenish_until_date") or "").strip()[:10]
                max_touches = int(rules.get("max_cold_touches") or 5)

                ready_cnt = int(conn.execute(
                    "SELECT COUNT(*) FROM leads WHERE campaign_id = ? AND status IN ('ready_for_outreach', 'audited', 'discovered')",
                    (cid,),
                ).fetchone()[0] or 0)
                pending_fu = int(conn.execute(
                    """
                    SELECT COUNT(*) FROM leads l
                    WHERE l.campaign_id = ? AND l.status = 'contacted' AND COALESCE(l.human_handoff, 0) = 0
                      AND LOWER(TRIM(COALESCE(l.email, ''))) NOT IN (SELECT LOWER(TRIM(email)) FROM suppression_list)
                      AND NOT EXISTS (SELECT 1 FROM outreach ob WHERE ob.lead_id = l.id AND ob.status = 'bounced')
                      AND COALESCE((SELECT MAX(o2.sequence_step) FROM outreach o2 WHERE o2.lead_id = l.id AND o2.status = 'sent' AND COALESCE(o2.is_warmup, 0) = 0), 0) < ?
                    """,
                    (cid, max_touches),
                ).fetchone()[0] or 0)
                stats_row = conn.execute(
                    """
                    SELECT
                        SUM(CASE WHEN o.status = 'sent' AND COALESCE(o.is_warmup, 0) = 0 THEN 1 ELSE 0 END) AS sent_cnt,
                        COUNT(DISTINCT CASE WHEN o.status = 'sent' AND COALESCE(o.is_warmup, 0) = 0 THEN o.lead_id END) AS reached_cnt
                    FROM outreach o
                    JOIN leads l ON l.id = o.lead_id
                    WHERE l.campaign_id = ?
                    """,
                    (cid,),
                ).fetchone()
                sent_cnt = int((stats_row["sent_cnt"] if stats_row else 0) or 0)
                reached_cnt = int((stats_row["reached_cnt"] if stats_row else 0) or 0)
                replied_cnt = int(conn.execute(
                    "SELECT COUNT(*) FROM leads WHERE campaign_id = ? AND status IN ('replied', 'hot_deal_in_progress', 'interested', 'meeting_booked', 'call_booked', 'trial_active', 'won')",
                    (cid,),
                ).fetchone()[0] or 0)
                booked_cnt = int(conn.execute(
                    "SELECT COUNT(*) FROM leads WHERE campaign_id = ? AND status IN ('meeting_booked', 'call_booked', 'trial_active', 'won')",
                    (cid,),
                ).fetchone()[0] or 0)

                if rep_until and today_pt_iso > rep_until and sent_cnt > 0 and not get_system_state(f"camp_intake_done_{cid}", ""):
                    intake_msg = (
                        f"📅 <b>Campaign #{cid} New-Lead Window Complete ({rep_until})</b>\n\n"
                        f"<b>{_html.escape(str(camp.get('name') or 'Campaign'))}</b> stopped seeding new Touch-1 leads after {rep_until}.\n"
                        f"• Reached so far: <b>{reached_cnt}</b> owners ({sent_cnt} emails) | Replies: <b>{replied_cnt}</b> | Booked/Won: <b>{booked_cnt}</b>\n"
                        f"• Remaining queue: {ready_cnt} queued + {pending_fu} active follow-up threads (finishing automatically)."
                    )
                    if await notifier.send_telegram_alert(intake_msg, dedup_key=f"camp_intake_done_{cid}", dedup_hours=168):
                        set_system_state(f"camp_intake_done_{cid}", today_pt_iso)
                        notified += 1

                if sent_cnt > 0 and ready_cnt == 0 and pending_fu == 0 and ((not rep_until) or today_pt_iso > rep_until):
                    if not get_system_state(f"camp_completed_{cid}", ""):
                        done_msg = (
                            f"🏁 <b>Campaign #{cid} Completed!</b>\n\n"
                            f"<b>{_html.escape(str(camp.get('name') or 'Campaign'))}</b> finished all outreach and follow-ups.\n"
                            f"• Unique Leads Reached: <b>{reached_cnt}</b>\n"
                            f"• Total Cold Emails &amp; Follow-ups Sent: <b>{sent_cnt}</b>\n"
                            f"• Replies: <b>{replied_cnt}</b> | Meetings / Trials / Won: <b>{booked_cnt}</b>"
                        )
                        tg_ok = await notifier.send_telegram_alert(done_msg, dedup_key=f"camp_completed_{cid}", dedup_hours=720)
                        try:
                            await notifier.send_personal_email_alert(
                                f"Campaign #{cid} Completed: {camp.get('name') or 'Outreach Campaign'}",
                                f"Campaign #{cid} ({camp.get('name')}) is 100% finished.\nUnique Leads Reached: {reached_cnt}\nTotal Emails Sent: {sent_cnt}\nReplies: {replied_cnt}\nBooked/Won: {booked_cnt}",
                            )
                        except Exception:
                            pass
                        from config import settings as _cfg_s
                        has_tg = bool(getattr(_cfg_s, "TELEGRAM_BOT_TOKEN", "") and getattr(_cfg_s, "TELEGRAM_CHAT_ID", ""))
                        if tg_ok or (not has_tg):
                            conn.execute("UPDATE campaigns SET status = 'completed' WHERE id = ?", (cid,))
                            conn.commit()
                            set_system_state(f"camp_completed_{cid}", today_pt_iso)
                            notified += 1
        finally:
            conn.close()
        return notified

    async def _imap_loop(self):
        """Dedicated continuous 90-second inbox listener so reply closing & Telegram alerts never stall when laptop is open."""
        from core.imap_poller import imap_poller
        await asyncio.sleep(1.5)
        while self._is_active:
            try:
                await imap_poller.poll_all_accounts()
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"[AutoScheduler] IMAP poll loop warning: {e}")
            try:
                await asyncio.sleep(90)
            except asyncio.CancelledError:
                break

    async def _scheduler_loop(self):
        """Main persistent outreach & business-hour retry worker loop."""
        # 1. Resume elapsed cooldowns BEFORE boot catch-up so recovered accounts join immediately
        await asyncio.sleep(5)
        try:
            from core.account_pool import account_pool
            account_pool.check_and_resume_cooldown_accounts()
        except Exception:
            pass
        try:
            await self._maybe_prompt_60d_client_checkpoint()
        except Exception as cp_err:
            print(f"[AutoScheduler] 60d client checkpoint notice: {cp_err}")
        if self.should_run_today():
            print("[AutoScheduler] System boot check: triggering immediate catch-up check...")
            try:
                await self.trigger_cycle_now(trigger_source="boot_catchup")
            except Exception as e:
                print(f"[AutoScheduler] Error during boot catch-up: {e}")

        # 2. Continuous 60s check for daily cycle, 15m timezone retries, 6h progress, & 24h warmup report
        await self._maybe_send_periodic_report()
        await self._maybe_send_warmup_report()
        import time as _time
        while self._is_active:
            try:
                sleep_start = _time.time()
                await asyncio.sleep(20)
                sleep_end = _time.time()
                elapsed_sleep = sleep_end - sleep_start

                # Wake/resume catchup whenever laptop re-opens after sleep (>2m), plus alert after >=15m standby
                if elapsed_sleep > 120.0:
                    asleep_mins = max(2, int(round((elapsed_sleep - 20.0) / 60.0)))
                    self._held_retry_until = None
                    print(f"[AutoScheduler] ⚡ System resumed from sleep/standby (was suspended ~{asleep_mins}m); polling all inboxes & accelerating catch-up.")
                    try:
                        from core.imap_poller import imap_poller
                        await imap_poller.poll_all_accounts()
                    except Exception as poll_err:
                        print(f"[AutoScheduler] Wake inbox poll notice: {poll_err}")
                    if elapsed_sleep > 960.0 and not self._is_quiet_mode():
                        try:
                            from core.notifier import notifier
                            await notifier.send_wake_alert(asleep_minutes=max(15, asleep_mins))
                        except Exception as e:
                            print(f"[AutoScheduler] Wake alert error: {e}")

                from core.account_pool import account_pool
                account_pool.check_and_resume_cooldown_accounts()
                loop = asyncio.get_running_loop()
                recovered_emails = await loop.run_in_executor(None, account_pool.auto_retry_auth_required_accounts)
                if recovered_emails:
                    self._held_retry_until = None
                    try:
                        from core.imap_poller import imap_poller
                        await imap_poller.poll_all_accounts()
                    except Exception:
                        pass
                    try:
                        import html as _html
                        from core.notifier import notifier
                        for email_name in recovered_emails:
                            alert_text = (
                                f"🎉 <b>[Inbox Auto-Recovered]</b>\n\n"
                                f"Account <code>{_html.escape(str(email_name))}</code> successfully reconnected and authenticated!\n"
                                f"Account has been automatically restored to the <b>ACTIVE</b> pool."
                            )
                            await notifier.send_telegram_alert(alert_text)
                    except Exception as notify_err:
                        print(f"[AutoScheduler] Recovery Telegram alert notice: {notify_err}")

                await self._maybe_send_yesterday_wrapup()
                await self._maybe_send_periodic_report()
                await self._maybe_send_warmup_report()
                await self._maybe_prompt_60d_client_checkpoint()

                if self._hours_since_state("last_human_followup_run", min_hours=0.25):
                    try:
                        from core.human_followup_tracker import human_followup_tracker
                        await human_followup_tracker.check_and_notify_due_followups()
                        set_system_state("last_human_followup_run", datetime.now().isoformat())
                    except Exception as hf_err:
                        print(f"[AutoScheduler] Human follow-up loop notice: {hf_err}")

                # Periodic DB WAL checkpoint, stale chat session cleanup & rolling 5-day backup
                if self._hours_since_state("last_db_maintenance_run", min_hours=12.0):
                    def _run_db_maint():
                        import shutil
                        from pathlib import Path
                        from config import settings
                        c_m = get_connection()
                        try:
                            c_m.execute("PRAGMA wal_checkpoint(PASSIVE)")
                            c_m.execute("DELETE FROM system_state WHERE key LIKE 'chat_session:%' AND updated_at <= datetime('now', '-14 days')")
                            c_m.commit()
                        finally:
                            c_m.close()
                        db_p = Path(settings.DATABASE_PATH)
                        if db_p.exists():
                            bk_dir = db_p.parent / "backups"
                            bk_dir.mkdir(parents=True, exist_ok=True)
                            day_tag = datetime.now().strftime("%Y%m%d")
                            bk_target = bk_dir / f"gtm_agent_{day_tag}.db"
                            if not bk_target.exists():
                                shutil.copy2(db_p, bk_target)
                            old_bks = sorted(bk_dir.glob("gtm_agent_*.db"), reverse=True)[5:]
                            for ob in old_bks:
                                ob.unlink(missing_ok=True)
                    try:
                        await loop.run_in_executor(None, _run_db_maint)
                        set_system_state("last_db_maintenance_run", datetime.now().isoformat())
                    except Exception as m_err:
                        print(f"[AutoScheduler] DB maintenance notice: {m_err}")

                # Autonomous Deliverability Sweeper: runs only when peer warmup is active
                if (not self._is_peer_warmup_disabled()) and self._hours_since_state("last_warmup_sweep_run", min_hours=2.0):
                    try:
                        from core.peer_warmup_engine import peer_warmup_engine
                        if not getattr(self, "_warmup_sweep_task", None) or self._warmup_sweep_task.done():
                            self._warmup_sweep_task = loop.create_task(peer_warmup_engine.sweep_and_heal_warmup_threads())
                            set_system_state("last_warmup_sweep_run", datetime.now().isoformat())
                    except Exception as e:
                        print(f"[AutoScheduler] Warmup deliverability sweep notice: {e}")

                # Run outreach cycle when due OR quota-independent maintenance on idle ticks (never race both on the same tick)
                if self.should_run_today() and not (self._held_retry_until and datetime.now() < self._held_retry_until):
                    if not getattr(self, "_active_cycle_task", None) or self._active_cycle_task.done():
                        print("[AutoScheduler] Running due outreach cycle check...")
                        self._active_cycle_task = loop.create_task(self.trigger_cycle_now(trigger_source="scheduled_24h"))
                elif not self._cycle_lock.locked() and (not getattr(self, "_active_cycle_task", None) or self._active_cycle_task.done()):
                    if not getattr(self, "_bg_jobs_task", None) or self._bg_jobs_task.done():
                        self._bg_jobs_task = loop.create_task(
                            self._run_autonomous_background_jobs(datetime.now().isoformat(), include_warmup_and_replenish=True)
                        )

                # Non-blocking independent Social Reachout cadence (completely decoupled from 30/d Gmail rules)
                try:
                    import time as _time
                    from database import get_social_pause_status, get_kill_switch_status
                    now_mono = _time.monotonic()
                    if not get_social_pause_status() and not get_kill_switch_status():
                        last_soc = float(getattr(self, "_last_social_wave_at", 0.0) or 0.0)
                        if (now_mono - last_soc) >= 720.0:
                            if not getattr(self, "_social_cycle_task", None) or self._social_cycle_task.done():
                                self._last_social_wave_at = now_mono
                                from core.social_sequence_manager import social_sequence_manager
                                self._social_cycle_task = loop.create_task(
                                    social_sequence_manager.run_social_wave(limit_per_wave=10, enforce_daytime=True)
                                )
                        last_pol = float(getattr(self, "_last_social_poll_at", 0.0) or 0.0)
                        if (now_mono - last_pol) >= 1500.0:
                            if not getattr(self, "_social_poll_task", None) or self._social_poll_task.done():
                                self._last_social_poll_at = now_mono
                                from core.social_reply_poller import social_reply_poller
                                self._social_poll_task = loop.create_task(social_reply_poller.poll_all_automated_inboxes())
                        last_cnt = float(getattr(self, "_last_social_content_at", 0.0) or 0.0)
                        if (now_mono - last_cnt) >= 1800.0:
                            if not getattr(self, "_social_content_task", None) or self._social_content_task.done():
                                self._last_social_content_at = now_mono
                                from core.social_content_engine import run_scheduled_post_and_engagement_cycle
                                self._social_content_task = loop.create_task(
                                    asyncio.to_thread(run_scheduled_post_and_engagement_cycle)
                                )
                except Exception as soc_exc:
                    print(f"[AutoScheduler] Social loop notice: {soc_exc}")

            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"[AutoScheduler] Error in scheduler loop: {e}")
                await asyncio.sleep(60)

    def get_status(self) -> Dict[str, Any]:
        last_run = get_system_state("last_daily_cycle_run", "Never")
        last_stats = get_system_state("last_cycle_stats", "{}")

        from core.account_pool import account_pool
        from core.lead_replenisher import lead_replenisher
        pool_summary = account_pool.get_pool_summary()
        total_cap = int(pool_summary.get("total_capacity_today", 0) or 0)
        sent_today = int(pool_summary.get("total_sent_today", 0) or 0)
        remaining_cap = int(pool_summary.get("remaining_capacity", 0) or 0)
        accounts_list = pool_summary.get("accounts") or []
        active_accs = sum(1 for a in accounts_list if a.get("status") == "active" and not a.get("is_backup"))
        backup_accs = int(pool_summary.get("backup_accounts", 0) or 0)
        total_accs = int(pool_summary.get("total_accounts", len(accounts_list)) or 0)

        if self._held_retry_until and datetime.now() < self._held_retry_until:
            next_run = f"Next wave / recheck {self._held_retry_until.strftime('%I:%M %p')}"
        elif remaining_cap > 0 and total_cap > 0:
            next_run = "Next wave pending (~1-15m cooldown/business hours)"
        else:
            try:
                pt_now = datetime.now(PACIFIC_TZ)
                pt_next = (pt_now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
                next_run = pt_next.astimezone().strftime("%Y-%m-%d %I:%M %p")
            except Exception:
                next_run = "Next Pacific Midnight"

        eff_quota = max(total_cap, sent_today + remaining_cap)
        raw_pct = round((sent_today / eff_quota) * 100.0, 1) if eff_quota > 0 else 100.0
        comp_pct = min(99.9, raw_pct) if remaining_cap > 0 else 100.0
        camp_ids = self._get_active_campaign_ids()
        camp_id = camp_ids[0] if camp_ids else None
        ready_buf = sum(lead_replenisher.get_uncontacted_lead_count(cid) for cid in camp_ids)
        waiting_hours = bool(self._held_retry_until and datetime.now() < self._held_retry_until and (remaining_cap > 0) and ("held_outside_hours" in str(last_stats)) and ("'new_leads_contacted': 0" in str(last_stats) and "'followups_sent': 0" in str(last_stats)))
        audience_windows_info: Dict[str, Any] = {}
        active_allow_weekends = False
        if camp_id is not None:
            try:
                from core.timezone_helper import resolve_audience_windows
                from core.campaign_profile import resolve_campaign_profile
                c_aud = get_connection()
                try:
                    c_row = c_aud.execute(
                        "SELECT name, icp_description, strategy_json FROM campaigns WHERE id = ?",
                        (camp_id,),
                    ).fetchone()
                finally:
                    c_aud.close()
                if c_row:
                    ind_txt = f"{c_row['icp_description'] or ''} {c_row['name'] or ''}"
                    prof_st = resolve_campaign_profile(campaign_id=camp_id, icp=ind_txt, strategy_json=c_row["strategy_json"])
                    active_allow_weekends = bool(prof_st.get("allow_weekends") or prof_st.get("allow_sundays"))
                    aud = resolve_audience_windows(
                        industry=ind_txt,
                        campaign_id=camp_id,
                        strategy_json=c_row["strategy_json"],
                    )
                    audience_windows_info = {
                        "source": aud["source"],
                        "industry_key": aud["industry_key"],
                        "windows_local": [f"{int(s):02d}:{int(round((s % 1)*60)):02d}-{int(e):02d}:{int(round((e % 1)*60)):02d}" for s, e in aud["windows"]],
                    }
            except Exception:
                audience_windows_info = {}

        if active_allow_weekends and audience_windows_info.get("windows_local"):
            win_str = ", ".join(audience_windows_info["windows_local"])
            send_window_label = f"All days (incl. weekends), {win_str} prospect local time"
        else:
            send_window_label = "Weekdays only (Mon-Fri), 5:00 AM - 12:00 PM prospect local time"

        return {
            "daemon_running": self._is_active,
            "last_run": last_run,
            "next_scheduled_run": next_run,
            "check_interval_seconds": self._check_interval_seconds,
            "laptop_reboot_resilient": True,
            "waiting_for_business_hours": waiting_hours,
            "active_accounts": active_accs,
            "backup_accounts": backup_accs,
            "total_accounts": total_accs,
            "max_emails_per_inbox_per_day": 30,
            "per_inbox_interval_seconds": 600,
            "send_window_rule": send_window_label,
            "plain_text_only": True,
            "zero_links_first_email": True,
            "open_tracking_enabled": False,
            "fleet_bounce_metrics": pool_summary.get("fleet_bounce_metrics") or {},
            "sent_today": sent_today,
            "daily_quota_total": eff_quota,
            "remaining_daily_capacity": remaining_cap,
            "daily_completion_pct": comp_pct,
            "daily_work_complete": (eff_quota > 0 and remaining_cap == 0),
            "ready_leads_buffer": ready_buf,
            "audience_send_windows": audience_windows_info,
            "social_paused": self._get_social_paused_safe(),
            "social_pool": self._get_social_pool_safe(),
            "client_checkpoint": self.get_client_checkpoint_state(),
            "last_cycle_summary": last_stats
        }

    def _get_social_paused_safe(self) -> bool:
        try:
            from database import get_social_pause_status
            return get_social_pause_status()
        except Exception:
            return False

    def _get_social_pool_safe(self) -> Dict[str, Any]:
        try:
            from core.social_pool import social_pool
            sp = social_pool.get_pool_summary()
            return {
                "total_accounts": sp.get("total_accounts", 0),
                "active_accounts": sp.get("active_accounts", 0),
                "backup_accounts": sp.get("backup_accounts", 0),
                "total_dm_capacity_today": sp.get("total_dm_capacity_today", 0),
                "total_dm_sent_today": sp.get("total_dm_sent_today", 0),
            }
        except Exception:
            return {}

auto_scheduler = AutoScheduler()
