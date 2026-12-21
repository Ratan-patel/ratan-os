#!/usr/bin/env python3
"""Pure-Python ECMA-119 (ISO 9660) + Joliet (UCS-2 Level 3) data ISO builder & verifier.

Builds genuine mountable .iso images (compatible with Linux mount -o loop, Windows,
macOS, VirtualBox, VMware, and QEMU CD-ROM drives) without external tools like xorriso.
Note: Data/toolkit ISO 9660 image (non-El-Torito bootable).
"""

from __future__ import annotations

import argparse
import hashlib
import math
import os
import pathlib
import re
import struct
import sys
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

SECTOR = 2048


def _both16(val: int) -> bytes:
    return struct.pack("<H", val) + struct.pack(">H", val)


def _both32(val: int) -> bytes:
    return struct.pack("<I", val) + struct.pack(">I", val)


def _pad_ascii(text: str, length: int) -> bytes:
    raw = text.encode("ascii", errors="replace")[:length]
    return raw + b" " * (length - len(raw))


def _pad_ucs2(text: str, length: int) -> bytes:
    raw = text.encode("utf-16-be", errors="replace")
    if len(raw) > length:
        raw = raw[: length - (length % 2)]
    pad_units = (length - len(raw)) // 2
    out = raw + (b"\x00\x20" * pad_units)
    if len(out) < length:
        out += b"\x00"
    return out[:length]


def _pvd_date(dt: datetime) -> bytes:
    s = dt.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S00")
    return s.encode("ascii") + b"\x00"


def _dir_date(dt: datetime) -> bytes:
    u = dt.astimezone(timezone.utc)
    return struct.pack("BBBBBBb", u.year - 1900, u.month, u.day, u.hour, u.minute, u.second, 0)


