"""Models for the LivCor accounting agent.

Three tables in the ``public`` schema (matching where Olly's tables live; not
the analytics-flavoured ``web_ai`` schema):

* ``accounting_user_role``     — gates page access to the LivCor accounting team
* ``accounting_conversation``  — one chat thread per (user, topic)
* ``accounting_message``       — user + assistant turns, with token-usage stats
"""
from django.conf import settings
from django.db import models


def _table(name: str) -> str:
    """Build a db_table that's Postgres-schema-qualified in real life but a
    plain identifier under the SQLite-backed test settings (so DDL parses)."""
    if getattr(settings, "TESTING_SQLITE", False):
        return name
    return f'"public"."{name}"'


class AccountingUserRole(models.Model):
    ROLE_CHOICES = [
        ("livcor_accountant", "LivCor Accountant"),
        ("admin", "Admin"),
    ]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    role = models.CharField(max_length=32, choices=ROLE_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = _table("accounting_user_role")

    def __str__(self):
        return f"{self.user} ({self.get_role_display()})"


class AccountingConversation(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = _table("accounting_conversation")
        ordering = ["-updated_at"]

    def __str__(self):
        return self.title or f"Conversation #{self.pk}"


class AccountingMessage(models.Model):
    ROLE_CHOICES = [("user", "user"), ("assistant", "assistant")]

    conversation = models.ForeignKey(
        AccountingConversation,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role = models.CharField(max_length=16, choices=ROLE_CHOICES)
    content = models.TextField()
    input_tokens = models.IntegerField(null=True, blank=True)
    output_tokens = models.IntegerField(null=True, blank=True)
    cache_read_tokens = models.IntegerField(null=True, blank=True)
    # Cold-cache writes are billed separately from cached reads in Anthropic's
    # pricing model; tracking both lets us reconcile per-conversation spend.
    cache_creation_tokens = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = _table("accounting_message")
        ordering = ["created_at"]
