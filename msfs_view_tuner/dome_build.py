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
                   _simobject)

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


def compile_package(tool, project, timeout=900):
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
    ok = code == 0 and os.path.isfile(os.path.join(out_pkg, "layout.json"))
    return ok, out_pkg, f"exit code {code}\n{log}"


def install_compiled(out_pkg, community_dir):
    dest = os.path.join(community_dir, PACKAGE_NAME)
    if os.path.isdir(dest):
        shutil.rmtree(dest)
    shutil.copytree(out_pkg, dest)
    return dest, sum(len(fs) for _, _, fs in os.walk(dest))
