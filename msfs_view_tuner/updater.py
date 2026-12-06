"""Self-update from GitHub Releases.

The release workflow attaches MSFSViewTuner.exe and MSFSViewTuner.exe.sha256 to
every vX.Y.Z tag. The app compares the latest release tag with its own
version, downloads the exe, checks the SHA-256, swaps the files and restarts.

Running from source instead of the exe: a git checkout is updated with
`git pull`; a plain folder gets the release's source zip unpacked over it.

Private repo: put a fine-grained GitHub token with read-only "Contents"
access in settings.json -> "update": {"token": "..."}. Public repo: no token.
"""
from __future__ import annotations

import glob
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

from . import __version__

REPO = "MGBDave/msfs-view-tuner"
EXE_ASSET = "MSFSViewTuner.exe"
API = "https://api.github.com"


def parse_version(v: str) -> tuple:
    m = re.match(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", (v or "").strip())
    if not m:
        return (0, 0, 0)
    return tuple(int(x or 0) for x in m.groups())


def is_newer(remote: str, local: str = __version__) -> bool:
    return parse_version(remote) > parse_version(local)


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def source_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class UpdateError(Exception):
    pass


class Updater:
    def __init__(self, repo: str = REPO, token: str | None = None, timeout: float = 15):
        self.repo, self.token, self.timeout = repo, (token or "").strip() or None, timeout

    # ------------------------------------------------------------------ http
    def _req(self, url, accept="application/vnd.github+json"):
        r = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "MSFSViewTuner/" + __version__})
        if self.token and url.startswith(API):
            # unredirected: the asset download redirects to a signed storage URL that rejects extra auth
            r.add_unredirected_header("Authorization", f"Bearer {self.token}")
        return r

    def _get(self, url, accept="application/vnd.github+json") -> bytes:
        try:
            with urllib.request.urlopen(self._req(url, accept), timeout=self.timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise UpdateError("No release found (if the repo is private, add a GitHub token in settings.json "
                                  "under \"update\" → \"token\").") from e
            if e.code in (401, 403):
                raise UpdateError(f"GitHub refused the request ({e.code}). Check the update token.") from e
            raise UpdateError(f"GitHub error {e.code}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise UpdateError(f"Could not reach GitHub: {e}") from e

    # ------------------------------------------------------------------ check
    def latest(self) -> dict:
        rel = json.loads(self._get(f"{API}/repos/{self.repo}/releases/latest"))
        assets = {a["name"]: a for a in rel.get("assets", [])}
        return {"tag": rel.get("tag_name", ""), "name": rel.get("name") or rel.get("tag_name", ""),
                "notes": rel.get("body") or "", "assets": assets, "zipball": rel.get("zipball_url"),
                "url": rel.get("html_url")}

    def check(self):
        """Return the latest release dict if it is newer than this build, else None."""
        rel = self.latest()
        return rel if is_newer(rel["tag"]) else None

    # ------------------------------------------------------------------ install
    def _asset(self, rel, name) -> bytes:
        a = rel["assets"].get(name)
        if not a:
            raise UpdateError(f"Release {rel['tag']} has no {name}.")
        return self._get(f"{API}/repos/{self.repo}/releases/assets/{a['id']}", accept="application/octet-stream")

    def install(self, rel, progress=None) -> str:
        """Install `rel`. Returns a message; the caller restarts the app."""
        if frozen():
            return self._install_exe(rel, progress)
        return self._install_source(rel, progress)

    def _install_exe(self, rel, progress):
        if progress:
            progress("Downloading " + rel["tag"])
        data = self._asset(rel, EXE_ASSET)
        want = self._asset(rel, EXE_ASSET + ".sha256").decode("ascii", "replace").split()[0].lower()
        got = hashlib.sha256(data).hexdigest()
        if got != want:
            raise UpdateError("Downloaded file failed its checksum - update cancelled.")
        exe = sys.executable
        new = exe + ".new"
        with open(new, "wb") as f:
            f.write(data)
        cleanup_old_exe()
        old = exe + ".old"
        if os.path.exists(old):
            # still locked: an older copy is running from it. Leave it and use a fresh name.
            old = f"{exe}.old-{int(time.time())}"
        os.replace(exe, old)          # Windows lets a running exe be renamed, not overwritten
        try:
            os.replace(new, exe)
        except OSError:
            os.replace(old, exe)      # put the working one back
            raise
        return f"Updated to {rel['tag']}"

    def _install_source(self, rel, progress):
        root = source_root()
        if os.path.isdir(os.path.join(root, ".git")):
            if progress:
                progress("git pull")
            r = subprocess.run(["git", "-C", root, "pull", "--ff-only"], capture_output=True, text=True)
            if r.returncode:
                raise UpdateError("git pull failed: " + (r.stderr or r.stdout).strip()[:300])
            return f"Updated to {rel['tag']} (git pull)"
        if progress:
            progress("Downloading source " + rel["tag"])
        data = self._get(rel["zipball"], accept="application/vnd.github+json")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
            prefix = names[0].split("/")[0] + "/" if names else ""
            tmp = tempfile.mkdtemp(prefix="mvt-update-")
            for n in names:
                rel_path = n[len(prefix):]
                if not rel_path or rel_path.endswith("/"):
                    continue
                dest = os.path.normpath(os.path.join(tmp, rel_path))
                if not dest.startswith(tmp + os.sep):
                    raise UpdateError("Unsafe path in update archive.")
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with z.open(n) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
        if not os.path.isfile(os.path.join(tmp, "msfs_view_tuner", "__init__.py")):
            raise UpdateError("Update archive doesn't look like MSFS View Tuner.")
        for dirpath, _, files in os.walk(tmp):
            for fn in files:
                src = os.path.join(dirpath, fn)
                dest = os.path.join(root, os.path.relpath(src, tmp))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copy2(src, dest)
        shutil.rmtree(tmp, ignore_errors=True)
        return f"Updated to {rel['tag']}"


def cleanup_old_exe(exe=None):
    """Remove previous exes left behind by updates. Any still in use are skipped and retried next time."""
    exe = exe or (sys.executable if frozen() else None)
    if not exe:
        return 0
    removed = 0
    for p in glob.glob(glob.escape(exe) + ".old*"):
        try:
            os.remove(p)
            removed += 1
        except OSError:
            pass
    return removed


# Variables a PyInstaller one-file exe sets for itself. A child started with them still set thinks it
# is part of the old process and looks for its Tcl/Tk files in the old copy's temp folder, which is
# deleted as soon as the old copy exits ("Can't find a usable init.tcl").
_PYI_VARS = ("_MEIPASS2", "_PYI_APPLICATION_HOME_DIR", "_PYI_ARCHIVE_FILE", "_PYI_PARENT_PROCESS_LEVEL",
             "_PYI_SPLASH_IPC", "TCL_LIBRARY", "TK_LIBRARY")


def fresh_env(env=None):
    """Environment for starting a brand-new, independent copy of the app."""
    env = dict(os.environ if env is None else env)
    for k in _PYI_VARS:
        env.pop(k, None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"  # PyInstaller 6+: treat the child as a fresh launch
    return env


def restart(args=None):
    """Start a fresh copy of the app (same elevation) and let the caller exit."""
    if args is None:
        args = [a for a in sys.argv[1:] if a != "--after-update"] + ["--after-update"]
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    if frozen():
        subprocess.Popen([sys.executable] + args, close_fds=True, env=fresh_env(), creationflags=flags)
    else:
        subprocess.Popen([sys.executable, "-m", "msfs_view_tuner"] + args, cwd=source_root(), close_fds=True,
                         env=fresh_env(), creationflags=flags)


def selftest(marker, stage):
    """Release check: restart the exe the way the updater does and make sure the new copy can start Tk.

    parent: launches the child exactly like restart() and exits (its temp folder is then deleted).
    child:  waits for the parent to be gone, starts Tk, and writes "ok" to `marker`.
    """
    import time
    if stage == "parent":
        restart(["--selftest", marker, "child"])
        return
    time.sleep(4)
    try:
        import tkinter
        root = tkinter.Tk()
        root.destroy()
        result = "ok"
    except Exception as e:  # pragma: no cover - reported through the marker file
        result = f"fail: {e}"
    with open(marker, "w", encoding="utf-8") as f:
        f.write(result)
