#!/usr/bin/python3 -I
"""Render the Antigravity CLI status line from its per-redraw JSON payload."""

import fcntl
import json
import math
import os
import re
import stat
import sys
import time
import unicodedata


PALETTE = os.environ.get("AGY_STATUSLINE_PALETTE")
if PALETTE == "dark":
    BLUE, LILAC, TEAL = "7aa2f7", "bb9af7", "7dcfff"
    GREEN, AMBER, RED = "9ece6a", "e0af68", "f7768e"
    MUTED, TRACK, BADGE_TEXT = "929fc6", "556381", "1a1b26"
else:
    BLUE, LILAC, TEAL = "2358a2", "6445a0", "17685e"
    GREEN, AMBER, RED = "28634e", "855312", "a1344c"
    MUTED, TRACK, BADGE_TEXT = "526078", "738197", "f8f9fc"
STATES = {
    "idle": ("就绪", GREEN),
    "working": ("处理中", BLUE),
    "tool_use": ("调用工具", TEAL),
    "reviewing": ("检查中", LILAC),
    "initializing": ("启动中", MUTED),
    "authenticating": ("验证身份", AMBER),
    "error": ("出错", RED),
}
MODES = {"plan": "规划", "auto": "自动", "accept-edits": "接受编辑"}
CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
COLOR = "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
UUID_TEXT = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def update_conversation_id(data):
    path = os.environ.get("AGY_WORKSPACE_CONVERSATION_FILE", "")
    if (os.environ.get("AGY_DESKTOP") != "1" or not os.path.isabs(path)
            or not os.path.basename(path).startswith("agy-conversation-")):
        return
    value = data.get("conversation_id")
    if not isinstance(value, str) or (value and not UUID_TEXT.fullmatch(value)):
        return
    payload = value.lower().encode("ascii")
    try:
        # The desktop creates and owns this 0600 file. Never recreate it after
        # a terminal closes, even if this redraw arrived late.
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_size > 36):
                return
            if os.pread(fd, 37, 0) != payload:
                if payload:
                    os.pwrite(fd, payload, 0)
                else:
                    os.ftruncate(fd, 0)
        finally:
            os.close(fd)
    except OSError:
        pass


MARKER_BYTES = 320
# Timestamp the invocation before parsing stdin. An older concurrent redraw may finish later.
REDRAW_NS = time.monotonic_ns()


def _decode_snapshot(fd):
    raw = os.pread(fd, MARKER_BYTES + 1, 0)
    if len(raw) != MARKER_BYTES:
        return None
    try:
        s = json.loads(raw)
        if not isinstance(s, dict) or s["version"] != 2:
            return None
        if s["id"] is not None and (not isinstance(s["id"], str) or s["id"] and
                                     not UUID_TEXT.fullmatch(s["id"])):
            return None
        if s["state"] not in (*STATES, "unknown"):
            return None
        if any(type(s[key]) is not bool for key in ("seen_id", "confirm", "valid")):
            return None
        count = s.get("output_tokens")
        if count is not None and (type(count) is not int or not 0 <= count < 2**63):
            return None
        if any(type(s[key]) is not int or not 0 <= s[key] < 2**63
               for key in ("observed", "last_work", "tasks", "subagents", "queued")):
            return None
        return s
    except (ValueError, TypeError, KeyError):
        return None


def read_handoff_snapshot(fd):
    # A UI action must not wait for a writer or accept half of an update.
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        try:
            return _decode_snapshot(fd)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        return None


