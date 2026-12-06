"""Offline regressions for the account, quota and link behaviors."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import quote


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from agy_accounts import AccountStore, LOCAL
from agy_links import resolve_link
from agy_live_quota import _select_buckets
from agy_quota import Bucket, merge_groups, parse_usage, read_bucket


class QuotaTests(unittest.TestCase):
    def test_usage_groups_keep_their_own_windows(self):
        groups = [
            {"name": "Gemini Models", "buckets": [
                {"window": "5h", "remaining_fraction": 0},
                {"window": "weekly", "remaining_fraction": 0.75},
                {"window": "monthly", "remaining_fraction": 1},
            ]},
            {"name": "Claude and GPT models", "buckets": [
                {"window": "weekly", "remaining_amount": 0},
            ]},
        ]
        envelope = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": groups}}}
        parsed = dict(parse_usage("Shell banner\n" + json.dumps(envelope)))
        self.assertEqual(parsed, {
            "Gemini": {"5h": Bucket("0%", 0), "weekly": Bucket("75%", 0.75)},
            "Claude / GPT": {"weekly": Bucket("0")},
        })

    def test_aggregate_only_usage_does_not_fill_both_windows(self):
        data = {"groups": [{"name": "Gemini Models", "buckets": [
            {"window": "all", "remaining_fraction": 0.4},
        ]}]}
        response = {"status": "SUCCESS", "command": {"name": "usage", "data": data}}
        with self.assertRaises(ValueError):
            parse_usage(json.dumps(response))
        self.assertEqual(_select_buckets({"remaining_fraction": 0.4}), {})

    def test_zero_missing_and_disabled_are_distinct(self):
        self.assertEqual(read_bucket({"remaining_fraction": 0}).fraction, 0)
        self.assertIsNone(read_bucket({}).fraction)
        self.assertEqual(read_bucket({"disabled": True, "remaining_fraction": 0}).text, "未启用")
        for value in (True, -0.1, 1.1):
            with self.subTest(value=value):
                self.assertIsNone(read_bucket({"remaining_fraction": value}).fraction)

    def test_live_status_only_carries_quota_fields(self):
        filtered = _select_buckets({
            "gemini-5h": {"remaining_fraction": 0, "extra": "irrelevant"},
            "3p-weekly": {"disabled": True},
            "unexpected": {"remaining_fraction": 1},
        })
        self.assertEqual(filtered, {"gemini-5h": {"remaining_fraction": 0},
                                    "3p-weekly": {"disabled": True}})

    def test_partial_update_preserves_other_provider_and_window(self):
        before = [("Gemini", {"5h": Bucket("20%", 0.2), "weekly": Bucket("70%", 0.7)}),
                  ("Claude / GPT", {"weekly": Bucket("80%", 0.8)})]
        after = dict(merge_groups(before, {"Gemini": {"5h": Bucket("0%", 0)}}))
        self.assertEqual(after["Gemini"], {"5h": Bucket("0%", 0), "weekly": Bucket("70%", 0.7)})
        self.assertEqual(after["Claude / GPT"], before[1][1])
        self.assertEqual(before[0][1]["5h"], Bucket("20%", 0.2))


class LinkTests(unittest.TestCase):
    def test_web_link_preserves_query_and_balanced_parentheses(self):
        url = "https://example.invalid/docs/a(b)?lang=en#examples"
        self.assertEqual(resolve_link(url + ").", ".").uri, url)
        self.assertIsNone(resolve_link("https://", "."))

    def test_local_sources_resolve_in_the_tab_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            source = cwd / "文档" / "example file.py"
            source.parent.mkdir()
            source.touch()
            relative = str(source.relative_to(cwd))
            for label, explicit in [(f'"{relative}":12:3', False),
                                    (f"./{quote(relative)}:12:3", True),
                                    (source.as_uri() + "#L12C3", True)]:
                with self.subTest(label=label):
                    target = resolve_link(label, cwd, explicit=explicit)
                    self.assertIsNotNone(target)
                    self.assertEqual((target.path, target.line, target.column), (source, 12, 3))
            self.assertIsNone(resolve_link("file://remote.invalid" + source.absolute().as_posix(), cwd))

    def test_explicit_link_prefers_an_existing_literal_percent_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            literal = cwd / "note%20one.txt"
            literal.touch()
            (cwd / "note one.txt").touch()
            self.assertEqual(resolve_link("./note%20one.txt", cwd, explicit=True).path, literal)
            self.assertIsNone(resolve_link("./missing%00.txt", cwd, explicit=True))


class AccountTests(unittest.TestCase):
    def test_accounts_share_chat_history_but_keep_separate_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            shared = base / "shared"
            store = AccountStore(base / "profiles", shared_gemini=shared)
            first = store.add("Work")
            second = store.add("Personal")
            self.assertEqual(store.selected(), second)
            self.assertEqual(store.launch(LOCAL), ([], {}))
            paths, environments = [], []
            for account in (first, second):
                flags, env = store.launch(account.id)
                paths.append(Path(flags[flags.index("--gemini_dir") + 1]) / "antigravity-cli")
                environments.append(env)
                self.assertEqual(env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"], "1")
            self.assertNotEqual(environments[0]["XDG_CONFIG_HOME"], environments[1]["XDG_CONFIG_HOME"])
            self.assertNotEqual(environments[0]["ANTIGRAVITY_CREDENTIAL_SCOPE"],
                                environments[1]["ANTIGRAVITY_CREDENTIAL_SCOPE"])

            chat = paths[0] / "conversations" / "example.pb"
            chat.write_bytes(b"example")
            self.assertTrue(chat.samefile(paths[1] / "conversations" / chat.name))
            self.assertTrue(chat.samefile(shared / "antigravity-cli" / "conversations" / chat.name))
            marker = "antigravity-oauth-token"
            (paths[0] / marker).write_text("test marker", encoding="utf-8")
            self.assertFalse((paths[1] / marker).exists())
            self.assertFalse((shared / "antigravity-cli" / marker).exists())


if __name__ == "__main__":
    unittest.main()
