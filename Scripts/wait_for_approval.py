"""Wait for a pipeline item's approval.

Blocks until either:
  (a) a new PipelineApprovalEvent row with decision='approve' appears
      for this slug (count > pre-captured count), OR
  (b) item.json on disk shows the slug's status is approved/in_progress/done.

Captures a pre-count at startup so old approve-events don't false-trigger.
Returns exit 0 on approval.

Usage (from repo root, for Claude's Monitor tool):
    ".venv/Scripts/python.exe" scripts/wait_for_approval.py <slug>

Or with a custom poll interval / timeout:
    ".venv/Scripts/python.exe" scripts/wait_for_approval.py <slug> --interval 3 --timeout 3600
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "olympusproperty.settings")
django.setup()

from mypipeline.models import PipelineApprovalEvent


APPROVED_STATUSES = {"approved", "in_progress", "done"}
FS_BASES = (
    Path(r"Z:\app\Approved"),
    Path(r"Z:\app\Approved\Done"),
)


def fs_approved(slug: str) -> bool:
    for base in FS_BASES:
        p = base / slug / "item.json"
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        return data.get("status") in APPROVED_STATUSES
    return False


def db_approve_count(slug: str) -> int:
    return PipelineApprovalEvent.objects.filter(slug=slug, decision="approve").count()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("slug")
    parser.add_argument("--interval", type=float, default=5.0,
                        help="Poll interval in seconds (default 5)")
    parser.add_argument("--timeout", type=float, default=0.0,
                        help="Max seconds to wait; 0 = forever (default 0)")
    args = parser.parse_args()

    pre_count = db_approve_count(args.slug)
    print(f"[wait_for_approval] slug={args.slug} pre_approve_count={pre_count}")
    sys.stdout.flush()

    start = time.time()
    while True:
        n = db_approve_count(args.slug)
        if n > pre_count:
            print(f"[wait_for_approval] APPROVED via DB ledger (count {pre_count} -> {n})")
            return 0
        if fs_approved(args.slug):
            print("[wait_for_approval] APPROVED via item.json filesystem status")
            return 0
        if args.timeout and (time.time() - start) > args.timeout:
            print(f"[wait_for_approval] TIMEOUT after {args.timeout}s")
            return 2
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
