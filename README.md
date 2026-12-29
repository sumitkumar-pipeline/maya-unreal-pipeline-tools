# Maya ⇄ Unreal Animation Pipeline Tools

Production toolset for an episodic CG series: **Maya (animation) → Alembic/FBX → Unreal Engine (set, lighting, final render)**. Built and maintained by me, **Sumit Kumar** — pipeline TD / technical artist, 15+ years in animation and VFX.

Ten tools — about 10,500 lines of Python plus a 950-line C++ Unreal Editor plugin. In daily production use at **Kechua Animation** on *Tik Tik Boom Adventures* (13 × 11-minute episodes). Alembic cache export runs unattended overnight across ~200-shot batches.

This repository is the public proof-of-work for that toolset. Everything here is code I designed, wrote and shipped.

---

## The loop these tools automate

```
 Maya (animator, approved shots)
   │
   │  ue_asset_preparation_maya.py        fix materials so they survive cache import
   │  batch_export_selection_sets_with_camera.py
   ▼
 Alembic .abc per selection set  +  unreal_cam FBX
   │                                   │
   │                                   └── verification .mov (FFmpeg)
   │                                         cross-checked against the animator's
   │                                         approved playblast, frame for frame
   │
   │  unreal_mesh_validator.py             block n-gons / missing UVs / non-manifold
   ▼
 Unreal Engine   build_shot.py  →  thin streaming shot level  +  GeometryCache actors
                 create_master_material.py  →  master material + instances
                 LightLinkingTool (C++ plugin)  →  per-object light linking
                 movie_render.py  →  Movie Render Queue output (MOV / EXR / PNG)
   │
   ▼
 media/movie_lineup/lineup.py            weld approved shots into one playable lineup
```

---

## What's in here

| Tool | Host | Lang | What it does |
|---|---|---|---|
| [`batch_cache_export`](maya/batch_cache_export/) | Maya 2022 (mayapy, headless) | Python | Batch-exports every `*_Cache` selection set as Alembic + the shot camera as a UE-ready FBX. Optional **FFmpeg verification movie** per shot. |
| [`asset_preparation`](maya/asset_preparation/) | Maya 2022 | Python | Converts object-level material assignment to explicit per-face assignment so material slots survive cache import into Unreal. PASS/FAIL validated. |
| [`mesh_validator`](maya/mesh_validator/) | Maya 2022 | Python | Finds the exact topology that makes Unreal reject a mesh: n-gons, missing UV sets, non-manifold geometry. |
| [`pipeline_manager`](maya/pipeline_manager/) | Windows (PySide6) | Python | Artist-facing UI over the headless exporter — shot picker, dry-run, log viewer. |
| [`shot_build`](unreal/shot_build/) | Unreal 5.x (Editor Python) | Python | Builds a shot from the export manifest: imports Alembic caches as Geometry Caches, auto-matches approved lookdev materials by naming convention, creates a thin streaming shot level. |
| [`shot_build_ui`](unreal/shot_build_ui/) | Windows (PySide6) | Python | Batch launcher for `build_shot.py` across shots. |
| [`master_material`](unreal/master_material/) | Unreal 5.x | Python | Builds a parameterised master material + material instance from a small UI. |
| [`movie_render`](unreal/movie_render/) | Unreal 5.x + Windows | Python | Movie Render Queue runner: MOV (ProRes) / EXR / PNG, single shot or batch, with machine diagnostics and pre-flight checks. |
| [`light_linking`](unreal_plugin/light_linking/) | Unreal 5.5 editor plugin | **C++ / Slate** | Per-object light linking with a real editor panel — full plugin: `.uplugin`, `Build.cs`, Slate widget. |
| [`movie_lineup`](media/movie_lineup/) | Standalone | Python (stdlib) | Scans a production folder, resolves shot order and versions, reports what's missing, and welds the shots into one lineup movie via FFmpeg with a JSON/CSV manifest. |

---

## What it looks like

Real production runs on episode 4 of the series — not mock-ups, not sample data.

**1 — Maya cache export.** 68 approved shot files picked up, every path validated, verification MOV on. `Dry Run` exists because a bad batch run costs an overnight cycle, not a minute.

![Kechua Pipeline Manager — Maya cache export module](docs/images/01_maya_cache_export_ui.png)

**2 — Unreal shot build.** 216 manifests detected. The `First test: limit to 3 shots` guard and the per-shot timeout are there because Unreal editor Python can hang on a bad cache, and one hung shot must not take a 200-shot batch with it.

![Kechua Pipeline Manager — Unreal shot build module](docs/images/02_unreal_shot_build_ui.png)

**3 — Movie render.** The same 216 manifests, of which **197 are built and renderable** — the tool tells you what is missing rather than failing on it mid-batch. Format and quality preset are per-episode, so a review pass and a final pass are the same tool.

![Kechua Pipeline Manager — Movie Render module](docs/images/03_movie_render_ui.png)

**4 — Light-linking panel (C++ plugin).** 20 renderable shot actors and 1 level light in the open level; per-actor channel assignment, saved as a named shot profile so a lighting setup can be restored and re-applied without re-clicking twenty actors.

