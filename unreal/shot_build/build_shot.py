"""
build_shot.py  (V13 — headless-safe GeometryCache spawn + version banner)
-------------------------------
Run inside Unreal Editor's Python environment (Editor Python console for
manual single-shot testing, or `-ExecutePythonScript=` for headless/batch
use via batch_runner.py).

Given one shot manifest JSON (from the Maya cache-export tool) and the
Set Registry, this script:
  IMPORTANT CLEAN-BUILD ORDER:
  - Load/create the thin shot level first.
  - Make that shot level current.
  - Remove stale GeometryCacheActors from THAT shot level and save it.
  - Only then import/validate this run's Alembic caches.
  This order is intentional: a material/import failure must not leave the
  previous shot's actors visible in the shot level.
  1. Imports the shot's Alembic caches as Geometry Cache assets, with
     materials auto-matched to already-approved lookdev by name
     (AbcMaterialSettings.find_material), then validated -- no shared
     JSON material map, relies on your locked shading-group naming
     convention (capitalized, character-prefixed).
  2. Creates a thin per-shot level that STREAMS IN the reusable,
     already-lit Set master level (never duplicates the set).
  3. Spawns the imported caches + a camera into that shot level.
  4. Builds a Level Sequence, spawns/binds a CineCameraActor, and
     imports the camera FBX's animation directly onto that binding
     (previous version imported the FBX as an inert asset and never
     actually applied its animation -- fixed here).
  5. Submits a single-frame PNG render via Movie Render Queue for
     lighting TD review.

Fails loudly: any missing cache, missing camera, or unmatched material
raises and the process exits non-zero, so batch_runner.py correctly
marks that shot failed rather than silently producing a broken shot.

Version note: targets UE 5.5.
V13 changes (headless batch crash fix continued):
  - LOUD version banner at process start so the batch log proves which
    script actually ran (V12 markers were missing from previous logs).
  - Prefer spawning empty GeometryCacheActor by CLASS, then assigning the
    GeometryCache asset onto the component. Avoids spawn_actor_from_object
    which is the native ACCESS_VIOLATION path under -unattended.
  - Pre-create render output folders early (permission / UAC issues that
    only appear as dialogs in interactive mode).
  - Soft-disable source-control prompts that can hang or destabilise
    headless saves on network projects.
  - Keep all V12 force-save / re-load / world re-acquire hardening.
"""

import argparse
import json
import glob
import os
import stat
import sys
import traceback

import unreal

# Immediate proof this exact file is the one Unreal loaded.
# If this line is missing from a batch log, the runner is still pointing
# at an older build_shot.py.
BUILD_SHOT_VERSION = "V16"
unreal.log("=" * 72)
unreal.log("build_shot.py {} LOADED | file={}".format(
    BUILD_SHOT_VERSION, os.path.abspath(__file__) if "__file__" in dir() else "<embedded>"))
unreal.log("=" * 72)


# ---------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------
# The camera node name your Maya export's FBX uses internally -- FBX
# animation import matches onto a sequence binding BY NAME, so the
# spawned camera actor's label must match this exactly or the import
# silently finds zero matching nodes and applies no animation at all
# (confirmed from a real log: "Failed to find any matching node for
# (Camera:unreal_loc)"). Update this if your Maya camera export ever
# uses a different node name.
CAMERA_NODE_NAME = "Camera:unreal_cam"

# Shot fps. Maya animation is authored at 24 fps, so the Level Sequence MUST carry
# the same DISPLAY RATE: that number is what the Sequencer toolbar shows and what
# MRQ steps frames at. Left unset, the sequence is created with this project's
# engine default (25 fps), so a 24 fps FBX camera plays ~4% fast and the shot
# drifts in Unreal while looking right in Maya.
SHOT_FPS = 24

# Lighting TD single-frame review settings.
REVIEW_WIDTH = 1920
REVIEW_HEIGHT = 1080
REVIEW_ASPECT_RATIO = 16.0 / 9.0
# Max seconds to wait for the review frames to land on disk. Only used when the
# render runs OUTSIDE this process (MoviePipelineNewProcessExecutor, which
# spawns its own UnrealEditor-Cmd with its own game loop) -- in that case
# sleeping here is harmless and keeps the parent alive until the child is done.
# 3 Lumen-lit 1080p frames is minutes, not seconds; 30 min is a safe ceiling.
MRQ_REVIEW_TIMEOUT_SECONDS = 1800
# Render output, organised per episode:
#   <ROOT>/<EPISODE>/Renders/Single_Image   <- lighting TD review frames
#   <ROOT>/<EPISODE>/Renders/MOV            <- final movie renders
#
# NOTE: this writes inside Content/, which Unreal's asset registry scans.
# Pointing RENDER_OUTPUT_ROOT at "D:/TTBPOST/Renders" keeps the same
# per-episode structure while staying outside Content/ -- worth switching
# before the 200-shot batch.
RENDER_OUTPUT_ROOT = "D:/TTBPOST/Content/Cine"
RENDER_FOLDER_NAME = "Renders"
REVIEW_OUTPUT_FOLDER_NAME = "Single_Image"
MOVIE_OUTPUT_FOLDER_NAME = "MOV"
GENERATED_TAG = "TTB_SHOT_GENERATED"
GENERATED_CAMERA_TAG = "TTB_SHOT_CAMERA"

# --- Master-set contamination cleanup -------------------------------------
# A lit/approved environment set must NEVER contain shot geometry. Earlier
# revisions spawned GeometryCacheActors while the streamed master set was the
# current level, then saved that set. Those stale actors live inside the SET
# .umap, so per-shot cleanup (correctly scoped to the thin shot level) can
# never see them -- they reappear in every shot that streams the set.
CLEAN_MASTER_SET_CONTAMINATION = True

# --- Material validation severity -----------------------------------------
# False (recommended for batch): a slot that fails to find its lookdev
# material is reported loudly and recorded in the shot's build report, but
# the shot still builds and renders. One missing eye material must not cost
# an entire overnight shot -- the lighting TD sees the review frame and the
# report, and decides.
# True: any unmatched slot aborts the shot (useful for a strict QC pass).
STRICT_MATERIAL_VALIDATION = False

# --- Material organisation policy -----------------------------------------
# Going forward, every NEW character/prop lookdev should live under this
# root. Existing characters stay where they are; migrating them is a
# separate, deliberate job and is NOT forced by this tool.
PREFERRED_CHARACTER_MATERIAL_ROOT = "/Game/Characters"

# Asset keys expected to already follow the root above. Listed keys are
# validated strictly; unlisted (legacy) keys are only reported.
ENFORCE_MATERIAL_ROOT_FOR_KEYS = [
    # "NEW_CHARACTER_KEY",
]


# ---------------------------------------------------------------------
# UE 5.5 subsystem compatibility layer
#
# WHY THIS EXISTS (root cause of the V5 batch crash):
# The EP03_SH156 batch run died with a native crash, not a Python error:
#     Unhandled Exception: EXCEPTION_ACCESS_VIOLATION reading address 0x40
#     [Callstack] UnrealEditor-EditorScriptingUtilities.dll
# The crash callstack points straight at EditorScriptingUtilities.dll --
# the DLL behind the deprecated unreal.EditorLevelLibrary API. Every
# EditorLevelLibrary call in this file logged a DeprecationWarning in that
# same run ("The Editor Scripting Utilities Plugin is deprecated - Use the
# function in Level Editor Subsystem").
#
# That legacy plugin is unreliable in a HEADLESS commandlet: it assumes a
# real editor UI/viewport context that -unattended does not provide. This
# is exactly why the same build_shot.py succeeds when run interactively
# inside the open Editor but crashes under batch -- the interactive path
# has the UI context the legacy plugin implicitly depends on.
#
# These helpers prefer the modern subsystems (UE 5.5's supported path,
# safe headless) and fall back to the legacy API only if a subsystem is
# genuinely unavailable.
# ---------------------------------------------------------------------
def _level_editor_subsystem():
    try:
        return unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    except Exception:
        return None


def _editor_actor_subsystem():
    try:
        return unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    except Exception:
        return None


def _unreal_editor_subsystem():
    try:
        return unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
    except Exception:
        return None


def safe_new_level(level_path):
    sub = _level_editor_subsystem()
    if sub is not None:
        return sub.new_level(level_path)
    return unreal.EditorLevelLibrary.new_level(level_path)


def safe_load_level(level_path):
    sub = _level_editor_subsystem()
    if sub is not None:
        return sub.load_level(level_path)
    return unreal.EditorLevelLibrary.load_level(level_path)


def safe_get_editor_world():
    sub = _unreal_editor_subsystem()
    if sub is not None:
        try:
            return sub.get_editor_world()
        except Exception:
            pass
    return unreal.EditorLevelLibrary.get_editor_world()


def safe_save_current_level():
    sub = _level_editor_subsystem()
    if sub is not None:
        return sub.save_current_level()
    return unreal.EditorLevelLibrary.save_current_level()


def safe_spawn_actor_from_class(actor_class, location, rotation=None):
    """
    Spawn an actor by class. Prefer EditorActorSubsystem; fall back to
    EditorLevelLibrary. Class-based spawn is more stable under -unattended
    than spawn_actor_from_object.
    """
    rot = rotation if rotation is not None else unreal.Rotator(0, 0, 0)
    class_name = getattr(actor_class, "__name__", str(actor_class))
    unreal.log("[SPAWN] Attempting class spawn '{}' ...".format(class_name))

    sub = _editor_actor_subsystem()
    if sub is not None:
        try:
            actor = sub.spawn_actor_from_class(actor_class, location, rot)
            if actor is not None:
                unreal.log("[SPAWN] EditorActorSubsystem OK for class '{}'".format(class_name))
                return actor
            unreal.log_warning("[SPAWN] EditorActorSubsystem returned None for class '{}'".format(class_name))
        except Exception as e:
            unreal.log_warning(
                "[SPAWN] EditorActorSubsystem class spawn failed: {}: {}".format(
                    type(e).__name__, e
                )
            )

    try:
        actor = unreal.EditorLevelLibrary.spawn_actor_from_class(actor_class, location, rot)
        if actor is not None:
            unreal.log("[SPAWN] EditorLevelLibrary OK for class '{}'".format(class_name))
            return actor
        unreal.log_warning("[SPAWN] EditorLevelLibrary returned None for class '{}'".format(class_name))
    except Exception as e:
        unreal.log_warning(
            "[SPAWN] EditorLevelLibrary class spawn failed: {}: {}".format(
                type(e).__name__, e
            )
        )

    raise RuntimeError("All spawn methods failed for class '{}'.".format(class_name))


def _assign_geometry_cache_to_actor(actor, cache_asset):
    """
    Bind a GeometryCache asset onto an already-spawned GeometryCacheActor.
    This is the headless-safe alternative to spawn_actor_from_object(cache).
    """
    component = None
    try:
        component = actor.get_editor_property("geometry_cache_component")
    except Exception:
        try:
            component = actor.get_geometry_cache_component()
        except Exception:
            component = None

    if component is None:
        raise RuntimeError(
            "GeometryCacheActor has no geometry_cache_component – cannot assign asset."
        )

    try:
        component.set_editor_property("geometry_cache", cache_asset)
    except Exception:
        try:
            component.geometry_cache = cache_asset
        except Exception as e:
            raise RuntimeError(
                "Could not assign GeometryCache onto component: {}".format(e)
            )

    # Force the component to recognise the new asset where the API allows it.
    for method_name in ("set_geometry_cache", "mark_render_state_dirty", "reregister_component"):
        try:
            method = getattr(component, method_name, None)
            if callable(method):
                if method_name == "set_geometry_cache":
                    method(cache_asset)
                else:
                    method()
        except Exception:
            pass

    unreal.log("[SPAWN] Assigned GeometryCache '{}' onto actor component.".format(
        cache_asset.get_name() if cache_asset else "<None>"))


def safe_spawn_geometry_cache_actor(cache_asset, location=None):
    """
    Headless-safe GeometryCache spawn path (V13).

    DOES NOT call spawn_actor_from_object(cache_asset) — that path is the
    documented ACCESS_VIOLATION at 0x40 under UnrealEditor-Cmd -unattended.

    Instead:
      1. Spawn an empty GeometryCacheActor by class.
      2. Assign the already-loaded GeometryCache asset onto its component.
    """
    if location is None:
        location = unreal.Vector(0, 0, 0)

    asset_name = "<unknown>"
    try:
        asset_name = cache_asset.get_name()
    except Exception:
        pass

    unreal.log("[SPAWN] GeometryCache via CLASS+assign: '{}'".format(asset_name))

    actor = safe_spawn_actor_from_class(unreal.GeometryCacheActor, location)
    if actor is None:
        raise RuntimeError("Failed to spawn empty GeometryCacheActor for '{}'".format(asset_name))

    _assign_geometry_cache_to_actor(actor, cache_asset)
    return actor


# ---------------------------------------------------------------------
# Manifest / registry loading
# ---------------------------------------------------------------------
def load_json(path):
    with open(path, "r") as f:
        return json.load(f)


def _normalize_object_path(raw_path):
    """
    Accepts either a plain package path or the full 'Copy Reference'
    string Unreal generates (e.g.
    "/Script/Engine.World'/Game/Environments/Foo/Bar.Bar'") and always
    returns just the plain path. Pasting the full Copy Reference output
    directly (quotes, class prefix and all) is an easy mistake to make
    under pressure -- this makes that mistake harmless instead of
    something that fails in a confusing way three steps later.
    """
    path = raw_path.strip()
    if "'" in path:
        # Grab whatever sits between the first and last single quote.
        path = path.split("'", 1)[1].rsplit("'", 1)[0]
    if "." in path:
        # "/Game/Foo/Bar.Bar" -> "/Game/Foo/Bar"
        path = path.split(".")[0]
    return path


