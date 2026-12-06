#!/usr/bin/python3 -I
"""Local account nicknames and per-process launch settings for Antigravity CLI."""

from contextlib import closing
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
import uuid

LOCAL = "local"
ASSETS = Path(__file__).resolve().parent
USAGE = "用法：agy account list | add <账号名称> | use <账号名称>"


@dataclass(frozen=True)
class Account:
    id: str
    name: str


class AccountStore:
    def __init__(self, root=None, shared_gemini=None):
        data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        self.root = Path(root) if root is not None else data_home / "agy-workspace" / "accounts"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.shared_gemini = Path(shared_gemini) if shared_gemini else Path.home() / ".gemini"
        self.database = self.root / "accounts.sqlite3"
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS profiles (id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE)")
            db.execute("CREATE TABLE IF NOT EXISTS preference (slot INTEGER PRIMARY KEY CHECK(slot=1), profile_id TEXT NOT NULL REFERENCES profiles(id))")
            db.execute("INSERT OR IGNORE INTO profiles VALUES (?, ?, ?)", (LOCAL, "本机账号", "本机账号"))
            db.execute("INSERT OR IGNORE INTO preference VALUES (1, ?)", (LOCAL,))
        self.database.chmod(0o600)

    def connect(self):
        db = sqlite3.connect(self.database, timeout=4)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def selected(self):
        with closing(self.connect()) as db:
            row = db.execute("SELECT id, name FROM profiles JOIN preference ON profiles.id=preference.profile_id WHERE slot=1").fetchone()
        return Account(*row)

    def all(self):
        with closing(self.connect()) as db:
            return [Account(*row) for row in db.execute("SELECT id, name FROM profiles ORDER BY rowid")]

    def get(self, account_id):
        with closing(self.connect()) as db:
            row = db.execute("SELECT id, name FROM profiles WHERE id=?", (account_id,)).fetchone()
        if row is None:
            raise ValueError("找不到这个账号。")
        return Account(*row)

    def by_name(self, name):
        key = unicodedata.normalize("NFKC", name.strip()).casefold()
        with closing(self.connect()) as db:
            row = db.execute("SELECT id, name FROM profiles WHERE name_key=?", (key,)).fetchone()
        if row is None:
            raise ValueError("找不到这个账号，请用 agy account list 查看名称。")
        return Account(*row)

    def select(self, account_id):
        account = self.get(account_id)
        with closing(self.connect()) as db, db:
            db.execute("UPDATE preference SET profile_id=? WHERE slot=1", (account_id,))
        return account

    def add(self, name, *, select=True):
        name = name.strip()
        if not name or len(name) > 32 or not name.isprintable():
            raise ValueError("请输入 1 至 32 个可显示字符作为账号名称。")
        key = unicodedata.normalize("NFKC", name).casefold()
        account = Account(uuid.uuid4().hex, name)
        with closing(self.connect()) as db, db:
            try:
                db.execute("INSERT INTO profiles VALUES (?, ?, ?)", (account.id, name, key))
            except sqlite3.IntegrityError as exc:
                raise ValueError("这个名称已被使用，请换一个。") from exc
            if select:
                db.execute("UPDATE preference SET profile_id=? WHERE slot=1", (account.id,))
        return account

    def launch(self, account_id):
        """Return (CLI flags, process-only environment), without opening any token."""
        if account_id == LOCAL:
            return [], {}
        account = self.get(account_id)
        if len(account.id) != 32 or any(ch not in "0123456789abcdef" for ch in account.id):
            raise ValueError("账号标识无效，无法打开登录目录。")
        location = self.root / account.id
        gemini = location / "gemini"
        config = location / "config"
        cli = gemini / "antigravity-cli"
        for directory in (location, config, gemini, cli):
            directory.mkdir(mode=0o700, exist_ok=True)
        self.share_conversations(gemini, cli)
        settings = cli / "settings.json"
        if not settings.exists():
            initial = {"colorScheme": "terminal", "runningLightSpeed": "slow",
                       "statusLine": {"type": "command", "command": shlex.quote(str(ASSETS / "statusline.py"))}}
            # Link the complete private file once; a second launch cannot truncate it.
            with tempfile.NamedTemporaryFile(dir=cli, delete=False) as handle:
                temp = Path(handle.name)
                try:
                    handle.write((json.dumps(initial, ensure_ascii=False, indent=2) + "\n").encode())
                    handle.flush()
                    os.fsync(handle.fileno())
                    try:
                        os.link(temp, settings)
                    except FileExistsError:
                        pass
                finally:
                    temp.unlink(missing_ok=True)
        flags = ["--gemini_dir", str(gemini), "--app_data_dir", "antigravity-cli"]
        env = {"XDG_CONFIG_HOME": str(config), "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1",
               "ANTIGRAVITY_CREDENTIAL_SCOPE": "agy-workspace-" + account.id,
               "AGY_WORKSPACE_PROFILE_ID": account.id}
        return flags, env

    @staticmethod
    def shared_link(link, target):
        try:
            link.symlink_to(target)
        except FileExistsError:
            if not link.is_symlink() or link.readlink() != target:
                raise ValueError(f"本地记录目录发生冲突，已保留原文件：{link}")

    def share_conversations(self, gemini, cli):
        # These are the native transcript, artifact, search and live-session stores.
        # Point SQLite itself at the canonical database; its WAL/SHM stay beside it.
        shared_cli = self.shared_gemini / "antigravity-cli"
        shared_cli.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in ("conversations", "brain", "annotations", "implicit", "presence", "cache"):
            source = shared_cli / name
            source.mkdir(mode=0o700, exist_ok=True)
            self.shared_link(cli / name, source)
        self.shared_link(cli / "conversation_summaries.db", shared_cli / "conversation_summaries.db")
        project_config = self.shared_gemini / "config" / "projects"
        project_config.mkdir(mode=0o700, parents=True, exist_ok=True)
        (gemini / "config").mkdir(mode=0o700, exist_ok=True)
        self.shared_link(gemini / "config" / "projects", project_config)
        # agy also checks the older app location when resuming an explicit ID.
        legacy = self.shared_gemini / "antigravity"
        if legacy.is_dir():
            private_legacy = gemini / "antigravity"
            private_legacy.mkdir(mode=0o700, exist_ok=True)
            for name in ("conversations", "brain", "annotations", "implicit"):
                if (legacy / name).is_dir():
                    self.shared_link(private_legacy / name, legacy / name)


