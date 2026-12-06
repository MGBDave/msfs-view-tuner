import hashlib
import io
import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from msfs_view_tuner import updater  # noqa: E402


class VersionTests(unittest.TestCase):
    def test_compare(self):
        self.assertTrue(updater.is_newer("v0.2.0", "0.1.9"))
        self.assertTrue(updater.is_newer("v1.0", "0.9.9"))
        self.assertFalse(updater.is_newer("v0.1.0", "0.1.0"))
        self.assertFalse(updater.is_newer("garbage", "0.1.0"))
        self.assertEqual(updater.parse_version("v1.2.3-beta"), (1, 2, 3))


class RestartEnvTests(unittest.TestCase):
    def test_fresh_env_drops_pyinstaller_state(self):
        env = updater.fresh_env({"PATH": "x", "_MEIPASS2": "C:/Temp/_MEI1", "_PYI_ARCHIVE_FILE": "a",
                                 "_PYI_APPLICATION_HOME_DIR": "C:/Temp/_MEI1", "_PYI_PARENT_PROCESS_LEVEL": "1",
                                 "TCL_LIBRARY": "C:/Temp/_MEI1/_tcl_data", "TK_LIBRARY": "C:/Temp/_MEI1/_tk_data"})
        self.assertEqual(env["PATH"], "x")
        self.assertEqual(env["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        for k in ("_MEIPASS2", "_PYI_ARCHIVE_FILE", "_PYI_APPLICATION_HOME_DIR", "_PYI_PARENT_PROCESS_LEVEL",
                  "TCL_LIBRARY", "TK_LIBRARY"):
            self.assertNotIn(k, env)


class FakeUpdater(updater.Updater):
    def __init__(self, files):
        super().__init__()
        self.files = files

    def _get(self, url, accept=""):
        return self.files[url]


class InstallTests(unittest.TestCase):
    def test_exe_swap_and_checksum(self):
        d = tempfile.mkdtemp()
        exe = os.path.join(d, "MSFSViewTuner.exe")
        open(exe, "wb").write(b"old")
        new = b"new build"
        rel = {"tag": "v9.0.0", "assets": {"MSFSViewTuner.exe": {"id": 1}, "MSFSViewTuner.exe.sha256": {"id": 2}}}
        base = f"{updater.API}/repos/{updater.REPO}/releases/assets/"
        u = FakeUpdater({base + "1": new, base + "2": (hashlib.sha256(new).hexdigest() + "  x").encode()})
        old_exe = sys.executable
        try:
            sys.executable = exe
            u._install_exe(rel, None)
            self.assertEqual(open(exe, "rb").read(), new)
            self.assertEqual(open(exe + ".old", "rb").read(), b"old")
            # a bad checksum must leave the exe alone
            u.files[base + "2"] = b"0" * 64
            with self.assertRaises(updater.UpdateError):
                u._install_exe(rel, None)
            self.assertEqual(open(exe, "rb").read(), new)
        finally:
            sys.executable = old_exe

    def test_locked_old_exe_does_not_block_update(self):
        d = tempfile.mkdtemp()
        exe = os.path.join(d, "MSFSViewTuner.exe")
        open(exe, "wb").write(b"v2")
        open(exe + ".old", "wb").write(b"v1 still running")
        new = b"v3"
        rel = {"tag": "v9.0.0", "assets": {"MSFSViewTuner.exe": {"id": 1}, "MSFSViewTuner.exe.sha256": {"id": 2}}}
        base = f"{updater.API}/repos/{updater.REPO}/releases/assets/"
        u = FakeUpdater({base + "1": new, base + "2": hashlib.sha256(new).hexdigest().encode()})
        real_remove = os.remove

        def locked(p):
            if p.endswith(".old"):
                raise PermissionError(5, "Access is denied", p)
            real_remove(p)
        old_exe = sys.executable
        try:
            sys.executable = exe
            updater.os.remove = locked
            u._install_exe(rel, None)
        finally:
            updater.os.remove = real_remove
            sys.executable = old_exe
        self.assertEqual(open(exe, "rb").read(), b"v3")
        self.assertEqual(open(exe + ".old", "rb").read(), b"v1 still running")   # untouched
        moved = [f for f in os.listdir(d) if f.startswith("MSFSViewTuner.exe.old-")]
        self.assertEqual(len(moved), 1)
        self.assertEqual(updater.cleanup_old_exe(exe), 2)                       # both go once unlocked
        self.assertEqual(sorted(os.listdir(d)), ["MSFSViewTuner.exe"])

    def test_source_zip(self):
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "msfs_view_tuner"))
        open(os.path.join(root, "msfs_view_tuner", "core.py"), "w").write("old")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("MGBDave-msfs-view-tuner-abc123/msfs_view_tuner/__init__.py", '__version__ = "9.0.0"\n')
            z.writestr("MGBDave-msfs-view-tuner-abc123/msfs_view_tuner/core.py", "new")
            z.writestr("MGBDave-msfs-view-tuner-abc123/README.md", "readme")
        u = FakeUpdater({"zip": buf.getvalue()})
        orig = updater.source_root
        updater.source_root = lambda: root
        try:
            u._install_source({"tag": "v9.0.0", "zipball": "zip"}, None)
        finally:
            updater.source_root = orig
        self.assertEqual(open(os.path.join(root, "msfs_view_tuner", "core.py")).read(), "new")
        self.assertTrue(os.path.exists(os.path.join(root, "README.md")))

    def test_zip_path_traversal_rejected(self):
        root = tempfile.mkdtemp()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("x/../../evil.txt", "bad")
        u = FakeUpdater({"zip": buf.getvalue()})
        orig = updater.source_root
        updater.source_root = lambda: root
        try:
            with self.assertRaises(updater.UpdateError):
                u._install_source({"tag": "v9", "zipball": "zip"}, None)
        finally:
            updater.source_root = orig


if __name__ == "__main__":
    unittest.main()
