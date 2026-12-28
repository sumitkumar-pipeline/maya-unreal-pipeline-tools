# Unreal Shot Build — Artist Quickstart Card

**One page. Pin it next to the workstation.** Full detail: `UNREAL_SHOT_BUILD_SOP.md`

---

## Before you start (2 minutes)

- [ ] Shot manifests exist: `D:/TTB/scenes/<EPISODE>/cache/<shot>/shot_manifest.json`
- [ ] Every `environment_set` in those manifests is listed in `set_registry.json`
- [ ] Nobody else is running a batch on this project
- [ ] The machine's GPU is free (no other renders)

---

## Step 1 — Pilot ONE shot first

```bat
python batch_runner.py ^
  --manifests-dir "D:/TTB/scenes/EP05/cache" ^
  --registry "D:/TTB/TOOLS/unreal_pipeline/set_registry.json" ^
  --project "D:/TTBPOST/TTBPOST.uproject" ^
  --engine-cmd "C:/Program Files/Epic Games/UE_5.5/Engine/Binaries/Win64/UnrealEditor-Cmd.exe" ^
  --log-dir "D:/TTB/TOOLS/unreal_pipeline/batch_logs" ^
  --shots EP05_SH010 ^
  --episode EP05 ^
  --timeout-minutes 20
```

Wait for `-> OK`. If it says `FAILED`, stop and read §11 of the SOP. Do not start the batch.

---

## Step 2 — Check the pilot produced frames

Open: `D:/TTBPOST/Content/Cine/EP05/Renders/Single_Image/`

You should see **exactly 3 PNGs** for that shot — first, middle, last frame of its range — plus `<SHOT>_build_report.json`.

A frame under ~1 MB is probably black or empty. Report it.

---

## Step 3 — Run the episode batch

Same command, remove `--shots`, add a timeout:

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

**Budget ~6 minutes per shot.** 200 shots ≈ 19 hours. Start it before you leave, not before lunch.

---

## Step 4 — Leave it alone

- **Separate CMD windows will open during rendering. That is normal.** Do not close them.
- Do not open the PNG folder while a shot is rendering — a file you open can block cleanup (the tool will rename it `*.png.stale` and warn you).
- Do not start a second batch. One at a time.

---

## Step 5 — Verify when it finishes

```bat
python "D:/TTB/TOOLS/unreal_pipeline/scripts/verify_batch_log.py" ^
  "D:/TTB/TOOLS/unreal_pipeline/batch_logs" ^
  --episode EP05
```

Green/zero exit = clean. Anything else, open the named log.

---

## Step 6 — Report to the TD

Send:

1. `batch_summary_<timestamp>.json` from `batch_logs/`
2. The **middle frame** of each shot from `Single_Image/`
3. Any shot whose build report lists `material_issues`

---

## If it breaks

| You see | It means | You do |
|---|---|---|
| `SHOT BUILD FAILED: Could not stream set master` | Set not registered or not synced | Tell pipeline — do not fix alone |
| `-> FAILED` but frames exist | Render worked, something else didn't | Send the parent log |
| Grey checkerboard surfaces | Missing lookdev material in Maya | Note it in the report; it's not a build failure |
| More than 3 PNGs for a shot | An old frame is locked by a viewer | Close viewers, re-run that shot |
| Nothing happens for 20+ min | Modal dialog or GPU stall | Timeout will kill it; report the log |

**Re-run only the failures:** add `--shots SH010 SH014` and leave the rest out.
