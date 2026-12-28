"""
movie_batch_runner.py -- renders an episode's ALREADY-BUILT shots to movie files.

Runs OUTSIDE Unreal, as plain python.exe. Launches UnrealEditor-Cmd.exe once per
shot to execute movie_render.py. One editor process per shot is deliberate: a
crash or hang in one shot cannot take down the rest of the night's batch.

This tool does NOT build shots and does NOT create sequences. It only renders
shots that already have a _LVL.umap and a _SEQ.uasset in the project. Anything
unbuilt is reported as SKIPPED, not failed -- so a batch over a full manifest
folder does not trip over shots that were never built.

USAGE -- always test with 3 shots first:
    python movie_batch_runner.py ^
        --manifests-dir "D:/TTB/scenes/EP04/Animation/cache" ^
        --content-root "D:/TTBPOST/Content" ^
        --project "D:/TTBPOST/TTBPOST.uproject" ^
        --engine-cmd "C:/Program Files/Epic Games/UE_5.5/Engine/Binaries/Win64/UnrealEditor-Cmd.exe" ^
        --preset LOW --format mov --limit 3

Then drop --limit for the whole episode. Add --skip-existing to resume a batch
that died partway through.

EXIT CODE
    0  every attempted shot rendered
    1  at least one shot failed
    2  nothing was attempted (no built shots found)
"""

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime

FORMAT_FOLDER = {"mov": "MOV", "exr": "EXR", "png": "PNG"}


def find_manifests(manifests_dir):
    """
    Recursive on purpose. The Maya exporter writes one folder per shot, each
    containing a file literally named shot_manifest.json:
        <cache_root>/TTb_ANIM_EP04_S001_01/shot_manifest.json
    A flat glob of "*.json" against <cache_root> finds ZERO of them.
    """
    return sorted(glob.glob(os.path.join(manifests_dir, "**", "shot_manifest.json"),
                            recursive=True))


