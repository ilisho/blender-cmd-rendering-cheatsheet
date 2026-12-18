# BLND//CRUNCH: guide for AI assistants

Read this when someone asks you to prepare render jobs for BLND//CRUNCH. It tells you what the tool
does and the exact text it accepts. You only write text: the person pastes it into the tool, reads the
preview, and decides whether to add it.

## What the tool is

BLND//CRUNCH is a render queue for Blender on Windows. Each job runs Blender in the background
(`blender -b`), one after another. A job never saves the `.blend` file: every setting is applied in
memory for that render only.

The person gets your jobs into the tool with the **IMPORT** button. **EXPORT** copies their current
queue as text, so they can paste it to you and ask for changes.

## Two things IMPORT accepts

1. **Jobs text** (preferred): the JSON format below. Send it in one code block.
2. **Plain Blender commands** for PowerShell or CMD. The tool turns simple ones into normal jobs.
   Commands it can't read (loops, functions, `if`) are added as one RAW job and run as typed.

## Jobs text

```json
{
  "blnd_crunch_jobs": 1,
  "jobs": [
    {
      "blend_path": "C:\\projects\\demo\\scene.blend",
      "render_mode": "anim",
      "frame_start": 1,
      "frame_end": 120,
      "out_dir": "C:\\renders\\demo",
      "out_name": "shot_####"
    }
  ]
}
```

Rules:

- `"blnd_crunch_jobs": 1` must be there. `jobs` is a list, in the order they should render.
- Write only the fields you want to set. Anything you leave out keeps the value saved in the `.blend`.
- `blend_path` is required (except for raw jobs) and must be a full Windows path ending in `.blend`.
  In JSON every backslash is doubled: `C:\\renders\\demo`.
- Use real paths the person gave you. If you don't know a path, ask; don't guess one.
- Unknown fields are ignored with a note. A wrong value type is refused, and nothing is added.

### Fields

| Field | Type | Meaning |
|---|---|---|
| `blend_path` | text | Full path to the `.blend` file. |
| `name` | text | Label in the queue. Default: the file name. |
| `render_mode` | `"scene"` / `"anim"` / `"single"` / `"raw"` | Which frames. `scene`: the range saved in the file. `anim`: `frame_start` to `frame_end`. `single`: one frame, `single_frame`. `raw`: see below. |
| `frame_start`, `frame_end`, `frame_step` | whole numbers | Range for `anim`. Step 2 renders every second frame. |
| `single_frame` | whole number | The frame for `single`. |
| `scene_name` | text | Scene to render. Empty: the scene that was active when the file was saved. |
| `engine` | `"SCENE"` / `"CYCLES"` / `"BLENDER_EEVEE"` / `"BLENDER_WORKBENCH"` | `SCENE` keeps the file's engine. |
| `samples` | whole number | Render samples. 0 keeps the file's value. |
| `out_dir` | text | Folder for the frames (full path). Empty: the output saved in the file. |
| `out_name` | text | File name of the frames. `####` is the frame number; it is added if missing. |
| `format_override` | `"SCENE"` / `"PNG"` / `"OPEN_EXR"` / `"OPEN_EXR_MULTILAYER"` / `"JPEG"` / `"WEBP"` / `"TIFF"` / `"AVIF"` / `"FFMPEG"` | Output format. `SCENE` keeps the file's format. |
| `fmt_color` | `"BW"` / `"RGB"` / `"RGBA"` | Colour mode, where the format allows it. |
| `fmt_depth` | text, e.g. `"8"`, `"16"`, `"32"` | Bit depth, where the format allows it. |
| `fmt_codec` | text, e.g. `"ZIP"`, `"DWAA"`, `"DEFLATE"` | EXR or TIFF compression type. |
| `fmt_quality` | whole number 1-100 | JPEG / WebP / AVIF / EXR DWA quality. 0 keeps the file's value. |
| `fmt_compression` | text, `"0"`-`"100"` | PNG compression. |
| `alpha` | true / false | Transparent background: film transparent, transparent glass, RGBA output. |
| `skip_existing` | true / false | Don't render frames that are already in the output folder. |
| `persistent`, `adaptive`, `denoise` | `""` / `"on"` / `"off"` | Persistent data, adaptive sampling (noise threshold), denoising. `""` keeps the file's setting. |
| `adaptive_thr` | text, e.g. `"0.01"` | Noise threshold for adaptive sampling. |
| `py_code` | text | Python run inside Blender right before the render, after all settings above. |
| `script_path`, `script_args` | text | A `.py` file run with `-P`, and its arguments (they go after `--`). Several scripts: full paths separated by `;`, run in that order. |
| `extra_args` | text | Extra Blender command-line arguments. |
| `stages` | list | Frame ranges with their own collections, see below. |
| `preview` | true / false | Preview quality, see below. |
| `preview_pct`, `preview_samples`, `preview_thr` | whole number, whole number, text | Preview picture size in % of the file's resolution (default 40), samples (100), noise threshold (`"0.03"`, `"0"` = off). |
| `lock` | true / false | Render exactly as saved in the file; every other field of the job is ignored. |
| `enabled` | true / false | false: the job is added but switched off in the queue. |

