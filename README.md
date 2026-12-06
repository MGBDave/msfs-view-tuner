# MSFS View Tuner

Adjust MSFS Multi Window render views **live, while sitting in the aircraft**, instead of guessing values in the settings menu (where the scenery goes grey and, since Sim Update 6, the rotation fields often lock).

Built for wrap-around multi-monitor cockpits: you nudge the side views with hotkeys, a tablet or the desktop window and watch the seams line up in real time.

## What it does

- **Tooltips** on every control explain what it does and how to measure each value.
- **Add and remove render windows.** Choose a monitor and a starting angle, or remove a window. This edits `UserCfg.opt` the way the sim does (with a backup) while the sim is closed, and takes effect at the next sim start.
- **Live offsets.** Shows every extra render window from `UserCfg.opt` (`WindowCustom0` = "Window 1" in the sim) and changes its vertical, lateral and roll offsets in the running sim. The view moves on the next frame.
- **Global hotkeys** that work while the sim has focus. Hold a key to sweep smoothly.
- **On-screen readout.** A small display on the monitor being adjusted shows the window, axis and value. It never takes focus from the sim.
- **Alignment lines.** Click-through reference lines drawn across every monitor (horizontal lines, centre marks, edge marks) for checking that the horizon and runway edges run straight across bezels.
- **In-sim calibration dome.** A wireframe grid drawn inside the sim around your eye, with lines every 5° and numbers every 10°. Every render window sees it through its own camera, so you can check that lines run unbroken across the seams and land at the right angles. See *Calibration dome* below.
- **Tablet/phone remote.** A web page with big buttons, so you can tune from the seat with no keyboard. Turn on "Allow other devices on my network" in *Hotkeys and remote*.
- **Mirror.** Copies one side's settings to the opposite window, with lateral and roll negated.
- **Presets.** Saves and recalls whole layouts, for example per aircraft or per seat position.
- **Geometry helper.** Works out starting values from screen widths, eye distance and wrap angle, all in millimetres. It also works out the camera zoom that makes the picture life-size at your eye distance: the vertical field of view, the exact Developer Mode Camera Infos "Fov" value in radians, an estimate for the MSFS Camera panel zoom level, and the angles the calibration dome's lines should sit at on the screen edges. Use the dome check for ChasePlane, whose zoom number isn't given in degrees. It also warns when the side screens can't match the centre one, since all render windows share one vertical field of view.
- **Window placement.** Snaps a sim render window exactly onto a monitor (borderless) or nudges it by pixels.

## Default hotkeys (NumLock on)

| Keys | Action |
|---|---|
| Ctrl+Alt+Num4 / Num6 | Lateral − / + (turn view left/right) |
| Ctrl+Alt+Num8 / Num2 | Vertical + / − |
| Ctrl+Alt+Num7 / Num9 | Roll − / + |
| Ctrl+Alt+Num5 | Select next render window |
| Ctrl+Alt+Num+ / Num− | Bigger / smaller step (0.01° … 5°) |
| Ctrl+Alt+Num0 | Alignment lines on/off |
| Ctrl+Alt+Num1 | In-sim calibration dome on/off |
| Ctrl+Alt+Num* | Mirror selected window to the other side |
| Ctrl+Alt+Num. | Revert selected window |

Change them in `%APPDATA%\MSFSViewTuner\settings.json`, then restart the tool. Anything that sends keystrokes (StreamDeck, MobiFlight, a button box) can trigger them.

## Install and run

1. Install Python 3.10 or newer from python.org (tick "Add to PATH"). No extra packages are needed.
2. Download `MSFSViewTuner.exe` from the latest GitHub release, or run from source with `run.bat`. `build.bat` builds the exe locally. The exe asks for administrator rights at start.
3. Run it **as administrator**, because writing into the sim's memory needs it. If it isn't elevated, the tool shows a "Restart as administrator" button.

## Updates

The tool checks GitHub for a newer release a few seconds after it starts. Whenever a check finds one, from start-up or from *Check now* under *Hotkeys and remote → Updates*, it installs the update and restarts itself. The start-up check can be turned off there.

- **exe:** downloads the new `MSFSViewTuner.exe`, checks its SHA-256, swaps it in place and restarts.
- **From source:** a git clone gets `git pull`; a plain unzipped folder gets the release's source unpacked over it.
- **Private repo:** the updater needs a fine-grained GitHub token with read-only *Contents* access to this repo. Put it in `%APPDATA%\MSFSViewTuner\settings.json` under `"update": {"token": "github_pat_..."}`. If the repo is public, no token is needed.

**Making a release:** raise `__version__` in `msfs_view_tuner/__init__.py` (for example to `0.2.0`) and push to `main`. The *Release* workflow runs the tests on Windows, builds the exe and publishes release `v0.2.0`, which the updater picks up. Pushing a tag such as `v0.2.0` or running the workflow from the Actions tab works too. A version that already has a release is skipped.

## Typical session

