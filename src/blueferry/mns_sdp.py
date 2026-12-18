"""Read the host's MNS record from BlueZ's optional local SDP socket.

Only ServiceSearchAttribute for MNS, without any device address, radio
connection or registration. The local database is host-wide. Check the
selected adapter's UUIDs separately and never infer iPhone visibility.
"""

from __future__ import annotations

import socket
import struct
import time

# SDP ServiceSearchAttributeRequest, transaction 1. Ask only for ServiceClassIDList,
# ProtocolDescriptorList, BluetoothProfileDescriptorList, GoepL2capPsm and
# MapSupportedFeatures. No service names, device identifiers or vendor data.
_QUERY = bytes.fromhex("35 03 19 1133 0800 35 0f 09 0001 09 0004 09 0009 09 0200 09 0317 00")
_HEADER = struct.Struct(">BHH")
_REQUEST = _HEADER.pack(0x06, 1, len(_QUERY)) + _QUERY
_MAX_REPLY = 2048


def _read(sock: socket.socket, size: int, deadline: float) -> bytes:
    data = bytearray()
    while len(data) < size:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        sock.settimeout(remaining)
        part = sock.recv(size - len(data))
        if not part:
            raise OSError("incomplete local SDP reply")
        data.extend(part)
    return bytes(data)


def _query() -> bytes:
    deadline = time.monotonic() + 0.5
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        sock.connect("/var/run/sdp")
        sock.sendall(_REQUEST)
        pdu, transaction, size = _HEADER.unpack(_read(sock, _HEADER.size, deadline))
        if pdu != 0x07 or transaction != 1 or not 3 <= size <= _MAX_REPLY:
            raise OSError("unexpected local SDP reply")
        data = _read(sock, size, deadline)
        # A single MNS record is small. Never verify a truncated/continued list.
        if int.from_bytes(data[:2], "big") != size - 3 or data[-1] != 0:
            raise OSError("incomplete local SDP attribute list")
        return data[2:-1]


def _elements(data: bytes) -> list[tuple[int, bytes]]:
    """Split one sequence level. Bound every element by its containing length."""
    result = []
    pos = 0
    while pos < len(data):
        tag = data[pos]
        pos += 1
        index = tag & 7
        if index < 5:
            length = 1 << index
        else:
            width = 1 << (index - 5)
            if pos + width > len(data):
                raise ValueError
            length = int.from_bytes(data[pos:pos + width], "big")
            pos += width
        if pos + length > len(data):
            raise ValueError
        result.append((tag, data[pos:pos + length]))
        pos += length
    return result


def _sequence(element: tuple[int, bytes]) -> list[tuple[int, bytes]]:
    tag, data = element
    if tag not in (0x35, 0x36, 0x37):
        raise ValueError
    return _elements(data)


def _number(element: tuple[int, bytes], tag: int) -> int:
    if element[0] != tag:
        raise ValueError
    return int.from_bytes(element[1], "big")


def _uuid(element: tuple[int, bytes]) -> int:
    tag, raw = element
    if tag == 0x1C and raw[4:] == bytes.fromhex("00001000800000805f9b34fb"):
        return int.from_bytes(raw[:4], "big")
    if tag not in (0x19, 0x1A):
        raise ValueError
    return int.from_bytes(raw, "big")


def _record(record: tuple[int, bytes]) -> dict[str, int]:
    fields = _sequence(record)
    attrs = {}
    for key, value in zip(fields[::2], fields[1::2], strict=True):
        attr = _number(key, 0x09)
        if attr in attrs:
            raise ValueError
        attrs[attr] = value
    if 0x1133 not in map(_uuid, _sequence(attrs[1])):
        raise ValueError
    l2cap, rfcomm, obex = map(_sequence, _sequence(attrs[4]))
    if len(l2cap) != 1 or len(rfcomm) != 2 or len(obex) != 1:
        raise ValueError
    if (_uuid(l2cap[0]), _uuid(rfcomm[0]), _uuid(obex[0])) != (0x100, 3, 8):
        raise ValueError
    channel = _number(rfcomm[1], 0x08)
    if not 1 <= channel <= 30:
        raise ValueError
    profiles = [_sequence(item) for item in _sequence(attrs[9])]
    versions = [_number(p[1], 0x09) for p in profiles if _uuid(p[0]) == 0x1134]
    if len(versions) != 1 or versions[0] < 0x0100:
        raise ValueError
    result = {"rfcomm_channel": channel, "map_version": versions[0]}
    if 0x0200 in attrs:
        psm = _number(attrs[0x0200], 0x09)
        if psm < 0x1001 or psm & 0x0101 != 1:
            raise ValueError
        result["l2cap_psm"] = psm
    if 0x0317 in attrs:
        result["supported_features"] = _number(attrs[0x0317], 0x0A)
    return result


def inspect_mns() -> dict[str, str | int]:
    """Return only structured local evidence. No socket is normal on modern BlueZ."""
    try:
        outer, = _elements(_query())
        records = _sequence(outer)
        if not records:
            return {"state": "missing"}
        if len(records) != 1:
            return {"state": "ambiguous", "records": len(records)}
        return {"state": "verified", **_record(records[0])}
    except PermissionError:
        return {"state": "access_denied"}
    except TimeoutError:
        return {"state": "timeout"}
    except OSError:
        return {"state": "unavailable"}
    except (ValueError, IndexError, KeyError):
        return {"state": "invalid"}
