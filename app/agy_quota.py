"""Account-scoped model limits from the installed CLI's read-only usage command."""

from dataclasses import dataclass
from datetime import datetime
import json
import math
import os
import signal
import sqlite3
import subprocess
import threading
import time

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango
from agy_accounts import desktop_command


@dataclass(frozen=True)
class Bucket:
    text: str
    fraction: float | None = None
    reset: str = ""


def read_bucket(raw):
    if raw.get("disabled") is True:
        return Bucket("未启用")
    reset = ""
    try:
        stamp = datetime.fromisoformat(raw.get("reset_time", "")).astimezone()
        if stamp.year > 1970:
            reset = stamp.strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    number = raw.get("remaining_fraction")
    if type(number) in (float, int) and 0 <= number <= 1:
        percent = number * 100
        text = f"{percent:.1f}".rstrip("0").rstrip(".") + "%"
        if 0 < percent < 0.1:
            text = "<0.1%"
        elif 99.9 < percent < 100:
            text = ">99.9%"
        return Bucket(text, number, reset)
    amount = raw.get("remaining_amount")
    if type(amount) in (float, int) and math.isfinite(amount) and amount >= 0:
        return Bucket(f"{amount:,}", reset=reset)
    return Bucket("未提供", reset=reset)


def parse_usage(output):
    # A user's interactive zsh startup can print a banner before the CLI's JSON.
    decoder = json.JSONDecoder()
    for offset in (0, *(i + 1 for i, c in enumerate(output) if c == "\n")):
        if not output.startswith("{", offset):
            continue
        try:
            result, _end = decoder.raw_decode(output, offset)
        except ValueError:
            continue
        command = result.get("command")
        if result.get("status") == "SUCCESS" and isinstance(command, dict) and command.get("name") == "usage":
            break
    else:
        raise ValueError("无法读取额度")
    data = command.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
        raise ValueError("未提供额度")
    groups = []
    for group in data["groups"]:
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            continue
        buckets = {b["window"]: read_bucket(b) for b in group["buckets"]
                   if isinstance(b, dict) and b.get("window") in ("5h", "weekly")}
        if buckets:
            name = group.get("name")
            name = name.strip() if isinstance(name, str) else ""
            name = {"Gemini Models": "Gemini", "Claude and GPT models": "Claude / GPT"}.get(name, name)
            groups.append((name or "模型组", buckets))
    if not groups:
        raise ValueError("账号未提供这两项额度")
    return groups


def fetch_usage(store, account, cwd):
    command, environment = desktop_command(store, account, ("usage", "--json"))
    env = {**os.environ, **environment, "NO_COLOR": "1", "TERM": "dumb"}
    with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          errors="replace", start_new_session=True) as proc:
        try:
            out, err = proc.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            raise ValueError("查询超时") from None
        if proc.returncode:
            error = err.lower()
            if "gemini api key" in error:
                raise ValueError("API 密钥模式不提供订阅额度")
            if "please sign in" in error:
                raise ValueError("登录后可查看额度")
            raise ValueError("额度刷新失败")
    return parse_usage(out)


def merge_groups(groups, updates):
    merged = {name: dict(values) for name, values in (groups or [])}
    for name, values in updates.items():
        merged.setdefault(name, {}).update(values)
    return list(merged.items())


def caption(text, style):
    widget = Gtk.Label(label=text, xalign=0)
    widget.set_ellipsize(Pango.EllipsizeMode.END)
    widget.add_css_class(style)
    return widget


def meter(bucket):
    box = Gtk.Box(spacing=7, hexpand=True)
    box.set_tooltip_text(f"重置时间  {bucket.reset}" if bucket.reset else None)
    if bucket.fraction is not None:
        bar = Gtk.ProgressBar(fraction=bucket.fraction, hexpand=True, valign=Gtk.Align.CENTER)
        bar.add_css_class("quota-meter")
        if bucket.fraction <= 0.1:
            bar.add_css_class("low")
        box.append(bar)
    count = caption(bucket.text, "quota-value")
    box.append(count)
    return box


