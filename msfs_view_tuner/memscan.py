"""Finding and editing the live Multi Window rotation offsets inside the running sim.

Since Sim Update 6 the sim keeps each render window's rotation offset as three
32-bit floats (vertical, lateral, roll) that it reads every frame. The block
sits a little after the window's PosX/PosY pair. We find it by searching the
sim's writable memory for that PosX/PosY pair followed (within a short gap) by
three floats that match CameraDegRotationAdd from UserCfg.opt.

The pure search functions at the top have no Windows dependency so they can be
unit-tested anywhere.
"""
from __future__ import annotations

import json
import math
import os
import struct
import sys

MAX_ADDRS_PER_WINDOW = 4
CHUNK = 16 * 1024 * 1024
OVERLAP = 256


# --------------------------------------------------------------------------- pure helpers

def plausible(t) -> bool:
    return t is not None and len(t) == 3 and all(math.isfinite(v) and abs(v) <= 360.0 for v in t)


def _iter_find(buf, pat):
    i = buf.find(pat)
    while i != -1:
        yield i
        i = buf.find(pat, i + 1)


def pos_patterns(posx: int, posy: int) -> list:
    """Byte patterns PosX/PosY may be stored as (int32 pair, float32 pair)."""
    if posx == 0 and posy == 0:
        return []
    return [struct.pack("<ii", int(posx), int(posy)), struct.pack("<ff", float(posx), float(posy))]


def triple_matches(t, triples, tol) -> bool:
    return any(all(abs(a - b) <= tol for a, b in zip(t, cand)) for cand in triples)


def find_candidates(buf, posx, posy, triples, tol=0.02, max_gap=128):
    """Search buf for PosX/PosY followed by a matching rotation triple.

    Returns a list of (pos_offset, triple_offset) relative to buf.
    """
    out = []
    for pat in pos_patterns(posx, posy):
        for i in _iter_find(buf, pat):
            if i % 4:
                continue
            for gap in range(8, max_gap + 1, 4):
                j = i + gap
                if j + 12 > len(buf):
                    break
                t = struct.unpack_from("<fff", buf, j)
                if triple_matches(t, triples, tol):
                    out.append((i, j))
                    break
    return out


def find_triple_exact(buf, triple):
    """Fallback when there is no usable PosX/PosY: search for the exact float32 triple."""
    if all(v == 0 for v in triple):
        return []  # zeros are everywhere; useless as a signature
    pat = struct.pack("<fff", *triple)
    return [i for i in _iter_find(buf, pat) if i % 4 == 0]


def pos_at(buf, posx, posy) -> bool:
    return any(buf[:8] == p for p in pos_patterns(posx, posy))


def ambiguous(triples) -> bool:
    """All-zero offsets can't identify a window: zeros are everywhere next to the real block."""
    return all(all(abs(v) < 1e-3 for v in t) for t in triples)


def pair_patterns(pair):
    """Byte patterns for a distinctive (a, b) int pair (as int32 and float32); none for (0, 0)."""
    if not pair or (pair[0] == 0 and pair[1] == 0):
        return []
    a, b = int(pair[0]), int(pair[1])
    return [struct.pack("<ii", a, b), struct.pack("<ff", float(a), float(b))]


LAYOUT_FIELDS = ("pos", "res", "fsres")  # per-window pairs searched in memory
LAYOUT_SPAN = 512  # how far before the rotation block the other fields of the same window may sit


