"""Spawn + reconcile background ``claude -p`` agents for the /my-pipeline/
fan-out launcher (see README pipeline-launch-fanout-worktree-agents).

Library boundary: this module knows nothing about Django request/response
types. View layer catches the typed exceptions below and converts them to
HTTP status codes.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from django.conf import settings

log = logging.getLogger(__name__)

# Single source of truth for workflow paths; matches Z:\app\workflow\_common.py.
WORKFLOW_ROOT = Path(os.environ.get("WORKFLOW_ROOT", r"Z:\app"))
RESEARCH_DIR = WORKFLOW_ROOT / "Research"
APPROVED_DIR = WORKFLOW_ROOT / "Approved"
DONE_DIR = APPROVED_DIR / "Done"

DJANGO_REPO = Path(
    r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app"
)

# In-process lock to close the TOCTOU window between the cap-check and the
# Popen + item.json persist. Django dev server / gunicorn-sync-worker is
# single-process, so threading.Lock is adequate here. A multi-process deploy
# would need a DB-row advisory lock — out of scope for Phase 1.5.
_SPAWN_LOCK = threading.Lock()


# ── Exceptions ───────────────────────────────────────────────────────────────


class CapExceeded(Exception):
    """Raised when ``settings.PIPELINE_FANOUT_MAX_PARALLEL`` would be exceeded."""


class SelfModifyingConflict(Exception):
    """Raised when a ``self-modifying`` agent collides with any running agent."""

    def __init__(self, other_slug: str):
        super().__init__(f"self-modifying conflict with {other_slug}")
        self.other = other_slug


class PromptTooLongError(Exception):
    """Seeded prompt exceeds the Windows argv-safe ceiling (~8KB total cmdline)."""


# ── Helpers ──────────────────────────────────────────────────────────────────


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _iso_to_epoch(iso: str) -> float:
    if not iso:
        return 0.0
    try:
        return datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return 0.0


def _pid_alive(pid: int) -> bool:
    """Cross-platform best-effort PID liveness check. Tries psutil first;
    falls back to Windows ``tasklist`` parse if psutil is unavailable."""
    if not pid:
        return False
    try:
        import psutil
        return psutil.pid_exists(int(pid))
    except ImportError:
        try:
            r = subprocess.run(
                ["tasklist", "/fi", f"pid eq {int(pid)}", "/nh"],
                capture_output=True, text=True, timeout=5,
            )
            return str(int(pid)) in (r.stdout or "")
        except Exception:
            return False


def _find_item_dir(slug: str) -> Path:
    """Locate ``Approved/<slug>/``, ``Approved/Done/<slug>/``, or
    ``Research/<slug>/``. Items being actively run live under Approved/;
    tail-of-log requests may hit Done/ after completion; QA-rejected items
    live under Research/ with status=needs_revision."""
    for base in (APPROVED_DIR, DONE_DIR, RESEARCH_DIR):
        candidate = base / slug
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError(
        f"No item folder named {slug!r} in Approved/, Approved/Done/, or Research/."
    )


def _load_item(slug: str) -> tuple[dict, Path]:
    from . import state as pipeline_state
    if pipeline_state.use_db():
        try:
            data = pipeline_state.load_item(slug)
        except pipeline_state.ItemNotFound as e:
            raise FileNotFoundError(str(e)) from e
        try:
            item_dir = _find_item_dir(slug)
        except FileNotFoundError:
            item_dir = None
        return data, item_dir

    item_dir = _find_item_dir(slug)
    item_path = item_dir / "item.json"
    with item_path.open("r", encoding="utf-8") as f:
        return json.load(f), item_dir


def _save_item(data: dict, item_dir: Path) -> None:
    from . import state as pipeline_state
    if pipeline_state.use_db():
        pipeline_state.save_item(data)
        return

    item_path = item_dir / "item.json"
    tmp = item_path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    tmp.replace(item_path)


def _items_with_agents() -> list[tuple[dict, Path]]:
    """Items with ``execution.agent`` set (Approved/, excludes Done/)."""
    from . import state as pipeline_state
    out: list[tuple[dict, Path]] = []

    if pipeline_state.use_db():
        for row in pipeline_state.list_rows():
            data = row.doc or {}
            if data.get("status") == "done":
                continue
            agent = (data.get("execution") or {}).get("agent")
            if not agent:
                continue
            readme = (data.get("readme_path") or "").strip()
            entry = Path(readme).parent if readme else (APPROVED_DIR / row.slug)
            out.append((data, entry))
        return out

    if not APPROVED_DIR.is_dir():
        return out
    for entry in APPROVED_DIR.iterdir():
        if not entry.is_dir() or entry.name == "Done":
            continue
        item_path = entry / "item.json"
        if not item_path.is_file():
            continue
        try:
            data = json.loads(item_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        agent = (data.get("execution") or {}).get("agent")
        if agent:
            out.append((data, entry))
    return out


def _settings_json_payload() -> str:
    """Permission allowlist baked into the worktree's ``.claude/settings.json``."""
    payload = {
        "permissions": {
            "allow": [
                "Bash(git *)",
                "Bash(python manage.py *)",
                "Bash(python Z:/app/deploy.py --test*)",
                "Bash(python Z:/app/workflow/*)",
                "Edit(*)",
                "Write(*)",
                "Read(*)",
                "Grep(*)",
                "Glob(*)",
            ],
            "deny": [
                "Bash(python Z:/app/deploy.py)",
                "Bash(python Z:/app/deploy.py --prod*)",
                "Bash(rm -rf *)",
                "Bash(git push --force*)",
            ],
        }
    }
    return json.dumps(payload, indent=2)