### Stages: ranges with different collections

One job, several frame ranges, each range with its own collections switched on or off for rendering.
Each stage is its own Blender run. Frames between stages are not rendered.

```json
{
  "blnd_crunch_jobs": 1,
  "jobs": [
    {
      "blend_path": "C:\\projects\\demo\\scene.blend",
      "out_dir": "C:\\renders\\demo",
      "out_name": "shot_####",
      "stages": [
        { "start": 1,   "end": 100, "on": ["Props"],              "off": ["Characters"] },
        { "start": 101, "end": 240, "on": ["Props", "Characters"], "off": [] }
      ]
    }
  ]
}
```

Collection names must match the file exactly. If you don't know them, ask.

### Preview quality without touching the file

`"preview": true` renders a quick look: a smaller picture and fewer samples, set in memory only. The
frames go to a `_preview` subfolder of the output folder, so full-quality frames are never overwritten.

```json
{
  "blnd_crunch_jobs": 1,
  "jobs": [
    {
      "blend_path": "C:\\projects\\demo\\scene.blend",
      "out_dir": "C:\\renders\\demo",
      "out_name": "shot_####",
      "preview": true,
      "preview_pct": 40,
      "preview_samples": 100,
      "preview_thr": "0.03"
    }
  ]
}
```

### Raw jobs

A raw job is a CMD or PowerShell command the queue runs exactly as typed. Use it only when normal
fields can't express what is needed.

```json
{
  "blnd_crunch_jobs": 1,
  "jobs": [
    {
      "render_mode": "raw",
      "name": "two files in a row",
      "raw_shell": "ps",
      "raw_cmd": "& blender -b \"C:\\projects\\demo\\a.blend\" -a\n& blender -b \"C:\\projects\\demo\\b.blend\" -a"
    }
  ]
}
```

- `raw_shell` is `"ps"` (PowerShell) or `"cmd"`.
- Start Blender with plain `blender`.
- Progress is read from Blender's own output, so keep `-s` / `-e` or `-f` in the command when you can.

## Recipes

The tool keeps recipes as small files in a `recipes` folder next to it. If the person asks you to write
one, there are two kinds:

- A **queue recipe** is exactly a jobs text (above) with a `"name"` added at the top level.
- A **settings recipe** holds settings without any paths and can be applied to any job:

```json
{
  "blnd_crunch_recipe": 1,
  "name": "EXR 16 alpha",
  "settings": { "format_override": "OPEN_EXR", "fmt_depth": "16", "alpha": true }
}
```

`settings` takes the same fields as a job, except paths and names (`blend_path`, `name`, `out_dir`,
`script_path`), raw commands, `enabled` and `lock`. The person saves it as a `.json` file in that folder.

## Changing an existing queue

When the person pastes their EXPORT text and asks for a change, send back the whole jobs text with the
change made, in the same order, so they can import it as it is. Say in one line what you changed.

## What to keep in mind

- Do only what was asked. Don't add steps on your own (a bake, a cleanup, a shutdown command, a
  different output format). If you think one is needed, ask first.
- Never save the `.blend`: no `save_mainfile` / `save_as_mainfile` in `py_code`, scripts or raw commands.
  A render job changes things in memory only. The tool refuses to start a job whose code saves a file.
- Keep it short: leave out fields that keep the file's value.
- The tool does not check that collections, scenes or scripts exist in the file; a wrong name shows up
  only when the render runs. A missing `.blend` file is flagged at import.
- Sleep or shutdown after the queue is set in the tool itself (AFTER DONE), not in a command.
- The person reads the exact commands in the import preview before anything is added. Write them so
  that preview is easy to check.