class Locator:
    """Finds each window's rotation block.

    search(patterns) -> {pattern: [absolute addresses]}   (one sweep over memory for many patterns)
    read(addr, n) -> bytes or None

    1. Windows with non-zero offsets: PosX/PosY anchor followed by the matching triple, or the exact
       triple when the window sits at 0,0.
    2. Learn the window struct layout from those: where PosX/PosY, Resolution and FullScreenResolution
       sit relative to the rotation block. Every window uses the same struct.
    3. Windows whose offsets are all zero are then found from their own position/resolution fields
       using that layout, never by matching zeros (which lands on the wrong slot).
    """

    def __init__(self, search, read):
        self.search, self.read = search, read

    def run(self, targets, layout=None):
        """targets: {idx, pos, res, fsres, triples (from UserCfg.opt), extra (values written live; optional)}"""
        layout = {k: list(v) for k, v in (layout or {}).items() if isinstance(v, list)}
        pats = set()
        for t in targets:
            for f in LAYOUT_FIELDS:
                pats.update(pair_patterns(t.get(f)))
            for tr in list(t["triples"]) + list(t.get("extra", [])):
                if not all(v == 0 for v in tr):
                    pats.add(struct.pack("<fff", *tr))
        hits = self.search(sorted(pats)) if pats else {}

        def matches(pair):
            out = []
            for p in pair_patterns(pair):
                out += [a for a in hits.get(p, []) if a % 4 == 0]
            return out

        def find_by(t, triples):
            found = []
            for p in matches(t.get("pos")):
                blob = self.read(p, 8 + 128 + 12)
                if blob:
                    found += [p + to for _, to in find_candidates(blob, t["pos"][0], t["pos"][1], triples)]
            if not found:
                for tr in triples:
                    if not all(v == 0 for v in tr):
                        found += [a for a in hits.get(struct.pack("<fff", *tr), []) if a % 4 == 0]
            return sorted(set(found))

        def fits_layout(t, addr):
            """Does this address sit where the learned layout puts this window's own fields?"""
            for f, pairs in (("pos", [t.get("pos")]), ("size", [t.get("res"), t.get("fsres")])):
                for o in layout.get(f, []):
                    for pair in pairs:
                        if addr - o in matches(pair):
                            return True
            return False

        results = {t["idx"]: [] for t in targets}
        sure = [t for t in targets if not ambiguous(t["triples"])]
        unsure = [t for t in targets if ambiguous(t["triples"])]

        # 1) windows whose UserCfg.opt offsets are distinctive (trusted - the layout is learned from these)
        trusted = {}
        for t in sure:
            trusted[t["idx"]] = find_by(t, t["triples"])[:MAX_ADDRS_PER_WINDOW]
            results[t["idx"]] = trusted[t["idx"]]

        # 2) learn the layout: every offset (before the block) where a trusted window's position pair or
        #    screen size (Resolution / FullScreenResolution) appears
        def learn(found):
            learned = {"pos": set(), "size": set()}
            for t in sure:
                for addr in found.get(t["idx"], []):
                    for field, pairs in (("pos", [t.get("pos")]), ("size", [t.get("res"), t.get("fsres")])):
                        for pair in pairs:
                            for m in matches(pair):
                                if 0 < addr - m <= LAYOUT_SPAN:
                                    learned[field].add(addr - m)
            for f, offs in learned.items():
                if offs:
                    layout[f] = sorted(set(layout.get(f, [])) | offs)[:6]
        learn(trusted)

        # 3) values written live this session (UserCfg.opt is only updated when the sim exits). They can
        #    come from an earlier wrong link, so for a window with zero offsets in UserCfg.opt they must
        #    also fit the layout.
        for t in targets:
            if results[t["idx"]]:
                continue
            extra = [tr for tr in t.get("extra", []) if not all(abs(v) < 1e-3 for v in tr)]
            if not extra:
                continue
            cands = find_by(t, extra)
            if t in unsure or layout:
                cands = [a for a in cands if fits_layout(t, a)] if layout else []
            results[t["idx"]] = cands[:MAX_ADDRS_PER_WINDOW]

        # windows with distinctive UserCfg.opt offsets that were found through their live values are
        # just as good for learning the layout
        learn({t["idx"]: results[t["idx"]] for t in sure})

        # 4) zero-offset windows, located through the layout. Every field that points at the same
        #    address is one vote; at least two independent votes are needed, so a coincidence can't
        #    link a window to the wrong place.
        for t in unsure:
            if results[t["idx"]]:
                continue
            score = {}
            for f, pairs in (("pos", [t.get("pos")]), ("size", [t.get("res"), t.get("fsres")])):
                for o in layout.get(f, []):
                    seen = set()
                    for pair in pairs:
                        for m in matches(pair):
                            a = m + o
                            if (a, pair) not in seen:
                                seen.add((a, pair))
                                score[a] = score.get(a, 0) + 1
            if not score:
                continue
            best = max(score.values())
            if best < 2:
                continue
            claimed = {x for addrs in results.values() for x in addrs}
            cands = []
            for a in sorted(x for x, n in score.items() if n == best and x not in claimed):
                b = self.read(a, 12)
                if b and len(b) == 12 and plausible(struct.unpack("<fff", b)):
                    cands.append(a)
            if len(cands) == 1:  # anything else is a guess - better to leave the window unlinked
                results[t["idx"]] = cands
        return results, layout