def _ceil_sectors(nbytes: int) -> int:
    return max(1, (nbytes + SECTOR - 1) // SECTOR) if nbytes > 0 else 1


def _iso_name_file(name: str, used: set) -> str:
    """Create a unique ECMA-119 Level 1-safe uppercase filename (<= 8.3 or <= 30 chars)."""
    if "." in name and not name.startswith("."):
        base, ext = name.rsplit(".", 1)
    else:
        base, ext = name, ""
    base = re.sub(r"[^A-Z0-9_]", "_", base.upper()) or "FILE"
    ext = re.sub(r"[^A-Z0-9_]", "_", ext.upper())[:8]
    max_base = 28 - (len(ext) + 1 if ext else 0)
    cand_base = base[:max(1, max_base)]
    cand = f"{cand_base}.{ext}" if ext else cand_base
    i = 1
    while cand in used:
        suffix = f"_{i}"
        cand_base = base[:max(1, max_base - len(suffix))] + suffix
        cand = f"{cand_base}.{ext}" if ext else cand_base
        i += 1
    used.add(cand)
    return cand + ";1"


def _iso_name_dir(name: str, used: set) -> str:
    clean = re.sub(r"[^A-Z0-9_]", "_", name.upper()) or "DIR"
    cand = clean[:30]
    i = 1
    while cand in used:
        suffix = f"_{i}"
        cand = clean[:30 - len(suffix)] + suffix
        i += 1
    used.add(cand)
    return cand


def _joliet_name(name: str, is_dir: bool, used: set) -> bytes:
    """UTF-16BE filename (max 64 code units = 128 bytes incl. ';1' for files)."""
    max_chars = 64 if is_dir else 62
    base = name[:max_chars]
    if base in used:
        i = 1
        while True:
            sfx = f"_{i}"
            cand = name[:max(1, max_chars - len(sfx))] + sfx
            if cand not in used:
                base = cand
                break
            i += 1
    used.add(base)
    full = base if is_dir else (base + ";1")
    return full.encode("utf-16-be", errors="replace")


def _dir_record(
    lba: int,
    length: int,
    dt: datetime,
    is_dir: bool,
    ident: bytes,
) -> bytes:
    flags = 0x02 if is_dir else 0x00
    pad = b"\x00" if len(ident) % 2 == 0 else b""
    rec_len = 33 + len(ident) + len(pad)
    if rec_len % 2 != 0:
        pad += b"\x00"
        rec_len += 1
    header = (
        struct.pack("BB", rec_len, 0)
        + _both32(lba)
        + _both32(length)
        + _dir_date(dt)
        + struct.pack("BBB", flags, 0, 0)
        + _both16(1)
        + struct.pack("B", len(ident))
    )
    return header + ident + pad


def _pack_dir_records(records: List[bytes]) -> bytes:
    buf = bytearray()
    cur = 0
    for rec in records:
        if cur + len(rec) > SECTOR:
            buf.extend(b"\x00" * (SECTOR - cur))
            cur = 0
        buf.extend(rec)
        cur += len(rec)
    if cur == 0 and not buf:
        buf.extend(b"\x00" * SECTOR)
    elif cur != 0:
        buf.extend(b"\x00" * (SECTOR - cur))
    return bytes(buf)


def _path_table(dirs: List["_DirNode"], big_endian: bool, use_joliet: bool) -> bytes:
    out = bytearray()
    fmt_u32 = ">I" if big_endian else "<I"
    fmt_u16 = ">H" if big_endian else "<H"
    for d in dirs:
        if d.parent is None:
            ident = b"\x00"
            parent_num = 1
        else:
            ident = d.joliet_ident if use_joliet else d.iso_ident.encode("ascii")
            parent_num = d.parent.num
        out.extend(struct.pack("BB", len(ident), 0))
        out.extend(struct.pack(fmt_u32, d.joliet_lba if use_joliet else d.iso_lba))
        out.extend(struct.pack(fmt_u16, parent_num))
        out.extend(ident)
        if len(ident) % 2 == 1:
            out.append(0)
    return bytes(out)


class _FileNode:
    def __init__(self, src: pathlib.Path, rel_posix: str, iso_ident: str, joliet_ident: bytes, size: int, mtime: datetime):
        self.src = src
        self.rel_posix = rel_posix
        self.iso_ident = iso_ident
        self.joliet_ident = joliet_ident
        self.size = size
        self.mtime = mtime
        self.lba = 0


class _DirNode:
    def __init__(self, name: str, parent: Optional["_DirNode"], iso_ident: str, joliet_ident: bytes, mtime: datetime):
        self.name = name
        self.parent = parent
        self.iso_ident = iso_ident
        self.joliet_ident = joliet_ident
        self.mtime = mtime
        self.dirs: List[_DirNode] = []
        self.files: List[_FileNode] = []
        self.num = 0
        self.iso_lba = 0
        self.iso_size = 0
        self.joliet_lba = 0
        self.joliet_size = 0


def build_iso(src_dir: pathlib.Path, out_iso: pathlib.Path, volume_id: str, publisher: str = "RATAN KUMAR PATEL") -> Dict[str, object]:
    now = datetime.now(timezone.utc)
    root = _DirNode("", None, "", b"\x00", now)

    def scan(fs_path: pathlib.Path, node: _DirNode, rel_prefix: str) -> None:
        used_iso: set = set()
        used_jol: set = set()
        entries = sorted(fs_path.iterdir(), key=lambda p: p.name.lower())
        for p in entries:
            st = p.stat()
            mt = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
            rel = f"{rel_prefix}/{p.name}" if rel_prefix else p.name
            if p.is_dir():
                dnode = _DirNode(p.name, node, _iso_name_dir(p.name, used_iso), _joliet_name(p.name, True, used_jol), mt)
                node.dirs.append(dnode)
                scan(p, dnode, rel)
            elif p.is_file():
                fnode = _FileNode(p, rel, _iso_name_file(p.name, used_iso), _joliet_name(p.name, False, used_jol), st.st_size, mt)
                node.files.append(fnode)

    scan(src_dir, root, "")

    # BFS order for ECMA-119 path table numbering (parent always precedes children)
    all_dirs: List[_DirNode] = []
    queue = [root]
    while queue:
        cur = queue.pop(0)
        cur.num = len(all_dirs) + 1
        all_dirs.append(cur)
        for sub in sorted(cur.dirs, key=lambda d: d.iso_ident):
            queue.append(sub)

    all_files: List[_FileNode] = []
    for d in all_dirs:
        all_files.extend(d.files)

    # First pass to compute exact sizes of path tables and directories
    # Sectors 0..15: system area, 16: PVD, 17: SVD (Joliet), 18: Terminator
    cursor = 19
    iso_pt_l_lba = cursor
    dummy_iso_pt = _path_table(all_dirs, False, False)
    iso_pt_bytes = len(dummy_iso_pt)
    iso_pt_sectors = _ceil_sectors(iso_pt_bytes)
    cursor += iso_pt_sectors
    iso_pt_m_lba = cursor
    cursor += iso_pt_sectors

    jol_pt_l_lba = cursor
    dummy_jol_pt = _path_table(all_dirs, False, True)
    jol_pt_bytes = len(dummy_jol_pt)
    jol_pt_sectors = _ceil_sectors(jol_pt_bytes)
    cursor += jol_pt_sectors
    jol_pt_m_lba = cursor
    cursor += jol_pt_sectors

    def estimate_dir_bytes(d: _DirNode, use_joliet: bool) -> int:
        recs = [
            _dir_record(0, 0, d.mtime, True, b"\x00"),
            _dir_record(0, 0, (d.parent or d).mtime, True, b"\x01"),
        ]
        items: List[Tuple[bytes, bool, datetime, int]] = []
        for sub in d.dirs:
            ident = sub.joliet_ident if use_joliet else sub.iso_ident.encode("ascii")
            items.append((ident, True, sub.mtime, 0))
        for fn in d.files:
            ident = fn.joliet_ident if use_joliet else fn.iso_ident.encode("ascii")
            items.append((ident, False, fn.mtime, fn.size))
        items.sort(key=lambda x: x[0])
        for ident, is_d, mt, sz in items:
            recs.append(_dir_record(0, sz, mt, is_d, ident))
        return len(_pack_dir_records(recs))

    for d in all_dirs:
        d.iso_lba = cursor
        d.iso_size = estimate_dir_bytes(d, False)
        cursor += d.iso_size // SECTOR
    for d in all_dirs:
        d.joliet_lba = cursor
        d.joliet_size = estimate_dir_bytes(d, True)
        cursor += d.joliet_size // SECTOR

    for fn in all_files:
        fn.lba = cursor
        if fn.size > 0:
            cursor += (fn.size + SECTOR - 1) // SECTOR

    total_sectors = cursor

    def build_dir_bytes(d: _DirNode, use_joliet: bool) -> bytes:
        self_lba = d.joliet_lba if use_joliet else d.iso_lba
        self_sz = d.joliet_size if use_joliet else d.iso_size
        par = d.parent or d
        par_lba = par.joliet_lba if use_joliet else par.iso_lba
        par_sz = par.joliet_size if use_joliet else par.iso_size
        recs = [
            _dir_record(self_lba, self_sz, d.mtime, True, b"\x00"),
            _dir_record(par_lba, par_sz, par.mtime, True, b"\x01"),
        ]
        entries: List[Tuple[bytes, int, int, datetime, bool]] = []
        for sub in d.dirs:
            ident = sub.joliet_ident if use_joliet else sub.iso_ident.encode("ascii")
            entries.append((ident, sub.joliet_lba if use_joliet else sub.iso_lba, sub.joliet_size if use_joliet else sub.iso_size, sub.mtime, True))
        for fn in d.files:
            ident = fn.joliet_ident if use_joliet else fn.iso_ident.encode("ascii")
            entries.append((ident, fn.lba, fn.size, fn.mtime, False))
        entries.sort(key=lambda x: x[0])
        for ident, lba, sz, mt, is_d in entries:
            recs.append(_dir_record(lba, sz, mt, is_d, ident))
        packed = _pack_dir_records(recs)
        assert len(packed) == self_sz, f"Dir size mismatch for {d.name}"
        return packed

    def build_vd(vtype: int, use_joliet: bool) -> bytes:
        vd = bytearray(SECTOR)
        vd[0] = vtype
        vd[1:6] = b"CD001"
        vd[6] = 1
        sys_id = "LINUX"
        vol_clean = re.sub(r"[^A-Z0-9_]", "_", volume_id.upper())[:32]
        if use_joliet:
            vd[8:40] = _pad_ucs2(sys_id, 32)
            vd[40:72] = _pad_ucs2(volume_id[:16], 32)
            vd[88:91] = b"%/E"  # Joliet UCS-2 Level 3 escape sequence
        else:
            vd[8:40] = _pad_ascii(sys_id, 32)
            vd[40:72] = _pad_ascii(vol_clean, 32)
        vd[80:88] = _both32(total_sectors)
        vd[120:124] = _both16(1)  # volume set size
        vd[124:128] = _both16(1)  # volume sequence number
        vd[128:132] = _both16(SECTOR)
        pt_sz = jol_pt_bytes if use_joliet else iso_pt_bytes
        pt_l = jol_pt_l_lba if use_joliet else iso_pt_l_lba
        pt_m = jol_pt_m_lba if use_joliet else iso_pt_m_lba
        vd[132:140] = _both32(pt_sz)
        vd[140:144] = struct.pack("<I", pt_l)
        vd[148:152] = struct.pack(">I", pt_m)
        root_lba = root.joliet_lba if use_joliet else root.iso_lba
        root_sz = root.joliet_size if use_joliet else root.iso_size
        root_rec = _dir_record(root_lba, root_sz, root.mtime, True, b"\x00")
        assert len(root_rec) == 34
        vd[156:190] = root_rec
        enc = _pad_ucs2 if use_joliet else _pad_ascii
        vd[190:318] = enc(vol_clean, 128)
        vd[318:446] = enc(publisher, 128)
        vd[446:574] = enc("RATANSEC ISO BUILDER", 128)
        vd[574:702] = enc("RATANSEC TOOLKIT ISO 9660 + JOLIET", 128)
        vd[702:739] = _pad_ascii("", 37)
        vd[739:776] = _pad_ascii("", 37)
        vd[776:813] = _pad_ascii("", 37)
        vd[813:830] = _pvd_date(now)
        vd[830:847] = _pvd_date(now)
        vd[847:864] = b"0" * 16 + b"\x00"
        vd[864:881] = b"0" * 16 + b"\x00"
        vd[881] = 1
        return bytes(vd)

    term = bytearray(SECTOR)
    term[0] = 255
    term[1:6] = b"CD001"
    term[6] = 1

    out_iso.parent.mkdir(parents=True, exist_ok=True)
    with out_iso.open("wb") as fh:
        fh.write(b"\x00" * (16 * SECTOR))
        fh.write(build_vd(1, False))
        fh.write(build_vd(2, True))
        fh.write(bytes(term))

        for pt in (
            _path_table(all_dirs, False, False),
            _path_table(all_dirs, True, False),
            _path_table(all_dirs, False, True),
            _path_table(all_dirs, True, True),
        ):
            pad = (-len(pt)) % SECTOR
            fh.write(pt + b"\x00" * pad)

        for d in all_dirs:
            fh.write(build_dir_bytes(d, False))
        for d in all_dirs:
            fh.write(build_dir_bytes(d, True))

        for fn in all_files:
            if fn.size == 0:
                continue
            with fn.src.open("rb") as sf:
                written = 0
                while True:
                    chunk = sf.read(1024 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    written += len(chunk)
                assert written == fn.size, f"Size changed while reading {fn.src}"
                pad = (-written) % SECTOR
                if pad:
                    fh.write(b"\x00" * pad)

        actual = fh.tell()
        assert actual == total_sectors * SECTOR, f"Expected {total_sectors * SECTOR}, wrote {actual}"

    return {"files": len(all_files), "dirs": len(all_dirs), "sectors": total_sectors, "bytes": total_sectors * SECTOR}


def verify_iso(iso_path: pathlib.Path, src_dir: pathlib.Path) -> Dict[str, object]:
    """Read back PVD + Joliet SVD, walk Joliet tree, verify every file's SHA-256."""
    with iso_path.open("rb") as fh:
        fh.seek(16 * SECTOR)
        pvd = fh.read(SECTOR)
        svd = fh.read(SECTOR)
        term = fh.read(SECTOR)
        assert pvd[0] == 1 and pvd[1:6] == b"CD001", "Invalid PVD"
        assert svd[0] == 2 and svd[1:6] == b"CD001" and svd[88:91] == b"%/E", "Invalid Joliet SVD"
        assert term[0] == 255 and term[1:6] == b"CD001", "Invalid VD terminator"
        total_sectors = struct.unpack("<I", pvd[80:84])[0]
        assert iso_path.stat().st_size == total_sectors * SECTOR, "ISO file size mismatch"

        def read_dir(lba: int, sz: int, prefix: str, found: Dict[str, str]) -> None:
            fh.seek(lba * SECTOR)
            data = fh.read(sz)
            pos = 0
            while pos < len(data):
                rec_len = data[pos]
                if rec_len == 0:
                    pos = ((pos // SECTOR) + 1) * SECTOR
                    continue
                ent_lba = struct.unpack("<I", data[pos + 2 : pos + 6])[0]
                ent_sz = struct.unpack("<I", data[pos + 10 : pos + 14])[0]
                flags = data[pos + 25]
                id_len = data[pos + 32]
                ident = data[pos + 33 : pos + 33 + id_len]
                pos += rec_len
                if ident in (b"\x00", b"\x01"):
                    continue
                name = ident.decode("utf-16-be")
                if name.endswith(";1"):
                    name = name[:-2]
                rel = f"{prefix}/{name}" if prefix else name
                if flags & 0x02:
                    read_dir(ent_lba, ent_sz, rel, found)
                else:
                    saved = fh.tell()
                    fh.seek(ent_lba * SECTOR)
                    h = hashlib.sha256()
                    left = ent_sz
                    while left > 0:
                        chunk = fh.read(min(left, 65536))
                        h.update(chunk)
                        left -= len(chunk)
                    fh.seek(saved)
                    found[rel] = h.hexdigest()

        root_rec = svd[156:190]
        r_lba = struct.unpack("<I", root_rec[2:6])[0]
        r_sz = struct.unpack("<I", root_rec[10:14])[0]
        iso_files: Dict[str, str] = {}
        read_dir(r_lba, r_sz, "", iso_files)

    src_files: Dict[str, str] = {}
    for p in src_dir.rglob("*"):
        if p.is_file():
            rel = p.relative_to(src_dir).as_posix()
            h = hashlib.sha256()
            with p.open("rb") as sf:
                for chunk in iter(lambda: sf.read(65536), b""):
                    h.update(chunk)
            src_files[rel] = h.hexdigest()

    if iso_files != src_files:
        missing = set(src_files) - set(iso_files)
        extra = set(iso_files) - set(src_files)
        mismatched = [k for k in set(src_files) & set(iso_files) if src_files[k] != iso_files[k]]
        raise AssertionError(f"ISO verify failed! missing={missing} extra={extra} mismatched={mismatched}")

    return {"verified_files": len(iso_files), "total_sectors": total_sectors, "bytes": iso_path.stat().st_size}


def main() -> int:
    ap = argparse.ArgumentParser(description="Build & verify an ECMA-119 + Joliet ISO 9660 image.")
    ap.add_argument("src_dir", type=pathlib.Path)
    ap.add_argument("out_iso", type=pathlib.Path)
    ap.add_argument("--volume-id", required=True)
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    stats = build_iso(args.src_dir.resolve(), args.out_iso.resolve(), args.volume_id)
    print(f"BUILT {args.out_iso.name}: {stats['files']} files, {stats['dirs']} dirs, {stats['bytes']} bytes")
    if args.verify:
        v = verify_iso(args.out_iso.resolve(), args.src_dir.resolve())
        print(f"VERIFIED {args.out_iso.name}: {v['verified_files']} files byte-for-byte SHA-256 MATCH")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