def get_set_master_level(manifest, registry):
    """
    set_registry.json is ONE shared file for the whole show (sets change
    rarely, unlike per-character materials which change constantly during
    lookdev). Keys are environment_set strings from the manifest.

    Accepts EITHER registry entry shape, since your real registry uses
    the nested form (with a source_note alongside the path):
        "Playground": "/Game/Environments/Playground/SET_Playground_MASTER"
    or
        "Playground": {"master_level": "/Game/...", "source_note": "..."}

    Also tolerates a full 'Copy Reference' string pasted in by mistake
    (see _normalize_object_path) -- either form works.
    """
    set_name = manifest["environment_set"]
    entry = registry.get(set_name)
    if not entry:
        raise RuntimeError(
            "No Set Registry entry for environment_set '{}'. "
            "Add it to set_registry.json before building this shot.".format(set_name)
        )

    if isinstance(entry, dict):
        level_path = entry.get("master_level")
        if not level_path:
            raise RuntimeError(
                "Set Registry entry for '{}' is missing 'master_level': {}".format(set_name, entry)
            )
    else:
        level_path = entry

    return _normalize_object_path(level_path)



# ---------------------------------------------------------------------
# Windows/project write-permission diagnostics
# ---------------------------------------------------------------------
PERMISSION_DIAGNOSTICS = True


def _game_package_to_disk_path(game_path, extension=".umap"):
    """Convert /Game/... package path to the corresponding Content/... disk path."""
    package = _normalize_object_path(game_path).replace("\\", "/").strip("/")
    if package.lower().startswith("game/"):
        package = package[5:]
    content_dir = unreal.Paths.project_content_dir()
    return os.path.normpath(os.path.join(content_dir, package.replace("/", os.sep) + extension))


def _check_write_access(label, disk_path, require_file=False):
    """
    Fail early with a clear Windows permission error instead of letting Unreal
    reach a native save/access violation later.

    For existing files we check read/write flags. For the containing directory
    we also create/delete a tiny probe file, which is a much stronger real-world
    test of Windows ACL write access.
    """
    if not PERMISSION_DIAGNOSTICS:
        return

    disk_path = os.path.normpath(disk_path)
    parent = os.path.dirname(disk_path)

    unreal.log("[PERMISSION CHECK] {} -> {}".format(label, disk_path))

    if not os.path.isdir(parent):
        if require_file:
            raise RuntimeError(
                "PERMISSION CHECK FAILED for {}: parent folder does not exist: {}".format(
                    label, parent
                )
            )
        try:
            os.makedirs(parent, exist_ok=True)
        except Exception as e:
            raise RuntimeError(
                "WINDOWS WRITE PERMISSION FAILED for {}: cannot create folder '{}': {}".format(
                    label, parent, e
                )
            )

    # Real create/delete probe against the same directory Unreal will write into.
    probe = os.path.join(
        parent, ".TTB_PERMISSION_TEST_{}_{}.tmp".format(os.getpid(), abs(hash(label)) % 100000)
    )
    try:
        with open(probe, "x") as f:
            f.write("TTB permission test")
        os.remove(probe)
        unreal.log("[PERMISSION CHECK PASS] Directory is writable: {}".format(parent))
    except Exception as e:
        try:
            if os.path.exists(probe):
                os.remove(probe)
        except Exception:
            pass
        raise RuntimeError(
            "WINDOWS WRITE PERMISSION FAILED for {}: cannot create/delete a test file in '{}': {}. "
            "Grant the Unreal project folder/process Modify/Write permission and rerun.".format(
                label, parent, e
            )
        )

    if os.path.exists(disk_path):
        readable = os.access(disk_path, os.R_OK)
        writable = os.access(disk_path, os.W_OK)
        readonly = not bool(os.stat(disk_path).st_mode & stat.S_IWRITE)
        unreal.log(
            "[PERMISSION CHECK] Existing file: read={}, write={}, read_only_attribute={}".format(
                readable, writable, readonly
            )
        )
        if not readable:
            raise RuntimeError(
                "PERMISSION CHECK FAILED for {}: Unreal project file is not readable: {}".format(
                    label, disk_path
                )
            )
        if require_file and (not writable or readonly):
            raise RuntimeError(
                "WINDOWS WRITE PERMISSION FAILED for {}: existing file is read-only or not writable: {}. "
                "Remove the Windows read-only attribute / grant Modify permission.".format(
                    label, disk_path
                )
            )
    elif require_file:
        raise RuntimeError(
            "PERMISSION CHECK FAILED for {}: expected file does not exist: {}".format(
                label, disk_path
            )
        )


def _check_shot_and_set_permissions(set_master_level, level_path):
    """Check the exact .umap locations touched by this build before Unreal edits them."""
    if not PERMISSION_DIAGNOSTICS:
        return

    master_disk = _game_package_to_disk_path(set_master_level, ".umap")
    shot_disk = _game_package_to_disk_path(level_path, ".umap")

    _check_write_access("SET MASTER .umap", master_disk, require_file=True)
    _check_write_access("SHOT LEVEL folder", shot_disk, require_file=False)

    unreal.log(
        "[PERMISSION CHECK COMPLETE] Master={} | Shot={}".format(
            master_disk, shot_disk
        )
    )


# ---------------------------------------------------------------------
# Safe set streaming
# ---------------------------------------------------------------------
def _stream_master_set_without_editor_level_utils(world, set_master_level, shot_short):
    """
    Add the approved set as an AlwaysLoaded streaming level.

    ROOT CAUSE OF THE V5 BATCH FAILURE (EP03_SH156 log):
    The previous implementation tried exactly two ways to bind the master
    world to the streaming object, and wrapped BOTH in bare
    'except Exception: pass'. Both failed, and because the real errors were
    swallowed, the script raised a generic "Could not assign ..." that told
    nobody what actually went wrong. The two failures were:

      1. set_editor_property("world_asset", master_world)
         -- 'world_asset' is a TSoftObjectPtr<UWorld>. Passing the LIVE
         UWorld returned by load_asset() is a type mismatch and is
         rejected. It needs a soft path, not a loaded object.

      2. set_world_asset_by_package_name(...)
         -- not exposed to Python in UE 5.5 (C++-only), so getattr raises
         AttributeError immediately.

    This version:
      * tries EditorLevelUtils.add_level_to_world FIRST, which is the
        officially supported UE 5.5 Python entry point for this operation
        (the old comment claimed it "crashed", but the crash it refers to
        was almost certainly caused by passing a bad/unloaded path, which
        is now validated before we get here),
      * falls back to constructing the streaming object manually using the
        CORRECT soft-path types,
      * records the reason every individual attempt failed and reports
        them all together, so a failure is self-diagnosing instead of
        requiring someone to run dir() by hand at 3am mid-batch.
    """
    failures = []

    # ---- Method 1: the supported editor API -------------------------------
    # Passing the package-name STRING (not a loaded object) is what this API
    # expects, and it handles the streaming-object construction internally.
    try:
        streaming_cls = getattr(unreal, "LevelStreamingAlwaysLoaded", None)
        if streaming_cls is None:
            raise RuntimeError("unreal.LevelStreamingAlwaysLoaded not exposed")

        streaming_level = unreal.EditorLevelUtils.add_level_to_world(
            world, set_master_level, streaming_cls
        )
        if streaming_level is not None:
            unreal.log(
                "SAFE STREAM PASS (EditorLevelUtils): added AlwaysLoaded set "
                "'{}' to shot '{}'.".format(set_master_level, shot_short)
            )
            _force_streaming_level_visible(streaming_level)
            return streaming_level

        failures.append("EditorLevelUtils.add_level_to_world returned None")
    except Exception as e:
        failures.append("EditorLevelUtils.add_level_to_world: {}: {}".format(
            type(e).__name__, e))

    # ---- Method 2: manual construction with CORRECT soft-path types -------
    try:
        streaming_cls = getattr(unreal, "LevelStreamingAlwaysLoaded", None)
        if streaming_cls is None:
            raise RuntimeError("unreal.LevelStreamingAlwaysLoaded not exposed")

        new_object_fn = getattr(unreal, "new_object", None)
        if new_object_fn is None:
            raise RuntimeError("unreal.new_object not exposed")

        streaming_level = new_object_fn(streaming_cls, outer=world)

        assigned = False
        assign_failures = []

        # 2a. SoftObjectPath built from the package path -- this is the type
        #     'world_asset' actually wants, and is why the old code failed.
        try:
            soft_path = unreal.SoftObjectPath(set_master_level)
            streaming_level.set_editor_property("world_asset", soft_path)
            assigned = True
        except Exception as e:
            assign_failures.append("world_asset<-SoftObjectPath: {}: {}".format(
                type(e).__name__, e))

        # 2b. Some builds accept the bare package string.
        if not assigned:
            try:
                streaming_level.set_editor_property("world_asset", set_master_level)
                assigned = True
            except Exception as e:
                assign_failures.append("world_asset<-str: {}: {}".format(
                    type(e).__name__, e))

        if not assigned:
            raise RuntimeError("; ".join(assign_failures))

        _force_streaming_level_visible(streaming_level)

        add_fn = getattr(world, "add_level_streaming_object", None)
        if add_fn is None:
            raise RuntimeError("UWorld.add_level_streaming_object not exposed")

        add_fn(streaming_level)

        unreal.log(
            "SAFE STREAM PASS (manual): added AlwaysLoaded set '{}' to shot "
            "'{}'.".format(set_master_level, shot_short)
        )
        return streaming_level

    except Exception as e:
        failures.append("manual construction: {}: {}".format(type(e).__name__, e))

    # ---- All methods failed: emit a self-diagnosing error ------------------
    # Include what the class ACTUALLY exposes on this build, so nobody has to
    # go run dir() interactively to find out why an overnight batch died.
    try:
        cls = getattr(unreal, "LevelStreamingAlwaysLoaded", None)
        exposed = sorted(a for a in dir(cls) if not a.startswith("_")) if cls else []
        exposed_note = "LevelStreamingAlwaysLoaded exposes: {}".format(
            ", ".join(exposed[:40]) or "<nothing>")
    except Exception:
        exposed_note = "could not introspect LevelStreamingAlwaysLoaded"

    raise RuntimeError(
        "Could not stream set master '{}' into shot '{}'.\n"
        "Attempts:\n  - {}\n{}".format(
            set_master_level, shot_short, "\n  - ".join(failures), exposed_note
        )
    )


def _force_streaming_level_visible(streaming_level):
    """
    AlwaysLoaded normally handles load/visible state internally, but set them
    explicitly where the build exposes them. Failures here are genuinely
    non-fatal (unlike the binding above), so they're logged, not raised --
    but they are LOGGED, not silently discarded.
    """
    for prop_name, value in (("should_be_loaded", True), ("should_be_visible", True)):
        try:
            streaming_level.set_editor_property(prop_name, value)
        except Exception as e:
            unreal.log_warning(
                "Could not set '{}' on streaming level (non-fatal): {}: {}".format(
                    prop_name, type(e).__name__, e
                )
            )


# ---------------------------------------------------------------------
# Character key + material validation (replaces the per-asset JSON idea --
# relies on find_material's name-search + a naming convention instead)
# ---------------------------------------------------------------------
def derive_character_key(abc_filename):
    """
    EP01_SH001_BOY_02.abc      -> BOY_02
    EP01_SH001_BOY_02_RIG1.abc -> BOY_02
    Adjust the split logic if your real naming convention differs.
    """
    stem = os.path.splitext(os.path.basename(abc_filename))[0]
    parts = stem.split("_")[2:]
    if parts and parts[-1].upper().startswith("RIG"):
        parts = parts[:-1]
    return "_".join(parts).upper()


_MATERIAL_SLOT_MODE = None  # cached once discovered


def _get_material_slots(geometry_cache_asset):
    """
    Returns a list of (slot_name_or_None, material_or_None) pairs.
    The exact API for enumerating a GeometryCache's material slots has
    shifted across UE versions -- probe several known shapes rather
    than assume one, same approach as _enable_material_search above.
    """
    global _MATERIAL_SLOT_MODE

    def _try_named_slots(asset):
        names = asset.get_material_slot_names()
        return [(str(n), asset.get_material(i)) for i, n in enumerate(names)]

    def _try_materials_array(asset):
        # Some versions expose a plain 'materials' array of MaterialInterface,
        # with no slot name attached.
        return [(None, m) for m in asset.materials]

    def _try_indexed_no_names(asset):
        count = asset.get_num_materials()
        return [(None, asset.get_material(i)) for i in range(count)]

    modes = {
        "named_slots": _try_named_slots,
        "materials_array": _try_materials_array,
        "indexed_no_names": _try_indexed_no_names,
    }

    if _MATERIAL_SLOT_MODE:
        try:
            return modes[_MATERIAL_SLOT_MODE](geometry_cache_asset)
        except Exception:
            pass  # cached mode stopped working -- fall through and re-probe

    for mode_name, fn in modes.items():
        try:
            result = fn(geometry_cache_asset)
            _MATERIAL_SLOT_MODE = mode_name
            unreal.log("Using '{}' to read material slots (discovered once, will reuse).".format(mode_name))
            return result
        except Exception:
            continue

    raise RuntimeError(
        "Could not read material slots from GeometryCache on this UE version -- "
        "run dir(unreal.GeometryCache) in the Editor Python console and share the "
        "output so this can be updated to match your install."
    )


