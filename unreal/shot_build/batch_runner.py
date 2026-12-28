"""
batch_runner.py
Runs OUTSIDE Unreal, as a plain Python script (python.exe, not Unreal's).

Launches UnrealEditor-Cmd.exe headlessly ONCE PER SHOT to run build_shot.py
against that shot's manifest. One editor process per shot is deliberate: a
crash, hang or leak in one shot cannot take down the rest of the night's
batch, which matters at 200+ shots.

Start with 3 shots before scaling:
    python batch_runner.py ^
        --manifests-dir "D:/TTB/scenes/EP04/Animation/cache" ^
        --registry "D:/TTB/TOOLS/unreal_pipeline/set_registry.json" ^
        --project "D:/TTBPOST/TTBPOST.uproject" ^
        --engine-cmd "C:/Program Files/Epic Games/UE_5.5/Engine/Binaries/Win64/UnrealEditor-Cmd.exe" ^
        --limit 3

Then drop --limit for the full episode.
"""

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta


def find_manifests(manifests_dir):
    """
    Recursive on purpose. The Maya exporter writes one folder per shot, each
    containing a file literally named shot_manifest.json:
        <cache_root>/TTb_ANIM_EP04_S155_02/shot_manifest.json
    A flat glob of "*.json" against <cache_root> finds ZERO of them.
    """
    pattern = os.path.join(manifests_dir, "**", "shot_manifest.json")
    return sorted(glob.glob(pattern, recursive=True))


def read_shot_short(manifest_path):
    try:
        with open(manifest_path, "r") as f:
            data = json.load(f)
        return data.get("shot_short") or os.path.basename(os.path.dirname(manifest_path))
    except Exception:
        return os.path.basename(os.path.dirname(manifest_path))


