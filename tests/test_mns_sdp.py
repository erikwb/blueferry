"""Exercise the local BlueZ SDP query without an adapter or a running server."""
import socket
import struct

import pytest

from blueferry import mns_sdp

# Mirrors BlueZ's MNS_RECORD with channel 17 and a dynamic GOEP PSM.
_REQUIRED = bytes.fromhex(
    "09 0001 35 03 19 1133 "
    "09 0004 35 11 35 03 19 0100 35 05 19 0003 08 11 35 03 19 0008 "
    "09 0009 35 08 35 06 19 1134 09 0104"
)
_OPTIONAL = bytes.fromhex("09 0200 09 1001 09 0317 0a 0000027f")


def _seq(data):
    return b"\x36" + len(data).to_bytes(2, "big") + data


def _reply(data):
    return struct.pack(">BHHH", 7, 1, len(data) + 3, len(data)) + data + b"\0"


def _local(monkeypatch, reply):
    class Local:
        def __init__(self, family, kind):
            assert family == socket.AF_UNIX and kind == socket.SOCK_STREAM
            self.data = reply

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def settimeout(self, seconds):
            assert 0 < seconds <= 0.5

        def connect(self, address):
            assert address == "/var/run/sdp"
            if isinstance(reply, Exception):
                raise reply

        def sendall(self, request):
            assert request == bytes.fromhex(
                "06 0001 0019 35 03 19 1133 0800 35 0f 09 0001 09 0004 09 0009 09 0200 09 0317 00"
            )

        def recv(self, size):
            n = min(size, 3)
            fragment, self.data = self.data[:n], self.data[n:]
            return fragment

    monkeypatch.setattr(mns_sdp.socket, "socket", Local)


def test_read_local_mns_without_names_or_unrelated_attributes(monkeypatch):
    _local(monkeypatch, _reply(_seq(_seq(_REQUIRED + _OPTIONAL))))
    assert mns_sdp.inspect_mns() == {
        "state": "verified", "rfcomm_channel": 17, "map_version": 0x104,
        "l2cap_psm": 0x1001, "supported_features": 0x27f,
    }


def test_rfcomm_only_record_does_not_imply_optional_features(monkeypatch):
    _local(monkeypatch, _reply(_seq(_seq(_REQUIRED))))
    assert mns_sdp.inspect_mns() == {
        "state": "verified", "rfcomm_channel": 17, "map_version": 0x104,
    }


@pytest.mark.parametrize(("old", "new"), [
    ("191133", "191132"), ("190008", "190003"), ("0811", "0800"), ("0811", "081f"),
    ("191134", "191133"), ("090104", "090000"), ("091001", "091100"),
    ("0a0000027f", "09027f"), ("3511", "35ff"),
])
def test_reject_malformed_or_wrong_service(monkeypatch, old, new):
    data = (_REQUIRED + _OPTIONAL).replace(bytes.fromhex(old), bytes.fromhex(new))
    _local(monkeypatch, _reply(_seq(_seq(data))))
    assert mns_sdp.inspect_mns() == {"state": "invalid"}


@pytest.mark.parametrize(("reply", "state"), [
    (FileNotFoundError(), "unavailable"), (TimeoutError(), "timeout"),
    (PermissionError(), "access_denied"), (_reply(_seq(b"")), "missing"),
    (_reply(_seq(_seq(_REQUIRED) * 2)), "ambiguous"),
    (_reply(_seq(_seq(_REQUIRED)))[:-1], "unavailable"),
    (_reply(_seq(_seq(_REQUIRED)))[:-1] + b"\x01", "unavailable"),
    (bytes.fromhex("07 0001 ffff"), "unavailable"),
    (bytes.fromhex("07 0002 0003"), "unavailable"),
    (_reply(b"\x36\xff"), "invalid"),
])
def test_no_false_verification(monkeypatch, reply, state):
    _local(monkeypatch, reply)
    assert mns_sdp.inspect_mns()["state"] == state
