import json
import math
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from msfs_view_tuner import dome, simconnect  # noqa: E402


class DomeGeometryTests(unittest.TestCase):
    def test_direction_axes(self):
        f = dome.direction(0, 0)
        self.assertAlmostEqual(f[2], 1.0)                 # straight ahead = +Z
        r = dome.direction(90, 0)
        self.assertAlmostEqual(r[0], -1.0)                # right = -X (glTF convention)
        self.assertAlmostEqual(dome.direction(90, 0, mirror=True)[0], 1.0)
        self.assertAlmostEqual(dome.direction(0, 90)[1], 1.0)

    def test_mesh_on_sphere(self):
        m = dome.build_mesh(100)
        for cls in ("minor", "major", "key", "horizon", "label"):
            self.assertIn(cls, m.parts)
        pos = m.parts["horizon"][0]
        for p in pos[::50]:
            self.assertAlmostEqual(math.sqrt(sum(c * c for c in p)), 100.0, delta=0.2)
            self.assertAlmostEqual(p[1], 0.0, delta=0.2)   # the horizon ring is level

    def test_line_width_is_angular(self):
        m = dome.build_mesh(200)
        pos = m.parts["horizon"][0]
        width = math.dist(pos[0], pos[1])
        self.assertAlmostEqual(math.degrees(width / 200), dome.WIDTHS["horizon"], delta=0.01)

    def test_package(self):
        d = tempfile.mkdtemp()
        pkg = os.path.join(d, dome.PACKAGE_NAME)
        dome.build_package(pkg, 120)
        layout = json.load(open(os.path.join(pkg, "layout.json")))
        paths = {e["path"] for e in layout["content"]}
        self.assertIn("SimObjects/Misc/MVT_CalDome/sim.cfg", paths)
        self.assertIn("SimObjects/Misc/MVT_CalDome_Mirrored/model/mvt_caldome.gltf", paths)
        for e in layout["content"]:
            self.assertEqual(e["size"], os.path.getsize(os.path.join(pkg, e["path"])))
        sim = open(os.path.join(pkg, "SimObjects/Misc/MVT_CalDome/sim.cfg")).read()
        self.assertIn("title=MVT Calibration Dome\n", sim)
        self.assertIn("category=StaticObject", sim)
        g = json.load(open(os.path.join(pkg, "SimObjects/Misc/MVT_CalDome/model/mvt_caldome.gltf")))
        binsize = os.path.getsize(os.path.join(pkg, "SimObjects/Misc/MVT_CalDome/model/mvt_caldome.bin"))
        self.assertEqual(g["buffers"][0]["byteLength"], binsize)
        self.assertTrue(dome.is_installed(d))

    def test_community_from_usercfg(self):
        txt = 'Version 61\n{Video\n}\nInstalledPackagesPath "D:\\MSFS2024"\n'
        self.assertEqual(dome.community_from_usercfg(txt), os.path.join("D:\\MSFS2024", "Community"))
        self.assertIsNone(dome.community_from_usercfg("nothing here"))


class SimConnectMathTests(unittest.TestCase):
    def test_offset_north_heading(self):
        lat, lon, alt = simconnect.offset_position(45.0, -75.0, 300.0, 0.0, 100.0, 0.0, 3.048)
        self.assertAlmostEqual((lat - 45.0) * math.pi / 180 * simconnect.EARTH_R, 100.0, places=3)
        self.assertAlmostEqual(lon, -75.0)
        self.assertAlmostEqual(alt, 310.0)

    def test_offset_east_heading_right_is_south(self):
        lat, lon, _ = simconnect.offset_position(45.0, -75.0, 0, 90.0, 0.0, 10.0, 0.0)
        self.assertLess(lat, 45.0)          # facing east, your right is south
        self.assertAlmostEqual(lon, -75.0, places=6)

    def test_distance(self):
        a = (45.0, -75.0, 0.0)
        b = simconnect.offset_position(*a, 30.0, 3.0, 4.0, 0.0)
        self.assertAlmostEqual(simconnect.distance_m(a, b), 5.0, places=2)

    def test_camera_world_interpretation(self):
        pose = (45.3, -75.7, 300.0, 0, 0, 90)
        # lat/lon in degrees, altitude in metres
        self.assertEqual(tuple(round(v, 4) for v in simconnect.interpret_camera_world((45.3001, -75.7001, 94.0), pose)),
                         (45.3001, -75.7001, round(94.0 / 0.3048, 4)))
        # swapped order, radians, feet
        got = simconnect.interpret_camera_world((math.radians(-75.7), math.radians(45.3), 310.0), pose)
        self.assertAlmostEqual(got[0], 45.3, places=6)
        self.assertAlmostEqual(got[1], -75.7, places=6)
        self.assertAlmostEqual(got[2], 310.0)
        # outside view, far from the aircraft
        self.assertIsNone(simconnect.interpret_camera_world((45.5, -75.7, 300), pose))

    def test_parse_camera(self):
        payload = struct.pack("<3dII3d3fIId", 45.0, -75.0, 100.0, 2, 0, 0, 0, 0, 1.0, 2.0, 3.0, 2, 0, math.radians(60))
        x, y, z, fov = simconnect.parse_camera(payload)
        self.assertEqual((x, y, z), (45.0, -75.0, 100.0))
        self.assertAlmostEqual(fov, 60.0)
        self.assertIsNone(simconnect.parse_camera(b"short"))


if __name__ == "__main__":
    unittest.main()