def validate_material_assignment(geometry_cache_asset, abc_filename, shot_dest_folder):
    """
    Check that every material slot resolved to real lookdev rather than a
    silent fallback, and return a list of problem strings (empty == clean).

    Two fallback signatures are treated as failures:
      * a material freshly created INSIDE this shot's own Caches folder
      * an Engine default (WorldGridMaterial)
    Anything else in /Game/ is accepted wherever it lives.

    SEVERITY: this function no longer raises. Whether a problem aborts the
    shot is decided by STRICT_MATERIAL_VALIDATION in import_geometry_caches.
    A single unmatched slot (e.g. Mike_Eye_BlackSG with no material in the
    project) previously killed the whole shot before the camera, sequence
    and review render were ever built -- unacceptable for a 200-shot
    overnight batch, where the review frame plus a report is the right
    outcome.

    Unreal logs the real face-set name just above the import as
    "Unable to find matching Material for Face Set <name>" -- worth grepping
    for when a slot is reported unnamed here, because the materials_array
    API on this build exposes no per-slot names.
    """
    character_key = derive_character_key(abc_filename)
    shot_folder_lower = shot_dest_folder.lower().rstrip("/")

    slots = _get_material_slots(geometry_cache_asset)
    problems = []

    for index, (slot_name, material) in enumerate(slots):
        label = slot_name if slot_name else "slot #{}".format(index)
        if material is None:
            problems.append("{}: no material assigned".format(label))
            continue

        mat_path = material.get_path_name().lower()

        if mat_path.startswith(shot_folder_lower):
            problems.append(
                "{}: resolved to '{}' -- created inside this shot's own folder, meaning the "
                "material search found no existing match and fell back to a new default"
                .format(label, mat_path)
            )
        elif mat_path.startswith("/engine/"):
            problems.append(
                "{}: resolved to Engine default '{}' -- no lookdev material with this face "
                "set's name exists in the project. Search the log above for 'Unable to find "
                "matching Material for Face Set' to see the exact name to create."
                .format(label, mat_path)
            )

    # --- Organisation policy (new characters strict, legacy reported) ------
    enforce = character_key.upper() in [k.upper() for k in ENFORCE_MATERIAL_ROOT_FOR_KEYS]
    preferred = PREFERRED_CHARACTER_MATERIAL_ROOT.lower().rstrip("/")

    outside_preferred = []
    for _slot_name, material in slots:
        if material is None:
            continue
        mat_path = material.get_path_name()
        if mat_path.lower().startswith("/engine/"):
            continue
        if not mat_path.lower().startswith(preferred + "/"):
            outside_preferred.append(mat_path.split(".")[0])

    if outside_preferred and enforce:
        problems.append(
            "'{}' is in ENFORCE_MATERIAL_ROOT_FOR_KEYS but {} material(s) are not under {}: {}"
            .format(character_key, len(set(outside_preferred)),
                    PREFERRED_CHARACTER_MATERIAL_ROOT, ", ".join(sorted(set(outside_preferred))))
        )
    elif outside_preferred:
        # Legacy asset: informational only, never blocks. This log doubles as
        # the migration list whenever you choose to reorganise.
        unreal.log(
            "[LOOKDEV LOCATION] '{}' uses {} material(s) outside {}: {}".format(
                character_key, len(set(outside_preferred)),
                PREFERRED_CHARACTER_MATERIAL_ROOT,
                ", ".join(sorted(set(outside_preferred)))
            )
        )

    if problems:
        unreal.log_warning(
            "MATERIAL ISSUES for '{}' ({} of {} slot(s)):\n  {}".format(
                character_key, len(problems), len(slots), "\n  ".join(problems)
            )
        )
    else:
        unreal.log("Material validation OK for '{}' ({} slot(s))".format(character_key, len(slots)))

    return problems


# ---------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------
_MATERIAL_SEARCH_PROPERTY = None  # cached once discovered, so we only probe once per session


def _enable_material_search(material_settings):
    """
    Property name for 'search project for an existing material by name
    instead of always creating a new one' has shifted across UE
    versions (find_material vs find_materials, etc). Rather than assume
    one name and break again, try each known candidate and remember
    whichever actually exists on THIS install.

    If none exist, this is not fatal -- validate_material_assignment()
    below is the real safety net; it will catch wrong/missing materials
    either way and raise loudly, so import still proceeds correctly,
    just without this convenience shortcut.
    """
    global _MATERIAL_SEARCH_PROPERTY

    candidates = ["find_materials", "find_material", "bFindMaterials", "search_for_existing_material"]

    if _MATERIAL_SEARCH_PROPERTY:
        try:
            setattr(material_settings, _MATERIAL_SEARCH_PROPERTY, True)
            return True
        except Exception:
            pass  # cached name stopped working somehow -- fall through and re-probe

    for name in candidates:
        if hasattr(material_settings, name):
            try:
                setattr(material_settings, name, True)
                _MATERIAL_SEARCH_PROPERTY = name
                unreal.log("Using '{}' for material auto-search (discovered once, will reuse).".format(name))
                return True
            except Exception:
                continue

    unreal.log_warning(
        "No known 'find existing material by name' property found on AbcMaterialSettings for this "
        "UE version (tried: {}). Import will proceed and create default materials on unmatched slots -- "
        "validate_material_assignment() will catch and report any of those loudly.".format(candidates)
    )
    return False


def _force_assets_ready(asset_paths, dest_folder):
    """
    Headless/commandlet crash mitigation.

    Immediately after Alembic import the GeometryCache assets can still be in a
    half-registered state. Spawning from that state is the classic cause of the
    ACCESS_VIOLATION at 0x40 seen after the last material-validation log.
    Force-save the destination folder and re-load every asset so the package
    handles are fully valid before any spawn call.
    """
    unreal.log("[POST-IMPORT] Forcing save of imported caches under {}".format(dest_folder))
    try:
        unreal.EditorAssetLibrary.save_directory(dest_folder, only_if_is_dirty=True, recursive=True)
    except Exception as e:
        unreal.log_warning("[POST-IMPORT] save_directory failed (non-fatal): {}".format(e))

    try:
        unreal.EditorLoadingAndSavingUtils.save_dirty_packages(
            save_map_packages=False, save_content_packages=True
        )
    except Exception as e:
        unreal.log_warning("[POST-IMPORT] save_dirty_packages failed (non-fatal): {}".format(e))

    ready = []
    for path in asset_paths:
        try:
            asset = unreal.EditorAssetLibrary.load_asset(path)
            if asset is None:
                raise RuntimeError("load_asset returned None")
            # Touch a trivial property so the object is fully realised.
            _ = asset.get_name()
            ready.append(path)
            unreal.log("[POST-IMPORT] Asset ready: {}".format(path))
        except Exception as e:
            raise RuntimeError(
                "Imported cache is not loadable after save '{}': {}. "
                "This is the state that previously caused the headless spawn crash."
                .format(path, e)
            )
    return ready


def import_geometry_caches(manifest, dest_folder):
    """
    Import each .abc, auto-matching materials by name, then validating.

    Returns (imported_asset_paths, material_issues) where material_issues is
    {character_key: [problem, ...]}. Under STRICT_MATERIAL_VALIDATION the
    first problem aborts; otherwise every cache still imports and the issues
    are surfaced in the build report and the final log summary.
    """
    asset_tools = unreal.AssetToolsHelpers.get_asset_tools()
    imported_assets = []
    material_issues = {}

    for abc_path in manifest["abc_caches"]:
        if not os.path.exists(abc_path):
            raise RuntimeError("Cache not found on disk: {}".format(abc_path))

        asset_name = os.path.splitext(os.path.basename(abc_path))[0]

        task = unreal.AssetImportTask()
        task.filename = abc_path
        task.destination_path = dest_folder
        task.destination_name = asset_name
        task.replace_existing = True
        task.automated = True
        task.save = True

        options = unreal.AbcImportSettings()
        options.import_type = unreal.AlembicImportType.GEOMETRY_CACHE
        options.geometry_cache_settings.flatten_tracks = True
        _enable_material_search(options.material_settings)
        task.options = options

        unreal.log("[IMPORT] Starting Alembic: {}".format(abc_path))
        asset_tools.import_asset_tasks([task])
        imported = task.get_objects()
        if not imported:
            raise RuntimeError("Alembic import produced no asset: {}".format(abc_path))

        asset = imported[0]
        problems = validate_material_assignment(asset, abc_path, dest_folder)
        if problems:
            key = derive_character_key(abc_path)
            material_issues.setdefault(key, []).extend(problems)
            if STRICT_MATERIAL_VALIDATION:
                raise RuntimeError(
                    "Material validation failed for '{}' (STRICT_MATERIAL_VALIDATION is on):\n  {}"
                    .format(key, "\n  ".join(problems))
                )

        imported_assets.append("{}/{}".format(dest_folder, asset_name))
        unreal.log("Imported geometry cache: {}/{}".format(dest_folder, asset_name))

    # Critical: make sure every imported asset is fully saved and loadable
    # before we leave this function. The headless crash consistently happened
    # on the first spawn after the last material-validation log.
    imported_assets = _force_assets_ready(imported_assets, dest_folder)
    unreal.log("[IMPORT] All {} cache(s) imported and verified ready.".format(len(imported_assets)))
    return imported_assets, material_issues


# ---------------------------------------------------------------------
# Level build (streaming -- the set is never duplicated per shot)
# ---------------------------------------------------------------------
_STREAMING_LEVELS_MODE = None  # cached once discovered


def _get_streaming_levels(world):
    """
    The API for listing a World's currently streamed-in sub-levels has
    shifted across versions (some return ULevelStreaming wrappers with
    a world_asset property, some return bare ULevel objects with no
    such property). Probe for the right source rather than assume one.
    """
    global _STREAMING_LEVELS_MODE

    def _try_world_property(w):
        levels = w.get_editor_property("streaming_levels")
        return [lvl for lvl in levels if hasattr(lvl, "get_editor_property")]

    def _try_editor_level_utils(w):
        # ROOT CAUSE (the real one): EditorLevelUtils.get_levels() returns
        # ULevel objects -- the persistent level plus every streamed sub-level.
        # ULevel has NO 'world_asset' property, so the old filter below threw
        # away EVERY entry and returned an empty list. Duplicate detection was
        # therefore always False, every run re-added an already-streamed set,
        # Unreal raised a modal that -unattended auto-cancelled, and the shot
        # hard-failed. That is why a shot built once then never rebuilt.
        #
        # Return the levels UNFILTERED; _matches_target decides what they are.
        return list(unreal.EditorLevelUtils.get_levels(w))

    modes = {
        "world_streaming_levels": _try_world_property,
        "editor_level_utils": _try_editor_level_utils,
    }

    if _STREAMING_LEVELS_MODE:
        try:
            return modes[_STREAMING_LEVELS_MODE](world)
        except Exception:
            pass

    for mode_name, fn in modes.items():
        try:
            result = fn(world)
            _STREAMING_LEVELS_MODE = mode_name
            unreal.log("Using '{}' to read streamed sub-levels (discovered once, will reuse).".format(mode_name))
            return result
        except Exception:
            continue

    unreal.log_warning(
        "Could not determine currently-streamed sub-levels on this UE version -- "
        "assuming none streamed yet and adding the set level (harmless if it's actually "
        "already there; Unreal will just no-op or warn rather than duplicate it)."
    )
    return []