# ── Public API ───────────────────────────────────────────────────────────────


def list_running() -> list[dict]:
    """For the UI: every item with ``execution.agent.pid_alive == True``.

    Returns a list of dicts shaped for JSON: ``{slug, title, pid, started_ts,
    elapsed_sec, log_path, worktree, work_type}``. Sorted oldest-first.
    """
    rows: list[dict] = []
    now_ts = time.time()
    for data, item_dir in _items_with_agents():
        agent = (data.get("execution") or {}).get("agent") or {}
        if not agent.get("pid_alive"):
            continue
        started = _iso_to_epoch(agent.get("started_ts", ""))
        rows.append({
            "slug": data.get("slug") or item_dir.name,
            "title": data.get("title") or item_dir.name,
            "pid": agent.get("pid"),
            "started_ts": agent.get("started_ts"),
            "elapsed_sec": int(now_ts - started) if started else None,
            "log_path": agent.get("log_path"),
            "worktree": agent.get("worktree"),
            "work_type": data.get("work_type") or "django",
        })
    rows.sort(key=lambda r: r.get("started_ts") or "")
    return rows


def _check_self_modifying(slug: str, incoming_tags: list[str], running: list[tuple[dict, Path]]) -> None:
    """If incoming OR any running item is ``self-modifying``, refuse to spawn
    a parallel agent. Raises ``SelfModifyingConflict``."""
    incoming_is_self = "self-modifying" in (incoming_tags or [])
    for data, _ in running:
        other_slug = data.get("slug")
        if other_slug == slug:
            continue
        other_tags = data.get("tags") or []
        if incoming_is_self or "self-modifying" in other_tags:
            raise SelfModifyingConflict(other_slug or "<unknown>")


