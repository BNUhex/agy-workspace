"""Send native quota updates from a status line to its own desktop session."""

import json
import os
import re
import socket
import struct
import time


ADDRESS_ENV = "AGY_WORKSPACE_QUOTA_SOCKET"
_ADDRESS_PREFIX = f"agy.quota.{os.getuid()}."
_BUCKET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,88}-(?:5h|weekly)")
_MAX_PACKET = 32768
_CREDENTIALS = struct.Struct("3i")


def _select_buckets(raw):
    selected = {}
    if not isinstance(raw, dict):
        return selected
    for key, value in raw.items():
        if not isinstance(key, str) or not _BUCKET_ID.fullmatch(key) or not isinstance(value, dict):
            continue
        bucket = {}
        fraction = value.get("remaining_fraction")
        if type(fraction) in (int, float) and 0 <= fraction <= 1:
            bucket["remaining_fraction"] = fraction
        amount = value.get("remaining_amount")
        if type(amount) is int and 0 <= amount <= 2**63 - 1:
            bucket["remaining_amount"] = amount
        if value.get("disabled") is True:
            bucket["disabled"] = True
        if not bucket:
            continue
        reset = value.get("reset_time")
        if isinstance(reset, str) and 0 < len(reset) <= 64:
            bucket["reset_time"] = reset
        remaining = value.get("reset_in_seconds")
        if type(remaining) is int and 0 <= remaining <= 2**63 - 1:
            bucket["reset_in_seconds"] = remaining
        selected[key] = bucket
    return selected


def update_native_quota(data, observed=None):
    """Best-effort and nonblocking, including when the desktop tab has closed."""
    address = os.environ.get(ADDRESS_ENV, "")
    if not address.startswith(_ADDRESS_PREFIX) or not re.fullmatch("[0-9a-f]{64}", address[len(_ADDRESS_PREFIX):]):
        return False
    buckets = _select_buckets(data.get("quota")) if isinstance(data, dict) else {}
    if not buckets:
        return False
    now = time.monotonic()
    if observed is None:
        observed = now
    if type(observed) not in (int, float) or not 0 < observed <= now:
        return False
    packet = json.dumps([observed, buckets], separators=(",", ":")).encode()
    if len(packet) > _MAX_PACKET:
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK) as sender:
            sender.sendto(packet, "\0" + address)
    except OSError:
        return False
    return True


class NativeQuotaListener:
    """A private Linux abstract socket watched by the GTK main context."""

    def __init__(self, callback):
        from gi.repository import GLib

        self.address = _ADDRESS_PREFIX + os.urandom(32).hex()
        self._callback = callback
        self._glib = GLib
        self._source = 0
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK)
        try:
            self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            self._socket.bind("\0" + self.address)
            self._source = GLib.unix_fd_add_full(
                GLib.PRIORITY_DEFAULT, self._socket.fileno(), GLib.IOCondition.IN, self._receive,
            )
        except Exception:
            self._socket.close()
            raise

    def _receive(self, *_):
        # Bound work per main-loop dispatch while retaining packet order.
        for _ in range(16):
            if not self._source:
                return False
            try:
                packet, ancillary, flags, _peer = self._socket.recvmsg(
                    _MAX_PACKET, socket.CMSG_SPACE(_CREDENTIALS.size),
                )
            except BlockingIOError:
                break
            if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
                continue
            same_user = any(level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS
                            and len(data) == _CREDENTIALS.size and _CREDENTIALS.unpack(data)[1] == os.getuid()
                            for level, kind, data in ancillary)
            if not same_user:
                continue
            try:
                observed, raw = json.loads(packet)
            except (ValueError, TypeError, RecursionError):
                continue
            if type(observed) not in (int, float) or not 0 < observed <= time.monotonic():
                continue
            buckets = _select_buckets(raw)
            if buckets:
                self._callback(float(observed), buckets)
        return bool(self._source)

    def close(self):
        if self._source:
            self._glib.source_remove(self._source)
            self._source = 0
        self._socket.close()
