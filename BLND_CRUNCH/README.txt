BLND//CRUNCH v0.2.1 - Demoscene CLI Render Launcher for Blender (Windows)
Inspired by ilisho/blender-cmd-rendering-cheatsheet
=======================================================================
v0.2.1: mascot icon (BLND_CRUNCH.ico + app window icon), mascot sprite no longer has missing body parts.

START:
1. Put the folder anywhere.
2. Double-click BLND_CRUNCH.bat - or drag .blend files onto BLND_CRUNCH.bat.
   If the app is already open, dropped files are simply added to its queue
   (a running render keeps going).
3. Nothing to install: it finds the Python bundled with Blender
   (official installer or Steam on drives C..H), or a system Python 3.
   The server runs in a minimized console window - closing it stops the app.

DRAG & DROP:
- Drag .blend files anywhere into the app window. The browser can't see full
  file paths, so the server finds the files on disk by name + size + date
  (folders you used before, Blender's recent files, Desktop, Downloads, Documents).
- Not found? The DROP ZONE window opens: a small always-on-top window that gets
  real paths from Windows. It also accepts folders (adds every .blend inside).
- Files and folders can also be dropped onto BLND_CRUNCH.bat.

FEATURES:
- MODE: SCENE DEFAULT (-a, exactly as saved in the .blend), CUSTOM RANGE
  (-s/-e/-j) or 1 FRAME (-f).
- SCENE (-S): list of all scenes in the .blend (read by PROBE).
- SAMPLES: override Cycles / EEVEE samples without opening Blender (0 = scene value).
- --factory-startup: clean start without third-party addons.
- ENGINE (-E) and FMT (-F): PNG / EXR / EXR MULTI / JPEG / FFMPEG / WEBP.
- SKIP EXISTING: frames already on disk are skipped and counted as done.
- AUTO-RESUME: restarts Blender from the last frame if it crashes (up to 3 tries).
- Progress: frame, done/total, frames left, skipped, real average per frame
  (only rendered frames count), elapsed and ETA that tick every second,
  per-frame sample progress in the bar.
- AFTER DONE: sleep / shut down the PC after a countdown (cancel button).
- COPY CMD / COPY PS / COPY BATCH CMD: ready-made commands for CMD and PowerShell.
- FLAGS: extra Blender args. Anything after "--" is passed to scripts
  (e.g. "-- --cycles-device OPTIX") and is placed at the end of the command.
- CHIPTUNE: built-in 8-bit keygen-style synth.
- BLND-CHAN: pixel mascot. Poke her.
