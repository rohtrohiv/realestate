"""One-time (idempotent) migration of item.json files into web_ai.pipeline_*.

Walks Z:\\app\\{Research,Proposals,Approved,Approved\\Done}\\*\\item.json and
upserts each into the DB via mypipeline.state.save_item (slug is the PK, so
re-running is safe — it's used both for pre-cutover testing and again inside
the cutover freeze window).

Must run on the admin workstation (the only host where Z:\\ is mounted).

    python manage.py migrate_pipeline_items --dry-run   # report only
    python manage.py migrate_pipeline_items             # write

Edge-case handling (README §5 step 3):
  * malformed item.json           → log + skip; non-zero exit at the end
  * missing slug or status        → log + skip; non-zero exit at the end
  * slug collision across buckets → the copy from the more-advanced bucket
    wins (Done > Approved > Proposals > Research); created stays the LATEST
    created across copies; loud warning either way
  * unknown status value          → warning + mapped via _STATUS_ALIASES when
    known, otherwise kept verbatim (choices are advisory, not DB-enforced)
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from django.core.management.base import BaseCommand

from mypipeline import state
from mypipeline.models import PIPELINE_STATUS_CHOICES

WORKFLOW_ROOT = Path(os.environ.get("WORKFLOW_ROOT", r"Z:\app"))

# Ascending precedence — later buckets win slug collisions.
_BUCKETS = [
    ("Research", WORKFLOW_ROOT / "Research"),
    ("Proposals", WORKFLOW_ROOT / "Proposals"),
    ("Approved", WORKFLOW_ROOT / "Approved"),
    ("Approved/Done", WORKFLOW_ROOT / "Approved" / "Done"),
]

_VALID_STATUSES = {key for key, _label in PIPELINE_STATUS_CHOICES}
_STATUS_ALIASES = {
    "validated": "proposal",
    "complete": "done",
    "completed": "done",
}


class Command(BaseCommand):
    help = "Upsert every Z:\\app item.json into the web_ai.pipeline_* tables (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="Report what would be upserted without writing.")

    def handle(self, *args, **opts):
        dry_run = bool(opts["dry_run"])

        if not (WORKFLOW_ROOT / "Research").is_dir():
            self.stderr.write(self.style.ERROR(
                f"{WORKFLOW_ROOT}\\Research is not readable — run this on the "
                "admin workstation where Z:\\ is mounted."))
            raise SystemExit(2)

        winners: dict[str, dict] = {}   # slug -> {"doc":…, "bucket":…, "dir":…}
        skipped: list[str] = []

        for bucket_name, base in _BUCKETS:
            if not base.is_dir():
                continue
            for entry in sorted(base.iterdir()):
                if not entry.is_dir() or entry.name.startswith("."):
                    continue
                if bucket_name == "Approved" and entry.name == "Done":
                    continue
                item_json = entry / "item.json"
                if not item_json.is_file():
                    continue
                try:
                    doc = json.loads(item_json.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as e:
                    skipped.append(f"{item_json}: malformed ({e})")
                    self.stderr.write(self.style.WARNING(f"SKIP malformed {item_json}: {e}"))
                    continue

                slug = (doc.get("slug") or "").strip()
                status = (doc.get("status") or "").strip()
                if not slug or not status:
                    skipped.append(f"{item_json}: missing slug/status")
                    self.stderr.write(self.style.WARNING(
                        f"SKIP {item_json}: missing required field "
                        f"(slug={slug!r}, status={status!r})"))
                    continue
                if slug != entry.name:
                    self.stderr.write(self.style.WARNING(
                        f"NOTE {item_json}: slug {slug!r} != folder name {entry.name!r} "
                        f"(slug field wins)"))

                if status in _STATUS_ALIASES:
                    mapped = _STATUS_ALIASES[status]
                    self.stderr.write(self.style.WARNING(
                        f"NOTE {slug}: status {status!r} mapped to {mapped!r}"))
                    doc["status"] = mapped
                elif status not in _VALID_STATUSES:
                    self.stderr.write(self.style.WARNING(
                        f"NOTE {slug}: unknown status {status!r} kept verbatim"))

                if slug in winners:
                    prior = winners[slug]
                    self.stderr.write(self.style.WARNING(
                        f"COLLISION {slug}: in {prior['bucket']} and {bucket_name} — "
                        f"{bucket_name} copy wins (more advanced bucket)"))
                    # Keep the later created across both copies (re-opened item).
                    prior_created = state.parse_ts(prior["doc"].get("created"))
                    new_created = state.parse_ts(doc.get("created"))
                    if prior_created and (not new_created or prior_created > new_created):
                        doc["created"] = prior["doc"].get("created")

                winners[slug] = {"doc": doc, "bucket": bucket_name, "dir": entry}

        n_upserted = 0
        for slug, info in sorted(winners.items()):
            readme = info["dir"] / "README.md"
            doc = info["doc"]
            # Snapshot README §6 for in-flight QA items so the checklist page
            # renders on servers that can't read the README on Z:\.
            if doc.get("status") == "awaiting_qa" and readme.is_file():
                qa = doc.setdefault("qa", {})
                if not qa.get("checklist_items"):
                    try:
                        qa["checklist_items"] = state.parse_section_6_items(
                            readme.read_text(encoding="utf-8"))
                    except OSError:
                        pass
            label = f"{info['bucket']:<14} {slug:<60} status={doc.get('status')}"
            if dry_run:
                self.stdout.write(f"WOULD UPSERT  {label}")
            else:
                state.save_item(info["doc"], readme_path=str(readme) if readme.is_file() else None)
                self.stdout.write(f"UPSERTED      {label}")
            n_upserted += 1

        verb = "would be upserted" if dry_run else "upserted"
        self.stdout.write(self.style.SUCCESS(
            f"\n{n_upserted} item(s) {verb}; {len(skipped)} skipped."))
        if skipped:
            self.stderr.write(self.style.ERROR("Skipped files:"))
            for s in skipped:
                self.stderr.write(self.style.ERROR(f"  - {s}"))
            raise SystemExit(1)
