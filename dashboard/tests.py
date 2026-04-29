"""Unit tests for dashboard helpers.

Each TestCase is small and standalone; we mock external IO (Graph API,
DB) where it would otherwise reach out. Run via:

    python manage.py test dashboard
"""
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase


class CreateCalendarReminderTests(TestCase):
    """Verifies the Graph payload shape for ``create_calendar_reminder``.

    The Graph POST is mocked — we never actually create an event during tests.
    """

    def _mocked_graph_post(self, captured: dict):
        def _post(path, payload):
            captured['path'] = path
            captured['payload'] = payload
            return {'id': 'AAMkA-test-id', 'subject': payload.get('subject'),
                    'webLink': 'https://outlook.test/calendar/0/AAMkA-test-id'}
        return _post

    def test_payload_shape_and_url(self):
        from dashboard import graph_api

        captured = {}
        when_dt = datetime(2026, 5, 1, 8, 30, 0, tzinfo=ZoneInfo('America/Chicago'))
        with patch.object(graph_api, '_graph_post', side_effect=self._mocked_graph_post(captured)):
            out = graph_api.create_calendar_reminder(
                'theresa.morgan@olympusproperty.com',
                'AP monthly QC',
                when_dt,
                duration_minutes=30,
                body_html='<p>kick off the AP review</p>',
                reminder_minutes_before=0,
                timezone='Central Standard Time',
            )

        self.assertIsNotNone(out)
        self.assertEqual(out['id'], 'AAMkA-test-id')
        self.assertIn('webLink', out)

        # Endpoint
        self.assertEqual(
            captured['path'],
            '/users/theresa.morgan%40olympusproperty.com/events',
        )

        p = captured['payload']
        # Critical reminder-specific fields
        self.assertIs(p['isReminderOn'], True)
        self.assertEqual(p['reminderMinutesBeforeStart'], 0)
        self.assertIn('Olly Reminder', p['categories'])

        # Time fields are NAIVE ISO + Windows-tz id
        self.assertEqual(p['start']['timeZone'], 'Central Standard Time')
        self.assertEqual(p['start']['dateTime'], '2026-05-01T08:30:00')
        self.assertEqual(p['end']['timeZone'], 'Central Standard Time')
        self.assertEqual(p['end']['dateTime'], '2026-05-01T09:00:00')  # +30min

        # Subject + body
        self.assertEqual(p['subject'], 'AP monthly QC')
        self.assertEqual(p['body']['contentType'], 'HTML')
        self.assertIn('AP review', p['body']['content'])

    def test_returns_none_on_graph_error(self):
        from dashboard import graph_api

        def _boom(path, payload):
            raise RuntimeError('graph: 500 internal error')

        when_dt = datetime(2026, 5, 1, 8, 30, 0, tzinfo=ZoneInfo('America/Chicago'))
        with patch.object(graph_api, '_graph_post', side_effect=_boom):
            out = graph_api.create_calendar_reminder(
                'x@example.com', 'noop', when_dt,
            )
        self.assertIsNone(out)

    def test_categories_400_retry_strips_field(self):
        from dashboard import graph_api

        calls = []

        def _flaky(path, payload):
            calls.append(dict(payload))  # snapshot
            if len(calls) == 1:
                raise RuntimeError('400 Bad Request: category Olly Reminder is not allowed')
            return {'id': 'retry-id', 'subject': payload.get('subject'), 'webLink': 'http://x'}

        when_dt = datetime(2026, 5, 1, 8, 30, 0, tzinfo=ZoneInfo('America/Chicago'))
        with patch.object(graph_api, '_graph_post', side_effect=_flaky):
            out = graph_api.create_calendar_reminder(
                'x@example.com', 'noop', when_dt,
            )
        self.assertEqual(out['id'], 'retry-id')
        # First call had categories, retry call did not.
        self.assertIn('categories', calls[0])
        self.assertNotIn('categories', calls[1])
