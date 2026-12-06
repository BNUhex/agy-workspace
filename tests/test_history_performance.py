"""Regression checks for selecting history while other terminal sessions are open."""

import fcntl
import os
from pathlib import Path
import pty
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from agy_history import owned_conversation_id
from agy_ui import Session, Workspace


class OpenHistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.shared = Path(tmp.name)
        self.target = str(uuid.uuid4())
        presence = self.shared / "antigravity-cli" / "presence"
        presence.mkdir(parents=True)
        self.lockfile = self.enterContext((presence / (self.target + ".lock")).open("wb"))
        self.account = SimpleNamespace(id="example")
        self.window = Mock(spec=Workspace)
        self.window.handoff_timer = self.window.close_dialog = None
        self.window.destroying = False
        self.window.store = SimpleNamespace(shared_gemini=self.shared)
        self.window.list = Mock()
        self.window.sessions = []
        self.window.get_application.return_value.get_windows.return_value = [self.window]

    def add_tab(self, fallback=None, owned=None):
        tab = object.__new__(Session)
        tab.conversation_id = fallback
        tab.ended = False
        tab.account = self.account
        tab.row = object()
        tab.term = Mock()
        tab.term.handoff_state = (False, None, False)
        owner = PropertyMock(return_value=owned)
        type(tab.term).locked_chat_id = owner
        self.window.sessions.append(tab)
        return tab, owner

    def select(self):
        Workspace.open_conversation(self.window, self.shared, self.account, self.target, "Example")

    def test_inactive_target_skips_process_ownership_scans(self):
        owners = [self.add_tab()[1] for _ in range(6)]
        self.select()
        for owner in owners:
            owner.assert_not_called()
        self.window.add_session.assert_called_once()

    def test_occupied_target_still_finds_live_owner(self):
        fcntl.flock(self.lockfile, fcntl.LOCK_EX)
        _, other = self.add_tab()
        tab, owner = self.add_tab(owned=self.target)
        self.select()
        owner.assert_called_once()
        other.assert_called_once()
        self.window.list.select_row.assert_called_once_with(tab.row)
        self.window.add_session.assert_not_called()

    def test_rechecks_tab_launched_with_selected_id_after_it_switches(self):
        _, owner = self.add_tab(fallback=self.target, owned=str(uuid.uuid4()))
        self.select()
        owner.assert_called_once()
        self.window.list.select_row.assert_not_called()
        self.window.add_session.assert_called_once()

    def test_lock_acquired_during_tab_scan_prevents_duplicate_launch(self):
        self.add_tab()
        other, _ = self.add_tab()

        def acquire_lock():
            fcntl.flock(self.lockfile, fcntl.LOCK_EX)
            return False, None, False

        type(other.term).handoff_state = PropertyMock(side_effect=acquire_lock)
        self.select()
        self.window.add_session.assert_not_called()
        self.window.confirm_close.assert_called_once()

    def test_unreadable_lock_checks_processes_and_refuses_duplicate(self):
        _, owner = self.add_tab()
        with patch("agy_ui.conversation_in_use", side_effect=PermissionError):
            self.select()
        owner.assert_called_once()
        self.window.add_session.assert_not_called()
        self.window.confirm_close.assert_called_once()


class OwnerTests(unittest.TestCase):
    def test_pty_ownership_requires_current_file_lock_and_saved_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp)
            app_dir = shared / "antigravity-cli"
            presence = app_dir / "presence"
            presence.mkdir(parents=True)
            chat = str(uuid.uuid4())
            target = presence / (chat + ".lock")
            db = sqlite3.connect(app_dir / "conversation_summaries.db")
            self.addCleanup(db.close)
            db.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, step_count INTEGER)")
            db.execute("INSERT INTO conversation_summaries VALUES (?, 0)", (chat,))
            db.commit()
            master, slave = pty.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            child_code = """
import fcntl, os, sys, termios
fcntl.ioctl(int(sys.argv[1]), termios.TIOCSCTTY, 0)
with open(sys.argv[2], "w") as first:
    fcntl.flock(first, fcntl.LOCK_EX)
    os.write(1, b"1")
    if os.read(0, 1):
        with open(sys.argv[3], "w") as second:
            fcntl.flock(second, fcntl.LOCK_EX)
            os.write(1, b"2")
            os.read(0, 1)
"""
            second = presence / (str(uuid.uuid4()) + ".lock")
            with subprocess.Popen([sys.executable, "-I", "-S", "-c", child_code,
                                   str(slave), target, second], pass_fds=(slave,),
                                  start_new_session=True, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE) as child:
                with patch("agy_history.shutil.which", return_value=sys.executable):
                    self.assertEqual(child.stdout.read(1), b"1")
                    self.assertIsNone(owned_conversation_id(child.pid, shared))
                    db.execute("UPDATE conversation_summaries SET step_count=2")
                    db.commit()
                    self.assertEqual(owned_conversation_id(child.pid, shared), chat)
                    child.stdin.write(b"2")
                    child.stdin.flush()
                    self.assertEqual(child.stdout.read(1), b"2")
                    self.assertIsNone(owned_conversation_id(child.pid, shared))
                    target.unlink()
                    target.touch()
                    self.assertIsNone(owned_conversation_id(child.pid, shared))


if __name__ == "__main__":
    unittest.main()
