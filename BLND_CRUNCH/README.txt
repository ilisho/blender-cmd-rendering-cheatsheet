BLND//CRUNCH v0.9.16 - Demoscene CLI Render Launcher for Blender (Windows)
Inspired by ilisho/blender-cmd-rendering-cheatsheet
=======================================================================
v0.9.16: BLND-CHAN dances while a render is running (in time with the chiptune when it plays).
v0.9.15: RECIPES: save a job's settings (no paths) and put them on any other job from its RECIPE menu;
         save the whole queue and LOAD it later. Recipes are files in the "recipes" folder (never sent to git):
         copy them to another PC to share. PREVIEW switch on a job: smaller picture, fewer samples, frames
         go to a _preview subfolder so full-quality frames are never overwritten.
         Jobs that render into the same folder say so; a red note when two jobs write the same frame files.
         Before a render continues (SKIP EXISTING, RESUME, after a crash) the last frame files are checked:
         an empty or cut-off one is kept as *.broken and rendered again instead of being skipped.
         SCRIPT (-P) takes several .py files, separated by ; - they run in that order (the + button adds one).
         SAVE GUARD: a job whose own code (EXTRA PYTHON, a SCRIPT file, a RAW command, FLAGS) holds a command
         that saves a .blend is marked in red and is NOT started, unless you press ALLOW SAVE on that job.
         The tool itself never saves a .blend.
         LAUNCH asks before replacing frames that are already on disk: OVERWRITE, KEEP THEM (switches SKIP
         EXISTING on) or CANCEL. RAW jobs can not be checked this way.
v0.9.14: IMPORT / EXPORT: the queue as text. EXPORT copies it; IMPORT reads it back (also after an AI
         assistant edited it) or reads plain Blender commands, and shows every command before adding.
         AGENT_GUIDE.md: give this file to an AI assistant so it writes jobs the tool accepts.
         A bar between the queue and the log: drag it up / down to give either more room (double-click =
         back to normal). It is remembered. BLND-CHAN shrinks in a small window instead of forcing a scrollbar.
v0.9.13: RAW jobs: no more NOT PROBED YET chip; the command line shows RUNS IN: CMD / POWERSHELL instead
         of the CMD | PS switch, and one COPY button copies the command exactly as typed.
         Slow frames (10 s or more) get a log line at 25 / 50 / 75 % of their samples.
         FILE and OUT buttons on every job open the .blend's folder (file selected) and the output folder.
         A missing output folder is created after you confirm; a path whose drive does not exist is refused.
v0.9.12: CHIPTUNE: a new, happier tune - fast chip drum'n'bass in a major key; it loops without a seam.
v0.9.11: CHIPTUNE is a real tune now: keygen-style chip drum'n'bass with glitches, made by a small
         tracker inside the page (no sound files, nothing downloaded).
v0.9.10: TELEGRAM: you can give each PC your own name for the messages (THIS PC IS CALLED), so the
         Windows computer name is not sent and you see at once which machine is writing.
         BLND-CHAN strikes one of two poses (picked at random) when you poke her, with a short glitch
         and little pink marks flying off her head, instead of jumping.
v0.9.9: New BLND_CRUNCH mark: a "C" with three strokes coming out of it (hair clip, header, icon).
v0.9.8: BLND-CHAN got moods: happy eyes when a frame is saved and when the queue is done, a fright
        (wide eyes, sweat drop, !) when a job fails, heavy eyelids while paused, she dozes off after
        3 quiet minutes and wakes up when you move the mouse, and she gets annoyed if you poke her
        4 times in a row.
        She is redrawn from new art in a finer pixel (103 x 296 instead of 42 x 119): goggles,
        vest, shorts, boots; the moods, blinking, breathing and the light wave work on the new look.
        Soft round shadow, she jumps with her whole body when poked. BLND_CRUNCH got its own mark
        (a "C" that bites three crumbs): on her hair clip and inside the cube in the header.
        New icon with her face.
v0.9.7: TELEGRAM button: a message on your phone when the render queue finishes or a job fails,
        optionally progress at 25 / 50 / 75%. Set up once per PC with your own bot key (@BotFather).
        The tool only sends: nothing is opened to the network, Telegram is not needed on the PC,
        the key stays in config.json on that PC and is never shown again or written to the log.
        Window size / place really sticks now, also with two monitors: the tool window runs in its
        own Edge profile (%LOCALAPPDATA%\BLND_CRUNCH\edge_profile), so a running Edge can no longer
        override where it opens, and the window is nudged to the exact remembered size after start.
v0.9.6: the window opens the way you left it: text size, window size, its place on the screen and
        maximized or not are remembered (in config.json, so clearing browser data does not reset them).
v0.9.5: narrow window / big text size: header buttons go to a second row instead of running off the
        edge, the Blender path field shrinks, the progress bar stays inside its panel.
        When the window is too small for everything, nothing is cut off any more: the whole window
        scrolls (down, and sideways below a minimum width); queue and log still scroll inside.
