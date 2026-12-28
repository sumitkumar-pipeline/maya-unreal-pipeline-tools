# Unreal Shot Build — Implementation Manual & Operating Procedure

| | |
|---|---|
| **Document ID** | TTB-PIPE-UE-SHOTBUILD |
| **Tool version** | `build_shot.py` **V15**, `batch_runner.py` (matching) |
| **Status** | Verified on UE 5.5 — 3/3 shots built and rendered (EP03 SH155/156/157) |
| **Owner** | Pipeline / Technical Direction |
| **Audience** | Artists & operators (§7–§11) · Engineers & TDs (§1–§6, §12–§15) |
| **Last verified** | 2026-09-23, EP03 three-shot batch, 17.1 min total |

---

## 1. Purpose & scope

This document is the **single source of truth** for building animation shots in Unreal Engine from Maya-authored cache data, and for producing review frames a Lighting TD can judge.

**In scope**

- Taking a finished Maya animation shot (Alembic geometry caches + camera FBX + a set assignment) and turning it into a populated, sequenced, renderable Unreal shot.
- Producing 3 QC review frames per shot (first / middle / last) at 1920×1080, 16:9.
- Batch orchestration across an entire episode, with per-shot crash isolation and honest reporting.

**Out of scope**

- Full-movie / sequence rendering at every frame. That is a separate concern (Runner C, §16) and is not implemented here.
- Maya-side cache export. That produces the inputs this tool consumes; see §6.1 for the contract. (Maya cache export automation is the next pipeline deliverable.)
- Lookdev authoring. The tool reports missing materials; it does not create them.

**Design principle:** one shot is one process. A crash, hang or corrupt cache must cost one shot — never the episode.

---

## 2. What the tool actually does

Two Python files, one job each.

| File | Role | Runs where |
|---|---|---|
| `batch_runner.py` | Orchestrator. Finds manifests, launches one engine process per shot, enforces timeouts, captures logs, writes the batch summary. | Plain `python.exe`, **outside** Unreal |
| `build_shot.py` | Builder. Runs *inside* Unreal. Builds the level, imports caches, spawns actors, builds the sequence, submits the render, writes the build report. | `UnrealEditor-Cmd.exe` |

### 2.1 Build phases (`build_shot.py`, in execution order)

The script logs a `[PHASE]` marker for each of these. Use them to locate exactly where a run died.

| # | Phase marker | What happens | Typical failure |
|---|---|---|---|
| 1 | `build_shot_level` | Creates/opens the thin per-shot level and streams the approved set master into it as an `AlwaysLoaded` sub-level. Never duplicates the master. | Set not registered in registry; wrong map path |
| 2 | `cleanup_master_set_contamination` | Removes stray `GeometryCacheActor` / generated `CineCameraActor` that a previous run baked into the **set** package. Protects the shared set for every future shot. | Package locked / read-only |
| 3 | `cleanup_previous_shot_actors` | Removes stale generated actors from **this shot's** level only (tagged `TTB_SHOT_GENERATED` / `TTB_SHOT_CAMERA`). | Actor held open in another session |
| 4 | `import_geometry_caches` | Imports each `.abc` as a `GeometryCache`, auto-matches materials, force-saves and reloads before spawn. | Missing `.abc`; malformed cache |
| 5 | `spawn_shot_actors` | Spawns one `GeometryCacheActor` per cache plus the shot camera `Camera:unreal_cam`. | Level not current after import |
| 6 | `build_level_sequence` | Creates the Level Sequence, binds the camera, imports the camera FBX animation as a transform track. | FBX helper node stripped / empty track |
| 7 | `render_review_frames` | Sets crop to 1.7778, purges stale frames, submits 3 MRQ jobs (one per frame), waits, verifies PNGs exist. | MRQ executor mismatch; output path unwritable |
| 8 | *(report)* | Writes `<SHOT>_build_report.json` with cache count, material issues and status. | — |

### 2.2 Why the render runs in a separate process

MRQ is submitted through `render_queue_with_executor_instance()` using **`MoviePipelineNewProcessExecutor`**, which spawns a child `UnrealEditor-Cmd.exe` that renders on its **own game loop**.

This matters because Python inside Unreal runs on the game thread. A blocking wait in the parent would stall the very loop MRQ needs to advance frames — the render would submit and then die. With the child process, the parent may block safely while the child renders.

**Consequence the operator will see:** a separate CMD window appears during the render phase of each shot. That is expected and correct. Do not close it.

