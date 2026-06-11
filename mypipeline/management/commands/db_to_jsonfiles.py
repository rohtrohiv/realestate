"""Rollback exporter: materialise web_ai.pipeline_* rows back to item.json.

The reverse of migrate_pipeline_items — walks every pipeline_item row and
writes its ``doc`` to <out-root>\\<bucket>\\<slug>\\item.json, where the bucket
is derived from status (Done > Approved > Proposals > Research; on_hold items
go where their hold_prev_status would). Built BEFORE cutover so Tier 1/2
rollback (README §7) never requires writing new code under pressure.

    python manage.py db_to_jsonfiles --dry-run
    python manage.py db_to_jsonfiles --out-root C:\\temp\\pipeline_export   # round-trip test
    python manage.py db_to_jsonfiles                                       # writes to Z:\\app

Caveat (token policy §2): the DB stores only SHA-256 hashes of email tokens,
so exported files carry ``email_token: null`` + ``email_token_hash``. After a
rollback, in-flight approval/QA tokens must be re-issued (re-run
send_approval_email.py / submit_for_qa.py for the affected items).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from django.core.management.base import BaseCommand

from mypipeline.models import PipelineItem

WORKFLOW_ROOT = Path(os.environ.get("WORKFLOW_ROOT", r"Z:\app"))

_RESEARCH_STATUSES = {
    "research", "validating", "needs_revision", "pending_gpt",
    "pending_claude", "rejected", "backlog",
}
_PROPOSAL_STATUSES = {"proposal"}
_DONE_STATUSES = {"done"}
# Everything else (approved, in_progress, executing, awaiting_qa,
# tester_approved, awaiting_prod_confirmation, merge_blocked,
# needs_human_review, unknown values) lands in Approved\.


def bucket_for(doc: dict) -> str:
    status = (doc.get("status") or "").strip()
    if status == "on_hold":
        status = (doc.get("hold_prev_status") or "research").strip()
    if status in _RESEARCH_STATUSES:
        return "Research"
    if status in _PROPOSAL_STATUSES:
        return "Proposals"
    if status in _DONE_STATUSES:
        return os.path.join("Approved", "Done")
    return "Approved"


class Command(BaseCommand):
    help = "Export every web_ai.pipeline_item row back to item.json files (rollback path)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="Report target paths without writing.")
        parser.add_argument("--out-root", default=str(WORKFLOW_ROOT),
                            help="Root folder to export under (default Z:\\app). "
                                 "Use a temp folder for round-trip testing.")

    def handle(self, *args, **opts):
        dry_run = bool(opts["dry_run"])
        out_root = Path(opts["out_root"])

        rows = PipelineItem.objects.order_by("slug")
        n = 0
        for row in rows:
            doc = row.doc or {}
            if not doc:
                self.stderr.write(self.style.WARNING(f"SKIP {row.slug}: empty doc"))
                continue
            target_dir = out_root / bucket_for(doc) / row.slug
            target = target_dir / "item.json"
            if dry_run:
                self.stdout.write(f"WOULD WRITE  {target}")
            else:
                target_dir.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
                tmp.replace(target)
                self.stdout.write(f"WROTE        {target}")
            n += 1

        verb = "would be written" if dry_run else "written"
        self.stdout.write(self.style.SUCCESS(f"\n{n} item.json file(s) {verb} under {out_root}."))