def spawn_agent(slug: str, seeded_prompt: str, work_type: str) -> dict:
    """Create worktree, bake settings.json, spawn detached ``claude -p``,
    persist agent state to item.json.

    Returns ``{pid, log_path, worktree, started_ts, pid_alive}``.

    Raises:
        CapExceeded: when ``len(list_running()) >= MAX_PARALLEL_AGENTS``.
        SelfModifyingConflict: when the self-modifying lock would be broken.
        PromptTooLongError: when ``seeded_prompt`` would overflow Windows argv.
        FileNotFoundError: when the slug has no Approved/ folder.
        OSError: when ``git worktree add`` fails.
    """
    # Validate prompt size up front — Windows caps full command line at ~8K.
    if len(seeded_prompt.encode("utf-8")) >= 6000:
        raise PromptTooLongError(
            f"seeded prompt is {len(seeded_prompt.encode('utf-8'))} bytes, "
            "exceeds 6000-byte argv-safe ceiling; trim the template."
        )

    data, item_dir = _load_item(slug)
    tags = data.get("tags") or []

    worktree_root = settings.PIPELINE_FANOUT_WORKTREE_ROOT
    worktree = worktree_root / slug

    with _SPAWN_LOCK:
        running = _items_with_agents()
        # Only count agents whose pid is still alive against the cap. A dead
        # agent that hasn't been reconciled yet shouldn't lock out new clicks.
        alive_count = sum(
            1 for d, _ in running
            if _pid_alive(((d.get("execution") or {}).get("agent") or {}).get("pid", 0))
        )
        if alive_count >= settings.PIPELINE_FANOUT_MAX_PARALLEL:
            raise CapExceeded()
        _check_self_modifying(slug, tags, running)

        worktree_root.mkdir(parents=True, exist_ok=True)

        # Re-fetch the base branch so the worktree is created from current origin tip.
        base_branch = data.get("base_branch") or "feature/ui-improvements"
        try:
            subprocess.run(
                ["git", "-C", str(DJANGO_REPO), "fetch", "origin", base_branch],
                check=False, timeout=60, capture_output=True,
            )
        except subprocess.TimeoutExpired:
            log.warning("spawn_agent: fetch origin %s timed out for slug=%s", base_branch, slug)

        exec_block = data.setdefault("execution", {})
        qa = data.get("qa") or {}
        is_crash_retry = bool(exec_block.get("error"))
        is_qa_retry    = bool(qa.get("rejected_reason"))
        is_retry       = is_crash_retry or is_qa_retry
        branch = f"pipeline/{slug}"

        # QA retry continues from the prior failed commit so the tester's
        # local checkout fast-forwards on the next pull. Crash retry (or
        # first-time launch) starts from the base branch.
        if is_qa_retry:
            # Try to continue from the prior failed commit so the tester's
            # local checkout fast-forwards. But if reset_execution.py wiped
            # the remote branch (or it never existed), fall back to base
            # branch — the agent will redo the work from scratch.
            try:
                subprocess.run(
                    ["git", "-C", str(DJANGO_REPO), "fetch", "origin",
                     f"pipeline/{slug}"],
                    check=False, timeout=60, capture_output=True,
                )
            except subprocess.TimeoutExpired:
                log.warning("spawn_agent: fetch origin pipeline/%s timed out", slug)
            chk = subprocess.run(
                ["git", "-C", str(DJANGO_REPO), "rev-parse",
                 f"origin/pipeline/{slug}"],
                capture_output=True, text=True, timeout=10,
            )
            if chk.returncode == 0:
                base_ref = f"origin/pipeline/{slug}"
            else:
                log.warning("QA retry but origin/pipeline/%s gone; falling "
                            "back to %s (agent will redo from scratch)",
                            slug, base_branch)
                base_ref = f"origin/{base_branch}"
        else:
            base_ref = f"origin/{base_branch}"

        wt_cmd = [
            "git", "-C", str(DJANGO_REPO),
            "worktree", "add", str(worktree),
            "-b", branch, base_ref,
        ]
        if is_retry:
            # --force at position 5 — AFTER `add` (worktree --force add is
            # invalid syntax; the option belongs to add not worktree).
            # -b -> -B so the existing pipeline/<slug> branch can be reused.
            wt_cmd.insert(5, "--force")
            b_idx = wt_cmd.index("-b")
            wt_cmd[b_idx] = "-B"
        # 600s timeout (was 120s) — defensive even on local C: worktree root,
        # initial checkout on a cold cache can take several minutes.
        wt_res = subprocess.run(wt_cmd, capture_output=True, text=True, timeout=600)
        if wt_res.returncode != 0:
            raise OSError(
                f"git worktree add failed for {slug}: "
                f"{(wt_res.stderr or wt_res.stdout or '').strip()}"
            )

        # Defend against legacy items missing notes/.
        notes_dir = item_dir / "notes"
        notes_dir.mkdir(parents=True, exist_ok=True)
        log_path = notes_dir / "agent.log"

        # Bake permission allowlist.
        claude_cfg_dir = worktree / ".claude"
        claude_cfg_dir.mkdir(parents=True, exist_ok=True)
        (claude_cfg_dir / "settings.json").write_text(
            _settings_json_payload(), encoding="utf-8"
        )

        # CREATE_NEW_PROCESS_GROUP + CREATE_NO_WINDOW only. DETACHED_PROCESS
        # on Windows detaches stdin/stdout/stderr from the child, which silently
        # discards our log redirect — don't use it here.
        creationflags = 0
        for flag in ("CREATE_NEW_PROCESS_GROUP", "CREATE_NO_WINDOW"):
            creationflags |= getattr(subprocess, flag, 0)

        session_id = f"fanout-{slug}-{uuid.uuid4().hex[:8]}"

        # claude-code v2.x ships a native ~230MB bin/claude.exe (a compiled
        # standalone binary), NOT the old node + cli.js layout. The .exe IS the
        # real long-lived worker, so Popen tracks its true PID directly — no
        # cmd.exe/node shim that dies immediately and breaks reconcile's
        # PID-liveness check. Resolve under %APPDATA%\npm first, fall back to PATH.
        claude_exe = (
            Path(os.environ.get("APPDATA", r"C:\Users\Administrator\AppData\Roaming"))
            / "npm" / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        )
        if not claude_exe.is_file():
            found = shutil.which("claude.exe") or shutil.which("claude")
            if found:
                claude_exe = Path(found)
        if not claude_exe.is_file():
            raise OSError(
                f"Claude CLI not found at {claude_exe}. "
                "Install via `npm install -g @anthropic-ai/claude-code` or verify PATH."
            )

        log_fh = log_path.open("ab")
        try:
            proc = subprocess.Popen(
                [str(claude_exe), "-p", seeded_prompt, "--dangerously-skip-permissions"],
                cwd=str(worktree),
                stdout=log_fh, stderr=subprocess.STDOUT,
                creationflags=creationflags,
                env={**os.environ, "PIPELINE_SESSION_ID": session_id},
            )
        finally:
            # Child has its own duplicated fd; release the parent handle so we
            # don't leak a Windows file handle per spawn.
            try:
                log_fh.close()
            except Exception:
                pass

        started_ts = _now_iso()
        agent_state = {
            "pid": proc.pid,
            "log_path": str(log_path),
            "started_ts": started_ts,
            "worktree": str(worktree),
            "pid_alive": True,
            "session_id": session_id,
        }
        exec_block["agent"] = agent_state
        if not exec_block.get("started_ts"):
            exec_block["started_ts"] = started_ts
        if data.get("status") == "approved":
            data["status"] = "in_progress"
        # Clear any prior error on a fresh spawn.
        if exec_block.get("error"):
            exec_block["error"] = ""
        _save_item(data, item_dir)
        return dict(agent_state)


