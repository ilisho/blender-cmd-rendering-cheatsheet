import glob
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
import base64
import ntpath
import secrets
import tempfile
import socket
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
import urllib.parse
import urllib.error

# Per-run secret: only the app's own window (and its helpers) know it, so other web pages
# open in the browser cannot send commands to this local server.
API_TOKEN = secrets.token_hex(16)


def token_file(port):
    return os.path.join(tempfile.gettempdir(), f"blnd_crunch_{int(port)}.token")

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
INDEX_PATH = os.path.join(APP_DIR, "index.html")

# ---- version / self-update ----
GITHUB_REPO = "ilisho/blender-cmd-rendering-cheatsheet"
RAW_BASE = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/BLND_CRUNCH/"
ZIP_URL = f"https://github.com/{GITHUB_REPO}/archive/refs/heads/main.zip"
REPO_ROOT = os.path.dirname(APP_DIR)


def read_local_version():
    try:
        with open(os.path.join(APP_DIR, "VERSION"), "r", encoding="utf-8") as f:
            return f.read().strip() or "0.0.0"
    except OSError:
        return "0.0.0"


APP_VERSION = read_local_version()


def vtuple(v):
    out = []
    for part in str(v).strip().lstrip("v").split("."):
        num = "".join(ch for ch in part if ch.isdigit())
        out.append(int(num) if num else 0)
    return tuple(out + [0] * (3 - len(out)))


def install_mode():
    """'git' = this copy is a git clone (Illja / Max), 'zip' = downloaded as an archive."""
    if os.path.isdir(os.path.join(REPO_ROOT, ".git")) and shutil.which("git"):
        return "git"
    return "zip"


def detect_default_blender():
    candidates = []
    candidates.extend(glob.glob(r"C:\Program Files\Blender Foundation\Blender *\blender.exe"))
    for drv in ("C", "D", "E", "F", "G", "H"):
        for p in (
            f"{drv}:\\Program Files (x86)\\Steam\\steamapps\\common\\Blender\\blender.exe",
            f"{drv}:\\SteamLibrary\\steamapps\\common\\Blender\\blender.exe",
            f"{drv}:\\Steam\\steamapps\\common\\Blender\\blender.exe",
        ):
            if os.path.exists(p):
                candidates.append(p)
    w = shutil.which("blender")
    if w:
        candidates.append(w)
    existing = [c for c in dict.fromkeys(candidates) if os.path.exists(c)]
    if existing:
        # Pick newest installed blender.exe by file modification time (e.g. Steam 5.3 over old 5.0)
        existing.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return existing[0]
    return r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe"


DEFAULT_BLENDER = detect_default_blender()

# Special value: run plain `blender` exactly like typing it in CMD (resolved through PATH).
PATH_BLENDER = "blender"


def resolve_exe(exe):
    """Full path of the chosen Blender. 'blender' (or any bare name) is looked up in PATH."""
    exe = (exe or "").strip().strip('"')
    if exe and os.path.exists(exe):
        return exe
    w = shutil.which(exe) if exe else None
    return w or exe


def blender_version(exe):
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        m = re.search(r"Blender\s+(\d+\.\d+(?:\.\d+)?)", r.stdout or "")
        return m.group(1) if m else ""
    except Exception:
        return ""


def scan_blenders():
    """All Blender installs we can find + the PATH one. Fills STATE['blenders'] for the picker."""
    found = []
    paths = list(glob.glob(r"C:\Program Files\Blender Foundation\Blender*\blender.exe"))
    for drv in "CDEFGHIJK":
        for pat in (f"{drv}:\\Program Files (x86)\\Steam\\steamapps\\common\\Blender*\\blender.exe",
                    f"{drv}:\\SteamLibrary\\steamapps\\common\\Blender*\\blender.exe",
                    f"{drv}:\\Steam\\steamapps\\common\\Blender*\\blender.exe"):
            paths += glob.glob(pat)
    with STATE_LOCK:
        cur = STATE.get("blender_exe", "")
    if cur and cur != PATH_BLENDER and os.path.exists(cur):
        paths.append(cur)
    seen = set()
    for pth in paths:
        key = os.path.normcase(os.path.abspath(pth))
        if key in seen:
            continue
        seen.add(key)
        src = "Steam" if "steamapps" in key else ("Official installer" if "blender foundation" in key else "Custom")
        found.append({"value": pth, "path": pth, "version": blender_version(pth), "source": src})
    w = shutil.which(PATH_BLENDER)
    if w:
        found.insert(0, {"value": PATH_BLENDER, "path": w, "version": blender_version(w), "source": "PATH (as 'blender' in CMD)"})
    with STATE_LOCK:
        STATE["blenders"] = found
    push_state()
    push_log(f"[BLENDERS] Found {len(found)} Blender install(s): " +
             ", ".join(f"{b['version'] or '?'} ({b['source']})" for b in found), "info")

# RLock, not Lock: the old code called push_log() (which takes this lock) while already
# holding it inside probe_blend -> the whole server froze after the first PROBE finished
# (progress stuck, buttons dead, next jobs never started).
STATE_LOCK = threading.RLock()
SSE_CLIENTS = []

STATE = {
    "update": {"local": APP_VERSION, "remote": "", "available": False, "notes": "",
               "busy": "", "error": "", "mode": ""},
    "blender_exe": DEFAULT_BLENDER,
    "blenders": [],         # filled by scan_blenders() for the picker
    "post_action": "none",  # none | sleep | shutdown
    "post_delay": 60,       # seconds countdown before sleep/shutdown
    "auto_retry": True,
    "factory_startup": False,
    "status": "idle",       # idle | running | aborting | countdown
    "active_job_id": None,
    "countdown_sec": 0,
    "queue": [],
    "progress": {
        "current_frame": 0,
        "frame_start": 0,
        "frame_end": 0,
        "frames_done": 0,
        "frames_total": 0,
        "percent": 0.0,
        "elapsed_sec": 0.0,
        "avg_sec": 0.0,
        "eta_sec": 0.0,
        "last_saved": "",
        "frames_left": 0,
        "frames_skipped": 0,
        "frame_fraction": 0.0,
    },
    "logs": [],
}

ACTIVE_PROC = None
ABORT_FLAG = False
PAUSE_FLAG = False
CANCEL_POST_FLAG = False
RECOVERED = []   # jobs found interrupted (power cut / crash) at startup


SAVE_LOCK = threading.Lock()


def clean_ui(d, base=None):
    """Window look that is remembered between launches: text size, window size / place, maximized."""
    out = dict(base or {})
    if not isinstance(d, dict):
        return out
    def num(k, lo, hi, cast=int):
        v = d.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi:
            out[k] = cast(v)
    num("zoom", 0.8, 2.0, lambda v: round(float(v), 1))
    num("split", 0.15, 0.85, lambda v: round(float(v), 3))    # the bar between the queue and the log
    num("w", 480, 12000); num("h", 360, 12000)
    num("x", -20000, 20000); num("y", -20000, 20000)
    if isinstance(d.get("max"), bool):
        out["max"] = d["max"]
    return out


def save_config():
    try:
        with STATE_LOCK:
            text = json.dumps({
                "blender_exe": STATE["blender_exe"],
                "post_action": STATE["post_action"],
                "post_delay": STATE["post_delay"],
                "auto_retry": STATE["auto_retry"],
                "factory_startup": STATE["factory_startup"],
                "queue": STATE["queue"],
                "known_dirs": STATE.get("known_dirs", [])[-40:],
                "ui": STATE.get("ui", {}),
                "tg": STATE.get("tg", {}),
            }, indent=2, ensure_ascii=False)
        with SAVE_LOCK:
            tmp = CONFIG_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, CONFIG_PATH)      # atomic: the old file stays intact until the new one is complete
    except Exception:
        pass


def load_config():
    if not os.path.exists(CONFIG_PATH):
        return
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("blender_exe"):
            STATE["blender_exe"] = data["blender_exe"]
        if data.get("post_action") in ("none", "sleep", "shutdown"):
            STATE["post_action"] = data["post_action"]
        if isinstance(data.get("post_delay"), (int, float)):
            STATE["post_delay"] = max(5, int(data["post_delay"]))
        if isinstance(data.get("auto_retry"), bool):
            STATE["auto_retry"] = data["auto_retry"]
        if isinstance(data.get("factory_startup"), bool):
            STATE["factory_startup"] = data["factory_startup"]
        if isinstance(data.get("known_dirs"), list):
            STATE["known_dirs"] = [d for d in data["known_dirs"] if isinstance(d, str)]
        STATE["ui"] = clean_ui(data.get("ui"))
        STATE["tg"] = clean_tg(data.get("tg"))
        if isinstance(data.get("queue"), list):
            for j in data["queue"]:
                if j.get("status") == "running" and j.get("resume_at") is not None:
                    j["status"] = "paused"      # PC / app went down mid-render: continue from the last saved frame
                    RECOVERED.append((j.get("name", "?"), j["resume_at"]))
                elif j.get("status") in ("running", "probing", "pausing"):
                    j["status"] = "ready"
                j.setdefault("render_mode", "scene")
                j.setdefault("single_frame", j.get("frame_start", 1))
                j.setdefault("scene_name", "")
                j.setdefault("scenes_list", [])
                j.setdefault("samples", 0)
                j.setdefault("format_override", "SCENE")
                j.setdefault("alpha", False)
                if "out_dir" not in j:
                    j["out_dir"], j["out_name"] = split_out(j.get("output_path", ""))
                j.setdefault("out_name", "")
                j.setdefault("scene_engine", "")
                for k, v in (("fmt_quality", 0), ("fmt_compression", ""), ("fmt_depth", ""), ("fmt_codec", ""), ("py_code", ""),
                             ("persistent", ""), ("adaptive", ""), ("adaptive_thr", ""), ("denoise", ""), ("blend_flags", {})):
                    j.setdefault(k, v)
            STATE["queue"] = data["queue"]
    except Exception:
        pass


def broadcast(event_type, payload):
    if not isinstance(payload, str):
        payload = json.dumps(payload, ensure_ascii=False)
    msg = f"event: {event_type}\ndata: {payload}\n\n"
    for q in list(SSE_CLIENTS):
        # Old version disconnected the browser as soon as 200 messages piled up
        # (Blender start-up spam), after which the UI froze forever. Now we just drop
        # the oldest message and keep the client.
        for _ in range(3):
            try:
                q.put_nowait(msg)
                break
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass


def push_log(text, level="info"):
    ts = time.strftime("%H:%M:%S")
    entry = {"ts": ts, "level": level, "text": text}
    with STATE_LOCK:
        STATE["logs"].append(entry)
        if len(STATE["logs"]) > 600:
            STATE["logs"] = STATE["logs"][-600:]
    broadcast("log", entry)


_LAST_STATE_PUSH = [0.0]


def raw_command(job):
    """RAW / FREEHAND: the user's own command, run through CMD or PowerShell exactly as typed."""
    text = (job.get("raw_cmd") or "").strip()
    if (job.get("raw_shell") or "ps") == "cmd":
        # CMD runs one line: join several lines with &
        one = " & ".join(ln.strip() for ln in text.splitlines() if ln.strip())
        return 'cmd /d /s /c "' + one + '"'    # a string on purpose: quotes inside must reach cmd.exe as typed
    return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", text]


