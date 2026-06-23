import logging
import os
import threading
import time

from django.apps import AppConfig
from django.conf import settings

log = logging.getLogger(__name__)

# Module-level guard so the tick thread is started at most once per process.
_tick_started = False

# Site-visit IP pipeline cadence trackers (workstation in-process tick).
#  * _ip_report_next_ts — epoch seconds; the property-IP report email is polled
#    every IP_REPORT_POLL_SECONDS so a Monday report loads within minutes of
#    arrival. The command dedups on the email (cheap metadata-only check), so
#    frequent polling only writes the DB when a fresh report appears.
#  * _signin_sync_last_date — the daily Entra sign-in pull + matcher runs once
#    per calendar day.
_ip_report_next_ts = [0.0]
_signin_sync_last_date = [None]
_missing_report_alert_last_date = [None]
IP_REPORT_POLL_SECONDS = 15 * 60


class MyPipelineConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "mypipeline"

    def ready(self):
        self._maybe_start_inprocess_tick()

    def _maybe_start_inprocess_tick(self):
        """Drive the pipeline back-half (tester-approved merges + fan-out
        reconcile) from inside the workstation web process.

        WHY in-process: the remote Z:\\app scheduler runs on a different
        machine that can neither import this project (it's on the workstation's
        OneDrive) nor reach this runserver. The workstation Django process has
        everything, so a small background tick here is the cleanest driver —
        no per-job schtask, no external scheduler.

        Gated by settings.PIPELINE_INPROCESS_TICK_ENABLED, which is enabled
        ONLY in the workstation .env (default off), so this never spawns on the
        test/prod app servers when this code deploys there.
        """
        global _tick_started
        if not getattr(settings, "PIPELINE_INPROCESS_TICK_ENABLED", False):
            return
        # Under `runserver`, the autoreloader runs ready() twice — once in the
        # watcher parent (RUN_MAIN unset) and once in the serving child
        # (RUN_MAIN="true"). Only start in the child. (For management commands
        # like migrate/shell RUN_MAIN is also unset, so the tick won't run.)
        if os.environ.get("RUN_MAIN") != "true":
            return
        if _tick_started:
            return
        _tick_started = True

        interval = int(getattr(settings, "PIPELINE_INPROCESS_TICK_SECONDS", 120))
        t = threading.Thread(
            target=self._tick_loop, args=(interval,),
            name="pipeline-inprocess-tick", daemon=True,
        )
        t.start()
        log.info("pipeline in-process tick started (every %ss)", interval)

    @staticmethod
    def _tick_loop(interval):
        from datetime import datetime, timezone
        from pathlib import Path

        heartbeat = Path(r"Z:\app\scheduler\logs\pipeline_inprocess_tick.log")

        def _beat(msg):
            try:
                ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
                with heartbeat.open("a", encoding="utf-8") as f:
                    f.write(f"{ts} {msg}\n")
            except OSError:
                pass  # heartbeat is best-effort observability, never fatal

        # Let startup (cache warm, etc.) settle before the first tick.
        time.sleep(30)
        _beat("tick loop started")
        while True:
            reconciled = merges = "?"
            try:
                from mypipeline.agent_runner import reconcile_agents
                reconciled = len(reconcile_agents() or [])
            except Exception:
                log.exception("pipeline tick: reconcile_agents failed")
                reconciled = "ERR"
            try:
                from mypipeline.views import run_tester_approved_merges
                result = run_tester_approved_merges()
                merges = result
                if result.get("processed") or result.get("failed"):
                    log.info("pipeline tick: merges %s", result)
            except Exception:
                log.exception("pipeline tick: run_tester_approved_merges failed")
                merges = "ERR"

            # These three jobs need Django + DB, so they ride the workstation
            # in-process tick rather than the Z:\app scheduler (a different,
            # project-less host).

            # Every ~15 min: poll the mailbox for RealPage's weekly System
            # Information Report email (sent Mondays) and load it when a fresh
            # one has arrived. The command dedups on the email (metadata-only
            # check), so polling is a cheap no-op until a new report lands.
            ip_import = "wait"
            try:
                now_ts = time.time()
                if now_ts >= _ip_report_next_ts[0]:
                    _ip_report_next_ts[0] = now_ts + IP_REPORT_POLL_SECONDS
                    from django.core.management import call_command
                    call_command("import_property_external_ips_from_email")
                    ip_import = "checked"
            except Exception:
                log.exception("pipeline tick: property IP report import failed")
                ip_import = "ERR"

            # Once per day: pull Entra sign-ins for the leader roster, then infer
            # source='ip_match' site visits from them (joins sign-in IPs to the
            # property-IP map loaded above). Order matters: signins first.
            signin_sync = "skip"
            try:
                today = datetime.now(timezone.utc).astimezone().date().isoformat()
                if _signin_sync_last_date[0] != today:
                    _signin_sync_last_date[0] = today
                    from django.core.management import call_command
                    call_command("sync_entra_signins")
                    call_command("sync_site_visits_from_ip")
                    signin_sync = "ran"
            except Exception:
                log.exception("pipeline tick: entra sign-in sync / matcher failed")
                signin_sync = "ERR"

            # Once per day: weekly safety net — if RealPage's report hasn't
            # arrived by Tuesday, notify Theresa + follow up with Jess. The
            # command self-gates on weekday / freshness / once-per-week, so a
            # daily call is the right cadence.
            miss_alert = "skip"
            try:
                today = datetime.now(timezone.utc).astimezone().date().isoformat()
                if _missing_report_alert_last_date[0] != today:
                    _missing_report_alert_last_date[0] = today
                    from django.core.management import call_command
                    call_command("alert_missing_property_ip_report")
                    miss_alert = "ran"
            except Exception:
                log.exception("pipeline tick: missing-report alert failed")
                miss_alert = "ERR"

            _beat(
                f"tick: reconciled={reconciled} merges={merges} "
                f"ip_import={ip_import} signin_sync={signin_sync} miss_alert={miss_alert}"
            )
            time.sleep(interval)