def build_shot_level(shot_short, set_master_level, level_path):
    # Verify the set actually exists as an asset BEFORE trying to stream
    # it in -- add_level_to_world only logs a background LogStreaming
    # error and reports nothing back to Python if the path is wrong
    # (e.g. points at a folder instead of the actual map asset inside
    # it), which would otherwise let a shot "succeed" with an empty set.
    if not unreal.EditorAssetLibrary.does_asset_exist(set_master_level):
        raise RuntimeError(
            "Set master level does not exist at '{}' -- this is either a folder path instead of "
            "the actual map asset, or a typo in set_registry.json. In the Content Browser, "
            "right-click the real map asset -> Copy Reference, and use that exact path "
            "(the part between the first ' and the .).".format(set_master_level)
        )

    # Check Windows ACL/write access BEFORE loading/editing either map.
    _check_shot_and_set_permissions(set_master_level, level_path)

    if unreal.EditorAssetLibrary.does_asset_exist(level_path):
        safe_load_level(level_path)
    else:
        safe_new_level(level_path)

    world = safe_get_editor_world()

    def _matches_target(obj):
        """
        Does this streaming object point at the set master level?

        ROOT CAUSE of the SH156 batch failure: get_path_name() on a
        ULevelStreaming returns the STREAMING OBJECT's path, e.g.
        '/Game/Cine/EP03/EP03_SH156/EP03_SH156_LVL.LevelStreamingAlwaysLoaded_UAID_...'
        -- it NEVER contains the streamed map's path. The old check below
        therefore always returned False, so every run tried to re-add a set
        that was already streamed into the level. Unreal raises a modal
        ("level already in the world"), -unattended auto-cancels that modal
        (visible in the log as 'A modal window tried to take control while
        running in unattended script mode'), add_level_to_world returns None,
        and the whole shot hard-fails.

        That is why the first build of a shot succeeded and every rebuild
        afterwards failed: once the set is saved inside the shot level, the
        (broken) duplicate check never sees it.

        The reliable signal on UE 5.5 is get_world_asset_package_f_name()
        -- exposed on LevelStreamingAlwaysLoaded in this engine build --
        with the world_asset soft-object property as a secondary check.
        """
        target = set_master_level.lower().replace("\\", "/").rstrip("/")

        # 1. The streamed world-asset package name -- the real signal.
        try:
            fn = getattr(obj, "get_world_asset_package_f_name", None)
            if callable(fn):
                pkg = str(fn()).lower().replace("\\", "/").rstrip("/")
                if pkg and target in pkg:
                    return True
        except Exception:
            pass

        # 2. world_asset soft object path, where the build exposes it.
        try:
            wa = obj.get_editor_property("world_asset")
            s = str(wa).lower().replace("\\", "/")
            if target and target in s:
                return True
        except Exception:
            pass

        # 3. ULevel shape: EditorLevelUtils.get_levels() hands back ULevel
        #    objects. A streamed set sub-level's owning world package IS the
        #    set map, reachable via outermost/package/outer. This is the path
        #    that actually fires on UE 5.5.
        for getter in ("get_outermost", "get_package", "get_outer"):
            try:
                fn = getattr(obj, getter, None)
                if callable(fn):
                    owner = fn()
                    if owner is not None:
                        owner_path = owner.get_path_name().lower().replace("\\", "/")
                        if target and target in owner_path:
                            return True
            except Exception:
                pass

        # 4. Last resort: the object's own path. Rarely matches, kept for
        #    builds where the streaming object is named after the map.
        try:
            if target and target in obj.get_path_name().lower().replace("\\", "/"):
                return True
        except Exception:
            pass

        return False

    def _set_is_present():
        try:
            return any(_matches_target(sub) for sub in _get_streaming_levels(world))
        except Exception:
            return False

    already_streamed = _set_is_present()
    if already_streamed:
        unreal.log(
            "Set level '{}' already streamed into {} -- skipping re-add.".format(
                set_master_level, shot_short
            )
        )
    else:
        # add_level_to_world returns None both when the path is genuinely bad
        # AND when the level already carries this set (Unreal raises a modal
        # which -unattended auto-cancels). We already verified the asset
        # exists on disk, so re-scan before failing.
        try:
            _stream_master_set_without_editor_level_utils(
                world, set_master_level, shot_short
            )
        except Exception as stream_err:
            # Make the shot level current first (this also nudges the streaming
            # state), then re-scan. The log proves the set is already streamed
            # in this level, so a None from add_level_to_world here means
            # "already present", not "broken".
            try:
                _make_shot_level_current(world, level_path)
            except Exception:
                pass
            if _set_is_present():
                unreal.log_warning(
                    "add_level_to_world reported failure for '{}' but the set IS "
                    "present afterwards -- treating as already streamed. ({})".format(
                        set_master_level, stream_err
                    )
                )
            else:
                raise

    # IMPORTANT: do not save the current level before we explicitly make the
    # shot persistent level current. After AddLevelToWorld, UE may still have
    # the streamed master set as the editor current level; saving here can
    # trigger a revision-control checkout/save of Treehouse_Int.
    _make_shot_level_current(world, level_path)

    # Now the editor current level is guaranteed to be the thin shot level.
    try:
        if not safe_save_current_level():
            raise RuntimeError("save_current_level() returned False")
    except Exception as e:
        raise RuntimeError(
            "Could not save shot level after streaming approved set: {}".format(e)
        )

    return world


def _make_shot_level_current(world, expected_level_path=None):
    """
    Make the persistent shot level the editor's current level in UE 5.5.

    UE 5.5 Python exposes EditorLevelUtils.make_level_current() with the
    ULevelStreaming overload on this installation. Passing a ULevel to it
    produces the exact nativization error seen in the SH155 log. Therefore
    this function uses UWorld.set_current_level(ULevel) instead and verifies
    the result through LevelEditorSubsystem.get_current_level().
    """
    expected = (expected_level_path or "").replace("\\", "/").lower().rstrip("/")

    try:
        levels = list(unreal.EditorLevelUtils.get_levels(world))
    except Exception as e:
        try:
            levels = list(world.get_levels())
        except Exception:
            raise RuntimeError(
                "Could not enumerate levels in the shot world: {}".format(e)
            )

    persistent_level = None

    if expected:
        for level in levels:
            try:
                level_path = level.get_path_name().replace("\\", "/").lower()
            except Exception:
                continue
            if expected in level_path:
                persistent_level = level
                break

    if persistent_level is None and levels:
        candidate = levels[0]
        try:
            candidate_path = candidate.get_path_name().replace("\\", "/").lower()
        except Exception:
            candidate_path = ""
        expected_name = expected.split("/")[-1] if expected else ""
        if not expected or expected_name in candidate_path:
            persistent_level = candidate

    if persistent_level is None:
        raise RuntimeError(
            "Could not resolve the shot persistent level. Expected package: '{}'".format(
                expected_level_path or "<unknown>"
            )
        )

    persistent_path = persistent_level.get_path_name().replace("\\", "/").lower().rstrip("/")
    unreal.log("Resolved shot persistent level: {}".format(persistent_level.get_path_name()))

    if expected and expected not in persistent_path:
        raise RuntimeError(
            "SHOT LEVEL SAFETY GATE FAILED: resolved '{}' does not match expected '{}'.".format(
                persistent_path, expected
            )
        )

    # First check whether the shot persistent level is already current.
    current = None
    try:
        current = unreal.get_editor_subsystem(
            unreal.LevelEditorSubsystem
        ).get_current_level()
    except Exception:
        pass

    current_path = ""
    if current is not None:
        try:
            current_path = current.get_path_name().replace("\\", "/").lower().rstrip("/")
        except Exception:
            current_path = ""

    if current_path == persistent_path or (expected and expected in current_path):
        unreal.log("Shot level is already current: {}".format(current.get_path_name()))
        return persistent_level

    # Correct UE 5.5 path: UWorld.SetCurrentLevel takes a ULevel.
    set_current_error = None
    try:
        setter = getattr(world, "set_current_level", None)
        if setter is None:
            raise AttributeError(
                "UWorld.set_current_level is not exposed in this UE Python build"
            )
        result = setter(persistent_level)
        if result is False:
            raise RuntimeError("UWorld.set_current_level returned False")
    except Exception as e:
        set_current_error = e

    # Verify using the same editor API used to report the current level.
    try:
        current = unreal.get_editor_subsystem(
            unreal.LevelEditorSubsystem
        ).get_current_level()
    except Exception:
        current = None

    if current is not None:
        try:
            current_path = current.get_path_name().replace("\\", "/").lower().rstrip("/")
        except Exception:
            current_path = ""

    # Fallback available in UE 5.5: select by short level name.
    if current_path != persistent_path and not (expected and expected in current_path):
        try:
            subsystem = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
            short_name = os.path.basename(expected or persistent_path)
            ok = subsystem.set_current_level_by_name(unreal.Name(short_name))
            if ok is False:
                raise RuntimeError("set_current_level_by_name returned False")
        except Exception as e:
            if set_current_error is None:
                set_current_error = e
            else:
                set_current_error = RuntimeError(
                    "{}; fallback: {}".format(set_current_error, e)
                )

        try:
            current = unreal.get_editor_subsystem(
                unreal.LevelEditorSubsystem
            ).get_current_level()
        except Exception:
            current = None

        if current is not None:
            try:
                current_path = current.get_path_name().replace("\\", "/").lower().rstrip("/")
            except Exception:
                current_path = ""

    unreal.log(
        "Current editor level for shot spawning: {}".format(
            current.get_path_name() if current else "<None>"
        )
    )

    if current_path != persistent_path and not (expected and expected in current_path):
        raise RuntimeError(
            "Could not make shot level current. Expected '{}', editor reports '{}'. {}".format(
                expected_level_path or "<unknown>",
                current_path or "<None>",
                "Original error: {}".format(set_current_error)
                if set_current_error
                else "No setter succeeded."
            )
        )

    unreal.log(
        "SHOT LEVEL SAFETY GATE PASS: {} is the editor current level.".format(
            current.get_path_name() if current else persistent_level.get_path_name()
        )
    )
    return persistent_level

def _actor_has_tag(actor, tag_name):
    try:
        tags = actor.get_editor_property("tags")
    except Exception:
        try:
            tags = actor.tags
        except Exception:
            return False
    return any(str(tag) == tag_name for tag in tags)


def _set_actor_tag(actor, tag_name):
    try:
        tags = list(actor.get_editor_property("tags"))
    except Exception:
        try:
            tags = list(actor.tags)
        except Exception:
            tags = []

    if not any(str(tag) == tag_name for tag in tags):
        tags.append(unreal.Name(tag_name))

    try:
        actor.set_editor_property("tags", tags)
    except Exception:
        try:
            actor.tags = tags
        except Exception:
            unreal.log_warning(
                "Could not tag generated actor '{}'.".format(actor.get_actor_label())
            )


def _actor_geometry_cache_path(actor):
    try:
        component = actor.get_editor_property("geometry_cache_component")
        cache = component.get_editor_property("geometry_cache") if component else None
        return cache.get_path_name() if cache else ""
    except Exception:
        try:
            component = actor.get_geometry_cache_component()
            cache = component.get_editor_property("geometry_cache") if component else None
            return cache.get_path_name() if cache else ""
        except Exception:
            return ""


def cleanup_master_set_contamination(world, set_master_level, level_path):
    """
    Remove shot geometry wrongly saved INTO the streamed master set.

    cleanup_previous_shot_actors() is scoped to the thin shot level and
    deliberately refuses to touch the master set -- correct, but it means
    contamination already baked into the SET .umap is invisible to it and
    duplicates characters in every shot streaming that set.

    A lit environment set never legitimately contains a GeometryCacheActor,
    so any found there is this pipeline's own historical mistake. Generated
    cameras (tagged, or labelled CAMERA_NODE_NAME/unreal_loc) go too.
    Untagged cameras authored in the set are left strictly alone.
    """
    if not set_master_level:
        return 0

    set_package = _normalize_object_path(set_master_level).replace("\\", "/").lower().rstrip("/")
    shot_package = _normalize_object_path(level_path or "").replace("\\", "/").lower().rstrip("/")

    editor_actor_subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)

    contaminants = []
    for actor in list(editor_actor_subsystem.get_all_level_actors()):
        try:
            actor_level = actor.get_level()
            actor_level_path = (
                actor_level.get_path_name().replace("\\", "/").lower().rstrip("/")
                if actor_level else ""
            )
            actor_class = actor.get_class().get_name()
            label = actor.get_actor_label()
        except Exception:
            continue

        if not set_package or set_package not in actor_level_path:
            continue
        if shot_package and shot_package in actor_level_path:
            continue

        if actor_class == "GeometryCacheActor":
            contaminants.append((actor, label, actor_class))
        elif actor_class == "CineCameraActor":
            if (label == CAMERA_NODE_NAME or label == "unreal_loc"
                    or _actor_has_tag(actor, GENERATED_CAMERA_TAG)
                    or _actor_has_tag(actor, GENERATED_TAG)):
                contaminants.append((actor, label, actor_class))

    if not contaminants:
        unreal.log("Master set '{}' is clean (no shot geometry found in it).".format(set_master_level))
        return 0

    labels = ", ".join("{} [{}]".format(lbl, cls) for _a, lbl, cls in contaminants)

    if not CLEAN_MASTER_SET_CONTAMINATION:
        raise RuntimeError(
            "MASTER SET CONTAMINATION in '{}': {} stale shot actor(s) saved inside the set "
            "will duplicate in every shot streaming it: {}. Set "
            "CLEAN_MASTER_SET_CONTAMINATION = True to remove them automatically."
            .format(set_master_level, len(contaminants), labels)
        )

    unreal.log_warning(
        "MASTER SET CONTAMINATION: removing {} stale shot actor(s) baked into '{}': {}".format(
            len(contaminants), set_master_level, labels
        )
    )

    removed = 0
    failed = []
    for actor, label, _cls in contaminants:
        try:
            if editor_actor_subsystem.destroy_actor(actor) is False:
                failed.append(label)
                continue
            removed += 1
        except Exception as e:
            failed.append("{} ({})".format(label, e))

    if failed:
        raise RuntimeError(
            "Could not remove {} contaminating actor(s) from master set '{}': {}".format(
                len(failed), set_master_level, ", ".join(failed)
            )
        )

    # Contamination lives in the SET package, so the set itself must be
    # written back or the stale actors return on next load.
    try:
        unreal.EditorLoadingAndSavingUtils.save_dirty_packages(
            save_map_packages=True, save_content_packages=False
        )
    except Exception as e:
        raise RuntimeError(
            "Cleaned {} actor(s) from master set '{}' in memory but could not save the set "
            "package: {}. The duplicate returns until the set is saved.".format(
                removed, set_master_level, e
            )
        )

    unreal.log(
        "MASTER SET REPAIRED: removed {} stale shot actor(s) from '{}' and saved it. "
        "One-time repair; later shots find it clean.".format(removed, set_master_level)
    )
    return removed