v0.9.4: text size: A- / A+ buttons at the top scale the whole window in proportion (80%..200%),
        the middle button shows the size and resets it to 100%; remembered on this PC.
v0.9.3: RAW range reading covers more cases: -s without -e (start from the command, end from the
        .blend), and the probe also fires at LAUNCH for a command saved before the update, filling
        the running bar as soon as the file is read. CONVERT TO JOB still refuses half ranges.
        A remembered range is dropped when the command or the .blend file changes.
v0.9.2: progress bar text no longer wraps out of sight (long RAW status is now "TOTAL ?" with the
        explanation in its tooltip; the text clips with ... instead of spilling into the stats row).
        When the total is unknown the bar fills with the CURRENT frame's sample progress instead of
        sitting empty (full bar = frame done, starts over on the next frame). And when a RAW command
        takes its range from the .blend, the tool now asks the file in the background (like READ FILE)
        right after you paste the command, so the bar usually gets the real total and ETA anyway.
v0.9.1: fixes on top of the first 0.9.0 build: RAW progress bar is honest (real totals from the
        command, TOTAL UNKNOWN instead of a fake 1 frame / 100%, overlapping ranges, live SMP a/b
        and TILE x/y in the bar), tiled renders no longer confuse the frame %, shell hint (PS text
        while SHELL is CMD and the other way round) with a SWITCH button, converter handles
        @' ... '@ | Set-Content scripts and refuses -s without -e, card buttons don't lose a click.
v0.9.0: CONVERT TO JOB in RAW mode - reads a CMD / PowerShell command or a small script ($variables,
        set, cd, several Blender calls) and turns every Blender call into a normal job: file, scene, engine,
        format, output, frames, -P script + args, samples / alpha / skip etc. go into fields, collection
        switches between several -a renders become STAGES, everything else stays as EXTRA PYTHON / FLAGS.
        Shows what it recognised before changing anything; loops / functions are left as RAW.
        If it can't be sure the job would do the same as the command (computed $variables, options
        after -a, a render inside if / else, relative frames) it says why and leaves the job RAW.
        RAW also warns when the text looks like a command for the other shell (PowerShell text
        while SHELL is CMD, or the other way round) and offers a SWITCH button; nothing switches by itself.
        RAW progress: a command without -s / -e / -f renders the .blend's own range, so the bar shows
        frames done with TOTAL UNKNOWN (it used to say 1 frame / 100%); overlapping ranges in one
        command are counted per render, so the bar reaches 100%. The bar also shows the live sample
        count of the current frame (SMP 256/500, and TILE 2/4 on big tiled renders).
v0.8.1: review fixes - config.json is written atomically (a power cut mid-save can no longer wipe the
        queue); RAW + CMD keeps quotes / paths with spaces; READ FILE no longer un-pauses a paused job or
        resets a custom frame range; no double start; names / paths read from a .blend can no longer
        inject code into the app window; copied PowerShell commands quote "--" and escape $; stage
        overlap warning.
v0.8.0: STAGES - split a job into frame ranges, each with its own collections ON / OFF (READ FILE
        lists the collections); all stages render in one Blender start; PAUSE / power-cut resume work
        across stages. SCRIPT (-P) + ARGS field for your own .py scripts.
v0.7.1: LOCK TO .BLEND per job (renders 100% as saved, fields greyed out with the file values, your
        values kept for when you unlock); DEFAULT -> RESET TO FILE (refills every field from the .blend);
        READ FILE no longer overwrites the output folder / scene / engine you changed.
v0.7.0: RAW / FREEHAND mode - paste any CMD or PowerShell command and the queue runs it as typed
        (progress still shown); "+ RAW JOB" button; format options box like Blender's Output panel
        (COLOR BW/RGB/RGBA, DEPTH, CODEC incl. lossy DWAA/DWAB + QUALITY, COMPRESS) showing the .blend's
        own values; AVIF format; SAMPLES / ENGINE / FMT show what the .blend has; PAUSE / ABORT now also stop Blender started from
        a script.
v0.6.1: hover tooltips on every field and button; PROBE renamed READ FILE; CMD / PS switch on the
        command preview; NAME gets "_" before the frame number automatically; RESUME stays inside the
        frame range if you changed START / END while paused; frame list preview next to START / END / STEP.
v0.6.0: live queue (jobs added/enabled during a render run after the current one); PAUSE / RESUME
        (continues from the next frame, also after closing the app); power-cut recovery (an interrupted
        job comes back PAUSED at its last saved frame); PERSISTENT DATA / NOISE THRESHOLD / DENOISE per job.
v0.5.1: the server console closes by itself ~30 s after the app window is closed - but only when
        nothing is rendering / counting down / probing / updating; no more red "connection aborted" text.
v0.5.0: self-update - the app checks GitHub on start (and via the button at the top); when a new
        version is out the button turns into "NEW vX READY -> UPDATE": one click updates and restarts.
v0.4.0: live command preview under every job; per-format options (JPEG/WEBP quality, PNG depth +
        compression, TIFF depth + codec, EXR half/full + codec); EXTRA PYTHON box per job.