def raw_frame_info(text, shell="ps"):
    """Best guess of the frame range / count in a RAW command, for the progress bar only."""
    # First try the real parser (the CONVERT TO JOB one): it knows variables, -j steps and stages.
    try:
        res = parse_raw_command(text, shell)
    except Exception:
        res = {"ok": False}
    if res.get("ok"):
        starts, ends, total = [], [], 0
        for jf in res["jobs"]:
            if jf.get("stages"):
                for st in jf["stages"]:
                    starts.append(st["start"]); ends.append(st["end"]); total += max(0, st["end"] - st["start"] + 1)
            elif jf.get("render_mode") == "single":
                starts.append(jf["single_frame"]); ends.append(jf["single_frame"]); total += 1
            elif jf.get("render_mode") == "anim":
                a, b, j = jf["frame_start"], jf["frame_end"], max(1, jf.get("frame_step", 1))
                starts.append(a); ends.append(b); total += max(1, ((b - a) // j) + 1)
            else:
                return None, None, 0    # a call renders the .blend's own range: the total is not known
        if total:
            return min(starts), max(ends), total
    # Rough fallback for commands the parser refuses (loops etc.)
    pairs = [(int(a), int(b)) for a, b in re.findall(r"-s\s+(-?\d+)\s+-e\s+(-?\d+)", text or "")]
    if pairs:
        return min(a for a, _ in pairs), max(b for _, b in pairs), max(1, sum(max(0, b - a + 1) for a, b in pairs))
    singles = re.findall(r"-f\s+(-?\d+)", text or "")
    if singles:
        return int(singles[0]), int(singles[-1]), len(singles)
    return None, None, 0        # unknown (0 = the UI shows TOTAL UNKNOWN)


def job_cmd_text(job, shell="cmd", blender_exe=None, factory_startup=False):
    if job.get("render_mode") == "raw":
        return (job.get("raw_cmd") or "").strip()
    return fmt_cmd(build_command(blender_exe or STATE["blender_exe"], job, factory_startup=factory_startup), shell)


def kill_proc(proc):
    """Stop a running job including child processes (RAW commands start Blender from CMD / PowerShell)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            proc.terminate()
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass


def _preview(job, shell="cmd"):
    try:
        if job.get("render_mode") == "raw":
            return (job.get("raw_cmd") or "").strip()
        return fmt_cmd(build_command(STATE["blender_exe"], job, factory_startup=STATE["factory_startup"]), shell)
    except Exception as e:
        return f"(cannot build command: {e})"


def _gen_cmd(j, shell):
    """Command the normal settings would give (used by FILL FROM SETTINGS in RAW mode)."""
    if j.get("render_mode") != "raw":
        return _preview(j, shell)
    if not j.get("blend_path"):
        return ""
    return _preview(dict(j, render_mode="scene"), shell)


def push_state(force=True):
    # force=False is used for high-frequency updates (every Blender stdout line);
    # those are limited to ~6 per second so the browser is not flooded.
    now = time.time()
    if not force and now - _LAST_STATE_PUSH[0] < 0.16:
        return
    _LAST_STATE_PUSH[0] = now
    with STATE_LOCK:
        data = json.dumps(state_snapshot(now), ensure_ascii=False)
    broadcast("state", data)


# ================= SAVE GUARD: a render job must never save a .blend =================
# The tool itself never saves a .blend. But your own code can: EXTRA PYTHON, a SCRIPT (-P) file, a RAW
# command, FLAGS. A job whose code holds a save command is not started (unless you allow it for that job).
SAVE_RE = re.compile(r"save_as_mainfile|save_mainfile|libraries\s*\.\s*write\s*\(", re.I)


def has_save(text):
    """Is there a save command in this code? A comment (# after a space or at the start of a line) does not
    count. A # inside a name like shot_#### is not a comment."""
    return bool(SAVE_RE.search(re.sub(r"(?m)(^|\s)#(?!#)[^\n]*", r"\1", text or "")))
_SCRIPT_SAVE_CACHE = {}
_RAW_SCRIPTS = {}


def _script_saves(path):
    """Does this .py file hold a save command? Cached by size + modified time."""
    try:
        st = os.stat(path)
        key = (path, st.st_size, st.st_mtime)
        if key not in _SCRIPT_SAVE_CACHE:
            if len(_SCRIPT_SAVE_CACHE) > 300:
                _SCRIPT_SAVE_CACHE.clear()
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                _SCRIPT_SAVE_CACHE[key] = has_save(f.read(3000000))
        return _SCRIPT_SAVE_CACHE[key]
    except OSError:
        return False


def job_saves(job):
    """Where a job would save a .blend: list of places ('EXTRA PYTHON', 'SCRIPT x.py', ...). [] = nowhere found."""
    out = []
    if job.get("render_mode") == "raw":
        if has_save(job.get("raw_cmd")):
            out.append("the RAW command")
        for m in re.finditer(r"""[^\s"'<>|;&]+\.py\b|"[^"\n]+\.py"|'[^'\n]+\.py'""", job.get("raw_cmd") or "", re.I):
            sp = m.group(0).strip("\"'")
            if ntpath.isabs(sp) and _script_saves(sp):
                out.append("SCRIPT " + ntpath.basename(sp))
        key = (job.get("raw_cmd") or "", job.get("raw_shell") or "ps")
        if key not in _RAW_SCRIPTS:                        # scripts given through variables: ask the command reader
            if len(_RAW_SCRIPTS) > 200:
                _RAW_SCRIPTS.clear()
            try:
                res = parse_raw_command(key[0][:200000], key[1], half_open=True)
                _RAW_SCRIPTS[key] = [sp for jf in (res.get("jobs") or []) for sp in job_scripts(jf)] if res.get("ok") else []
            except Exception:
                _RAW_SCRIPTS[key] = []
        for sp in _RAW_SCRIPTS[key]:
            if _script_saves(sp):
                out.append("SCRIPT " + ntpath.basename(sp))
        return list(dict.fromkeys(out))
    if job.get("lock"):
        return out                                         # LOCK: none of the job's own code runs
    if has_save(job.get("py_code")):
        out.append("EXTRA PYTHON")
    if has_save(job.get("extra_args")) or has_save(job.get("script_args")):
        out.append("FLAGS / ARGS")
    for sp in job_scripts(job):
        if _script_saves(sp):
            out.append("SCRIPT " + ntpath.basename(sp))
    return out


_FOLDER_CACHE = {}


def _job_out_key(job):
    """(output folder, file name pattern) of a job, lower-case; ('', '') = unknown. RAW commands are cached."""
    if job.get("render_mode") == "raw":
        key = (job.get("raw_cmd") or "", job.get("raw_shell") or "ps")
        if key not in _FOLDER_CACHE:
            if len(_FOLDER_CACHE) > 200:
                _FOLDER_CACHE.clear()
            _FOLDER_CACHE[key] = job_folders(job)[1]
        return _FOLDER_CACHE[key].lower(), None
    folder = job_folders(job)[1]
    out = "" if job.get("lock") else resolve_output(job)
    name = ntpath.basename(out) if out else (job.get("blend_out_name") or "")
    return folder.lower(), name.lower()


def _job_frames(job):
    """Set of frames a job renders, or None when it is not known (RAW, file not read yet, huge ranges)."""
    if job.get("render_mode") == "raw":
        return None
    try:
        st = [] if job.get("lock") else job_stages(job)
        mode = "scene" if job.get("lock") else (job.get("render_mode") or "scene")
        if st:
            rng = [(x["start"], x["end"], 1) for x in st]
        elif mode == "single":
            rng = [(int(job.get("single_frame", 1)),) * 2 + (1,)]
        elif mode == "anim" or job.get("probed"):
            rng = [(int(job.get("frame_start", 1)), int(job.get("frame_end", 250)), max(1, int(job.get("frame_step", 1))))]
        else:
            return None
        if sum(max(0, (b - a) // j + 1) for a, b, j in rng) > 200000:
            return None
        return set().union(*(range(a, b + 1, j) for a, b, j in rng))
    except (TypeError, ValueError):
        return None


def out_sharing(queue):
    """job id -> {"share": [names of other enabled jobs that write into the same folder],
                  "clash": [names of those that also write the same frame files]}."""
    groups = {}
    for j in queue:
        if not j.get("enabled", True):
            continue
        try:
            folder, name = _job_out_key(j)
        except Exception:
            continue
        if folder:
            groups.setdefault(folder, []).append((j, name))
    res = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        frames = {j["id"]: _job_frames(j) for j, _ in members}
        for j, name in members:
            share, clash = [], []
            for k, kname in members:
                if k is j:
                    continue
                a, b = frames[j["id"]], frames[k["id"]]
                both = a is not None and b is not None and name is not None and name == kname and a & b
                (clash if both else share).append(k.get("name") or "?")
            res[j["id"]] = {"share": share[:6], "clash": clash[:6]}
    return res


def state_snapshot(now=None):
    """What the UI gets: settings, queue (with command previews), progress. Call under STATE_LOCK."""
    now = now or time.time()
    try:
        _share = out_sharing(STATE["queue"])
    except Exception:
        _share = {}
    if True:
        snap = {
            "blender_exe": STATE["blender_exe"],
            "post_action": STATE["post_action"],
            "post_delay": STATE["post_delay"],
            "auto_retry": STATE["auto_retry"],
            "factory_startup": STATE["factory_startup"],
            "status": STATE["status"],
            "active_job_id": STATE["active_job_id"],
            "countdown_sec": STATE["countdown_sec"],
            "queue": [dict(j, cmd_preview=_preview(j), cmd_preview_ps=_preview(j, "ps"),
                           gen_cmd=_gen_cmd(j, "cmd"), gen_cmd_ps=_gen_cmd(j, "ps"), out_share=_share.get(j["id"]), saves=job_saves(j))
                      for j in STATE["queue"]],
            "blenders": STATE.get("blenders", []),
            "update": STATE.get("update", {}),
            "ui": dict(STATE.get("ui", {})),
            "tg": tg_public(),
            "progress": STATE["progress"],
            "server_time": now,
        }
    return snap


def windows_browse(mode):
    if mode == "blend_multi":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d = New-Object System.Windows.Forms.OpenFileDialog;"
            "$d.Title = 'BLND//CRUNCH :: SELECT .BLEND FILES';"
            "$d.Filter = 'Blender Files (*.blend)|*.blend|All Files (*.*)|*.*';"
            "$d.Multiselect = $true;"
            "if ($d.ShowDialog($f) -eq 'OK') { $d.FileNames | ConvertTo-Json -Compress } else { '[]' }"
        )
    elif mode == "exe":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d = New-Object System.Windows.Forms.OpenFileDialog;"
            "$d.Title = 'BLND//CRUNCH :: SELECT BLENDER.EXE';"
            "$d.Filter = 'Blender Executable (blender.exe)|blender.exe|Executables (*.exe)|*.exe';"
            "if ($d.ShowDialog($f) -eq 'OK') { $d.FileName | ConvertTo-Json -Compress } else { '\"\"' }"
        )
    elif mode == "py":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d = New-Object System.Windows.Forms.OpenFileDialog;"
            "$d.Title = 'BLND//CRUNCH :: SELECT PYTHON SCRIPT';"
            "$d.Filter = 'Python script (*.py)|*.py|All Files (*.*)|*.*';"
            "if ($d.ShowDialog($f) -eq 'OK') { $d.FileName | ConvertTo-Json -Compress } else { '\"\"' }"
        )
    elif mode == "folder":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
            "$d.Description = 'BLND//CRUNCH :: SELECT OUTPUT FOLDER';"
            "if ($d.ShowDialog($f) -eq 'OK') { $d.SelectedPath | ConvertTo-Json -Compress } else { '\"\"' }"
        )
    else:
        return []
    # Invisible top-most owner form, so the dialog never opens hidden behind the app window
    ps = "Add-Type -AssemblyName System.Windows.Forms;$f = New-Object System.Windows.Forms.Form;$f.TopMost = $true;" + ps

    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        out = (res.stdout or "").strip()
        if not out:
            return [] if mode == "blend_multi" else ""
        val = json.loads(out)
        if mode == "blend_multi":
            if isinstance(val, str):
                return [val] if val else []
            return val if isinstance(val, list) else []
        return val
    except Exception as e:
        push_log(f"BROWSE ERROR: {e}", "err")
        return [] if mode == "blend_multi" else ""


PROBE_LOCK = threading.Lock()

# Collections of the active view layer, in outliner order: name, render on/off (camera icon),
# excluded from the view layer (checkbox), nesting depth.
_COLL_CODE = """
import bpy, json
s = bpy.context.scene
vl = getattr(bpy.context, 'view_layer', None) or s.view_layers[0]
out = []
def walk(lc, depth):
    for ch in lc.children:
        c = ch.collection
        out.append({'n': c.name, 'r': not c.hide_render, 'x': bool(ch.exclude), 'd': depth})
        walk(ch, depth + 1)
walk(vl.layer_collection, 0)
print('__BLND_COLL__' + json.dumps(out[:500]))
"""
COLL_PROBE_EXPR = "import base64; exec(base64.b64decode('%s').decode('utf-8'))" % base64.b64encode(_COLL_CODE.encode("utf-8")).decode("ascii")


def probe_blend(job_id):
    # Probes run one at a time: dropping 10 files used to start 10 Blenders at once,
    # which ate RAM and made them hit the timeout.
    with PROBE_LOCK:
        _probe_blend(job_id)


def _probe_blend(job_id):
    with STATE_LOCK:
        job = next((j for j in STATE["queue"] if j["id"] == job_id), None)
        if not job:
            return
        blender_exe = resolve_exe(STATE["blender_exe"])
        blend_path = job["blend_path"]
        if not blend_path:
            return                                   # RAW job without a .blend
        prev_status = job.get("status")
        if prev_status not in ("running", "paused"):   # never knock a running / paused job out of its state
            job["status"] = "probing"
    push_state()
    push_log(f"[PROBE] Inspecting {os.path.basename(blend_path)} ...", "sys")

    if not os.path.exists(blender_exe):
        with STATE_LOCK:
            if job["status"] == "probing":
                job["status"] = prev_status if prev_status in ("done", "error") else "ready"
        push_log(f"[PROBE] Blender exe not found: {blender_exe}", "err")
        push_state()
        return

    expr = (
        "import bpy, json; s = bpy.context.scene; "
        "cyc_s = getattr(getattr(s, 'cycles', None), 'samples', 0); "
        "eev_s = getattr(getattr(s, 'eevee', None), 'taa_render_samples', 0); "
        "print('__BLND_PROBE__' + json.dumps({"
        "'frame_start': s.frame_start, 'frame_end': s.frame_end, 'frame_step': s.frame_step, "
        "'frame_current': s.frame_current, "
        "'output_path': bpy.path.abspath(s.render.filepath), 'engine': s.render.engine, "
        "'res_x': s.render.resolution_x, 'res_y': s.render.resolution_y, "
        "'format': s.render.image_settings.file_format, "
        "'scene_name': s.name, 'scenes': [sc.name for sc in bpy.data.scenes], "
        "'img': {k: getattr(s.render.image_settings, k, None) for k in "
        "('color_mode', 'color_depth', 'exr_codec', 'tiff_codec', 'quality', 'compression')}, "
        "'flags': {'persistent': s.render.use_persistent_data, 'overwrite': s.render.use_overwrite, "
        "'adaptive': getattr(getattr(s, 'cycles', None), 'use_adaptive_sampling', None), "
        "'adaptive_thr': getattr(getattr(s, 'cycles', None), 'adaptive_threshold', None), "
        "'denoise': getattr(getattr(s, 'cycles', None), 'use_denoising', None)}, "
        "'samples': cyc_s if s.render.engine == 'CYCLES' else eev_s"
        "}))"
    )
    try:
        res = subprocess.run(
            [blender_exe, "--factory-startup", "-b", blend_path, "--python-expr", expr, "--python-expr", COLL_PROBE_EXPR],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,   # heavy scenes can take minutes to open
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        found = None
        colls = None
        for line in (res.stdout or "").splitlines():
            if "__BLND_COLL__" in line:
                try:
                    colls = json.loads(line.split("__BLND_COLL__", 1)[1].strip())
                except Exception:
                    colls = None
        for line in (res.stdout or "").splitlines():
            if "__BLND_PROBE__" in line:
                raw = line.split("__BLND_PROBE__", 1)[1].strip()
                found = json.loads(raw)
                break
        with STATE_LOCK:
            job = next((j for j in STATE["queue"] if j["id"] == job_id), None)
            if job:
                if found:
                    first = not job.get("probed") and not job.get("from_raw")
                    if (first and not job.get("keep_range")) or (job.get("render_mode") or "scene") == "scene":
                        # a CUSTOM RANGE / 1 FRAME you typed is not overwritten by reading the file again
                        job["frame_start"] = int(found.get("frame_start", 1))
                        job["frame_end"] = int(found.get("frame_end", 250))
                        job["frame_step"] = max(1, int(found.get("frame_step", 1)))
                        job["single_frame"] = int(found.get("frame_current", job["frame_start"]))
                    job["blend_out_dir"], job["blend_out_name"] = split_out(found.get("output_path", ""))
                    job["blend_scene"] = found.get("scene_name", "")
                    if first or not (job.get("out_dir") or job.get("out_name")):
                        job["out_dir"], job["out_name"] = job["blend_out_dir"], job["blend_out_name"]
                    if first or (job.get("engine") or "SCENE") in ("SCENE", job.get("scene_engine")):
                        job["engine"] = found.get("engine", "SCENE")
                    job["scene_engine"] = found.get("engine", "")
                    job["res"] = f"{found.get('res_x', 1920)}x{found.get('res_y', 1080)}"
                    job["format"] = found.get("format", "PNG")
                    if first or not job.get("scene_name"):
                        job["scene_name"] = found.get("scene_name", "")
                    job["scenes_list"] = found.get("scenes", [])
                    job["probed"] = True
                    job["scene_samples"] = int(found.get("samples", 0))
                    job["blend_flags"] = found.get("flags", {}) or {}
                    job["blend_img"] = found.get("img", {}) or {}
                    if colls is not None:
                        job["blend_collections"] = colls
                    job["output_path"] = resolve_output(job)
                    push_log(
                        f"[PROBE OK] {os.path.basename(blend_path)} :: Scene '{job['scene_name']}' | {job['frame_start']}-{job['frame_end']} | {job['res']} | {job['engine']} ({job['scene_samples']} smp)",
                        "ok",
                    )
                else:
                    err_tail = ((res.stderr or "") + "\n" + (res.stdout or "")).strip().splitlines()[-2:]
                    push_log(f"[PROBE WARN] Could not parse metadata for {os.path.basename(blend_path)}: {' | '.join(err_tail)}", "warn")
                if job["status"] == "probing":
                    job["status"] = prev_status if prev_status in ("done", "error") else "ready"
        save_config()
        push_state()
    except Exception as e:
        with STATE_LOCK:
            job = next((j for j in STATE["queue"] if j["id"] == job_id), None)
            if job and job["status"] == "probing":
                job["status"] = prev_status if prev_status in ("done", "error") else "ready"
        push_log(f"[PROBE ERR] {e}", "err")
        push_state()


def expand_paths(paths):
    """Accept .blend files and folders (a folder adds every .blend directly inside it)."""
    out = []
    for p in paths:
        p = str(p).strip().strip('"').strip("'")
        if not p:
            continue
        if os.path.isdir(p):
            try:
                out += sorted(os.path.join(p, n) for n in os.listdir(p) if n.lower().endswith(".blend"))
            except OSError:
                pass
        elif p.lower().endswith(".blend"):
            out.append(p)
    return out


def remember_dir(path):
    d = os.path.dirname(os.path.abspath(path))
    kd = STATE.setdefault("known_dirs", [])
    if d in kd:
        kd.remove(d)
    kd.append(d)
    del kd[:-40]


def add_blend_files(paths, auto_probe=True):
    added = []
    paths = expand_paths(paths)
    with STATE_LOCK:
        for p in paths:
            remember_dir(p)
            jid = uuid.uuid4().hex[:8]
            job = {
                "id": jid,
                "blend_path": p,
                "name": os.path.basename(p),
                "render_mode": "scene", # scene | anim | single
                "frame_start": 1,
                "frame_end": 250,
                "frame_step": 1,
                "single_frame": 1,
                "scene_name": "",
                "scenes_list": [],
                "samples": 0,           # 0 = from scene
                "scene_samples": 0,
                "output_path": "",
                "out_dir": "",
                "out_name": "",
                "engine": "SCENE",
                "scene_engine": "",
                "res": "?",
                "format": "PNG",
                "format_override": "SCENE",
                "skip_existing": True,
                "alpha": False,
                "fmt_quality": 0,       # JPEG / WEBP quality, 0 = from .blend
                "fmt_compression": "",  # PNG compression 0-100, "" = from .blend
                "fmt_depth": "",        # "8" / "16" / "32", "" = from .blend
                "fmt_codec": "",        # EXR / TIFF codec, "" = from .blend
                "py_code": "",          # extra Python run before rendering
                "persistent": "",       # Persistent Data: "" = from .blend, "on" / "off"
                "adaptive": "",         # Cycles Noise Threshold (adaptive sampling): "" / "on" / "off"
                "adaptive_thr": "",     # its value, "" = from .blend
                "denoise": "",          # Cycles render denoise: "" / "on" / "off"
                "blend_flags": {},      # what the .blend itself has (read by PROBE), shown in the UI
                "extra_args": "",
                "enabled": True,
                "status": "ready",
                "last_frame": None,
            }
            STATE["queue"].append(job)
            added.append(jid)
    save_config()
    push_state()
    if auto_probe:
        for jid in added:
            threading.Thread(target=probe_blend, args=(jid,), daemon=True).start()
    return added


# ---------------------------------------------------------------------------
# Drag & drop into the browser window.
# Browsers never reveal the full path of a dropped file (only name, size, date),
# but Blender needs the original path (relative textures, caches). So we look the
# file up on disk by name + size + modification time: first in folders you used
# before and Blender's own recent-files list, then Desktop/Downloads/Documents.
# ---------------------------------------------------------------------------
SKIP_DIRS = {"appdata", "$recycle.bin", "windows", "program files", "program files (x86)",
             "programdata", "node_modules", ".git", "__pycache__", "system volume information"}


def blender_recent_dirs():
    dirs = []
    base = os.path.join(os.environ.get("APPDATA", ""), "Blender Foundation", "Blender")
    for f in glob.glob(os.path.join(base, "*", "config", "recent-files.txt")):
        try:
            with open(f, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        dirs.append(os.path.dirname(line))
        except OSError:
            pass
    return dirs


def locate_files(wanted, budget_sec=6.0):
    """wanted: [{name, size, mtime(ms)}] -> {name: path}"""
    todo = {}
    for w in wanted:
        todo.setdefault(str(w.get("name", "")).lower(), []).append(w)
    found = {}
    t0 = time.time()

    def check_dir(d):
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError:
            return []
        subdirs = []
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    if e.name.lower() not in SKIP_DIRS and not e.name.startswith("."):
                        subdirs.append(e.path)
                    continue
                key = e.name.lower()
                if key in todo:
                    st = e.stat()
                    for w in list(todo[key]):
                        same_size = int(w.get("size", -1)) == st.st_size
                        same_time = abs(st.st_mtime * 1000 - float(w.get("mtime", 0))) < 3000
                        if same_size and same_time:
                            found[w["name"]] = e.path
                            todo[key].remove(w)
                            if not todo[key]:
                                del todo[key]
                            break
            except OSError:
                pass
        return subdirs

    home = os.path.expanduser("~")
    shallow = list(dict.fromkeys(list(reversed(STATE.get("known_dirs", []))) + blender_recent_dirs()))
    for d in shallow:
        if not todo:
            return found
        check_dir(d)
    roots = [os.path.join(home, n) for n in ("Desktop", "Downloads", "Documents", "OneDrive\\Desktop", "OneDrive\\Documents")]
    roots += [d for d in shallow]          # also look one level deeper around known folders
    roots += [home]
    seen = set()
    for root in roots:
        if not todo or time.time() - t0 > budget_sec:
            break
        level = [root]
        for depth in range(4 if root != home else 2):
            nxt = []
            for d in level:
                if not todo or time.time() - t0 > budget_sec:
                    break
                if d in seen:
                    continue
                seen.add(d)
                nxt += check_dir(d)
            level = nxt
    return found


DROPZONE_PROC = None

DROPZONE_PS = r"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$port = __PORT__
$tok = '__TOKEN__'
$f = New-Object System.Windows.Forms.Form
$f.Text = 'BLND//CRUNCH :: DROP ZONE'
$f.TopMost = $true
$f.FormBorderStyle = 'FixedToolWindow'
$f.StartPosition = 'CenterScreen'
$f.ClientSize = New-Object System.Drawing.Size(300, 170)
$f.BackColor = [System.Drawing.Color]::FromArgb(18, 18, 22)
$f.AllowDrop = $true
$l = New-Object System.Windows.Forms.Label
$l.Dock = 'Fill'
$l.TextAlign = 'MiddleCenter'
$l.AllowDrop = $true
$l.ForeColor = [System.Drawing.Color]::FromArgb(255, 154, 46)
$l.Font = New-Object System.Drawing.Font('Consolas', 11, [System.Drawing.FontStyle]::Bold)
$idle = "DROP .BLEND FILES`nOR FOLDERS HERE`n`n(this window stays on top)"
$l.Text = $idle
$f.Controls.Add($l)
$t = New-Object System.Windows.Forms.Timer
$t.Interval = 2500
$t.Add_Tick({ $l.Text = $idle; $l.ForeColor = [System.Drawing.Color]::FromArgb(255, 154, 46); $t.Stop() })
$enter = { param($s, $e) if ($e.Data.GetDataPresent([System.Windows.Forms.DataFormats]::FileDrop)) { $e.Effect = 'Copy' } }
$drop = {
  param($s, $e)
  $p = @($e.Data.GetData([System.Windows.Forms.DataFormats]::FileDrop))
  $body = @{ paths = $p } | ConvertTo-Json -Compress
  try {
    $r = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/queue/add" -Method Post -Headers @{ 'X-Crunch-Token' = $tok } -ContentType 'application/json; charset=utf-8' -Body ([System.Text.Encoding]::UTF8.GetBytes($body))
    $n = @($r.added).Count
    if ($n -gt 0) { $l.ForeColor = [System.Drawing.Color]::FromArgb(74, 222, 128); $l.Text = "+ $n FILE(S) ADDED!" }
    else { $l.ForeColor = [System.Drawing.Color]::FromArgb(250, 204, 21); $l.Text = "NO .BLEND FILES FOUND" }
  } catch {
    $l.ForeColor = [System.Drawing.Color]::FromArgb(248, 113, 113); $l.Text = "SERVER NOT RUNNING"
  }
  $t.Stop(); $t.Start()
}
$f.Add_DragEnter($enter); $l.Add_DragEnter($enter)
$f.Add_DragDrop($drop);   $l.Add_DragDrop($drop)
[void]$f.ShowDialog()
"""


def open_dropzone(port):
    global DROPZONE_PROC
    if DROPZONE_PROC is not None and DROPZONE_PROC.poll() is None:
        return False   # already open
    import base64
    script = DROPZONE_PS.replace("__PORT__", str(int(port))).replace("__TOKEN__", API_TOKEN)
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    DROPZONE_PROC = subprocess.Popen(
        ["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return True


def split_extra(job):
    """Split FLAGS into Blender args and script args.
    Everything after '--' is ignored by Blender, so if it was placed before -a
    (old behaviour) Blender opened the file and rendered nothing."""
    extra = (job.get("extra_args") or "").strip().split()
    if "--" in extra:
        i = extra.index("--")
        return extra[:i], extra[i:]
    return extra, []


# ALPHA: transparent film + transparent glass + RGBA output (JPEG/FFMPEG keep their colour mode).
ALPHA_EXPR = (
    "s=bpy.context.scene; s.render.film_transparent=True; "
    "(setattr(s.cycles,'film_transparent_glass',True) if hasattr(s,'cycles') else None); "
    "im=s.render.image_settings; "
    "(setattr(im,'color_mode','RGBA') if im.file_format not in ('JPEG','FFMPEG') else None)"
)


def split_out(path):
    """Old single OUT path -> (folder, name). 'C:\\x\\' -> ('C:\\x', ''), 'C:\\x\\img_####' -> ('C:\\x', 'img_####')."""
    path = (path or "").strip().strip('"')
    if not path:
        return "", ""
    if path.endswith(("\\", "/")):
        return path.rstrip("\\/"), ""
    return ntpath.dirname(path), ntpath.basename(path)


# ================= IMPORT / EXPORT: jobs as text =================
# The queue (or one job) as a small JSON text that can be pasted into a chat, edited there and pasted
# back through IMPORT. The same format is used for recipes. See AGENT_GUIDE.md.
PORT_MARK = "blnd_crunch_jobs"
PORT_STR = ("blend_path", "name", "scene_name", "out_dir", "out_name", "py_code", "extra_args", "script_path",
            "script_args", "raw_cmd", "adaptive_thr", "fmt_compression", "fmt_depth", "fmt_codec", "fmt_color", "preview_thr")
PORT_INT = ("frame_start", "frame_end", "frame_step", "single_frame", "samples", "fmt_quality", "preview_pct", "preview_samples")
PORT_BOOL = ("skip_existing", "alpha", "lock", "enabled", "preview")
PORT_ENUM = {
    "render_mode": ("scene", "anim", "single", "raw"),
    "engine": ("SCENE", "CYCLES", "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "BLENDER_WORKBENCH"),
    "format_override": ("SCENE", "PNG", "OPEN_EXR", "OPEN_EXR_MULTILAYER", "JPEG", "FFMPEG", "WEBP", "TIFF", "AVIF"),
    "persistent": ("", "on", "off"), "adaptive": ("", "on", "off"), "denoise": ("", "on", "off"),
    "raw_shell": ("ps", "cmd"),
}
PORT_KEYS = PORT_STR + PORT_INT + PORT_BOOL + tuple(PORT_ENUM) + ("stages",)


def port_clean_fields(d, n, what="job"):
    """Check the types of job fields. -> (fields, notes); ValueError with a readable reason."""
    if not isinstance(d, dict):
        raise ValueError(f"{tag}: not an object")
    tag = f"{what} {n}".strip()
    out, notes = {}, []
    for k, v in d.items():
        if k not in PORT_KEYS:
            notes.append(f"{tag}: unknown field '{str(k)[:40]}' ignored")
            continue
        if k in PORT_STR:
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                v = str(v)
            if not isinstance(v, str):
                raise ValueError(f"{tag}: {k} must be text")
            out[k] = v[:200000] if k in ("raw_cmd", "py_code") else v[:2000]
        elif k in PORT_INT:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v:
                raise ValueError(f"{tag}: {k} must be a whole number")
            out[k] = int(v)
        elif k in PORT_BOOL:
            if not isinstance(v, bool):
                raise ValueError(f"{tag}: {k} must be true or false")
            out[k] = v
        elif k in PORT_ENUM:
            if v not in PORT_ENUM[k]:
                raise ValueError(f"{tag}: {k} must be one of {', '.join(repr(x) for x in PORT_ENUM[k])}")
            out[k] = v
        else:                                              # stages
            if not isinstance(v, list) or len(v) > 200:
                raise ValueError(f"{tag}: stages must be a list")
            st = []
            for i, x in enumerate(v, 1):
                ok = isinstance(x, dict) and all(isinstance(x.get(a), int) and not isinstance(x.get(a), bool) for a in ("start", "end"))
                lists = ok and all(isinstance(x.get(a, []), list) and all(isinstance(c, str) for c in x.get(a, [])) for a in ("on", "off"))
                if not lists:
                    raise ValueError(f"{tag}: stage {i} needs whole numbers start / end and lists of collection names on / off")
                if x["end"] < x["start"]:
                    raise ValueError(f"{tag}: stage {i} ends before it starts")
                st.append({"start": x["start"], "end": x["end"], "on": [c[:300] for c in x.get("on", [])], "off": [c[:300] for c in x.get("off", [])]})
            out["stages"] = st
    return out, notes


def port_clean_job(d, n):
    """One job from an import text -> (fields, notes). Raises ValueError with a readable reason."""
    out, notes = port_clean_fields(d, n)
    raw = out.get("render_mode") == "raw"
    if raw:
        if not (out.get("raw_cmd") or "").strip():
            raise ValueError(f"job {n}: a raw job needs raw_cmd")
        out.setdefault("blend_path", "")
    else:
        bp = (out.get("blend_path") or "").strip().strip('"')
        if not bp:
            raise ValueError(f"job {n}: blend_path is missing")
        if not ntpath.isabs(bp) or not bp.lower().endswith(".blend"):
            raise ValueError(f"job {n}: blend_path must be a full path to a .blend file ({bp[:120]})")
        out["blend_path"] = ntpath.normpath(bp)
        if not os.path.isfile(out["blend_path"]):
            notes.append(f"job {n}: FILE NOT FOUND on this PC: {out['blend_path']}")
        if out.get("frame_step", 1) < 1:
            raise ValueError(f"job {n}: frame_step must be 1 or more")
        if out.get("render_mode") == "anim" and out.get("frame_end", 250) < out.get("frame_start", 1):
            raise ValueError(f"job {n}: frame_end is before frame_start")
    return out, notes


def port_export(jobs):
    """Jobs -> import text. Only what differs from a freshly dropped .blend is written."""
    res = []
    for j in jobs:
        if j.get("render_mode") == "raw":
            if not (j.get("raw_cmd") or "").strip():
                continue                                   # an empty RAW job: nothing to export (and IMPORT would refuse it)
            d = {"render_mode": "raw", "name": j.get("name", ""), "raw_shell": j.get("raw_shell") or "ps", "raw_cmd": j.get("raw_cmd") or ""}
        else:
            base = new_job_fields(j.get("blend_path", ""))
            d = {"blend_path": j.get("blend_path", "")}
            mode = j.get("render_mode") or "scene"
            skip = {"blend_path", "raw_cmd", "raw_shell", "enabled"}
            # frame fields the mode doesn't use only hold what READ FILE found in the .blend - leave them out
            skip |= {"scene": {"frame_start", "frame_end", "frame_step", "single_frame"}, "single": {"frame_start", "frame_end", "frame_step"}}.get(mode, {"single_frame"})
            if (j.get("engine") or "SCENE") in ("SCENE", j.get("scene_engine")):
                skip.add("engine")                         # the file's own engine
            if j.get("scene_name") and j.get("scene_name") == j.get("blend_scene"):
                skip.add("scene_name")                     # the scene that is active in the file anyway
            for k in PORT_KEYS:
                if k in skip:
                    continue
                if k in j and j[k] != base.get(k) and not (j[k] in (None, "", False) and base.get(k) in (None, "", 0, False)):
                    d[k] = j[k]
        if not j.get("enabled", True):
            d["enabled"] = False
        res.append(d)
    return json.dumps({PORT_MARK: 1, "jobs": res}, indent=2, ensure_ascii=False)


def port_parse(text, shell="auto"):
    """Import text -> {"ok", "kind": "jobs" | "cli" | "raw", "jobs": [fields], "notes": [...]}.
    Understands the export format (also inside a chat message / code block) and plain Blender CLI commands."""
    text = (text or "")[:400000]
    if not text.strip():
        return {"ok": False, "error": "nothing to import - paste the text first"}
    if PORT_MARK in text:
        i = text.rfind("{", 0, text.index(PORT_MARK))
        try:
            data = json.JSONDecoder().raw_decode(text[i:])[0] if i >= 0 else None
        except ValueError as e:
            return {"ok": False, "error": f"the jobs text is damaged (not valid JSON): {e}"}
        jobs_in = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs_in, list) or not jobs_in:
            return {"ok": False, "error": "no jobs in this text"}
        if len(jobs_in) > 200:
            return {"ok": False, "error": "too many jobs in one import (200 at most)"}
        jobs, notes = [], []
        try:
            for n, d in enumerate(jobs_in, 1):
                f, nt = port_clean_job(d, n)
                jobs.append(f); notes += nt
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "kind": "jobs", "jobs": jobs, "notes": notes}
    # not our format: Blender command(s). Drop the ``` lines of a chat code block first.
    cmd = "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith("```")).strip()
    if "blender" not in cmd.lower():
        return {"ok": False, "error": "this is neither BLND_CRUNCH jobs text nor a Blender command"}
    best = first_err = None
    for sh in (("ps", "cmd") if shell not in ("ps", "cmd") else (shell,)):
        try:
            r = parse_raw_command(cmd, sh)
        except Exception as e:
            r = {"ok": False, "error": str(e)}
        if r.get("ok") and r.get("jobs") and (best is None or len(r["jobs"]) > len(best[1]["jobs"])):
            best = (sh, r)
        elif first_err is None and not (r.get("ok") and r.get("jobs")):
            first_err = (sh, r.get("error") or "no render command found in it")
    if best:
        sh, r = best
        notes = list(r.get("notes") or []) + [f"skipped: {x}" for x in (r.get("skipped") or [])]
        return {"ok": True, "kind": "cli", "shell": sh, "jobs": [dict(j) for j in r["jobs"]], "notes": notes}
    sh, err = first_err or ("ps", "could not read it")
    sh = shell if shell in ("ps", "cmd") else sh
    return {"ok": True, "kind": "raw", "shell": sh, "notes": [f"can't turn this into normal jobs ({err}) - it will be added as ONE RAW job and run as typed"],
            "jobs": [{"render_mode": "raw", "raw_shell": sh, "raw_cmd": cmd, "blend_path": "", "name": "IMPORTED COMMAND"}]}


def port_make_jobs(res):
    """Parsed import -> full job dicts ready for the queue."""
    made = []
    for jf in res["jobs"]:
        if jf.get("render_mode") == "raw":
            job = {
                "id": uuid.uuid4().hex[:8], "blend_path": "", "name": jf.get("name") or "IMPORTED COMMAND", "render_mode": "raw",
                "raw_cmd": jf["raw_cmd"], "raw_shell": jf.get("raw_shell") or "ps", "enabled": jf.get("enabled", True), "status": "ready",
                "frame_start": 1, "frame_end": 1, "frame_step": 1, "single_frame": 1,
                "scene_name": "", "scenes_list": [], "samples": 0, "scene_samples": 0,
                "output_path": "", "out_dir": "", "out_name": "", "engine": "SCENE", "scene_engine": "",
                "res": "?", "format": "", "format_override": "SCENE", "skip_existing": False, "alpha": False,
                "extra_args": "", "last_frame": None, "blend_flags": {},
            }
        else:
            job = new_job_fields(jf["blend_path"])
            job.update(jf)
            job["from_raw"] = True                         # READ FILE must not overwrite what was imported
            sh = res.get("shell") or "ps"
            job["raw_shell"] = sh
            job["output_path"] = resolve_output(job)
            try:
                job["raw_cmd"] = fmt_cmd(build_command(STATE["blender_exe"], job), sh)
            except Exception:
                job["raw_cmd"] = ""
        made.append(job)
    return made


# ================= RECIPES: saved settings / saved queues, one small file each =================
# They live in the "recipes" folder next to this file and never go to git. Copy the files to another PC
# to share them. A SETTINGS recipe has no paths and can be applied to any job; a QUEUE recipe is a
# saved queue (the same text as EXPORT) and is added to the queue as it is.
RECIPE_DIR = os.path.join(APP_DIR, "recipes")
RECIPE_MARK = "blnd_crunch_recipe"
RECIPE_NO = ("blend_path", "name", "out_dir", "script_path", "raw_cmd", "raw_shell", "enabled", "lock")   # never in a settings recipe


def recipe_path(file):
    """File name from the page -> full path inside the recipes folder, or None."""
    if not isinstance(file, str) or file != os.path.basename(file) or not file.lower().endswith(".json") or file.startswith("."):
        return None
    p = os.path.join(RECIPE_DIR, file)
    return p if os.path.isfile(p) else None


def recipe_read(path):
    """-> {"kind": "settings" | "queue", "name", "settings" | "text", "count"}; ValueError if it is not a recipe."""
    with open(path, "r", encoding="utf-8-sig") as f:
        text = f.read(600000)
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError("not valid JSON")
    if not isinstance(data, dict):
        raise ValueError("not a recipe")
    name = str(data.get("name") or os.path.splitext(os.path.basename(path))[0])[:80]
    if RECIPE_MARK in data:
        st, _ = port_clean_fields({k: v for k, v in (data.get("settings") or {}).items() if k not in RECIPE_NO} if isinstance(data.get("settings"), dict) else None, "", "recipe")
        if not st:
            raise ValueError("no settings in it")
        return {"kind": "settings", "name": name, "settings": st, "count": len(st)}
    if PORT_MARK in data:
        res = port_parse(text)
        if not res.get("ok"):
            raise ValueError(res.get("error") or "no jobs in it")
        return {"kind": "queue", "name": name, "text": text, "count": len(res["jobs"])}
    raise ValueError("not a recipe")


def recipe_list():
    out = []
    try:
        files = sorted(f for f in os.listdir(RECIPE_DIR) if f.lower().endswith(".json") and not f.startswith("."))
    except OSError:
        files = []
    for f in files[:300]:
        try:
            r = recipe_read(os.path.join(RECIPE_DIR, f))
            out.append({"file": f, "name": r["name"], "kind": r["kind"], "count": r["count"],
                        "keys": sorted(r["settings"]) if r["kind"] == "settings" else []})
        except (ValueError, OSError) as e:
            out.append({"file": f, "name": f, "kind": "bad", "count": 0, "keys": [], "error": str(e)[:120]})
    return out


def recipe_save(name, data):
    """Write recipes/<name>.json (never over an existing file: a number is added). -> file name."""
    name = re.sub(r"\s+", " ", str(name or "")).strip()[:60]
    slug = re.sub(r"[^\w \-.()]", "", name).strip(" .") or "recipe"
    if not name:
        raise ValueError("give the recipe a name")
    os.makedirs(RECIPE_DIR, exist_ok=True)
    file, n = slug + ".json", 1
    while os.path.exists(os.path.join(RECIPE_DIR, file)):
        n += 1
        file = f"{slug} ({n}).json"
    data = dict(data, name=name)
    tmp = os.path.join(RECIPE_DIR, file + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, os.path.join(RECIPE_DIR, file))
    return file


def job_folders(job):
    """(blend file, output folder) of a job, as full Windows paths ('' = unknown).
    RAW jobs are read through the RAW -> JOB parser; a job without its own OUT uses the .blend's output."""
    src = job
    if job.get("render_mode") == "raw":
        try:
            res = parse_raw_command((job.get("raw_cmd") or "")[:200000], job.get("raw_shell") or "ps", half_open=True)
        except Exception:
            res = {"ok": False}
        if res.get("ok") and res.get("jobs"):
            src = dict(new_job_fields(""), **res["jobs"][0])
            src.setdefault("blend_out_dir", job.get("blend_out_dir", ""))
            src.setdefault("blend_out_name", job.get("blend_out_name", ""))
        else:
            src = dict(job, out_dir="", out_name="")
    blend = (src.get("blend_path") or job.get("blend_path") or "").strip().strip('"')
    out = "" if job.get("lock") and job.get("render_mode") != "raw" else resolve_output(src)
    if not out:                                            # the .blend's own output path (read by PROBE)
        d, n = (src.get("blend_out_dir") or "").strip(), (src.get("blend_out_name") or "").strip()
        out = ntpath.join(d, n) if d and n else (d + "\\" if d else n)
    folder = ""
    if out:
        if out.startswith("//"):                           # Blender's "next to the .blend file"
            out = ntpath.join(ntpath.dirname(blend), out[2:]) if blend else ""
        if out:
            folder = out.rstrip("\\/") if out.endswith(("\\", "/")) else ntpath.dirname(out)
            folder = ntpath.normpath(folder) if folder else ""
            if folder and job.get("preview") and job.get("render_mode") != "raw" and not job.get("lock"):
                folder = ntpath.join(folder, "_preview")
    return blend, folder


def folder_plan(folder):
    """What OPEN does with an output folder: ('open', folder) / ('create', nearest existing parent) /
    ('nowhere', reason). Only a full path whose drive (or network share) exists can be created."""
    if not folder or not ntpath.isabs(folder) or ".." in re.split(r"[\\/]", folder):
        return "nowhere", "OUT is not a full path (like C:\\renders\\shot) - can't tell where that folder is: " + (folder or "(empty)")
    if os.path.isdir(folder):
        return "open", folder
    if os.path.exists(folder):
        return "nowhere", "A file with this name is in the way: " + folder
    drive = ntpath.splitdrive(folder)[0]
    if not drive or not os.path.isdir(drive + "\\"):
        what = f"Network folder {drive} can't be reached from" if drive.startswith(("\\\\", "//")) else f"Drive {drive or '?'} does not exist on"
        return "nowhere", f"{what} this PC. Set another OUT folder."
    parent = folder
    while True:
        up = ntpath.dirname(parent)
        if up == parent:
            return "nowhere", "No part of this path exists on this PC. Set another OUT folder."
        parent = up
        if os.path.isdir(parent):
            return "create", parent
        if os.path.exists(parent):
            return "nowhere", "A file with this name is in the way: " + parent


def preview_values(job):
    """PREVIEW quality of a job: (resolution %, samples, noise threshold) - cleaned."""
    def num(k, d, lo, hi, cast):
        try:
            v = cast(str(job.get(k, d)).replace(",", "."))
        except (TypeError, ValueError):
            v = d
        return min(hi, max(lo, v))
    return num("preview_pct", 40, 5, 100, lambda x: int(float(x))), num("preview_samples", 100, 1, 100000, lambda x: int(float(x))), num("preview_thr", 0.03, 0.0, 1.0, float)


def preview_expr(job):
    """PREVIEW switch: smaller picture, fewer samples, frames go to a _preview subfolder (the full-quality
    frames are never overwritten). In memory only - the .blend is not changed."""
    pct, smp, thr = preview_values(job)
    cyc = f"setattr(s.cycles,'samples',{smp})" + (f", setattr(s.cycles,'use_adaptive_sampling',True), setattr(s.cycles,'adaptive_threshold',{thr})" if thr > 0 else "")
    return (f"s.render.resolution_percentage={pct}; (({cyc}) if hasattr(s,'cycles') else None); "
            f"(setattr(s.eevee,'taa_render_samples',{smp}) if hasattr(s,'eevee') else None); "
            "_o=__import__('os').path; _p=bpy.path.abspath(s.render.filepath); "
            "s.render.filepath=_o.join(_o.dirname(_p),'_preview',_o.basename(_p)); print('[CRUNCH] PREVIEW quality ->', s.render.filepath, flush=True)")


def resolve_output(job):
    """OUT FOLDER + NAME -> the path given to Blender's -o ('' = keep the .blend's own output)."""
    folder = (job.get("out_dir") or "").strip().strip('"')
    name = (job.get("out_name") or "").strip().strip('"')
    if not folder and not name:
        return ""
    fmt = (job.get("format_override") or "SCENE").upper()
    if fmt == "SCENE":
        fmt = (job.get("format") or "").upper()
    if name and "#" not in name and fmt != "FFMPEG":
        if not name.endswith(("_", "-", ".", " ")):
            name += "_"                     # misty -> misty_0001.png
        name += "####"                      # frame number
    if not folder:
        return "//" + name                  # next to the .blend file
    if not name:
        return folder.rstrip("\\/") + "\\"   # just frame numbers: 0001.png ... inside the folder
    return ntpath.join(folder, name)


EXR_CODECS = ("NONE", "ZIP", "PIZ", "DWAA", "DWAB", "HTJ2K", "ZIPS", "RLE", "PXR24", "B44", "B44A")
TIFF_CODECS = ("NONE", "DEFLATE", "LZW", "PACKBITS")
# What Blender (5.x) offers per format in Render > Output (checked against the Python API)
FORMAT_SPECS = {
    "PNG": {"color": ("BW", "RGB", "RGBA"), "depth": ("8", "16"), "compression": True},
    "JPEG": {"color": ("BW", "RGB"), "quality": True},
    "WEBP": {"color": ("BW", "RGB", "RGBA"), "quality": True},
    "AVIF": {"color": ("RGB", "RGBA"), "depth": ("8", "10", "12"), "quality": True},
    "TIFF": {"color": ("BW", "RGB", "RGBA"), "depth": ("8", "16"), "codec": TIFF_CODECS, "codec_prop": "tiff_codec"},
    "OPEN_EXR": {"color": ("BW", "RGB", "RGBA"), "depth": ("16", "32"), "codec": EXR_CODECS, "codec_prop": "exr_codec", "quality": True},
    "OPEN_EXR_MULTILAYER": {"color": ("BW", "RGB", "RGBA"), "depth": ("16", "32"), "codec": EXR_CODECS, "codec_prop": "exr_codec", "quality": True},
}


def job_stages(job):
    """STAGES: [{start, end, on: [collections], off: [collections]}] - cleaned and sorted by start."""
    out = []
    for st in job.get("stages") or []:
        try:
            a, b = int(st.get("start")), int(st.get("end"))
        except (TypeError, ValueError, AttributeError):
            continue
        if b < a:
            continue
        on = [str(n) for n in (st.get("on") or []) if str(n).strip()]
        off = [str(n) for n in (st.get("off") or []) if str(n).strip() and str(n) not in on]
        out.append({"start": a, "end": b, "on": on, "off": off})
    return sorted(out, key=lambda x: x["start"])


def stage_info(job):
    st = job_stages(job)
    return min(x["start"] for x in st), max(x["end"] for x in st), sum(x["end"] - x["start"] + 1 for x in st)


# only picture files Blender writes as frames are ever checked / set aside
FRAME_EXT = (".png", ".jpg", ".jpeg", ".exr", ".tif", ".tiff", ".webp", ".avif", ".bmp", ".tga", ".jp2", ".j2c", ".dpx", ".cin", ".hdr", ".rgb", ".sgi")


def frame_file_re(job):
    """Regex for the frame files of a job in its output folder; group 1 = the frame number."""
    out = "" if job.get("lock") else resolve_output(job)
    base = ntpath.basename(out) if out else (job.get("blend_out_name") or "")
    if "#" in base:
        parts = re.split(r"#+", base, maxsplit=1)
        body = re.escape(parts[0]) + r"(\d+)" + re.escape(parts[1].replace("#", ""))
    else:
        body = re.escape(base) + r"(\d+)"
    return re.compile("^" + body + r"\.\w+$", re.I)


def _frame_damaged(path, size, sizes_same_ext):
    """'' if the frame file looks fine, else a short reason. Cheap checks only (no Blender)."""
    if size == 0:
        return "0 bytes"
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".png", ".jpg", ".jpeg"):
            with open(path, "rb") as f:
                f.seek(max(0, size - 64))
                tail = f.read()
            if ext == ".png" and b"IEND" not in tail:
                return "the PNG is cut off"
            if ext != ".png" and b"\xff\xd9" not in tail:
                return "the JPEG is cut off"
    except OSError:
        return ""
    if len(sizes_same_ext) >= 3:
        med = sorted(sizes_same_ext)[len(sizes_same_ext) // 2]
        if size < med * 0.5:
            return f"much smaller than the other frames ({size // 1024} KB, they are about {med // 1024} KB)"
    return ""


def heal_broken_frames(job, resume_from=None):
    """Before continuing a render: look at the frame files that were being written when the last run
    stopped (the two newest, and any empty file). A damaged one is renamed to *.broken, so it is rendered
    again instead of being skipped. -> the frame to continue from (may be earlier than resume_from)."""
    try:
        folder = job_folders(job)[1]
        if not folder or not os.path.isdir(folder):
            return resume_from
        rx = frame_file_re(job)
        files = []
        with os.scandir(folder) as it:
            for e in it:
                m = rx.match(e.name)
                if m and e.name.lower().endswith(FRAME_EXT) and e.is_file():
                    st = e.stat()
                    files.append((int(m.group(1)), e.path, st.st_size, st.st_mtime))
        if not files:
            return resume_from
        newest = sorted(files, key=lambda x: x[3])[-2:]
        seen = job.setdefault("heal_seen", [])
        for fr, path, size, mt in files:
            is_new = (fr, path, size, mt) in newest
            if size != 0 and not is_new:
                continue
            ext = os.path.splitext(path)[1].lower()
            others = [x[2] for x in files if x[1] != path and x[2] > 0 and os.path.splitext(x[1])[1].lower() == ext]
            why = _frame_damaged(path, size, others if is_new else [])
            name = os.path.basename(path)
            if why.startswith("much smaller"):
                if name in seen:                           # already re-rendered once and it came out small again: it is fine
                    continue
                seen.append(name); del seen[:-50]
            if not why:
                continue
            try:
                os.replace(path, path + ".broken")
            except OSError as e:
                push_log(f"[CHECK] frame {fr} looks damaged ({why}) but the file can't be moved: {e}", "warn")
                continue
            push_log(f"[CHECK] frame {fr} looks damaged ({why}) - kept as {name}.broken, it will be rendered again", "warn")
            if resume_from is not None and fr < resume_from:
                resume_from = fr
    except Exception as e:
        push_log(f"[CHECK] could not check the last frames: {e}", "warn")
    return resume_from


def overwrite_check(queue):
    """Before LAUNCH: which jobs would replace frame files that are already on disk?
    -> [{"id", "name", "folder", "count", "first", "last", "locked"}]. RAW jobs can't be checked."""
    found = []
    for job in queue:
        if not job.get("enabled") or job.get("status") not in ("ready", "paused", "probing", "error") or job.get("render_mode") == "raw":
            continue
        locked = bool(job.get("lock"))
        if not locked and job.get("skip_existing"):
            continue                                       # existing frames are skipped, never replaced
        if (job.get("blend_flags") or {}).get("overwrite") is False:
            continue                                       # Overwrite is off in the .blend itself
        try:
            folder = job_folders(job)[1]
            if not folder or not os.path.isdir(folder):
                continue
            frames, rx = _job_frames(job), frame_file_re(job)
            lo = job.get("resume_at") if job.get("status") == "paused" else None
            hit = []
            with os.scandir(folder) as it:
                for e in it:
                    m = rx.match(e.name)
                    if not m or not e.name.lower().endswith(FRAME_EXT):
                        continue
                    fr = int(m.group(1))
                    if (frames is None or fr in frames) and (lo is None or fr >= int(lo)):
                        hit.append(fr)
            if hit:
                found.append({"id": job["id"], "name": job.get("name") or "?", "folder": folder, "count": len(hit),
                              "first": min(hit), "last": max(hit), "locked": locked})
        except Exception:
            continue
    return found


def stage_frames_before(job, frame):
    """Frames of all stages that come before `frame` (already rendered when resuming there)."""
    done = set()
    for x in job_stages(job):
        done.update(range(x["start"], min(x["end"] + 1, frame)))
    return done


def _coll_expr(st, touched, file_state):
    """Python for one stage: listed collections ON / OFF (render camera icon); collections that other
    stages touch go back to the state saved in the .blend, so every stage starts clean."""
    parts = []
    for n in touched:
        if n in st["on"]:
            hide = False
        elif n in st["off"]:
            hide = True
        elif n in file_state:
            hide = not file_state[n]
        else:
            continue
        parts.append(f"(setattr(bpy.data.collections[{n!r}],'hide_render',{hide}) if {n!r} in bpy.data.collections else print('[CRUNCH] collection not found:', {n!r}))")
    return "import bpy; " + "; ".join(parts) if parts else ""


def split_args(text):
    """Arguments line -> list, keeping "quoted parts" together (Windows paths keep their backslashes)."""
    return [a if a else b for a, b in re.findall(r'"([^"]*)"|(\S+)', text or "")]


# ---------------------------------------------------------------------------
# RAW -> JOB converter: reads a CMD / PowerShell command (or a whole small script)
# and turns every Blender call in it into a normal queue job. Anything that has no
# field in the tool is kept as EXTRA PYTHON / FLAGS / SCRIPT ARGS, so nothing is lost.
# ---------------------------------------------------------------------------
RAW_SKIP_WORDS = {"write-host", "write-output", "echo", "cls", "clear", "pause", "exit", "return", "rem",
                  "pushd", "popd", "title", "color", "chcp", "start-sleep", "timeout", "rundll32", "shutdown",
                  "test-path", "setlocal", "endlocal", "@echo"}
RAW_LOOP_RE = re.compile(r"^\s*(foreach|for|while|do|function|goto|switch|try|until)\b|^\s*:\w", re.I)


def _raw_split_statements(text, shell):
    """Script text -> statements (newlines, ';', '&&', and '&' in CMD), quotes / braces / parens respected."""
    t = text.replace("\r\n", "\n")
    t = re.sub(r"[`^]\n", " ", t) if shell == "ps" else re.sub(r"\^\n", " ", t)
    s = t.strip()
    m = re.match(r"^&?\s*\{(.*)\}\s*$", s, re.S)      # & { ... } wrapper from PowerShell blocks
    if m and shell == "ps":
        s = m.group(1)
    out, cur, q, depth, i = [], [], None, 0, 0
    while i < len(s):
        ch = s[i]
        if q:
            cur.append(ch)
            if shell == "ps" and ch == "`" and i + 1 < len(s):
                cur.append(s[i + 1]); i += 2; continue
            if ch == q:
                q = None
        elif ch == '"' or (ch == "'" and shell == "ps"):
            q = ch; cur.append(ch)
        elif ch in "{(":
            depth += 1; cur.append(ch)
        elif ch in "})":
            depth = max(0, depth - 1); cur.append(ch)
        elif depth == 0 and (ch == "\n" or ch == ";" or s.startswith("&&", i)
                             or (shell == "cmd" and ch == "&" and not "".join(cur).rstrip().endswith(">"))):
            out.append("".join(cur)); cur = []
            if s.startswith("&&", i):
                i += 1
        else:
            cur.append(ch)
        i += 1
    out.append("".join(cur))
    return [x.strip() for x in out if x.strip()]


def _raw_expand(text, vars_, shell, in_single=False):
    if shell == "cmd":
        return re.sub(r"%(\w+)%", lambda m: vars_.get(m.group(1).lower(), os.environ.get(m.group(1), m.group(0))), text)
    if in_single:
        return text

    def rep(m):
        name = m.group(1) or m.group(2)
        if name.lower().startswith("env:"):
            if name[4:] not in os.environ:
                vars_.setdefault("?", []).append(name)
            return os.environ.get(name[4:], "")
        v = vars_.get(name.lower())
        if v is None:
            vars_.setdefault("?", []).append(name)      # unknown or computed variable
            return m.group(0)
        return v
    return re.sub(r"\$\{([^}]+)\}|\$([A-Za-z_][\w:]*)", rep, text)


def _raw_tokens(stmt, vars_, shell):
    """One statement -> argv list, like Windows / PowerShell would pass it to blender.exe."""
    if shell == "cmd":
        stmt = _raw_expand(stmt, vars_, "cmd")
    toks, cur, have, i, n = [], [], False, 0, len(stmt)
    while i < n:
        ch = stmt[i]
        if ch.isspace():
            if have:
                toks.append("".join(cur)); cur = []; have = False
            i += 1; continue
        if shell == "ps" and ch == "#" and not have:
            break
        have = True
        if ch == "'" and shell == "ps":
            j = i + 1; buf = []
            while j < n:
                if stmt[j] == "'" and j + 1 < n and stmt[j + 1] == "'":
                    buf.append("'"); j += 2; continue
                if stmt[j] == "'":
                    break
                buf.append(stmt[j]); j += 1
            cur.append("".join(buf)); i = j + 1; continue
        if ch == '"':
            j = i + 1; buf = []
            while j < n:
                c = stmt[j]
                if shell == "ps" and c == "`" and j + 1 < n:
                    buf.append({'"': "\x00", "$": "\x01"}.get(stmt[j + 1], stmt[j + 1])); j += 2; continue
                if c == "\\":
                    k = j
                    while k < n and stmt[k] == "\\":
                        k += 1
                    nb = k - j
                    if k < n and stmt[k] == '"' and shell == "cmd":
                        closing = (k + 1 >= n) or stmt[k + 1].isspace()
                        if nb % 2 == 1 and not closing:
                            buf.append("\\" * (nb // 2) + '"'); j = k + 1; continue
                        buf.append("\\" * (nb // 2 if nb % 2 == 0 else nb)); j = k; continue
                    buf.append("\\" * nb); j = k; continue
                if c == '"':
                    if shell == "ps" and j + 1 < n and stmt[j + 1] == '"':
                        buf.append('"'); j += 2; continue
                    break
                buf.append(c); j += 1
            piece = "".join(buf)
            if shell == "ps":
                piece = _raw_expand(piece, vars_, "ps").replace("\\\x00", '"').replace("\x00", '"').replace('\\"', '"').replace("\x01", "$")
            cur.append(piece); i = j + 1; continue
        if shell == "ps" and ch == "`" and i + 1 < n:
            cur.append(stmt[i + 1]); i += 2; continue
        j = i
        stops = "\"'`" if shell == "ps" else '"'
        while j < n and not stmt[j].isspace() and stmt[j] not in stops:
            j += 1
        if j == i:
            j = i + 1
        piece = stmt[i:j]
        if shell == "ps":
            piece = _raw_expand(piece, vars_, "ps")
        cur.append(piece); i = j
    if have:
        toks.append("".join(cur))
    return toks


def _py_top_split(expr):
    out, cur, q, depth, esc = [], [], None, 0, False
    for ch in expr:
        if q:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == q:
                q = None
            continue
        if ch in "'\"":
            q = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == ";" and depth == 0:
            out.append("".join(cur).strip()); cur = []; continue
        cur.append(ch)
    out.append("".join(cur).strip())
    return [x for x in out if x]


def _py_top_colon(st):
    """True if the statement has ':' outside strings / brackets (for, if, def, lambda ...)."""
    q, depth, esc = None, 0, False
    for ch in st:
        if q:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == q:
                q = None
        elif ch in "'\"":
            q = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == ":" and depth == 0:
            return True
    return False


_PY_STR = r"""('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")"""
_B64_EXEC_RE = re.compile(r"exec\(\s*base64\.b64decode\(\s*'([A-Za-z0-9+/=]+)'\s*\)\.decode\(\s*'utf-8'\s*\)\s*\)")
_COLL_RE = re.compile(r"^\(?\s*setattr\(\s*bpy\.data\.collections\[\s*" + _PY_STR + r"\s*\]\s*,\s*'hide_render'\s*,\s*(True|False)\s*\)")
_COLL_RE2 = re.compile(r"^bpy\.data\.collections\[\s*" + _PY_STR + r"\s*\]\.hide_render\s*=\s*(True|False)$")


def _raw_read_expr(expr, f, colls, leftover):
    """Our own --python-expr pieces -> job fields; collection switches -> colls; the rest -> leftover."""
    m = _B64_EXEC_RE.search(expr)
    if m:
        try:
            leftover.append(base64.b64decode(m.group(1)).decode("utf-8"))
            expr = re.sub(r"\bimport bpy, base64\b", "import bpy", expr[:m.start()] + expr[m.end():])
        except Exception:
            pass
    parts = _py_top_split(expr)
    if any(_py_top_colon(x) for x in parts):      # for / if / def ...: cutting at ';' would change what the code does
        keep = re.sub(r"^\s*import bpy\s*;\s*", "", expr).strip()
        if keep:
            leftover.append(keep)
        return
    local, alias = [], []
    for st in parts:
        n = st.replace("bpy.context.scene.render.image_settings.", "im.").replace("s.render.image_settings.", "im.")
        n = n.replace("bpy.context.scene.", "s.").replace(" ", "")
        if re.fullmatch(r"importbpy|s=bpy\.context\.scene|s=s|im=(s\.render\.image_settings|bpy\.context\.scene\.render\.image_settings)", n) \
                or n.startswith("print('__BLND_RANGE__'"):
            if n.startswith(("s=bpy", "im=")):
                alias.append(st)        # code kept below may use these short names
            continue
        mm = _COLL_RE.match(st) or _COLL_RE2.match(st.strip())
        if mm:
            import ast
            colls[ast.literal_eval(mm.group(1))] = (mm.group(2) == "False")      # True = renders
            continue
        if n == "s.render.use_overwrite=False":
            f["skip_existing"] = True; continue
        if n == "s.render.use_overwrite=True":
            f["skip_existing"] = False; continue
        mm = re.fullmatch(r"\(?setattr\(s\.(cycles,'samples'|eevee,'taa_render_samples'),(\d+)\).*", n)
        if mm:
            f["samples"] = int(mm.group(2)); continue
        if n == "s.render.film_transparent=True":
            f["alpha"] = True; continue
        if n.startswith("(setattr(s.cycles,'film_transparent_glass',True)") or n.startswith("(setattr(im,'color_mode','RGBA')ifim.file_format"):
            continue
        mm = re.fullmatch(r"s\.render\.use_persistent_data=(True|False)", n)
        if mm:
            f["persistent"] = "on" if mm.group(1) == "True" else "off"; continue
        mm = re.fullmatch(r"\(?setattr\(s\.cycles,'(use_adaptive_sampling|use_denoising)',(True|False)\).*", n)
        if mm:
            f["adaptive" if mm.group(1) == "use_adaptive_sampling" else "denoise"] = "on" if mm.group(2) == "True" else "off"; continue
        mm = re.fullmatch(r"\(?setattr\(s\.cycles,'adaptive_threshold',([0-9.eE+-]+)\).*", n)
        if mm:
            f["adaptive_thr"] = mm.group(1); continue
        mm = re.fullmatch(r"im\.(color_mode|color_depth|exr_codec|tiff_codec)='(\w+)'", n)
        if mm:
            f[{"color_mode": "fmt_color", "color_depth": "fmt_depth"}.get(mm.group(1), "fmt_codec")] = mm.group(2); continue
        mm = re.fullmatch(r"im\.(quality|compression)=(\d+)", n)
        if mm:
            if mm.group(1) == "quality":
                f["fmt_quality"] = int(mm.group(2))
            else:
                f["fmt_compression"] = mm.group(2)
            continue
        local.append(st)
    if local:
        leftover.extend(alias + local)


def _raw_blender_call(argv, cwd, notes):
    """argv of one Blender call -> {fields, actions, exe} or raises ValueError."""
    exe, args = argv[0], argv[1:]
    f = {}
    actions, colls, leftover, flags, after = [], {}, [], [], []
    cur_s = cur_e = None
    cur_j = 1
    blend = None
    i = 0

    def absp(p):
        if not p or p.startswith("//") or ntpath.isabs(p):
            return p
        if not cwd:
            notes.append(f"relative path kept as it is (no cd before it): {p}")
            return p
        return os.path.normpath(os.path.join(cwd, p))

    def num(flag, v):
        if not re.fullmatch(r"-?\d+", v or ""):
            raise ValueError(f"{flag} {v}: only plain frame numbers can be converted (no +N / relative values)")
        return int(v)
    ordered = ("-S", "--scene", "-E", "--engine", "-F", "--render-format", "-o", "--render-output", "-P", "--python")
    early = False
    while i < len(args):
        a = args[i]
        nxt = args[i + 1] if i + 1 < len(args) else None
        if a == "--":
            after = args[i + 1:]; break
        mr = re.fullmatch(r"(?:\d|\*)?>>?(.*)", a)
        if mr or a == "|":
            notes.append("output redirection / pipe ( > file, | ... ) is dropped - the tool keeps its own log")
            if a == "|":
                break
            i += 1 if mr.group(1) else 2
            continue
        if a in ordered and actions:
            raise ValueError(f"{a} comes after -a / -f (or changes between renders): Blender applies options in order - keep it as RAW, or move it before -a")
        if (a in ordered or a == "--python-expr") and blend is None:
            early = True
        if a in ("-b", "--background"):
            pass
        elif a in ("-S", "--scene") and nxt is not None:
            f["scene_name"] = nxt; i += 1
        elif a in ("-E", "--engine") and nxt is not None:
            eng = {"EEVEE": "BLENDER_EEVEE", "WORKBENCH": "BLENDER_WORKBENCH"}.get(nxt.upper(), nxt.upper())
            if eng in ("CYCLES", "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "BLENDER_WORKBENCH"):
                f["engine"] = eng
            else:
                flags += [a, nxt]
            i += 1
        elif a in ("-F", "--render-format") and nxt is not None:
            fmt = nxt.upper()
            if fmt in ("PNG", "JPEG", "OPEN_EXR", "OPEN_EXR_MULTILAYER", "FFMPEG", "WEBP", "TIFF", "AVIF"):
                f["format_override"] = fmt
            else:
                flags += [a, nxt]
            i += 1
        elif a in ("-o", "--render-output") and nxt is not None:
            f["_out"] = absp(nxt); i += 1
        elif a in ("-s", "--frame-start") and nxt is not None:
            cur_s = num(a, nxt); i += 1
        elif a in ("-e", "--frame-end") and nxt is not None:
            cur_e = num(a, nxt); i += 1
        elif a in ("-j", "--frame-jump") and nxt is not None:
            cur_j = max(1, num(a, nxt)); i += 1
        elif a in ("-a", "--render-anim"):
            actions.append({"s": cur_s, "e": cur_e, "j": cur_j, "colls": dict(colls)})
        elif a in ("-f", "--render-frame") and nxt is not None:
            if not re.fullmatch(r"\d+", nxt):
                raise ValueError(f"-f {nxt}: frame lists / ranges / relative frames are not supported - use -s / -e")
            actions.append({"s": int(nxt), "e": int(nxt), "j": 1, "colls": dict(colls), "single": True}); i += 1
        elif a in ("-P", "--python") and nxt is not None:
            f["script_path"] = (f["script_path"] + "; " if f.get("script_path") else "") + absp(nxt); i += 1
        elif a == "--python-expr" and nxt is not None:
            snap = (dict(f), len(leftover))
            _raw_read_expr(nxt, f, colls, leftover); i += 1
            if actions and snap != (f, len(leftover)):
                raise ValueError("--python-expr with settings / code between or after renders can't be converted - keep it as RAW")
        elif a == "--factory-startup":
            notes.append("--factory-startup: that is the global FACTORY-STARTUP checkbox at the top (not changed)")
        elif a.lower().endswith(".blend") and not a.startswith("-"):
            if blend is not None:
                raise ValueError("two .blend files in one Blender call")
            blend = absp(a)
        elif a in ("-t", "--threads") and nxt is not None:
            flags += [a, nxt]; i += 1
        else:
            flags.append(a)
        i += 1
    if not blend:
        raise ValueError("no .blend file in this Blender call")
    if not ntpath.isabs(blend):
        raise ValueError(f"the .blend path is relative ({blend}) and there is no cd before it - the tool can't know the folder")
    if not actions:
        raise ValueError("this Blender call renders nothing (no -a / -f)")
    if early:
        notes.append("some options stand before the .blend in the command (Blender resets them when the file loads) - the job applies them after loading")
    f["blend_path"] = blend
    if flags:
        f["extra_args"] = " ".join(f'"{x}"' if " " in x else x for x in flags)
    if after:
        quoted = " ".join(f'"{x}"' if (" " in x or not x) else x for x in after)
        if f.get("script_path"):
            f["script_args"] = quoted
        else:
            f["extra_args"] = (f.get("extra_args", "") + " -- " + quoted).strip()
    if leftover:
        f["py_code"] = "\n".join(leftover)
    return {"fields": f, "actions": actions, "exe": exe}


def _raw_call_to_job(call, notes, half_open=False):
    f = dict(call["fields"])
    acts = call["actions"]
    out = f.pop("_out", None)
    if out:
        d, nm = split_out(out)
        if out.startswith("//") and "/" not in out[2:] and "\\" not in out[2:]:
            d, nm = "", out[2:]
        elif out.startswith("//"):
            d = out[:max(out.rfind("/"), out.rfind("\\"))]
            nm = out[len(d) + 1:]
        if nm and "#" not in nm and (f.get("format_override") or "") != "FFMPEG":
            nm += "####"            # keep Blender's own naming: name0001.png, not name_0001.png
        f["out_dir"], f["out_name"] = d, nm
    any_colls = any(a["colls"] for a in acts)
    if len(acts) == 1 and not any_colls:
        a = acts[0]
        if a.get("single"):
            f.update(render_mode="single", single_frame=a["s"])
        elif a["s"] is None and a["e"] is None:
            f["render_mode"] = "scene"
            if a["j"] != 1:
                notes.append(f"-j {a['j']} without -s / -e: STEP is not used in SCENE DEFAULT - switch MODE to CUSTOM RANGE and set STEP")
        else:
            if a["s"] is None or a["e"] is None:
                if half_open:      # progress probe: the missing end comes from the .blend
                    f["render_mode"] = "scene"
                    f["_half"] = {"s": a["s"], "e": a["e"], "j": a["j"]}
                    return f
                raise ValueError("only -s or only -e was given: Blender renders to / from the scene's own "
                                 "end, which the tool can't know - give both, or keep it as RAW")
            f.update(render_mode="anim", frame_start=a["s"], frame_end=a["e"], frame_step=a["j"])
            f["keep_range"] = True
    elif len(acts) == 1 and acts[0]["s"] is None and acts[0]["e"] is None:
        lines = ["import bpy"]
        for n, v in acts[0]["colls"].items():
            lines += [f"c = bpy.data.collections.get({n!r})", f"if c: c.hide_render = {not v}"]
        f["py_code"] = "\n".join(lines + ([f["py_code"]] if f.get("py_code") else []))
        f["render_mode"] = "scene"
        notes.append("collection switches are kept as EXTRA PYTHON (the command has no frame range, so no STAGES)")
    else:
        stages = []
        for a in acts:
            if a["s"] is None or a["e"] is None:
                raise ValueError("several renders in one call need -s and -e for each of them")
            if a["j"] != 1:
                raise ValueError("-j (step) with several renders in one call is not supported")
            on = [n for n, v in a["colls"].items() if v]
            off = [n for n, v in a["colls"].items() if not v]
            stages.append({"start": a["s"], "end": a["e"], "on": on, "off": off})
        f.update(render_mode="anim", stages=stages, frame_start=stages[0]["start"], frame_end=stages[-1]["end"], keep_range=True)
    return f


def parse_raw_command(text, shell, half_open=False):
    """-> {"ok", "jobs": [fields], "notes": [...], "skipped": [...], "error"}
    half_open=True is only for the progress probe: -s without -e stays a scene job with _half bounds."""
    vars_, cwd, calls, notes, skipped, cwd_stack = {}, None, [], [], [], []
    heres, written = [], {}          # PowerShell here-strings (@' ... '@) and the files the command writes from them
    show = lambda x: re.sub(r"\x02HS\d+\x02", "@' ... '@", x)
    if shell == "ps":
        def _hs(m):
            if m.group(1) == '"' and re.search(r"[$`]", m.group(2)):
                return m.group(0)                     # expands variables: can't know the text
            heres.append(m.group(2).replace("\r\n", "\n"))
            return f"\x02HS{len(heres) - 1}\x02"
        text = re.sub(r"@(['\"])[ \t]*\r?\n(.*?)\r?\n\1@", _hs, text or "", flags=re.S)
    try:
        for st in _raw_split_statements(text or "", shell):
            low = st.lower()
            if low.startswith(("#", "rem ", "::")) or low == "rem":
                continue
            if RAW_LOOP_RE.search(st):
                raise ValueError(f"loops / functions can't be converted ({st[:40]}...) - keep it as RAW")
            mh = re.match(r"^\x02HS(\d+)\x02\s*\|\s*(set-content|out-file|sc)\b(.*)$", st, re.I | re.S)
            if mh:                                    # @' code '@ | Set-Content $py  -> remember what that file holds
                vars_["?"] = []
                tk = _raw_tokens(mh.group(3), vars_, "ps")
                unk, path, k = vars_.pop("?", []), None, 0
                while k < len(tk):
                    if tk[k].lower() == "-encoding":
                        k += 2; continue
                    if tk[k].startswith("-"):
                        k += 1; continue
                    path = tk[k]; break
                if path and not unk:
                    full = path if ntpath.isabs(path) or not cwd else ntpath.join(cwd, path)
                    written[ntpath.normcase(ntpath.normpath(full))] = heres[int(mh.group(1))]
                    skipped.append(st[:70]); continue
            if re.match(r"^(if|elseif|else)\b", low):
                if re.search(r"\bblender(\.exe)?\b", low) and re.search(r"\s-(a|f)\b|--render-(anim|frame)\b", low):
                    raise ValueError("a render inside if / else can't be converted - keep it as RAW")
                skipped.append(st[:70]); continue
            if shell == "ps":
                m = re.match(r"^\$([A-Za-z_]\w*)\s*=\s*(.+)$", st, re.S)
                if m:
                    rhs, val = m.group(2).strip(), None
                    if re.fullmatch(r"""'[^']*'|"(?:[^"`]|`.|"")*"|-?\d+(?:\.\d+)?|\$\{?[\w:]+\}?""", rhs, re.S):
                        vars_["?"] = []
                        val = "".join(_raw_tokens(rhs, vars_, "ps"))
                        if vars_.pop("?", None):
                            val = None
                    vars_[m.group(1).lower()] = val      # None = computed (Join-Path, +, a cmdlet ...): can't know the value
                    continue
            else:
                m = re.match(r'^set\s+"?(\w+)=(.*?)"?$', st, re.I)
                if m:
                    vars_[m.group(1).lower()] = _raw_expand(m.group(2), vars_, "cmd"); continue
            vars_["?"] = []
            toks = _raw_tokens(st, vars_, shell)
            unknown = vars_.pop("?", [])
            if toks and toks[0] == "&":
                toks = toks[1:]
            if shell == "cmd" and toks and toks[0].lstrip("@").lower() == "call":
                toks = toks[1:]
            if not toks:
                continue
            head = toks[0].lstrip("@").lower()
            if head in ("cd", "chdir", "set-location", "sl", "pushd", "push-location"):
                rest = [t for t in toks[1:] if t.lower() not in ("/d", "-path", "-literalpath")]
                if head.startswith("push"):
                    cwd_stack.append(cwd)
                if unknown or (shell == "cmd" and rest and re.search(r"%\w+%|%~\w", rest[0])):
                    cwd = None
                    notes.append(f"cd with a value the tool can't know: {st[:60]}")
                elif rest:
                    cwd = rest[0] if ntpath.isabs(rest[0]) or not cwd else os.path.join(cwd, rest[0])
                continue
            if head in ("popd", "pop-location"):
                cwd = cwd_stack.pop() if cwd_stack else cwd
                continue
            base = ntpath.basename(head)
            if base in ("blender", "blender.exe") or base.endswith("blender.exe"):
                if unknown or (shell == "ps" and "$(" in st):
                    what = ("$" + unknown[0]) if unknown else "$( ... )"
                    raise ValueError(f"{what} is not a plain value set in this command (unknown or computed) - can't convert, keep it as RAW")
                if any("\x02HS" in t for t in toks):
                    raise ValueError("a here-string (@' ... '@) inside a Blender call can't be converted - keep it as RAW")
                if shell == "cmd" and any(re.search(r"%\w+%|%~\w", t) for t in toks):
                    raise ValueError("the command has a %variable% that is not set in it - can't convert, keep it as RAW")
                calls.append(_raw_blender_call(toks, cwd, notes)); continue
            if head in RAW_SKIP_WORDS or head.startswith("write-"):
                skipped.append(st[:70])
                if head in ("shutdown", "rundll32"):
                    notes.append("sleep / shutdown after the render: use AFTER DONE at the top instead")
                continue
            skipped.append(st[:70])
            notes.append(f"not a Blender call, NOT converted: {st[:60]}")
        if not calls:
            raise ValueError("no Blender call found in this command")
        jobs = [_raw_call_to_job(c, notes, half_open) for c in calls]
        exes = {c["exe"] for c in calls}
        cur = resolve_exe(STATE.get("blender_exe", ""))
        for e in exes:
            if e.lower() not in ("blender", "blender.exe") and os.path.normcase(resolve_exe(e)) != os.path.normcase(cur or ""):
                notes.append(f"the command uses {e} - the tool will use the BLENDER picked at the top ({STATE.get('blender_exe')})")
        for jf in jobs:
            sp = jf.get("script_path")
            key = ntpath.normcase(ntpath.normpath(sp)) if sp else None
            if key in written:
                if jf.get("script_args"):
                    notes.append(f"the command itself writes {sp} - the job will NOT create it: save that script as a file first")
                else:
                    jf["py_code"] = written[key].strip("\n") + ("\n" + jf["py_code"] if jf.get("py_code") else "")
                    del jf["script_path"]
                    notes.append("the script that the command writes itself (@' ... '@ | Set-Content) is now the job's EXTRA PYTHON - no temp .py file needed")
        for jf in jobs:
            if not os.path.exists(jf["blend_path"]):
                notes.append(f"FILE NOT FOUND on this PC: {jf['blend_path']}")
            for sp in job_scripts(jf):
                if not os.path.exists(sp):
                    notes.append(f"SCRIPT NOT FOUND on this PC: {sp}")
        return {"ok": True, "jobs": jobs, "notes": [show(x) for x in dict.fromkeys(notes)], "skipped": [show(x) for x in skipped]}
    except (ValueError, IndexError) as e:
        return {"ok": False, "error": show(str(e)), "jobs": [], "notes": [show(x) for x in notes], "skipped": [show(x) for x in skipped]}
    except Exception as e:
        return {"ok": False, "error": f"could not read this command ({type(e).__name__}: {e})", "jobs": [], "notes": notes, "skipped": skipped}


_RAW_PROBING = set()


def raw_range_probe(job_id):
    """RAW command whose range comes from the .blend: ask the file in the background (same idea as
    READ FILE), so the bar can show a real total. Quietly gives up when it can't know."""
    with STATE_LOCK:
        if job_id in _RAW_PROBING:
            return
        _RAW_PROBING.add(job_id)
    text = None
    try:
        with STATE_LOCK:
            job = next((j for j in STATE["queue"] if j["id"] == job_id), None)
            if not job or job.get("render_mode") != "raw":
                return
            text, shell = job.get("raw_cmd") or "", job.get("raw_shell") or "ps"
            exe = resolve_exe(STATE.get("blender_exe", ""))
        res = parse_raw_command(text, shell, half_open=True)
        if not res.get("ok") or not res["jobs"]:
            return
        starts, ends, total, need = [], [], 0, []
        for jf in res["jobs"]:
            if jf.get("stages"):
                for st in jf["stages"]:
                    starts.append(st["start"]); ends.append(st["end"]); total += max(1, st["end"] - st["start"] + 1)
            elif jf.get("render_mode") == "single":
                starts.append(jf["single_frame"]); ends.append(jf["single_frame"]); total += 1
            elif jf.get("render_mode") == "anim":
                a, b, j = jf["frame_start"], jf["frame_end"], max(1, jf.get("frame_step", 1))
                starts.append(a); ends.append(b); total += max(1, ((b - a) // j) + 1)
            else:
                need.append(jf)
        if not need:
            return                              # the command carries its own range: nothing to probe
        if len(need) > 3 or not exe or not os.path.exists(exe):
            return
        seen = {}
        for jf in need:
            key = (os.path.normcase(jf["blend_path"]), jf.get("scene_name") or "")
            if key not in seen:
                if not os.path.exists(jf["blend_path"]):
                    return
                expr = ("import bpy; s = bpy.data.scenes.get(%r) or bpy.context.scene; "
                        "print('__BLND_RAWRANGE__', s.frame_start, s.frame_end, s.frame_step, flush=True)"
                        % (jf.get("scene_name") or ""))
                try:
                    r = subprocess.run([exe, "-b", jf["blend_path"], "--python-expr", expr],
                                       capture_output=True, text=True, errors="replace", timeout=600,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except Exception:
                    return
                m = re.search(r"__BLND_RAWRANGE__\s+(-?\d+)\s+(-?\d+)\s+(\d+)", r.stdout or "")
                if not m:
                    return
                seen[key] = (int(m.group(1)), int(m.group(2)), max(1, int(m.group(3))))
            s0, e0, j0 = seen[key]
            h = jf.get("_half") or {}
            s1 = h["s"] if h.get("s") is not None else s0
            e1 = h["e"] if h.get("e") is not None else e0
            j1 = h["j"] if h.get("j") and h["j"] > 1 else j0
            starts.append(s1); ends.append(e1); total += max(1, ((e1 - s1) // max(1, j1)) + 1)
        fs, fe = min(starts), max(ends)
        with STATE_LOCK:
            job = next((j for j in STATE["queue"] if j["id"] == job_id), None)
            if not job or job.get("render_mode") != "raw" or (job.get("raw_cmd") or "") != text:
                return                          # the command changed while we were reading
            files = {}
            for bp, _sc in seen:
                try:
                    files[bp] = os.path.getmtime(bp)
                except OSError:
                    pass
            job["raw_range"] = {"start": fs, "end": fe, "total": total, "files": files}
            job["raw_range_cmd"] = text
            if STATE.get("active_job_id") == job_id and STATE.get("status") == "running":
                p = STATE["progress"]
                if not p.get("frames_total"):   # it is rendering right now with TOTAL ? -> fill the real total in
                    p["frame_start"], p["frame_end"], p["frames_total"] = fs, fe, total
                    done = min(total, int(p.get("frames_done") or 0))      # show the % at once, not on the next Blender line
                    p["frames_left"] = max(0, total - done)
                    p["percent"] = min(100.0, done / max(1, total) * 100.0)
        push_log(f"[RAW] frame range from the .blend: {fs}-{fe} ({total} frames)", "ok")
        save_config()
        push_state()
    finally:
        with STATE_LOCK:
            _RAW_PROBING.discard(job_id)
            job = next((j for j in STATE["queue"] if j["id"] == job_id), None)
            again = bool(text is not None and job and job.get("render_mode") == "raw" and (job.get("raw_cmd") or "").strip()
                         and (job.get("raw_cmd") or "") != text and job.get("raw_range_cmd") != job.get("raw_cmd"))
        if again:      # the command was edited while this probe ran: read again for the new text
            threading.Thread(target=raw_range_probe, args=(job_id,), daemon=True).start()


def new_job_fields(blend_path):
    """Default job dict (same as a dropped .blend)."""
    return {
        "id": uuid.uuid4().hex[:8], "blend_path": blend_path, "name": os.path.basename(blend_path),
        "render_mode": "scene", "frame_start": 1, "frame_end": 250, "frame_step": 1, "single_frame": 1,
        "scene_name": "", "scenes_list": [], "samples": 0, "scene_samples": 0, "output_path": "",
        "out_dir": "", "out_name": "", "engine": "SCENE", "scene_engine": "", "res": "?", "format": "PNG",
        "format_override": "SCENE", "skip_existing": False, "alpha": False, "fmt_quality": 0, "fmt_compression": "",
        "fmt_depth": "", "fmt_codec": "", "fmt_color": "", "py_code": "", "persistent": "", "adaptive": "",
        "adaptive_thr": "", "denoise": "", "blend_flags": {}, "extra_args": "", "stages": [], "script_path": "",
        "script_args": "", "enabled": True, "status": "ready", "last_frame": None,
        "preview": False, "preview_pct": 40, "preview_samples": 100, "preview_thr": "0.03",
    }


LOCK_CLEAR = {
    "render_mode": "scene", "scene_name": "", "samples": 0, "engine": "SCENE", "format_override": "SCENE",
    "out_dir": "", "out_name": "", "alpha": False, "skip_existing": False, "persistent": "", "adaptive": "",
    "adaptive_thr": "", "denoise": "", "fmt_quality": 0, "fmt_compression": "", "fmt_depth": "", "fmt_codec": "",
    "fmt_color": "", "py_code": "", "extra_args": "", "stages": [], "script_path": "", "script_args": "",
    "preview": False,
}


def job_scripts(job):
    """SCRIPT (-P) field -> list of .py paths. Several scripts are separated by ; (or a new line)."""
    return [x for x in (p.strip().strip('"').strip() for p in re.split(r"[;\n]", job.get("script_path") or "")) if x]


def build_command(blender_exe, job, factory_startup=False, start_override=None):
    if job.get("lock"):
        # LOCK TO .BLEND: ignore every override - render 100 % as saved in the file (your values stay stored)
        job = dict(job, **LOCK_CLEAR)
    return _build_command(blender_exe, job, factory_startup, start_override)


def _build_command(blender_exe, job, factory_startup=False, start_override=None):
    """Every field that is set is passed in every mode. Untouched fields (SCENE / 0 / empty)
    keep the value saved in the .blend. MODE only decides the frames:
    SCENE DEFAULT = frame range from the .blend (-a), CUSTOM RANGE = -s/-e/-j, 1 FRAME = -f."""
    cmd = [blender_exe]
    if factory_startup:
        cmd.append("--factory-startup")
    cmd += ["-b", job["blend_path"]]
    mode = job.get("render_mode") or "scene"
    stages = job_stages(job) if mode != "raw" else []
    if stages:
        mode = "stages"      # the stages define the frames (and which collections render)

    sc_name = (job.get("scene_name") or "").strip()
    if sc_name:
        cmd += ["-S", sc_name]

    eng = (job.get("engine") or "SCENE").upper()
    if eng in ("CYCLES", "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "BLENDER_WORKBENCH") and eng != (job.get("scene_engine") or "").upper():
        cmd += ["-E", eng]

    fmt = (job.get("format_override") or "SCENE").upper()
    if fmt in ("PNG", "JPEG", "OPEN_EXR", "OPEN_EXR_MULTILAYER", "FFMPEG", "WEBP", "TIFF", "AVIF"):
        cmd += ["-F", fmt]

    out_path = resolve_output(job)
    if out_path:
        cmd += ["-o", out_path]

    py_parts = ["import bpy", "s=bpy.context.scene"]
    if mode == "scene":
        py_parts.append("print('__BLND_RANGE__', s.frame_start, s.frame_end, s.frame_step, flush=True)")
    if job.get("skip_existing"):
        py_parts.append("s.render.use_overwrite = False")
    smp = int(job.get("samples") or 0)
    if smp > 0:
        py_parts.append(
            f"(setattr(s.cycles,'samples',{smp}) if hasattr(s,'cycles') else None); "
            f"(setattr(s.eevee,'taa_render_samples',{smp}) if hasattr(s,'eevee') else None)"
        )
    if job.get("alpha"):
        py_parts.append(ALPHA_EXPR)
    if job.get("preview"):
        py_parts.append(preview_expr(job))        # last of the quality settings, so it wins over them
    onoff = lambda v: {"on": "True", "off": "False"}.get(str(v or "").lower())
    if onoff(job.get("persistent")):
        py_parts.append(f"s.render.use_persistent_data={onoff(job.get('persistent'))}")
    if onoff(job.get("adaptive")):
        py_parts.append(f"(setattr(s.cycles,'use_adaptive_sampling',{onoff(job.get('adaptive'))}) if hasattr(s,'cycles') else None)")
    try:
        thr = float(str(job.get("adaptive_thr") or "").replace(",", "."))
    except ValueError:
        thr = 0.0
    if thr > 0:
        py_parts.append(f"(setattr(s.cycles,'adaptive_threshold',{thr}) if hasattr(s,'cycles') else None)")
    if onoff(job.get("denoise")):
        py_parts.append(f"(setattr(s.cycles,'use_denoising',{onoff(job.get('denoise'))}) if hasattr(s,'cycles') else None)")
    if len(py_parts) > 2:
        cmd += ["--python-expr", "; ".join(py_parts)]

    # Per-format output settings, like Blender's Output panel (separate expression, so a value
    # Blender rejects can't stop the settings above from being applied).
    eff = fmt if fmt != "SCENE" else (job.get("format") or "").upper()
    spec = FORMAT_SPECS.get(eff, {})
    fs = []
    color = str(job.get("fmt_color") or "").upper()
    if color in spec.get("color", ()) and not job.get("alpha"):      # ALPHA already forces RGBA
        fs.append(f"im.color_mode='{color}'")
    depth = str(job.get("fmt_depth") or "")
    if depth in spec.get("depth", ()):
        fs.append(f"im.color_depth='{depth}'")
    codec = str(job.get("fmt_codec") or "").upper()
    if codec in spec.get("codec", ()):
        fs.append(f"im.{spec['codec_prop']}='{codec}'")
    q = int(job.get("fmt_quality") or 0)
    if q > 0 and spec.get("quality"):
        fs.append(f"im.quality={min(100, q)}")
    comp = str(job.get("fmt_compression", "")).strip()
    if comp.isdigit() and spec.get("compression"):
        fs.append(f"im.compression={min(100, int(comp))}")
    if fs:
        cmd += ["--python-expr", "import bpy; im=bpy.context.scene.render.image_settings; " + "; ".join(fs)]

    # EXTRA PYTHON from the job (multi-line code is packed so it survives CMD / PowerShell).
    code = (job.get("py_code") or "").strip()
    if code:
        if any(ch in code for ch in '\n"%'):
            b64 = base64.b64encode(code.encode("utf-8")).decode("ascii")
            code = f"import bpy, base64; exec(base64.b64decode('{b64}').decode('utf-8'))"
        else:
            code = "import bpy; " + code
        cmd += ["--python-expr", code]

    # SCRIPT (-P): your own .py file; its arguments go after "--" at the end of the command
    scripts = job_scripts(job)                 # several scripts: one after another, in the order written
    script = scripts[0] if scripts else ""
    for sp in scripts:
        cmd += ["-P", sp]

    pre, post = split_extra(job)
    cmd += pre
    sargs = split_args(job.get("script_args") or "") if script else []
    if sargs:
        post = (post or ["--"]) + sargs

    if mode == "stages":
        # One Blender run renders all stages in a row (Blender executes the arguments in order):
        # per stage -> switch collections, then -s / -e / -a.
        file_state = {c.get("n"): bool(c.get("r")) for c in (job.get("blend_collections") or []) if c.get("n")}
        touched = sorted({n for x in stages for n in x["on"] + x["off"]
                          if not file_state or n in file_state})   # names not in the .blend are ignored
        for x in stages:
            if start_override is not None and x["end"] < int(start_override):
                continue                      # finished before the pause / crash
            st = max(x["start"], int(start_override)) if start_override is not None else x["start"]
            ce = _coll_expr(x, touched, file_state)
            if ce:
                cmd += ["--python-expr", ce]
            cmd += ["-s", str(st), "-e", str(x["end"]), "-j", "1", "-a"]
        return cmd + post

    if mode == "single":
        cmd += ["-f", str(int(job.get("single_frame", 1)))]
    elif mode == "scene":
        if start_override is not None:
            cmd += ["-s", str(int(start_override))]
        cmd += ["-a"]
    else:
        st = int(start_override if start_override is not None else job.get("frame_start", 1))
        e = int(job.get("frame_end", 250))
        j = max(1, int(job.get("frame_step", 1)))
        cmd += ["-s", str(st), "-e", str(e), "-j", str(j), "-a"]
    return cmd + post


def fmt_cmd(cmd, shell="cmd"):
    ps = shell == "ps"
    special = ' ;&(<>|^="' + ("'`$,{}@" if ps else "")

    def q(c):
        if c == "" or any(ch in c for ch in special) or (ps and c == "--"):
            t = c
            if ps:
                t = t.replace("`", "``").replace("$", "`$").replace('"', '\\`"')
            else:
                t = t.replace('"', '\\"')
            if t.endswith("\\"):
                t += "\\"       # a trailing backslash would escape the closing quote
            return f'"{t}"'
        return c
    parts = [q(c) for c in cmd]
    if ps:
        return "& " + " ".join(parts)
    return " ".join(parts)


FRA_RE = re.compile(r"Fra:\s*(-?\d+)")
REND_FRAME_RE = re.compile(r"Rendering frame\s+(-?\d+)")     # Blender 5.x prints this for every engine (Workbench has no "Fra:" lines)
FILE_FRAME_RE = re.compile(r"(\d+)(?:\.\w+)?\W*$")           # frame number at the end of a saved file name
SAVED_RE = re.compile(r"Saved:\s*'([^']+)'")
SKIP_RE = re.compile(r"skipping existing frame", re.I)
APPEND_RE = re.compile(r"Append frame\s+(-?\d+)")          # FFMPEG video output
SAMPLE_RE = re.compile(r"Sample\s+(\d+)\s*/\s*(\d+)")                          # Cycles "Sample 5/128"
SAMPLE_RE2 = re.compile(r"Rendering\s+(\d+)\s*/\s*(\d+)\s*samples", re.I)      # EEVEE "Rendering 5 / 64 samples"
TILE_RE = re.compile(r"(?:Rendered|Rendering)\s+(\d+)\s*/\s*(\d+)\s+Tiles|Tile\s+(\d+)\s*/\s*(\d+)", re.I)
SAVE_ERR_RE = re.compile(r"cannot save|Couldn't create directory|Unable to open .* for writing", re.I)
RANGE_RE = re.compile(r"__BLND_RANGE__\s+(-?\d+)\s+(-?\d+)\s+(\d+)")


def new_progress(f_start, f_end, total):
    return {
        "current_frame": f_start,
        "frame_start": f_start,
        "frame_end": f_end,
        "frames_done": 0,       # rendered + skipped
        "frames_rendered": 0,   # actually rendered this run
        "frames_skipped": 0,    # already existed on disk
        "frames_total": total,
        "frames_left": total,
        "frame_fraction": 0.0,  # sample progress of the current frame 0..1
        "sample_now": 0,        # live "Sample a/b" of the frame being rendered (0 = nothing seen yet)
        "sample_total": 0,
        "tile": "",             # live "2/4" when Cycles renders in tiles (4K+)
        "percent": 0.0,
        "elapsed_sec": 0.0,
        "avg_sec": 0.0,
        "eta_sec": 0.0,
        "last_saved": "",
        "job_index": 0,
        "job_count": 0,
        "started_at": time.time(),
    }


def recalc_progress(p, done_set, render_times, job_start_ts):
    """Single place where all numbers shown in the UI are computed."""
    if not p["frames_total"]:            # RAW with the .blend's own range: count frames, no total / % / ETA
        p["frames_done"] = len(done_set)
        p["frames_left"] = None
        p["frames_rendered"] = len(render_times)
        p["elapsed_sec"] = time.time() - job_start_ts
        if render_times:
            recent = render_times[-12:]
            p["avg_sec"] = sum(recent) / len(recent)
        p["percent"], p["eta_sec"] = 0.0, 0.0
        return
    total = max(1, p["frames_total"])
    done = min(total, len(done_set))
    p["frames_done"] = done
    p["frames_left"] = max(0, total - done)
    p["frames_rendered"] = len(render_times)
    p["elapsed_sec"] = time.time() - job_start_ts
    # Average only over frames that were really rendered (skipped frames and
    # Blender start-up/scene loading time no longer distort it).
    if render_times:
        recent = render_times[-12:]
        p["avg_sec"] = sum(recent) / len(recent)
    frac = p["frame_fraction"] if p["frames_left"] > 0 else 0.0
    p["percent"] = min(100.0, (done + frac) / total * 100.0)
    if p["avg_sec"] > 0:
        p["eta_sec"] = max(0.0, (p["frames_left"] - frac) * p["avg_sec"])
    else:
        p["eta_sec"] = 0.0


def ticker():
    # Keeps ELAPSED / ETA moving even when Blender prints nothing for a while
    while True:
        time.sleep(1.0)
        with STATE_LOCK:
            running = STATE["status"] == "running"
            if running:
                p = STATE["progress"]
                p["elapsed_sec"] = time.time() - p.get("started_at", time.time())
        if running:
            push_state(force=False)


def _eligible(j, attempted, initial_errors):
    if not j.get("enabled") or j["id"] in attempted:
        return False
    stt = j.get("status")
    return stt in ("ready", "paused", "probing") or (stt == "error" and j["id"] in initial_errors)


def render_worker():
    global ACTIVE_PROC, ABORT_FLAG, PAUSE_FLAG, CANCEL_POST_FLAG
    ABORT_FLAG = False
    PAUSE_FLAG = False
    CANCEL_POST_FLAG = False
    with STATE_LOCK:
        STATE["status"] = "running"
        STATE["countdown_sec"] = 0
        # LIVE queue: after each job the next ready / paused one is picked, so jobs added or enabled
        # DURING a render run too. Each job is attempted once per launch; "error" jobs only if they
        # were already there at launch (no endless loop on a broken .blend).
        initial_errors = {j["id"] for j in STATE["queue"] if j.get("status") == "error"}
        run_ids = [j["id"] for j in STATE["queue"] if _eligible(j, set(), initial_errors)]
    push_state()
    push_log("========================================================", "sys")
    push_log(">>> BLND//CRUNCH :: RENDER QUEUE EXECUTION INITIATED <<<", "sys")
    push_log("========================================================", "sys")
    if not run_ids:
        push_log("[WARN] No enabled jobs in queue to render! (press RESET on done jobs to render them again)", "warn")

    attempted = set()
    tg_t0, tg_done, tg_err, tg_frames = time.time(), 0, 0, 0
    job_index = 0
    while not ABORT_FLAG and not PAUSE_FLAG:
        with STATE_LOCK:
            job = next((j for j in STATE["queue"] if _eligible(j, attempted, initial_errors)), None)
            if job is None:
                break
            job_id = job["id"]
            attempted.add(job_id)
            job_index += 1
            job_count = job_index + sum(1 for j in STATE["queue"] if _eligible(j, attempted, initial_errors))
            is_raw = job.get("render_mode") == "raw"
            missing = (not is_raw) and not os.path.exists(job["blend_path"])
            if missing:
                job["status"] = "error"
        saves = [] if missing or job.get("allow_save") else job_saves(job)
        if saves:
            with STATE_LOCK:
                job["status"] = "error"
            push_log(f"[BLOCKED] {job['name']} was NOT started: its code would save a .blend file (found in: {', '.join(saves)}). "
                     "Remove the save command - or, if you really want it, press ALLOW SAVE on that job.", "err")
            push_state()
            tg_err += 1
            tg_send(f"{tg_pc()}: render NOT started - {tg_job_label(job, job_index, job_count)}: its code would save the .blend file.")
            continue
        if missing:
            push_log(f"[ERROR] .blend file not found: {job['blend_path']}", "err")
            push_state()
            tg_err += 1
            tg_send(f"{tg_pc()}: render FAILED - {tg_job_label(job, job_index, job_count)}: the .blend file was not found.")
            continue
        # outside the lock: it reads the command and may touch the disk (checking paths can be slow)
        raw_info = raw_frame_info(job.get("raw_cmd", ""), job.get("raw_shell") or "ps") if is_raw else None
        rr_ok = False
        if is_raw and not raw_info[2]:
            rr = job.get("raw_range") or {}
            if rr and job.get("raw_range_cmd") == (job.get("raw_cmd") or ""):
                try:
                    rr_ok = all(abs(os.path.getmtime(bp) - mt) < 2 for bp, mt in (rr.get("files") or {}).items())
                except OSError:
                    rr_ok = False
        with STATE_LOCK:
            resume_at = job.get("resume_at") if job.get("status") == "paused" else None
            if resume_at is None:
                job.pop("resume_at", None)      # fresh start: forget a position left by an older run
            job["status"] = "running"
            STATE["active_job_id"] = job_id
            blender_exe = resolve_exe(STATE["blender_exe"])
            auto_retry = STATE["auto_retry"]
            factory_startup = STATE["factory_startup"]
            is_single = (job.get("render_mode") == "single") and not job.get("lock")
            is_scene = (job.get("render_mode") or "scene") == "scene" or bool(job.get("lock"))
            f_start = int(job.get("single_frame", 1) if is_single else job.get("frame_start", 1))
            f_end = int(job.get("single_frame", 1) if is_single else job.get("frame_end", 250))
            f_step = 1 if is_single else max(1, int(job.get("frame_step", 1)))
            total_frames = 1 if is_single else max(1, ((f_end - f_start) // f_step) + 1)
            if is_raw:
                f_start, f_end, total_frames = raw_info
                f_step = 1
                rr = job.get("raw_range")
                if not total_frames and rr_ok and rr and job.get("raw_range_cmd") == (job.get("raw_cmd") or ""):
                    f_start, f_end, total_frames = rr["start"], rr["end"], rr["total"]
                elif not total_frames and (job.get("raw_cmd") or "").strip():
                    # old config / tool updated after the paste: ask the .blend now, in the background;
                    # the totals drop into the running bar as soon as they are known
                    threading.Thread(target=raw_range_probe, args=(job_id,), daemon=True).start()
            has_stages = bool(job_stages(job)) and not is_raw and not job.get("lock")
            if has_stages:
                f_start, f_end, total_frames = stage_info(job)
                f_step = 1
                is_scene = is_single = False
            tg_marks = {25, 50, 75}          # Telegram progress messages for this job
            STATE["progress"] = new_progress(f_start, f_end, total_frames)
            STATE["progress"]["job_index"] = job_index
            STATE["progress"]["job_count"] = job_count
        save_config()      # status "running" on disk: after a power cut the job is found and resumed
        push_state()

        if not is_raw and not os.path.exists(blender_exe):
            push_log(f"[FATAL] Blender executable not found: {blender_exe} - pick one in the BLENDER list at the top", "err")
            with STATE_LOCK:
                job["status"] = "error"
            break

        attempts = 0
        max_attempts = 1 if is_raw else (3 if auto_retry else 1)   # RAW: we can't know how to resume it
        if is_raw and not (job.get("raw_cmd") or "").strip():
            push_log(f"[RAW] {job['name']} :: the command box is empty - nothing to run", "warn")
            with STATE_LOCK:
                job["status"] = "error"
            tg_err += 1
            tg_send(f"{tg_pc()}: render FAILED - {tg_job_label(job, job_index, job_count)}: the command box is empty.")
            continue
        resume_from = int(resume_at) if (resume_at is not None and not is_single) else None
        if resume_from is not None:
            # settings changed while paused: keep the resume point inside the (new) frame range
            if resume_from > f_end:
                push_log(f"[RESUME] saved frame {resume_from} is past the new END {f_end} - starting from {f_start}", "warn")
                resume_from = None
            elif resume_from < f_start:
                resume_from = f_start
        if not is_raw and not is_single and (job.get("skip_existing") or resume_from is not None):
            healed = heal_broken_frames(job, resume_from)
            if resume_from is not None and healed is not None:
                resume_from = max(f_start, healed)
        job_start_ts = time.time()
        done_set = set()        # frames finished (rendered or skipped)
        if resume_from is not None:
            if has_stages:
                done_set.update(stage_frames_before(job, resume_from))
            else:
                done_set.update(range(f_start, resume_from, f_step))   # already rendered before the pause
            push_log(f"[RESUME] {job['name']} :: continuing from frame {resume_from}", "ok")
        render_times = []       # seconds per really rendered frame
        success = False

        while attempts < max_attempts and not ABORT_FLAG and not PAUSE_FLAG:
            attempts += 1
            cmd = raw_command(job) if is_raw else build_command(blender_exe, job, factory_startup=factory_startup,
                                start_override=None if is_single else resume_from)
            push_log(f"[JOB {job_index}/{job_count} {job['name']}] Attempt {attempts}/{max_attempts}", "sys")
            push_log("$ " + (cmd if isinstance(cmd, str) else fmt_cmd(cmd, "cmd")), "cmd")

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                ACTIVE_PROC = proc
            except Exception as e:
                push_log(f"[SPAWN ERR] {e}", "err")
                break

            cur_frame = None
            frame_t0 = None
            smp_marks = set()                  # 25 / 50 / 75 % of the samples of the current frame, not logged yet
            save_error = False

            for raw_line in proc.stdout:
                if ABORT_FLAG or PAUSE_FLAG:
                    break
                line = raw_line.rstrip("\r\n")
                if not line:
                    continue

                if SAVE_ERR_RE.search(line):
                    save_error = True

                m_rng = RANGE_RE.search(line)
                if m_rng:
                    rs, re_, rj = int(m_rng.group(1)), int(m_rng.group(2)), max(1, int(m_rng.group(3)))
                    if resume_from is None and not (is_raw and total_frames):   # first run: real range from the .blend
                        f_start, f_end, f_step = rs, re_, rj
                        total_frames = max(1, ((f_end - f_start) // f_step) + 1)
                        with STATE_LOCK:
                            job["frame_start"], job["frame_end"], job["frame_step"] = f_start, f_end, f_step
                            p = STATE["progress"]
                            p["frame_start"], p["frame_end"], p["frames_total"] = f_start, f_end, total_frames
                            recalc_progress(p, done_set, render_times, job_start_ts)
                        push_state()
                    continue

                m_fra = FRA_RE.search(line) or REND_FRAME_RE.search(line)
                m_smp = (SAMPLE_RE.search(line) or SAMPLE_RE2.search(line)) if m_fra else None
                is_sample_spam = bool(m_smp) or ("Fra:" in line and "Remaining:" in line)

                lvl = "info"
                if "Saved:" in line or "Append frame" in line:
                    lvl = "ok"
                elif SKIP_RE.search(line):
                    lvl = "warn"
                elif "Error" in line or "Traceback" in line or "EXCEPTION" in line:
                    lvl = "err"
                elif line.startswith("Fra:"):
                    lvl = "fra"
                if not is_sample_spam:
                    push_log(line, lvl)

                important = False
                smp_log = None
                with STATE_LOCK:
                    p = STATE["progress"]
                    if m_fra:
                        cf = int(m_fra.group(1))
                        if cf != cur_frame:
                            cur_frame = cf
                            frame_t0 = time.time()
                            p["frame_fraction"] = 0.0
                            p["sample_now"] = p["sample_total"] = 0
                            p["tile"] = ""
                            smp_marks = {25, 50, 75}
                        p["current_frame"] = cf
                        if m_smp:
                            a_, b_ = int(m_smp.group(1)), max(1, int(m_smp.group(2)))
                            p["frame_fraction"] = min(0.99, a_ / b_)
                            p["sample_now"], p["sample_total"] = a_, b_
                            # one short log line at 25 / 50 / 75 % of the samples - only for frames that take
                            # 10 s or more (judged by how fast the samples go), so quick renders don't fill the log
                            hit = [m for m in smp_marks if a_ * 100 >= m * b_]
                            if hit:
                                smp_marks.difference_update(hit)
                                # (a_ < b_: Blender sometimes reports the samples only when the frame is done)
                                if a_ < b_ and b_ >= 16 and frame_t0 and (time.time() - frame_t0) * b_ / a_ >= 10:
                                    smp_log = f"   frame {cf}: samples {a_}/{b_} ({a_ * 100 // b_}%), {int(time.time() - frame_t0)}s so far"
                        m_tile = TILE_RE.search(line)
                        if m_tile:
                            g = m_tile.groups()
                            p["tile"] = f"{g[0] or g[2]}/{g[1] or g[3]}"

                    if SKIP_RE.search(line):
                        # Frame already on disk -> counts as done, but not in the average
                        fr = cur_frame
                        m_num = FILE_FRAME_RE.findall(line)   # frame number before the extension (.jp2 / .mp4 safe)
                        if m_num:
                            try:
                                fr = int(m_num[0])
                            except ValueError:
                                pass
                        key = fr
                        if fr is None:
                            key = -1_000_000 - len(done_set)
                        elif is_raw and fr in done_set:
                            key = ("dup", len(done_set))      # the same frame, skipped again by a later call
                        done_set.add(key)
                        if fr is not None:
                            job["last_frame"] = fr
                            job["resume_at"] = fr + f_step
                        p["frames_skipped"] += 1
                        important = True

                    m_sav = SAVED_RE.search(line)
                    m_app = APPEND_RE.search(line)
                    if m_sav or m_app:
                        fr = int(m_app.group(1)) if m_app else cur_frame
                        if fr is None and m_sav:          # no frame line seen: take the number from the file name
                            m_ff = FILE_FRAME_RE.search(m_sav.group(1))
                            fr = int(m_ff.group(1)) if m_ff else None
                        if fr not in done_set:
                            done_set.add(fr)
                            if frame_t0 is not None:
                                render_times.append(time.time() - frame_t0)
                        elif is_raw:
                            done_set.add(("dup", len(done_set)))      # the same frame, rendered again by a later call
                            if frame_t0 is not None:
                                render_times.append(time.time() - frame_t0)
                        if m_sav:
                            p["last_saved"] = os.path.basename(m_sav.group(1))
                        job["last_frame"] = fr
                        if fr is not None:
                            job["resume_at"] = fr + f_step   # where PAUSE / power-cut recovery continues
                        p["frame_fraction"] = 0.0
                        p["sample_now"] = p["sample_total"] = 0
                        p["tile"] = ""
                        frame_t0 = time.time()   # next frame's timer starts now
                        smp_marks = {25, 50, 75}
                        important = True

                    recalc_progress(p, done_set, render_times, job_start_ts)
                    tg_msg = None
                    if important and tg_marks and p["frames_total"] >= 8 and STATE.get("tg", {}).get("progress", True):
                        hit = [m for m in tg_marks if p["percent"] >= m]
                        if hit and p["percent"] < 100:
                            tg_marks.difference_update(hit)
                            eta = f", about {tg_dur(p['eta_sec'])} left" if (p.get("eta_sec") or 0) >= 60 else ""
                            tg_msg = f"{tg_pc()}: {{name}} is {max(hit)}% done - {p['frames_done']}/{p['frames_total']} frames{eta}."
                if smp_log:
                    push_log(smp_log, "info")
                if tg_msg:
                    tg_send(tg_msg.replace("{name}", tg_job_label(job, job_index, job_count)))
                push_state(force=important)
                if important:
                    save_config()   # frame finished -> position is on disk

                # Addons like Substance 3D spawn child processes that inherit the stdout pipe,
                # so `for raw_line in proc.stdout` would block forever after `Blender quit`.
                if line.strip() == "Blender quit":
                    break

            try:
                proc.stdout.close()
            except Exception:
                pass
            try:
                rc = proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    proc.terminate()
                except Exception:
                    pass
                rc = 0
            ACTIVE_PROC = None

            if ABORT_FLAG:
                push_log(f"[ABORTED] Job {job['name']} terminated by user.", "warn")
                break
            if PAUSE_FLAG and is_raw:
                push_log(f"[STOPPED] {job['name']} :: RAW commands can't be resumed - it will run from the start next time", "warn")
                break
            if PAUSE_FLAG:
                push_log(f"[PAUSED] {job['name']} :: will continue from frame {job.get('resume_at', f_start)} (press LAUNCH to resume)", "warn")
                break

            if rc == 0:
                success = True
                break
            if save_error:
                push_log(f"[OUTPUT ERROR] Blender could not save frame {cur_frame} - check the OUT path / folder. "
                         "Not retrying: the same error would repeat.", "err")
                break
            push_log(f"[CRASH] Blender exited with code {rc} at frame {cur_frame}", "err")
            if attempts < max_attempts and not is_single:
                resume_from = cur_frame if cur_frame is not None else f_start
                push_log(f"[AUTO-RESUME] Resuming from frame {resume_from} in 3s...", "warn")
                time.sleep(3)

        with STATE_LOCK:
            p = STATE["progress"]
            if ABORT_FLAG:
                job["status"] = "ready"
                job.pop("resume_at", None)
            elif PAUSE_FLAG and is_raw:
                job["status"] = "ready"
            elif PAUSE_FLAG:
                job["status"] = "paused"
                job.setdefault("resume_at", resume_from if resume_from is not None else f_start)
            elif success:
                job["status"] = "done"
                job.pop("resume_at", None)
                if p["frames_total"]:
                    p["frames_done"] = p["frames_total"]
                else:
                    p["frames_total"] = p["frames_done"]      # RAW: now the total is known
                p["frames_left"] = 0
                p["percent"] = 100.0
                p["eta_sec"] = 0.0
                p["frame_fraction"] = 0.0
                p["elapsed_sec"] = time.time() - job_start_ts
            else:
                job["status"] = "error"
            STATE["active_job_id"] = None
            tg_final = job["status"]
        if tg_final == "done":
            tg_done += 1
            tg_frames += int(p.get("frames_rendered") or 0)
        elif tg_final == "error":
            tg_err += 1
            tg_send(f"{tg_pc()}: render FAILED - {tg_job_label(job, job_index, job_count)}"
                    + (f" at frame {p.get('current_frame')}" if p.get("current_frame") is not None else "") + ".")
        if success:
            push_log(f"[DONE] {job['name']} :: {p['frames_rendered']} rendered, {p['frames_skipped']} skipped, {int(p['elapsed_sec'])}s", "ok")
        save_config()
        push_state()

    with STATE_LOCK:
        post_action = STATE["post_action"]
        post_delay = int(STATE["post_delay"])
        STATE["active_job_id"] = None

    if PAUSE_FLAG and not ABORT_FLAG:
        push_log(">>> QUEUE PAUSED :: press LAUNCH RENDER to continue <<<", "warn")
    if not ABORT_FLAG and not PAUSE_FLAG and attempted:
        push_log(">>> ALL QUEUED RENDER JOBS FINISHED <<<", "ok")
        if tg_done or tg_err:
            after = {"sleep": f" The PC goes to sleep in {post_delay}s.", "shutdown": f" The PC shuts down in {post_delay}s."}.get(post_action, "")
            tg_send(f"{tg_pc()}: render queue finished - {tg_done} job(s) done"
                    + (f", {tg_err} FAILED" if tg_err else "") + f", {tg_frames} frames rendered, {tg_dur(time.time() - tg_t0)}.{after}")
        if post_action in ("sleep", "shutdown"):
            with STATE_LOCK:
                STATE["status"] = "countdown"
                STATE["countdown_sec"] = post_delay
            push_state()
            push_log(f"[POST-ACTION] {post_action.upper()} in {post_delay}s... Click CANCEL to abort!", "warn")
            for rem in range(post_delay, 0, -1):
                if CANCEL_POST_FLAG or ABORT_FLAG or PAUSE_FLAG:
                    push_log(f"[POST-ACTION] {post_action.upper()} cancelled by user.", "ok")
                    break
                with STATE_LOCK:
                    STATE["countdown_sec"] = rem
                push_state()
                time.sleep(1)
            else:
                if post_action == "sleep":
                    subprocess.Popen(
                        [
                            "powershell", "-NoProfile", "-Command",
                            "Add-Type -AssemblyName System.Windows.Forms; "
                            "[System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false)"
                        ],
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                elif post_action == "shutdown":
                    subprocess.Popen(["shutdown", "/s", "/t", "5"])

    with STATE_LOCK:
        STATE["status"] = "idle"
        STATE["countdown_sec"] = 0
    push_state()


# ================= TELEGRAM NOTIFICATIONS =================
# The tool only SENDS (render finished / failed / progress). Nothing is opened to the network and Telegram does
# not have to be installed on this PC. The bot key lives in config.json and is never sent to the page or the log.
TG_API = "https://api.telegram.org"
TG_TOKEN_RE = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{30,60}$")
PC_NAME = os.environ.get("COMPUTERNAME") or socket.gethostname() or "PC"


def clean_tg(d, base=None):
    out = dict(base or {})
    if not isinstance(d, dict):
        return out
    tok = d.get("token")
    if isinstance(tok, str) and TG_TOKEN_RE.match(tok.strip()):
        if tok.strip() != out.get("token"):
            out.pop("chat_id", None)            # another bot: the chat must be connected again
        out["token"] = tok.strip()
    if isinstance(d.get("chat_id"), int) and not isinstance(d.get("chat_id"), bool):
        out["chat_id"] = d["chat_id"]
    for k in ("enabled", "progress", "names"):
        if isinstance(d.get(k), bool):
            out[k] = d[k]
    if isinstance(d.get("nick"), str):                # the user's own name for this PC, used in the messages
        nick = re.sub(r"[^\w .\-]", "", d["nick"]).strip()[:40]
        if nick:
            out["nick"] = nick
        else:
            out.pop("nick", None)
    if isinstance(d.get("chat_name"), str):
        out["chat_name"] = re.sub(r"[^\w @.\-]", "", d["chat_name"])[:60]
    if not out.get("chat_id"):
        out.pop("chat_name", None)
    return out


def tg_pc():
    """How this PC is called in the messages: the user's nickname for it, else the Windows computer name."""
    return (STATE.get("tg") or {}).get("nick") or PC_NAME


def tg_public():
    """What the page may know: never the key itself. Call under STATE_LOCK."""
    t = STATE.get("tg", {})
    return {"has_token": bool(t.get("token")), "connected": bool(t.get("token") and t.get("chat_id")),
            "enabled": bool(t.get("enabled")), "progress": t.get("progress", True), "names": t.get("names", True),
            "who": t.get("chat_name", ""), "last": STATE.get("tg_last", ""),
            "nick": t.get("nick", ""), "pc": PC_NAME}


def _tg_call(token, method, params, timeout=12):
    data = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(f"{TG_API}/bot{token}/{method}", data=data, headers={"User-Agent": "BLND_CRUNCH"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return {"ok": False, "description": f"HTTP {e.code}"}
    except Exception as e:
        return {"ok": False, "description": f"no connection to Telegram ({type(e).__name__})"}


def _tg_note(text):
    with STATE_LOCK:
        STATE["tg_last"] = f"{time.strftime('%H:%M')} {text}"
    push_state()


def tg_send(text, force=False):
    """Fire-and-forget message to the connected chat. force=True: also when notifications are switched off (TEST)."""
    with STATE_LOCK:
        t = dict(STATE.get("tg", {}))
    if not t.get("token") or not t.get("chat_id") or not (t.get("enabled") or force):
        return False

    def work():
        r = _tg_call(t["token"], "sendMessage", {"chat_id": t["chat_id"], "text": text[:3500], "disable_web_page_preview": "true"})
        if r.get("ok"):
            _tg_note("message sent")
        else:
            _tg_note("NOT sent: " + str(r.get("description", "?"))[:120])
            push_log(f"[TELEGRAM] message not sent: {str(r.get('description', '?'))[:120]}", "warn")
    threading.Thread(target=work, daemon=True).start()
    return True


def tg_connect():
    """Check the key, find the chat of the person who pressed START in the bot, say hello there."""
    with STATE_LOCK:
        token = STATE.get("tg", {}).get("token")
    if not token:
        return {"ok": False, "msg": "Paste the bot key first."}
    me = _tg_call(token, "getMe", {})
    if not me.get("ok"):
        return {"ok": False, "msg": "Telegram does not accept this key: " + str(me.get("description", "?"))[:120]}
    bot = "@" + str(me.get("result", {}).get("username", "bot"))
    up = _tg_call(token, "getUpdates", {"timeout": 0, "limit": 50})
    chat = None
    for u in reversed(up.get("result") or []):
        m = u.get("message") or {}
        c = m.get("chat") or {}
        if c.get("type") == "private" and isinstance(c.get("id"), int):
            chat = c
            break
    if not chat:
        return {"ok": False, "bot": bot, "msg": f"The key is fine ({bot}). Now open {bot} in Telegram on your phone, press START (or send it any message) and press CONNECT again."}
    who = " ".join(x for x in (str(chat.get("first_name") or ""), ("@" + str(chat["username"])) if chat.get("username") else "") if x) or "your chat"
    with STATE_LOCK:
        STATE["tg"] = clean_tg({"chat_id": chat["id"], "enabled": True, "chat_name": who}, STATE.get("tg", {}))
        who = STATE["tg"].get("chat_name") or "your chat"
    save_config()
    r = _tg_call(token, "sendMessage", {"chat_id": chat["id"], "text": f"BLND//CRUNCH on {tg_pc()} is connected. You will get a message here when a render queue finishes or fails."})
    if not r.get("ok"):
        return {"ok": False, "bot": bot, "msg": "Found your chat, but the test message failed: " + str(r.get("description", "?"))[:120]}
    _tg_note("connected")
    return {"ok": True, "bot": bot, "msg": f"Connected: {bot} writes to {who}. Check your phone: the test message is there. (Not you? Press FORGET KEY.)"}


def tg_dur(sec):
    sec = int(max(0, sec))
    h, m = sec // 3600, (sec % 3600) // 60
    return f"{h}h {m:02d}m" if h else (f"{m}m" if m else f"{sec}s")


def tg_job_label(job, index, count):
    with STATE_LOCK:
        names = STATE.get("tg", {}).get("names", True)
    return str(job.get("name") or "job") if names else f"job {index}/{count}"


def _http_get(url, timeout=10):
    req = urllib.request.Request(url, headers={"User-Agent": "BLND_CRUNCH", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _set_update(**kw):
    with STATE_LOCK:
        STATE["update"].update(kw)
    push_state()


def check_updates():
    _set_update(busy="checking", error="", mode=install_mode())
    try:
        remote = _http_get(RAW_BASE + "VERSION").decode("utf-8").strip()
        notes = ""
        try:
            readme = _http_get(RAW_BASE + "README.txt").decode("utf-8", "replace").replace("\r\n", "\n")
            lines = readme.split("\n")
            for i, ln in enumerate(lines):
                if ln.startswith(f"v{remote}:"):
                    chunk = [ln[len(f"v{remote}:"):].strip()]
                    for nxt in lines[i + 1:]:
                        if nxt.startswith("        "):
                            chunk.append(nxt.strip())
                        else:
                            break
                    notes = " ".join(chunk)
                    break
        except Exception:
            pass
        avail = vtuple(remote) > vtuple(APP_VERSION)
        _set_update(busy="", remote=remote, available=avail, notes=notes)
        if avail:
            push_log(f"[UPDATE] New version v{remote} is available (you have v{APP_VERSION}). Press UPDATE at the top.", "ok")
    except Exception as e:
        _set_update(busy="", error=f"Could not check GitHub: {e}")


def _git(*args):
    root = REPO_ROOT.replace("\\", "/")
    return subprocess.run(["git", "-c", f"safe.directory={root}", "-C", REPO_ROOT, *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def restart_self(port):
    """Start a fresh copy of the server (it waits for this one to quit), then exit."""
    # A small launcher waits until this process is gone and then runs the (new) server.py,
    # so the restart works no matter what the downloaded version looks like.
    srv = os.path.join(APP_DIR, "server.py")
    boot = ("import sys, time, runpy; time.sleep(2.0); "
            f"sys.argv = [{srv!r}, '--port={int(port)}', '--no-ui', '--wait-port']; "
            "runpy.run_path(sys.argv[0], run_name='__main__')")
    cmd = [sys.executable, "-c", boot]
    kw = {}
    if os.name == "nt":
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 7   # SW_SHOWMINNOACTIVE: minimized console, like the .bat does
        kw = {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": si}
    subprocess.Popen(cmd, cwd=APP_DIR, **kw)
    threading.Timer(0.8, lambda: os._exit(0)).start()


def apply_update(port):
    with STATE_LOCK:
        if STATE["status"] in ("running", "countdown", "aborting", "pausing"):
            STATE["update"]["error"] = "A render is running - update after it finishes."
            busy = True
        else:
            busy = False
    if busy:
        push_state()
        return
    mode = install_mode()
    _set_update(busy="updating", error="", mode=mode)
    try:
        if mode == "git":
            st = _git("status", "--porcelain")
            if st.returncode != 0:
                raise RuntimeError((st.stderr or st.stdout).strip()[:300])
            dirty = [ln for ln in st.stdout.splitlines() if ln.strip()]
            if dirty:
                raise RuntimeError("This copy has changes that were not pushed yet ("
                                   + ", ".join(ln[3:] for ln in dirty[:4]) + "). Push them first, then update.")
            pl = _git("pull", "--ff-only")
            if pl.returncode != 0:
                raise RuntimeError("git pull failed: " + (pl.stderr or pl.stdout).strip()[:300])
            push_log("[UPDATE] git pull: " + (pl.stdout.strip().splitlines() or ["done"])[-1], "ok")
        else:
            data = _http_get(ZIP_URL, timeout=60)
            tmp = os.path.join(tempfile.gettempdir(), "blnd_crunch_update.zip")
            with open(tmp, "wb") as f:
                f.write(data)
            n = 0
            with zipfile.ZipFile(tmp) as z:
                for info in z.infolist():
                    parts = info.filename.split("/")
                    # <repo>-main/BLND_CRUNCH/<file>
                    if len(parts) < 3 or parts[1] != "BLND_CRUNCH" or info.is_dir():
                        continue
                    rel = "/".join(parts[2:])
                    if not rel or rel == "config.json" or ".." in parts:
                        continue
                    dest = os.path.join(APP_DIR, *rel.split("/"))
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    with z.open(info) as src, open(dest, "wb") as out:
                        out.write(src.read())
                    n += 1
            if n == 0:
                raise RuntimeError("Downloaded archive had no BLND_CRUNCH files.")
            push_log(f"[UPDATE] {n} file(s) updated from GitHub.", "ok")
        _set_update(busy="restarting")
        push_log("[UPDATE] Restarting BLND//CRUNCH...", "sys")
        restart_self(port)
    except Exception as e:
        _set_update(busy="", error=str(e))
        push_log(f"[UPDATE] {e}", "err")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _port(self):
        return self.server.server_address[1]

    def _host_ok(self):
        # Blocks DNS-rebinding tricks: the request must be addressed to this machine by IP/localhost.
        host = (self.headers.get("Host") or "").lower()
        port = self._port()
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _post_ok(self):
        port = self._port()
        origin = self.headers.get("Origin")
        if origin and origin.lower() not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            return False
        ctype = (self.headers.get("Content-Type") or "").lower()
        if not ctype.startswith("application/json"):
            return False
        tok = self.headers.get("X-Crunch-Token") or ""
        return secrets.compare_digest(tok, API_TOKEN)

    def _deny(self):
        self.send_response(403)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _read_json(self):
        n = int(self.headers.get("Content-Length", 0))
        if n <= 0:
            return {}
        return json.loads(self.rfile.read(n).decode("utf-8"))

    def do_GET(self):
        if not self._host_ok():
            self._deny()
            return
        parsed = urlparse(self.path)
        if parsed.path == "/" or parsed.path == "/index.html":
            with open(INDEX_PATH, "rb") as f:
                data = (f.read().replace(b"__CRUNCH_TOKEN__", API_TOKEN.encode("ascii"))
                        .replace(b"__APP_VERSION__", APP_VERSION.encode("ascii", "replace")))
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if parsed.path == "/api/ping":
            self._send_json({"app": "BLND_CRUNCH"})
            return

        if parsed.path == "/api/state":
            with STATE_LOCK:
                body = json.dumps(dict(state_snapshot(), logs=list(STATE.get("logs", []))), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = queue.Queue(maxsize=200)
            SSE_CLIENTS.append(q)
            try:
                while True:
                    try:
                        msg = q.get(timeout=5)   # short ping: a closed window is noticed quickly
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
            except Exception:
                pass
            finally:
                if q in SSE_CLIENTS:
                    SSE_CLIENTS.remove(q)
            return

        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        global ABORT_FLAG, PAUSE_FLAG, ACTIVE_PROC, CANCEL_POST_FLAG
        if not (self._host_ok() and self._post_ok()):
            self._deny()
            return
        parsed = urlparse(self.path)
        body = self._read_json()

        if parsed.path == "/api/browse":
            res = windows_browse(body.get("mode", "blend_multi"))
            self._send_json({"result": res})
            return

        if parsed.path in ("/api/raw/parse", "/api/raw/convert"):
            jid = body.get("id")
            with STATE_LOCK:
                idx = next((i for i, j in enumerate(STATE["queue"]) if j["id"] == jid), -1)
                src = dict(STATE["queue"][idx]) if idx >= 0 else None
            if not src or src.get("render_mode") != "raw":
                self._send_json({"ok": False, "error": "this is not a RAW job (anymore)"})
                return
            text = body.get("raw_cmd") if isinstance(body.get("raw_cmd"), str) else (src.get("raw_cmd") or "")
            res = parse_raw_command(text[:200000], src.get("raw_shell") or "ps")
            if parsed.path == "/api/raw/parse" or not res["ok"]:
                self._send_json(res)
                return
            new_ids = []
            with STATE_LOCK:
                busy = src["id"] == STATE.get("active_job_id")
                if not busy:
                    sh = src.get("raw_shell") or "ps"
                    made = []
                    for jf in res["jobs"]:
                        job = new_job_fields(jf["blend_path"])
                        job.update({k: v for k, v in jf.items()})
                        job["from_raw"] = True
                        job["enabled"] = src.get("enabled", True)
                        job["raw_shell"] = sh
                        job["output_path"] = resolve_output(job)
                        job["raw_cmd"] = fmt_cmd(build_command(STATE["blender_exe"], job), sh)   # switch MODE back to RAW = this job as a command
                        made.append(job)
                        new_ids.append(job["id"])
                    i2 = next((i for i, j in enumerate(STATE["queue"]) if j["id"] == jid), -1)
                    if i2 >= 0 and STATE["queue"][i2].get("render_mode") == "raw":
                        STATE["queue"][i2:i2 + 1] = made
                    else:
                        busy = None
            if busy is None:
                self._send_json({"ok": False, "error": "the RAW job is gone - nothing changed"})
                return
            if busy:
                self._send_json({"ok": False, "error": "this job is rendering right now"})
                return
            save_config()
            push_state()
            push_log(f"[RAW] converted into {len(new_ids)} job(s)", "ok")
            for nid in new_ids:
                threading.Thread(target=probe_blend, args=(nid,), daemon=True).start()
            self._send_json({"ok": True, "ids": new_ids})
            return

        if parsed.path == "/api/recipes/list":
            self._send_json({"ok": True, "recipes": recipe_list(), "folder": RECIPE_DIR})
            return

        if parsed.path == "/api/recipes/open":
            try:
                os.makedirs(RECIPE_DIR, exist_ok=True)
                os.startfile(RECIPE_DIR)
                self._send_json({"ok": True})
            except Exception as e:
                self._send_json({"ok": False, "msg": f"Could not open: {e}"})
            return

        if parsed.path == "/api/recipes/save":
            try:
                if body.get("kind") == "queue":
                    with STATE_LOCK:
                        jobs = [dict(j) for j in STATE["queue"]]
                    data = json.loads(port_export(jobs))
                    if not data["jobs"]:
                        raise ValueError("the queue is empty")
                    file = recipe_save(body.get("name"), data)
                else:
                    with STATE_LOCK:
                        job = next((dict(j) for j in STATE["queue"] if j["id"] == body.get("id")), None)
                    keys = body.get("keys") if isinstance(body.get("keys"), list) else []
                    if not job or job.get("render_mode") == "raw":
                        raise ValueError("pick a normal (not RAW) job")
                    st, _ = port_clean_fields({k: job[k] for k in keys if k in PORT_KEYS and k not in RECIPE_NO and k in job}, "", "recipe")
                    if not st:
                        raise ValueError("tick at least one setting")
                    file = recipe_save(body.get("name"), {RECIPE_MARK: 1, "settings": st})
                push_log(f"[RECIPE] saved: {file}", "ok")
                self._send_json({"ok": True, "file": file})
            except (ValueError, OSError) as e:
                self._send_json({"ok": False, "msg": str(e)})
            return

        if parsed.path in ("/api/recipes/apply", "/api/recipes/load", "/api/recipes/delete"):
            path = recipe_path(body.get("file"))
            if not path:
                self._send_json({"ok": False, "msg": "Recipe file not found - press REFRESH."})
                return
            try:
                if parsed.path == "/api/recipes/delete":
                    os.remove(path)
                    push_log(f"[RECIPE] deleted: {body.get('file')}", "warn")
                    self._send_json({"ok": True})
                    return
                rc = recipe_read(path)
                if parsed.path == "/api/recipes/apply":
                    if rc["kind"] != "settings":
                        raise ValueError("this recipe is a saved queue - use LOAD in the RECIPES window")
                    with STATE_LOCK:
                        job = next((j for j in STATE["queue"] if j["id"] == body.get("id")), None)
                        busy = bool(job) and job["id"] == STATE.get("active_job_id")
                        if job and not busy and job.get("render_mode") != "raw":
                            job.update(rc["settings"])
                            job["output_path"] = resolve_output(job)
                    if not job or job.get("render_mode") == "raw":
                        raise ValueError("pick a normal (not RAW) job")
                    if busy:
                        raise ValueError("this job is rendering right now")
                    save_config()
                    push_state()
                    self._send_json({"ok": True, "name": rc["name"], "count": rc["count"]})
                    return
                if rc["kind"] != "queue":
                    raise ValueError("this recipe holds settings - apply it from a job's RECIPE menu")
                res = port_parse(rc["text"])
                made = port_make_jobs(res)
                with STATE_LOCK:
                    STATE["queue"].extend(made)
                save_config()
                push_state()
                push_log(f"[RECIPE] {rc['name']}: added {len(made)} job(s)", "ok")
                for job in made:
                    if job.get("render_mode") == "raw":
                        threading.Thread(target=raw_range_probe, args=(job["id"],), daemon=True).start()
                    elif os.path.isfile(job["blend_path"]):
                        threading.Thread(target=probe_blend, args=(job["id"],), daemon=True).start()
                self._send_json({"ok": True, "name": rc["name"], "count": len(made), "notes": res.get("notes", [])})
            except (ValueError, OSError) as e:
                self._send_json({"ok": False, "msg": str(e)})
            return

        if parsed.path == "/api/export":
            ids = body.get("ids")
            with STATE_LOCK:
                jobs = [dict(j) for j in STATE["queue"] if not isinstance(ids, list) or j["id"] in ids]
            text = port_export(jobs)
            self._send_json({"ok": True, "text": text, "count": len(json.loads(text)["jobs"])})
            return

        if parsed.path in ("/api/import/parse", "/api/import/apply"):
            res = port_parse(body.get("text") if isinstance(body.get("text"), str) else "", body.get("shell") or "auto")
            if parsed.path == "/api/import/parse" or not res.get("ok"):
                if res.get("ok"):                          # what each job will run, for the preview
                    with STATE_LOCK:
                        bexe = STATE["blender_exe"]
                    for n, j in enumerate(port_make_jobs(res), 1):
                        sv = job_saves(j)
                        if sv:
                            res.setdefault("notes", []).insert(0, f"job {n} WOULD SAVE A .BLEND FILE (found in: {', '.join(sv)}) - the tool will refuse to start it")
                    res["preview"] = [(j.get("name") or ntpath.basename(j.get("blend_path", "")) or "job", job_cmd_text(j, "ps" if j.get("render_mode") == "raw" else (res.get("shell") or "ps"), bexe))
                                      for j in port_make_jobs(res)]
                self._send_json(res)
                return
            made = port_make_jobs(res)
            with STATE_LOCK:
                STATE["queue"].extend(made)
            save_config()
            push_state()
            push_log(f"[IMPORT] added {len(made)} job(s)", "ok")
            for job in made:
                if job.get("render_mode") == "raw":
                    threading.Thread(target=raw_range_probe, args=(job["id"],), daemon=True).start()
                elif os.path.isfile(job["blend_path"]):
                    threading.Thread(target=probe_blend, args=(job["id"],), daemon=True).start()
            self._send_json({"ok": True, "ids": [j["id"] for j in made], "notes": res.get("notes", [])})
            return

        if parsed.path == "/api/queue/add_raw":
            jid = uuid.uuid4().hex[:8]
            with STATE_LOCK:
                n = 1 + sum(1 for j in STATE["queue"] if j.get("render_mode") == "raw")
                STATE["queue"].append({
                    "id": jid, "blend_path": "", "name": f"RAW COMMAND {n}", "render_mode": "raw",
                    "raw_cmd": "", "raw_shell": "ps", "enabled": True, "status": "ready",
                    "frame_start": 1, "frame_end": 1, "frame_step": 1, "single_frame": 1,
                    "scene_name": "", "scenes_list": [], "samples": 0, "scene_samples": 0,
                    "output_path": "", "out_dir": "", "out_name": "", "engine": "SCENE", "scene_engine": "",
                    "res": "?", "format": "", "format_override": "SCENE", "skip_existing": False, "alpha": False,
                    "extra_args": "", "last_frame": None, "blend_flags": {},
                })
            save_config()
            push_state()
            self._send_json({"ok": True, "id": jid})
            return

        if parsed.path == "/api/queue/add":
            paths = body.get("paths", [])
            ids = add_blend_files(paths, auto_probe=True)
            self._send_json({"added": ids})
            return

        if parsed.path == "/api/locate":
            wanted = body.get("files", [])
            found = locate_files(wanted)
            missing = [w.get("name") for w in wanted if w.get("name") not in found]
            ids = add_blend_files(list(found.values()), auto_probe=True) if found else []
            for name, path in found.items():
                push_log(f"[DROP] {name} -> {path}", "ok")
            for name in missing:
                push_log(f"[DROP] Could not find '{name}' on disk - drop it into the DROP ZONE window instead.", "warn")
            self._send_json({"added": ids, "found": found, "missing": missing})
            return

        if parsed.path == "/api/dropzone":
            port = self.server.server_address[1]
            opened = open_dropzone(port)
            self._send_json({"ok": True, "opened": opened})
            return

        if parsed.path == "/api/queue/probe":
            jid = body.get("id")
            if jid:
                threading.Thread(target=probe_blend, args=(jid,), daemon=True).start()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/queue/update":
            jid = body.get("id")
            fields = body.get("fields", {})
            allowed = (
                "render_mode", "frame_start", "frame_end", "frame_step", "single_frame",
                "scene_name", "samples", "out_dir", "out_name", "engine", "format_override",
                "skip_existing", "alpha", "fmt_quality", "fmt_compression", "fmt_depth", "fmt_codec", "py_code",
                "persistent", "adaptive", "adaptive_thr", "denoise", "raw_cmd", "raw_shell", "name", "fmt_color", "lock",
                "stages", "script_path", "script_args", "preview", "preview_pct", "preview_samples", "preview_thr",
                "extra_args", "enabled", "status", "allow_save"
            )
            with STATE_LOCK:
                job = next((j for j in STATE["queue"] if j["id"] == jid), None)
                if job:
                    for k in allowed:
                        if k in fields:
                            job[k] = fields[k]
                    if fields.get("status") == "ready":      # RESET: forget a paused / interrupted position
                        job.pop("resume_at", None)
                        job["last_frame"] = None
                    job["output_path"] = resolve_output(job)
                    probe_raw = (job.get("render_mode") == "raw" and ("raw_cmd" in fields or "raw_shell" in fields)
                                 and (job.get("raw_cmd") or "").strip())
                    if probe_raw:
                        job.pop("raw_range", None); job.pop("raw_range_cmd", None)
            if job and probe_raw:
                threading.Thread(target=raw_range_probe, args=(jid,), daemon=True).start()
            save_config()
            push_state()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/queue/remove":
            jid = body.get("id")
            with STATE_LOCK:
                STATE["queue"] = [j for j in STATE["queue"] if j["id"] != jid]
            save_config()
            push_state()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/queue/reorder":
            jid = body.get("id")
            delta = int(body.get("delta", 0))
            with STATE_LOCK:
                idx = next((i for i, j in enumerate(STATE["queue"]) if j["id"] == jid), -1)
                if idx >= 0:
                    nidx = max(0, min(len(STATE["queue"]) - 1, idx + delta))
                    STATE["queue"][idx], STATE["queue"][nidx] = STATE["queue"][nidx], STATE["queue"][idx]
            save_config()
            push_state()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/queue/clear_done":
            with STATE_LOCK:
                STATE["queue"] = [j for j in STATE["queue"] if j.get("status") != "done"]
            save_config()
            push_state()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/tg/save":
            with STATE_LOCK:
                if body.get("forget") is True:
                    STATE["tg"] = {}
                    STATE["tg_last"] = ""
                else:
                    STATE["tg"] = clean_tg({k: body[k] for k in ("token", "enabled", "progress", "names", "nick") if k in body}, STATE.get("tg", {}))
                bad = isinstance(body.get("token"), str) and body["token"].strip() and not TG_TOKEN_RE.match(body["token"].strip())
            save_config()
            push_state()
            self._send_json({"ok": not bad, "msg": "This does not look like a bot key (it looks like 123456789:AA...)." if bad else ""})
            return

        if parsed.path == "/api/tg/connect":
            res = tg_connect()
            push_state()
            self._send_json(res)
            return

        if parsed.path == "/api/tg/test":
            ok = tg_send(f"Test from BLND//CRUNCH on {tg_pc()}: notifications work.", force=True)
            self._send_json({"ok": ok, "msg": "" if ok else "Not connected yet: press CONNECT first (after pressing START in your bot)."})
            return

        if parsed.path == "/api/ui":           # text size / window size and place, remembered for the next launch
            with STATE_LOCK:
                STATE["ui"] = clean_ui(body, STATE.get("ui", {}))
            save_config()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/settings":
            with STATE_LOCK:
                if "blender_exe" in body:
                    STATE["blender_exe"] = body["blender_exe"]
                if "post_action" in body and body["post_action"] in ("none", "sleep", "shutdown"):
                    STATE["post_action"] = body["post_action"]
                if "post_delay" in body:
                    STATE["post_delay"] = max(5, int(body["post_delay"]))
                if "auto_retry" in body:
                    STATE["auto_retry"] = bool(body["auto_retry"])
                if "factory_startup" in body:
                    STATE["factory_startup"] = bool(body["factory_startup"])
            save_config()
            push_state()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/update/check":
            threading.Thread(target=check_updates, daemon=True).start()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/update/apply":
            threading.Thread(target=apply_update, args=(self._port(),), daemon=True).start()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/blenders/rescan":
            threading.Thread(target=scan_blenders, daemon=True).start()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/render/start":
            # Frames already on disk are never replaced without a yes: "ask" (default) / "yes" / "skip"
            choice = body.get("overwrite") if body.get("overwrite") in ("yes", "skip") else "ask"
            with STATE_LOCK:
                if STATE["status"] in ("running", "countdown", "aborting", "pausing"):
                    self._send_json({"ok": False, "msg": "Already running"})
                    return
                snap_q = [dict(j) for j in STATE["queue"]]
            over = overwrite_check(snap_q) if choice != "yes" else []
            if over and choice == "ask":
                self._send_json({"ok": False, "ask": over})
                return
            with STATE_LOCK:
                if STATE["status"] in ("running", "countdown", "aborting", "pausing"):
                    self._send_json({"ok": False, "msg": "Already running"})
                    return
                for o in over:                             # "skip": keep what is on disk
                    job = next((j for j in STATE["queue"] if j["id"] == o["id"]), None)
                    if not job:
                        continue
                    if o["locked"]:
                        job["enabled"] = False             # a LOCKED job can't skip frames: leave it out
                        push_log(f"[KEEP] {job.get('name')} is LOCKED TO .BLEND and can't skip existing frames - switched off, nothing replaced", "warn")
                    else:
                        job["skip_existing"] = True
                        push_log(f"[KEEP] {job.get('name')}: SKIP EXISTING switched on - the {o['count']} frame(s) on disk stay as they are", "ok")
                STATE["status"] = "running"     # claimed here, under the lock
            threading.Thread(target=render_worker, daemon=True).start()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/render/pause":
            PAUSE_FLAG = True
            CANCEL_POST_FLAG = True
            with STATE_LOCK:
                if STATE["status"] == "running":
                    STATE["status"] = "pausing"
            if ACTIVE_PROC is not None:
                try:
                    kill_proc(ACTIVE_PROC)
                except Exception:
                    pass
            push_state()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/render/abort":
            ABORT_FLAG = True
            CANCEL_POST_FLAG = True
            with STATE_LOCK:
                if STATE["status"] == "running":
                    STATE["status"] = "aborting"
            if ACTIVE_PROC is not None:
                try:
                    kill_proc(ACTIVE_PROC)
                except Exception:
                    pass
            push_state()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/render/cancel_post":
            CANCEL_POST_FLAG = True
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/job_folder":
            # 📂 FILE / 📂 OUT on a job card. Paths come from the job itself, never from the page.
            which, create = body.get("which"), bool(body.get("create"))
            with STATE_LOCK:
                job = next((dict(j) for j in STATE["queue"] if j["id"] == body.get("id")), None)
            if not job:
                self._send_json({"ok": False, "msg": "Job not found."})
                return
            blend, folder = job_folders(job)
            try:
                if which == "blend":
                    if blend and os.path.isfile(blend):
                        subprocess.Popen(["explorer", "/select,", ntpath.normpath(blend)])
                        self._send_json({"ok": True})
                    elif blend and os.path.isdir(ntpath.dirname(blend)):
                        os.startfile(ntpath.dirname(blend))
                        self._send_json({"ok": True, "msg": "The .blend file is not there any more - opened its folder."})
                    else:
                        self._send_json({"ok": False, "msg": ("Folder not found: " + ntpath.dirname(blend)) if blend else "This job has no .blend file."})
                    return
                if not folder:
                    self._send_json({"ok": False, "msg": "No output folder known for this job (set OUT, or READ FILE to get the .blend's own)."})
                    return
                plan, arg = folder_plan(folder)
                if plan == "open":
                    os.startfile(folder)
                    self._send_json({"ok": True})
                elif plan == "create" and create:
                    os.makedirs(folder, exist_ok=True)
                    push_log(f"Created output folder: {folder}", "ok")
                    os.startfile(folder)
                    self._send_json({"ok": True, "msg": "Folder created."})
                elif plan == "create":
                    self._send_json({"ok": False, "ask": True, "folder": folder, "parent": arg})
                else:
                    self._send_json({"ok": False, "msg": arg, "folder": folder})
            except Exception as e:
                self._send_json({"ok": False, "msg": f"Could not open: {e}"})
            return

        if parsed.path == "/api/open_folder":
            path = (body.get("path") or "").strip()
            if path:
                folder = path if os.path.isdir(path) else os.path.dirname(path)
                if folder and os.path.exists(folder):
                    os.startfile(folder)
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/cmd_preview":
            jid = body.get("id")
            shell = body.get("shell", "cmd")
            with STATE_LOCK:
                bexe = STATE["blender_exe"]
                fs = STATE["factory_startup"]
                post_action = STATE["post_action"]
                post_delay = STATE["post_delay"]
                if jid == "__ALL__":
                    jobs = [j for j in STATE["queue"] if j.get("enabled")]
                else:
                    job = next((j for j in STATE["queue"] if j["id"] == jid), None)
                    jobs = [job] if job else []
            if not jobs:
                self._send_json({"cmd": ""})
                return
            sep = " && " if shell == "cmd" else "; "
            chain = sep.join(job_cmd_text(j, shell, bexe, fs) for j in jobs)
            if jid == "__ALL__" and post_action == "sleep":
                tail = f"timeout /t {post_delay} && rundll32.exe powrprof.dll,SetSuspendState 0,1,0" if shell == "cmd" else f"Start-Sleep -Seconds {post_delay}; rundll32.exe powrprof.dll,SetSuspendState 0,1,0"
                chain = chain + sep + tail
            elif jid == "__ALL__" and post_action == "shutdown":
                tail = f"shutdown /s /t {post_delay}"
                chain = chain + sep + tail
            self._send_json({"cmd": chain})
            return

        self.send_response(404)
        self.end_headers()


class CrunchServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second server silently bind the same port,
    # so two instances could end up fighting over it. Exclusive bind instead.
    allow_reuse_address = False
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Closing the app window drops its connection - harmless, don't print a traceback for it.
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


AUTO_EXIT_AFTER = 20      # seconds with the app window closed (and nothing running) before the server quits
START_GRACE = 60          # never quit during the first minute (window opening, restart after update)


def auto_exit_watch():
    """Quit the server when the app window has been closed and NOTHING is going on.
    It never quits while a render, a post-render countdown, a PROBE or an update is running."""
    started = time.time()
    closed_since = None
    while True:
        time.sleep(2)
        with STATE_LOCK:
            busy = (STATE["status"] != "idle"
                    or ACTIVE_PROC is not None
                    or any(j.get("status") in ("running", "probing") for j in STATE["queue"])
                    or bool(STATE.get("update", {}).get("busy")))
        window_open = len(SSE_CLIENTS) > 0
        dropzone_open = DROPZONE_PROC is not None and DROPZONE_PROC.poll() is None
        if busy or window_open or dropzone_open or time.time() - started < START_GRACE:
            closed_since = None
            continue
        if closed_since is None:
            closed_since = time.time()
        elif time.time() - closed_since >= AUTO_EXIT_AFTER:
            print("App window closed and nothing is running - BLND//CRUNCH server stops.")
            save_config()
            os._exit(0)


def instance_alive(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
            return json.loads(r.read().decode("utf-8")).get("app") == "BLND_CRUNCH"
    except Exception:
        return False


def forward_to_instance(port, paths):
    try:
        with open(token_file(port), "r", encoding="utf-8") as f:
            tok = f.read().strip()
    except OSError:
        tok = ""
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/queue/add",
        data=json.dumps({"paths": paths}).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Crunch-Token": tok},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        r.read()


def open_ui(port):
    url = f"http://127.0.0.1:{port}"
    for edge in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ):
        if os.path.exists(edge):
            ui = STATE.get("ui", {})
            args = [edge, f"--app={url}"]
            # Own Edge profile: when the everyday Edge is already running (it nearly always is, in the background),
            # Edge ignores --window-size / --window-position and opens the window wherever it likes (e.g. on the
            # other monitor). A separate profile is a separate Edge, so the remembered size and place are used.
            try:
                prof = os.path.join(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), "BLND_CRUNCH", "edge_profile")
                os.makedirs(prof, exist_ok=True)
                args += [f"--user-data-dir={prof}", "--no-first-run", "--no-default-browser-check", "--disable-background-mode"]
            except OSError:
                pass
            if ui.get("max"):
                args.append("--start-maximized")
            else:                                   # the size / place the window had last time (1280 x 900 the first time)
                args.append(f"--window-size={ui.get('w', 1280)},{ui.get('h', 900)}")
                if "x" in ui and "y" in ui:
                    args.append(f"--window-position={ui['x']},{ui['y']}")
            subprocess.Popen(args)
            return
    os.startfile(url)


def main():
    port = 18765
    initial_blends = []
    no_ui = False
    wait_port = False
    for arg in sys.argv[1:]:
        if arg == "--wait-port":
            wait_port = True
        elif arg.startswith("--port="):
            port = int(arg.split("=", 1)[1])
        elif arg == "--no-ui":
            no_ui = True
        elif os.path.isdir(arg):
            initial_blends.append(os.path.abspath(arg))   # folder dropped on the .bat
        elif arg.lower().endswith(".blend") and os.path.exists(arg):
            initial_blends.append(os.path.abspath(arg))
        elif arg.lower().endswith(".blend"):
            print(f"[WARN] File not found, skipped: {arg}")

    # Single instance: if BLND//CRUNCH is already running, just hand the dropped
    # files over to it (the old .bat killed the running server - and with it the
    # progress tracking of a render that was still going).
    if wait_port:   # restarted after an update: give the old copy time to quit
        for _ in range(40):
            if not instance_alive(port):
                break
            time.sleep(0.25)

    if instance_alive(port):
        if initial_blends:
            forward_to_instance(port, initial_blends)
            print(f"Added {len(initial_blends)} file(s) to the running BLND//CRUNCH queue.")
        elif not no_ui:
            open_ui(port)
        return

    load_config()

    server = None
    if wait_port:   # after an update Windows can keep the port blocked for a while - keep trying
        for _ in range(120):
            try:
                server = CrunchServer(("127.0.0.1", port), Handler)
                break
            except OSError:
                time.sleep(1)
    try:
        if server is None:
            server = CrunchServer(("127.0.0.1", port), Handler)
    except OSError as e:
        print(f"[FATAL] Port {port} is busy ({e}). Close the other program or use --port=XXXXX")
        input("Press Enter to exit...")
        return

    # Lets a second launch (files dropped on the .bat) hand files to this running instance.
    try:
        with open(token_file(port), "w", encoding="utf-8") as f:
            f.write(API_TOKEN)
    except OSError:
        pass

    if initial_blends:
        add_blend_files(initial_blends, auto_probe=True)

    push_log(f"BLND//CRUNCH v{APP_VERSION} :: DEMOSCENE CLI RENDER ENGINE ONLINE", "sys")
    for nm, fr in RECOVERED:
        push_log(f"[RECOVER] {nm} was interrupted (power cut / crash) - it is PAUSED at frame {fr}. Press LAUNCH RENDER to continue.", "warn")
    push_log("Inspired by ilisho/blender-cmd-rendering-cheatsheet", "info")
    push_log(f"Listening on http://127.0.0.1:{port}", "info")
    push_log(f"Blender: {STATE['blender_exe']}" + (f"  ->  {resolve_exe(STATE['blender_exe'])}" if STATE['blender_exe'] == PATH_BLENDER else ""), "info")
    print(f"BLND//CRUNCH server running on http://127.0.0.1:{port}  (close this window to stop it)")

    threading.Thread(target=ticker, daemon=True).start()
    threading.Thread(target=scan_blenders, daemon=True).start()
    threading.Timer(3.0, check_updates).start()
    threading.Thread(target=auto_exit_watch, daemon=True).start()
    # The UI is opened only after the server is really listening
    # (the old .bat waited a fixed 1 second, so the window sometimes showed an error page).
    if not no_ui:
        threading.Timer(0.3, open_ui, args=(port,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if ACTIVE_PROC is not None:
            try:
                kill_proc(ACTIVE_PROC)
            except Exception:
                pass


if __name__ == "__main__":
    main()
