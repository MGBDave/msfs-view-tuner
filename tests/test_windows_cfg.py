import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from msfs_view_tuner import core, memscan, usercfg  # noqa: E402

# Same shape as a real MSFS 2024 UserCfg.opt: main window windowed on the left screen, one render window on the
# ultrawide, and slot 1 left behind by a removed window (WindowActive 0, values reset).
REAL = (
    "Version 66\r\n{Video\r\n\tAdapter \"GPU\"\r\n\tMonitor 1\r\n\tWindowed 1\r\n\tFullscreenBorderless 1\r\n"
    "\tWindowActive 0\r\n\tResolution 1920 1009\r\n\tFullScreenResolution 1920 1080\r\n\tPosX -1920\r\n\tPosY 175\r\n"
    "\tWindowCustom0.Monitor 0\r\n\tWindowCustom0.Windowed 0\r\n\tWindowCustom0.FullscreenBorderless 1\r\n"
    "\tWindowCustom0.WindowActive 1\r\n\tWindowCustom0.Resolution 3440 1440\r\n"
    "\tWindowCustom0.FullScreenResolution 3440 1440\r\n\tWindowCustom0.PosX 0\r\n\tWindowCustom0.PosY 0\r\n"
    "\tWindowCustom0.CameraDegRotationAdd 0.000000 51.509998 0.000000\r\n"
    "\tWindowCustom1.Monitor 0\r\n\tWindowCustom1.Windowed 1\r\n\tWindowCustom1.FullscreenBorderless 0\r\n"
    "\tWindowCustom1.WindowActive 0\r\n\tWindowCustom1.Resolution 3440 1440\r\n"
    "\tWindowCustom1.FullScreenResolution 3440 1440\r\n\tWindowCustom1.PosX 0\r\n\tWindowCustom1.PosY 0\r\n"
    "\tWindowCustom1.CameraDegRotationAdd 0.000000 0.000000 0.000000\r\n"
    "\tAntiAliasing TAA\r\n\tFrameLimiter 0\r\n}\r\n{Graphics\r\n\tVersion 2.1.0\r\n\t{Texture\r\n\t\tQuality 0\r\n"
    "\t}\r\n}\r\nInstalledPackagesPath \"D:\\MSFS2024\"\r\n"
)
MONS = [  # as win32.monitors() returns them: sorted left to right, 'enum' = Windows enumeration order
    {"name": "DISPLAY2", "x": -1920, "y": 0, "w": 1920, "h": 1080, "primary": False, "enum": 1},
    {"name": "DISPLAY1", "x": 0, "y": 0, "w": 3440, "h": 1440, "primary": True, "enum": 0},
    {"name": "DISPLAY3", "x": 3440, "y": 0, "w": 1920, "h": 1080, "primary": False, "enum": 2},
]


class RealFileTests(unittest.TestCase):
    def test_parsing(self):
        wins = usercfg.parse(REAL)
        self.assertEqual([(w.idx, w.active) for w in wins], [(0, True), (1, False)])
        self.assertEqual(wins[0].resolution, "3440x1440")
        self.assertEqual(wins[0].mode, "Borderless full screen")
        main = usercfg.parse_main(REAL)
        self.assertEqual(usercfg.describe_mode(main), "Windowed")
        self.assertEqual(usercfg.parse_size(main["Resolution"]), (1920, 1009))
        self.assertEqual(main["PosX"], "-1920")

    def test_add_reuses_unused_slot(self):
        new, slot = usercfg.add_window(REAL, 2, 3440, 0, 1920, 1080, (0, 51.51, 0))
        self.assertEqual(slot, 1)
        self.assertEqual(new.count("WindowCustom1."), 9)
        self.assertIn("\tWindowCustom1.WindowActive 1\r\n", new)
        self.assertIn("\tWindowCustom1.Resolution 1920 1080\r\n", new)
        self.assertIn("\tWindowCustom1.Monitor 2\r\n", new)
        self.assertIn("\tWindowCustom1.CameraDegRotationAdd 0.000000 51.510000 0.000000\r\n", new)
        video = new.split("{Video")[1].split("\r\n}")[0]
        self.assertEqual(video.count("WindowCustom1."), 9)            # stays inside the {Video section
        self.assertNotIn("\n", new.replace("\r\n", ""))                # CRLF kept everywhere
        self.assertEqual(new.count("{Graphics"), 1)

    def test_add_new_slot_when_none_free(self):
        full, _ = usercfg.add_window(REAL, 2, 3440, 0, 1920, 1080, (0, 50, 0))
        again, slot = usercfg.add_window(full, 1, -1920, 0, 1920, 1080, (0, -50, 0))
        self.assertEqual(slot, 2)
        self.assertEqual(again.count("WindowCustom2."), 9)
        self.assertEqual([w.idx for w in usercfg.parse(again) if w.active], [0, 1, 2])

    def test_remove(self):
        out = usercfg.set_active(REAL, 0, False)
        self.assertFalse(usercfg.parse(out)[0].active)
        self.assertEqual(len(out), len(REAL))


class TunerWindowTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cfg = os.path.join(self.d, "Microsoft.Limitless_8wekyb3d8bbwe", "UserCfg.opt")
        os.makedirs(os.path.dirname(self.cfg))
        with open(self.cfg, "w", newline="") as f:
            f.write(REAL)
        self.t = core.Tuner(link=object(), ddir=self.d)
        self.t.load_cfg(self.cfg)
        self._orig = memscan.find_pid

    def tearDown(self):
        memscan.find_pid = self._orig

    def test_monitor_numbering_learned_from_file(self):
        n = self.t.monitor_numbering(MONS)
        self.assertEqual(n[0], 0)   # ultrawide = Monitor 0 (WindowCustom0)
        self.assertEqual(n[1], 1)   # left screen = Monitor 1 (main window)
        self.assertEqual(n[2], 2)   # unknown right screen gets the next free number

    def test_add_and_remove_end_to_end(self):
        memscan.find_pid = lambda names: None
        slot = self.t.add_render_window(MONS[2], (0, 51.5, 0), True, 2)
        self.assertEqual(slot, 1)
        self.assertEqual([v.idx for v in self.t.views], [0, 1])
        self.assertEqual(self.t.view(1).cfg.posx, 3440)
        self.assertTrue(any(f.endswith(".bak") for f in os.listdir(os.path.dirname(self.cfg))))
        self.t.remove_render_window(1)
        self.assertEqual([v.idx for v in self.t.views], [0])

    def test_refuses_while_sim_running(self):
        memscan.find_pid = lambda names: (1, "FlightSimulator2024.exe")
        with self.assertRaises(RuntimeError):
            self.t.add_render_window(MONS[2], (0, 50, 0))
        with self.assertRaises(RuntimeError):
            self.t.remove_render_window(0)


if __name__ == "__main__":
    unittest.main()
