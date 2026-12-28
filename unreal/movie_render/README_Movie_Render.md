# UE_Movie_Render — Unreal Movie Render Queue batch toolchain

Consolidated 2026-12-25 from `D:\TTB\TOOLS\unreal_pipeline\` (files were scattered
between shot-build scripts). **Contents untouched** — every file was moved, not edited.
Paths inside the scripts resolve siblings from their own folder, so they still work.

> Note: `D:\TTB` on this session is a **mapped network drive** to
> `\\Kai-worker01\ttb`, i.e. these files physically live on the render worker.
> The desktop UI's saved settings were repointed here; a copy of the previous
> settings is next to it as `movie_render_settings.json.pre_move_*.bak`.

## Run it

Double-click **`Launch_Movie_Render.bat`** — that is the only file you need to touch.
It finds `movie_render_ui.py` in this same folder and starts the PySide6 GUI.

On a **newly built machine**, run **`Check_This_Machine.bat`** first. It prints PASS/FAIL for
every prerequisite (Python+PySide6, Unreal 5.5, the project, the caches, the tool files,
ffprobe) so a fresh box never has to be debugged blind. Full install instructions, with
download links and the traps we have already hit, live in `docs/INSTALL_NEW_MACHINE.md`.

Requires a Python that can `import PySide6` (the launcher discovers any: per-user, system-wide,
`py -3.x` launcher, or PATH — and prints which one it used). Pin one explicitly with
`setx KECHUA_PYTHON "C:\path\to\python.exe"`.

## What each file is

| File | Role |
|---|---|
| `Launch_Movie_Render.bat` | Entry point. Checks Python + PySide6, opens the GUI. |
| `movie_render_ui.py` | PySide6 GUI: pick shots, preset LOW/HIGH, format mov/exr/png, run, read log. Saved settings live in `%APPDATA%\Kechua\PipelineManager\movie_render_settings.json`. |
| `movie_batch_runner.py` | Outside-Unreal driver: one `UnrealEditor-Cmd.exe` **per shot**, calls `movie_render.py`. CLI: `--manifests-dir --content-root --project --engine-cmd --render-script --presets --preset LOW/HIGH --format mov/exr/png --output-root --episode --log-dir --limit --skip-existing --timeout-minutes`. |
| `movie_render.py` | Runs **inside** Unreal (MRQ). Renders ONE already-built shot. Does NOT create sequences — build the shot first with `unreal_pipeline\Build_Shot_UI`. |
| `render_presets.json` | LOW (preview) / HIGH (production) MRQ settings. |
| `reference/mrq_probe.py` | One-off MRQ capability dump (which settings classes/props this engine build exposes). |
| `reference/mrq_capabilities.json`, `mrq_enums.json` | Probe output, reference only — not read at render time. |
| `docs/CMD_REFERENCE.txt` | Original notes file with the hand-written batch commands. |
| `batch_logs/` | Created by the runner. Logs land here (settings `log_dir`). |

## Filenames are load-bearing

`movie_render_ui.py` builds its defaults as `HERE / "movie_batch_runner.py"`,
`HERE / "movie_render.py"`, `HERE / "render_presets.json"`, and `movie_batch_runner.py`
defaults `--render-script`/`--presets` the same way. **Do not rename these three files**
or the UI will point at nothing. Renaming the folder is fine.

## Related but deliberately NOT here

- `unreal_pipeline\build_shot.py`, `batch_runner.py`, `Launch_Unreal_Shot_Build.bat`,
  `Build_Shot_UI\` — the **shot build** (spawn caches, build sequence, review frames).
  Build first, render second: `movie_render.py` refuses shots without `_LVL`/`_SEQ`.
- `unreal_pipeline\batch_logs\` — historical shot-build logs.

## Rollback

`D:\TTB\_BACKUPS\UE_Movie_Render_<stamp>.zip` holds the pre-move files and the original
UI settings. To undo: extract it back into `D:\TTB\TOOLS\unreal_pipeline\` and restore
`movie_render_settings.json` from `ui_settings/` inside the zip.