### 2.3 Executor fallback order

`MoviePipelineNewProcessExecutor` → `MoviePipelineInProcessExecutor` → `MoviePipelinePIEExecutor`

Only the first is verified end-to-end on this build. The fallbacks exist so a submission failure degrades instead of aborting. The log states which one was used:

```
MRQ render submitted via MoviePipelineNewProcessExecutor via render_queue_with_executor_instance.
```

---

## 3. Prerequisites

### 3.1 Machine & software

| Item | Value used in production |
|---|---|
| Unreal Engine | **5.5** — `C:/Program Files/Epic Games/UE_5.5/Engine/Binaries/Win64/UnrealEditor-Cmd.exe` |
| Python (orchestrator only) | System `python.exe` on PATH (3.11 verified). Unreal's own Python handles the in-editor script. |
| GPU | Discrete GPU with a real context. **Do not use `-nullrhi`** — MRQ needs a rendering device. |
| Project | `D:/TTBPOST/TTBPOST.uproject` |
| Plugins | Movie Render Queue (+ its dependencies), Python Editor Script Plugin, Geometry Cache |

### 3.2 Paths & conventions

| Path | Meaning |
|---|---|
| `D:/TTB/scenes/<EPISODE>/cache/<shot_folder>/shot_manifest.json` | Per-shot input contract (§6.1) |
| `D:/TTB/TOOLS/unreal_pipeline/set_registry.json` | Set registry (§6.2) |
| `D:/TTB/TOOLS/unreal_pipeline/batch_logs/` | Batch logs, launcher files, `batch_summary_*.json` |
| `D:/TTBPOST/Content/Cine/<EPISODE>/Renders/Single_Image/` | Review PNGs + `<SHOT>_build_report.json` |
| `D:/TTB/TOOLS/unreal_pipeline/scripts/verify_batch_log.py` | Post-run log verifier (§10) |

### 3.3 Permissions

The operator account needs **create, write and delete** on the review output folder and the set/shot `.umap` locations. The tool probes this at startup and logs the result:

```
[PERM] Review output folder ready: ...
```

A failed probe aborts the shot early with an explicit message — better than failing after a 20-minute cache import.

### 3.4 Source control

Source-control prompts are soft-disabled for headless runs. If the project uses Perforce, the workspace must already be synced and writable; the tool will not check files out interactively.

---

## 4. Deployment — new workstation

Follow in order. Do not skip the verification step; a silent path mistake costs a full batch.

1. **Install UE 5.5** and confirm `UnrealEditor-Cmd.exe` exists at the path in §3.1.
2. **Copy the pipeline folder** to a local or mapped drive, e.g. `D:/TTB/TOOLS/unreal_pipeline`. Keep `build_shot.py`, `batch_runner.py`, `set_registry.json`, and `scripts/` together — `batch_runner.py` resolves `build_shot.py` relative to itself unless `--build-shot-script` is passed.
3. **Sync the Unreal project** so the set master levels and any referenced assets exist locally. A missing set master fails at phase 1.
4. **Create the output root** and confirm write access:
   ```
   D:/TTBPOST/Content/Cine/<EPISODE>/Renders/Single_Image
   ```
5. **Register every set you will use** in `set_registry.json` (§6.2). Unregistered set names fail at phase 1.
6. **Smoke-test with one shot** before any batch (§7). Confirm in the log: version banner, set streamed, caches imported, `Review render OK`, 3 PNGs on disk.
7. **Record the machine's timings** in §13 so capacity estimates stay honest.

### 4.1 Engine invocation flags — do not change casually

| Flag | Why |
|---|---|
| `-unattended` | Suppresses modal dialogs that would otherwise hang a headless run |
| `-nopause -nosplash` | Prevents blocking prompts / startup splash |
| `-windowed` | MRQ needs a real GPU context; **not** `-nullrhi` |
| `-ExecutePythonScript=<launcher.py>` | Runs the **full editor** with UnrealEd/Slate subsystems. `-run=pythonscript` does **not** — the build script depends on editor subsystems |
| `-abslog=<path>` + `-stdout -FullStdOutLogOutput` | `-log=` does not reliably capture the full editor log under this launch mode |

---

## 5. Directory & artifact map