v0.3.0: BLENDER picker - list of every Blender found on this PC (official installs, Steam,
        custom) with versions, plus "blender (PATH)" = runs plain `blender` exactly like in CMD;
        refresh button; copied commands then start with plain `blender`.
v0.2.2: every field (scene, engine, format, samples, output) now works in every mode - SCENE DEFAULT
        only means "frame range from the .blend"; OUT split into OUT FOLDER + NAME (frame number ####
        added automatically, final path shown next to it); TIFF format; new ALPHA checkbox
        (Film Transparent + Transparent Glass + RGBA); a save/output error stops the job instead of
        auto-resuming 3 times; local server only accepts commands from the app's own window.
v0.2.1: mascot icon (BLND_CRUNCH.ico + app window icon), mascot sprite no longer has missing body parts.

START:
1. Put the folder anywhere.
2. Double-click BLND_CRUNCH.bat - or drag .blend files onto BLND_CRUNCH.bat.
   If the app is already open, dropped files are simply added to its queue
   (a running render keeps going).
3. Nothing to install: it finds the Python bundled with Blender
   (official installer or Steam on drives C..H), or a system Python 3.
   The server runs in a minimized console window - closing it stops the app. When you close the app
   window and nothing is rendering, the server stops by itself after ~30 s (a running render keeps going).

DRAG & DROP:
- Drag .blend files anywhere into the app window. The browser can't see full
  file paths, so the server finds the files on disk by name + size + date
  (folders you used before, Blender's recent files, Desktop, Downloads, Documents).
- Not found? The DROP ZONE window opens: a small always-on-top window that gets
  real paths from Windows. It also accepts folders (adds every .blend inside).
- Files and folders can also be dropped onto BLND_CRUNCH.bat.

FEATURES:
- STAGES: "+ STAGE" under a job. Each stage = START / END + collections switched ON or OFF for it
  (render camera icon; the .blend file is not changed). Collections a stage doesn't list stay as
  saved in the .blend. READ FILE fills the collection list (shows (on) / (off) / (excluded)).
- SCRIPT (-P) + ARGS: run your own .py file before rendering; ARGS go after "--" for the script.
- LOCK TO .BLEND: one click and the job renders exactly as saved in the .blend - all fields go grey and
  show the file's values. Unlock and your own values are back. RESET TO FILE throws your changes away
  and refills every field from the .blend.
- CONVERT TO JOB (RAW jobs): turns the pasted command into normal job(s), shows a summary first.
- RAW / FREEHAND: MODE -> RAW / FREEHAND (or "+ RAW JOB" for a job without a .blend). Paste any
  command; SHELL picks PowerShell (multi-line scripts, & { ... }, $variables) or CMD. FILL FROM
  SETTINGS starts from the command the normal settings would make. No auto-resume / resume for RAW.
- LIVE QUEUE: add or enable jobs while rendering - they start after the current one.
- PAUSE: stops Blender and remembers the last finished frame (only the frame in progress is lost).
  LAUNCH / RESUME RENDER continues from the next frame. The position is saved after every frame,
  so after a power cut or crash the job shows up as PAUSED @ <frame> on the next start.
  RESET starts the job over.
- PERSISTENT / NOISE THR (+ value) / DENOISE: BLEND (shows what the .blend has) / ON / OFF.
- UPDATES: button at the top. Git copies update with git pull (refused if this copy has unpushed
  changes), ZIP copies download the new files from GitHub. config.json is always kept.
- BLENDER: pick from the list of found installs (with versions) or "blender (PATH)" to use
  whatever `blender` means in your CMD. The field next to it still takes any blender.exe path.
- MODE: SCENE DEFAULT (-a, frame range as saved in the .blend), CUSTOM RANGE (-s/-e/-j) or 1 FRAME (-f).
  The mode only decides the frames - every other field you change is applied in all modes;
  fields left at SCENE / 0 / empty keep the values saved in the .blend.
- OUT FOLDER + NAME: where to render and the file name. Frame number is added automatically
  (web_anim_ -> web_anim_0001.png); empty NAME = 0001.png ...; the final -o path is shown next to it.
- SCENE (-S): list of all scenes in the .blend (read by PROBE).
- SAMPLES: override Cycles / EEVEE samples without opening Blender (0 = scene value).
- --factory-startup: clean start without third-party addons.
- ENGINE (-E) and FMT (-F): PNG / EXR / EXR MULTI / JPEG / FFMPEG / WEBP.
- Format options appear next to FMT for the format that will be written: QUALITY (JPEG/WEBP),
  DEPTH + COMPRESS (PNG), DEPTH + CODEC (TIFF, EXR). "FROM .BLEND" / empty = as saved in the .blend.
- EXTRA PYTHON: optional code run inside Blender right before rendering (e.g. switch collections).
  The .blend file is not changed.
- CMD > line under each job shows the exact command that will run.
- ALPHA: Film Transparent + Transparent Glass + RGBA output for the job.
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
