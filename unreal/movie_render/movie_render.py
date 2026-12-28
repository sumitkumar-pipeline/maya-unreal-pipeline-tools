"""
movie_render.py -- render ONE already-built shot to MOV / EXR / PNG via Movie Render Queue.

WHY THIS IS A SEPARATE SCRIPT FROM build_shot.py
------------------------------------------------
build_shot.py does the expensive, fragile work: stream the set, import Alembic
caches, spawn actors, build the sequence. That is ~90% of its runtime and all of
its failure modes. Movie rendering does not need any of it.

This script assumes the shot is ALREADY BUILT and approved:
    /Game/Cine/<EPISODE>/<SHOT>/<SHOT>_LVL.umap
    /Game/Cine/<EPISODE>/<SHOT>/<SHOT>_SEQ.uasset

It loads them and renders. That means:
  * a movie render cannot fail on a missing cache or an unmatched material
  * per-shot time is render time only, not build time
  * sequence building stays in its own tool (module separation, as requested)

FORMATS
-------
  mov  MoviePipelineAppleProResOutput   (native, plugin enabled in TTBPOST)
  exr  MoviePipelineImageSequenceOutput_EXR
  png  MoviePipelineImageSequenceOutput_PNG

Every format lands in its OWN per-shot folder:
    <output_root>/<EPISODE>/<FORMAT>/<SHOT>/
so a stale frame from an earlier run can never sit next to current output.

INVOCATION
----------
Runs INSIDE Unreal via -ExecutePythonScript. The batch runner writes a small
launcher that sets sys.argv and calls this file. Arguments:

  --manifest      path to shot_manifest.json (required)
  --presets       path to render_presets.json (required)
  --preset        LOW | HIGH (default LOW)
  --format        mov | exr | png (default mov)
  --output-root   render output root (default D:/TTB/Renders)
  --episode       optional override; otherwise derived from shot_short
  --level         optional explicit /Game/... level path
  --sequence      optional explicit /Game/... sequence path

Exit code 0 only when the expected output file(s) exist and are non-empty.
"""

import argparse
import glob
import json
import os
import sys
import time
import traceback

import unreal

MOVIE_RENDER_VERSION = "V1"

DEFAULT_OUTPUT_ROOT = "D:/TTB/Renders"

# Per-shot subfolder keeps formats and shots isolated: no stale-frame ambiguity.
FORMAT_FOLDER = {"mov": "MOV", "exr": "EXR", "png": "PNG"}

# How long to wait for the render before declaring it stuck. The child process
# renders independently, so this is a ceiling, not a cost -- a 100-frame HIGH
# shot can legitimately need 30+ minutes.
WAIT_TIMEOUT_SECONDS = 7200


# ----------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------
def _load_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def _safe_load_level(level_path):
    """Load a level, preferring the modern subsystem over the deprecated library."""
    try:
        sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
        if sub and sub.load_level(level_path):
            return True
    except Exception as e:
        unreal.log_warning("[LOAD] LevelEditorSubsystem failed: {}".format(e))
    try:
        return bool(unreal.EditorLevelLibrary.load_level(level_path))
    except Exception as e:
        unreal.log_warning("[LOAD] EditorLevelLibrary failed: {}".format(e))
        return False


def _ensure_dir(path):
    try:
        os.makedirs(path, exist_ok=True)
        return True
    except Exception as e:
        unreal.log_error("Could not create output dir '{}': {}".format(path, e))
        return False


def _setting(config, cls_name):
    """find_or_add_setting_by_class with a clear error instead of a silent None."""
    cls = getattr(unreal, cls_name, None)
    if cls is None:
        raise RuntimeError("MRQ setting class '{}' not exposed on this UE build".format(cls_name))
    s = config.find_or_add_setting_by_class(cls)
    if s is None:
        raise RuntimeError("Could not create MRQ setting '{}'".format(cls_name))
    return s


def _enum(enum_name, member_name, fallback=None):
    """Resolve an enum member by name, with a readable failure."""
    enum_cls = getattr(unreal, enum_name, None)
    if enum_cls is None:
        raise RuntimeError("Enum '{}' not exposed on this UE build".format(enum_name))
    member = getattr(enum_cls, member_name, None)
    if member is None:
        if fallback is not None:
            unreal.log_warning("Enum {}.{} missing; falling back to {}".format(
                enum_name, member_name, fallback))
            return getattr(enum_cls, fallback)
        raise RuntimeError("Enum {}.{} not found".format(enum_name, member_name))
    return member


