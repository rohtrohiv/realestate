"""One-click QA test-environment prep for /my-pipeline/ awaiting-QA cards
(see README qa-one-click-guided-session).

``prep(slug)`` does what an operator previously did by hand before a tester
could click the QA-email checklist link: create an isolated git worktree on
the item's ``target_branch`` (so the main repo's checked-out branch is never
disturbed), copy ``.env``, start a dev server on a per-item port, and wait
for ``/health/``. ``teardown(slug)`` reverses all of it.

Library boundary: like agent_runner, this module knows nothing about Django
request/response types — the view layer converts ``PrepError`` into HTTP.

State model: ``prep`` runs on a background thread kicked off by the view;
``start_async``/``get_runtime_state`` track starting/ready/error in-process
(single-process dev server, same assumption agent_runner makes for its spawn
lock). The durable facts (port, pid, worktree) live in item.json ``qa.*`` so
a Django restart can still find — and tear down — a running test server.
"""
from __future__ import annotations

import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import zlib
from pathlib import Path

from django.conf import settings

from .agent_runner import DJANGO_REPO, _load_item, _pid_alive, _save_item

log = logging.getLogger(__name__)

PORT_BASE = 8100
PORT_SPAN = 100
HEALTH_TIMEOUT_SEC = 60


class PrepError(Exception):
    """Any failure preparing the QA environment; message is user-facing."""


# slug -> {"state": "starting"|"ready"|"error", "error": str}
_STATE_LOCK = threading.Lock()
_STATE: dict[str, dict] = {}


def _set_state(slug: str, state: str, error: str = "") -> None:
    with _STATE_LOCK:
        _STATE[slug] = {"state": state, "error": error}


def get_runtime_state(slug: str) -> dict | None:
    with _STATE_LOCK:
        s = _STATE.get(slug)
        return dict(s) if s else None


def _clear_state(slug: str) -> None:
    with _STATE_LOCK:
        _STATE.pop(slug, None)


def worktree_path(slug: str) -> Path:
    root = Path(getattr(
        settings, "PIPELINE_FANOUT_WORKTREE_ROOT", Path(r"C:\pipeline-worktrees")
    ))
    # qa- prefix keeps these apart from the fan-out agent worktrees, which
    # use the bare slug under the same root.
    return root / f"qa-{slug}"


def _git(args: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, timeout=timeout
    )


def _pick_port(slug: str) -> int:
    """8100 + stable hash of slug, probe-binding past ports already in use."""
    start = PORT_BASE + (zlib.crc32(slug.encode("utf-8")) % PORT_SPAN)
    for offset in range(PORT_SPAN):
        port = PORT_BASE + ((start - PORT_BASE + offset) % PORT_SPAN)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise PrepError(
        f"No free port in {PORT_BASE}-{PORT_BASE + PORT_SPAN - 1}; "
        "stop some QA test servers first."
    )


def _health_ok(port: int, timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://localhost:{port}/health/", timeout=timeout
        ) as resp:
            return 200 <= resp.status < 400
    except Exception:
        return False


def _tail(path: Path, lines: int = 15) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        return "\n".join(text.splitlines()[-lines:])
    except OSError:
        return "(no log)"


def _ensure_worktree(slug: str, target_branch: str) -> Path:
    """Create (or fast-forward) the detached QA worktree on target_branch's
    tip. Detached HEAD on the exact sha — never checks the branch itself out,
    so it can't collide with the main repo or a fan-out agent worktree that
    already holds the branch."""
    repo = str(DJANGO_REPO)
    _git(["-C", repo, "fetch", "origin", target_branch], timeout=120)

    sha = ""
    for ref in (f"origin/{target_branch}", target_branch):
        rc = _git(["-C", repo, "rev-parse", "--verify", ref], timeout=30)
        if rc.returncode == 0:
            sha = rc.stdout.strip()
            break
    if not sha:
        raise PrepError(
            f"Branch {target_branch!r} not found on origin or locally — "
            "has the work been pushed yet?"
        )

    worktree = worktree_path(slug)
    if worktree.is_dir() and (worktree / "manage.py").is_file():
        head = _git(["-C", str(worktree), "rev-parse", "HEAD"], timeout=30)
        if head.returncode == 0 and head.stdout.strip() == sha:
            return worktree  # already present and on the right commit
        upd = _git(
            ["-C", str(worktree), "checkout", "--force", "--detach", sha],
            timeout=300,
        )
        if upd.returncode != 0:
            raise PrepError(
                f"Could not update existing QA worktree to {sha[:7]}: "
                f"{(upd.stderr or upd.stdout or '').strip()[:300]}"
            )
        return worktree

    os.makedirs(str(worktree.parent), exist_ok=True)
    add = _git(
        ["-C", repo, "worktree", "add", "--detach", str(worktree), sha],
        timeout=600,
    )
    if add.returncode != 0:
        # A stale half-removed worktree registration is the common failure —
        # prune and retry once.
        _git(["-C", repo, "worktree", "prune"], timeout=60)
        add = _git(
            ["-C", repo, "worktree", "add", "--detach", str(worktree), sha],
            timeout=600,
        )
        if add.returncode != 0:
            raise PrepError(
                f"git worktree add failed: "
                f"{(add.stderr or add.stdout or '').strip()[:300]}"
            )
    return worktree


