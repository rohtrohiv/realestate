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
    created_ts = models.DateTimeField(auto_now_add=True)
    updated_ts = models.DateTimeField(auto_now=True)
    promoted_to_slug = models.CharField(max_length=80, null=True, blank=True, db_index=True)
    owner_email = models.CharField(max_length=120)

    class Meta:
        indexes = [models.Index(fields=["updated_ts"])]