def update_handoff(data, observed=None):
    path = os.environ.get("AGY_WORKSPACE_HANDOFF_FILE", "")
    if (os.environ.get("AGY_DESKTOP") != "1" or not os.path.isabs(path)
            or not os.path.basename(path).startswith("agy-handoff-")):
        return
    observed = REDRAW_NS if observed is None else observed
    data = data if isinstance(data, dict) else {}
    value = data.get("conversation_id")
    if not isinstance(value, str) or value and not UUID_TEXT.fullmatch(value):
        value = None
    state = data.get("agent_state")
    state = state if isinstance(state, str) and state in STATES else "unknown"
    tasks = data.get("task_count", 0)
    queued = data.get("pending_input_count", 0)
    confirm = data.get("tool_confirmation_pending", False)
    agents = data.get("subagents", [])
    window = data.get("context_window")
    output_tokens = window.get("total_output_tokens") if isinstance(window, dict) else None
    if type(output_tokens) is not int or not 0 <= output_tokens < 2**63:
        output_tokens = None
    counts_ok = all(type(n) is int and 0 <= n < 2**31 for n in (tasks, queued))
    valid = (value is not None and state != "unknown" and counts_ok and
             type(confirm) is bool and isinstance(agents, list))
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_size not in (0, MARKER_BYTES)):
                return
            fcntl.flock(fd, fcntl.LOCK_EX)
            prior = _decode_snapshot(fd) or {}
            if prior.get("observed", 0) > observed:
                return
            work = state in ("working", "tool_use", "reviewing") or (counts_ok and queued > 0)
            snapshot = {
                "version": 2, "observed": observed, "last_work": observed if work else prior.get("last_work", 0),
                "id": value.lower() if value else value, "seen_id": bool(value or prior.get("seen_id")),
                "state": state, "valid": valid, "confirm": confirm is True,
                "tasks": tasks if counts_ok else 0, "queued": queued if counts_ok else 0,
                "output_tokens": output_tokens,
                # The native list may contain statuses outside the current vocabulary.
                # Treat every listed subagent as a reason to confirm a handoff.
                "subagents": len(agents) if isinstance(agents, list) else 0,
            }
            payload = json.dumps(snapshot, separators=(",", ":")).encode("ascii")
            if len(payload) <= MARKER_BYTES:
                os.pwrite(fd, payload.ljust(MARKER_BYTES, b" "), 0)
        finally:
            os.close(fd)
    except OSError:
        pass


def clean(value):
    if not isinstance(value, str):
        return ""
    value = CSI.sub("", value[:4096])
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())


def cell_width(char):
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("F", "W") else 1


def width(text):
    return sum(cell_width(char) for char in text)


def shorten(text, limit):
    if width(text) <= limit:
        return text
    result = []
    available = limit - 1
    for char in text:
        available -= cell_width(char)
        if available < 0:
            break
        result.append(char)
    return "".join(result).rstrip() + "…" if limit > 0 else ""


def paint(text, foreground, background=None):
    if not COLOR:
        return text
    if PALETTE not in ("light", "dark"):
        # Unmanaged terminals retain the contrast of their own ANSI palette.
        if background:
            return "\033[7m" + text + "\033[0m"
        code = {BLUE: 34, LILAC: 35, TEAL: 36, GREEN: 32, AMBER: 33, RED: 31}.get(foreground, 39)
        return f"\033[{code}m{text}\033[0m"
    def rgb(color):
        return ";".join(str(c) for c in bytes.fromhex(color))
    style = "38;2;" + rgb(foreground)
    if background:
        style += ";48;2;" + rgb(background) + ";1"
    return "\033[" + style + "m" + text + "\033[0m"


def context_label(window, budget):
    usage = window.get("used_percentage")
    if "current_usage" in window and window["current_usage"] is None:
        return ""
    if type(usage) not in (float, int) or not 0 <= usage <= 100:
        return ""
    color = RED if usage >= 90 else AMBER if usage >= 75 else TEAL
    label = "上下文 " if budget >= 48 else "ctx "
    meter = ""
    if budget >= 85:
        filled = int(usage * 6 / 100 + 0.5)
        meter = paint("━" * filled, color) + paint("─" * (6 - filled), TRACK) + " "
    return paint(label, MUTED) + meter + paint(f"{usage:.0f}%", color)


def quota_group(model):
    names = [clean(model.get(key)).casefold() for key in ("id", "display_name")]
    if any("orchestrator" in name for name in names):
        return None  # The planner and executor can use different quota groups.
    groups = set()
    for name in names:
        match = re.match(r"^(?:(?:models|google|anthropic|openai)/|model_)?(gemini|claude|gpt)(?=$|[\s._-]|\d)", name)
        if match:
            groups.add("gemini" if match[1] == "gemini" else "3p")
    return groups.pop() if len(groups) == 1 else None