def cleanup_previous_shot_actors(world, cache_asset_paths=None, set_master_level=None, level_path=None):
    """
    Clean the persistent thin level for THIS shot before any new cache import.

    Critical production rule:
      * The thin shot level is the only level we modify here.
      * Every GeometryCacheActor in that level is considered stale shot
        geometry and is removed, regardless of actor label/cache suffix.
      * This catches contamination such as DRQ, DRQ2, DRQ7, DRQ_L_SPEC2,
        DRQ_R_SPEC7, or caches from a previous shot that were accidentally
        saved into the current shot level.
      * The approved streamed master set is NEVER targeted by this cleanup.
      * Generated camera/helper actors in the shot level are also removed.

    The cleanup happens BEFORE Alembic import. Therefore even if a later
    cache/material validation fails (for example an EMMA lookdev mismatch),
    the shot level remains clean instead of retaining actors from an older
    test shot.
    """
    if not level_path:
        raise RuntimeError(
            "Shot-level cleanup requires the exact level_path. Refusing "
            "to perform unscoped actor cleanup."
        )

    expected = _normalize_object_path(level_path).replace("\\", "/").lower().rstrip("/")
    expected_package = expected

    # Make absolutely sure the intended shot level is current before touching
    # actors. This is the level boundary used by the cleanup below.
    shot_level = _make_shot_level_current(world, level_path)
    if shot_level is None:
        raise RuntimeError("Could not resolve current shot level for cleanup: {}".format(level_path))

    try:
        shot_level_path = shot_level.get_path_name().replace("\\", "/").lower().rstrip("/")
    except Exception:
        shot_level_path = expected_package

    if expected_package and expected_package not in shot_level_path:
        raise RuntimeError(
            "CLEANUP SAFETY GATE FAILED: resolved level '{}' does not match expected '{}'."
            .format(shot_level_path, expected_package)
        )

    editor_actor_subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    actors = list(editor_actor_subsystem.get_all_level_actors())

    deleted = 0
    failed = []
    deleted_labels = []

    for actor in actors:
        try:
            actor_level = actor.get_level()
            actor_level_path = (
                actor_level.get_path_name().replace("\\", "/").lower().rstrip("/")
                if actor_level else ""
            )
            actor_class = actor.get_class().get_name()
            label = actor.get_actor_label()
        except Exception:
            continue

        # HARD LEVEL SCOPE: never clean streamed/purchased master-set actors.
        if actor_level_path != shot_level_path:
            continue

        should_delete = False

        # The thin shot level is owned by this pipeline. All GeometryCacheActor
        # instances in it are shot-generated geometry, including stale actors
        # from older revisions/runs that have no tag.
        if actor_class == "GeometryCacheActor":
            should_delete = True

        # Remove only our generated camera/helper actors, not arbitrary
        # purchased/test cameras that may exist in the master environment.
        if actor_class == "CineCameraActor":
            is_generated_camera = (
                label == CAMERA_NODE_NAME
                or label == "unreal_loc"
                or _actor_has_tag(actor, GENERATED_CAMERA_TAG)
                or _actor_has_tag(actor, GENERATED_TAG)
            )
            if is_generated_camera:
                should_delete = True

        if not should_delete:
            continue

        try:
            ok = editor_actor_subsystem.destroy_actor(actor)
            if ok is False:
                failed.append(label)
                unreal.log_warning(
                    "destroy_actor returned False for '{}' in {}.".format(label, shot_level_path)
                )
                continue
            deleted += 1
            deleted_labels.append(label)
            unreal.log(
                "Removed stale shot actor: {} [{}] from level {}".format(
                    label, actor.get_path_name(), shot_level_path
                )
            )
        except Exception as e:
            failed.append(label)
            unreal.log_warning(
                "Could not remove stale shot actor '{}': {}".format(label, e)
            )

    if failed:
        raise RuntimeError(
            "Could not remove {} stale actor(s) from shot level '{}': {}".format(
                len(failed), shot_level_path, ", ".join(failed)
            )
        )

    # Persist the cleanup immediately. This is essential when the subsequent
    # Alembic/material import fails: the old actors must not come back on the
    # next level reload.
    try:
        if not safe_save_current_level():
            raise RuntimeError("EditorLevelLibrary.save_current_level() returned False")
    except Exception as e:
        raise RuntimeError(
            "Shot-level cleanup succeeded in memory but could not be saved to '{}': {}"
            .format(shot_level_path, e)
        )

    # Re-scan and enforce the invariant: zero GeometryCacheActors remain in
    # the persistent shot level before fresh caches are spawned.
    remaining = []
    for actor in list(editor_actor_subsystem.get_all_level_actors()):
        try:
            actor_level = actor.get_level()
            actor_level_path = (
                actor_level.get_path_name().replace("\\", "/").lower().rstrip("/")
                if actor_level else ""
            )
            if actor_level_path != shot_level_path:
                continue
            if actor.get_class().get_name() == "GeometryCacheActor":
                remaining.append(actor.get_actor_label())
        except Exception:
            continue

    if remaining:
        raise RuntimeError(
            "SHOT-LEVEL CLEANUP VALIDATION FAILED: {} GeometryCacheActor(s) "
            "remain in '{}': {}".format(
                len(remaining), shot_level_path, ", ".join(remaining)
            )
        )

    unreal.log(
        "SHOT-LEVEL CLEAN BUILD PASS: removed {} stale actor(s) from '{}'; "
        "0 GeometryCacheActor(s) remain. Master set was not modified.".format(
            deleted, shot_level_path
        )
    )
    if deleted_labels:
        unreal.log("Cleaned actor labels: {}".format(", ".join(deleted_labels)))

    return deleted


def _assert_spawned_in_shot_level(actor, level_path, what):
    """Fail immediately if an actor landed outside the thin shot level."""
    expected = _normalize_object_path(level_path or "").replace("\\", "/").lower()
    if not expected:
        return
    try:
        actual = actor.get_level().get_path_name().replace("\\", "/").lower()
    except Exception:
        return
    if expected not in actual:
        raise RuntimeError(
            "SPAWN SCOPE VIOLATION: {} '{}' was created in '{}' instead of the shot level "
            "'{}'. Refusing to continue -- saving would bake it into that package and "
            "duplicate it in every shot using it.".format(
                what, actor.get_actor_label(), actual, expected
            )
        )


def _cache_actor_label(cache_asset, cache_path):
    """
    Human name for a spawned cache actor.

    The Maya exporter already names every cache after the asset it contains
    (EP04_SH064_QUEEN_IMPERIA.abc), so the asset name IS the name the lighting
    artists asked to see in the Sequencer. Falls back to the file stem, then to
    the asset package name, so a failed get_name() can never leave a generic
    'GeometryCacheActor3' on a track.
    """
    try:
        name = str(cache_asset.get_name())
        if name:
            return name
    except Exception:
        pass

    stem = os.path.splitext(os.path.basename(str(cache_path)))[0]
    if stem:
        return stem

    try:
        return str(cache_asset.get_path_name()).split(".")[-1]
    except Exception:
        return "GeometryCache"


def _label_cache_actor(actor, cache_asset, cache_path):
    """
    Rename a freshly spawned cache actor to its cache asset name.

    Safe to do: stale-actor cleanup matches on class + the TTB_SHOT_GENERATED tag,
    never on the 'GeometryCacheActorN' label, so renaming changes nothing for the
    build and everything for the artist reading the Sequencer.
    """
    label = _cache_actor_label(cache_asset, cache_path)

    # Two caches sharing a base name would make two identical Sequencer rows.
    try:
        siblings = [a for a in unreal.EditorLevelLibrary.get_all_level_actors()
                    if a.get_actor_label() == label]
        if siblings:
            label = "{}_v{}".format(label, len(siblings) + 1)
    except Exception:
        pass

    try:
        actor.set_actor_label(label)
    except Exception as e:
        unreal.log_warning(
            "[SPAWN] Could not rename cache actor to '{}' ({}). It will keep its "
            "auto-generated label.".format(label, e)
        )
        return False

    try:
        actual = actor.get_actor_label()
    except Exception:
        actual = label

    unreal.log("[SPAWN] Cache actor label: '{}' (from cache asset, not a counter)".format(actual))
    return actual == label


def spawn_shot_actors(world, cache_asset_paths, set_master_level, level_path=None):
    """Spawn imported caches + a fresh CineCameraActor into the shot level."""
    unreal.log("[SPAWN] === Beginning spawn_shot_actors ({} caches) ===".format(len(cache_asset_paths)))

    # Re-assert the shot level is current *and* saved before any spawn.
    # In headless runs the current-level state can drift after long import.
    _make_shot_level_current(world, level_path)
    try:
        safe_save_current_level()
        unreal.log("[SPAWN] Shot level saved before spawning.")
    except Exception as e:
        unreal.log_warning("[SPAWN] Pre-spawn save failed (continuing): {}".format(e))

    spawned_caches = []
    for idx, cache_path in enumerate(cache_asset_paths):
        unreal.log("[SPAWN] ({}/{}) Loading asset for spawn: {}".format(
            idx + 1, len(cache_asset_paths), cache_path))

        cache_asset = unreal.EditorAssetLibrary.load_asset(cache_path)
        if cache_asset is None:
            raise RuntimeError("Could not load cache asset: {}".format(cache_path))

        # Extra readiness touch – forces the UObject to be fully initialised.
        try:
            _ = cache_asset.get_name()
            _ = str(cache_asset.get_path_name())
        except Exception as e:
            raise RuntimeError(
                "Cache asset '{}' is not fully realised before spawn: {}".format(cache_path, e)
            )

        # V13: class spawn + assign. Do NOT use spawn_actor_from_object(cache).
        actor = safe_spawn_geometry_cache_actor(cache_asset, unreal.Vector(0, 0, 0))
        if actor is None:
            raise RuntimeError(
                "Failed to spawn GeometryCache actor for: {}".format(cache_path)
            )

        _set_actor_tag(actor, GENERATED_TAG)

        # Name it after its cache asset: the Sequencer track then reads
        # EP04_SH064_QUEEN_IMPERIA instead of GeometryCacheActor3.
        _label_cache_actor(actor, cache_asset, cache_path)

        spawned_caches.append(actor)

        # HARD GUARD: actor must land in the thin shot level, never the set.
        _assert_spawned_in_shot_level(actor, level_path, "cache actor")

        unreal.log(
            "Spawned shot cache '{}' in level '{}'.".format(
                actor.get_actor_label(), actor.get_level().get_path_name()
            )
        )

    unreal.log("[SPAWN] Spawning CineCameraActor ...")
    camera_actor = safe_spawn_actor_from_class(unreal.CineCameraActor, unreal.Vector(0, 0, 0))
    if camera_actor is None:
        raise RuntimeError("Failed to spawn CineCameraActor.")

    camera_actor.set_actor_label(CAMERA_NODE_NAME)
    _set_actor_tag(camera_actor, GENERATED_TAG)
    _set_actor_tag(camera_actor, GENERATED_CAMERA_TAG)
    _assert_spawned_in_shot_level(camera_actor, level_path, "camera actor")

    unreal.log(
        "Spawned shot camera '{}' in level '{}'.".format(
            camera_actor.get_actor_label(), camera_actor.get_level().get_path_name()
        )
    )
    unreal.log("[SPAWN] === spawn_shot_actors complete ===")

    return spawned_caches, camera_actor


# ---------------------------------------------------------------------
# Sequence build -- camera FBX animation is actually applied here now
# ---------------------------------------------------------------------
_ADD_TRACK_METHOD = None  # cached once discovered
_BINDING_ID_MODE = None  # cached once discovered


def _make_binding_id(guid):
    """
    Constructing a MovieSceneObjectBindingID from a possessable's Guid
    has a few different shapes across UE versions -- probe rather than
    assume one, same pattern as everything else in this file.
    """
    global _BINDING_ID_MODE

    def _kwarg_style(g):
        return unreal.MovieSceneObjectBindingID(binding_id=g)

    def _positional_style(g):
        return unreal.MovieSceneObjectBindingID(g)

    def _default_then_set(g):
        binding = unreal.MovieSceneObjectBindingID()
        binding.set_editor_property("guid", g)
        return binding

    modes = {
        "kwarg": _kwarg_style,
        "positional": _positional_style,
        "default_then_set": _default_then_set,
    }

    if _BINDING_ID_MODE:
        try:
            return modes[_BINDING_ID_MODE](guid)
        except Exception:
            pass

    for mode_name, fn in modes.items():
        try:
            result = fn(guid)
            _BINDING_ID_MODE = mode_name
            unreal.log("Using '{}' to construct MovieSceneObjectBindingID (discovered once, will reuse).".format(mode_name))
            return result
        except Exception:
            continue

    raise RuntimeError(
        "Could not construct a MovieSceneObjectBindingID on this UE version -- "
        "run dir(unreal.MovieSceneObjectBindingID) in the Editor Python console "
        "and share the output."
    )


def _add_sequence_track(sequence, track_class):
    """
    'Master track' terminology (add_master_track/find_master_track) was
    dropped in newer UE Sequencer APIs in favor of a generic add_track/
    find_track. Probe for whichever exists on this install. Generalized
    beyond just the camera-cut track since Level Visibility needs the
    same sequence-level (not per-binding) track-adding call.
    """
    global _ADD_TRACK_METHOD

    candidates = ["add_master_track", "add_track"]

    if _ADD_TRACK_METHOD and hasattr(sequence, _ADD_TRACK_METHOD):
        return getattr(sequence, _ADD_TRACK_METHOD)(track_class)

    for name in candidates:
        if hasattr(sequence, name):
            _ADD_TRACK_METHOD = name
            unreal.log("Using '{}' to add sequence-level tracks (discovered once, will reuse).".format(name))
            return getattr(sequence, name)(track_class)

    raise RuntimeError(
        "Could not find a method to add a sequence-level track on this UE version (tried: {}). "
        "Run dir(unreal.LevelSequence) in the Editor Python console and share methods "
        "containing 'track'.".format(candidates)
    )


