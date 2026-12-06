import os
import stat
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from msfs_view_tuner import dome, dome_build  # noqa: E402


class SdkProjectTests(unittest.TestCase):
    def test_project_layout(self):
        d = tempfile.mkdtemp()
        project = dome_build.build_sources(os.path.join(d, "proj"), 120)
        root = ET.parse(project).getroot()
        self.assertEqual(root.tag, "Project")
        self.assertEqual(root.get("Version"), "2")
        pkg_xml = os.path.join(d, "proj", root.find("Packages/Package").text.replace("\\", os.sep))
        pkg = ET.parse(pkg_xml).getroot()
        self.assertEqual(pkg.tag, "AssetPackage")
        self.assertEqual(pkg.get("Name"), dome.PACKAGE_NAME)
        self.assertEqual(pkg.find("ItemSettings/ContentType").text, "MISC")
        groups = list(pkg.iter("AssetGroup"))
        self.assertEqual([g.get("Name") for g in groups], ["MVT_CalDome", "MVT_CalDome_Mirrored", "MVT_TestMarker"])
        for g in groups:
            self.assertEqual(g.find("Type").text, "SimObject")
            asset = os.path.join(d, "proj", g.find("AssetDir").text.replace("\\", os.sep))
            self.assertTrue(os.path.isfile(os.path.join(asset, "sim.cfg")))
            self.assertTrue(os.path.isfile(os.path.join(asset, "model", "mvt_caldome.gltf")))
            self.assertTrue(g.find("OutputDir").text.startswith("SimObjects\\Misc\\"))

    @unittest.skipIf(sys.platform == "win32", "uses a shell script as a stand-in for fspackagetool")
    def test_compile_and_install_with_fake_tool(self):
        d = tempfile.mkdtemp()
        tool = os.path.join(d, "fspackagetool")
        with open(tool, "w") as f:
            # like MSFS 2024's tool: compiled models + manifest, but no layout.json
            f.write('#!/bin/sh\nfor o in MVT_CalDome MVT_CalDome_Mirrored MVT_TestMarker; do\n'
                    ' d="Packages/mvt-calibration-dome/SimObjects/Misc/$o/model"; mkdir -p "$d"\n'
                    ' echo \'{"extensionsUsed":["ASOBO_asset_optimized"]}\' > "$d/mvt_caldome.gltf"\ndone\n'
                    'echo "{}" > "Packages/mvt-calibration-dome/manifest.json"\necho "Build succeeded: $1 $2 $3"\n')
        os.chmod(tool, os.stat(tool).st_mode | stat.S_IEXEC)
        project = dome_build.build_sources(os.path.join(d, "proj"))
        ok, out_pkg, log = dome_build.compile_package(tool, project)
        self.assertTrue(ok, log)
        self.assertIn("-nopause", log)
        self.assertIn("layout.json generated", log)
        self.assertTrue(os.path.isfile(os.path.join(out_pkg, "layout.json")))
        comm = os.path.join(d, "Community")
        os.makedirs(os.path.join(comm, dome.PACKAGE_NAME, "old"))
        dest, n = dome_build.install_compiled(out_pkg, comm)
        self.assertFalse(os.path.exists(os.path.join(dest, "old")))   # old copy replaced
        self.assertTrue(os.path.isfile(os.path.join(dest, "layout.json")))

    @unittest.skipIf(sys.platform == "win32", "uses a shell script as a stand-in for fspackagetool")
    def test_waits_for_background_build(self):
        """The 2024 tool exits while its background sim is still writing the package."""
        import threading
        import time
        d = tempfile.mkdtemp()
        tool = os.path.join(d, "fspackagetool")
        with open(tool, "w") as f:
            f.write("#!/bin/sh\necho 'Attached to EXE - waiting for completion.'\n")
        os.chmod(tool, os.stat(tool).st_mode | stat.S_IEXEC)
        project = dome_build.build_sources(os.path.join(d, "proj"))
        out = os.path.join(d, "proj", "Packages", dome.PACKAGE_NAME)
        sim = {"running": True}

        def background_sim():
            time.sleep(1.0)
            for o, _, _ in dome_build.SIMOBJECTS:
                m = os.path.join(out, "SimObjects", "Misc", o, "model")
                os.makedirs(m, exist_ok=True)
                open(os.path.join(m, "mvt_caldome.gltf"), "w").write('{"extensionsUsed":["ASOBO_asset_optimized"]}')
            time.sleep(0.5)
            open(os.path.join(out, "manifest.json"), "w").write("{}")
            sim["running"] = False
        threading.Thread(target=background_sim, daemon=True).start()
        msgs = []
        ok, out_pkg, log = dome_build.compile_package(tool, project, sim_running=lambda: sim["running"],
                                                      progress=msgs.append, settle=20, poll=0.1)
        self.assertTrue(ok, log)
        self.assertTrue(msgs)
        self.assertTrue(os.path.isfile(os.path.join(out_pkg, "layout.json")))

    def test_uncompiled_output_rejected(self):
        d = tempfile.mkdtemp()
        out = os.path.join(d, "pkg")
        for o, _, _ in dome_build.SIMOBJECTS:
            os.makedirs(os.path.join(out, "SimObjects", "Misc", o, "model"))
            open(os.path.join(out, "SimObjects", "Misc", o, "model", "m.gltf"), "w").write("{}")
        open(os.path.join(out, "manifest.json"), "w").write("{}")
        ok, why = dome_build.check_output(out)
        self.assertFalse(ok)
        self.assertIn("not compiled", why)

    def test_failed_build_reported(self):
        d = tempfile.mkdtemp()
        project = dome_build.build_sources(os.path.join(d, "proj"))
        ok, _, log = dome_build.compile_package(os.path.join(d, "missing-tool.exe"), project)
        self.assertFalse(ok)
        self.assertIn("Couldn't run", log)

    def test_find_tool_from_simconnect_path(self):
        d = tempfile.mkdtemp()
        sdk = os.path.join(d, "MSFS 2024 SDK")
        os.makedirs(os.path.join(sdk, "Tools", "bin"))
        os.makedirs(os.path.join(sdk, "SimConnect SDK", "lib"))
        open(os.path.join(sdk, "Tools", "bin", "fspackagetool.exe"), "w").close()
        dll = os.path.join(sdk, "SimConnect SDK", "lib", "SimConnect.dll")
        self.assertEqual(dome_build.find_package_tool([dll]),
                         os.path.join(sdk, "Tools", "bin", "fspackagetool.exe"))


if __name__ == "__main__":
    unittest.main()
