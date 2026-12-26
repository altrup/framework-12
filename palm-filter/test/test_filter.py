#!/usr/bin/env python3
"""Checks the filter logic on made-up touch reports. Needs no root and no touchscreen."""
import ctypes
import struct
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
SOURCE = HERE.parent / "0010-framework-12-palm.bpf.c"
TIP, CONFIDENT = 0x40, 0x80


class Context(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_uint8))]


def load(limit: bytes = b"") -> ctypes.CDLL:
    out = tempfile.NamedTemporaryFile(suffix=".so")
    subprocess.run(["cc", "-shared", "-fPIC", "-w", f"-I{HERE}/shim", "-o", out.name, SOURCE], check=True)
    lib = ctypes.CDLL(out.name)
    (ctypes.c_char * 8).in_dll(lib, "UDEV_PROP_PALM_SIZE_LIMIT").value = limit
    return lib


def send(lib: ctypes.CDLL, fingers: list[tuple[int, int, int, int]], count: int | None = None,
         report_id: int = 4) -> list[bool]:
    """Takes (id, tip, width, height) per finger; returns the "not a palm" flag of each."""
    body = b"".join(struct.pack("<BHHBHH", number | (TIP if tip else 0) | CONFIDENT, 5, 5, 0, width, height)
                    for number, tip, width, height in fingers)
    count = len(fingers) if count is None else count
    raw = bytes([report_id]) + body.ljust(50, b"\0") + struct.pack("<HBBH", 0, 0, count, 0)
    data = (ctypes.c_uint8 * len(raw))(*raw)
    lib.palm_event(ctypes.byref(Context(len(raw), data)))
    changed = [i for i in range(len(raw)) if data[i] != raw[i]]
    assert all(i % 10 == 1 and i < 51 and data[i] == raw[i] & ~CONFIDENT for i in changed), changed
    return [bool(data[1 + 10 * i] & CONFIDENT) for i in range(len(fingers))]


lib = load(b"2500")
assert send(lib, [(0, 1, 900, 800), (1, 1, 2500, 100)]) == [True, True], "normal touches pass"
assert send(lib, [(0, 1, 900, 800), (1, 1, 100, 2501)]) == [True, False], "either side can be too large"
assert send(lib, [(0, 1, 900, 800), (1, 1, 300, 300)]) == [True, False], "a palm stays a palm when it shrinks"
assert send(lib, [(0, 1, 900, 800), (1, 0, 0, 0)]) == [True, False], "also in the report that lifts it"
assert send(lib, [(1, 1, 900, 800)]) == [True], "the next touch starts clean"

assert send(lib, [(0, 1, 9000, 9000)]) == [False]
assert send(lib, [(3, 1, 900, 900)]) == [True]
assert send(lib, [(0, 1, 900, 900)]) == [False], "empty finger slots do not clear finger 0"
send(lib, [(0, 0, 0, 0)])

many = [(i, 1, 900, 900) for i in range(4)]
assert send(lib, many + [(4, 1, 9000, 900)], count=7) == [True] * 4 + [False]
assert send(lib, [(5, 1, 9000, 900), (6, 1, 900, 900)], count=0) == [False, True], "fingers 6 to 10"

assert send(lib, [(0, 1, 9000, 9000)], report_id=13) == [True], "pen reports are not touched"
assert send(load(), [(0, 1, 2600, 0), (1, 1, 2400, 0)]) == [False, True], "no limit set: use 2500"
assert send(load(b"4000"), [(0, 1, 2600, 0), (1, 1, 4100, 0)]) == [True, False]
assert send(load(b"25"), [(0, 1, 1190, 0)]) == [True], "a typo cannot block fingertips"
print("filter test passed")