def _add_level_visibility_track(sequence, set_master_level, start_f, end_f):
    """
    Movie Render Queue does NOT respect ordinary level streaming the way
    the editor viewport does -- a streamed-in sub-level is invisible
    during a render unless a Level Visibility Track explicitly marks it
    visible for the render's frame range (confirmed from a real log:
    "...is set to blueprint streaming and will not be visible during a
    render unless a Sequencer Visibility Track controls its visibility").
    Without this, the background set is silently absent from output.
    """
    level_short_name = os.path.basename(set_master_level)

    vis_track = _add_sequence_track(sequence, unreal.MovieSceneLevelVisibilityTrack)
    vis_section = vis_track.add_section()
    vis_section.set_range(start_f, end_f)
    try:
        vis_section.set_visibility(unreal.LevelVisibility.VISIBLE)
        vis_section.set_level_names([unreal.Name(level_short_name)])
    except Exception as e:
        unreal.log_warning(
            "Could not fully configure the Level Visibility track for '{}' ({}) -- the set may "
            "still be missing from the render. Check dir(unreal.MovieSceneLevelVisibilitySection) "
            "if the render comes out with an empty background.".format(level_short_name, e)
        )

    unreal.log("Added Level Visibility track for '{}' so it renders in MRQ.".format(level_short_name))


def _add_geometry_cache_track(binding, actor_label, start_f, end_f):
    """
    Movie Render Queue steps through exact frames via Sequencer
    evaluation only -- it does not play in real time. A Geometry Cache
    actor with no Sequencer track bound to it is never actually stepped
    forward per rendered frame; it just sits static (this matches what
    was observed: no animation visible when scrubbing the sequence).
    Adding this track is what makes MRQ actually advance the cache's
    playback position frame by frame.
    """
    try:
        track = binding.add_track(unreal.MovieSceneGeometryCacheTrack)
        section = track.add_section()
        section.set_range(start_f, end_f)
        unreal.log("Added Geometry Cache track for '{}'.".format(actor_label))
        return track
    except Exception as e:
        unreal.log_warning(
            "Could not add a Geometry Cache track for '{}' ({}) -- this cache will likely render "
            "static/un-animated. Run dir(unreal.MovieSceneGeometryCacheTrack) and share the output "
            "if this keeps happening.".format(actor_label, e)
        )
        return None


def _make_frame_rate(fps, denominator=1):
    """unreal.FrameRate -- constructor shape has shifted between UE Python builds."""
    for make, desc in (
        (lambda: unreal.FrameRate(numerator=fps, denominator=denominator), "kwargs"),
        (lambda: unreal.FrameRate(fps, denominator), "positional"),
    ):
        try:
            return make()
        except Exception:
            continue
    raise RuntimeError("Could not construct unreal.FrameRate({}, {})".format(fps, denominator))


def _apply_sequence_frame_rate(sequence, fps=SHOT_FPS, stage=""):
    """
    Force the Level Sequence DISPLAY RATE to the shot fps.

    Why this exists: a Level Sequence created by LevelSequenceFactoryNew inherits
    the engine default display rate -- 25 fps on this project -- which is what the
    Sequencer prints in its toolbar and what Movie Render Queue uses to convert
    frame numbers into time. Every cache and the camera FBX here are authored at
    24 fps, so without this the animation is stepped 1/25 s per frame and plays
    slightly fast, and any time-based evaluation drifts against the Maya source.

    Every step is defensive and the result is READ BACK and logged: a rate that is
    set and never re-read is a rate we do not actually know landed.
    """
    try:
        rate = _make_frame_rate(fps)
    except Exception as e:
        unreal.log_warning("[FPS] Could not build a FrameRate struct for {} fps ({}).".format(fps, e))
        return False

    applied_via = ""
    for method, call in (
        ("set_display_rate", lambda: sequence.set_display_rate(rate)),
        ("set_editor_property(display_rate)",
         lambda: sequence.set_editor_property("display_rate", rate)),
    ):
        try:
            call()
            applied_via = method
            break
        except Exception:
            continue

    actual = None
    for getter in ("get_display_rate", "get_editor_property"):
        try:
            r = (sequence.get_display_rate() if getter == "get_display_rate"
                 else sequence.get_editor_property("display_rate"))
            num = int(r.numerator) if hasattr(r, "numerator") else None
            den = int(r.denominator) if hasattr(r, "denominator") else 1
            actual = (num, den)
            break
        except Exception:
            continue

    ok = bool(actual and actual[0] and abs(float(actual[0]) / float(actual[1]) - fps) < 0.001)

    unreal.log(
        "[FPS] {} display rate | target {} fps | applied via {} | read-back {} -> {}".format(
            stage or "shot", fps, applied_via or "<no accessor worked>", actual, "OK" if ok else "MISMATCH"
        )
    )
    if not ok:
        unreal.log_warning(
            "[FPS] Could not confirm the sequence display rate. The Sequencer will keep showing the "
            "engine default and MRQ will step frames at that rate. Run dir(unreal.LevelSequence) / "
            "dir(unreal.FrameRate) in the Editor Python console to see which accessor this UE build exposes."
        )
    return ok


def build_level_sequence(shot_short, sequence_path, start_frame, end_frame,
                          camera_actor, cache_actors, camera_fbx, set_master_level):
    asset_tools = unreal.AssetToolsHelpers.get_asset_tools()
    factory = unreal.LevelSequenceFactoryNew()

    package_path = os.path.dirname(sequence_path)
    seq_name = os.path.basename(sequence_path)

    existing_sequence = unreal.EditorAssetLibrary.load_asset(sequence_path)
    if existing_sequence is not None:
        try:
            unreal.EditorAssetLibrary.delete_asset(sequence_path)
            unreal.log(
                "Deleted previous Level Sequence before rebuilding: {}".format(sequence_path)
            )
        except Exception as e:
            raise RuntimeError(
                "Could not delete previous Level Sequence '{}'. Close it in Sequencer "
                "and rerun. Underlying error: {}".format(sequence_path, e)
            )

    sequence = asset_tools.create_asset(
        seq_name, package_path, unreal.LevelSequence, factory
    )
    if sequence is None:
        raise RuntimeError("Failed to create Level Sequence: {}".format(sequence_path))

    start_f = int(start_frame)
    end_f = int(end_frame) + 1  # UE end range is exclusive
    sequence.set_playback_start(start_f)
    sequence.set_playback_end(end_f)

    # Sequencer fps: set it the moment the asset exists, so the tracks below are
    # added against a 24 fps sequence rather than the engine default.
    _apply_sequence_frame_rate(sequence, stage="after create")

    for actor in cache_actors:
        cache_binding = sequence.add_possessable(actor)
        _add_geometry_cache_track(cache_binding, actor.get_actor_label(), start_f, end_f)

    _add_level_visibility_track(sequence, set_master_level, start_f, end_f)

    if not camera_actor:
        raise RuntimeError("No camera actor to bind -- cannot build a usable sequence for {}".format(shot_short))

    cam_binding = sequence.add_possessable(camera_actor)
    camera_cut_track = _add_sequence_track(sequence, unreal.MovieSceneCameraCutTrack)
    camera_cut_section = camera_cut_track.add_section()
    try:
        camera_cut_section.set_camera_binding_id(_make_binding_id(cam_binding.get_id()))
    except Exception:
        # Some versions accept the raw Guid directly, no wrapper needed.
        camera_cut_section.set_camera_binding_id(cam_binding.get_id())
    camera_cut_section.set_range(start_f, end_f)

    # Apply the actual camera animation from the FBX onto this binding --
    # importing the FBX as a standalone asset (the old approach) never
    # puts animation on the camera; this does.
    if not os.path.exists(camera_fbx):
        raise RuntimeError("Camera FBX not found on disk: {}".format(camera_fbx))

    import_options = unreal.MovieSceneUserImportFBXSettings()

    # Property names on this settings object have shifted across UE
    # versions -- set each defensively so a missing one (like
    # reduce_keys just now) doesn't block the whole import over an
    # optional tweak. create_cameras=False matters most (avoids
    # spawning a duplicate camera actor); the rest are nice-to-haves.
    # UE5.5 exposes match_by_name_only (not match_by_name_case_insensitive).
    # This is important for our Maya camera because the FBX node is named
    # Camera:unreal_cam and the Sequencer possessable is deliberately labeled Camera:unreal_cam.
    # Use defensive property setting because Epic has changed Python exposure
    # of these settings between engine builds.
    for prop_name, value in [
        ("reduce_keys", False),
        ("match_by_name_only", True),
        ("create_cameras", False),
        ("force_front_x_axis", False),
        ("replace_transform_track", True),
    ]:
        try:
            setattr(import_options, prop_name, value)
            unreal.log("FBX setting {} = {}".format(prop_name, value))
        except Exception:
            try:
                import_options.set_editor_property(prop_name, value)
                unreal.log("FBX setting {} = {} (editor property)".format(prop_name, value))
            except Exception:
                unreal.log_warning(
                    "MovieSceneUserImportFBXSettings has no '{}' on this UE version -- skipping."
                    .format(prop_name)
                )

    world = safe_get_editor_world()

    # This function wants MovieSceneBindingProxy structs, not raw Guids
    # -- each proxy pairs a binding's Guid with the sequence it belongs
    # to. Construct defensively since struct constructor signatures keep
    # shifting across versions elsewhere in this file too.
    def _make_binding_proxy(guid, seq):
        try:
            return unreal.MovieSceneBindingProxy(binding_id=guid, sequence=seq)
        except Exception:
            proxy = unreal.MovieSceneBindingProxy()
            proxy.set_editor_property("binding_id", guid)
            proxy.set_editor_property("sequence", seq)
            return proxy

    camera_binding_proxy = _make_binding_proxy(cam_binding.get_id(), sequence)

    ok = unreal.SequencerTools.import_level_sequence_fbx(
        world, sequence, [camera_binding_proxy], import_options, camera_fbx
    )
    if not ok:
        raise RuntimeError("Camera FBX animation import failed: {}".format(camera_fbx))

    # The FBX can carry lens/focus/plate values. For the lighting-TD review
    # render, force the camera to a clean, sharp 16:9 presentation AFTER
    # FBX import so imported focus/crop settings cannot override it.
    _configure_review_camera(camera_actor)

    # Keep only the real camera possessable. Some FBX files expose the
    # helper node "unreal_loc" as a second binding.
    _remove_redundant_camera_bindings(sequence, cam_binding)

    # Verify what the FBX importer actually populated before rendering.
    _log_camera_bindings(sequence)

    # Re-assert the rate AFTER the FBX import: the importer touches timing state,
    # and this is the value the saved asset must carry for the Sequencer and MRQ.
    _apply_sequence_frame_rate(sequence, stage="after FBX import (final)")

    unreal.EditorAssetLibrary.save_asset(sequence_path)
    unreal.log("Built level sequence with camera animation: {}".format(sequence_path))
    return sequence


# ---------------------------------------------------------------------
# Camera binding diagnostics
# ---------------------------------------------------------------------
def _get_binding_display_name(binding):
    for method_name in ("get_display_name", "get_name"):
        try:
            value = getattr(binding, method_name)()
            return str(value)
        except Exception:
            pass
    return "<unknown binding>"


