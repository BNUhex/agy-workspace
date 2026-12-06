"""Exercise the installed, isolated status-line executable as the CLI runs it."""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


class StatusLineHookTests(unittest.TestCase):
    def test_installed_hook_renders_and_updates_desktop_session(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            data = home / "Application Data"
            env = {"HOME": folder, "XDG_DATA_HOME": str(data), "PATH": os.defpath}
            subprocess.run([sys.executable, ROOT / "install.py", "--no-statusline"],
                           env=env, check=True, capture_output=True)
            hook = data / "agy-workspace/statusline.py"
            marker = home / "agy-handoff-test"
            marker.touch(mode=0o600)
            address = f"agy.quota.{os.getuid()}.{os.urandom(32).hex()}"
            env.update(AGY_DESKTOP="1", AGY_WORKSPACE_QUOTA_SOCKET=address,
                       AGY_WORKSPACE_HANDOFF_FILE=str(marker), NO_COLOR="1")
            payload = {"agent_state": "idle", "conversation_id": str(uuid4()),
                       "model": {"display_name": "Demo"}, "terminal_width": 120,
                       "quota": {"gemini-5h": {"remaining_fraction": 0}}}
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as receiver:
                receiver.bind("\0" + address)
                receiver.settimeout(3)
                run = subprocess.run([hook], input=json.dumps(payload), text=True,
                                     cwd=home, env=env, capture_output=True, check=True)
                _observed, quota = json.loads(receiver.recv(4096))
            self.assertIn("就绪", run.stdout)
            self.assertIn("Demo", run.stdout)
            self.assertEqual(json.loads(marker.read_bytes())["id"], payload["conversation_id"])
            self.assertEqual(quota, payload["quota"])
