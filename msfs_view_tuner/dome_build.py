"""Compile the calibration dome package with the MSFS SDK's package tool.

MSFS creates objects from a hand-made package but only draws models that went through the
SDK's package tool. So when the MSFS 2024 SDK is installed, we lay out a normal SDK project,
run fspackagetool.exe on it and install what it produces into Community.
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
from xml.sax.saxutils import escape

from . import __version__
from .dome import (DEFAULT_RADIUS, PACKAGE_NAME, TITLE, TITLE_MARKER, TITLE_MIRRORED, Mesh,
                   _simobject, write_layout)

SIMOBJECTS = (("MVT_CalDome", TITLE, False), ("MVT_CalDome_Mirrored", TITLE_MIRRORED, True),
              ("MVT_TestMarker", TITLE_MARKER, None))

PACKAGE_XML = """<?xml version="1.0" encoding="utf-8"?>
<AssetPackage Name="{name}" Version="{version}">
  <ItemSettings>
    <ContentType>MISC</ContentType>
    <Title>{title}</Title>
    <Manufacturer>MSFS View Tuner</Manufacturer>
    <Creator>MSFS View Tuner</Creator>
  </ItemSettings>
  <Flags>
    <VisibleInStore>false</VisibleInStore>
    <CanBeReferenced>false</CanBeReferenced>
  </Flags>
  <AssetGroups>
{groups}
  </AssetGroups>
</AssetPackage>
"""

GROUP_XML = """    <AssetGroup Name="{folder}">
      <Type>SimObject</Type>
      <Flags>
        <FSXCompatibility>false</FSXCompatibility>
      </Flags>
      <AssetDir>PackageSources\\SimObjects\\Misc\\{folder}\\</AssetDir>
      <OutputDir>SimObjects\\Misc\\{folder}\\</OutputDir>
    </AssetGroup>"""

PROJECT_XML = """<?xml version="1.0" encoding="utf-8"?>
<Project Version="2" Name="{name}" FolderName="Packages">
  <OutputDirectory>.</OutputDirectory>
  <TemporaryOutputDirectory>_PackageInt</TemporaryOutputDirectory>
  <Packages>
    <Package>PackageDefinitions\\{name}.xml</Package>
  </Packages>