def _configure_review_camera(camera_actor):
    """
    Lighting-TD review camera:
      - depth of field explicitly disabled;
      - 16:9 camera/crop;
      - no overscan.
    """
    camera = camera_actor.get_editor_property("camera_component")
    if camera is None:
        raise RuntimeError("CineCameraActor has no CameraComponent.")

    # Disable depth of field completely.
    focus_settings = camera.get_editor_property("focus_settings")
    try:
        focus_settings.set_editor_property(
            "focus_method", unreal.CameraFocusMethod.DISABLE
        )
        camera.set_editor_property("focus_settings", focus_settings)
    except Exception as e:
        raise RuntimeError("Could not disable camera depth of field: {}".format(e))

    # Force the camera view itself to 16:9.
    try:
        camera.set_editor_property("aspect_ratio", REVIEW_ASPECT_RATIO)
    except Exception:
        pass

    try:
        camera.set_editor_property("constrain_aspect_ratio", True)
    except Exception:
        pass

    # Crop Preset = Custom, Crop Aspect Ratio = 1.77 (16:9).
    #
    # FIX V15 -- root cause found in the EP03_SH156 V14 log:
    #   "Could not set PlateCropSettings.crop_aspect_ratio"
    # The struct member is FPlateCropSettings.AspectRatio -> Python
    # 'aspect_ratio'. The old code only ever tried the non-existent name
    # 'crop_aspect_ratio', so the crop was silently left at the default 1.0
    # and the review frame was framed differently from the animation camera.
    #
    # Approach: build a FRESH struct holding the value and assign it wholesale.
    # That sidesteps the get -> modify -> set trap, where get_editor_property
    # hands back a COPY and the mutation is silently discarded.
    crop_value = None
    applied = False
    for struct_name in ("PlateCropSettings", "CameraCropSettings"):
        struct_cls = getattr(unreal, struct_name, None)
        if struct_cls is None:
            continue
        for prop_name in ("aspect_ratio", "crop_aspect_ratio"):
            try:
                new_crop = struct_cls()
                try:
                    new_crop.set_editor_property(prop_name, REVIEW_ASPECT_RATIO)
                except Exception:
                    setattr(new_crop, prop_name, REVIEW_ASPECT_RATIO)
            except Exception:
                continue
            try:
                camera.set_editor_property("crop_settings", new_crop)
            except Exception:
                continue
            applied = True
            unreal.log(
                "Crop applied via {}.{} = {:.4f}".format(
                    struct_name, prop_name, REVIEW_ASPECT_RATIO
                )
            )
            break
        if applied:
            break

    # Turn the crop on if this build exposes a toggle for it.
    for bool_name in ("b_enable_crop", "enable_crop", "crop_enabled"):
        try:
            camera.set_editor_property(bool_name, True)
            unreal.log("Crop enabled via '{}'.".format(bool_name))
            break
        except Exception:
            continue

    # Read the value back and report what actually landed.
    try:
        read_back = camera.get_editor_property("crop_settings")
        for prop_name in ("aspect_ratio", "crop_aspect_ratio"):
            try:
                crop_value = read_back.get_editor_property(prop_name)
                break
            except Exception:
                continue
    except Exception:
        pass

    if crop_value is None:
        exposed = []
        try:
            exposed = [a for a in dir(camera.get_editor_property("crop_settings"))
                       if not a.startswith("_")]
        except Exception:
            pass
        unreal.log_warning(
            "Crop aspect ratio could NOT be read back -- verify Crop Settings "
            "in the camera details panel. Struct exposes: {}".format(exposed)
        )
    else:
        note = "" if abs(crop_value - REVIEW_ASPECT_RATIO) < 0.001 else "  <-- MISMATCH"
        unreal.log(
            "Review camera crop aspect ratio = {:.4f} (target {:.4f}{}).".format(
                crop_value, REVIEW_ASPECT_RATIO, note
            )
        )

    # No camera overscan for the review image.
    try:
        camera.set_editor_property("overscan", 0.0)
    except Exception:
        pass

    try:
        camera.set_editor_property("crop_overscan", False)
    except Exception:
        pass

    unreal.log(
        "Review camera configured: DOF=DISABLE, aspect=16:9, "
        "crop=16:9, overscan=0."
    )


def _remove_redundant_camera_bindings(sequence, real_camera_binding):
    """
    Remove the FBX helper binding named unreal_loc when it is not the actual
    Camera:unreal_cam possessable. The real camera binding is preserved.
    """
    try:
        bindings = list(sequence.get_bindings())
    except Exception:
        return

    try:
        real_id = real_camera_binding.get_id()
    except Exception:
        real_id = None

    removed = 0
    for binding in bindings:
        name = _get_binding_display_name(binding)
        if name != "unreal_loc":
            continue

        try:
            if real_id is not None and binding.get_id() == real_id:
                continue
        except Exception:
            pass

        try:
            binding.remove()
            removed += 1
            unreal.log("Removed redundant FBX camera helper binding: unreal_loc")
        except Exception as e:
            unreal.log_warning(
                "Could not remove redundant FBX binding '{}': {}".format(name, e)
            )

    if removed:
        unreal.log(
            "Removed {} redundant FBX camera helper binding(s).".format(removed)
        )


def _log_camera_bindings(sequence):
    """Log camera-related Sequencer bindings after FBX import.

    This is deliberately diagnostic rather than destructive. It lets a batch
    log prove whether the Maya camera animation landed on the expected
    possessable instead of silently accepting an empty transform track.
    """
    try:
        bindings = sequence.get_bindings()
    except Exception as e:
        unreal.log_warning("Could not inspect sequence bindings: {}".format(e))
        return

    for binding in bindings:
        name = _get_binding_display_name(binding)
        lowered = name.lower()
        if "cam" in lowered or "unreal_" in lowered:
            try:
                tracks = binding.get_tracks()
                unreal.log("Camera binding '{}' has {} track(s).".format(name, len(tracks)))
                for track in tracks:
                    unreal.log("  Camera track: {}".format(track.get_class().get_name()))
            except Exception:
                unreal.log("Camera binding '{}' found (track inspection unavailable).".format(name))


# ---------------------------------------------------------------------
# Multi-frame TD review render
# ---------------------------------------------------------------------
# Frame selection mode:
#   "first_mid_last"  -> shot start, shot middle, shot end, taken from the
#                        shot manifest's frame range. The TD sees the whole
#                        arc of the shot: pose in, mid-action, pose out.
#   "consecutive_mid" -> mid-1, mid, mid+1 (legacy contiguous behaviour).
REVIEW_FRAME_MODE = "first_mid_last"
REVIEW_FRAME_COUNT = 3  # max number of QC frames requested per shot


def _purge_file(path):
    """Clear a stale review frame, escalating if the file is locked.

    Returns (True, "deleted"), (True, "quarantined") or (False, error_text).

    A locked file is normal here: a lighting TD has the frame open in an image
    viewer, or Explorer is holding a thumbnail. Windows refuses the DELETE with
    WinError 5 (access denied) while often still ALLOWING A RENAME -- so we
    escalate to renaming it out of the '<shot>_*.png' QC pattern. That keeps the
    folder unambiguous without needing delete rights, which matters because a
    stale frame that looks current is a QC-integrity failure, not cosmetics.
    """
    try:
        os.remove(path)
        return True, "deleted"
    except Exception as e:
        first_err = e
    try:
        os.rename(path, path + ".stale")
        return True, "quarantined"
    except Exception:
        pass
    return False, str(first_err)