```
<render root>/<EPISODE>/Renders/Single_Image/
    EP03_SH156_0001.png            # first frame
    EP03_SH156_0085.png            # middle frame
    EP03_SH156_0170.png            # last frame
    EP03_SH156_build_report.json   # per-shot machine-readable result

<log dir>/
    EP03_SH156_20260923_161625_902838.log     # parent (builder) log
    EP03_SH156_20260923_161625_902838_2.log   # MRQ child log — expected, not an error
    _launcher_*.py                            # generated launcher per shot
    batch_summary_20260923_162543.json        # whole-batch summary
```

**The `_2.log` file is normal.** It is the child renderer's log. It contains no build-phase output; that is correct. Judge build success from the parent log only.

---

## 6. Data contracts

These two files are the entire interface between Maya and Unreal. Get them right and the build is deterministic.

### 6.1 `shot_manifest.json` — per shot

| Key | Type | Required | Meaning |
|---|---|---|---|
| `shot_name` | string | yes | Maya-side shot name, e.g. `TTb_ANIM_EP03_S156_01` |
| `shot_short` | string | yes | Short code used in filenames and the level name, e.g. `EP03_SH156` |
| `start_frame` | number | yes | First frame of the shot's frame range |
| `end_frame` | number | yes | Last frame |
| `camera_fbx` | path | yes | Camera animation FBX exported from Maya |
| `abc_caches` | list[path] | yes | Alembic geometry caches for this shot |
| `environment_set` | string | yes | Set key that must exist in `set_registry.json` |
| `environment_set_note` | string | no | Free text for humans; ignored by the tool |

Example:

```json
{
  "shot_name": "TTb_ANIM_EP03_S155_02",
  "shot_short": "EP03_SH155",
  "start_frame": 1.0,
  "end_frame": 75.0,
  "camera_fbx": "D:/TTB/scenes/EP03/cache/TTb_ANIM_EP03_S155_02/EP03_SH155_Cam.fbx",
  "abc_caches": [
    "D:/TTB/scenes/EP03/cache/TTb_ANIM_EP03_S155_02/EP03_SH155_DRQ.abc"
  ],
  "environment_set": "Treehouse_Int",
  "environment_set_note": "Animation scene uses a grey dummy set; approved lit set is streamed by the build."
}
```

**Frame range drives the review frames.** The tool reads `start_frame`/`end_frame` and renders first, middle, last — so the manifest is the only place to correct frame selection. Do not hardcode ranges anywhere else.

### 6.2 `set_registry.json` — one entry per reusable set

```json
{
  "Treehouse_Int": {
    "master_level": "/Game/Environments/Treehouse/Maps/Treehouse_Int",
    "source_note": "Purchased kit, re-lit in-house for EP01 storytelling."
  }
}
```

| Key | Meaning |
|---|---|
| *(top-level key)* | The set name referenced by `environment_set` in manifests |
| `master_level` | The single approved, lit level every shot streams in |
| `source_note` | Human provenance note |

**Rule: one master set, many shots.** The build streams the master into a thin per-shot level as an `AlwaysLoaded` sub-level. It never duplicates the master, never re-lights per shot. If two shots need different lighting, that is two sets — not two copies.

### 6.3 Asset naming rules the tool relies on

- Shot level: `<shot_short>_LVL` (e.g. `EP03_SH156_LVL`)
- Shot sequence: `<shot_short>_SEQ`
- Camera actor: `Camera:unreal_cam` (constant `CAMERA_NODE_NAME`)
- Generated actors are tagged `TTB_SHOT_GENERATED`; the generated camera is tagged `TTB_SHOT_CAMERA`. Only tagged actors are ever cleaned up, which is why hand-placed work in a shot level survives re-runs.

---

## 7. Operating procedure A — single shot (pilot / fix-up)

Use this for a new set, a suspicious cache, or before every batch. **Always pilot one shot first.**

### 7.1 Run one shot

```bat
python batch_runner.py ^
  --manifests-dir "D:/TTB/scenes/EP03/cache" ^
  --registry "D:/TTB/TOOLS/unreal_pipeline/set_registry.json" ^
  --project "D:/TTBPOST/TTBPOST.uproject" ^
  --engine-cmd "C:/Program Files/Epic Games/UE_5.5/Engine/Binaries/Win64/UnrealEditor-Cmd.exe" ^
  --log-dir "D:/TTB/TOOLS/unreal_pipeline/batch_logs" ^
  --shots EP03_SH156 ^
  --episode EP03 ^
  --timeout-minutes 20
```

`--shots` takes one or more short names and filters the manifests found under `--manifests-dir`. Without it, every manifest found is built.

### 7.2 Confirm success in the parent log