def command_args(argv, flags):
    # Go's top-level flags work in front of the command and need to survive retries.
    return [argv[0], *flags, *argv[1:]]


def desktop_command(store, account_id, args):
    """Run a command under the same shell, proxy and identity as its desktop tab."""
    shell = shutil.which("zsh")
    if not shell:
        raise OSError("找不到 zsh。")
    flags, profile_env = store.launch(account_id)
    env = {"AGY_DESKTOP": "1", "AGY_WORKSPACE_PROFILE_ID": account_id, **profile_env}
    start = 'agy "$@"'
    if "XDG_CONFIG_HOME" in profile_env:
        # Apply XDG only after zsh has loaded the user's normal configuration.
        flags = [env.pop("XDG_CONFIG_HOME"), *flags]
        start = 'unset AGY_ADC_AUTH; export XDG_CONFIG_HOME="$1"; shift; agy "$@"'
    return [shell, "-ic", start, "agy", *flags, *args], env


def prepare(argv):
    store = AccountStore()
    pinned = os.environ.get("AGY_WORKSPACE_PROFILE_ID")
    account_id = pinned or store.selected().id
    flags, env = store.launch(account_id)
    if flags:
        os.environ.pop("AGY_ADC_AUTH", None)
        # Keep the explicit Google OAuth identity for this launch even when tools
        # started inside it later change the default for future sessions.
        os.environ.update(env)
    return command_args(argv, flags)


def main(args):
    if args[:1] == ["--exec"] and len(args) > 1:
        cmd = prepare(args[1:])
        os.execv(cmd[0], cmd)
    if args in (["--help"], ["-h"], ["help"]):
        print(USAGE)
        return 0
    store = AccountStore()
    if not args or args == ["list"]:
        selected = store.selected().id
        for account in store.all():
            print(("* " if account.id == selected else "  ") + account.name)
    elif len(args) == 2 and args[0] == "add":
        account = store.add(args[1])
        print(f"已添加并选择「{account.name}」。运行 agy 完成 Google 登录。")
    elif len(args) == 2 and args[0] == "use":
        account = store.select(store.by_name(args[1]).id)
        print(f"新会话将使用「{account.name}」。")
    else:
        print(USAGE, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"agy：{exc}", file=sys.stderr)
        sys.exit(1)