def kill_agent(slug: str) -> bool:
    """taskkill the agent's pid. Does NOT remove the worktree — that's the
    operator's job via reset_execution.py. Returns True if a kill was issued."""
    try:
        data, _ = _load_item(slug)
    except FileNotFoundError:
        return False
    agent = (data.get("execution") or {}).get("agent") or {}
    pid = agent.get("pid")
    if not pid:
        return False
    try:
        subprocess.run(
            ["taskkill", "/pid", str(int(pid)), "/f"],
            capture_output=True, timeout=10,
        )
        return True
    except Exception as e:
        log.warning("kill_agent: taskkill failed slug=%s pid=%s err=%s", slug, pid, e)
        return False


# ── Reconcile ────────────────────────────────────────────────────────────────


def _email_theresa_timeout(slug: str, title: str, tail_text: str, timeout_h: int) -> None:
    """Best-effort timeout notification. Failures must not block reconcile."""
    try:
        # Local import — only used by the cron tick, no need to pay the import
        # cost on every spawn.
        from dashboard.graph_api import send_mail  # type: ignore
        subject = f"[Claude pipeline] Agent timed out after {timeout_h}h — {slug}"
        body_html = (
            f"<div style=\"font-family: 'DM Sans', sans-serif; color: #1C2C4A;\">"
            f"<p>Agent for <b>{slug}</b> ({title}) exceeded the {timeout_h}h "
            f"timeout and was killed by the reconcile tick.</p>"
            f"<p>Worktree left intact for forensics. Last 40 lines of agent.log:</p>"
            f"<pre style=\"background:#FDFCFA; border:1px solid #ccc; padding:8px;\">"
            f"{tail_text}</pre>"
            f"</div>"
        )
        send_mail(
            to=["Theresa.Morgan@olympusproperty.com"],
            subject=subject,
            html=body_html,
        )
    except Exception as e:
        log.warning("reconcile: timeout email failed slug=%s err=%s", slug, e)


