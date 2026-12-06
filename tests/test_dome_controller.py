import os
import struct
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from msfs_view_tuner import simconnect as sc  # noqa: E402


class FakeSC:
    """Stands in for the ctypes SimConnect wrapper: answers like the sim would."""
    has_camera = True

    def __init__(self, dll):
        self.q = []
        self.objects = {}
        self.spawned = []
        self.pose = (45.0, -75.0, 300.0, -1.0, 0.5, 90.0)

    def open(self, name="x"):
        return True

    def close(self):
        pass

    def define_pose(self):
        pass

    def _data(self, req, obj, vals):
        return struct.pack("<7I", req, obj, 1, 0, 1, 1, 6) + struct.pack("<6d", *vals)

    def request_pose(self, req, obj, period):
        vals = self.pose if obj == 0 else self.objects[obj]
        self.q.append((sc.RECV_SIMOBJECT_DATA, self._data(req, obj, vals)))
        return True

    def set_pose(self, obj, pose):
        self.objects[obj] = tuple(pose)
        return True

    def spawn(self, title, pose, req=sc.REQ_SPAWN):
        oid = 100 + len(self.spawned)
        self.spawned.append((title, pose))
        self.objects[oid] = tuple(pose)
        self.q.append((sc.RECV_ASSIGNED_OBJECT_ID, struct.pack("<2I", req, oid)))
        return True

    def remove(self, obj):
        self.objects.pop(obj, None)
        return True

    def camera_get(self):
        # camera 1 m above and a little north of the aircraft, altitude in metres
        payload = struct.pack("<3dII3d3fIId", 45.00001, -75.0, (300.0 + 3.28) * 0.3048, 2, 0, 0, 0, 0,
                              0, 0, 90, 2, 0, 1.0)
        self.q.append((41, payload))
        return True

    def messages(self):
        while self.q:
            yield self.q.pop(0)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.saved = (sc.IS_WINDOWS, sc.load_dll, sc.SimConnect)
        sc.IS_WINDOWS = True
        sc.load_dll = lambda extra=None: (object(), "C:/fake/SimConnect.dll", True)
        self.fakes = []

        def make(dll):
            f = FakeSC(dll)
            self.fakes.append(f)
            return f
        sc.SimConnect = make
        self.settings = {"source": "camera", "orientation": "aircraft", "mirrored": False, "follow": True}
        self.c = sc.DomeController(self.settings)
        self.c.start()
        self._wait(lambda: self.c.connected)

    def tearDown(self):
        self.c.stop()
        self.c.join(2)
        sc.IS_WINDOWS, sc.load_dll, sc.SimConnect = self.saved

    def _wait(self, cond, t=3.0):
        end = time.time() + t
        while time.time() < end and not cond():
            time.sleep(0.02)
        self.assertTrue(cond(), self.c.status)

    def test_show_places_dome_at_camera(self):
        self.c.toggle()
        self._wait(lambda: self.c.visible)
        title, pose = self.fakes[0].spawned[0]
        self.assertEqual(title, "MVT Calibration Dome")
        self.assertAlmostEqual(pose[0], 45.00001, places=6)
        self.assertAlmostEqual(pose[2], 303.28, places=1)      # camera altitude, converted from metres
        self.assertEqual(pose[3:], (-1.0, 0.5, 90.0))          # aircraft attitude
        self.assertIn("cockpit camera", self.c.status)
        self.assertIsNone(self.c.pending_since)

    def test_hide_and_mirror(self):
        self.c.toggle()
        self._wait(lambda: self.c.visible)
        self.settings["mirrored"] = True
        self.c.command("replace", True)
        self._wait(lambda: len(self.fakes[0].spawned) == 2)
        self.assertEqual(self.fakes[0].spawned[1][0], "MVT Calibration Dome Mirrored")
        self.c.toggle()
        self._wait(lambda: not self.c.visible)
        self.assertEqual(self.fakes[0].objects, {})

    def test_offsets_and_level(self):
        self.settings.update(source="aircraft", orientation="level",
                             offsets_aircraft={"forward": 10.0, "right": 0.0, "up": 2.0})
        self.c.toggle()
        self._wait(lambda: self.c.visible)
        pose = self.fakes[0].spawned[0][1]
        self.assertGreater(pose[1], -75.0)                     # heading 090: forward is east
        self.assertAlmostEqual(pose[2], 300.0 + 2.0 / 0.3048, places=3)
        self.assertEqual(pose[3:5], (0.0, 0.0))

    def test_marker_and_preview(self):
        self.settings["radius"] = 100.0
        self.c.command("marker")
        self._wait(lambda: self.c.test_obj is not None)
        title, pose = self.fakes[0].spawned[-1]
        self.assertEqual(title, "MVT Test Marker")
        self.assertGreater(pose[1], -75.0)            # heading 090: 30 m ahead is east
        self.assertEqual(pose[3:5], (0.0, 0.0))
        self.c.command("preview")
        self._wait(lambda: len(self.fakes[0].spawned) == 2)
        self.assertEqual(self.fakes[0].spawned[-1][0], "MVT Calibration Dome")
        self.assertEqual(len(self.fakes[0].objects), 1)  # the marker was removed first
        self.c.command("hide")
        self._wait(lambda: not self.fakes[0].objects)

    def test_loop_error_is_reported_not_fatal(self):
        def boom():
            raise ValueError("bad")
        self.fakes[0].camera_get = boom
        self.c.toggle()
        self._wait(lambda: "Dome error" in self.c.status)
        self.assertTrue(self.c.is_alive())
        self._wait(lambda: self.c.connected, 4)                # reconnects


if __name__ == "__main__":
    unittest.main()


class NameClashTests(unittest.TestCase):
    def test_no_thread_internals_shadowed(self):
        import threading
        t = threading.Thread()
        internal = set(vars(t)) | {n for n in dir(threading.Thread) if n.startswith("_") and not n.startswith("__")}
        own = {n for n, v in vars(sc.DomeController).items() if callable(v) and not n.startswith("__")}
        self.assertEqual(own & internal, set())