1. In the sim, add your render windows once (Options → General → Advanced Options → Multi Window → *Add new render window*) and put each one on its monitor. Open and close that panel so the sim saves them to `UserCfg.opt`.
2. Start the tool. It finds `UserCfg.opt` (MSFS 2024 Store/Steam, MSFS 2020 Store/Steam) and attaches to the running sim automatically. Each window should show **LIVE**.
3. Load a flight, sit in the seat, press Ctrl+Alt+Num0 for the alignment lines, then nudge with the hotkeys or the tablet.
4. When it looks right, save a preset. The sim writes the live values to `UserCfg.opt` itself when it exits. To bake them in straight away, open and close Advanced Options → Multi Window once.

*Save to UserCfg.opt* in the tool only works while the sim is closed, because the running sim would overwrite the file. It makes a timestamped backup first.

## Calibration dome

The screen overlay only shows whether a line looks straight on the glass. The dome tests the views themselves: it is a real object in the sim, so each render window draws it with its own camera, exactly like the scenery.

1. On the *Calibration dome* tab, press *Install / update package*. The tool generates the model, builds the `mvt-calibration-dome` package with the MSFS 2024 SDK's package tool (`fspackagetool.exe`), and installs it in your Community folder (found from `UserCfg.opt`). The sim creates objects from an uncompiled package but doesn't draw them, so **the MSFS 2024 SDK must be installed**. If the build fails, *Open build log* shows why. Close the sim if the tool can't build while it runs. Restart the sim once so it loads the package.
2. Load a flight and park, or pause in slew mode a few hundred feet up so the ground doesn't hide the lower lines.
3. Press Ctrl+Alt+Num1 (or *Show dome*, or the tablet button). The dome is centred on your eye position.
4. Turn on the alignment lines. On the centre screen the 0/0 crossing should sit on the centre mark. If it doesn't, use *Fine position*.
5. Check the seams. A kink or step means that side view's lateral (sideways step), vertical (up/down step) or roll (tilted lines) needs adjusting. The numbers show which angle lands on each screen edge.

**Where the dome is centred:** with the MSFS 2024 `SimConnect.dll` (from the MSFS 2024 SDK), the tool asks the sim for the exact cockpit camera position. With an older `SimConnect.dll` (for example MobiFlight's copy), it centres on the aircraft's reference point, and you move it to your eye with the forward/right/up offsets. The tool looks for `SimConnect.dll` in the MSFS SDK folders, MobiFlight, and next to `MSFSViewTuner.exe`. *Find SimConnect.dll...* lets you choose one.

**If the dome says Visible but you can't see it:** press *Test marker*. If a magenta 4 m cube appears 30 m ahead, the sim draws the package and the problem is placement. Press *Preview from outside* to see the whole dome in front of you. *Open log* shows every SimConnect step. After updating the tool, press *Install / update package* again and restart the sim, because the package contents change between versions.

The first in-sim tests may turn up these issues, each of which has a setting:
- **Numbers read backwards, or negative numbers appear on the right:** tick *Mirrored*.
- **The dome sits low:** the sim may be snapping static objects to the ground. The status line says so. Use it in the air in slew mode.
- **Hidden behind buildings or terrain:** reinstall with a larger *Dome radius* (300–500 m in the air).

## How it works

Since Sim Update 6, the sim keeps each render window's rotation offset as three 32-bit floats (vertical, lateral, roll) and reads them every frame. The tool reads `WindowCustomN.PosX/PosY` and `CameraDegRotationAdd` from `UserCfg.opt`, searches the sim executable's writable memory for that PosX/PosY pair followed by a matching triple, then writes new values there. Before every write it checks that the address still holds plausible angles, and it drops the link instead of writing to memory that has moved. Found locations are cached per sim build, so later starts link instantly. **Deep scan** searches all of the sim's memory if the normal search finds nothing (slow).

Credit: the memory layout follows the approach documented by fanyqe/msfs-multiwindow-fix (MIT). This is an independent implementation.

## Limits and caveats

- The tool can only change what the sim exposes per window: the three rotation offsets. It can't set field of view per window (the sim's zoom sets that for all windows) or add lens shift.
- It depends on the sim's internal layout. A future sim update could move things. If windows stop showing LIVE, try Deep scan. If that fails too, the layout has changed.
- If a window sits at PosX 0 / PosY 0, the search falls back to matching the offset values alone. Give that window non-zero offsets first.
- Alignment lines and the readout need the sim in borderless or windowed mode. Exclusive full screen hides overlays.
- MSFS 2024 is the main target. MSFS 2020 paths and process names are included but untested.

## Files

`%APPDATA%\MSFSViewTuner\` holds `settings.json` (hotkeys, remote, overlay), `presets.json`, `session.json` (last live values) and `cache.json` (found memory locations per sim build).

Tests: `python -m unittest discover -s tests` (runs on any OS, with a simulated sim).

The icon is drawn by `tools/make_icon.py` (needs Pillow) into `msfs_view_tuner/assets/`.
