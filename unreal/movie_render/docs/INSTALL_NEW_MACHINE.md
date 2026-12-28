# New machine setup — Kechua Unreal pipeline

Everything a freshly built machine needs before `Launch_Movie_Render.bat` will work.
Written from the KAI-WORKER04 build (2026-12-26), where the only missing piece was
**Python + PySide6** — but the list below is the complete set, in install order.

> Verify with **`Check_This_Machine.bat`** in the tool folder. It prints PASS/FAIL for
> every prerequisite below, so you do not have to remember any of this.

---

## 1. What this machine actually needs

| Purpose | Software | Required? |
|---|---|---|
| Render shots / drive MRQ | **Unreal Engine 5.5** (+ Epic Games Launcher) | **Yes** |
| Run the Movie Render GUI | **Python 3.11** + **PySide6** | **Yes** |
| Run the batch runner from CLI | Python 3.11 (stdlib only, no PySide6) | **Yes** (same install) |
| Inspect/verify media, lineup tool | **FFmpeg + ffprobe** | Recommended |
| Access production data | **D:\TTB** and **D:\TTBPOST** (local disk or mapped share) | **Yes** |
| GPU rendering | **NVIDIA driver** (Studio branch) | **Yes** |
| Shot *build* only (not render) | **Maya 2022** (`mayapy.exe`) | Only for assets/caches |

Rendering alone does **not** need Maya, git, or anything else.

---

## 2. Unreal Engine 5.5

1. Download the Epic Games Launcher: https://store.epicgames.com/en-US/download
2. Install it, sign in with the studio account.
3. Launcher → **Unreal Engine** tab → **Library** → `+` → select **5.5.x** → Install.
   The engine must match **5.5** — `build_shot.py` / `movie_render.py` are written against
   the UE 5.5 Python API (`MoviePipeline*` settings classes were renamed in 5.4/5.6).
4. Expected path (do not move it):
   `C:\Program Files\Epic Games\UE_5.5\Engine\Binaries\Win64\UnrealEditor-Cmd.exe`

If the engine lives somewhere else, every command line must pass
`--engine-cmd "<full path to UnrealEditor-Cmd.exe>"` — the tools never guess.

## 3. Python 3.11 + PySide6  ← the piece missing on KAI-WORKER04

1. Download **Windows installer (64-bit)** for 3.11.x: https://www.python.org/downloads/windows/
2. In the installer:
   * tick **Add python.exe to PATH**
   * tick **py launcher** (installs `py.exe`)
   * "Install for all users" is fine but *not* required; a per-user install lands in
     `%LOCALAPPDATA%\Programs\Python\Python311` and our launcher handles both.
3. Open a **new** Command Prompt and verify:
   ```
   py -3.11 -V
   ```
4. Install the Qt binding the GUI needs:
   ```
   py -3.11 -m pip install --upgrade pip
   py -3.11 -m pip install PySide6
   ```
5. Verify the exact thing the launcher tests:
   ```
   py -3.11 -c "import PySide6; print(PySide6.__version__)"
   ```

### Python traps we have already been bitten by

* **`python --version` says "Python was not found; run without arguments to install from the
  Microsoft Store…"** — that is *not* an "installed in the wrong place" error. It is the
  Microsoft Store **app execution alias** (`%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe`,
  a 0-byte stub) firing because no real `python` is on PATH. The real install is usually fine:

   ```
   py --list                 <- lists every registered interpreter, PATH-independent
   py -3.11 -V               <- prints the version if 3.11 is registered
   dir "%LOCALAPPDATA%\Programs\Python"
   dir "C:\Program Files\Python311\python.exe"
   ```

  Fix, any one of:
  1. Re-run the python.org installer → **Modify** → tick **Add python.exe to PATH**, then open
     a **new** Command Prompt (PATH is inherited at launch, an old window keeps the old PATH).
  2. Disable the alias: Settings → Apps → Advanced app settings → App execution aliases →
     switch off **python.exe** and **python3.exe**.
  3. Do neither and still work: our launcher and `Check_This_Machine.bat` discover Python by
     testing `import PySide6` on `%LOCALAPPDATA%\Programs\Python\Python31x`,
     `C:\Program Files\Python31x` and the `py -3.x` launcher — **PATH is irrelevant to them**.
     PATH only matters for `ffmpeg`/`ffprobe`.

* **Windows Store stub.** `%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe` exists on every
  Windows 11 install but is a 0-byte alias that imports nothing — it makes it look like
  "python is installed" while `import PySide6` always fails. Our launcher skips it because
  it tests the import, not the file's existence.
* **`python` on PATH is not necessarily the 3.11 you installed.** On this workstation
  `python` is 3.14 and has no PySide6, while `py -3.11` does. Always pin with `py -3.11`.
* **`KECHUA_PYTHON` left as the documented placeholder.** Someone ran
  `setx KECHUA_PYTHON "C:\path\to\python.exe"` literally. The launcher now reports it as
  `[skip] ... that file does not exist` and carries on, but remove it:
  ```
  REG delete HKCU\Environment /v KECHUA_PYTHON /f
  ```
  (or set it to a real interpreter and open a new shell).

## 4. FFmpeg / ffprobe (recommended)

1. Download a build: https://www.gyan.dev/ffmpeg/builds/ → `ffmpeg-release-essentials.zip`
2. Extract to `C:\ffmpeg` so that `C:\ffmpeg\bin\ffmpeg.exe` exists.
3. Add `C:\ffmpeg\bin` to the **System** PATH (Environment Variables → Path → New).
4. Verify: `ffprobe -version`

