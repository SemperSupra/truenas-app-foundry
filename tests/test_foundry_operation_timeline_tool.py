"""Tool invocation over actual local journal and separate owner anchor."""
import pathlib
import tempfile
import unittest
from unittest import mock

import test_foundry_operation_anchor as fixtures
from test_foundry_operation_events import ctx
from test_foundry_operation_journal import events
import foundry_operation_anchor as anchor
import foundry_operation_events as ev
import foundry_operation_timeline_tool as tool


class TimelineToolTests(unittest.TestCase):
    def setUp(self):
        local = self.enterContext(tempfile.TemporaryDirectory())
        independent = self.enterContext(tempfile.TemporaryDirectory())
        self.path = pathlib.Path(local) / "journal.jsonl"
        self.owner = fixtures.FixtureAuthority(pathlib.Path(independent) / "anchor.json")
        self.contexts = [ctx()]
        self.writer = self.enterContext(anchor.AnchoredJournal.create(
            self.path, self.contexts, read=self.owner.read, publish=self.owner.publish))
        self.rows = events()
        for ordinal, row in enumerate(self.rows[:2]):
            self.writer.ingest(row, ordinal, delivery="live")
        self.source = (self.path, self.contexts, self.owner.read)

    def test_two_clients_use_same_fixed_page_after_append(self):
        cli_grant = mock.Mock(return_value=self.source)
        mcp_grant = mock.Mock(return_value=self.source)
        first = tool.read_operation_timeline({"limit": 1}, authorized_source=cli_grant)
        self.writer.ingest(self.rows[2], 2, delivery="live")
        continuation = {"after": first["next_cursor"], "through": first["snapshot_cursor"]}
        before = self.path.read_bytes()
        commits = self.owner.calls
        cli = tool.read_operation_timeline(continuation, authorized_source=cli_grant)
        mcp = tool.read_operation_timeline(continuation, authorized_source=mcp_grant)
        self.assertEqual(cli, mcp)
        self.assertEqual([2], [record["ordinal"] for record in mcp["records"]])
        self.assertEqual(first["snapshot_cursor"], mcp["snapshot_cursor"])
        self.assertEqual("HISTORICAL_CUSTODY_ONLY", mcp["observation"])
        for field in ("origin_attested", "effects_verified", "admission_inferred", "retry_authorized"):
            self.assertIs(mcp[field], False)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(commits, self.owner.calls)
        self.assertEqual([mock.call(), mock.call()], cli_grant.call_args_list)
        mcp_grant.assert_called_once_with()

    def test_revocation_precedes_owner_read(self):
        grant = mock.Mock(side_effect=[self.source, None])
        page = tool.read_operation_timeline({"limit": 1}, authorized_source=grant)
        continuation = {"after": page["next_cursor"], "through": page["snapshot_cursor"]}
        with mock.patch.object(anchor, "read_timeline") as read:
            with self.assertRaisesRegex(ev.EventError, "^timeline_unavailable$"):
                tool.read_operation_timeline(continuation, authorized_source=grant)
            read.assert_not_called()

    def test_invalid_requests_never_select_a_source(self):
        grant = mock.Mock()
        cursor = self.writer.cursor()
        for arguments in (
            {"path": "/tmp/foreign"}, {"contexts": []}, {"read": {}}, {"scope": "foreign"},
            {"after": cursor}, {"through": {**cursor, "path": "/tmp/foreign"}},
            {"through": None}, {"limit": 129}, {"limit": True},
        ):
            with self.subTest(arguments=arguments), self.assertRaises(ev.EventError):
                tool.read_operation_timeline(arguments, authorized_source=grant)
        grant.assert_not_called()

    def test_stale_evidence_and_foreign_cursor_are_refused(self):
        before = self.path.read_bytes()
        grant = mock.Mock(return_value=self.source)
        cursor = self.writer.cursor()
        foreign = dict(cursor, journal_id="1" * 32)
        with self.assertRaisesRegex(ev.EventError, "^timeline_unavailable$"):
            tool.read_operation_timeline({"through": foreign}, authorized_source=grant)
        self.owner.mode = "unavailable"
        with self.assertRaisesRegex(ev.EventError, "^timeline_unavailable$"):
            tool.read_operation_timeline({}, authorized_source=grant)
        self.assertEqual(before, self.path.read_bytes())

    def test_owner_adapter_unexpected_failures_are_coarse(self):
        before = self.path.read_bytes()
        commits = self.owner.calls
        failures = (
            mock.Mock(side_effect=RuntimeError("fixture-private-diagnostic")),
            mock.Mock(side_effect=ValueError("fixture-private-value")),
            mock.Mock(return_value=(self.path, self.contexts)),
            mock.Mock(return_value=(self.path, self.contexts, None)),
        )
        for grant in failures:
            with self.subTest(grant=grant):
                with self.assertRaisesRegex(ev.EventError, "^timeline_unavailable$") as caught:
                    tool.read_operation_timeline({}, authorized_source=grant)
                self.assertIsNone(caught.exception.__cause__)
                self.assertIsNone(caught.exception.__context__)
                grant.assert_called_once_with()
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(commits, self.owner.calls)

    def test_validated_request_is_detached_before_owner_callback(self):
        first = tool.read_operation_timeline({"limit": 1}, authorized_source=lambda: self.source)
        arguments = {"after": first["next_cursor"].copy(),
                     "through": first["snapshot_cursor"].copy(), "limit": 1}
        expected = tool.read_operation_timeline(arguments, authorized_source=lambda: self.source)
        def resolve():
            arguments["through"]["tail_sha256"] = "b" * 64
            arguments["limit"] = 129
            return self.source
        actual = tool.read_operation_timeline(arguments, authorized_source=resolve)
        self.assertEqual(expected, actual)
        self.assertEqual([2], [r["ordinal"] for r in actual["records"]])

    def test_owner_cancellation_is_not_translated_to_read_refusal(self):
        grant = mock.Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            tool.read_operation_timeline({}, authorized_source=grant)
        grant.assert_called_once_with()
