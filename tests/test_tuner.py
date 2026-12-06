import math
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from msfs_view_tuner import core, geometry, memscan, usercfg, webremote, win32  # noqa: E402

CFG = (
    "{Video\r\n"
    "\tWindowCustom0.Monitor 2\r\n"
    "\tWindowCustom0.PosX 3840\r\n"
    "\tWindowCustom0.PosY 0\r\n"
    "\tWindowCustom0.Resolution 3840x2160\r\n"
    "\tWindowCustom0.CameraDegRotationAdd 0.000000 91.400002 -0.600000\r\n"
    "\tWindowCustom1.Monitor 0\r\n"
    "\tWindowCustom1.PosX -3840\r\n"
    "\tWindowCustom1.PosY 0\r\n"
    "\tWindowCustom1.CameraDegRotationAdd -2.900000 -84.500000 0.000000\r\n"
    "}\r\n"
)


def fake_memory():
    """A fake process image with the two window structs buried in noise, plus decoys."""
    mem = bytearray(os.urandom(4096))
    # decoy: PosX/PosY pair without a matching triple nearby
    mem[100:108] = struct.pack("<ii", 3840, 0)
    # window 0 struct: PosX/PosY then 16 bytes of other fields then the triple
    mem[1000:1008] = struct.pack("<ii", 3840, 0)
    mem[1008:1024] = b"\0" * 16
    mem[1024:1036] = struct.pack("<fff", 0.0, 91.400002, -0.6)
    # window 1 stored with float PosX/PosY and an 8-byte gap
    mem[2000:2008] = struct.pack("<ff", -3840.0, 0.0)
    mem[2008:2016] = b"\0" * 8
    mem[2016:2028] = struct.pack("<fff", -2.9, -84.5, 0.0)
    return mem


class FakeLink:
    def __init__(self):
        self.mem = fake_memory()
        self.pid = None
        self.proc = None

    def attach(self, pid, exe):
        self.pid = pid
        self.proc = True

    def detach(self):
        self.pid = None
        self.proc = None

    def alive(self):
        return True

    def read_triple(self, a):
        return struct.unpack_from("<fff", self.mem, a)

    def write_triple(self, a, t):
        struct.pack_into("<fff", self.mem, a, *t)
        return True

    def locate(self, targets, deep=False, progress=None, cancel=None):
        m = BufferMem(bytes(self.mem))
        res, _ = memscan.Locator(m.search, m.read).run(targets)
        return res


class UserCfgTests(unittest.TestCase):
    def test_parse(self):
        wins = usercfg.parse(CFG)
        self.assertEqual([w.idx for w in wins], [0, 1])
        self.assertEqual(wins[0].posx, 3840)
        self.assertEqual(wins[1].posx, -3840)
        self.assertAlmostEqual(wins[0].triple[1], 91.4, places=4)
        self.assertEqual(wins[0].monitor, "2")

    def test_parse_main(self):
        text = ("{Graphics\r\n\tResolution 1x1\r\n}\r\n{Video\r\n\tMonitor 1\r\n\tResolution 3840x2160\r\n"
                "\tFullscreenBorderless 1\r\n" + CFG.split("{Video\r\n")[1])
        m = usercfg.parse_main(text)
        self.assertEqual(m["Resolution"], "3840x2160")      # from {Video, not {Graphics
        self.assertEqual(m["Monitor"], "1")
        self.assertNotIn("PosX", m)                          # WindowCustom lines are not the main window

    def test_replace_keeps_layout(self):
        new, written = usercfg.replace_rotations(CFG, {0: (1, 90.25, 0), 1: (0, -90.25, 0)})
        self.assertEqual(written, {0, 1})
        self.assertIn("\tWindowCustom0.CameraDegRotationAdd 1.000000 90.250000 0.000000\r\n", new)
        self.assertEqual(new.count("\r\n"), CFG.count("\r\n"))
        self.assertEqual(new.replace("90.250000", "x").count("PosX"), 2)

    def test_write_with_backup(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "UserCfg.opt")
        with open(p, "w", newline="") as f:
            f.write(CFG)
        backup, _ = usercfg.write_rotations(p, {1: (0, -88, 0)})
        self.assertTrue(os.path.exists(backup))
        self.assertAlmostEqual(usercfg.load(p)[1].triple[1], -88.0)
        with open(backup, newline="") as f:
            self.assertEqual(f.read(), CFG)