def quota_value(bucket):
    if not isinstance(bucket, dict):
        return paint("—", MUTED)
    if bucket.get("disabled") is True:
        return paint("停用", MUTED)
    fraction = bucket.get("remaining_fraction")
    if type(fraction) in (int, float) and 0 <= fraction <= 1:
        color = RED if fraction <= .1 else AMBER if fraction <= .25 else TEAL
        percent = round(fraction * 100)
        # Preserve the distinction between a tiny balance and no quota left.
        value = "<1%" if percent == 0 and fraction > 0 else f"{percent}%"
        return paint(value, color)
    amount = bucket.get("remaining_amount")
    if isinstance(amount, str) and re.fullmatch(r"\d{1,20}", amount, re.ASCII):
        amount = int(amount)
    if type(amount) is int and 0 <= amount <= 10**20:
        return paint(str(amount), RED if amount == 0 else TEAL)
    if type(amount) is float and math.isfinite(amount) and amount >= 0:
        return paint(f"{amount:g}", RED if amount == 0 else TEAL)
    return paint("—", MUTED)


def quota_label(model, buckets, available):
    if os.environ.get("AGY_DESKTOP") == "1" or not isinstance(buckets, dict) or not buckets:
        return ""
    group = quota_group(model)
    if group is None:
        return ""
    hourly = buckets.get(f"{group}-5h")
    weekly = buckets.get(f"{group}-weekly")
    h, w = quota_value(hourly), quota_value(weekly)
    if hourly is None and weekly is None:
        return paint("额度 —", MUTED)
    if available >= 48:
        return paint("剩余 5h ", MUTED) + h + paint(" / 周 ", MUTED) + w
    return paint("余 5h ", MUTED) + h + paint(" 周 ", MUTED) + w


def render(data):
    cols = data.get("terminal_width", 80)
    budget = max(1, min(cols - 4, 180)) if type(cols) is int else 76
    state, accent = STATES.get(clean(data.get("agent_state")), ("会话", BLUE))
    if data.get("tool_confirmation_pending"):
        state, accent = "待确认", AMBER
    # Reserve the first segment for state even in a narrow split.
    badge = shorten(f" {state} ", budget) if budget >= 8 else shorten(state, budget)
    fields = {"state": paint(badge, BADGE_TEXT, accent)}
    remaining = budget - width(badge)
    separator = "  " if budget < 60 else "  ·  "

    def add(key, value):
        nonlocal remaining
        cost = width(CSI.sub("", value)) + len(separator)
        if value and cost <= remaining:
            fields[key] = value
            remaining -= cost

    model = data.get("model")
    model = model if isinstance(model, dict) else {}
    quota = quota_label(model, data.get("quota"), remaining - len(separator))
    if quota and 60 <= budget < 100:
        separator = " · "
    add("quota", quota)
    name = clean(model.get("display_name") or model.get("id"))
    if name:
        limit = min(32, max(8, budget // 3), remaining - len(separator))
        if limit >= 4:
            add("model", paint(shorten(name, limit), LILAC))
    mode = MODES.get(clean(data.get("cycle_mode")))
    if mode:
        add("mode", paint(mode, AMBER if mode == "自动" else MUTED))
    add("context", context_label(data.get("context_window") or {}, budget))

    workspace = data.get("workspace") or {}
    path = clean(workspace.get("current_dir") or workspace.get("project_dir") or data.get("cwd"))
    folder = os.path.basename(path.rstrip("/")) or ("/" if path else "")
    if path and os.path.normpath(path) == os.environ.get("HOME"):
        folder = "~"
    prefix = "…/" if folder and folder not in ("/", "~") else ""
    available = min(24, remaining - len(separator) - width(prefix))
    if folder and available >= min(4, width(folder)):
        add("folder", paint(prefix, MUTED) + paint(shorten(folder, available), BLUE))
    branch = clean((data.get("vcs") or {}).get("branch"))
    available = min(18, remaining - len(separator) - 4)
    if branch and available >= min(6, width(branch)):
        add("branch", paint("git ", MUTED) + paint(shorten(branch, available), GREEN))

    order = ("state", "mode", "model", "quota", "folder", "branch", "context")
    return paint(separator, TRACK).join(fields[key] for key in order if key in fields)


if __name__ == "__main__":
    data = None
    try:
        data = json.load(sys.stdin)
    except (ValueError, TypeError):
        pass
    if os.environ.get("AGY_DESKTOP") == "1" and isinstance(data, dict) and data.get("quota"):
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        from agy_live_quota import update_native_quota
        update_native_quota(data, REDRAW_NS / 1_000_000_000)
    update_handoff(data)
    try:
        update_conversation_id(data)
        print(render(data))
    except (AttributeError, ValueError, TypeError):
        print("Antigravity")
