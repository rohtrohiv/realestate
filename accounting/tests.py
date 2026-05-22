"""Smoke tests for the accounting agent.

These tests exercise routing + decorators only; they never call the live
Anthropic API. The agent call inside ``chat_api`` is monkey-patched.
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from accounting import agent as agent_mod
from accounting.models import AccountingMessage, AccountingUserRole

User = get_user_model()


def _create_user(username, **kw):
    return User.objects.create_user(username=username, password="x", **kw)


@override_settings(ACCOUNTING_AGENT_ENABLED=True)
class AccessControlTests(TestCase):
    def setUp(self):
        # Logged-out user
        self.anon = self.client

        # Authenticated user with no role
        self.no_role = _create_user("no_role", email="no_role@example.com")
        self.no_role_client = self.client_class()
        self.no_role_client.force_login(self.no_role)

        # Authenticated user with a LivCor accountant role
        self.livcor = _create_user("livcor_user", email="acct@example.com")
        AccountingUserRole.objects.create(
            user=self.livcor, role="livcor_accountant"
        )
        self.livcor_client = self.client_class()
        self.livcor_client.force_login(self.livcor)

    def test_anon_redirected_to_login(self):
        r = self.anon.get("/accounting/")
        # @login_required sends a 302 to LOGIN_URL
        self.assertEqual(r.status_code, 302)

    def test_user_without_role_blocked(self):
        r = self.no_role_client.get("/accounting/")
        self.assertEqual(r.status_code, 403)

    def test_livcor_user_allowed(self):
        r = self.livcor_client.get("/accounting/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "AccountKeeper")


@override_settings(ACCOUNTING_AGENT_ENABLED=False)
class KillSwitchTests(TestCase):
    def setUp(self):
        self.livcor = _create_user("kill_user", email="kill@example.com")
        AccountingUserRole.objects.create(
            user=self.livcor, role="livcor_accountant"
        )
        self.client.force_login(self.livcor)

    def test_page_404_when_disabled(self):
        r = self.client.get("/accounting/")
        self.assertEqual(r.status_code, 404)

    def test_new_conversation_404_when_disabled(self):
        r = self.client.post("/accounting/api/new/", data="{}", content_type="application/json")
        self.assertEqual(r.status_code, 404)


class CorpusTests(TestCase):
    def test_corpus_text_returns_nonempty(self):
        from accounting.agent import _CORPUS_PATH

        if not _CORPUS_PATH.exists():
            self.skipTest(
                f"Corpus not ingested yet at {_CORPUS_PATH}. "
                "Run `manage.py ingest_livcor_corpus` first."
            )
        # Clear in-process cache so the path-check above isn't sidestepped.
        agent_mod._corpus_cache = None
        text = agent_mod._corpus_text()
        self.assertGreater(len(text), 1000)
        self.assertIn("SOURCE:", text)


@override_settings(ACCOUNTING_AGENT_ENABLED=True)
class ChatApiTests(TestCase):
    def setUp(self):
        self.user = _create_user("chat_user", email="chat@example.com")
        AccountingUserRole.objects.create(
            user=self.user, role="livcor_accountant"
        )
        self.client.force_login(self.user)

    @mock.patch("accounting.views.agent.answer")
    def test_chat_api_stores_messages(self, mock_answer):
        mock_answer.return_value = {
            "text": "Per Traning_Create JE in Yardi.docx, you do X then Y.",
            "input_tokens": 42,
            "output_tokens": 18,
            "cache_read_tokens": 100_000,
            "cache_creation_tokens": 0,
        }
        # Create a conversation
        r = self.client.post(
            "/accounting/api/new/", data="{}", content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)
        conv_id = r.json()["conv_id"]

        # Send a message
        r = self.client.post(
            f"/accounting/api/{conv_id}/",
            data='{"user_message": "How do I create a JE?"}',
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)
        payload = r.json()
        self.assertIn("Traning_Create JE in Yardi.docx", payload["text"])
        self.assertEqual(payload["usage"]["cache_read_tokens"], 100_000)

        # Two messages persisted
        msgs = list(AccountingMessage.objects.filter(conversation_id=conv_id).order_by("id"))
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0].role, "user")
        self.assertEqual(msgs[1].role, "assistant")
        self.assertEqual(msgs[1].cache_read_tokens, 100_000)