class ScanTests(unittest.TestCase):
    def test_find_int_and_float_pairs(self):
        mem = bytes(fake_memory())
        c0 = memscan.find_candidates(mem, 3840, 0, [(0, 91.400002, -0.6)])
        self.assertEqual(c0, [(1000, 1024)])
        c1 = memscan.find_candidates(mem, -3840, 0, [(-2.9, -84.5, 0.0)])
        self.assertEqual(c1, [(2000, 2016)])

    def test_alternate_triple(self):
        mem = bytes(fake_memory())
        # cfg is stale but the last live value matches
        c = memscan.find_candidates(mem, 3840, 0, [(0, 80, 0), (0, 91.4, -0.6)])
        self.assertEqual(c, [(1000, 1024)])

    def test_exact_triple(self):
        mem = bytes(fake_memory())
        self.assertEqual(memscan.find_triple_exact(mem, (0.0, 91.400002, -0.6)), [1024])
        self.assertEqual(memscan.find_triple_exact(mem, (0, 0, 0)), [])

    def test_plausible(self):
        self.assertTrue(memscan.plausible((0, 91, -1)))
        self.assertFalse(memscan.plausible((0, float("nan"), 0)))
        self.assertFalse(memscan.plausible((0, 1e9, 0)))


class TunerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cfg = os.path.join(self.dir, "Microsoft.Limitless_8wekyb3d8bbwe", "UserCfg.opt")
        os.makedirs(os.path.dirname(self.cfg))
        with open(self.cfg, "w", newline="") as f:
            f.write(CFG)
        self.link = FakeLink()
        self.t = core.Tuner(link=self.link, ddir=self.dir)
        self.t.load_cfg(self.cfg)
        self._orig = memscan.find_pid
        memscan.find_pid = lambda names: (1234, "FlightSimulator2024.exe")
        self.t.attach()

    def tearDown(self):
        memscan.find_pid = self._orig

    def test_attach_links_both(self):
        self.assertTrue(all(v.linked for v in self.t.views), self.t.status)
        self.assertIn("2/2", self.t.status)

    def test_nudge_writes_live(self):
        self.t.select(idx=0)
        self.t.set_step(0.5)
        self.t.nudge("lateral", +1)
        self.assertAlmostEqual(self.link.read_triple(1024)[1], 91.9, places=3)
        self.t.nudge("vertical", -1, mult=10)
        self.assertAlmostEqual(self.link.read_triple(1024)[0], -5.0, places=3)
        self.assertIn("Window 1", self.t.event[0])

    def test_limits(self):
        self.t.set_value(0, "vertical", 500)
        self.assertEqual(self.link.read_triple(1024)[0], 90.0)

    def test_mirror_and_revert(self):
        self.t.set_triple(0, (1.5, 88.0, 0.5))
        self.t.mirror(0)
        self.assertEqual([round(x, 3) for x in self.link.read_triple(2016)], [1.5, -88.0, -0.5])
        self.t.revert(1)
        self.assertAlmostEqual(self.link.read_triple(2016)[1], -84.5, places=3)

    def test_lost_link_when_memory_garbage(self):
        struct.pack_into("<fff", self.link.mem, 1024, float("nan"), 1e30, 0)
        self.t.set_value(0, "lateral", 90)
        self.assertFalse(self.t.view(0).linked)
        self.assertIn("lost", self.t.status)

    def test_save_refuses_while_running(self):
        with self.assertRaises(RuntimeError):
            self.t.save_to_cfg()
        memscan.find_pid = lambda names: None
        self.t.set_value(1, "lateral", -86.25)
        self.t.save_to_cfg()
        self.assertAlmostEqual(usercfg.load(self.cfg)[1].triple[1], -86.25)

    def test_presets(self):
        self.t.set_value(0, "lateral", 90)
        self.t.save_preset("seat fwd")
        self.t.set_value(0, "lateral", 70)
        self.t.apply_preset("seat fwd")
        self.assertAlmostEqual(self.link.read_triple(1024)[1], 90.0, places=3)
        t2 = core.Tuner(link=FakeLink(), ddir=self.dir)
        self.assertIn("seat fwd", t2.presets)

    def test_web_remote(self):
        srv = webremote.RemoteServer(self.t, "127.0.0.1", 0)
        self.assertTrue(srv.start())
        port = srv.httpd.server_address[1]
        try:
            html = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
            self.assertIn("MSFS View Tuner", html)
            st = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state"))
            self.assertEqual(len(st["windows"]), 2)
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/nudge", method="POST",
                                         data=json.dumps({"idx": 1, "axis": "lateral", "dir": 1}).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req).read()
            self.assertAlmostEqual(self.link.read_triple(2016)[1], -84.4, places=3)
            bad = urllib.request.Request(f"http://127.0.0.1:{port}/api/nudge", method="POST",
                                         data=b'{"idx":1,"axis":"zzz"}')
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(bad)
        finally:
            srv.stop()

    def test_thread_safety(self):
        def hammer():
            for _ in range(200):
                self.t.nudge("lateral", 1, idx=0)
        ths = [threading.Thread(target=hammer) for _ in range(4)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        self.assertAlmostEqual(self.t.view(0).values[1], 91.4 + 800 * 0.1, places=2)


def struct_mem(windows, gap_pad=4):
    """Fake sim memory with one struct per window, all with the same layout:
    PosX PosY | ResW ResH | FsW FsH | <pad zeros> | vertical lateral roll | <zeros>"""
    mem = bytearray(os.urandom(256))
    addrs = []
    for posx, posy, res, fs, tri in windows:
        mem += struct.pack("<ii", posx, posy) + struct.pack("<ii", *res) + struct.pack("<ii", *fs)
        mem += b"\0" * gap_pad
        addrs.append(len(mem))
        mem += struct.pack("<fff", *tri) + b"\0" * 40
        mem += os.urandom(64)
    return bytes(mem), addrs


class BufferMem:
    def __init__(self, buf):
        self.buf = buf

    def search(self, patterns):
        out = {}
        for p in patterns:
            out[p] = [i for i in memscan._iter_find(self.buf, p) if i % 4 == 0]
        return out

    def read(self, addr, n):
        return self.buf[addr:addr + n] if 0 <= addr < len(self.buf) else None


class LocatorTests(unittest.TestCase):
    def target(self, idx, posx, posy, res, fs, tri):
        return {"idx": idx, "pos": (posx, posy), "res": res, "fsres": fs, "triples": [tri]}

    def test_zero_window_found_through_layout_not_zeros(self):
        # the user's case: Window 1 at 0,0 with a distinctive lateral; Window 2 all zeros
        buf, addrs = struct_mem([(0, 0, (3440, 1440), (3440, 1440), (0, 51.51, 0)),
                                 (3440, 0, (1920, 1080), (1920, 1080), (0, 0, 0))])
        m = BufferMem(buf)
        res, layout = memscan.Locator(m.search, m.read).run([
            self.target(0, 0, 0, (3440, 1440), (3440, 1440), (0, 51.509998, 0)),
            self.target(1, 3440, 0, (1920, 1080), (1920, 1080), (0, 0, 0))])
        self.assertEqual(res[0], [addrs[0]])
        self.assertEqual(res[1], [addrs[1]])          # not 4 bytes early, where the old code landed
        self.assertTrue(layout["size"])

        # layout remembered: a later session where every window is zero still links correctly
        buf2, addrs2 = struct_mem([(0, 0, (3440, 1440), (3440, 1440), (0, 0, 0)),
                                   (3440, 0, (1920, 1080), (1920, 1080), (0, 0, 0))])
        m2 = BufferMem(buf2)
        res2, _ = memscan.Locator(m2.search, m2.read).run([
            self.target(1, 3440, 0, (1920, 1080), (1920, 1080), (0, 0, 0))], layout)
        self.assertEqual(res2[1], [addrs2[1]])

    def test_tool_restarted_while_sim_kept_running(self):
        """UserCfg.opt still has old angles; the sim has newer ones written live before the restart."""
        buf, addrs = struct_mem([(0, 0, (3440, 1440), (3440, 1440), (0, 55.25, 0)),          # live values
                                 (3440, 0, (1920, 1080), (1920, 1080), (1.5, -60.0, 0.25))])
        m = BufferMem(buf)
        res, layout = memscan.Locator(m.search, m.read).run([
            dict(self.target(0, 0, 0, (3440, 1440), (3440, 1440), (0, 51.509998, 0)), extra=[(0, 55.25, 0)]),
            dict(self.target(1, 3440, 0, (1920, 1080), (1920, 1080), (0, 0, 0)), extra=[(1.5, -60.0, 0.25)])])
        self.assertEqual(res[0], [addrs[0]])   # found through the live values
        self.assertEqual(res[1], [addrs[1]])   # live values accepted: they fit the learned layout

    def test_stale_wrong_live_values_rejected(self):
        """Live values remembered from the old wrong link (4 bytes early) must not be trusted again."""
        buf, addrs = struct_mem([(0, 0, (3440, 1440), (3440, 1440), (0, 51.51, 0)),
                                 (3440, 0, (1920, 1080), (1920, 1080), (-20.0, 35.0, 0.0))], gap_pad=8)
        # what the old link wrote: our "vertical" went 4 bytes early, lateral->pitch, roll->yaw
        wrong = (0.0, -20.0, 35.0)
        mem = bytearray(buf)
        struct.pack_into("<f", mem, addrs[1] - 4, 0.0)
        m = BufferMem(bytes(mem))
        res, _ = memscan.Locator(m.search, m.read).run([
            self.target(0, 0, 0, (3440, 1440), (3440, 1440), (0, 51.509998, 0)),
            dict(self.target(1, 3440, 0, (1920, 1080), (1920, 1080), (0, 0, 0)), extra=[wrong])])
        self.assertEqual(res[1], [addrs[1]])   # the real block, not addrs[1] - 4

    def test_old_gap_scan_would_have_mislinked(self):
        buf, addrs = struct_mem([(3440, 0, (1920, 1080), (1920, 1080), (0, 0, 0))])
        c = memscan.find_candidates(buf, 3440, 0, [(0, 0, 0)])
        self.assertNotEqual(c[0][1], addrs[0])         # documents the bug this replaces

    def test_zero_window_left_unlinked_when_unsure(self):
        # no distinctive window to learn the layout from: don't guess
        buf, _ = struct_mem([(3440, 0, (1920, 1080), (1920, 1080), (0, 0, 0))])
        m = BufferMem(buf)
        res, layout = memscan.Locator(m.search, m.read).run([
            self.target(1, 3440, 0, (1920, 1080), (1920, 1080), (0, 0, 0))])
        self.assertEqual(res[1], [])

    def test_two_identical_zero_windows_not_cross_linked(self):
        buf, addrs = struct_mem([(0, 0, (3440, 1440), (3440, 1440), (0, 51.51, 0)),
                                 (3440, 0, (1920, 1080), (1920, 1080), (0, 0, 0)),
                                 (-1920, 0, (1920, 1080), (1920, 1080), (0, 0, 0))])
        m = BufferMem(buf)
        res, _ = memscan.Locator(m.search, m.read).run([
            self.target(0, 0, 0, (3440, 1440), (3440, 1440), (0, 51.509998, 0)),
            self.target(1, 3440, 0, (1920, 1080), (1920, 1080), (0, 0, 0)),
            self.target(2, -1920, 0, (1920, 1080), (1920, 1080), (0, 0, 0))])
        # same-size windows can't be told apart by size alone: neither may grab the other's block
        for idx, a in ((1, addrs[1]), (2, addrs[2])):
            self.assertIn(res[idx], ([], [a]))


class PhantomWindowTests(unittest.TestCase):
    def test_leftover_window_is_hidden(self):
        d = tempfile.mkdtemp()
        cfg = os.path.join(d, "Microsoft.Limitless_8wekyb3d8bbwe", "UserCfg.opt")
        os.makedirs(os.path.dirname(cfg))
        extra = ("\tWindowCustom2.PosX 7680\r\n\tWindowCustom2.PosY 0\r\n"
                 "\tWindowCustom2.CameraDegRotationAdd 0.000000 45.000000 0.000000\r\n"
                 "\tWindowCustom3.WindowActive 0\r\n")
        with open(cfg, "w", newline="") as f:
            f.write(CFG.replace("}\r\n", extra + "}\r\n"))
        t = core.Tuner(link=FakeLink(), ddir=d)
        t.load_cfg(cfg)
        self.assertEqual([v.idx for v in t.views], [0, 1, 2])   # stub WindowCustom3 ignored
        orig = memscan.find_pid
        memscan.find_pid = lambda names: (1, "FlightSimulator2024.exe")
        try:
            t.attach()
        finally:
            memscan.find_pid = orig
        self.assertEqual([v.idx for v in t.views], [0, 1])       # WindowCustom2 not in the sim -> hidden
        self.assertIn(2, [v.idx for v in t.hidden])
        self.assertNotIn("not found", t.status)
        t.select(delta=1); t.select(delta=1)
        self.assertIn(t.selected_idx(), (0, 1))


class MiscTests(unittest.TestCase):
    def test_hotkeys(self):
        self.assertEqual(win32.parse_hotkey("ctrl+alt+num4"), (0x3, 0x64))
        self.assertEqual(win32.parse_hotkey("ctrl+alt+num+"), (0x3, 0x6B))
        self.assertEqual(win32.parse_hotkey("ctrl+alt+num-"), (0x3, 0x6D))
        self.assertEqual(win32.parse_hotkey("ctrl+alt+num."), (0x3, 0x6E))
        self.assertEqual(win32.parse_hotkey("shift+f9"), (0x4, 0x78))
        with self.assertRaises(ValueError):
            win32.parse_hotkey("ctrl+alt")

    def test_zoom(self):
        # 100 mm tall picture 100 mm away covers 2*atan(0.5) = 53.13° vertically
        z = geometry.zoom(100, 200, 100)
        self.assertAlmostEqual(z.vfov, 53.130, places=2)
        self.assertAlmostEqual(z.vfov_rad, math.radians(53.130), places=4)
        self.assertAlmostEqual(z.centre_hfov, 90.0, places=6)
        self.assertIsNone(z.side_scale)
        # slider estimate round-trips and runs the right way (more zoom = narrower)
        for zoom in (0, 12.5, 50, 77, 100):
            self.assertAlmostEqual(geometry.msfs_zoom_for_vfov(geometry.vfov_for_msfs_zoom(zoom))[0], zoom, places=6)
        self.assertGreater(geometry.msfs_zoom_for_vfov(25)[0], geometry.msfs_zoom_for_vfov(45)[0])
        # 50 is the community-measured default: 78° across a 16:9 window
        self.assertAlmostEqual(geometry.hfov_from_vfov(geometry.vfov_for_msfs_zoom(50), 16 / 9), 78.0, places=6)
        self.assertEqual(geometry.msfs_zoom_for_vfov(100), (0.0, True))
        self.assertEqual(geometry.msfs_zoom_for_vfov(5), (100.0, True))

    def test_zoom_side_screens(self):
        # flat identical screens at the same distance cover a bit less vertically (further away): smaller
        z = geometry.zoom(800, 600, 340, 600, 340, 0, 0)
        self.assertLess(z.side_scale, 1.0)
        # wrapping the side screens in brings them closer, so they get nearer life-size
        self.assertGreater(geometry.zoom(800, 600, 340, 600, 340, 60, 0).side_scale, z.side_scale)
        with self.assertRaises(ValueError):
            geometry.zoom(800, 600, 0)

    def test_geometry(self):
        # flat wall of three screens, eye 100 from a 200-wide centre: centre covers 90°
        r = geometry.wrap(100, 200, 200, 0)
        self.assertAlmostEqual(r.centre_fov, 90.0, places=3)
        # regular octagon with the eye at its centre: every screen covers 45°, side centre at 45°
        import math
        a = 100 / math.tan(math.radians(22.5))
        r = geometry.wrap(a, 200, 200, 45)
        self.assertAlmostEqual(r.centre_fov, 45.0, places=3)
        self.assertAlmostEqual(r.side_direction, 45.0, places=3)
        self.assertAlmostEqual(r.side_fov, 45.0, places=3)
        with self.assertRaises(ValueError):
            geometry.wrap(50, 200, 400, 120)


if __name__ == "__main__":
    unittest.main()
