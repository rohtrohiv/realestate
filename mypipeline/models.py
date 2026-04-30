import uuid

from django.db import models


class PipelineDraft(models.Model):
    JOB_TYPE_CHOICES = [
        ("fix", "FIX"),
        ("optimization", "OPTIMIZATION"),
        ("new_feature", "NEW FEATURE"),
    ]
    # Three-bucket classification — determines how an approved item executes.
    # Django: branch + deploy.py --test. Automation: edit Z:\ files in place.
    # Discussion: Olly opens a Teams DM, scopes the work, then re-classifies.
    # Default 'django' is the safe fallback for missing/legacy values.
    WORK_TYPE_CHOICES = [
        ("django",     "Django"),
        ("automation", "Automation"),
        ("discussion", "Discussion"),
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