def run_shot(engine_cmd, project, build_shot_script, manifest_path, registry_path,
             log_dir, timeout_minutes):
    shot_short = read_shot_short(manifest_path)
    log_dir = os.path.abspath(log_dir)
    os.makedirs(log_dir, exist_ok=True)

    # Unique log + launcher for every shot/run; never overwrite old logs.
    run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")  # unique per run
    log_path = os.path.join(log_dir, "{}_{}.log".format(shot_short, run_stamp))
    launcher_path = os.path.join(log_dir, "_launcher_{}_{}.py".format(shot_short, run_stamp))

    # Unreal's PythonScriptCommandlet expects -Script=<python file>.
    # Keep manifest/registry arguments OUT of the Unreal -Script argument.
    # The small launcher passes them to build_shot.py through sys.argv.
    launcher_code = (
        "import runpy\n"
        "import sys\n"
        "sys.argv = [{script!r}, '--manifest', {manifest!r}, '--registry', {registry!r}]\n"
        "runpy.run_path({script!r}, run_name='__main__')\n"
    ).format(
        script=os.path.abspath(build_shot_script),
        manifest=os.path.abspath(manifest_path),
        registry=os.path.abspath(registry_path),
    )

    with open(launcher_path, "w", encoding="utf-8") as f:
        f.write(launcher_code)

    # ---------------------------------------------------------------
    # LOG CAPTURE -- do NOT let the batch_runner fight Unreal for the file.
    #
    # Previously we wrote a header into log_path with open(...,'w') and also
    # passed -log=<same path> to Unreal. The observed result: the per-shot
    # log contained ONLY our wrapper text -- none of Unreal's engine log.
    # Every diagnosis since then has been guesswork.
    #
    # Fix: Unreal owns log_path for the duration of the run via -abslog
    # (-abslog is the flag that reliably redirects the FULL editor log to an
    # absolute path; -log=<path> is unreliable for -ExecutePythonScript).
    # The batch_runner header is appended AFTER the run instead.
    # ---------------------------------------------------------------
    project_abs = os.path.abspath(project)
    project_name = os.path.splitext(os.path.basename(project_abs))[0]
    default_engine_log = os.path.join(
        os.path.dirname(project_abs), "Saved", "Logs", "{}.log".format(project_name)
    )

    cmd = [
        engine_cmd,
        project,
        "-ExecutePythonScript={}".format(launcher_path),
        "-unattended",      # auto-dismisses modal dialogs (e.g. revision control)
        "-nopause",
        "-nosplash",
        "-windowed",        # MRQ needs a real RHI; keep windowed
        "-abslog={}".format(log_path),   # Unreal owns this file during the run
        "-stdout",                       # mirror engine log to stdout too
        "-FullStdOutLogOutput",          # ...including Display/Verbose
    ]

    started = time.time()
    print("[{}] {} ...".format(datetime.now().strftime("%H:%M:%S"), shot_short), flush=True)

    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout_minutes * 60
        )
        returncode = result.returncode
        stdout, stderr = result.stdout, result.stderr
        timed_out = False
    except subprocess.TimeoutExpired as e:
        returncode = -1
        stdout = e.stdout.decode("utf-8", "ignore") if e.stdout else ""
        stderr = "TIMEOUT after {} minutes".format(timeout_minutes)
        timed_out = True

    elapsed = time.time() - started

    # ---- Guarantee the ENGINE log is captured ----
    # -abslog normally writes the full editor log to log_path. If that failed
    # (missing/empty file), fall back to the project's default
    # Saved/Logs/<Project>.log, which the editor always writes on every run.
    try:
        captured = os.path.isfile(log_path) and os.path.getsize(log_path) > 200
    except Exception:
        captured = False
    engine_log_fallback = ""
    if not captured and os.path.isfile(default_engine_log):
        try:
            shutil.copyfile(default_engine_log, log_path)
            engine_log_fallback = default_engine_log
            captured = True
        except Exception as e:
            print("    WARNING: could not copy engine log: {}".format(e), flush=True)

    # ---- Inspect the log for REAL success signals ----
    # Exit code alone is NOT reliable: UnrealEditor-Cmd can exit 0 even when
    # the Python script inside it raised. Worse, the old check for
    # "Python script executed with errors" only exists in -run=pythonscript
    # commandlet output -- it is NEVER emitted by -ExecutePythonScript, so
    # that check has been dead since we switched execution modes. That is why
    # three straight runs reported success=True while producing no frames.
    script_errored = False
    error_summary = ""
    render_ok = False
    mrq_lines = []
    log_text = ""
    try:
        with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
            log_text = f.read()

        # 1. Python-level failure markers.
        for marker in ("SHOT BUILD FAILED", "Traceback (most recent call last)"):
            for line in log_text.splitlines():
                if marker in line:
                    error_summary = line.strip()[-300:]
                    script_errored = True
                    break
            if error_summary:
                break

        # 2. Native crash markers.
        if "=== Critical error: ===" in log_text or "Assertion failed:" in log_text:
            script_errored = True
            if not error_summary:
                for line in log_text.splitlines():
                    if "Assertion failed:" in line or "Critical error" in line:
                        error_summary = line.strip()[-300:]
                        break

        # 3. Did the render actually complete? This is the deliverable.
        if "Review render OK" in log_text:
            render_ok = True

        # 4. Grab a few MRQ lines for the console summary.
        for line in log_text.splitlines():
            if "LogMovieRenderPipeline" in line:
                stripped = line.strip()
                if "Error" in stripped or "Warning" in stripped or "Completed" in stripped:
                    mrq_lines.append(stripped[-200:])
            if len(mrq_lines) >= 6:
                break
    except Exception as e:
        error_summary = error_summary or "could not read shot log: {}".format(e)

    # A "build OK, no frame" shot is a FAILED shot -- the review frame IS the
    # deliverable. Making success require render_ok stops the runner from
    # reporting OK for shots the lighting TD can never review.
    success = (returncode == 0) and not script_errored and render_ok

    if success:
        status = "OK"
    elif timed_out:
        status = "TIMEOUT"
    elif script_errored:
        status = "FAILED (script error, exit {})".format(returncode)
    elif not render_ok:
        status = "FAILED (built, but no review frame produced)"
    else:
        status = "FAILED (exit {})".format(returncode)

    print("    -> {}  [{:.1f} min]".format(status, elapsed / 60.0), flush=True)
    if error_summary:
        print("       {}".format(error_summary), flush=True)
    for ml in mrq_lines:
        print("       {}".format(ml), flush=True)

    try:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("\n\n=== batch_runner summary ===\n")
            f.write("shot: {}\n".format(shot_short))
            f.write("launcher: {}\n".format(launcher_path))
            f.write("manifest: {}\n".format(manifest_path))
            f.write("returncode: {}\n".format(returncode))
            f.write("script_errored: {}  render_ok: {}  success: {}\n".format(
                script_errored, render_ok, success))
            if engine_log_fallback:
                f.write("NOTE: engine log copied from {}\n".format(engine_log_fallback))
            f.write("\n--- batch_runner stdout ---\n{}\n--- stderr ---\n{}\n".format(
                stdout or "", stderr or ""))
    except Exception as e:
        print("    WARNING: could not write shot log: {}".format(e), flush=True)

    # Clean up the throwaway launcher on success. On failure keep it, so the
    # exact invocation can be re-run by hand while debugging.
    if success:
        try:
            os.remove(launcher_path)
        except Exception:
            pass

    return {
        "shot": shot_short,
        "manifest": manifest_path,
        "success": success,
        "timed_out": timed_out,
        "script_errored": script_errored,
        "render_ok": render_ok,
        "returncode": returncode,
        "error_summary": error_summary,
        "minutes": round(elapsed / 60.0, 1),
        "log": log_path,
    }


