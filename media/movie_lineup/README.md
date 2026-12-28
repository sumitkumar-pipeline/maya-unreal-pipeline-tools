# ka_lineup — KAI Movie Studio, lineup engine (module 1)

The primitive the whole editor sits on: **given folders, what is the story order,
and what file backs each shot.** Build it once, test it against real production
folders, and the future PySide6 UI just renders its output.

Stdlib only. Nothing to install. FFmpeg/FFprobe from PATH.

---

## What it reads (measured on EP03, not assumed)

| Source | Real names in the folders | Parsed as |
|---|---|---|
| Animation playblasts | `TTB_ANIM_EP03_S001_02.mov`, `TTb_ANIM_EP03_S012A_03.mov` | shot, letter sub-shot, version |
| Unreal colour renders | `ttb_ep03_sh001_lgt_v01.mov`, `ttb_ep03_sh031A_lgt_v01.mov` | shot, sub-shot, pass (`lgt`), version |

Verified counts, EP03:
- playblasts: **167 clips parsed**, 8 `(1)` duplicates ignored, all shots 1–159 present
- renders: **164 clips parsed**, 8 `- Copy` duplicates ignored, shots 1–159 minus 12 / 89 / 106

## Use

```bat
REM what is there
python lineup.py list --preset playblast
python lineup.py list --preset render

REM animator review lineup (playblasts, VO not required)
python lineup.py build --preset playblast --out-name EP03_anim_lineup_v1

REM colour lineup (Unreal renders)
python lineup.py build --preset render --out-name EP03_color_lineup_v1

REM any other folder, without touching the config
python lineup.py list --path "X:/TTB/EP04/For_Post/MOV/HD" --pattern render

REM override a version pick explicitly (never let a guess decide)
python lineup.py build --preset playblast --versions s012=03,s153=02

REM quick test of the first 8 shots
python lineup.py build --preset render --limit 8 --out-name smoke_test
```

## Paths are editable in one place

`lineup_config.json`:

```json
"presets": {
  "playblast": { "root": ".../Animation/Approved", "name_pattern": "anim" },
  "render":    { "root": "X:/TTB/EP03/For_Post/MOV/HD", "name_pattern": "render" }
},
"out_dir": "D:/TTB/scenes/EP03/Lineups",
"conform": { "width": 1920, "height": 1080, "fps": 24 },
"expected_shots": { "first": 1, "last": 159 }
```

The render root is expected to change per episode — either edit `root`, or pass
`--path` for a one-off. Nothing else needs touching.

## Behaviour that protects the edit

- **Duplicates never win.** `- Copy.mov`, `... (1).mov`, `\bcopy\b` are ignored and listed.
- **Newest is a guess, and it is labelled.** With two versions of a shot the tool
  picks the highest and stamps `ASSUMED-newest` in the manifest. `--versions`
  stamps `EXPLICIT`. No approval data is invented.
- **Missing shots are a property of the scan**, not of a truncated test build.
- **Sources are never modified.** Output and conform intermediates go to `out_dir`.
- **Two encode paths**: identical sources are stream-copy concatenated (seconds);
  mixed sources (EP03 playblasts are 960×540 *and* 1920×1080) are conformed to
  1920×1080@24 first, because a stream-copy concat over mismatched clips is a
  broken file.

## Outputs per build

```
Lineups/<name>.mov     the lineup movie
Lineups/<name>.json    full manifest: shot, version, pick-tag, probe data, missing list
Lineups/<name>.csv     same, spreadsheet-friendly
Lineups/_conform/<name>/   conformed intermediates (delete freely)
```

The JSON manifest is deliberately shaped like the future SQLite row set: it is
what the editor will import as a project timeline.

## Known gaps (honest)

- Version/approval comes from naming only. There is no manifest/approval file
  reader yet — that is the next milestone item ("approval data supersedes").
- Audio (VO/music) is not muxed yet. `build` writes silent video.
- No UI yet: this is the engine. The PySide6 shell is a separate module.
- Sub-shot letters sort after their number (`s012a` after `s012`), which matches
  the real folders but is worth confirming with editorial.
