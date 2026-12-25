"""List a folder with sizes and mtimes in one pass (macOS getattrlistbulk).

A stat per file costs a network round trip each on the SMB mount and stalls on large folders;
this returns the same values straight from the directory listing.
"""
import ctypes
import os
import struct
from typing import NamedTuple

FILE, FOLDER = 1, 2  # vnode types VREG, VDIR


class Entry(NamedTuple):
    name: str
    type: int
    mtime: int
    size: int | None


class _AttrList(ctypes.Structure):
    _fields_ = [("bitmapcount", ctypes.c_ushort), ("reserved", ctypes.c_ushort)] + [
        (n, ctypes.c_uint32) for n in ("common", "vol", "dir", "file", "fork")]


_NAME, _OBJTYPE, _MODTIME, _RETURNED = 0x1, 0x8, 0x400, 0x80000000
_DATALENGTH = 0x200
_WANT = _AttrList(5, 0, _RETURNED | _NAME | _OBJTYPE | _MODTIME, 0, 0, _DATALENGTH, 0)
_libc = ctypes.CDLL(None, use_errno=True)


def list_folder(path) -> list[Entry]:
    out: list[Entry] = []
    buf = ctypes.create_string_buffer(1 << 18)
    base = ctypes.addressof(buf)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        while True:
            n = _libc.getattrlistbulk(fd, ctypes.byref(_WANT), buf, len(buf), ctypes.c_uint64(0))
            if n < 0:
                raise OSError(ctypes.get_errno(), "getattrlistbulk failed", str(path))
            if n == 0:
                return out
            entry = 0
            for _ in range(n):
                length, common, _, _, file_attrs, _ = struct.unpack_from("<6I", buf, entry)
                if common & (_NAME | _OBJTYPE | _MODTIME) != _NAME | _OBJTYPE | _MODTIME:
                    raise OSError(0, "incomplete attributes in listing", str(path))
                p = entry + 24
                name_off, _, kind, sec, _ = struct.unpack_from("<iIIqq", buf, p)
                name = ctypes.string_at(base + p + name_off).decode()
                size = struct.unpack_from("<q", buf, p + 28)[0] if file_attrs & _DATALENGTH else None
                out.append(Entry(name, kind, sec, size))
                entry += length
    finally:
        os.close(fd)