All five lines must appear:

```
build_shot.py V15 LOADED
Set level '.../Treehouse_Int' already streamed into EP03_SH156 -- skipping re-add.
[IMPORT] All N cache(s) imported and verified ready
MRQ finished: 3 of 3 frame(s) written in NN.Ns.
Review render OK: 3 PNG(s) written:
```

### 7.3 Confirm on disk

Three PNGs named `<SHOT>_0001`, `<SHOT>_<mid>`, `<SHOT>_<last>`, plus `<SHOT>_build_report.json`. Each PNG should be several MB at 1920×1080; a 30 KB file is a black or empty frame.

---

## 8. Operating procedure B — full episode batch

### 8.1 Pre-flight (do not skip)

1. **All manifests present** for the episode, each pointing at existing `.abc` and `.fbx` files.
2. **All `environment_set` values registered** in `set_registry.json`.
3. **Disk space**: ~3.5 MB per review frame × 3 × shot count. 200 shots ≈ 2.1 GB — negligible. Full-movie renders are a different budget.
4. **Output folder writable** from the operator account.
5. **One shot piloted** (§7) on this machine.

### 8.2 Launch

```bat
python batch_runner.py ^
  --manifests-dir "D:/TTB/scenes/EP05/cache" ^
  --registry "D:/TTB/TOOLS/unreal_pipeline/set_registry.json" ^
  --project "D:/TTBPOST/TTBPOST.uproject" ^
  --engine-cmd "C:/Program Files/Epic Games/UE_5.5/Engine/Binaries/Win64/UnrealEditor-Cmd.exe" ^
  --log-dir "D:/TTB/TOOLS/unreal_pipeline/batch_logs" ^
  --episode EP05 ^
  --timeout-minutes 60
```

### 8.3 Useful switches

| Flag | Effect | When to use |
|---|---|---|
| `--limit N` | Build at most N shots | Bounded test runs |
| `--shots A B C` | Build only these shots | Re-running failures |
| `--skip-existing` | Skip shots whose review PNGs already exist | Resuming an interrupted batch |
| `--stop-after-failures N` | Abort the batch after N failures | Long overnight runs where systemic breakage should stop the line |
| `--timeout-minutes N` | Per-shot hard timeout; the process is killed and the shot marked failed | Always set; default 45 |

### 8.4 Rules of operation

- **Sequential only.** Never run two batches against the same project concurrently — Unreal locks the project and the set packages.
- **Do not close the child CMD windows** during the render phase.
- **Do not touch the machine's GPU load** during a batch. MRQ frames are judged by eye; a starved GPU produces misleading artefacts.
- **Resume, don't restart.** After a partial failure, re-run with `--shots` listing only the failed shots.

---

## 9. Reading the outputs

### 9.1 `<SHOT>_build_report.json` (per shot)

| Field | Meaning |
|---|---|
| cache count | Geometry caches imported and verified |
| `material_issues` | Assets whose face sets had no matching lookdev material |
| status | `clean`, or `WITH MATERIAL ISSUES` |

### 9.2 `batch_summary_<timestamp>.json` (per batch)

Per shot: `shot`, `success`, `render_ok`, `returncode`, elapsed time. Plus totals and the aggregated material-issue list. This file — not the console scrollback — is the record of the run.

### 9.3 Interpreting `success` vs `render_ok`

`success` requires **both** a completed build **and** a verified render. Exit code 0 from Unreal is not trusted; the tool greps for real failure strings and requires the `Review render OK` marker. A shot with `success: false` may still have built correctly — check the phase marker to see where it stopped.

---

## 10. Verification gate — automated

Run after every batch, and before publishing results:

```bat
python "D:/TTB/TOOLS/unreal_pipeline/scripts/verify_batch_log.py" ^
  "D:/TTB/TOOLS/unreal_pipeline/batch_logs" ^
  --episode EP05
```

It checks for the version banner appearing exactly once per shot, build/render markers, known-fatal strings and the recursion condition in §14.3. Non-zero exit means the batch needs review even if the PNGs look fine.

---

## 11. Troubleshooting