class QuotaPanel(Gtk.Box):
    def __init__(self, store):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.store = store
        self.session = None
        self.account_id = None
        self.samples = {}
        self.inflight = set()
        self.last_attempt = {}
        self.last_good = {}
        self.during_request = {}
        self.native_sample = None
        self.last_turn = None
        self.turn_pending = False
        self.timer = 0
        self.add_css_class("quota-panel")
        header = Gtk.Box(spacing=7)
        title = caption("剩余额度", "quota-title")
        title.set_hexpand(True)
        header.append(title)
        self.status = caption("", "quota-updated")
        header.append(self.status)
        self.refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        self.refresh.add_css_class("flat")
        self.refresh.add_css_class("quota-refresh")
        self.refresh.set_tooltip_text("立即刷新当前账号的额度")
        self.refresh.update_property([Gtk.AccessibleProperty.LABEL], ["刷新额度"])
        self.refresh.connect("clicked", lambda *_: self.request())
        header.append(self.refresh)
        self.append(header)
        self.grid = None
        self.connect("map", self.mapped)
        self.connect("unmap", self.unmapped)

    def set_session(self, session):
        if session is self.session:
            return
        self.session = session
        self.native_sample = None
        self.last_turn = session.term.quota_turn
        self.turn_pending = False
        if session.account.id != self.account_id:
            self.account_id = session.account.id
            self.draw_sample()
            if self.get_mapped():
                self.request()
        native = getattr(session.term, "last_quota", None)
        if native:
            self.native_changed(session.term, *native)

    def native_changed(self, term, observed, buckets):
        if self.session is None or term is not self.session.term:
            return
        updates = {}
        for family, name in (("gemini", "Gemini"), ("3p", "Claude / GPT")):
            for window in ("5h", "weekly"):
                bucket = buckets.get(f"{family}-{window}")
                if isinstance(bucket, dict):
                    updates.setdefault(name, {})[window] = read_bucket(bucket)
        if not updates or self.native_sample == updates:
            return
        self.native_sample = updates
        account = self.account_id
        if observed < self.last_good.get(account, 0):
            return
        self.last_good[account] = observed
        if account in self.inflight and observed > self.last_attempt[account]:
            changed = self.during_request[account]
            for name, values in updates.items():
                changed.setdefault(name, {}).update(values)
        previous = self.samples.get(account, (None, None, ""))[0]
        self.samples[account] = (merge_groups(previous, updates), datetime.now().astimezone(), "")
        self.draw_sample()

    def mapped(self, *_):
        if not self.timer:
            self.timer = GLib.timeout_add_seconds(2, self.tick)
            self.tick()

    def unmapped(self, *_):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0

    def tick(self):
        if self.session is None:
            return True
        progress = self.session.term.quota_turn
        if progress is not None:
            if self.last_turn is not None and self.last_turn != progress:
                self.turn_pending = True
            self.last_turn = progress
        elapsed = time.monotonic() - self.last_attempt.get(self.account_id, float("-inf"))
        if elapsed >= 60 or self.turn_pending and elapsed >= 5:
            self.request()
        return True

    def request(self):
        account = self.account_id
        if account is None or account in self.inflight:
            return
        cwd = self.session.path
        self.turn_pending = False
        self.inflight.add(account)
        self.during_request[account] = {}
        self.last_attempt[account] = time.monotonic()
        self.set_status()

        def load():
            try:
                groups, error = fetch_usage(self.store, account, cwd), ""
            except ValueError as exc:
                groups, error = None, str(exc)
            except (OSError, sqlite3.Error, subprocess.SubprocessError):
                groups, error = None, "额度刷新失败"
            GLib.idle_add(self.received, account, groups, error)
        threading.Thread(target=load, daemon=True).start()

    def received(self, account, groups, error):
        self.inflight.discard(account)
        changes = self.during_request.pop(account, {})
        previous, stamp, _ = self.samples.get(account, (None, None, ""))
        if groups is not None:
            previous, stamp = merge_groups(groups, changes), datetime.now().astimezone()
            self.last_good[account] = max(self.last_good.get(account, 0), self.last_attempt[account])
        elif error in ("登录后可查看额度", "API 密钥模式不提供订阅额度", "账号未提供这两项额度", "未提供额度"):
            previous, stamp = None, None
        self.samples[account] = (previous, stamp, error)
        if account == self.account_id:
            self.draw_sample()
        return False

    def set_status(self):
        _, stamp, error = self.samples.get(self.account_id, (None, None, ""))
        loading = self.account_id in self.inflight
        status = "刷新中…" if loading else error
        if stamp:
            status = " · ".join(filter(None, [status, stamp.strftime("%H:%M:%S 更新")]))
        self.status.set_label(status or "等待读取")
        self.refresh.set_sensitive(not loading)
        self.status.set_tooltip_text("随当前会话更新。空闲时每分钟查询一次，也可立即刷新。")

    def draw_sample(self):
        self.set_status()
        if self.grid:
            self.remove(self.grid)
            self.grid = None
        groups = self.samples.get(self.account_id, (None, None, ""))[0]
        if not groups:
            return
        grid = Gtk.Grid(column_spacing=14, row_spacing=4)
        for col, text in enumerate(("模型组", "5 小时", "每周")):
            grid.attach(caption(text, "quota-column"), col, 0, 1, 1)
        for row, (name, buckets) in enumerate(groups, 1):
            group = caption(name, "quota-group")
            group.set_max_width_chars(20)
            group.set_tooltip_text(name)
            grid.attach(group, 0, row, 1, 1)
            for col, key in enumerate(("5h", "weekly"), 1):
                grid.attach(meter(buckets.get(key, Bucket("未提供"))), col, row, 1, 1)
        self.grid = grid
        self.append(grid)