# --------------------------------------------------------------------------- Windows process access

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_VM_OPERATION = 0x0008
    PROCESS_VM_READ = 0x0010
    PROCESS_VM_WRITE = 0x0020
    SYNCHRONIZE = 0x00100000
    TH32CS_SNAPPROCESS = 0x2
    TH32CS_SNAPMODULE = 0x8
    TH32CS_SNAPMODULE32 = 0x10
    MEM_COMMIT = 0x1000
    MEM_PRIVATE = 0x20000
    MEM_IMAGE = 0x1000000
    PAGE_READWRITE = 0x04
    PAGE_WRITECOPY = 0x08
    PAGE_EXECUTE_READWRITE = 0x40
    PAGE_GUARD = 0x100
    RW_MASK = PAGE_READWRITE | PAGE_WRITECOPY | PAGE_EXECUTE_READWRITE
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    class MODULEENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("th32ModuleID", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("GlblcntUsage", wintypes.DWORD),
                    ("ProccntUsage", wintypes.DWORD), ("modBaseAddr", ctypes.c_void_p),
                    ("modBaseSize", wintypes.DWORD), ("hModule", wintypes.HMODULE),
                    ("szModule", ctypes.c_wchar * 256), ("szExePath", ctypes.c_wchar * 260)]

    class MEMORY_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                    ("AllocationProtect", wintypes.DWORD), ("PartitionId", wintypes.WORD),
                    ("RegionSize", ctypes.c_size_t), ("State", wintypes.DWORD),
                    ("Protect", wintypes.DWORD), ("Type", wintypes.DWORD)]

    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Module32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
    k32.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                      ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k32.WriteProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.VirtualQueryEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p,
                                   ctypes.POINTER(MEMORY_BASIC_INFORMATION), ctypes.c_size_t]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD


def find_pid(exe_names) -> tuple | None:
    """Return (pid, exe_name) of the first running process matching one of exe_names."""
    if not IS_WINDOWS:
        return None
    wanted = {n.lower(): n for n in exe_names}
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return None
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            name = e.szExeFile.lower()
            if name in wanted:
                return e.th32ProcessID, wanted[name]
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return None


