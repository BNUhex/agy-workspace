#!/usr/bin/env python3
"""Install Agy Workspace for the current Linux user."""

import argparse
import configparser
import fcntl
import json
import os
from pathlib import Path
import shlex
import stat
import sys
import tempfile


APP_ID = "local.agy.Workspace"
SOURCE = Path(__file__).resolve().parent / "app"
FILES = (
    "agy_statusline.py", "agy_ui.py", "agy_accounts.py", "agy_history.py", "agy_links.py",
    "agy_live_quota.py", "agy_quota.py", "agy_terminal.py", "agy_light_term.py",
    "statusline.py", "agy-light-term.zsh", "appearance.css", "workspace.svg",
)
EXECUTABLE = {"agy_ui.py", "statusline.py"}


def write_atomic(path, content, mode, previous):
    """Publish a complete file, detecting edits since its contents were checked."""
    if previous == content and path.stat().st_mode & 0o777 == mode:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            os.fchmod(handle.fileno(), mode)
            handle.write(content)
            handle.flush()
            if previous is None:
                os.link(temp, path)  # Fail if another writer created it first.
            else:
                if path.is_symlink() or path.read_bytes() != previous:
                    raise ValueError(f"File changed during installation. Run the installer again: {path}")
                os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def existing_file(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"Expected a regular file: {path}")
    return path.read_bytes() if path.exists() else None


def check_link(path, allowed):
    if os.path.lexists(path) and not (path.is_symlink() and path.resolve() in allowed):
        raise ValueError(f"Another file already uses this launcher or icon path: {path}")


def install_link(path, target, old_target=None):
    if path.is_symlink() and path.resolve() == target.resolve():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if not os.path.lexists(path):
        path.symlink_to(target)
    elif old_target is not None and path.is_symlink() and path.resolve() == old_target.resolve():
        # Replace the earlier release's icon link in one rename.
        with tempfile.TemporaryDirectory(dir=path.parent) as scratch:
            link = Path(scratch) / "link"
            link.symlink_to(target)
            os.replace(link, path)
    else:
        raise ValueError(f"Another file already uses this launcher or icon path: {path}")


def desktop_value(value):
    if not value.isprintable():
        raise ValueError("The install and home paths must use printable characters for a desktop entry.")
    return value.replace("\\", "\\\\")


def desktop_arg(path):
    # Exec quoting is parsed after the desktop entry's own backslash escapes.
    value = str(path).replace("%", "%%")
    for char in ("\\", '"', "$", "`"):
        value = value.replace(char, "\\" + char)
    return desktop_value('"' + value + '"')


def desktop_entry(launcher, home):
    return f"""[Desktop Entry]
Type=Application
Name=Agy Workspace
Comment=Open the local Antigravity CLI workspace
Comment[zh_CN]=打开本机 Antigravity CLI 工作区
Exec=/usr/bin/env {desktop_arg(launcher)} {desktop_arg(home)}
Path={desktop_value(str(home))}
Icon={APP_ID}
Terminal=false
Categories=Development;
Keywords=agy;terminal;Antigravity;
StartupNotify=true
X-Agy-Workspace-Installer=true
""".encode()


def owned_desktop(content, launcher):
    if not content:
        return False
    entry = configparser.ConfigParser(interpolation=None)
    try:
        entry.read_string(content.decode())
        fields = entry["Desktop Entry"]
        return fields.get("Type") == "Application" and fields.get("Icon") == APP_ID and (
            fields.get("X-Agy-Workspace-Installer") == "true" or fields.get("Exec") == str(launcher)
        )
    except (configparser.Error, KeyError, UnicodeError):
        return False


def statusline_plan(path, program, replace):
    previous = existing_file(path)
    settings = json.loads(previous) if previous is not None else {}
    if not isinstance(settings, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    command = shlex.quote(str(program))
    current = settings.get("statusLine")
    if isinstance(current, dict) and current.get("command") in (command, str(program)):
        updated = dict(current, command=command)
        if replace:
            updated.update(type="command", enabled=True)
    elif "statusLine" in settings and not replace:
        return None, "Kept your existing statusLine. Use --replace-statusline to enable the workspace status line."
    else:
        updated = {"type": "command", "command": command}
    if current == updated:
        return None, "The workspace status line is already configured."
    settings["statusLine"] = updated
    payload = (json.dumps(settings, ensure_ascii=False, indent=2) + "\n").encode()
    mode = stat.S_IMODE(path.stat().st_mode) if previous is not None else 0o600
    return (path, payload, mode, previous), "Configured the workspace status line."


def install(args):
    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    if not data.is_absolute():
        raise ValueError("XDG_DATA_HOME must be an absolute path.")
    app = data / "agy-workspace"
    launcher = home / ".local/bin/agy-ui"
    desktop = data / "applications" / f"{APP_ID}.desktop"
    icon = data / "icons/hicolor/scalable/apps" / f"{APP_ID}.svg"
    sources = {name: (SOURCE / name).read_bytes() for name in FILES}
    if app.is_symlink():
        raise ValueError(f"Expected an application directory, found a symlink: {app}")
    app.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = os.open(app, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        old_desktop = existing_file(desktop)
        owned = owned_desktop(old_desktop, launcher)
        if old_desktop is not None and not owned:
            raise ValueError(f"Another application already uses this desktop entry: {desktop}")
        check_link(launcher, {(app / "agy_ui.py").resolve()})
        check_link(icon, {(app / "workspace.svg").resolve(), (app / "antigravity.svg").resolve()})
        writes = []
        for name, content in sources.items():
            path = app / name
            old = existing_file(path)
            if not owned and old is not None and old != content:
                raise ValueError(f"An unrecognized file already exists: {path}")
            writes.append((path, content, 0o700 if name in EXECUTABLE else 0o600, old))
        entry = desktop_entry(launcher, home)
        settings_edit, message = None, ""
        if not args.no_statusline:
            settings = (home / ".gemini/antigravity-cli/settings.json").resolve()
            settings_edit, message = statusline_plan(settings, app / "statusline.py", args.replace_statusline)
        for write in writes:
            write_atomic(*write)
        install_link(launcher, app / "agy_ui.py")
        install_link(icon, app / "workspace.svg", app / "antigravity.svg")
        write_atomic(desktop, entry, 0o644, old_desktop)
        if settings_edit:
            settings.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            write_atomic(*settings_edit)
    finally:
        os.close(directory)

    print(f"Installed Agy Workspace. Start it from the applications menu or run {shlex.quote(str(launcher))}.")
    if message:
        print(message)
    print("Optional zsh integration for account switching and light terminals (add this line to .zshrc):")
    print(f"source {shlex.quote(str(app / 'agy-light-term.zsh'))}")
    print("If you have an agy function or alias, the hook preserves it. See the README to opt in.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--replace-statusline", action="store_true",
                         help="replace the existing native CLI status line with the workspace status line")
    options.add_argument("--no-statusline", action="store_true",
                         help="skip the native CLI settings file")
    try:
        install(parser.parse_args())
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Installation stopped: {exc}\n")
