"""Offline quota redraw regressions. Run with --benchmark to measure GTK work."""

from pathlib import Path
import statistics
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1] / "app"))
import agy_quota as quota
from gi.repository import Gdk, Gtk


def session(account):
    return SimpleNamespace(account=SimpleNamespace(id=account), path=Path.cwd(),
                           term=SimpleNamespace(quota_turn=None))


def sample():
    return [(name, {"5h": quota.Bucket("60%", .6), "weekly": quota.Bucket("80%", .8)})
            for name in ("Gemini", "Claude / GPT")]


@unittest.skipUnless(Gdk.Display.get_default(), "requires a GTK display")
class QuotaPanelTests(unittest.TestCase):
    def setUp(self):
        self.panel = quota.QuotaPanel(None)
        self.account = session("A")
        self.panel.set_session(self.account)
        self.panel.last_attempt["A"] = 1
        self.panel.received("A", sample(), "")

    def test_poll_and_native_updates_keep_cells_and_show_new_values_immediately(self):
        grid = self.panel.grid
        cell = grid.get_child_at(1, 1)
        bar = cell.get_first_child()
        label = cell.get_last_child()
        self.panel.received("A", sample(), "")
        self.assertIs(self.panel.grid, grid)
        self.panel.native_changed(self.account.term, 2, {"gemini-5h": {"remaining_fraction": 0.07}})
        self.assertIs(cell, self.panel.grid.get_child_at(1, 1))
        self.assertEqual(label.get_label(), "7%")
        self.assertIs(bar, cell.get_first_child())
        self.assertAlmostEqual(bar.get_fraction(), .07)
        self.assertTrue(bar.has_css_class("low"))
        self.panel.native_changed(self.account.term, 3, {"gemini-5h": {"remaining_fraction": 1}})
        self.assertFalse(bar.has_css_class("low"))
        self.panel.native_changed(self.account.term, 4, {"gemini-5h": {"disabled": True}})
        self.assertEqual(label.get_label(), "未启用")
        self.assertIs(cell.get_first_child(), label)
        self.panel.native_changed(self.account.term, 5, {"gemini-5h": {"remaining_fraction": 0}})
        self.assertEqual(label.get_label(), "0%")
        self.assertTrue(cell.get_first_child().has_css_class("low"))

    def test_replayed_sample_ignores_countdown_but_keeps_reset_changes(self):
        with patch.object(quota, "read_bucket", wraps=quota.read_bucket) as read:
            for i in range(10):
                self.panel.native_changed(self.account.term, 2 + i, {"gemini-5h": {
                    "remaining_fraction": .2, "reset_time": "2026-12-07T00:00:00Z", "reset_in_seconds": 100 - i}})
            self.assertEqual(read.call_count, 1)
            cell = self.panel.grid.get_child_at(1, 1)
            reset = cell.get_tooltip_text()
            self.panel.native_changed(self.account.term, 12, {"gemini-5h": {
                "remaining_fraction": .2, "reset_time": "2026-12-08T00:00:00Z"}})
            self.assertNotEqual(reset, cell.get_tooltip_text())
            self.assertEqual(read.call_count, 2)

    def test_late_poll_and_account_switch(self):
        panel = self.panel
        panel.inflight.add("A")
        panel.during_request["A"] = {}
        panel.native_changed(self.account.term, 3, {"gemini-5h": {"remaining_fraction": .2}})
        panel.received("A", sample(), "")
        self.assertEqual(panel.grid.get_child_at(1, 1).get_last_child().get_label(), "20%")
        panel.set_session(session("B"))
        self.assertIsNone(panel.grid)
        panel.native_changed(self.account.term, 4, {"gemini-5h": {"remaining_fraction": .1}})
        self.assertIsNone(panel.grid)
        panel.set_session(self.account)
        self.assertEqual(panel.grid.get_child_at(1, 1).get_last_child().get_label(), "20%")
        panel.received("A", None, "登录后可查看额度")
        self.assertIsNone(panel.grid)

    def test_refocused_tab_cannot_reapply_stale_values_on_its_next_redraw(self):
        panel = self.panel
        cached = {"gemini-5h": {"remaining_fraction": .7, "reset_in_seconds": 200}}
        self.account.term.last_quota = 2, cached
        panel.set_session(session("B"))
        panel.last_attempt["A"] = 3
        panel.received("A", sample(), "")
        panel.set_session(self.account)
        cell = panel.grid.get_child_at(1, 1)
        panel.native_changed(self.account.term, 4, {"gemini-5h": {"remaining_fraction": .7, "reset_in_seconds": 198}})
        self.assertEqual(cell.get_last_child().get_label(), "60%")
        panel.native_changed(self.account.term, 5, {"gemini-5h": {"remaining_fraction": .65}})
        self.assertEqual(cell.get_last_child().get_label(), "65%")


def benchmark():
    if not Gdk.Display.get_default():
        raise SystemExit("A GTK display is required")
    for scenario, count in (("unchanged usage", 300), ("changing live bucket", 300),
                            ("unchanged live buckets with countdown", 4000)):
        runs = []
        for _ in range(5):
            panel = quota.QuotaPanel(None)
            tab = session("A")
            panel.set_session(tab)
            groups = sample()
            panel.last_attempt["A"] = 1
            panel.received("A", groups, "")
            replacements = 0
            before = time.perf_counter()
            for i in range(count):
                grid = panel.grid
                if scenario == "unchanged usage":
                    panel.received("A", groups, "")
                elif scenario == "changing live bucket":
                    panel.native_changed(tab.term, 2 + i, {"gemini-5h": {"remaining_fraction": (5 + i % 95) / 100}})
                else:
                    raw = {"remaining_fraction": .4, "reset_time": "2026-12-07T00:00:00Z",
                           "reset_in_seconds": count - i}
                    panel.native_changed(tab.term, 2 + i, dict.fromkeys(("gemini-5h", "gemini-weekly",
                                                                        "3p-5h", "3p-weekly"), raw))
                replacements += grid is not panel.grid
            runs.append((time.perf_counter() - before) * 1000)
        print(f"{scenario}: {count} samples, median {statistics.median(runs):.1f} ms, "
              f"{replacements} grid replacements")


if __name__ == "__main__":
    if sys.argv[1:] == ["--benchmark"]:
        benchmark()
    else:
        unittest.main()