# ----------------------------------------------------------------------
# Preset application
# ----------------------------------------------------------------------
def _apply_quality(config, preset, preset_name):
    """Apply sample counts, anti-aliasing and warm-up from the preset."""
    aa = _setting(config, "MoviePipelineAntiAliasingSetting")

    spatial = int(preset.get("spatial_samples", 1))
    temporal = int(preset.get("temporal_samples", 1))
    aa.spatial_sample_count = spatial
    aa.temporal_sample_count = temporal

    aa.override_anti_aliasing = bool(preset.get("override_aa", True))
    aa.anti_aliasing_method = _enum(
        "AntiAliasingMethod", preset.get("aa_method", "AAM_NONE"), "AAM_NONE"
    )

    aa.render_warm_up_frames = bool(preset.get("render_warm_up_frames", False))
    aa.render_warm_up_count = int(preset.get("render_warm_up_count", 0))
    aa.engine_warm_up_count = int(preset.get("engine_warm_up_count", 0))

    unreal.log(
        "  [QUALITY] preset={} spatial={} temporal={} aa={} warmup={}".format(
            preset_name, spatial, temporal, preset.get("aa_method", "AAM_NONE"),
            aa.render_warm_up_frames
        )
    )


def _apply_camera(config, preset):
    """Overscan + shutter. Overscan 0 = exactly the camera frame, no padding."""
    try:
        cam = _setting(config, "MoviePipelineCameraSetting")
        cam.override_camera_overscan = True
        cam.overscan_percentage = 0.0
        cam.render_all_cameras = False
    except Exception as e:
        unreal.log_warning("Could not configure camera setting: {}".format(e))


def _apply_console_vars(config, preset):
    """Motion blur, Lumen and any preset-specific cvars."""
    try:
        cvar = _setting(config, "MoviePipelineConsoleVariableSetting")

        # Lumen is the single biggest cost lever in a Lumen-lit project.
        # Disabling it for preview is what makes a 720p QC pass fast.
        if bool(preset.get("lumen", True)):
            for name, value in (
                ("r.Lumen.DiffuseIndirect.Allow", 1),
                ("r.Lumen.Reflections.Allow", 1),
            ):
                cvar.add_or_update_console_variable(name, value)
        else:
            for name in ("r.Lumen.DiffuseIndirect.Allow", "r.Lumen.Reflections.Allow"):
                cvar.add_or_update_console_variable(name, 0)
            unreal.log("  [QUALITY] Lumen DISABLED for this preset")

        if not bool(preset.get("motion_blur", False)):
            cvar.add_or_update_console_variable("r.MotionBlurQuality", 0)

        for name, value in (preset.get("extra_cvars") or {}).items():
            try:
                cvar.add_or_update_console_variable(str(name), int(value))
            except Exception:
                cvar.add_or_update_console_variable(str(name), float(value))
            unreal.log("  [CVAR] {} = {}".format(name, value))
    except Exception as e:
        unreal.log_warning("Could not configure console variables: {}".format(e))


def _apply_output_format(config, fmt, preset):
    """Attach the writer for the requested format. Exactly one writer per job."""
    fmt = fmt.lower()

    if fmt == "mov":
        out = _setting(config, "MoviePipelineAppleProResOutput")
        out.codec = _enum(
            "AppleProResEncoderCodec",
            preset.get("prores_codec", "PRO_RES_422HQ"),
            "PRO_RES_422HQ",
        )
        unreal.log("  [FORMAT] MOV / Apple ProRes codec={}".format(preset.get("prores_codec")))
        return "movie"

    if fmt == "exr":
        out = _setting(config, "MoviePipelineImageSequenceOutput_EXR")
        try:
            out.multilayer = bool(preset.get("exr_multilayer", True))
            out.compression = _enum(
                "EXRCompressionFormat", preset.get("exr_compression", "PIZ"), "PIZ"
            )
        except Exception as e:
            unreal.log_warning("EXR options partially applied: {}".format(e))
        unreal.log("  [FORMAT] EXR sequence multilayer={}".format(preset.get("exr_multilayer")))
        return "sequence"

    if fmt == "png":
        out = _setting(config, "MoviePipelineImageSequenceOutput_PNG")
        try:
            out.write_alpha = bool(preset.get("png_write_alpha", False))
        except Exception:
            pass
        unreal.log("  [FORMAT] PNG sequence")
        return "sequence"

    raise RuntimeError("Unsupported format '{}'. Use mov / exr / png.".format(fmt))


# ----------------------------------------------------------------------
# Output verification
# ----------------------------------------------------------------------
def _verify_movie(output_dir, shot_short):
    """Return (found_paths, missing_reason)."""
    candidates = sorted(glob.glob(os.path.join(output_dir, "*.mov")))
    # Prefer files named after the shot; MRQ may add suffixes.
    named = [p for p in candidates if shot_short.lower() in os.path.basename(p).lower()]
    pool = named or candidates
    good = [p for p in pool if os.path.getsize(p) > 1024]
    if good:
        return good, ""
    if pool:
        return [], "MOV file(s) present but empty/too small: {}".format(
            ", ".join(os.path.basename(p) for p in pool))
    return [], "no .mov file in {}".format(output_dir)


