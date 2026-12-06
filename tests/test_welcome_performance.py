"""Welcome redraw regressions using an actual GTK display and VTE viewport."""

from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from agy_ui import Gdk, GLib, Gtk, Vte, Welcome


class CountingTerminal(Vte.Terminal):
    reads = 0

    def get_text_format(self, format):
        self.reads += 1
        return super().get_text_format(format)


@unittest.skipUnless(Gdk.Display.get_default(), "requires a GTK display")
class WelcomeTests(unittest.TestCase):
    def setUp(self):
        self.term = CountingTerminal()
        self.welcome = Welcome(self.term)
        self.canvas = Gtk.Overlay(child=self.term)
        self.canvas.add_overlay(self.welcome)
        self.stack = Gtk.Stack()
        self.stack.add_child(self.canvas)
        self.other = Gtk.Label(label="Other tab")
        self.stack.add_child(self.other)
        self.window = Gtk.Window(child=self.stack, default_width=800, default_height=540)
        self.addCleanup(self.window.destroy)
        self.addCleanup(self.welcome.dismiss)
        self.window.present()
        self.wait_for(lambda: self.term.get_height() >= 480 and self.term.reads > 0)

    def wait_for(self, condition):
        deadline = time.monotonic() + 3
        context = GLib.MainContext.default()
        while not condition():
            self.assertLess(time.monotonic(), deadline, "GTK update timed out")
            while context.pending():
                context.iteration(False)
            time.sleep(0.002)

    def burst_reads(self):
        self.term.reads = 0
        for _ in range(20):
            self.term.emit("contents-changed")
        self.wait_for(lambda: not self.welcome.refresh_source)
        return self.term.reads

    def test_only_one_read_for_a_burst_and_none_for_hidden_tabs(self):
        self.assertEqual(self.burst_reads(), 1)
        self.stack.set_visible_child(self.other)
        self.wait_for(lambda: not self.term.get_mapped())
        self.assertEqual(self.burst_reads(), 0)
        self.stack.set_visible_child(self.canvas)
        self.wait_for(lambda: self.term.reads > 0)

    def test_scrollback_and_selection_skip_reads(self):
        self.term.set_scrollback_lines(2048)
        self.term.feed(b"synthetic history\r\n" * 1000)
        adjustment = self.term.get_vadjustment()
        self.wait_for(lambda: adjustment.get_upper() >= 1000)
        adjustment.set_value(100)
        self.assertEqual(self.burst_reads(), 0)
        adjustment.set_value(adjustment.get_upper())
        self.term.select_all()
        self.assertEqual(self.burst_reads(), 0)
        self.term.unselect_all()
        self.assertEqual(self.burst_reads(), 1)

    def test_dialog_visibility_input_and_dismiss_pending_work(self):
        rows = self.term.get_row_count()
        self.term.feed(f"\x1b[?1049h\x1b[HAntigravity CLI\x1b[{rows};1H? for shortcuts".encode())
        self.wait_for(self.welcome.get_visible)
        self.term.feed(b"\x1b[14;1HDo you trust")
        self.wait_for(lambda: not self.welcome.get_visible())
        self.term.feed(b"\x1b[14;1H\x1b[2K")
        self.wait_for(self.welcome.get_visible)
        self.term.emit("contents-changed")
        self.assertTrue(self.welcome.refresh_source)
        self.assertFalse(self.welcome.on_key())
        self.assertFalse(self.welcome.get_visible())
        self.assertFalse(self.welcome.refresh_source)
        self.assertEqual(self.burst_reads(), 0)