![Unreal Engine — Shot Light Linking Tool panel](docs/images/04_light_linking_panel.png)

---

## The FFmpeg verification movie

The most useful check in the whole pipeline, and the reason the export stage is trusted.

Maya can export a beautiful Alembic and still be wrong — cache offsets, a missing set, a camera that does not match the approved animation. The batch exporter closes that gap on its own:

1. Reads the frame files produced by the Maya hardware render of the shot.
2. **Verifies the frame count** against the expected count for the shot.
3. Derives the FFmpeg input pattern from the actual filenames (`shot_v01.####.png` → `%04d`), so no assumption is made about padding.
4. Encodes H.264 `yuv420p`, CRF 20, at the shot frame rate:

```python
ffmpeg_cmd = [
    ffmpeg, "-y",
    "-framerate", str(fps),
    "-start_number", str(int(start_f)),
    "-i", frame_pattern,
    "-vf", f"scale={width}:{height}",
    "-c:v", "libx264", "-pix_fmt", "yuv420p",
    "-preset", "veryfast", "-crf", "20",
    "-r", str(fps),
    movie_path,
]
```

5. **Fails loudly** — not silently — if FFmpeg is missing, if frames are missing, or if the encode returns non-zero.

FFmpeg is located through a resolution chain rather than a hard-coded path: explicit override → `FFMPEG_PATH` → `PATH` → known install locations. The tool refuses to run on a machine where it cannot find it, instead of producing a half-broken deliverable.

The resulting `<shot>_verify.mov` is reviewed side by side with the animator's approved playblast. If the cache is wrong, it is caught in the export stage — not three days later in a lighting review.

---

## Selected engineering notes

**Material survival across the Maya → Unreal boundary** (`asset_preparation`)
An object-level material assignment does not survive an Alembic round trip: the shading-group information is lost on import. The tool rewrites the assignment to explicit per-face assignment, gives default-shader meshes a fresh Lambert so nothing imports untextured, and then re-checks the result and reports PASS/FAIL per mesh — rather than leaving the artist to discover it in Unreal.

**Clean-build ordering** (`build_shot.py`)
The shot build is ordered deliberately: load/create the thin shot level *first*, make it current, remove stale `GeometryCacheActor`s from *that* level and save, and only then import this run's caches. This guarantees a material or import failure cannot leave the previous shot's actors visible in the shot level.

**Separation of build and render** (`movie_render.py`)
Building a shot is the expensive, fragile part (streaming the set, importing caches, spawning actors). Rendering does not need any of it. `movie_render.py` assumes the shot is already built and approved, loads the level and sequence, and renders — so a render can never fail because of a missing cache or an unmatched material, and per-shot time is render time only.

**Config-driven, headless-first** (`batch_cache_export`)
Every path, pattern and flag is a CLI argument; the tool runs from `mayapy -batch` with no interactive session, writes a timestamped log per run, and prints a per-shot summary. A PySide6 UI exists on top of that primitive — not instead of it.

**Validation, not hope** (`mesh_validator`)
Targets the specific Unreal import error `"Unable to import mesh due to a face consisting of N vertices"` and finds the cause in Maya: n-gons (5+ verts), meshes with no UV set, non-manifold geometry.

---

## Repository layout

```
maya/
  asset_preparation/     material-slot survival + PASS/FAIL validation
  batch_cache_export/    Alembic/FBX batch export, verification movies
  mesh_validator/        topology checks for Unreal-safe geometry
  pipeline_manager/      PySide6 UI over the exporter
unreal/
  shot_build/            manifest → Geometry Caches → thin streaming level
  shot_build_ui/         batch launcher for the shot builder
  master_material/       parameterised master material + instance
  movie_render/          Movie Render Queue runner + machine diagnostics
unreal_plugin/
  light_linking/         UE 5.5 C++ editor plugin (Slate panel)
media/
  movie_lineup/          shot ordering + FFmpeg lineup assembly
```

## Requirements

- **Maya 2022** with `mayapy.exe` for the Maya tools.
- **Unreal Engine 5.5 / 5.6** with the Editor Python plugin for the Unreal tools.
- **FFmpeg** on `PATH` (or `FFMPEG_PATH`) for verification movies and lineup assembly.
- **Python 3.9+** and **PySide6** for the standalone UIs.

## Running them

These are production tools lifted from a live pipeline. Paths in the config blocks and `.bat` launchers default to that pipeline's layout (`D:\TTB\...`) and the shot-naming conventions of one show; they are configurable and documented per folder. They are not a plug-and-play installer, and no sample assets are bundled — each tool expects a real Maya scene or Unreal project.

---

## About

**Sumit Kumar** — pipeline TD / technical artist. 15 years in animation and VFX (Technicolor, lighting artist to team lead), now creative lead for Unreal Engine and pipeline at Kechua Animation.

- ArtStation: https://www.artstation.com/sumitkumar139
- LinkedIn: https://www.linkedin.com/in/sumitkumar-8811/

Coding in this repository was done with AI-assisted tooling — architecture, specifications, review and debugging are mine. Disclosed because it is true, not as a caveat: the judgement about what to build and whether it is correct is the part that took 15 years.

## License

MIT — see [LICENSE](LICENSE).
