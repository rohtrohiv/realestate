import uuid

from django.contrib.postgres.fields import ArrayField
from django.db import models


class PipelineDraft(models.Model):
    JOB_TYPE_CHOICES = [
        ("fix", "FIX"),
        ("optimization", "OPTIMIZATION"),
        ("new_feature", "NEW FEATURE"),
    ]
    # Two-bucket classification — determines how an approved item executes.
    # Django: branch + deploy.py --test. Automation: edit Z:\ files in place.
    # Default 'django' is the safe fallback for missing/legacy values.
    WORK_TYPE_CHOICES = [
        ("django",     "Django"),
        ("automation", "Automation"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=200, blank=True, default="")
    job_type = models.CharField(max_length=20, choices=JOB_TYPE_CHOICES, default="fix")
    work_type = models.CharField(max_length=16, choices=WORK_TYPE_CHOICES, default="django")
    problem = models.TextField(blank=True, default="")
    created_ts = models.DateTimeField(auto_now_add=True)
    updated_ts = models.DateTimeField(auto_now=True)
    promoted_to_slug = models.CharField(max_length=80, null=True, blank=True, db_index=True)
    owner_email = models.CharField(max_length=120)

    class Meta:
        indexes = [models.Index(fields=["updated_ts"])]


class PipelineApprovalEvent(models.Model):
    DECISION_CHOICES = [("approve", "APPROVE"), ("reject", "REJECT")]

    slug = models.CharField(max_length=80, db_index=True)
    decision = models.CharField(max_length=10, choices=DECISION_CHOICES)
    approver_email = models.CharField(max_length=120)
    note = models.TextField(blank=True, default="")
    created_ts = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_ts"]
        indexes = [
            models.Index(fields=["slug", "decision"], name="mp_event_slug_decision_idx"),
        ]

    def __str__(self):
        return f"{self.decision.upper()} {self.slug} by {self.approver_email} @ {self.created_ts:%Y-%m-%d %H:%M}"


# ═══════════════════════════════════════════════════════════════════════════
# DB-backed pipeline item state (pipeline-items-from-files-to-db).
#
# Source of truth for every pipeline item's structured state, replacing the
# item.json files under Z:\app\{Research,Proposals,Approved,Approved\Done}\.
# README.md files stay on Z:\ (human-facing spec); `readme_path` links to them.
#
# Storage contract: `PipelineItem.doc` holds the FULL item.json-shaped dict
# verbatim (minus raw email tokens — those are stripped and stored only as
# SHA-256 hashes per the §2 token policy). The remaining columns on this and
# the six child tables are query projections of `doc`, recomputed on every
# save by mypipeline.state.save_item(). Never write columns directly — route
# all mutations through mypipeline.state so doc and projections stay in sync.
# `doc` is what makes the db_to_jsonfiles rollback exporter lossless.
# ═══════════════════════════════════════════════════════════════════════════

# Union of every status observed in item.json files + the views' bucket sets.
# choices= is advisory (not DB-enforced) so unknown legacy values still load.
PIPELINE_STATUS_CHOICES = [
    ("research", "Research"),
    ("validating", "Validating"),
    ("needs_revision", "Needs revision"),
    ("pending_gpt", "Pending GPT review"),
    ("pending_claude", "Pending Claude review"),
    ("rejected", "Rejected"),
    ("proposal", "Proposal"),
    ("approved", "Approved"),
    ("in_progress", "In progress"),
    ("executing", "Executing"),
    ("awaiting_qa", "Awaiting QA"),
    ("tester_approved", "Tester approved"),
    ("awaiting_prod_confirmation", "Awaiting prod confirmation"),
    ("merge_blocked", "Merge blocked"),
    ("needs_human_review", "Needs human review"),
    ("on_hold", "On hold"),
    ("backlog", "Backlog"),
    ("done", "Done"),
]


class PipelineItem(models.Model):
    WORK_TYPE_CHOICES = [("django", "Django"), ("automation", "Automation")]

    slug = models.CharField(max_length=80, primary_key=True)
    title = models.TextField(default="")
    status = models.CharField(max_length=32, db_index=True, choices=PIPELINE_STATUS_CHOICES)
    work_type = models.CharField(max_length=16, choices=WORK_TYPE_CHOICES, default="django")
    owner = models.CharField(max_length=64, default="theresa")
    created_ts = models.DateTimeField(null=True, blank=True)
    target_branch = models.CharField(max_length=128, null=True, blank=True)
    base_branch = models.CharField(max_length=128, null=True, blank=True)
    readme_path = models.CharField(max_length=255, default="", blank=True)
    # First ~280 chars of README §1 — snapshotted so navigator cards render on
    # servers that can't read Z:\. Refreshed whenever save_item runs where the
    # README is readable.
    problem_summary = models.TextField(default="", blank=True)
    tags = ArrayField(models.CharField(max_length=32), default=list, blank=True)
    doc = models.JSONField(default=dict)
    updated_ts = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = '"web_ai"."pipeline_item"'

    def __str__(self):
        return f"{self.slug} [{self.status}]"


class PipelineItemReviewer(models.Model):
    NAME_CHOICES = [("gpt", "GPT"), ("claude", "Claude")]
    VERDICT_CHOICES = [("approve", "Approve"), ("revise", "Revise")]

    item = models.ForeignKey(PipelineItem, on_delete=models.CASCADE, related_name="reviewers")
    name = models.CharField(max_length=16, choices=NAME_CHOICES)
    verdict = models.CharField(max_length=16, choices=VERDICT_CHOICES, null=True, blank=True)
    ts = models.DateTimeField(null=True, blank=True)
    model = models.CharField(max_length=64, null=True, blank=True)

    class Meta:
        db_table = '"web_ai"."pipeline_item_reviewer"'
        constraints = [
            models.UniqueConstraint(fields=["item", "name"], name="pipeline_reviewer_item_name_uq"),
        ]


class PipelineItemApproval(models.Model):
    item = models.OneToOneField(PipelineItem, on_delete=models.CASCADE, related_name="approval")
    email_sent_ts = models.DateTimeField(null=True, blank=True)
    # SHA-256 hex of the raw token; raw never stored (§2 token policy).
    email_token_hash = models.CharField(max_length=64, null=True, blank=True, db_index=True)
    approved_ts = models.DateTimeField(null=True, blank=True)
    approved_by = models.CharField(max_length=128, null=True, blank=True)
    reject_reason = models.TextField(null=True, blank=True)

    class Meta:
        db_table = '"web_ai"."pipeline_item_approval"'


class PipelineItemQA(models.Model):
    item = models.OneToOneField(PipelineItem, on_delete=models.CASCADE, related_name="qa")
    email_sent_ts = models.DateTimeField(null=True, blank=True)
    # SHA-256 hex of the raw token; raw never stored (§2 token policy).
    email_token_hash = models.CharField(max_length=64, null=True, blank=True, db_index=True)
    tester_approved_ts = models.DateTimeField(null=True, blank=True)
    tester_approved_by = models.CharField(max_length=128, null=True, blank=True)
    checklist_submitted_ts = models.DateTimeField(null=True, blank=True)
    checklist_submitted_by = models.CharField(max_length=128, null=True, blank=True)
    checklist_results = models.JSONField(default=list, blank=True)
    # README §6 items snapshotted at submit_for_qa time so the checklist page
    # renders on servers that can't read the README on Z:\.
    checklist_items = models.JSONField(default=list, blank=True)
    start_url = models.CharField(max_length=255, default="", blank=True)
    merge_to_ui_improvements_ts = models.DateTimeField(null=True, blank=True)
    merge_commit_sha = models.CharField(max_length=40, null=True, blank=True)
    merge_blocked_reason = models.TextField(null=True, blank=True)
    prod_confirmed_ts = models.DateTimeField(null=True, blank=True)
    prod_confirmed_by = models.CharField(max_length=128, null=True, blank=True)
    rejected_ts = models.DateTimeField(null=True, blank=True)
    rejected_by = models.CharField(max_length=128, null=True, blank=True)
    rejected_reason = models.TextField(null=True, blank=True)
    revision_history = models.JSONField(default=list, blank=True)
    session_closed_ts = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = '"web_ai"."pipeline_item_qa"'


class PipelineItemExecution(models.Model):
    item = models.OneToOneField(PipelineItem, on_delete=models.CASCADE, related_name="execution")
    started_ts = models.DateTimeField(null=True, blank=True)
    completed_ts = models.DateTimeField(null=True, blank=True)
    commit_refs = ArrayField(models.CharField(max_length=40), default=list, blank=True)
    agent = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = '"web_ai"."pipeline_item_execution"'


class PipelineItemTester(models.Model):
    item = models.OneToOneField(PipelineItem, on_delete=models.CASCADE, related_name="tester")
    name = models.CharField(max_length=64, null=True, blank=True)
    email = models.EmailField(null=True, blank=True)

    class Meta:
        db_table = '"web_ai"."pipeline_item_tester"'


class PipelineItemQuestion(models.Model):
    TYPE_CHOICES = [("free_text", "Free text"), ("multi_choice", "Multiple choice")]

    item = models.ForeignKey(PipelineItem, on_delete=models.CASCADE, related_name="questions")
    question_id = models.CharField(max_length=32)
    asked_ts = models.DateTimeField(null=True, blank=True)
    subject = models.TextField(default="")
    summary = models.TextField(default="")
    question_type = models.CharField(max_length=32, choices=TYPE_CHOICES, default="free_text")
    choices = models.JSONField(default=list, blank=True)
    recommendation = models.TextField(null=True, blank=True)
    recommended_key = models.CharField(max_length=64, null=True, blank=True)
    answered_ts = models.DateTimeField(null=True, blank=True)
    answered_text = models.TextField(null=True, blank=True)
    answered_choice = models.CharField(max_length=64, null=True, blank=True)
    answered_by = models.CharField(max_length=128, null=True, blank=True)

    class Meta:
        db_table = '"web_ai"."pipeline_item_question"'
        constraints = [
            models.UniqueConstraint(fields=["item", "question_id"], name="pipeline_question_item_qid_uq"),
        ]


class PipelineItemOrder(models.Model):
    """Sort-key for Un-researched items. Smaller sort_key = higher priority.

    One row per slug. Missing rows sort last (by created date fallback).
    """
    slug = models.CharField(max_length=80, unique=True)
    sort_key = models.FloatField(db_index=True)
    updated_ts = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_key"]

    def __str__(self):
        return f"{self.slug} @ {self.sort_key}"
