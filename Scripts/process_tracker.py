"""
Process Tracker — Standalone (no Django)

A tiny, dependency-light helper that records each run of a scheduled process into
``web_ai.process_run`` so the ETL monitor's "Daily Processes" section can show it.

Designed for the Z:\\app\\scheduler host: psycopg2 only, no Django. Deploy this file
next to the standalone scripts and wrap each script's real work in a ``with`` block:

    from process_tracker import track_process

    def main():
        ...
        env = load_env()                         # the script already loads .env
        with track_process('import_income_statement', group='Finance', env=env) as t:
            rows = do_the_import(env)
            t.set_rows(rows)                      # optional row count
        ...

Behaviour:
  • On enter it writes a ``running`` row (best-effort) and remembers its id.
  • On exit it updates the row to success / partial / failed with timing + error:
        - clean exit / SystemExit(0/None) -> success
        - SystemExit(2)                   -> partial (e.g. dud/incomplete file skip)
        - any other SystemExit / exception -> failed (with traceback captured)
  • Tracking uses its OWN autocommit connection, so a rollback inside the process
    never loses the run record, and a process failure is still recorded.
  • Tracking is ALWAYS best-effort: if anything about the tracking write fails, it
    logs a warning to stderr and gets out of the way — it never breaks the process
    it is wrapping, and it never swallows the process's own exception.

The table is created by the Django app (migration 0063_processrun); this helper
only writes rows, so it needs no schema knowledge beyond the column list.
"""

import os
import sys
import socket
import traceback
from datetime import datetime, timezone
from pathlib import Path


# ── env / connection ──────────────────────────────────────────────────────────
_REQUIRED_DB_KEYS = ('DB_HOST', 'DB_NAME', 'DB_USER', 'DB_PASSWORD')


def load_env(env_file=None):
    """Return the first .env that has COMPLETE DB creds, in priority order.

    Order: explicit ``env_file`` -> $OLYMPUS_ENV -> the canonical scheduler .env on
    Z: (olympus_ai, which holds the grant on web_ai.process_run) -> a .env next to
    this file -> a .env in the cwd. The canonical env is preferred over ambient
    folder/cwd .envs so a wrapped scheduler job tracks reliably and never picks up
    a stray, partial, or non-granted .env sitting in a script folder. A candidate
    is only accepted if it contains all of DB_HOST/DB_NAME/DB_USER/DB_PASSWORD.
    """
    candidates = []
    if env_file:
        candidates.append(Path(env_file))
    if os.environ.get('OLYMPUS_ENV'):
        candidates.append(Path(os.environ['OLYMPUS_ENV']))
    candidates.append(Path(r'Z:\olympus-django-app\.env'))   # canonical scheduler env
    candidates.append(Path(__file__).resolve().parent / '.env')
    candidates.append(Path.cwd() / '.env')
    for path in candidates:
        try:
            if path and path.exists():
                env = {}
                for line in path.read_text(encoding='utf-8').splitlines():
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        k, v = line.split('=', 1)
                        env[k.strip()] = v.strip().strip('"').strip("'")
                if all(env.get(k) for k in _REQUIRED_DB_KEYS):
                    return env
                # incomplete creds -> skip to the next candidate
        except Exception:
            continue
    return {}


def _connect(env):
    import psycopg2
    conn = psycopg2.connect(
        host=env['DB_HOST'], port=int(env.get('DB_PORT', 5432)),
        dbname=env['DB_NAME'], user=env['DB_USER'], password=env['DB_PASSWORD'],
    )
    conn.autocommit = True   # tracking writes commit immediately, independent of the job
    return conn


def _warn(msg):
    sys.stderr.write(f"[process_tracker] {msg}\n")


# ── tracker ─────────────────────────────────────────────────────────────────────
class ProcessTracker:
    """Context manager that records a single process run. Use via track_process()."""

    def __init__(self, process_name, group=None, env=None, env_file=None,
                 triggered_by='scheduler', host=None):
        self.process_name = process_name
        self.group = group
        self.triggered_by = triggered_by
        self.host = host or socket.gethostname()
        self._env = env if env is not None else load_env(env_file)
        self._conn = None
        self._row_id = None
        self._started = None
        self.rows_affected = None
        self.exit_code = None
        self._log_tail = None

    # caller hooks ------------------------------------------------------------
    def set_rows(self, n):
        """Record how many rows the process affected (optional)."""
        try:
            self.rows_affected = int(n)
        except (TypeError, ValueError):
            pass
        return self

    def set_log(self, text, max_chars=4000):
        """Attach a tail of the run's log output (optional)."""
        if text:
            self._log_tail = str(text)[-max_chars:]
        return self

    # context manager ---------------------------------------------------------
    def __enter__(self):
        # tz-aware UTC stores the correct instant in a timestamptz column no matter
        # what the connection's session timezone is.
        self._started = datetime.now(timezone.utc)
        try:
            self._conn = _connect(self._env)
            with self._conn.cursor() as cur:
                cur.execute(
                    'INSERT INTO web_ai.process_run '
                    '(process_name, process_group, status, started_at, '
                    ' triggered_by, host, created_at) '
                    'VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id',
                    [self.process_name, self.group, 'running', self._started,
                     self.triggered_by, self.host, self._started],
                )
                self._row_id = cur.fetchone()[0]
        except Exception as exc:   # tracking must never break the job
            _warn(f"could not record start of '{self.process_name}': {exc}")
            self._row_id = None
        return self

    def __exit__(self, exc_type, exc, tb):
        finished = datetime.now(timezone.utc)
        duration = (finished - self._started).total_seconds() if self._started else None

        # Decide final status from how the block exited.
        status = 'success'
        err = None
        code = self.exit_code
        if exc_type is None:
            if code in (None, 0):
                status = 'success'
            elif code == 2:
                status = 'partial'
            else:
                status = 'failed'
        elif exc_type is SystemExit:
            code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
            self.exit_code = code
            if code in (0, None):
                status = 'success'
            elif code == 2:
                status = 'partial'
            else:
                status = 'failed'
                err = f"exited with code {code}"
        else:
            status = 'failed'
            err = ''.join(traceback.format_exception(exc_type, exc, tb))[-6000:]

        if self._row_id is not None:
            try:
                with self._conn.cursor() as cur:
                    cur.execute(
                        'UPDATE web_ai.process_run SET '
                        'status=%s, finished_at=%s, duration_secs=%s, '
                        'rows_affected=%s, exit_code=%s, error_message=%s, log_tail=%s '
                        'WHERE id=%s',
                        [status, finished, duration, self.rows_affected, self.exit_code,
                         err, self._log_tail, self._row_id],
                    )
            except Exception as wexc:
                _warn(f"could not record end of '{self.process_name}': {wexc}")
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass
        return False   # never suppress the process's own exception / SystemExit


def track_process(process_name, group=None, env=None, env_file=None,
                  triggered_by='scheduler', host=None):
    """Return a context manager that records one run of ``process_name``.

    See the module docstring for the full pattern. ``env`` is the dict the calling
    script already parsed from .env; if omitted, the helper loads it itself.
    """
    return ProcessTracker(process_name, group=group, env=env, env_file=env_file,
                          triggered_by=triggered_by, host=host)
