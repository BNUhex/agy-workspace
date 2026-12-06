"""Check single-click hit testing in windows with client-side surface offsets."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from agy_links import Gdk, Link, TerminalLinks


class LinkCoordinatesTests(unittest.TestCase):
    def test_surface_offsets_are_removed_before_terminal_hit_testing(self):
        for dx, dy in ((25, 25), (-13, -9), (12, -7), (0, 0)):
            with self.subTest(origin=(dx, dy)):
                terminal = Mock()
                native = terminal.get_native.return_value
                native.get_surface_transform.return_value = dx, dy
                # The terminal starts at (210, 105) inside the window.
                native.translate_coordinates.side_effect = lambda _, x, y: (x - 210, y - 105)
                terminal.drag_check_threshold.return_value = False
                terminal.get_settings.return_value.get_property.return_value = 400
                controller = Mock()
                event = controller.get_current_event.return_value
                event.get_surface.return_value = native.get_surface.return_value
                event.get_position.return_value = True, 246.5 + dx, 137.5 + dy
                event.get_button.return_value = Gdk.BUTTON_PRIMARY
                event.get_modifier_state.return_value = 0
                event.get_time.return_value = 1000
                event.get_event_type.side_effect = (Gdk.EventType.BUTTON_PRESS, Gdk.EventType.BUTTON_RELEASE)

                link = Link("https://example.invalid/report")
                handler = TerminalLinks(terminal)
                handler.link_at = lambda x, y: link if (x, y) == (36.5, 32.5) else None
                with patch("agy_links.open_link") as opened:
                    handler.pointer_event(controller, event)
                    handler.pointer_event(controller, event)
                opened.assert_called_once_with(terminal.get_root.return_value, link)


if __name__ == "__main__":
    unittest.main()