def read_manifest(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return {}


def shot_short_of(manifest, path):
    return manifest.get("shot_short") or os.path.basename(os.path.dirname(path))


def built_assets(content_root, episode, shot_short):
    """
    Pre-check on the FILESYSTEM, before launching Unreal.

    A manifest existing does not mean the shot was built. In EP04 there are 189
    manifests but only 76 levels -- most are animation-only entries. Checking
    here means an unbuilt shot costs zero Unreal launches instead of a wasted
    multi-minute editor boot.
    """
    folder = os.path.join(content_root, "Cine", episode, shot_short)
    lvl = os.path.join(folder, "{}_LVL.umap".format(shot_short))
    seq = os.path.join(folder, "{}_SEQ.uasset".format(shot_short))
    return os.path.isfile(lvl), os.path.isfile(seq), folder


def existing_output(output_root, episode, fmt, shot_short):
    """Return a path if this shot already has usable output, else None."""
    folder = os.path.join(output_root, episode, FORMAT_FOLDER.get(fmt, fmt.upper()), shot_short)
    if not os.path.isdir(folder):
        return None
    if fmt == "mov":
        files = glob.glob(os.path.join(folder, "*.mov"))
        files = [p for p in files if os.path.getsize(p) > 1024]
        return files[0] if files else None
    files = glob.glob(os.path.join(folder, "*.exr")) + glob.glob(os.path.join(folder, "*.png"))
    files = [p for p in files if os.path.getsize(p) > 0]
    return files[0] if files else None


def render_shot(engine_cmd, project, render_script, presets_path, manifest_path,
                preset, fmt, output_root, episode, log_dir, timeout_minutes):
    """Launch one Unreal process for one shot. Returns a result dict."""
    manifest = read_manifest(manifest_path)
    shot_short = shot_short_of(manifest, manifest_path)

    log_dir = os.path.abspath(log_dir)
    os.makedirs(log_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    log_path = os.path.join(log_dir, "{}_{}.log".format(shot_short, stamp))
    launcher_path = os.path.join(log_dir, "_launcher_{}_{}.py".format(shot_short, stamp))

    # Unreal's -ExecutePythonScript takes ONE script path. The launcher carries
    # the arguments to movie_render.py through sys.argv -- same proven pattern
    # as the shot build runner.
    launcher_code = (
        "import runpy\n"
        "import sys\n"
        "sys.argv = [{script!r}, '--manifest', {manifest!r}, '--presets', {presets!r}, "
        "'--preset', {preset!r}, '--format', {fmt!r}, '--output-root', {root!r}, "
        "'--episode', {episode!r}]\n"
        "runpy.run_path({script!r}, run_name='__main__')\n"
    ).format(
        script=os.path.abspath(render_script),
        manifest=os.path.abspath(manifest_path),
        presets=os.path.abspath(presets_path),
        preset=preset,
        fmt=fmt,
        root=output_root,
        episode=episode,
    )
    with open(launcher_path, "w", encoding="utf-8") as f:
        f.write(launcher_code)

    cmd = [
        engine_cmd,
        project,
        "-ExecutePythonScript={}".format(launcher_path),
        "-unattended",
        "-nopause",
        "-nosplash",
        "-windowed",          # MRQ needs a real RHI
        "-abslog={}".format(log_path),
        "-stdout",
        "-FullStdOutLogOutput",
    ]

    started = time.time()
    timed_out = False
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                timeout=timeout_minutes * 60)
        returncode = result.returncode
        stderr = result.stderr or ""
    except subprocess.TimeoutExpired as e:
        returncode = -1
        timed_out = True
        stderr = "TIMEOUT after {} minutes".format(timeout_minutes)
        try:
            log_path_fallback = e.stdout.decode("utf-8", "ignore") if e.stdout else ""
        except Exception:
            log_path_fallback = ""
    elapsed = time.time() - started

    # ---- Read the engine log for REAL success signals -------------------
    # Exit code alone is not reliable: UnrealEditor-Cmd exits 0 even when the
    # Python script inside it raised. The deliverable is the output file.
    script_errored = False
    render_ok = False
    error_summary = ""
    try:
        if os.path.isfile(log_path):
            text = open(log_path, "r", encoding="utf-8", errors="ignore").read()
        else:
            text = ""
        for marker in ("MOVIE RENDER FAILED", "Traceback (most recent call last)"):
            for line in text.splitlines():
                if marker in line:
                    error_summary = line.strip()[-300:]
                    script_errored = True
                    break
            if error_summary:
                break
        if "=== Critical error: ===" in text or "Assertion failed:" in text:
            script_errored = True
            if not error_summary:
                for line in text.splitlines():
                    if "Assertion failed:" in line or "Critical error" in line:
                        error_summary = line.strip()[-300:]
                        break
        if "Movie render complete" in text or "MRQ finished:" in text:
            render_ok = True
    except Exception as e:
        error_summary = error_summary or "could not read shot log: {}".format(e)

    # A render that produced no file is a failed shot, whatever the exit code.
    output = existing_output(output_root, episode, fmt, shot_short)
    if output:
        render_ok = True

    success = (returncode == 0) and not script_errored and render_ok and not timed_out

    if success:
        status = "OK"
    elif timed_out:
        status = "TIMEOUT"
    elif script_errored:
        status = "FAILED (script error, exit {})".format(returncode)
    elif not render_ok:
        status = "FAILED (rendered nothing)"
    else:
        status = "FAILED (exit {})".format(returncode)

    try:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("\n\n=== movie_batch_runner summary ===\n")
            f.write("shot: {}\n".format(shot_short))
            f.write("preset: {}  format: {}\n".format(preset, fmt))
            f.write("returncode: {}\n".format(returncode))
            f.write("script_errored: {}  render_ok: {}  success: {}\n".format(
                script_errored, render_ok, success))
            if stderr:
                f.write("\n--- stderr ---\n{}\n".format(stderr[-4000:]))
    except Exception:
        pass

    if success:
        try:
            os.remove(launcher_path)
        except Exception:
            pass

    return {
        "shot": shot_short,
        "manifest": manifest_path,
        "preset": preset,
        "format": fmt,
        "returncode": returncode,
        "timed_out": timed_out,
        "script_errored": script_errored,
        "render_ok": render_ok,
        "success": success,
        "status": status,
        "elapsed_min": round(elapsed / 60.0, 2),
        "output": output or "",
        "log": log_path,
        "error": error_summary,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--manifests-dir", required=True)
    p.add_argument("--content-root", default="D:/TTBPOST/Content")
    p.add_argument("--project", required=True)
    p.add_argument("--engine-cmd", required=True)
    p.add_argument("--render-script",
                   default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "movie_render.py"))
    p.add_argument("--presets",
                   default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "render_presets.json"))
    p.add_argument("--preset", default="LOW", choices=["LOW", "MID", "HIGH"])
    p.add_argument("--format", default="mov", choices=["mov", "exr", "png"])
    p.add_argument("--output-root", default="D:/TTB/Renders")
    p.add_argument("--episode", default="EP04")
    p.add_argument("--log-dir", default="D:/TTB/TOOLS/unreal_pipeline/batch_logs")
    p.add_argument("--timeout-minutes", type=int, default=60)
    p.add_argument("--limit", type=int, default=0, help="Render only the first N built shots")
    p.add_argument("--shots", nargs="+", default=None, help="Explicit shot_short names")
    p.add_argument("--skip-existing", action="store_true",
                   help="Skip shots whose output already exists (resume)")
    p.add_argument("--stop-after-failures", type=int, default=3)
    args = p.parse_args()

    manifests = find_manifests(args.manifests_dir)
    if not manifests:
        print("No shot_manifest.json found under {}".format(args.manifests_dir))
        return 2

    # ---- Filter to shots that are actually BUILT -----------------------
    wanted = set(s.upper() for s in (args.shots or []))
    planned = []
    skipped_unbuilt = []
    skipped_existing = []

    for m in manifests:
        manifest = read_manifest(m)
        shot = shot_short_of(manifest, m)
        if wanted and shot.upper() not in wanted:
            continue
        episode = args.episode or manifest.get("episode") or shot.split("_")[0]
        has_lvl, has_seq, _folder = built_assets(args.content_root, episode, shot)
        if not (has_lvl and has_seq):
            skipped_unbuilt.append((shot, "no _LVL" if not has_lvl else "no _SEQ"))
            continue
        if args.skip_existing and existing_output(args.output_root, episode, args.format, shot):
            skipped_existing.append(shot)
            continue
        planned.append((m, shot, episode))

    if args.limit and args.limit > 0:
        planned = planned[:args.limit]

    print("=" * 70)
    print("MOVIE BATCH RENDER  |  preset={}  format={}".format(args.preset, args.format))
    print("=" * 70)
    print("Manifests found      : {}".format(len(manifests)))
    print("Built and planned    : {}".format(len(planned)))
    print("Skipped (not built)  : {}".format(len(skipped_unbuilt)))
    print("Skipped (has output) : {}".format(len(skipped_existing)))
    print("Output root          : {}".format(args.output_root))
    print()

    if skipped_unbuilt:
        print("Not built (build them with batch_runner.py first):")
        for shot, why in skipped_unbuilt[:12]:
            print("   {}  ({})".format(shot, why))
        if len(skipped_unbuilt) > 12:
            print("   ... and {} more".format(len(skipped_unbuilt) - 12))
        print()

    if not planned:
        print("Nothing to render.")
        return 2

    print("Planned:")
    for _m, shot, ep in planned:
        print("   {}  ({})".format(shot, ep))
    print()

    results = []
    failures = 0
    batch_start = time.time()

    for idx, (manifest_path, shot, episode) in enumerate(planned, 1):
        print("[{}/{}] {} ...".format(idx, len(planned), shot), flush=True)
        r = render_shot(
            args.engine_cmd, args.project, args.render_script, args.presets,
            manifest_path, args.preset, args.format, args.output_root,
            episode, args.log_dir, args.timeout_minutes,
        )
        results.append(r)
        print("    -> {}  [{:.1f} min]".format(r["status"], r["elapsed_min"]), flush=True)
        if r["output"]:
            print("       {}".format(r["output"]), flush=True)
        if r["error"]:
            print("       {}".format(r["error"]), flush=True)

        if not r["success"]:
            failures += 1
            if args.stop_after_failures and failures >= args.stop_after_failures:
                print("\nStopping: {} failure(s) reached the limit.".format(failures))
                break

    total_min = (time.time() - batch_start) / 60.0
    ok = sum(1 for r in results if r["success"])

    print("\n" + "=" * 70)
    print("Total: {}   OK: {}   Failed: {}   Elapsed: {:.1f} min".format(
        len(results), ok, len(results) - ok, total_min))
    print("=" * 70)

    summary = {
        "tool": "movie_batch_runner",
        "generated": datetime.now().isoformat(timespec="seconds"),
        "preset": args.preset,
        "format": args.format,
        "output_root": args.output_root,
        "episode": args.episode,
        "manifests_found": len(manifests),
        "planned": len(planned),
        "attempted": len(results),
        "ok": ok,
        "failed": len(results) - ok,
        "skipped_unbuilt": [s for s, _w in skipped_unbuilt],
        "skipped_existing": skipped_existing,
        "elapsed_min": round(total_min, 2),
        "shots": results,
    }
    os.makedirs(args.log_dir, exist_ok=True)
    summary_path = os.path.join(
        args.log_dir,
        "movie_batch_summary_{}.json".format(datetime.now().strftime("%Y%m%d_%H%M%S")))
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    print("Summary: {}".format(summary_path))

    return 0 if (results and failures == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