class Process:
    def __init__(self, pid: int):
        self.pid = pid
        access = (PROCESS_QUERY_INFORMATION | PROCESS_VM_OPERATION | PROCESS_VM_READ
                  | PROCESS_VM_WRITE | SYNCHRONIZE)
        self.h = k32.OpenProcess(access, False, pid)
        if not self.h:
            err = ctypes.get_last_error()
            raise PermissionError(f"OpenProcess failed (error {err}). Run this tool as administrator.")

    def close(self):
        if self.h:
            k32.CloseHandle(self.h)
            self.h = None

    def alive(self) -> bool:
        return bool(self.h) and k32.WaitForSingleObject(self.h, 0) == 0x102  # WAIT_TIMEOUT

    def read(self, addr: int, size: int):
        buf = ctypes.create_string_buffer(size)
        n = ctypes.c_size_t(0)
        if not k32.ReadProcessMemory(self.h, ctypes.c_void_p(addr), buf, size, ctypes.byref(n)):
            return None
        return buf.raw[: n.value]

    def write(self, addr: int, data: bytes) -> bool:
        n = ctypes.c_size_t(0)
        ok = k32.WriteProcessMemory(self.h, ctypes.c_void_p(addr), data, len(data), ctypes.byref(n))
        return bool(ok) and n.value == len(data)

    def module(self, name: str):
        """(base, size, path) of a module in the process."""
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, self.pid)
        if not snap or snap == INVALID_HANDLE_VALUE:
            return None
        try:
            e = MODULEENTRY32W()
            e.dwSize = ctypes.sizeof(e)
            ok = k32.Module32FirstW(snap, ctypes.byref(e))
            while ok:
                if e.szModule.lower() == name.lower():
                    return int(e.modBaseAddr), int(e.modBaseSize), e.szExePath
                ok = k32.Module32NextW(snap, ctypes.byref(e))
        finally:
            k32.CloseHandle(snap)
        return None

    def regions(self, lo=0, hi=0x7FFFFFFFFFFF, want_type=None):
        """Yield (base, size) of committed, writable, non-guard regions in [lo, hi)."""
        mbi = MEMORY_BASIC_INFORMATION()
        addr = lo
        while addr < hi:
            if not k32.VirtualQueryEx(self.h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
                break
            base = mbi.BaseAddress or 0
            size = mbi.RegionSize
            if (mbi.State == MEM_COMMIT and (mbi.Protect & RW_MASK) and not (mbi.Protect & PAGE_GUARD)
                    and (want_type is None or mbi.Type == want_type)):
                yield base, size
            nxt = base + size
            if nxt <= addr:
                break
            addr = nxt

    def chunks(self, base, size):
        """Yield (addr, bytes) chunks covering a region, with a small overlap."""
        off = 0
        while off < size:
            n = min(CHUNK + OVERLAP, size - off)
            data = self.read(base + off, n)
            if data is None:
                # region may be partly unreadable; fall back to 1 MB pieces
                sub = 0
                while sub < n:
                    m = min(1024 * 1024, n - sub)
                    piece = self.read(base + off + sub, m)
                    if piece:
                        yield base + off + sub, piece
                    sub += m
            else:
                yield base + off, data
            off += CHUNK


class SimLink:
    """Connection to the running sim and the rotation blocks found inside it."""

    def __init__(self, cache_path: str):
        self.cache_path = cache_path
        self.proc = None
        self.exe = None
        self.mod = None  # (base, size, path)

    # ---- process
    def attach(self, pid: int, exe: str):
        self.detach()
        self.proc = Process(pid)
        self.exe = exe
        self.mod = self.proc.module(exe)
        if not self.mod:
            raise RuntimeError(f"Could not read the module list of {exe}.")

    def detach(self):
        if self.proc:
            self.proc.close()
        self.proc = None
        self.mod = None

    @property
    def pid(self):
        return self.proc.pid if self.proc else None

    def alive(self) -> bool:
        return bool(self.proc) and self.proc.alive()

    # ---- values
    def read_triple(self, addr):
        b = self.proc.read(addr, 12) if self.proc else None
        if not b or len(b) != 12:
            return None
        return struct.unpack("<fff", b)

    def write_triple(self, addr, t) -> bool:
        if not self.proc:
            return False
        if not self.proc.write(addr, struct.pack("<fff", *t)):
            return False
        back = self.read_triple(addr)
        return back is not None and all(abs(a - b) < 1e-3 for a, b in zip(back, t))

    # ---- cache of where blocks live relative to the exe (per build)
    def _cache_key(self):
        base, size, path = self.mod
        try:
            mt = int(os.path.getmtime(path))
        except OSError:
            mt = 0
        return f"v2|{self.exe}|{size}|{mt}"

    def _load_cache(self):
        try:
            with open(self.cache_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_cache(self, data):
        try:
            os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
            with open(self.cache_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except OSError:
            pass

    # ---- search
    def _search(self, regions, patterns, progress=None, label="", total=1, cancel=None):
        """One sweep over `regions`, collecting every 4-byte-aligned address of each pattern."""
        hits = {p: set() for p in patterns}
        done = 0
        for rbase, rsize in regions:
            if cancel and cancel():
                break
            for caddr, data in self.proc.chunks(rbase, rsize):
                for p in patterns:
                    for i in _iter_find(data, p):
                        if (caddr + i) % 4 == 0:
                            hits[p].add(caddr + i)
            done += rsize
            if progress:
                progress(min(1.0, done / max(total, 1)), label)
        return {p: sorted(v) for p, v in hits.items()}

    def _read(self, addr, n):
        return self.proc.read(addr, n) if self.proc else None

    def locate(self, targets, deep=False, progress=None, cancel=None):
        """targets: dicts {idx, pos, res, fsres, triples}. Returns {idx: [addr, ...]}."""
        base, size, _ = self.mod
        cache_all = self._load_cache()
        key = self._cache_key()
        layout = cache_all.get(key, {}).get("layout")

        regions = list(self.proc.regions(base, base + size))
        total = sum(sz for _, sz in regions)
        if deep:
            private = list(self.proc.regions(want_type=MEM_PRIVATE))
            regions += private
            total += sum(sz for _, sz in private)
        label = "Deep scan of sim memory" if deep else "Scanning sim executable"

        loc = Locator(lambda pats: self._search(regions, pats, progress, label, total, cancel), self._read)
        results, layout = loc.run(targets, layout)
        if layout:
            cache_all[key] = {"layout": layout}
            self._save_cache(cache_all)
        return results