| Symptom in log | Cause | Action |
|---|---|---|
| `SHOT BUILD FAILED: Could not stream set master` | `environment_set` not in registry, or master level missing/unsynced | Add the registry entry; sync the set |
| No `Review render OK`, no PNGs | MRQ submission failed | Search for `MRQ render submitted via`; if absent, the submission raised — read the preceding Python traceback |
| `Cannot nativize 'MoviePipeline...' as 'Class'` | Executor passed as a class instead of an instance | Tool bug — confirm V15 or later; submission must use `render_queue_with_executor_instance` |
| Frames render but look wrong-framed | Crop not applied | Look for `Crop applied via PlateCropSettings.aspect_ratio = 1.7778` and `(target 1.7778)` with no `MISMATCH` |
| More than 3 PNGs in the shot's set | A stale frame from an earlier run is locked open by a viewer | Close viewers/Explorer preview; re-run. Leftovers are renamed `*.png.stale` and named in a warning |
| Grey checkerboard surfaces | Unmatched lookdev materials | See §14.1 — fix at source in Maya; non-blocking by design |
| Run hangs with no progress | Modal dialog or GPU stall | Timeout kills it; check for `A modal window tried to take control` |
| `_2.log` exists but has no build phases | Normal — that is the child renderer's log | Ignore |
| Assertion failed / critical error | Engine-level crash | Shot is marked failed and the batch continues. Capture the log; do not retry blindly |

**Diagnostic order:** parent log `[PHASE]` markers → `MRQ render submitted via` → `MRQ finished` → `Review render OK` → PNGs on disk. Each step narrows the failure to one phase.

---

## 12. Known limitations & technical debt

### 12.1 Unmatched lookdev materials

Maya face sets without a matching Unreal material render as `WorldGridMaterial` (grey checkerboard). The tool reports them and **does not fail the shot** (`STRICT_MATERIAL_VALIDATION = False`) — deliberate, so one bad asset cannot block an episode build. Fix at source.

### 12.2 Render output inside `Content/` on a network share — **fix before full scale**

`RENDER_OUTPUT_ROOT` currently points at `D:/TTBPOST/Content/Cine`, i.e. inside Unreal's asset scan path, backed by an SMB share. MRQ writing frames into a scanned path over SMB can fail silently. The code already documents the intended fix:

```python
# Pointing RENDER_OUTPUT_ROOT at "D:/TTBPOST/Renders" keeps the same
# layout but moves frame writes off the asset registry path.
RENDER_OUTPUT_ROOT = "D:/TTBPOST/Content/Cine"
```

**Recommendation:** change to `D:/TTBPOST/Renders` before a full-episode run. This is the highest-value change on the list.

### 12.3 Launcher files land inside `Content/`

`batch_runner.py` writes `_launcher_*.py` into the log dir when that dir is under `Content/`. Set `--log-dir` outside `Content/` (as the production command does) to avoid accumulating non-asset files in the scanned tree.

### 12.4 Parent and child share one `-abslog`

Two processes append to one log. Benign today; separate them when parallelising.

### 12.5 Three review frames only

Enough for lighting QC. Not enough to judge motion. Motion review needs the full-range render (Runner C).

### 12.6 Single verified executor

Only `MoviePipelineNewProcessExecutor` is confirmed to render on this build. Fallbacks are untested paths.

---

## 13. Capacity planning

Measured on EP03 (one machine, Lumen lit, 1080p):

| Shot | Caches | Total | Render portion |
|---|---|---|---|
| EP03_SH155 | 18 | 7.8 min | 128 s |
| EP03_SH156 | 3 | 3.3 min | 57 s |
| EP03_SH157 | 7 | 6.0 min | 67 s |
| **Average** | — | **5.7 min** | — |

**Planning figure: ~19 hours for 200 shots** on one machine. Cost tracks **cache count**, not frame count — import and build dominate; the render is the cheap part.

Caveat: three samples is not a distribution. Re-measure on the first 10 shots of the next episode and update this table. Shots with 20+ caches or heavy geometry will exceed the average.

---

## 14. Safety invariants (why the tool is safe to re-run)

### 14.1 Tagged-only cleanup
Only actors tagged `TTB_SHOT_GENERATED` / `TTB_SHOT_CAMERA` are removed. Hand-placed work in a shot level survives.

### 14.2 Master set protection
Contamination cleanup runs on the **set** package only for generated actors, so a bad run cannot permanently dirty the shared lit set.

### 14.3 No recursive build
`MoviePipelineNewProcessExecutor` hands the child the parent's full command line, including `-ExecutePythonScript`. In verified runs the child launches the MRQ game-mode map and never re-executes the build. **Verify this every batch:** the version banner must appear exactly once per parent log. Twice means recursion — duplicated actors and doubled runtimes while every exit code still reads 0. `verify_batch_log.py` checks it.