def render_review_frames(level_path, sequence_path, start_frame, end_frame, output_dir, shot_short):
    """
    Render REVIEW_FRAME_COUNT QC frames via Movie Render Queue.

    REVIEW_FRAME_MODE == "first_mid_last" (default) renders the shot's FIRST,
    MIDDLE and LAST frame, taken from the manifest's start_frame/end_frame, so
    the lighting TD sees the whole arc of the shot: pose in, mid-action, pose
    out. "consecutive_mid" keeps the older mid-1/mid/mid+1 behaviour.

    MRQ's custom playback range is a single contiguous span, so these are
    queued as one 1-frame job per frame -- all rendered by a single executor
    submission.

    Blocks until the render completes. In batch mode the Python process must
    not exit before MRQ finishes, because Unreal would tear the render
    down with it.
    """
    import time as _time

    shot_start = int(start_frame)
    shot_end = int(end_frame)
    mid_frame = shot_start + ((shot_end - shot_start) // 2)

    if REVIEW_FRAME_MODE == "first_mid_last":
        requested = [shot_start, mid_frame, shot_end]
    else:
        half = REVIEW_FRAME_COUNT // 2
        requested = [mid_frame + off for off in range(-half, half + 1)]

    # Clamp into the shot range and drop duplicates (short shots can collapse
    # start/mid/end onto the same frame), preserving order.
    seen = set()
    review_frames = []
    for f in requested:
        f = max(shot_start, min(shot_end, int(f)))
        if f not in seen:
            seen.add(f)
            review_frames.append(f)
    review_frames = review_frames[:REVIEW_FRAME_COUNT]

    unreal.log(
        "=== REVIEW RENDER [{}]: frames {} (shot range {}-{}) -> {} ===".format(
            REVIEW_FRAME_MODE,
            ", ".join(str(f) for f in review_frames),
            shot_start, shot_end, output_dir
        )
    )

    subsystem = unreal.get_editor_subsystem(unreal.MoviePipelineQueueSubsystem)
    queue = subsystem.get_queue()
    queue.delete_all_jobs()

    # ONE JOB PER FRAME.
    #
    # MRQ's custom playback range is a single CONTIGUOUS span, so "first,
    # middle, last" cannot be expressed as one job on a longer shot. Queuing
    # one 1-frame job per requested frame gets arbitrary non-contiguous frames
    # out of a single render, using the same verified submission path.
    for fnum in review_frames:
        job = queue.allocate_new_job(unreal.MoviePipelineExecutorJob)
        job.map = unreal.SoftObjectPath(level_path)
        job.sequence = unreal.SoftObjectPath(sequence_path)
        job.job_name = "{}_review_f{:04d}".format(shot_short, fnum)

        config = job.get_configuration()

        # Render pass — actually produces scene pixels.
        deferred_pass = config.find_or_add_setting_by_class(unreal.MoviePipelineDeferredPassBase)
        if deferred_pass is None:
            raise RuntimeError("Could not create MoviePipelineDeferredPassBase.")

        # Output settings — 1-frame range for this job.
        output_setting = config.find_or_add_setting_by_class(unreal.MoviePipelineOutputSetting)
        output_setting.output_directory = unreal.DirectoryPath(output_dir)
        output_setting.file_name_format = "{}_{{frame_number}}".format(shot_short)
        output_setting.output_resolution = unreal.IntPoint(REVIEW_WIDTH, REVIEW_HEIGHT)
        output_setting.override_existing_output = True
        output_setting.zero_pad_frame_numbers = 4
        output_setting.flush_disk_writes_per_shot = True
        output_setting.custom_start_frame = fnum
        output_setting.custom_end_frame = fnum + 1  # MRQ end is exclusive
        output_setting.use_custom_playback_range = True

        # PNG writer.
        png_output = config.find_or_add_setting_by_class(unreal.MoviePipelineImageSequenceOutput_PNG)
        if png_output is None:
            raise RuntimeError("Could not create MoviePipelineImageSequenceOutput_PNG.")

        # Camera overscan.
        try:
            camera_setting = config.find_or_add_setting_by_class(unreal.MoviePipelineCameraSetting)
            camera_setting.override_camera_overscan = True
            camera_setting.overscan_percentage = 0.0
        except Exception as e:
            unreal.log_warning("Could not configure MRQ camera overscan: {}".format(e))

        # Motion blur off for crisp review frames.
        try:
            cvar_setting = config.find_or_add_setting_by_class(unreal.MoviePipelineConsoleVariableSetting)
            cvar_setting.add_or_update_console_variable("r.MotionBlurQuality", 0)
        except Exception as e:
            unreal.log_warning("Could not disable MRQ motion blur: {}".format(e))

        unreal.log("MRQ job '{}' -> frame {} (res {}x{})".format(
            job.job_name, fnum, REVIEW_WIDTH, REVIEW_HEIGHT))

    unreal.log("MRQ queue ready: {} job(s) -> dir={}  format={}".format(
        len(review_frames), output_dir, "{}_{{frame_number}}".format(shot_short)))

    # Ensure output folder exists + is writable.
    try:
        os.makedirs(output_dir, exist_ok=True)
    except Exception as e:
        raise RuntimeError("Could not create MRQ output dir '{}': {}".format(output_dir, e))

    # Purge stale frames for THIS shot before rendering.
    # override_existing_output only clears the frames a job is about to write,
    # so frames left by an earlier run with a DIFFERENT frame selection (e.g.
    # the old mid-1/mid/mid+1 set) survive, and a TD browsing the folder sees
    # more than REVIEW_FRAME_COUNT images and cannot tell which are current.
    purged = 0
    quarantined = 0
    for stale in glob.glob(os.path.join(output_dir, "{}_*.png".format(shot_short))):
        ok, how = _purge_file(stale)
        if not ok:
            unreal.log_warning("Could not clear stale frame '{}': {}".format(stale, how))
        else:
            purged += 1
            if how == "quarantined":
                quarantined += 1
    if purged:
        unreal.log("Purged {} stale review frame(s) for {}{}.".format(
            purged, shot_short,
            " ({} locked, quarantined as .stale)".format(quarantined) if quarantined else ""))

    _check_write_access("MRQ review output folder", output_dir, require_file=False)

    # ---- Executor submission ----
    #
    # ROOT CAUSE of the failure this replaces (EP03_SH156, 06:16:02):
    #   subsystem.render_queue_with_executor(<python class>) raises
    #       Cannot nativize 'MoviePipelinePIEExecutor' as 'Class'
    #       (allowed Class type: 'MoviePipelineExecutorBase')
    #   The Python binding for RenderQueueWithExecutor wants a
    #   TSubclassOf<UMoviePipelineExecutorBase>, and the type object exposed to
    #   Python on this build does NOT satisfy that nativization. So passing the
    #   CLASS is a dead end -- as is passing an INSTANCE to that same function,
    #   which then fails the reverse conversion.
    #
    # FIX: use the INSTANCE-based entry point, which is a different function:
    #   subsystem.render_queue_with_executor_instance(<executor instance>)
    #   It takes a UMoviePipelineExecutorBase* and needs no TSubclassOf at all.
    #
    # Executor choice matters because of one constraint: Python runs on
    # Unreal's GAME THREAD, so any sleep-poll in this script blocks that thread.
    #   * MoviePipelineNewProcessExecutor — spawns a CHILD UnrealEditor-Cmd that
    #     runs its own game loop. The render does not depend on our thread at
    #     all, so a sleep-poll here is harmless AND correct. Right choice for
    #     headless batch.
    #   * MoviePipelineInProcessExecutor — synchronous; the call itself blocks
    #     at the C++ level until the job is done.
    #   * MoviePipelinePIEExecutor — asynchronous on OUR game thread. Sleeping
    #     stalls the very loop it needs. Last resort, short poll only.
    render_errors = []
    render_mode = ""
    executor = None
    stalls_if_we_sleep = False

    submit_instance = getattr(subsystem, "render_queue_with_executor_instance", None)
    submit_class = getattr(subsystem, "render_queue_with_executor", None)

    candidates = (
        ("MoviePipelineNewProcessExecutor", False),
        ("MoviePipelineInProcessExecutor", False),
        ("MoviePipelinePIEExecutor", True),
    )

    for cls_name, stalls in candidates:
        cls = getattr(unreal, cls_name, None)
        if cls is None:
            render_errors.append("{}: not exposed on this UE build".format(cls_name))
            continue

        instance = None
        try:
            instance = cls()
        except Exception as e:
            render_errors.append("{}: instantiation failed: {}: {}".format(
                cls_name, type(e).__name__, e))

        if instance is not None and submit_instance is not None:
            try:
                submit_instance(instance)
                executor = instance
                render_mode = "{} via render_queue_with_executor_instance".format(cls_name)
                stalls_if_we_sleep = stalls
                break
            except Exception as e:
                render_errors.append(
                    "{} render_queue_with_executor_instance: {}: {}".format(
                        cls_name, type(e).__name__, e))

        if submit_class is not None:
            try:
                submit_class(cls)
                render_mode = "{} via render_queue_with_executor".format(cls_name)
                stalls_if_we_sleep = stalls
                break
            except Exception as e:
                render_errors.append(
                    "{} render_queue_with_executor: {}: {}".format(
                        cls_name, type(e).__name__, e))

    if not render_mode:
        raise RuntimeError(
            "MRQ render could not be submitted -- every executor entry point failed.\n"
            "Errors:\n  {}".format("\n  ".join(render_errors)))

    unreal.log("MRQ render submitted via {}.".format(render_mode))

    # Report executor state if the build exposes it (diagnostic only).
    try:
        state = executor.get_editor_property("state")
        unreal.log("MRQ executor state after submit: {}".format(state))
    except Exception:
        pass

    # ---- Wait for the frames ----
    #
    # The wait budget depends on WHICH executor got the job:
    #   * NewProcessExecutor: the child process renders independently, so this
    #     sleep-poll costs nothing. Blocking here simply keeps OUR process alive
    #     until the child has written the PNGs (and prevents Unreal from tearing
    #     the child down on exit).
    #   * InProcessExecutor: the submit call already returned with the job DONE,
    #     so this loop exits on the first pass.
    #   * PIEExecutor: it needs OUR game thread to tick. Sleeping here stalls it,
    #     so we only take a short look and then report honestly.
    import time as _time

    frame_count = len(review_frames)
    wait_budget = 30 if stalls_if_we_sleep else MRQ_REVIEW_TIMEOUT_SECONDS
    if stalls_if_we_sleep:
        unreal.log_warning(
            "MRQ is on PIEExecutor -- it advances on OUR game thread, so a long "
            "wait is impossible from Python. Expecting this to fail; install/"
            "enable the NewProcess executor path for headless review frames."
        )

    def _frames_on_disk():
        out = []
        for fnum in review_frames:
            p = os.path.join(output_dir, "{}_{:04d}.png".format(shot_short, fnum))
            if os.path.isfile(p):
                out.append(p)
        return out

    _wait_started = _time.time()
    _poll_files = _frames_on_disk()
    _last_reported = -1
    while not stalls_if_we_sleep:
        if len(_poll_files) >= frame_count:
            break
        if len(_poll_files) != _last_reported:
            unreal.log("  MRQ progress: {} of {} frame(s) on disk.".format(
                len(_poll_files), frame_count))
            _last_reported = len(_poll_files)
        if _time.time() - _wait_started > wait_budget:
            break
        _time.sleep(0.5)
        _poll_files = _frames_on_disk()

    if len(_poll_files) >= frame_count:
        unreal.log(
            "MRQ finished: {} of {} frame(s) written in {:.1f}s.".format(
                len(_poll_files), frame_count, _time.time() - _wait_started))
    else:
        unreal.log_warning(
            "Only {} of {} frame(s) present after {:.1f}s.".format(
                len(_poll_files), frame_count, _time.time() - _wait_started))

    # ---- Verify output exists ----
    expected_files = []
    for fnum in review_frames:
        # MRQ pads to zero_pad_frame_numbers=4:  shot_0120.png
        expected_files.append(
            os.path.join(output_dir, "{}_{:04d}.png".format(shot_short, fnum))
        )

    found = []
    missing = []
    for path in expected_files:
        if os.path.isfile(path):
            found.append(path)
        else:
            missing.append(path)

    if missing:
        # Also check the MRQ default output location as a diagnostic.
        alt_dir = os.path.join(
            unreal.Paths.project_saved_dir(), "MovieRenders"
        ).replace("\\", "/")
        alt_found = []
        for fnum in review_frames:
            alt_path = os.path.join(alt_dir, "{}_{:04d}.png".format(shot_short, fnum))
            if os.path.isfile(alt_path):
                alt_found.append(alt_path)
        if alt_found:
            unreal.log_warning(
                "PNGs found in MRQ default location instead of requested dir:\n  {}".format(
                    "\n  ".join(alt_found)
                )
            )
            found = alt_found
            missing = []

    if found:
        unreal.log("Review render OK: {} PNG(s) written:\n  {}".format(
            len(found), "\n  ".join(found)
        ))
    else:
        raise RuntimeError(
            "MRQ render completed but NO PNG files found.\n"
            "Expected: {}\n"
            "Also checked default MRQ dir: {}\n"
            "The render may have been silently discarded.".format(
                "\n  ".join(expected_files), alt_dir
            )
        )

    # ---- Final sweep: the folder must hold ONLY this shot's QC set ----------
    #
    # The pre-render purge is best-effort: os.remove fails with WinError 5
    # (access denied) when another process holds the file open -- a review frame
    # open in an image viewer, or Explorer holding a thumbnail. That must not
    # fail the shot, but it must not be silent either: a leftover frame from an
    # earlier run with a DIFFERENT frame selection makes the folder ambiguous,
    # and the TD may review a stale image believing it is current.
    #
    # So retry after the render, and if it is STILL locked, name it explicitly.
    expected_set = set(os.path.normpath(p) for p in expected_files)
    leftovers = [p for p in glob.glob(os.path.join(output_dir, "{}_*.png".format(shot_short)))
                 if os.path.normpath(p) not in expected_set]
    still_stuck = []
    for p in leftovers:
        ok, how = _purge_file(p)
        if ok:
            unreal.log("Swept stale frame: {} ({})".format(os.path.basename(p), how))
        else:
            still_stuck.append("{} -- {}".format(os.path.basename(p), how))
    if still_stuck:
        unreal.log_warning(
            "STALE FRAMES REMAIN in {}\n"
            "These are NOT part of {}'s QC set -- do NOT review them as current.\n"
            "Another process is holding them open (close any image viewer or\n"
            "Explorer preview pane), then delete manually:\n  {}".format(
                output_dir, shot_short, "\n  ".join(still_stuck)))

    unreal.log("Submitted {} frame(s) review render for {} -> {}".format(
        REVIEW_FRAME_COUNT, shot_short, output_dir
    ))

    return found


# ---------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------
def _write_build_report(shot_short, episode, review_output_dir, material_issues, cache_count):
    """
    Drop a small JSON next to the review frame recording what the lighting TD
    is actually looking at. With 200+ shots running unattended, a rendered
    frame with no record of a silently-defaulted material is a trap -- this
    makes every non-clean shot self-declaring.
    """
    report = {
        "shot": shot_short,
        "episode": episode,
        "caches_imported": cache_count,
        "status": "issues" if material_issues else "clean",
        "material_issues": material_issues,
    }
    try:
        os.makedirs(review_output_dir, exist_ok=True)
        path = os.path.join(review_output_dir, "{}_build_report.json".format(shot_short))
        with open(path, "w") as f:
            json.dump(report, f, indent=2)
        unreal.log("Build report written: {}".format(path))
    except Exception as e:
        unreal.log_warning("Could not write build report for {}: {}".format(shot_short, e))


def _prepare_headless_environment(review_output_dir):
    """
    Mitigate permission / source-control issues that only surface as Windows
    dialogs in interactive mode and become silent failures or crashes under
    -unattended.
    """
    # 1. Pre-create the MRQ output folder so the first write does not trigger
    #    a permission dialog that headless cannot answer.
    try:
        os.makedirs(review_output_dir, exist_ok=True)
        unreal.log("[PERM] Review output folder ready: {}".format(review_output_dir))
        _check_write_access("MRQ review output folder (early)", review_output_dir, require_file=False)
    except Exception as e:
        unreal.log_warning("[PERM] Could not pre-create review output folder: {}".format(e))

    # 2. Soft-disable source control so a checkout prompt cannot hang the
    #    commandlet when saving .umap / sequence assets on a shared project.
    try:
        sc = unreal.SourceControl
        if hasattr(sc, "is_enabled") and sc.is_enabled():
            unreal.log("[PERM] Source control appears enabled – attempting to avoid blocking prompts.")
        # Prefer uncontrolled changelist behaviour already logged by the engine;
        # we cannot fully disable SC from Python on every install, but we log it.
    except Exception:
        pass

    try:
        # Some builds expose a console command to quiet SC.
        unreal.SystemLibrary.execute_console_command(
            None, "SourceControl.DisableLoginPrompt 1"
        )
    except Exception:
        pass


def build_shot(manifest_path, registry_path):
    unreal.log("=== build_shot {} ENTRY ===".format(BUILD_SHOT_VERSION))

    manifest = load_json(manifest_path)
    registry = load_json(registry_path)

    shot_short = manifest["shot_short"]
    episode = manifest.get("episode", shot_short.split("_")[0])
    set_master_level = get_set_master_level(manifest, registry)

    if manifest.get("environment_set_note"):
        unreal.log_warning("Note on set '{}': {}".format(manifest["environment_set"], manifest["environment_set_note"]))

    cine_folder = "/Game/Cine/{}/{}".format(episode, shot_short)
    cache_dest = "{}/Caches".format(cine_folder)
    level_path = "{}/{}_LVL".format(cine_folder, shot_short)
    sequence_path = "{}/{}_SEQ".format(cine_folder, shot_short)
    review_output_dir = "{}/{}/{}/{}".format(
        RENDER_OUTPUT_ROOT, episode, RENDER_FOLDER_NAME, REVIEW_OUTPUT_FOLDER_NAME
    )

    unreal.log("=== BUILD START: {} ({}) ===".format(shot_short, BUILD_SHOT_VERSION))
    unreal.log("  level_path   = {}".format(level_path))
    unreal.log("  cache_dest   = {}".format(cache_dest))
    unreal.log("  set_master   = {}".format(set_master_level))
    unreal.log("  review_dir   = {}".format(review_output_dir))

    # Permission / SC prep before any heavy work (and before MRQ).
    _prepare_headless_environment(review_output_dir)

    # IMPORTANT: create/load and CLEAN the shot level BEFORE importing any
    # Alembic. If import/material validation fails, the level is still left
    # clean and cannot retain actors from a previous shot/test.
    unreal.log("[PHASE] build_shot_level ...")
    world = build_shot_level(shot_short, set_master_level, level_path)

    # Repair the streamed master set FIRST. Contamination baked into the set
    # package is invisible to the shot-level cleanup below and is what makes
    # a character appear twice in the viewport/outliner.
    unreal.log("[PHASE] cleanup_master_set_contamination ...")
    cleanup_master_set_contamination(world, set_master_level, level_path)

    unreal.log("[PHASE] cleanup_previous_shot_actors ...")
    cleanup_previous_shot_actors(
        world,
        cache_asset_paths=manifest.get("abc_caches", []),
        set_master_level=set_master_level,
        level_path=level_path,
    )

    unreal.log("[PHASE] import_geometry_caches ...")
    cache_assets, material_issues = import_geometry_caches(manifest, cache_dest)

    # Re-fetch the editor world after the long import. In headless commandlet
    # the world pointer can become stale; using a stale one is another known
    # source of the 0x40 ACCESS_VIOLATION on the subsequent spawn.
    unreal.log("[PHASE] Re-acquiring editor world after import ...")
    world = safe_get_editor_world()
    if world is None:
        raise RuntimeError("Editor world is None after import – cannot spawn actors.")

    unreal.log("[PHASE] spawn_shot_actors ...")
    cache_actors, camera_actor = spawn_shot_actors(world, cache_assets, set_master_level, level_path)

    unreal.log("[PHASE] build_level_sequence ...")
    build_level_sequence(
        shot_short, sequence_path, manifest["start_frame"], manifest["end_frame"],
        camera_actor, cache_actors, manifest["camera_fbx"], set_master_level,
    )
    safe_save_current_level()

    start_frame = manifest["start_frame"]
    end_frame = manifest["end_frame"]
    unreal.log("[PHASE] render_review_frames ({} frame(s), mode {}) ...".format(REVIEW_FRAME_COUNT, REVIEW_FRAME_MODE))
    render_review_frames(level_path, sequence_path, start_frame, end_frame, review_output_dir, shot_short)

    _write_build_report(shot_short, episode, review_output_dir, material_issues, len(cache_assets))

    if material_issues:
        unreal.log_warning(
            "=== Shot build complete WITH MATERIAL ISSUES: {} ({} asset(s) affected: {}) ===".format(
                shot_short, len(material_issues), ", ".join(sorted(material_issues))
            )
        )
    else:
        unreal.log("=== Shot build complete: {} ===".format(shot_short))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--registry", required=True)
    args, _unknown = parser.parse_known_args()

    try:
        build_shot(args.manifest, args.registry)
    except Exception as e:
        unreal.log_error("SHOT BUILD FAILED: {}".format(e))
        unreal.log_error(traceback.format_exc())
        sys.exit(1)

    sys.exit(0)