def _verify_sequence(output_dir, shot_short, start_frame, end_frame):
    """Return (found_paths, missing_reason) for image sequences."""
    all_files = []
    for ext in ("*.exr", "*.png"):
        all_files.extend(glob.glob(os.path.join(output_dir, ext)))
    shot_files = [p for p in all_files if shot_short.lower() in os.path.basename(p).lower()]
    pool = shot_files or all_files
    good = [p for p in pool if os.path.getsize(p) > 0]
    expected = max(1, int(end_frame) - int(start_frame) + 1)
    if len(good) >= expected:
        return sorted(good), ""
    if good:
        return sorted(good), "only {} of ~{} frame(s) written".format(len(good), expected)
    return [], "no frames in {}".format(output_dir)


# ----------------------------------------------------------------------
# Main render
# ----------------------------------------------------------------------
def render_movie(manifest_path, presets_path, preset_name, fmt,
                 output_root, episode_override=None,
                 level_override=None, sequence_override=None):
    unreal.log("=== movie_render {} ENTRY ===".format(MOVIE_RENDER_VERSION))

    manifest = _load_json(manifest_path)
    presets = _load_json(presets_path)

    preset_name = (preset_name or "LOW").upper()
    if preset_name not in presets:
        raise RuntimeError("Preset '{}' not found in {}. Available: {}".format(
            preset_name, presets_path,
            ", ".join(k for k in presets if not k.startswith("_"))))
    preset = presets[preset_name]

    shot_short = manifest["shot_short"]
    episode = episode_override or manifest.get("episode") or shot_short.split("_")[0]
    start_frame = int(manifest["start_frame"])
    end_frame = int(manifest["end_frame"])

    cine_folder = "/Game/Cine/{}/{}".format(episode, shot_short)
    level_path = level_override or "{}/{}_LVL".format(cine_folder, shot_short)
    sequence_path = sequence_override or "{}/{}_SEQ".format(cine_folder, shot_short)

    fmt = (fmt or "mov").lower()
    if fmt not in FORMAT_FOLDER:
        raise RuntimeError("Unsupported format '{}'".format(fmt))

    output_dir = os.path.join(
        output_root, episode, FORMAT_FOLDER[fmt], shot_short
    ).replace("\\", "/")

    unreal.log("=== MOVIE RENDER START: {} ({}) ===".format(shot_short, MOVIE_RENDER_VERSION))
    unreal.log("  preset      = {} ({})".format(preset_name, preset.get("label")))
    unreal.log("  format      = {}".format(fmt))
    unreal.log("  level       = {}".format(level_path))
    unreal.log("  sequence    = {}".format(sequence_path))
    unreal.log("  frame range = {} - {}".format(start_frame, end_frame))
    unreal.log("  output_dir  = {}".format(output_dir))

    # ---- Preconditions -------------------------------------------------
    asset_lib = unreal.EditorAssetLibrary
    if not asset_lib.does_asset_exist(level_path):
        raise RuntimeError(
            "Level not found: {}. Build the shot first with build_shot.py.".format(level_path))
    if not asset_lib.does_asset_exist(sequence_path):
        raise RuntimeError(
            "Sequence not found: {}. This shot has no sequence yet -- build it first. "
            "movie_render.py deliberately does NOT create sequences.".format(sequence_path))

    if not _ensure_dir(output_dir):
        raise RuntimeError("Output directory is not writable: {}".format(output_dir))

    # ---- Load the built shot -------------------------------------------
    unreal.log("[PHASE] load_level ...")
    if not _safe_load_level(level_path):
        raise RuntimeError("Could not load level '{}'".format(level_path))

    # ---- Build the MRQ job ---------------------------------------------
    subsystem = unreal.get_editor_subsystem(unreal.MoviePipelineQueueSubsystem)
    queue = subsystem.get_queue()
    queue.delete_all_jobs()

    job = queue.allocate_new_job(unreal.MoviePipelineExecutorJob)
    job.map = unreal.SoftObjectPath(level_path)
    job.sequence = unreal.SoftObjectPath(sequence_path)
    job.job_name = "{}_{}_{}".format(shot_short, preset_name, fmt)

    config = job.get_configuration()

    # Render pass -- produces the actual scene pixels.
    deferred = _setting(config, "MoviePipelineDeferredPassBase")
    try:
        deferred.render_main_pass = True
    except Exception:
        pass

    # Output range + resolution.
    out = _setting(config, "MoviePipelineOutputSetting")
    width, height = preset.get("resolution", [1920, 1080])
    out.output_directory = unreal.DirectoryPath(output_dir)
    out.file_name_format = shot_short
    out.output_resolution = unreal.IntPoint(int(width), int(height))
    out.override_existing_output = bool(preset.get("override_existing_output", True))
    out.zero_pad_frame_numbers = int(preset.get("zero_pad_frame_numbers", 4))
    try:
        out.flush_disk_writes_per_shot = bool(preset.get("flush_disk_writes_per_shot", True))
    except Exception:
        pass
    out.custom_start_frame = start_frame
    out.custom_end_frame = end_frame + 1  # MRQ end is EXCLUSIVE
    out.use_custom_playback_range = True

    _apply_quality(config, preset, preset_name)
    _apply_camera(config, preset)
    _apply_console_vars(config, preset)
    kind = _apply_output_format(config, fmt, preset)

    unreal.log("  [RANGE] {} -> {} ({} frame(s), {}x{})".format(
        start_frame, end_frame, end_frame - start_frame + 1, width, height))

    # ---- Submit ---------------------------------------------------------
    # MoviePipelineNewProcessExecutor spawns a child UnrealEditor-Cmd with its
    # own game loop. Python runs on OUR game thread, so a blocking wait would
    # stall any executor that ticks here -- the child process is immune to that,
    # which is why this is the right executor for headless batch rendering.
    submit_instance = getattr(subsystem, "render_queue_with_executor_instance", None)
    if submit_instance is None:
        raise RuntimeError("render_queue_with_executor_instance not available on this build")

    executor = unreal.MoviePipelineNewProcessExecutor()
    submit_instance(executor)
    unreal.log("MRQ render submitted via MoviePipelineNewProcessExecutor "
               "(render_queue_with_executor_instance).")

    # ---- Wait -----------------------------------------------------------
    started = time.time()
    last_note = -1.0
    found = []
    reason = ""

    while True:
        elapsed = time.time() - started
        if kind == "movie":
            found, reason = _verify_movie(output_dir, shot_short)
        else:
            found, reason = _verify_sequence(output_dir, shot_short, start_frame, end_frame)

        if found and not reason:
            break
        if elapsed > WAIT_TIMEOUT_SECONDS:
            break

        # Progress heartbeat every 30s, so a long HIGH render is not silent.
        if elapsed - last_note >= 30:
            if kind == "movie":
                unreal.log("  ... rendering ({:.0f}s elapsed)".format(elapsed))
            else:
                unreal.log("  ... rendering: {} frame(s) on disk ({:.0f}s elapsed)".format(
                    len(found), elapsed))
            last_note = elapsed

        time.sleep(1.0)

    # ---- Verify ---------------------------------------------------------
    if kind == "movie":
        found, reason = _verify_movie(output_dir, shot_short)
    else:
        found, reason = _verify_sequence(output_dir, shot_short, start_frame, end_frame)

    if not found or reason:
        # Diagnostic: check the MRQ default location before failing.
        alt_dir = os.path.join(unreal.Paths.project_saved_dir(), "MovieRenders").replace("\\", "/")
        alt = []
        for ext in ("*.mov", "*.exr", "*.png"):
            alt.extend(glob.glob(os.path.join(alt_dir, "**", ext), recursive=True))
        alt = [p for p in alt if shot_short.lower() in os.path.basename(p).lower()]
        if alt:
            unreal.log_warning(
                "Output found in MRQ default location instead of requested dir:\n  {}".format(
                    "\n  ".join(alt[:5])))
        raise RuntimeError(
            "Render produced no usable output for {}.\n"
            "  dir: {}\n  format: {}\n  detail: {}\n"
            "  checked default dir: {}".format(
                shot_short, output_dir, fmt, reason or "none", alt_dir))

    total = sum(os.path.getsize(p) for p in found)
    unreal.log("MRQ finished: {} file(s), {:.1f} MB, {:.1f}s total.".format(
        len(found), total / (1024.0 * 1024.0), time.time() - started))
    for p in found[:4]:
        unreal.log("  {}".format(p))
    if len(found) > 4:
        unreal.log("  ... and {} more".format(len(found) - 4))

    unreal.log("=== Movie render complete: {} ===".format(shot_short))
    return found


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--presets", required=True)
    parser.add_argument("--preset", default="LOW")
    parser.add_argument("--format", default="mov")
    parser.add_argument("--output-root", default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--episode", default=None)
    parser.add_argument("--level", default=None)
    parser.add_argument("--sequence", default=None)
    args, _unknown = parser.parse_known_args()

    try:
        render_movie(
            args.manifest, args.presets, args.preset, args.format,
            args.output_root, args.episode, args.level, args.sequence,
        )
    except Exception as e:
        unreal.log_error("MOVIE RENDER FAILED: {}".format(e))
        unreal.log_error(traceback.format_exc())
        sys.exit(1)

    sys.exit(0)