Used to inspect/verify renders (`nb_frames`, fps, duration), not by MRQ itself.

## 5. Production storage (D: drive)

All scripts expect **`D:\TTB\...`** (scenes, caches, tools) and **`D:\TTBPOST\...`**
(the Unreal project). On a machine where those are on the render server, map the share as
drive **D:** — the drive letter matters, the UNC path does not work in every script:

```
net use D: \\Kai-worker01\ttb /persistent:yes
```

Verify: `dir D:\TTBPOST\TTBPOST.uproject` and `dir D:\TTB\scenes\EP04\Animation\cache`.

## 6. GPU / driver

* NVIDIA **Studio** driver (not Game Ready) for stability in long renders.
* RTX 30-series or newer, 8 GB VRAM is enough for EP04 at 1080p.
* Render settings we rely on: Lumen on, Temporal AA method `AAM_NONE`, ProRes via MRQ.
* Do not run two renders at once on one GPU — they halve each other's speed and make any
  timing measurement meaningless.

## 7. Maya 2022 (shot build only — not needed to render)

* Autodesk Maya **2022** (project is 2022, not 2024).
* Headless cache export uses `C:\Program Files\Autodesk\Maya2022\bin\mayapy.exe`.
* Maya's `mayapy` writes to a log file, not stdout — the export scripts know this.

---

## 8. Smoke test after all installs

```
Check_This_Machine.bat                     <- PASS/FAIL for everything above
Launch_Movie_Render.bat                    <- GUI must open
```

First lines of the launcher must look like:

```
  [use ] C:\Users\<user>\AppData\Local\Programs\Python\Python311\python.exe
Python      : C:\Users\<user>\AppData\Local\Programs\Python\Python311\python.exe
Python 3.11.9
PySide6     : 6.12.0
Starting Movie Render UI...
```

Then render **one short shot** at preset MID before committing to a batch:

```
python movie_batch_runner.py --manifests-dir "D:/TTB/scenes/EP04/Animation/cache" ^
  --project "D:/TTBPOST/TTBPOST.uproject" ^
  --engine-cmd "C:\Program Files\Epic Games\UE_5.5\Engine\Binaries\Win64\UnrealEditor-Cmd.exe" ^
  --preset MID --format mov --shot EP04_SH030 --limit 1 --output-root "D:/TTB/Renders_TEST"
```

Two facts to keep in mind when reading timings on a new machine:

* **The first render of a level in a session is ~4x slower** (shader/Lumen warm-up). MID
  measured 8.6 min cold vs 2.5 min warm on the same 22-frame shot. Never benchmark the
  first shot.
* **Every shot is its own `UnrealEditor-Cmd.exe`**, so ~70 s of engine start is paid per
  shot. On short shots that, not sampling, is most of the wall time.

## 9. Case study — KAI-WORKER04 (first fresh build, 2026-12-26)

The machine reported *"The system cannot find the batch label specified - try_launcher"* and
then *"no Python interpreter with PySide6 was found"*, which looked like one problem. The
report from `Diagnose_Machine.bat` showed **two**:

```
FOUND C:\Users\unreal04\AppData\Local\Programs\Python\Python311\python.exe
   PySide6 : NO                     <- pip: WARNING: Package(s) not found: PySide6
UE_5.5 UnrealEditor-Cmd.exe : MISSING         <- C:\Program Files\Epic Games does not exist
```

Lessons, in order:

1. Python **was** installed in the right place and on PATH. The scary
   `python --version` → "not found … Microsoft Store" was only a **stale shell** opened
   before the install, and the Store alias shadowing it. A new window fixes that; nothing
   else was wrong.
2. **The GUI's dependency is PySide6, not Python.** `py -3.11 -V` succeeding proves nothing.
   The test is `py -3.11 -c "import PySide6"`.
3. **This machine had no Unreal Engine at all**, so it could never have rendered — the
   Python error just stopped us noticing. `Check_This_Machine.bat` reports both.
4. Order of work on a fresh box: Python → PySide6 → UE 5.5 → `net use D:` → `Check_This_Machine.bat`
   → one MID render.

Offline install path (no internet on the render node). The wheels are already staged on the
share at `D:\TTB\_INSTALLERS` (247 MB, PySide6 6.12.1 for cp310-abi3 = works on 3.10–3.13):

```
py -3.11 -m pip install --no-index --find-links D:\TTB\_INSTALLERS PySide6
```

To re-stage them from a machine with internet:

```
py -3.11 -m pip download PySide6 --dest D:\TTB\_INSTALLERS --only-binary=:all:
```

## 10. Traps recorded from real failures

| Symptom | Cause | Fix |
|---|---|---|
| `The system cannot find the batch label specified - try_launcher` | `.bat` had **LF-only** line endings; cmd cannot resolve labels in a Unix-terminated batch file | launcher rewritten **CRLF + label-free** (a rewrite that keeps LF will reintroduce it) |
| `Python not found at C:\Users\Ravis\...` on another machine | hard-coded interpreter path of one user account | launcher discovers any interpreter that can `import PySide6` |
| `ERROR: PySide6 is not installed for this Python` | picked a Python without PySide6 (often 3.14, or the Store stub) | `py -3.11 -m pip install PySide6`, or pin `KECHUA_PYTHON` |
| `save_current_level() returned False` + `MoveFile ... Error Code 32` | another process holds the `.umap` (editor session / Explorer preview / previous run shutting down) | retry with no Unreal process running |
| `movie_render.py` refuses a shot | the shot has no `_LVL`/`_SEQ` — render only consumes built shots | build it first with `Build_Shot_UI` |