def _tail_log(log_path: Path, lines: int = 40) -> str:
    if not log_path.is_file():
        return "(no log file)"
    try:
        with log_path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            block = min(size, 16384)
            f.seek(size - block)
            tail = f.read().decode("utf-8", errors="replace")
        return "\n".join(tail.splitlines()[-lines:])
    except OSError as e:
        return f"(log read failed: {e})"


def _mark_crashed(data: dict, item_dir: Path) -> None:
    exec_block = data.setdefault("execution", {})
    agent = exec_block.setdefault("agent", {})
    agent["pid_alive"] = False
    if not exec_block.get("completed_ts"):
        log_path = Path(agent.get("log_path") or "")
        exec_block["error"] = (
            f"agent pid {agent.get('pid')} exited without writing completed_ts. "
            f"Tail:\n{_tail_log(log_path)}"
        )
        # Reset to approved so it can be re-launched once the operator inspects
        # the worktree. Per §2: worktree LEFT INTACT for forensics.
        if data.get("status") == "in_progress":
            data["status"] = "approved"
    _save_item(data, item_dir)


def _mark_aborted(data: dict, item_dir: Path, reason: str) -> None:
    exec_block = data.setdefault("execution", {})
    agent = exec_block.setdefault("agent", {})
    agent["pid_alive"] = False
    log_path = Path(agent.get("log_path") or "")
    exec_block["error"] = f"{reason}\nTail:\n{_tail_log(log_path)}"
    if data.get("status") == "in_progress":
        data["status"] = "approved"
    _save_item(data, item_dir)


def reconcile_agents() -> list[dict]:
    """Scan item.json files with execution.agent set; update pid_alive;
    mark crashed agents as failed (status reset to approved, worktree left
    intact for forensics); enforce the per-agent 8h timeout.

    Returns a list of action records for logging.
    """
    actions: list[dict] = []
    now_ts = time.time()
    timeout_sec = int(getattr(settings, "PIPELINE_FANOUT_AGENT_TIMEOUT_SEC", 8 * 3600))
    timeout_h = max(1, timeout_sec // 3600)

    for data, item_dir in _items_with_agents():
        exec_block = data.get("execution") or {}
        agent = exec_block.get("agent") or {}
        pid = agent.get("pid")
        slug = data.get("slug") or item_dir.name
        title = data.get("title") or slug

        completed = bool(exec_block.get("completed_ts"))
        alive = _pid_alive(int(pid or 0))
        started = _iso_to_epoch(agent.get("started_ts", ""))

        if not alive:
            if completed:
                # Successful exit — agent ran complete_item.py (or the user
                # did manually) and item is on its way to Done/. Just flip
                # pid_alive so the UI chip stops showing "running".
                if agent.get("pid_alive"):
                    agent["pid_alive"] = False
                    _save_item(data, item_dir)
                    actions.append({"slug": slug, "action": "flipped_pid_alive_completed"})
            else:
                _mark_crashed(data, item_dir)
                actions.append({"slug": slug, "action": "marked_crashed", "pid": pid})
            continue

        # Still alive — check the timeout.
        if started and (now_ts - started) > timeout_sec:
            try:
                subprocess.run(
                    ["taskkill", "/pid", str(int(pid)), "/f"],
                    capture_output=True, timeout=10,
                )
            except Exception as e:
                log.warning("reconcile: taskkill failed slug=%s pid=%s err=%s", slug, pid, e)
            reason = f"aborted after {timeout_h}h timeout"
            log_path = Path(agent.get("log_path") or "")
            tail = _tail_log(log_path)
            _mark_aborted(data, item_dir, reason)
            _email_theresa_timeout(slug, title, tail, timeout_h)
            actions.append({"slug": slug, "action": "aborted_timeout", "pid": pid})
        else:
            # Heartbeat — keep pid_alive true.
            if not agent.get("pid_alive"):
                agent["pid_alive"] = True
                _save_item(data, item_dir)
                actions.append({"slug": slug, "action": "restored_pid_alive"})

    return actions


__all__ = [
    "CapExceeded",
    "SelfModifyingConflict",
    "PromptTooLongError",
    "spawn_agent",
    "kill_agent",
    "list_running",
    "reconcile_agents",
]