def prep(slug: str) -> dict:
    """Prepare the QA environment for ``slug``.

    Returns ``{"port": int, "worktree_path": str, "pid": int}``. Idempotent:
    a still-healthy server from a prior click is reused as-is.

    Raises ``PrepError`` (user-facing message) or ``FileNotFoundError`` when
    the slug has no item folder.
    """
    data, item_dir = _load_item(slug)
    qa = data.setdefault("qa", {})

    # Reuse a healthy server from a previous "Prepare my test" click.
    old_port, old_pid = qa.get("test_port"), qa.get("test_pid")
    if old_port and old_pid and _pid_alive(int(old_pid)) and _health_ok(int(old_port)):
        return {
            "port": int(old_port),
            "worktree_path": qa.get("test_worktree") or str(worktree_path(slug)),
            "pid": int(old_pid),
        }

    target_branch = (data.get("target_branch") or f"pipeline/{slug}").strip()
    worktree = _ensure_worktree(slug, target_branch)

    env_src = DJANGO_REPO / ".env"
    if env_src.is_file():
        shutil.copyfile(str(env_src), str(worktree / ".env"))

    port = _pick_port(slug)
    log_path = worktree / "qa_runserver.log"

    creationflags = 0
    for flag in ("CREATE_NEW_PROCESS_GROUP", "CREATE_NO_WINDOW"):
        creationflags |= getattr(subprocess, flag, 0)

    # --noreload → a single predictable PID (the autoreloader spawns a child
    # the recorded pid wouldn't cover); code in the worktree never changes
    # under the server anyway.
    log_fh = log_path.open("ab")
    try:
        proc = subprocess.Popen(
            [sys.executable, "manage.py", "runserver", f"localhost:{port}",
             "--noreload"],
            cwd=str(worktree),
            stdout=log_fh, stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )
    finally:
        try:
            log_fh.close()
        except Exception:
            pass

    deadline = HEALTH_TIMEOUT_SEC
    for _ in range(deadline):
        if proc.poll() is not None:
            raise PrepError(
                f"Test server exited early (rc={proc.returncode}). "
                f"Log tail:\n{_tail(log_path)}"
            )
        if _health_ok(port, timeout=1.0):
            break
        time.sleep(1)
    else:
        try:
            proc.kill()
        except Exception:
            pass
        raise PrepError(
            f"Test server did not answer /health/ within {deadline}s. "
            f"Log tail:\n{_tail(log_path)}"
        )

    # Re-read item.json before persisting — the checklist/QA endpoints may
    # have written to it while the server was booting.
    data, item_dir = _load_item(slug)
    qa = data.setdefault("qa", {})
    qa["test_port"] = port
    qa["test_pid"] = proc.pid
    qa["test_worktree"] = str(worktree)
    _save_item(data, item_dir)

    log.info("qa_prep: slug=%s ready on port %s pid=%s", slug, port, proc.pid)
    return {"port": port, "worktree_path": str(worktree), "pid": proc.pid}


def start_async(slug: str) -> dict:
    """Kick ``prep`` off on a daemon thread. No-op if one is already running.
    Returns the current runtime state."""
    with _STATE_LOCK:
        current = _STATE.get(slug)
        if current and current["state"] == "starting":
            return dict(current)
        _STATE[slug] = {"state": "starting", "error": ""}

    def _run() -> None:
        try:
            prep(slug)
            _set_state(slug, "ready")
        except (PrepError, FileNotFoundError) as e:
            log.warning("qa_prep: prep failed slug=%s: %s", slug, e)
            _set_state(slug, "error", str(e))
        except Exception as e:  # never leave the poller spinning forever
            log.exception("qa_prep: unexpected prep failure slug=%s", slug)
            _set_state(slug, "error", f"unexpected error: {e}")

    threading.Thread(target=_run, name=f"qa-prep-{slug}", daemon=True).start()
    return {"state": "starting", "error": ""}


def effective_state(slug: str, data: dict) -> dict:
    """Merge in-process state with the durable item.json facts.

    Returns ``{"state": "idle"|"starting"|"ready"|"error", "error": str,
    "port": int|None}``. Survives a Django restart: a live recorded pid that
    answers /health/ reports ready even with no in-memory entry.
    """
    qa = data.get("qa") or {}
    runtime = get_runtime_state(slug)
    if runtime and runtime["state"] == "starting":
        return {"state": "starting", "error": "", "port": None}
    if runtime and runtime["state"] == "error":
        return {"state": "error", "error": runtime["error"], "port": None}

    port, pid = qa.get("test_port"), qa.get("test_pid")
    if port and pid and _pid_alive(int(pid)) and _health_ok(int(port), timeout=1.5):
        return {"state": "ready", "error": "", "port": int(port)}
    return {"state": "idle", "error": "", "port": None}


def teardown(slug: str) -> None:
    """Kill the test server, remove the QA worktree, clear the qa.test_*
    fields. Safe to call when nothing is running."""
    data, item_dir = _load_item(slug)
    qa = data.setdefault("qa", {})

    pid = qa.get("test_pid")
    if pid and _pid_alive(int(pid)):
        try:
            subprocess.run(
                ["taskkill", "/pid", str(int(pid)), "/t", "/f"],
                capture_output=True, timeout=15,
            )
        except Exception as e:
            log.warning("qa_prep: taskkill failed slug=%s pid=%s err=%s",
                        slug, pid, e)

    worktree = Path(qa.get("test_worktree") or str(worktree_path(slug)))
    if worktree.is_dir():
        rm = _git(
            ["-C", str(DJANGO_REPO), "worktree", "remove", "--force",
             str(worktree)],
            timeout=300,
        )
        if rm.returncode != 0:
            log.warning("qa_prep: worktree remove failed slug=%s: %s",
                        slug, (rm.stderr or rm.stdout or "").strip()[:300])

    for key in ("test_port", "test_pid", "test_worktree"):
        qa.pop(key, None)
    _save_item(data, item_dir)
    _clear_state(slug)
    log.info("qa_prep: teardown complete slug=%s", slug)


__all__ = [
    "PrepError",
    "prep",
    "teardown",
    "start_async",
    "effective_state",
    "get_runtime_state",
    "worktree_path",
]
