import asyncio
from datetime import datetime, date, timedelta, timezone
from typing import Dict, Any, Optional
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
        self._cycle_lock: asyncio.Lock = asyncio.Lock()
        self._is_active: bool = False
        self._check_interval_seconds: int = 900  # Retry every 15 mins while waiting for US hours
        self._held_retry_until: Optional[datetime] = None

    def start(self):
        """Starts the autonomous background scheduling and continuous inbox polling loops."""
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
        print("[AutoScheduler] 24-Hour autonomous outreach daemon started.")

    def stop(self):
        """Stops the scheduler and inbox polling loops."""
        self._is_active = False
        try:
            from core.power_manager import disable_always_on
            disable_always_on()
        except Exception:
            pass
        if self._task:
            self._task.cancel()
        if self._imap_task:
            self._imap_task.cancel()
        print("[AutoScheduler] Daemon paused.")

    def request_early_cycle(self, reason: str = "account_pool_updated"):
        """Wakes up an active daemon cycle promptly when new accounts are added or resumed."""
        if not self._is_active:
            return
        self._held_retry_until = None
        if not self._cycle_lock.locked():
            asyncio.create_task(self.trigger_cycle_now(trigger_source=reason))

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

    def should_run_today(self) -> bool:
        """
        Determines if an outreach cycle should run:
        1. Always runs if US Pacific calendar day has rolled over.
        2. If same Pacific day, checks if active pool has remaining sending capacity (> 0)
           and at least 20 minutes elapsed since the last batch, dispatching paced waves throughout the day!
        3. Failsafe: runs if >= 20 hours elapsed.
        """
        last_str = get_system_state("last_daily_cycle_run", "")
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

            # If same day, check if pool still has remaining quota and 20m cooldown elapsed
            from core.account_pool import account_pool
            pool_summary = account_pool.get_pool_summary()
            if pool_summary.get("remaining_capacity", 0) > 0 and elapsed_minutes >= 20.0:
                return True

            return elapsed_minutes >= (20.0 * 60.0)
        except Exception:
            return True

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

    async def _maybe_send_periodic_report(self) -> bool:
        """Sends a 6-hour autonomous progress & email report on Telegram."""
        if not self._elapsed_hours_since("last_6h_report_run", min_hours=6.0):
            return False
        try:
            from core.notifier import notifier
            summary = notifier.build_daily_digest_summary(window_hours=6)
            if await notifier.send_daily_digest(summary):
                now_str = datetime.now().isoformat()
                set_system_state("last_6h_report_run", now_str)
                set_system_state("last_digest_run", now_str)
                print(
                    f"[AutoScheduler] 6h Telegram progress report delivered: "
                    f"6h_sent={summary.get('emails_sent_window')} (new={summary.get('new_leads_sent_window')}, fu={summary.get('followups_sent_window')}), "
                    f"today={summary.get('sent_today')}, replied={summary.get('total_replied')}"
                )
                return True
        except Exception as e:
            print(f"[AutoScheduler] 6h report notice: {e}")
        return False

    async def _maybe_send_warmup_report(self) -> bool:
        """Sends a daily (once every 24h) Warmup Readiness & Days-Left-to-30/day report on Telegram."""
        if not self._elapsed_hours_since("last_warmup_report_run", min_hours=24.0):
            return False
        try:
            from core.notifier import notifier
            summary = notifier.build_warmup_report_summary(window_hours=24)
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

    async def _maybe_run_daily_promo(self) -> bool:
        """Runs the 90-day promo article publisher once per day if scripts/promo_agent.py is present."""
        if not self._hours_since_state("last_promo_run", min_hours=20.0):
            return False
        try:
            from scripts.promo_agent import run_daily_promo
        except ImportError:
            return False
        try:
            res = await run_daily_promo(dry_run=False)
            set_system_state("last_promo_run", datetime.now().isoformat())
            print(f"[AutoScheduler] Daily promo article check: {res.get('status')} (Day {res.get('day_number', '-')})")
            return True
        except Exception as e:
            print(f"[AutoScheduler] Daily promo article notice: {e}")
        return False

    def _get_primary_active_campaign_id(self) -> Optional[int]:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM campaigns WHERE status = 'active' ORDER BY id ASC LIMIT 1")
        row = cursor.fetchone()
        conn.close()
        return row["id"] if row else None

    async def trigger_cycle_now(self, trigger_source: str = "auto") -> Dict[str, Any]:
        """Executes warmup (1x/day), lead replenishment (buffer-aware), and cold sequence dispatch."""
        if self._cycle_lock.locked() and trigger_source in ("scheduled_24h", "boot_catchup", "account_pool_updated", "account_resumed"):
            return {"status": "already_running", "trigger": trigger_source}

        async with self._cycle_lock:
            print(f"[AutoScheduler] Executing daily cycle (Trigger: {trigger_source})...")
            now_local = datetime.now()
            now_str = now_local.isoformat()

            # 0. Autonomous Account Pool Self-Healing on each new day
            try:
                conn_sh = get_connection()
                cur_sh = conn_sh.cursor()
                cur_sh.execute("""
                UPDATE email_accounts
                SET status = 'active',
                    health_status = 'healthy',
                    last_error_message = NULL
                WHERE status IN ('active', 'degraded')
                  AND (last_error_message LIKE '%limit reached%' OR last_error_message LIKE '%5.4.5%')
                  AND (last_error_at IS NULL OR last_error_at <= datetime('now', '-20 hours'))
                """)
                conn_sh.commit()
                conn_sh.close()
            except Exception as e:
                print(f"[AutoScheduler] Account self-healing notice: {e}")

            # 1. Peer-to-peer warmup round (runs every 4h to build natural multi-touch engagement across inboxes)
            if self._hours_since_state("last_warmup_run", min_hours=4.0):
                from core.peer_warmup_engine import peer_warmup_engine
                try:
                    warmup_res = await peer_warmup_engine.execute_p2p_warmup_round()
                    set_system_state("last_warmup_run", now_str)
                    print(f"[AutoScheduler] Peer warmup round completed: {warmup_res}")
                except Exception as e:
                    print(f"[AutoScheduler] Warmup round warning: {e}")

            # 2. Autonomous Lead Reservoir Replenishment (scales dynamically up to 600+/day across 20+ accounts)
            from core.lead_replenisher import lead_replenisher
            from core.account_pool import account_pool
            try:
                pool_summary = account_pool.get_pool_summary()
                daily_cap = pool_summary.get("total_capacity_today", 30)
                remaining_cap = pool_summary.get("remaining_capacity", 0)
                camp_id = self._get_primary_active_campaign_id()
                if camp_id is not None:
                    current_buf = lead_replenisher.get_uncontacted_lead_count(camp_id)
                    low_threshold = max(20, int(daily_cap * 0.5))
                    low_buffer = (current_buf < low_threshold) and remaining_cap > 0
                    should_replenish = self._hours_since_state("last_replenish_run", min_hours=20.0) or (
                        low_buffer and self._hours_since_state("last_replenish_run", min_hours=1.0)
                    )
                    if should_replenish:
                        target_buffer = max(40, int(daily_cap * 1.5))
                        dynamic_batch = max(25, min(max(daily_cap, 60), 150))
                        replenish_res = await lead_replenisher.ensure_lead_buffer(
                            campaign_id=camp_id,
                            min_buffer=target_buffer,
                            batch_size=dynamic_batch,
                        )
                        set_system_state("last_replenish_run", now_str)
                        if replenish_res.get("added", 0) > 0:
                            print(f"[AutoScheduler] Lead replenishment: +{replenish_res['added']} fresh leads added to reservoir.")
            except Exception as e:
                print(f"[AutoScheduler] Lead replenishment notice: {e}")

            # 3. Execute cold sequence follow-ups and fresh outreach
            res = await sequence_manager.run_daily_outreach_cycle()
            sent_count = res.get("followups_sent", 0) + res.get("new_leads_contacted", 0)
            held_outside = res.get("held_outside_hours", 0)
            remaining_after = res.get("remaining_daily_capacity", 0)

            if held_outside > 0 and (sent_count == 0 or remaining_after > 0):
                # Leads in later US timezones are still waiting to open today; retry in 15 mins without locking the day
                self._held_retry_until = now_local + timedelta(minutes=15)
                set_system_state("last_cycle_stats", str(res))
                print(f"[AutoScheduler] {held_outside} prospect(s) held outside US business hours (Remaining capacity: {remaining_after}). Retrying automatically in 15 mins.")
            else:
                self._held_retry_until = None
                set_system_state("last_daily_cycle_run", now_str)
                set_system_state("last_cycle_stats", str(res))
                print(f"[AutoScheduler] Daily cycle completed. Next run scheduled after Pacific midnight / 24h.")

            # 3b. Autonomous 7-Day Ghosted Lead Reactivation Sweep
            try:
                from core.reactivation_agent import reactivation_agent
                react_res = await reactivation_agent.sweep_and_reactivate_leads()
                if react_res.get("reactivated_count", 0) > 0:
                    print(f"[AutoScheduler] Reactivated {react_res['reactivated_count']} stalled lead(s).")
            except Exception as e:
                print(f"[AutoScheduler] Reactivation sweep notice: {e}")

            # 4. Autonomous Second Brain OS Evolution (max once per day)
            if self._hours_since_state("last_brain_run", min_hours=20.0):
                try:
                    from core.feedback_loop import second_brain
                    brain_insights = await second_brain.evolve_second_brain()
                    set_system_state("last_brain_run", now_str)
                    print(f"[AutoScheduler] Second Brain self-improvement completed: {brain_insights.get('metrics', {}).get('unit_economics', {})}")
                except Exception as e:
                    print(f"[AutoScheduler] Second Brain evolution notice: {e}")

            # 5. Autonomous 6-Hour Telegram Progress Check-In (also covered continuously by _scheduler_loop)
            await self._maybe_send_periodic_report()

            return res

    async def _imap_loop(self):
        """Dedicated continuous 2.5-minute inbox listener so reply closing & Telegram alerts never stall during sends."""
        from core.imap_poller import imap_poller
        await asyncio.sleep(8)
        while self._is_active:
            try:
                await imap_poller.poll_all_accounts()
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"[AutoScheduler] IMAP poll loop warning: {e}")
            try:
                await asyncio.sleep(150)
            except asyncio.CancelledError:
                break

    async def _scheduler_loop(self):
        """Main persistent outreach & business-hour retry worker loop."""
        # 1. Boot-up Catch-Up Check: If laptop was turned off and missed a cycle, run immediately
        await asyncio.sleep(5)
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
                await asyncio.sleep(60)
                sleep_end = _time.time()
                elapsed_sleep = sleep_end - sleep_start

                # Only if the 60s sleep itself took > 180s did the OS actually suspend execution (real Modern Standby / Sleep)
                if elapsed_sleep > 180.0:
                    asleep_mins = max(1, int(round((elapsed_sleep - 60.0) / 60.0)))
                    print(f"[AutoScheduler] ⚡ System resumed from real sleep/standby (was suspended for ~{asleep_mins} mins).")
                    try:
                        from core.notifier import notifier
                        await notifier.send_wake_alert(asleep_minutes=asleep_mins)
                    except Exception as e:
                        print(f"[AutoScheduler] Wake alert error: {e}")

                from core.account_pool import account_pool
                account_pool.check_and_resume_cooldown_accounts()
                loop = asyncio.get_running_loop()
                recovered_emails = await loop.run_in_executor(None, account_pool.auto_retry_auth_required_accounts)
                if recovered_emails:
                    try:
                        from core.notifier import notifier
                        for email_name in recovered_emails:
                            alert_text = (
                                f"🎉 <b>[Inbox Auto-Recovered]</b>\n\n"
                                f"Account <code>{email_name}</code> successfully reconnected and authenticated!\n"
                                f"Account has been automatically restored to the <b>ACTIVE</b> pool."
                            )
                            await notifier.send_telegram_alert(alert_text)
                    except Exception as notify_err:
                        print(f"[AutoScheduler] Recovery Telegram alert notice: {notify_err}")

                await self._maybe_send_periodic_report()
                await self._maybe_send_warmup_report()
                await self._maybe_run_daily_promo()

                # Autonomous Deliverability Sweeper: guarantees 100% of peer warmup emails are read, starred, and replied
                if self._hours_since_state("last_warmup_sweep_run", min_hours=2.0):
                    try:
                        from core.peer_warmup_engine import peer_warmup_engine
                        loop.create_task(peer_warmup_engine.sweep_and_heal_warmup_threads())
                        set_system_state("last_warmup_sweep_run", datetime.now().isoformat())
                    except Exception as e:
                        print(f"[AutoScheduler] Warmup deliverability sweep notice: {e}")

                if self.should_run_today():
                    if self._held_retry_until and datetime.now() < self._held_retry_until:
                        continue
                    print("[AutoScheduler] Running due outreach cycle check...")
                    await self.trigger_cycle_now(trigger_source="scheduled_24h")

            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"[AutoScheduler] Error in scheduler loop: {e}")
                await asyncio.sleep(60)

    def get_status(self) -> Dict[str, Any]:
        last_run = get_system_state("last_daily_cycle_run", "Never")
        last_stats = get_system_state("last_cycle_stats", "{}")

        if self._held_retry_until and datetime.now() < self._held_retry_until:
            next_run = f"Waiting US Hours (recheck {self._held_retry_until.strftime('%I:%M %p')})"
        else:
            next_run = "Calculating..."
            if last_run != "Never":
                try:
                    lr_dt = datetime.fromisoformat(last_run)
                    next_dt = lr_dt + timedelta(hours=24)
                    next_run = next_dt.strftime("%Y-%m-%d %I:%M %p")
                except Exception:
                    pass

        return {
            "daemon_running": self._is_active,
            "last_run": last_run,
            "next_scheduled_run": next_run,
            "check_interval_seconds": self._check_interval_seconds,
            "laptop_reboot_resilient": True,
            "waiting_for_business_hours": bool(self._held_retry_until and datetime.now() < self._held_retry_until),
            "last_cycle_summary": last_stats
        }

auto_scheduler = AutoScheduler()
