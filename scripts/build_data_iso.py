#!/usr/bin/env python3
"""Pure-Python ECMA-119 (ISO 9660) + Joliet (UCS-2 Level 3) data ISO builder & verifier.

Builds genuine mountable .iso images (compatible with Linux mount -o loop, Windows,
macOS, VirtualBox, VMware, and QEMU CD-ROM drives) without external tools like xorriso.
Note: Data/toolkit ISO 9660 image (non-El-Torito bootable).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import pathlib
import re
import stat
import struct
import sys
import tempfile
from collections import deque
from datetime import UTC, datetime

SECTOR = 2048
JOLIET_MAX_BYTES = 128


def _both16(val: int) -> bytes:
    return struct.pack("<H", val) + struct.pack(">H", val)


def _both32(val: int) -> bytes:
    return struct.pack("<I", val) + struct.pack(">I", val)


def _pad_ascii(text: str, length: int) -> bytes:
    raw = text.encode("ascii", errors="replace")[:length]
    return raw + b" " * (length - len(raw))


def _truncate_utf16be(text: str, max_bytes: int) -> bytes:
    """Truncate text to at most max_bytes of UTF-16BE without splitting surrogate pairs."""
    out = bytearray()
    for ch in text:
        encoded = ch.encode("utf-16-be", errors="replace")
        if len(out) + len(encoded) > max_bytes:
            break
        out.extend(encoded)
    return bytes(out)


def _pad_ucs2(text: str, length: int) -> bytes:
    raw = _truncate_utf16be(text, length - (length % 2))
    pad_units = (length - len(raw)) // 2
    out = raw + (b"\x00\x20" * pad_units)
    if len(out) < length:
        out += b"\x00"
    return out[:length]


def _build_timestamp() -> tuple[datetime, bool]:
    """Return (timestamp, deterministic_mode) honoring SOURCE_DATE_EPOCH if set."""
    env_epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if env_epoch is None or env_epoch == "":
        return datetime.now(UTC), False
    try:
        epoch = int(env_epoch)
    except ValueError as exc:
        raise ValueError(f"Invalid SOURCE_DATE_EPOCH value: {env_epoch!r}") from exc
    if epoch < 0:
        raise ValueError(f"SOURCE_DATE_EPOCH must be non-negative, got {epoch}")
    return datetime.fromtimestamp(epoch, tz=UTC), True


def _pvd_date(dt: datetime) -> bytes:
    s = dt.astimezone(UTC).strftime("%Y%m%d%H%M%S00")
    return s.encode("ascii") + b"\x00"


def _dir_date(dt: datetime) -> bytes:
    u = dt.astimezone(UTC)
    return struct.pack("BBBBBBb", u.year - 1900, u.month, u.day, u.hour, u.minute, u.second, 0)


def _ceil_sectors(nbytes: int) -> int:
    return max(1, (nbytes + SECTOR - 1) // SECTOR) if nbytes > 0 else 1


def _iso_name_file(name: str, used: set[str]) -> str:
    """Create a unique ECMA-119 Level 1-safe uppercase filename (<= 28 chars + ';1')."""
    if "." in name and not name.startswith("."):
        base, ext = name.rsplit(".", 1)
    else:
        base, ext = name, ""
    base = re.sub(r"[^A-Z0-9_]", "_", base.upper()) or "FILE"
    ext = re.sub(r"[^A-Z0-9_]", "_", ext.upper())[:8]
    max_base = 28 - (len(ext) + 1 if ext else 0)
    cand_base = base[: max(1, max_base)]
    cand = f"{cand_base}.{ext}" if ext else cand_base
    i = 1
    while cand in used:
        suffix = f"_{i}"
        cand_base = base[: max(1, max_base - len(suffix))] + suffix
        cand = f"{cand_base}.{ext}" if ext else cand_base
        i += 1
    used.add(cand)
    return cand + ";1"


def _iso_name_dir(name: str, used: set[str]) -> str:
    clean = re.sub(r"[^A-Z0-9_]", "_", name.upper()) or "DIR"
    cand = clean[:30]
    i = 1
    while cand in used:
        suffix = f"_{i}"
        cand = clean[: 30 - len(suffix)] + suffix
        i += 1
    used.add(cand)
    return cand


def _joliet_name(name: str, is_dir: bool, used: set[bytes]) -> bytes:
    """Encode UTF-16BE Joliet filename (<= 128 bytes incl. ';1' for files) safely."""
    suffix = b"" if is_dir else ";1".encode("utf-16-be")
    max_base_bytes = JOLIET_MAX_BYTES - len(suffix)
    base_bytes = _truncate_utf16be(name, max_base_bytes)
    if not base_bytes:
        base_bytes = ("DIR" if is_dir else "FILE").encode("utf-16-be")
    cand = base_bytes + suffix
    if cand in used:
        i = 1
        while True:
            sfx_bytes = f"_{i}".encode("utf-16-be")
            trim_limit = max(0, max_base_bytes - len(sfx_bytes))
            trimmed = _truncate_utf16be(name, trim_limit)
            cand = trimmed + sfx_bytes + suffix
            if cand not in used:
                break
            i += 1
    used.add(cand)
    return cand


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
    if rec_len > 255:
        raise ValueError(f"Directory record length {rec_len} exceeds 255-byte ECMA-119 limit")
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


def _pack_dir_records(records: list[bytes]) -> bytes:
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


def _path_table(dirs: list[_DirNode], big_endian: bool, use_joliet: bool) -> bytes:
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
    def __init__(
        self,
        src: pathlib.Path,
        rel_posix: str,
        iso_ident: str,
        joliet_ident: bytes,
        size: int,
        mtime: datetime,
    ) -> None:
        self.src = src
        self.rel_posix = rel_posix
        self.iso_ident = iso_ident
        self.joliet_ident = joliet_ident
        self.size = size
        self.mtime = mtime
        self.lba = 0


class _DirNode:
    def __init__(
        self,
        name: str,
        parent: _DirNode | None,
        iso_ident: str,
        joliet_ident: bytes,
        mtime: datetime,
    ) -> None:
        self.name = name
        self.parent = parent
        self.iso_ident = iso_ident
        self.joliet_ident = joliet_ident
        self.mtime = mtime
        self.dirs: list[_DirNode] = []
        self.files: list[_FileNode] = []
        self.num = 0
        self.iso_lba = 0
        self.iso_size = 0
        self.joliet_lba = 0
        self.joliet_size = 0


def build_iso(
    src_dir: pathlib.Path,
    out_iso: pathlib.Path,
    volume_id: str,
    publisher: str = "RATAN KUMAR PATEL",
) -> dict[str, int]:
    src_resolved = src_dir.resolve()
    out_resolved = out_iso.resolve()
    if not src_resolved.is_dir():
        raise ValueError(f"Source directory does not exist or is not a directory: {src_resolved}")
    try:
        out_resolved.relative_to(src_resolved)
    except ValueError:
        pass
    else:
        raise ValueError(f"Output ISO path {out_resolved} must not be inside source directory {src_resolved}")

    now, deterministic = _build_timestamp()
    root_st = src_resolved.stat()
    root = _DirNode("", None, "", b"\x00", now)
    visited_dirs: set[tuple[int, int]] = {(root_st.st_dev, root_st.st_ino)}

    def scan(fs_path: pathlib.Path, node: _DirNode, rel_prefix: str) -> None:
        used_iso: set[str] = set()
        used_jol: set[bytes] = set()
        entries = sorted(fs_path.iterdir(), key=lambda p: p.name.lower())
        for p in entries:
            lst = p.lstat()
            if stat.S_ISLNK(lst.st_mode):
                print(f"Skipping symlink: {p}", file=sys.stderr)
                continue
            resolved = p.resolve()
            try:
                resolved.relative_to(src_resolved)
            except ValueError as exc:
                raise ValueError(f"Path escapes source directory: {p} -> {resolved}") from exc
            mt = now if deterministic else datetime.fromtimestamp(lst.st_mtime, tz=UTC)
            rel = f"{rel_prefix}/{p.name}" if rel_prefix else p.name
            if stat.S_ISDIR(lst.st_mode):
                dir_id = (lst.st_dev, lst.st_ino)
                if dir_id in visited_dirs:
                    raise ValueError(f"Directory cycle detected at {p}")
                visited_dirs.add(dir_id)
                dnode = _DirNode(
                    p.name,
                    node,
                    _iso_name_dir(p.name, used_iso),
                    _joliet_name(p.name, True, used_jol),
                    mt,
                )
                node.dirs.append(dnode)
                scan(p, dnode, rel)
            elif stat.S_ISREG(lst.st_mode):
                fnode = _FileNode(
                    p,
                    rel,
                    _iso_name_file(p.name, used_iso),
                    _joliet_name(p.name, False, used_jol),
                    lst.st_size,
                    mt,
                )
                node.files.append(fnode)

    scan(src_resolved, root, "")

    # BFS order for ECMA-119 path table numbering (parent always precedes children)
    all_dirs: list[_DirNode] = []
    queue: deque[_DirNode] = deque([root])
    while queue:
        cur = queue.popleft()
        cur.num = len(all_dirs) + 1
        all_dirs.append(cur)
        for sub in sorted(cur.dirs, key=lambda d: d.iso_ident):
            queue.append(sub)

    all_files: list[_FileNode] = []
    for d in all_dirs:
        all_files.extend(d.files)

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
        items: list[tuple[bytes, bool, datetime, int]] = []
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
        entries: list[tuple[bytes, int, int, datetime, bool]] = []
        for sub in d.dirs:
            ident = sub.joliet_ident if use_joliet else sub.iso_ident.encode("ascii")
            entries.append((
                ident,
                sub.joliet_lba if use_joliet else sub.iso_lba,
                sub.joliet_size if use_joliet else sub.iso_size,
                sub.mtime,
                True,
            ))
        for fn in d.files:
            ident = fn.joliet_ident if use_joliet else fn.iso_ident.encode("ascii")
            entries.append((ident, fn.lba, fn.size, fn.mtime, False))
        entries.sort(key=lambda x: x[0])
        for ident, lba, sz, mt, is_d in entries:
            recs.append(_dir_record(lba, sz, mt, is_d, ident))
        packed = _pack_dir_records(recs)
        if len(packed) != self_sz:
            raise ValueError(f"Dir size mismatch for {d.name!r}: expected {self_sz}, got {len(packed)}")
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
            vd[40:72] = _pad_ucs2(volume_id, 32)
            vd[88:91] = b"%/E"  # Joliet UCS-2 Level 3 escape sequence
        else:
            vd[8:40] = _pad_ascii(sys_id, 32)
            vd[40:72] = _pad_ascii(vol_clean, 32)
        vd[80:88] = _both32(total_sectors)
        vd[120:124] = _both16(1)
        vd[124:128] = _both16(1)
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
        if len(root_rec) != 34:
            raise ValueError(f"Root directory record must be 34 bytes, got {len(root_rec)}")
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

    out_resolved.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: pathlib.Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=out_resolved.parent,
            prefix=f".{out_resolved.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = pathlib.Path(fh.name)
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
                    if written != fn.size:
                        raise ValueError(f"Size changed while reading {fn.src}: expected {fn.size}, read {written}")
                    pad = (-written) % SECTOR
                    if pad:
                        fh.write(b"\x00" * pad)

            actual = fh.tell()
            expected = total_sectors * SECTOR
            if actual != expected:
                raise ValueError(f"ISO byte length mismatch: expected {expected}, wrote {actual}")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, out_resolved)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    return {
        "files": len(all_files),
        "dirs": len(all_dirs),
        "sectors": total_sectors,
        "bytes": total_sectors * SECTOR,
    }


def verify_iso(iso_path: pathlib.Path, src_dir: pathlib.Path) -> dict[str, int]:
    """Read back PVD + Joliet SVD, validate both trees, and verify every file's SHA-256."""
    iso_resolved = iso_path.resolve()
    src_resolved = src_dir.resolve()
    iso_size = iso_resolved.stat().st_size
    if iso_size < 19 * SECTOR:
        raise ValueError(f"ISO file too small ({iso_size} bytes)")

    with iso_resolved.open("rb") as fh:
        fh.seek(16 * SECTOR)
        pvd = fh.read(SECTOR)
        svd = fh.read(SECTOR)
        term = fh.read(SECTOR)
        if len(pvd) != SECTOR or pvd[0] != 1 or pvd[1:6] != b"CD001":
            raise ValueError("Invalid PVD")
        if len(svd) != SECTOR or svd[0] != 2 or svd[1:6] != b"CD001" or svd[88:91] != b"%/E":
            raise ValueError("Invalid Joliet SVD")
        if len(term) != SECTOR or term[0] != 255 or term[1:6] != b"CD001":
            raise ValueError("Invalid VD terminator")
        total_sectors = struct.unpack("<I", pvd[80:84])[0]
        if iso_size != total_sectors * SECTOR:
            raise ValueError(f"ISO file size mismatch: stat={iso_size}, header={total_sectors * SECTOR}")

        def read_dir(
            lba: int,
            sz: int,
            prefix: str,
            found: dict[str, str],
            *,
            use_joliet: bool,
            visited_lbas: set[int],
        ) -> None:
            if sz <= 0 or (lba * SECTOR) + sz > iso_size:
                raise ValueError(f"Directory extent out of bounds: lba={lba}, size={sz}")
            if lba in visited_lbas:
                raise ValueError(f"Directory cycle in ISO at lba={lba}")
            visited_lbas.add(lba)
            fh.seek(lba * SECTOR)
            data = fh.read(sz)
            if len(data) != sz:
                raise ValueError(f"Short directory read at lba={lba}: expected {sz}, got {len(data)}")
            pos = 0
            while pos < len(data):
                rec_len = data[pos]
                if rec_len == 0:
                    pos = ((pos // SECTOR) + 1) * SECTOR
                    continue
                if rec_len < 34:
                    raise ValueError(f"Invalid directory record length {rec_len} (< 34) at lba={lba}, pos={pos}")
                if pos + rec_len > len(data):
                    raise ValueError(f"Directory record overflows buffer at lba={lba}, pos={pos}, len={rec_len}")
                ent_lba = struct.unpack("<I", data[pos + 2 : pos + 6])[0]
                ent_sz = struct.unpack("<I", data[pos + 10 : pos + 14])[0]
                flags = data[pos + 25]
                id_len = data[pos + 32]
                if 33 + id_len > rec_len:
                    raise ValueError(f"Identifier length {id_len} exceeds record length {rec_len}")
                ident = data[pos + 33 : pos + 33 + id_len]
                pos += rec_len
                if ident in (b"\x00", b"\x01"):
                    continue
                if use_joliet:
                    if len(ident) % 2 != 0:
                        raise ValueError(f"Odd-length Joliet identifier at lba={lba}")
                    name = ident.decode("utf-16-be")
                else:
                    name = ident.decode("ascii")
                name = name.removesuffix(";1")
                rel = f"{prefix}/{name}" if prefix else name
                if flags & 0x02:
                    read_dir(ent_lba, ent_sz, rel, found, use_joliet=use_joliet, visited_lbas=visited_lbas)
                else:
                    if (ent_lba * SECTOR) + ent_sz > iso_size:
                        raise ValueError(f"File extent out of bounds for {rel}: lba={ent_lba}, size={ent_sz}")
                    saved = fh.tell()
                    fh.seek(ent_lba * SECTOR)
                    h = hashlib.sha256()
                    left = ent_sz
                    while left > 0:
                        chunk = fh.read(min(left, 65536))
                        if not chunk:
                            raise ValueError(f"Unexpected EOF reading {rel}")
                        h.update(chunk)
                        left -= len(chunk)
                    fh.seek(saved)
                    found[rel] = h.hexdigest()

        pvd_root = pvd[156:190]
        if pvd_root[0] < 34:
            raise ValueError(f"Invalid PVD root record length: {pvd_root[0]}")
        pvd_r_lba = struct.unpack("<I", pvd_root[2:6])[0]
        pvd_r_sz = struct.unpack("<I", pvd_root[10:14])[0]
        pvd_files: dict[str, str] = {}
        read_dir(pvd_r_lba, pvd_r_sz, "", pvd_files, use_joliet=False, visited_lbas=set())

        svd_root = svd[156:190]
        if svd_root[0] < 34:
            raise ValueError(f"Invalid Joliet SVD root record length: {svd_root[0]}")
        r_lba = struct.unpack("<I", svd_root[2:6])[0]
        r_sz = struct.unpack("<I", svd_root[10:14])[0]
        iso_files: dict[str, str] = {}
        read_dir(r_lba, r_sz, "", iso_files, use_joliet=True, visited_lbas=set())

    src_files: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(src_resolved, followlinks=False):
        dirnames[:] = [
            d for d in sorted(dirnames)
            if not (pathlib.Path(dirpath) / d).is_symlink()
        ]
        for fname in sorted(filenames):
            p = pathlib.Path(dirpath) / fname
            lst = p.lstat()
            if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
                continue
            rel = p.relative_to(src_resolved).as_posix()
            h = hashlib.sha256()
            with p.open("rb") as sf:
                for chunk in iter(lambda: sf.read(65536), b""):
                    h.update(chunk)
            src_files[rel] = h.hexdigest()

    if iso_files != src_files:
        missing = set(src_files) - set(iso_files)
        extra = set(iso_files) - set(src_files)
        mismatched = [k for k in set(src_files) & set(iso_files) if src_files[k] != iso_files[k]]
        raise ValueError(f"ISO verify failed! missing={missing} extra={extra} mismatched={mismatched}")

    if sorted(pvd_files.values()) != sorted(src_files.values()):
        raise ValueError("ISO PVD tree file digests do not match source files")

    return {"verified_files": len(iso_files), "total_sectors": total_sectors, "bytes": iso_size}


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