def collect_material_reports(manifests, render_root, episode):
    """
    Surface build reports written by build_shot.py so the morning summary
    names shots that rendered but had unmatched lookdev materials.
    """
    issues = {}
    review_dir = os.path.join(render_root, episode, "Renders", "Single_Image")
    if not os.path.isdir(review_dir):
        return issues
    for path in glob.glob(os.path.join(review_dir, "*_build_report.json")):
        try:
            with open(path, "r") as f:
                data = json.load(f)
            if data.get("material_issues"):
                issues[data.get("shot", os.path.basename(path))] = data["material_issues"]
        except Exception:
            continue
    return issues


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifests-dir", required=True,
                        help="Cache root; searched recursively for shot_manifest.json")
    parser.add_argument("--registry", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--engine-cmd", required=True)
    parser.add_argument("--build-shot-script",
                        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "build_shot.py"))
    parser.add_argument("--log-dir", default="./batch_logs")
    parser.add_argument("--limit", type=int, default=0,
                        help="Process only the first N shots. Use --limit 3 for the first test.")
    parser.add_argument("--shots", nargs="*", default=None,
                        help="Only these shot_short names (e.g. EP04_SH155 EP04_SH156)")
    parser.add_argument("--timeout-minutes", type=int, default=45,
                        help="Kill a shot that exceeds this, so one hang can't stall the night.")
    parser.add_argument("--render-root", default="D:/TTBPOST/Content/Cine",
                        help="Must match RENDER_OUTPUT_ROOT in build_shot.py")
    parser.add_argument("--episode", default="EP04")
    parser.add_argument("--skip-existing", action="store_true",
                        help="Skip shots that already produced a review frame. Lets you "
                             "re-run after fixing a few failures without rebuilding the "
                             "whole episode -- important at 200+ shots.")
    parser.add_argument("--stop-after-failures", type=int, default=0,
                        help="Abort the batch after N consecutive failures (0 = never). "
                             "Guards against burning all night on a systemic error that "
                             "will fail identically on every remaining shot.")
    args = parser.parse_args()

    os.makedirs(args.log_dir, exist_ok=True)

    manifests = find_manifests(args.manifests_dir)
    if not manifests:
        print("No shot_manifest.json found under {}".format(args.manifests_dir))
        sys.exit(1)

    if args.shots:
        wanted = set(s.upper() for s in args.shots)
        manifests = [m for m in manifests if read_shot_short(m).upper() in wanted]

    if args.skip_existing:
        review_dir = os.path.join(args.render_root, args.episode, "Renders", "Single_Image")
        before = len(manifests)
        kept = []
        for m in manifests:
            shot = read_shot_short(m)
            existing = glob.glob(os.path.join(review_dir, "{}*".format(shot)))
            frames = [p for p in existing if not p.endswith("_build_report.json")]
            if frames:
                continue
            kept.append(m)
        manifests = kept
        print("--skip-existing: skipped {} shot(s) that already have review frames."
              .format(before - len(manifests)))

    if args.limit > 0:
        manifests = manifests[:args.limit]

    print("Found {} shot(s) to build.\n".format(len(manifests)))
    batch_started = time.time()

    results = []
    consecutive_failures = 0
    aborted = False

    for index, manifest_path in enumerate(manifests, 1):
        print("[{}/{}]".format(index, len(manifests)), end=" ")
        result = run_shot(args.engine_cmd, args.project, args.build_shot_script,
                          manifest_path, args.registry, args.log_dir, args.timeout_minutes)
        results.append(result)

        if result["success"]:
            consecutive_failures = 0
        else:
            consecutive_failures += 1
            if args.stop_after_failures and consecutive_failures >= args.stop_after_failures:
                print("\nABORTING: {} consecutive failures. This looks systemic, not "
                      "shot-specific -- fix the cause and re-run with --skip-existing "
                      "to resume without redoing completed shots."
                      .format(consecutive_failures))
                aborted = True
                break

        # Show a running ETA so an overnight batch can be sanity-checked early
        # rather than discovered to be too slow at 6am.
        done = len(results)
        ok_so_far = [r for r in results if r["success"]]
        if ok_so_far and done < len(manifests):
            avg = sum(r["minutes"] for r in ok_so_far) / len(ok_so_far)
            remaining_min = avg * (len(manifests) - done)
            eta = datetime.now() + timedelta(minutes=remaining_min)
            print("       ({} left, ~{:.1f}h, ETA {})".format(
                len(manifests) - done, remaining_min / 60.0, eta.strftime("%H:%M")),
                flush=True)

    total_minutes = (time.time() - batch_started) / 60.0
    failed = [r for r in results if not r["success"]]
    ok = [r for r in results if r["success"]]

    print("\n--- Batch summary ---")
    if aborted:
        print("STATUS: ABORTED EARLY after consecutive failures")
    print("Total: {}   OK: {}   Failed: {}".format(len(results), len(ok), len(failed)))
    print("Elapsed: {:.1f} min".format(total_minutes))

    if ok:
        avg = sum(r["minutes"] for r in ok) / len(ok)
        print("Average per shot: {:.1f} min  ->  200 shots ~= {:.1f} hours".format(
            avg, avg * 200 / 60.0))

    if failed:
        print("\nFailed shots (see logs in {}):".format(args.log_dir))
        for r in failed:
            reason = ("TIMEOUT" if r["timed_out"]
                      else "python error" if r.get("script_errored")
                      else "exit {}".format(r["returncode"]))
            print("  - {:<16} {}".format(r["shot"], reason))
            if r.get("error_summary"):
                print("      {}".format(r["error_summary"]))
        print("\nTo retry ONLY these after fixing:")
        print("  --shots {}".format(" ".join(r["shot"] for r in failed)))

    material_issues = collect_material_reports(manifests, args.render_root, args.episode)
    if material_issues:
        print("\nShots that RENDERED but have unmatched lookdev materials:")
        for shot, issues in sorted(material_issues.items()):
            print("  - {}: {}".format(shot, ", ".join(sorted(issues))))
        print("  (these produced review frames; check the frames before approving)")

    summary_path = os.path.join(args.log_dir, "batch_summary_{}.json".format(
        datetime.now().strftime("%Y%m%d_%H%M%S")))
    try:
        with open(summary_path, "w") as f:
            json.dump({
                "finished": datetime.now().isoformat(),
                "total_minutes": round(total_minutes, 1),
                "results": results,
                "material_issues": material_issues,
            }, f, indent=2)
        print("\nSummary: {}".format(summary_path))
    except Exception as e:
        print("Could not write summary: {}".format(e))

    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