### 14.4 Stale-frame sweep
Before rendering, frames from the shot's previous run are removed so the TD never reviews an outdated image as current. If a file is locked by a viewer, it is renamed `*.png.stale` and named explicitly in a warning.

---

## 15. Change control

- **Version banner:** `build_shot.py` prints `build_shot.py V15 LOADED` on start. Bump `BUILD_SHOT_VERSION` with every behavioural change.
- **Log retention:** keep parent logs and `batch_summary_*.json` for the life of the episode. They are the audit trail.
- **Change procedure:** pilot one shot → run a 3-shot batch → verify with §10 → only then run the episode.
- **Do not edit the tool mid-batch.** A batch reads the script once per shot; edits land on the next shot and produce a mixed-version run.

---

## 16. Roadmap

| Item | Status |
|---|---|
| Runner A — build + 3 review frames | **Done, verified** |
| Move render output off `Content/` (local path) | **Recommended before full scale** |
| Per-shot output subfolder (removes stale-frame ambiguity by construction) | Proposed |
| Runner B — review render as an independent pass | Proposed |
| Runner C — full-range movie render | Not started |
| Maya cache export automation (produces this tool's manifests) | Next deliverable |

**The Maya → manifest contract is the boundary.** Once cache export writes `shot_manifest.json` automatically, an episode build becomes: export caches → run batch → verify → review frames.

---

## Appendix A — Command reference

### `batch_runner.py`

| Argument | Required | Default | Meaning |
|---|---|---|---|
| `--manifests-dir` | yes | — | Root searched recursively for `shot_manifest.json` |
| `--registry` | yes | — | Path to `set_registry.json` |
| `--project` | yes | — | Path to `.uproject` |
| `--engine-cmd` | yes | — | Path to `UnrealEditor-Cmd.exe` |
| `--build-shot-script` | no | next to runner | Override path to `build_shot.py` |
| `--log-dir` | no | `./batch_logs` | Where logs, launchers and summaries are written |
| `--limit` | no | `0` (all) | Max shots to build |
| `--shots` | no | all | Space-separated short names to build |
| `--timeout-minutes` | no | `45` | Per-shot hard timeout |
| `--render-root` | no | `D:/TTBPOST/Content/Cine` | Render root override |
| `--episode` | no | `EP03` | Episode code used in paths/reports |
| `--skip-existing` | no | off | Skip shots with existing review PNGs |
| `--stop-after-failures` | no | `0` (never) | Abort after N failures |

### `build_shot.py`

| Argument | Required | Meaning |
|---|---|---|
| `--manifest` | yes | Path to one `shot_manifest.json` |
| `--registry` | yes | Path to `set_registry.json` |

## Appendix B — Key constants (`build_shot.py`)

| Constant | Value | Meaning |
|---|---|---|
| `BUILD_SHOT_VERSION` | `V15` | Version banner |
| `CAMERA_NODE_NAME` | `Camera:unreal_cam` | Expected camera actor name |
| `REVIEW_WIDTH` / `REVIEW_HEIGHT` | `1920` / `1080` | Review resolution |
| `REVIEW_ASPECT_RATIO` | `16/9` = `1.7778` | Crop aspect |
| `REVIEW_FRAME_COUNT` | `3` | QC frames per shot |
| `REVIEW_FRAME_MODE` | `first_mid_last` | Frame selection |
| `MRQ_REVIEW_TIMEOUT_SECONDS` | `1800` | Render wait budget |
| `STRICT_MATERIAL_VALIDATION` | `False` | Missing lookdev must not abort a shot |
| `CLEAN_MASTER_SET_CONTAMINATION` | `True` | Protect shared set packages |
| `RENDER_OUTPUT_ROOT` | `D:/TTBPOST/Content/Cine` | See §12.2 |

## Appendix C — Glossary

| Term | Meaning |
|---|---|
| **Alembic (`.abc`)** | Cached geometry/animation exported from Maya; imported as a `GeometryCache` |
| **GeometryCacheActor** | Unreal actor that plays a geometry cache |
| **Master set** | The single approved, lit level shared by all shots using that set |
| **Thin shot level** | Per-shot level containing only that shot's actors, streaming the master set |
| **MRQ** | Movie Render Queue — Unreal's offline renderer |
| **Sequencer** | Unreal's animation timeline; holds the camera transform track |
| **Review frames** | 3 QC stills per shot for lighting judgement |
| **TD** | Technical Director |