</Project>
"""


def find_package_tool(extra_paths=()):
    """Path of fspackagetool.exe from the MSFS 2024 SDK (2020 SDK as a fallback), or None."""
    roots = []
    for env in ("MSFS2024_SDK", "MSFS_SDK"):
        if os.environ.get(env):
            roots.append(os.environ[env])
    for p in extra_paths:  # ...\MSFS 2024 SDK\SimConnect SDK\lib\SimConnect.dll -> SDK root
        if p:
            roots.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(p)))))
    roots += [r"C:\MSFS 2024 SDK", r"D:\MSFS 2024 SDK", r"C:\MSFS SDK", r"D:\MSFS SDK"]
    for r in roots:
        exe = os.path.join(r, "Tools", "bin", "fspackagetool.exe")
        if os.path.isfile(exe):
            return exe
    return None


def build_sources(project_dir, radius=DEFAULT_RADIUS):
    """Write an SDK package project. Returns the path of the project xml."""
    if os.path.isdir(project_dir):
        shutil.rmtree(project_dir)
    src = os.path.join(project_dir, "PackageSources")
    groups = []
    for folder, title, mirror in SIMOBJECTS:
        if mirror is None:
            marker = Mesh()
            marker.box("marker", 4.0)
            _simobject(src, folder, title, radius, mirror=False, mesh=marker)
        else:
            _simobject(src, folder, title, radius, mirror=mirror)
        groups.append(GROUP_XML.format(folder=folder))
    defs = os.path.join(project_dir, "PackageDefinitions")
    os.makedirs(defs, exist_ok=True)
    version = __version__ if __version__.count(".") == 2 else "0.1.0"
    with open(os.path.join(defs, f"{PACKAGE_NAME}.xml"), "w", encoding="utf-8") as f:
        f.write(PACKAGE_XML.format(name=PACKAGE_NAME, version=version,
                                   title=escape("MSFS View Tuner - calibration dome"), groups="\n".join(groups)))
    project = os.path.join(project_dir, f"{PACKAGE_NAME}-project.xml")
    with open(project, "w", encoding="utf-8") as f:
        f.write(PROJECT_XML.format(name=PACKAGE_NAME))
    return project


def compile_package(tool, project, timeout=900, sim_running=None, progress=None, settle=600, poll=2.0):
    """Run fspackagetool, then wait for the build to finish.

    MSFS 2024's tool hands the work to a background copy of the sim and can return before that copy
    has written everything, so after it exits we keep watching the output folder until the package is
    complete, or the background sim has gone and nothing more is coming (or `settle` seconds pass).
    """
    """Run fspackagetool on the project. Returns (ok, output_package_dir, log_text)."""
    project_dir = os.path.dirname(project)
    out_pkg = os.path.join(project_dir, "Packages", PACKAGE_NAME)
    if os.path.isdir(out_pkg):
        shutil.rmtree(out_pkg)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run([tool, project, "-nopause", "-rebuild"], cwd=project_dir, capture_output=True,
                           text=True, errors="replace", timeout=timeout, creationflags=flags)
        log, code = (r.stdout or "") + (r.stderr or ""), r.returncode
    except subprocess.TimeoutExpired as e:
        return False, out_pkg, f"fspackagetool timed out after {timeout} s\n{e.stdout or ''}"
    except OSError as e:
        return False, out_pkg, f"Couldn't run fspackagetool: {e}"
    for extra in glob.glob(os.path.join(project_dir, "**", "*.log"), recursive=True)[:5]:
        try:
            with open(extra, encoding="utf-8", errors="replace") as f:
                log += f"\n----- {os.path.relpath(extra, project_dir)} -----\n" + f.read()[-20000:]
        except OSError:
            pass
    import time
    start = time.monotonic()
    quiet_since = None
    ok, why = check_output(out_pkg)
    while not ok and code == 0 and time.monotonic() - start < settle:
        busy = bool(sim_running and sim_running())
        if busy:
            quiet_since = None
        elif quiet_since is None:
            quiet_since = time.monotonic()
        elif time.monotonic() - quiet_since > 90:
            break  # the background sim is gone and the output stopped changing
        if progress:
            progress(f"The package tool is still building in the background ({int(time.monotonic() - start)} s)…")
        time.sleep(poll)
        ok, why = check_output(out_pkg)
    if code != 0:
        ok, why = False, f"fspackagetool exit code {code}"
    if ok and not os.path.isfile(os.path.join(out_pkg, "layout.json")):
        # MSFS 2024's tool doesn't always write layout.json; the sim needs it to load the package
        write_layout(out_pkg)
        why += "; layout.json generated"
    return ok, out_pkg, f"exit code {code}\nresult: {why}\n{log}"


def compiled_models(out_pkg):
    return glob.glob(os.path.join(out_pkg, "SimObjects", "*", "*", "model", "*.gltf"))


def check_output(out_pkg):
    """(ok, reason): the build produced a manifest and SDK-compiled models for every object."""
    if not os.path.isfile(os.path.join(out_pkg, "manifest.json")):
        return False, "no manifest.json in the output"
    models = compiled_models(out_pkg)
    if len(models) < len(SIMOBJECTS):
        return False, f"only {len(models)} of {len(SIMOBJECTS)} models in the output"
    for m in models:
        try:
            with open(m, encoding="utf-8", errors="replace") as f:
                if "ASOBO_asset_optimized" not in f.read():
                    return False, f"{os.path.relpath(m, out_pkg)} was not compiled"
        except OSError as e:
            return False, str(e)
    return True, f"{len(models)} compiled models"


def install_compiled(out_pkg, community_dir):
    dest = os.path.join(community_dir, PACKAGE_NAME)
    if os.path.isdir(dest):
        shutil.rmtree(dest)
    shutil.copytree(out_pkg, dest)
    return dest, sum(len(fs) for _, _, fs in os.walk(dest))
