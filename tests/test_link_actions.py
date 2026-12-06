"""Check terminal link actions without opening desktop applications."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from agy_links import GLib, open_link, resolve_link


class LinkActionTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.parent = Mock()
        self.file_launcher = self.enterContext(patch("agy_links.Gtk.FileLauncher.new"))
        self.launch = self.enterContext(patch("agy_links.Gio.AppInfo.launch_default_for_uri_async"))

    def test_file_and_source_location_select_the_file(self):
        subprocess = self.enterContext(patch("agy_links.Gio.Subprocess.new"))
        document = self.folder / "汇报 #1.pptx"
        source = self.folder / "code.py"
        document.touch()
        source.touch()
        for label, target in ((document.as_uri(), document), ("code.py:12:3", source)):
            with self.subTest(label=label):
                self.file_launcher.reset_mock()
                open_link(self.parent, resolve_link(label, self.folder))
                self.file_launcher.assert_called_once()
                self.assertEqual(self.file_launcher.call_args.args[0].get_uri(), target.as_uri())
                launcher = self.file_launcher.return_value
                launcher.open_containing_folder.assert_called_once()
                parent, _, completed = launcher.open_containing_folder.call_args.args
                self.assertIs(parent, self.parent)
                result = Mock()
                completed(launcher, result)
                launcher.open_containing_folder_finish.assert_called_once_with(result)
                self.launch.assert_not_called()
                subprocess.assert_not_called()

    def test_file_selection_failure_opens_parent_directory(self):
        target = self.folder / "slides.pptx"
        target.touch()
        open_link(self.parent, resolve_link(target.name, self.folder))
        launcher = self.file_launcher.return_value
        launcher.open_containing_folder.assert_called_once()
        launcher.open_containing_folder_finish.side_effect = GLib.Error("selection unavailable")
        completed = launcher.open_containing_folder.call_args.args[2]
        completed(launcher, Mock())
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.args[0], self.folder.as_uri())

    def test_web_link_opens_in_default_browser(self):
        url = "https://example.invalid/slides?lang=zh#overview"
        open_link(self.parent, resolve_link(url, self.folder))
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.args[0], url)
        self.file_launcher.assert_not_called()

    def test_directory_opens_at_its_own_location(self):
        directory = self.folder / "资料 2026"
        directory.mkdir()
        open_link(self.parent, resolve_link(directory.as_uri(), self.folder))
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.args[0], directory.as_uri())
        self.file_launcher.assert_not_called()


if __name__ == "__main__":
    unittest.main()
