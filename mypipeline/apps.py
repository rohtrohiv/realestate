import logging
import os
import threading
import time

from django.apps import AppConfig
from django.conf import settings

log = logging.getLogger(__name__)

# Module-level guard so the tick thread is started at most once per process.
_tick_started = False

# NOTE: the site-visit IP pipeline (property-IP report import, Entra sign-in
# pull + matcher, weekly missing-report alert) runs on the PROD app server via
# Linux cron (see Z:\app\scheduler\PROD_CRON_JOBS.md), NOT this workstation tick.
# It was briefly wired here (2026-06-23) then moved to prod cron the same day so
# it doesn't depend on the workstation runserver being up.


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

            _beat(f"tick: reconciled={reconciled} merges={merges}")
            time.sleep(interval)
