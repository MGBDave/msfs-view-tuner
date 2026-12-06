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
        return f"{self.exe}|{size}|{mt}"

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
    def locate(self, targets, deep=False, progress=None, cancel=None):
        """targets: list of dicts {idx, posx, posy, triples}. Returns {idx: [addr, ...]}."""
        results = {t["idx"]: [] for t in targets}
        anchors = {}
        base, size, _ = self.mod
        cache_all = self._load_cache()
        key = self._cache_key()
        cache = cache_all.get(key, {})

        # 1) cached layout from an earlier run on the same build
        for t in targets:
            ent = cache.get(str(t["idx"]))
            if not ent:
                continue
            pa = base + ent["pos_rva"]
            ta = pa + ent["gap"]
            b = self.proc.read(pa, 8)
            tr = self.read_triple(ta)
            if b and pos_at(b, t["posx"], t["posy"]) and plausible(tr):
                results[t["idx"]] = [ta]
                anchors[t["idx"]] = ent

        def scan(region_iter, label, total_hint):
            pending = [t for t in targets if not results[t["idx"]]]
            if not pending:
                return
            done = 0
            found = {t["idx"]: {} for t in pending}
            for rbase, rsize in region_iter:
                if cancel and cancel():
                    return
                for caddr, data in self.proc.chunks(rbase, rsize):
                    for t in pending:
                        for po, to in find_candidates(data, t["posx"], t["posy"], t["triples"]):
                            found[t["idx"]][caddr + to] = caddr + po
                        if t["posx"] == 0 and t["posy"] == 0:
                            for tc in t["triples"]:
                                for to in find_triple_exact(data, tc):
                                    found[t["idx"]].setdefault(caddr + to, None)
                done += rsize
                if progress:
                    progress(min(1.0, done / max(total_hint, 1)), label)
            for t in pending:
                addrs = sorted(found[t["idx"]])[:MAX_ADDRS_PER_WINDOW]
                results[t["idx"]] = addrs
                if addrs:
                    pa = found[t["idx"]][addrs[0]]
                    if pa is not None and base <= pa < base + size:
                        anchors[t["idx"]] = {"pos_rva": pa - base, "gap": addrs[0] - pa}

        # 2) writable sections of the sim executable
        scan(self.proc.regions(base, base + size), "Scanning sim executable", size)

        # 3) optional: every private writable region (slow, several GB)
        if deep:
            regs = list(self.proc.regions(want_type=MEM_PRIVATE))
            total = sum(s for _, s in regs)
            scan(iter(regs), "Deep scan of sim memory", total)

        if anchors:
            cache_all[key] = {str(k): v for k, v in anchors.items()}
            self._save_cache(cache_all)
        return results
