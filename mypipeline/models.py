import uuid

from django.db import models


class PipelineDraft(models.Model):
    JOB_TYPE_CHOICES = [
        ("fix", "FIX"),
        ("optimization", "OPTIMIZATION"),
        ("new_feature", "NEW FEATURE"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=200, blank=True, default="")
    job_type = models.CharField(max_length=20, choices=JOB_TYPE_CHOICES, default="fix")
    problem = models.TextField(blank=True, default="")
    # Tester (name + email) captured at promote-time rather than as DB
    # columns — adding columns here would require a shared-schema DDL the
    # app lacks permissions for. The intake form posts the tester fields
    # into the promote() endpoint, which writes them straight to item.json
    # (see feedback_per_item_tester memory, 2026-04-24).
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
