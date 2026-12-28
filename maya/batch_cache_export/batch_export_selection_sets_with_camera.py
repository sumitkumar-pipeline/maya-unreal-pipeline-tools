"""
batch_export_selection_sets_with_camera.py
------------------------------------------
STANDALONE Headless batch exporter for the Kechua Animation pipeline.
V19 FINAL STANDALONE: HAIR-SAFE + NAMESPACE-SAFE + UPPERCASE CACHE NAMING

NO V13 / V14 / FIXED exporter modules are used or required.

For each shot Maya file this script will:
  1. Find every objectSet ending with "Alembic_Cache".
  2. Prepare custom "smooth" attributes (force to 1, remove keys).
  3. Export every cache set as a separate Alembic.
  4. Detect referenced props under .../Props/<PropName>/ and export them.
  5. Detect the dedicated "unreal_cam" camera and export it as FBX 2018.
  6. Detect the referenced environment/set.
  7. Write shot_manifest.json.
  8. Optionally update shot_to_set.json.
  9. Optionally create ONE complete-shot Hardware 2.0 verification MOV.
 10. Produce a batch summary and optional log file.

Run directly with Maya 2022 mayapy.exe from Windows CMD.

Example:
"C:\\Program Files\\Autodesk\\Maya2022\\bin\\mayapy.exe" ^
"C:\\Users\\kechua\\Documents\\maya\\scripts\\batch_export_selection_sets_with_camera.py" ^
--shots_root "D:/TTB/scenes/EP03/Animation/Approved" ^
--cache_root "D:/TTB/scenes/EP03/cache" ^
--pattern "*.ma" ^
--log "C:/logs/batch_export_20260819.log"
"""

import sys
import os
import shutil
import re
import argparse
import glob
import json
import datetime
import traceback
import subprocess

# ----------------------------------------------------------------------
# Script directory
# ----------------------------------------------------------------------
TOOL_DIR = os.path.dirname(os.path.abspath(__file__))
if TOOL_DIR not in sys.path:
    sys.path.insert(0, TOOL_DIR)

# ----------------------------------------------------------------------
# Maya initialization
# ----------------------------------------------------------------------
try:
    import maya.cmds as cmds
    import maya.mel as mel
    import maya.standalone
    maya.standalone.initialize(name="python")
except Exception as exc:
    print("ERROR: This script must run through Maya 2022 mayapy.exe")
    print("       or Maya in batch mode.")
    print("       Maya initialization failed:", exc)
    sys.exit(1)

# ----------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------

ABC_EXPORT_FLAGS = (
    "-uvWrite -writeFaceSets -worldSpace "
    "-writeVisibility -writeUVSets -stripNamespaces "
    "-dataFormat ogawa"
)

# Set this to the exact ffmpeg.exe path on the machine.
# None means PATH/common locations will be searched.
FFMPEG_EXE = None  # optional override; leave None to auto-detect (see find_ffmpeg)

_FFMPEG_COMMON_LOCATIONS = [
    r"C:\ffmpeg\bin\ffmpeg.exe",
    r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
    r"C:\Program Files (x86)\ffmpeg\bin\ffmpeg.exe",
    os.path.join(os.environ.get("ProgramFiles", ""), "ffmpeg", "bin", "ffmpeg.exe"),
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "ffmpeg", "bin", "ffmpeg.exe"),
]

# ----------------------------------------------------------------------
# General helpers
# ----------------------------------------------------------------------

def find_ffmpeg():
    """Find ffmpeg.exe using explicit path, environment, PATH and common locations."""
    candidates = []

    if FFMPEG_EXE:
        candidates.append(FFMPEG_EXE)

    env_path = os.environ.get("FFMPEG_PATH")
    if env_path:
        candidates.append(env_path)

    which_result = shutil.which("ffmpeg")
    if which_result:
        candidates.append(which_result)

    candidates.extend(_FFMPEG_COMMON_LOCATIONS)

    checked = set()
    for candidate in candidates:
        if not candidate:
            continue
        candidate = os.path.abspath(candidate)
        if candidate in checked:
            continue
        checked.add(candidate)

        if os.path.isfile(candidate):
            return candidate

    return None


def safe_makedirs(path):
    os.makedirs(path, exist_ok=True)


def derive_shot_name(filepath, shots_root):
    """
    Supports:
      shots_root/<shot_name>/<shot_file>.ma
      shots_root/<shot_file>.ma
    """
    rel = os.path.relpath(filepath, shots_root)
    parts = rel.split(os.sep)

    if len(parts) == 1:
        return os.path.splitext(parts[0])[0]

    return parts[0]


def normalize_shot_short_name(shot_name):
    """
    Return the canonical cache shot token.

    Examples:
        TTB_ANIM_EP01_S010_02 -> EP01_SH010
        TTB_ANIM_EP03_S011_01 -> EP03_SH011
        TTB_ANIM_EP003_S141_03 -> EP003_SH141
        EP01_SH010 -> EP01_SH010

    The trailing _NN shot/version token is never part of the cache identity.
    """
    temp = str(shot_name).strip()

    temp = re.sub(
        r"^TTB_ANIM_",
        "",
        temp,
        flags=re.IGNORECASE,
    )

    # Remove any trailing numeric version token: _01, _02, _03, etc.
    temp = re.sub(r"_\d+$", "", temp)

    parts = [p for p in temp.split("_") if p]

    if len(parts) >= 2:
        episode = parts[0].upper()
        shot = parts[1].upper()

        if shot.startswith("SH") and len(shot) >= 3:
            # Already canonical; do not create SHH010.
            shot_formatted = shot
        elif shot.startswith("S") and len(shot) >= 2:
            shot_formatted = "SH" + shot[1:]
        else:
            shot_formatted = shot

        return f"{episode}_{shot_formatted}"

    return temp.upper()


def normalize_cache_stem(name):
    """
    Return a namespace-free, uppercase cache token.

    Maya source names may be namespaced, but namespace is NEVER written to
    the cache filename.
    """
    value = str(name).strip()
    value = value.split("|")[-1]
    value = value.split(":")[-1]
    value = re.sub(r"_RIG$", "", value, flags=re.IGNORECASE)
    value = re.sub(r"[^A-Za-z0-9_]+", "_", value)
    value = re.sub(r"_+", "_", value).strip("_")
    return value.upper()


def canonical_cache_filename(shot_short, set_clean):
    """Build the one canonical Alembic filename used by the pipeline."""
    shot_token = normalize_shot_short_name(shot_short)
    set_token = normalize_cache_stem(set_clean)

    if not set_token:
        raise ValueError(
            f"Cache name became empty after normalization: {set_clean}"
        )

    return f"{shot_token}_{set_token}.abc"


def get_camera_export_id(shot_file, shot_name):
    """Return ep##_sh### for camera FBX naming."""
    base = os.path.splitext(os.path.basename(shot_file))[0]

    match = re.search(
        r"(ep\d+)[_\-](s\d+)",
        base,
        flags=re.IGNORECASE,
    )

    if match:
        return normalize_shot_short_name(
            f"{match.group(1)}_{match.group(2)}"
        )

    return normalize_shot_short_name(shot_name)


# ----------------------------------------------------------------------
# Cache set detection
# ----------------------------------------------------------------------

def get_cache_sets():
    """
    Find all Maya objectSets ending in Alembic_Cache.

    Source examples:
        EMMA_Rig:Alembic_Cache
        EMMA_Rig:L_Spec_Alembic_Cache
        EMMA_Rig:R_Spec_Alembic_Cache

    The namespace is used only to determine the character name. Export
    filenames never contain the Maya namespace.
    """
    all_sets = cmds.ls(type="objectSet") or []
    cache_sets = []

    for full_set_name in all_sets:
        full_set_name = str(full_set_name)
        if not full_set_name.lower().endswith("alembic_cache"):
            continue

        if ":" in full_set_name:
            namespace, set_name = full_set_name.rsplit(":", 1)
            character = namespace.split(":")[-1]
            character = re.sub(r"_Rig$", "", character, flags=re.IGNORECASE)
        else:
            set_name = full_set_name
            character = "Unknown"

        name_lower = set_name.lower()
        if name_lower == "alembic_cache":
            suffix = ""
        elif name_lower == "l_spec_alembic_cache":
            suffix = "_L_SPEC"
        elif name_lower == "r_spec_alembic_cache":
            suffix = "_R_SPEC"
        else:
            suffix = "_" + re.sub(
                r"_alembic_cache$", "", set_name, flags=re.IGNORECASE
            )

        clean = normalize_cache_stem(character + suffix)
        cache_sets.append((full_set_name, clean))

    return cache_sets


def resolve_cache_set_members(set_full_name):
    """Resolve objectSet members recursively."""
    visited = set()

    def query_set(set_name):
        if set_name in visited:
            return []

        visited.add(set_name)

        if not cmds.objExists(set_name):
            print(f"   ERROR: Cache set does not exist: {set_name}")
            return []

        try:
            if cmds.nodeType(set_name) != "objectSet":
                print(f"   ERROR: '{set_name}' is not an objectSet")
                return []

            members = cmds.sets(set_name, query=True) or []

        except Exception as exc:
            print(f"   ERROR: Cannot query cache set '{set_name}': {exc}")
            return []

        result = []

        for member in members:
            try:
                if cmds.objExists(member) and cmds.nodeType(member) == "objectSet":
                    result.extend(query_set(member))
                    continue
            except Exception:
                pass

            long_nodes = cmds.ls(member, long=True) or []
            result.extend(long_nodes if long_nodes else [member])

        return result

    members = query_set(set_full_name)

    unique = []
    seen = set()

    for member in members:
        if member not in seen:
            seen.add(member)
            unique.append(member)

    return unique


def get_export_roots(set_full_name):
    """Return unique transform/joint roots suitable for Alembic export."""
    roots = []
    seen = set()

    for member in resolve_cache_set_members(set_full_name):
        if not cmds.objExists(member):
            continue

        try:
            node_type = cmds.nodeType(member)
        except Exception:
            continue

        if node_type in ("transform", "joint"):
            root = member
        else:
            parents = cmds.listRelatives(
                member,
                parent=True,
                fullPath=True,
            ) or []

            if not parents:
                continue

            root = parents[0]

        if root not in seen:
            seen.add(root)
            roots.append(root)

    return roots


# ----------------------------------------------------------------------
# Smooth attribute preparation
# ----------------------------------------------------------------------

def prepare_smooth_attributes_for_export():
    """
    Find user-defined attributes named 'smooth' on transforms/joints.

    Before cache export:
      - remove animation keys from smooth
      - force smooth = 1
      - preserve original lock state
    """
    changed = []
    failed = []

    nodes = []
    nodes.extend(cmds.ls(type="transform", long=True) or [])
    nodes.extend(cmds.ls(type="joint", long=True) or [])

    unique_nodes = []
    seen_nodes = set()

    for node in nodes:
        if node not in seen_nodes:
            seen_nodes.add(node)
            unique_nodes.append(node)

    for node in unique_nodes:
        try:
            user_attrs = cmds.listAttr(
                node,
                userDefined=True,
            ) or []
        except Exception:
            continue

        smooth_attrs = [
            attr
            for attr in user_attrs
            if attr.lower() == "smooth"
        ]

        for attr in smooth_attrs:
            plug = f"{node}.{attr}"
            original_locked = False

            try:
                original_locked = bool(
                    cmds.getAttr(plug, lock=True)
                )

                try:
                    key_times = cmds.keyframe(
                        plug,
                        query=True,
                        timeChange=True,
                    ) or []
                except Exception:
                    key_times = []

                if key_times:
                    cmds.cutKey(
                        plug,
                        clear=True,
                    )

                    print(
                        f"     [SMOOTH] Removed "
                        f"{len(key_times)} key(s): {plug}"
                    )

                if original_locked:
                    try:
                        cmds.setAttr(
                            plug,
                            lock=False,
                        )
                    except Exception:
                        pass

                cmds.setAttr(
                    plug,
                    1,
                )

                changed.append(plug)

                print(
                    f"     [SMOOTH] {plug} = 1 (not keyed)"
                )

            except Exception as exc:
                failed.append(
                    (plug, str(exc))
                )

                print(
                    f"     [SMOOTH] ERROR setting "
                    f"{plug}: {exc}"
                )

            finally:
                if original_locked:
                    try:
                        cmds.setAttr(
                            plug,
                            lock=True,
                        )
                    except Exception:
                        pass

    print(
        f"   [SMOOTH] Prepared {len(changed)} "
        f"smooth attribute(s); {len(failed)} failed."
    )

    return changed, failed


# ----------------------------------------------------------------------
# Shading cleanup
# ----------------------------------------------------------------------

def _short_node(node):
    """Return the short Maya node name, preserving its namespace."""
    return str(node).split("|")[-1]


def _leaf_without_namespace(node):
    """Return the short Maya node name without namespace."""
    return _short_node(node).split(":")[-1]


def _node_name_variants(node):
    """
    Return identifiers Maya may use when reporting set membership.

    Supports full DAG paths, namespaced short names and namespace-free
    leaf names. This restores the namespace-safe matching used by the
    earlier working pipeline.
    """
    value = str(node)
    short = _short_node(value)
    leaf = _leaf_without_namespace(value)
    return {value, short, leaf}


def _membership_matches_node(member, node):
    """
    Namespace-safe comparison for Maya set membership.

    Maya may report a component as:
        |Rig:Grp|Rig:Mesh|Rig:MeshShape.f[0]
        Rig:MeshShape.f[0]
        MeshShape.f[0]
    """
    member_text = str(member)
    member_mesh = (
        member_text.split(".f[", 1)[0]
        if ".f[" in member_text
        else member_text
    )

    return bool(
        _node_name_variants(member_mesh)
        .intersection(_node_name_variants(node))
    )


def _membership_is_face_for_node(member, node):
    """Return True when a membership is a face component of the target."""
    text = str(member)
    return (
        ".f[" in text
        and _membership_matches_node(text.split(".f[", 1)[0], node)
    )


def _is_default_shading_group(sg):
    return _leaf_without_namespace(sg) in {
        "initialShadingGroup",
        "initialParticleSE",
    }


def _shading_group_shader(sg):
    """Return the shader node connected to a shadingEngine, if any."""
    try:
        nodes = cmds.listConnections(
            sg + ".surfaceShader",
            source=True,
            destination=False,
        ) or []
    except Exception:
        nodes = []

    return _short_node(nodes[0]).lower() if nodes else None


def _duplicate_sg_base_name(sg):
    """Z_bodySG1 -> Z_bodySG; Z_bodySG12 -> Z_bodySG."""
    name = _short_node(sg)
    match = re.match(r"^(.+?)(\d+)$", name)
    return match.group(1) if match else None


def _sg_members_for_shape(sg, shape):
    """
    Return SG members belonging to the supplied mesh using namespace-safe
    matching. Maya can report full, namespaced-short, or namespace-free
    component names.
    """
    try:
        members = cmds.sets(
            sg,
            query=True,
            nodesOnly=False,
        ) or []
    except Exception:
        return []

    return [
        member
        for member in members
        if _membership_matches_node(member, shape)
    ]


def _shape_sg_assignment_type(sg, shape):
    """Return 'face', 'whole', or 'none' using namespace-safe matching."""
    members = _sg_members_for_shape(sg, shape)

    if any(
        _membership_is_face_for_node(member, shape)
        for member in members
    ):
        return "face"

    if any(
        not _membership_is_face_for_node(member, shape)
        and _membership_matches_node(member, shape)
        for member in members
    ):
        return "whole"

    return "none"


def _mesh_shapes_under_roots(roots_list):
    shapes = set()
    for root in roots_list:
        if not cmds.objExists(root):
            continue
        try:
            found = cmds.listRelatives(
                root,
                allDescendents=True,
                type="mesh",
                fullPath=True,
            ) or []
            shapes.update(found)
            if cmds.nodeType(root) == "mesh":
                shapes.add(root)
        except Exception:
            pass
    return sorted(shapes)


def _is_hair_or_facial_hair_shape(shape):
    """
    Identify character hair/facial-hair meshes.

    The older working cache exporter did not apply the newer SG
    consolidation/face normalization pass to these meshes.  Hair therefore
    keeps its original Maya shading/face assignment during Alembic export.
    """
    try:
        parent = (
            cmds.listRelatives(
                shape,
                parent=True,
                fullPath=True,
            ) or [""]
        )[0]
    except Exception:
        parent = ""

    names = (
        _leaf_without_namespace(shape).lower(),
        _leaf_without_namespace(parent).lower(),
    )

    tokens = (
        "hair",
        "eyelash",
        "eyelashes",
        "eyebrow",
        "eyebrows",
        "moustache",
        "mustache",
        "beard",
        "fringe",
    )

    return any(
        token in name
        for name in names
        for token in tokens
    )


def consolidate_duplicate_shading_groups(roots_list):
    """
    Normalize duplicate shadingEngine assignments before Alembic export.

    The important case is the one visible in the Maya scene:
        Z_bodySG
        Z_bodySG1

    The old implementation only looked for set membership strings beginning
    with the exact long DAG path and therefore missed several valid Maya
    component representations. It also did not restore the source scene.

    This implementation:
      - detects trailing-number duplicates;
      - detects duplicate SGs that point to the same shader node;
      - moves ONLY the duplicate faces to the canonical SG;
      - if a mesh has one real material, forces all faces to that one SG;
      - preserves genuine multi-material meshes;
      - returns records so the caller can restore the source scene.
    """
    records = []
    collapsed = 0
    normalized = 0

    for shape in _mesh_shapes_under_roots(roots_list):
        if not cmds.objExists(shape):
            continue

        # --------------------------------------------------------------
        # HAIR FIX
        # --------------------------------------------------------------
        # Preserve the older working export behavior for hair/facial hair.
        # Do not run duplicate-SG consolidation or single-material face
        # normalization on these meshes.
        if _is_hair_or_facial_hair_shape(shape):
            print(
                f"   [SHADING] Hair-safe: preserving original SG assignment "
                f"on {shape}"
            )
            continue

        try:
            sgs = list(dict.fromkeys(
                cmds.listConnections(
                    shape + ".instObjGroups",
                    source=False,
                    destination=True,
                    type="shadingEngine",
                ) or []
            ))
        except Exception:
            sgs = []

        real_sgs = [sg for sg in sgs if not _is_default_shading_group(sg)]
        if not real_sgs:
            continue

        original_sgs = list(sgs)
        duplicate_pairs = []

        # 1. Explicit Maya auto-renamed names: BaseSG + BaseSG1.
        by_name = { _short_node(sg): sg for sg in real_sgs }
        for sg in real_sgs:
            base = _duplicate_sg_base_name(sg)
            if base and base in by_name and by_name[base] != sg:
                duplicate_pairs.append((sg, by_name[base]))

        # 2. Different SG names that point to the same shader node.
        by_shader = {}
        for sg in real_sgs:
            shader = _shading_group_shader(sg)
            if shader:
                by_shader.setdefault(shader, []).append(sg)

        for group in by_shader.values():
            if len(group) > 1:
                group = sorted(
                    group,
                    key=lambda x: (
                        1 if re.search(r"\d+$", _short_node(x)) else 0,
                        _short_node(x).lower(),
                    ),
                )
                canonical = group[0]
                for sg in group[1:]:
                    duplicate_pairs.append((sg, canonical))

        # De-duplicate pairs.
        seen_pairs = set()
        unique_pairs = []
        for duplicate_sg, canonical_sg in duplicate_pairs:
            key = (duplicate_sg, canonical_sg)
            if key not in seen_pairs and duplicate_sg != canonical_sg:
                seen_pairs.add(key)
                unique_pairs.append(key)

        for duplicate_sg, canonical_sg in unique_pairs:
            membership = _shape_sg_assignment_type(
                duplicate_sg, shape
            )
            if membership == "none":
                continue

            # Capture the assignment before modifying it.
            record = {
                "shape": shape,
                "original_sgs": original_sgs,
            }

            try:
                if membership == "face":
                    components = [
                        m for m in _sg_members_for_shape(
                            duplicate_sg, shape
                        )
                        if ".f[" in str(m)
                    ]
                    if not components:
                        continue

                    # CRITICAL: move only the duplicate SG faces.
                    cmds.sets(
                        components,
                        forceElement=canonical_sg,
                    )

                else:
                    # A whole-object duplicate is safe to collapse only if
                    # there are no other real SGs on the mesh. Otherwise
                    # changing the whole-object assignment could overwrite
                    # genuine multi-material face assignments.
                    other_real = [
                        sg for sg in real_sgs
                        if sg not in (duplicate_sg, canonical_sg)
                    ]
                    if other_real:
                        print(
                            f"   [SHADING] Preserving whole-object duplicate "
                            f"on genuine multi-material mesh: {shape}"
                        )
                        continue

                    cmds.sets(
                        shape,
                        forceElement=canonical_sg,
                    )

                records.append(record)
                collapsed += 1
                print(
                    f"   [SHADING] Consolidated duplicate "
                    f"'{_short_node(duplicate_sg)}' -> "
                    f"'{_short_node(canonical_sg)}' on {shape}"
                )

            except Exception as exc:
                print(
                    f"   [SHADING] WARNING: Could not consolidate "
                    f"'{duplicate_sg}' on {shape}: {exc}"
                )

        # Re-query after duplicate cleanup.
        try:
            remaining = [
                sg for sg in list(dict.fromkeys(
                    cmds.listConnections(
                        shape + ".instObjGroups",
                        source=False,
                        destination=True,
                        type="shadingEngine",
                    ) or []
                ))
                if not _is_default_shading_group(sg)
            ]
        except Exception:
            remaining = real_sgs

        # Single-material mesh: remove stale/default face-set membership by
        # assigning every face to the one real shading group.
        if len(remaining) == 1:
            desired = remaining[0]
            records.append({
                "shape": shape,
                "original_sgs": original_sgs,
            })
            try:
                cmds.sets(
                    shape + ".f[*]",
                    forceElement=desired,
                )
                normalized += 1
                print(
                    f"   [FACESET] Normalized single-material mesh "
                    f"{shape} -> {_short_node(desired)}"
                )
            except Exception as exc:
                print(
                    f"   [FACESET] WARNING: Could not normalize "
                    f"{shape}: {exc}"
                )

        elif len(remaining) > 1:
            print(
                f"   [FACESET] Preserving genuine multi-material mesh "
                f"{shape} ({len(remaining)} real SGs)"
            )

    print(
        f"   [SHADING] Duplicate SG collapses: {collapsed}; "
        f"single-material normalizations: {normalized}"
    )

    return records


def restore_shading_groups(records):
    """Restore the source Maya shading state after one Alembic export."""
    if not records:
        return

    restored_shapes = set()

    for record in reversed(records):
        shape = record.get("shape")
        original_sgs = record.get("original_sgs", [])

        if not shape or shape in restored_shapes:
            continue
        restored_shapes.add(shape)

        if not cmds.objExists(shape):
            continue

        try:
            if len(original_sgs) == 1:
                sg = original_sgs[0]
                if cmds.objExists(sg):
                    cmds.sets(shape, forceElement=sg)
            else:
                # We deliberately restore object-level memberships only.
                # The source Maya scene is never saved by this script, so
                # this is defensive isolation for the next cache export.
                for sg in original_sgs:
                    if cmds.objExists(sg):
                        try:
                            cmds.sets(shape, forceElement=sg)
                        except Exception:
                            pass
        except Exception:
            pass

    print(
        f"   [SHADING] Restored temporary shading changes on "
        f"{len(restored_shapes)} mesh(es)."
    )


# ----------------------------------------------------------------------
# Alembic export
# ----------------------------------------------------------------------

def hierarchy_safe_roots(roots_list):
    """Remove duplicate/descendant roots before AbcExport."""
    unique_roots = []
    seen = set()

    sorted_roots = sorted(
        [str(r) for r in roots_list],
        key=lambda p: (p.count("|"), p),
    )

    for node in sorted_roots:
        if node in seen:
            continue

        is_descendant = False

        for kept in unique_roots:
            if node.startswith(kept + "|"):
                print(
                    f"   [ABC] Skipping descendant root "
                    f"'{node}' because '{kept}' already covers it."
                )
                is_descendant = True
                break

        if not is_descendant:
            unique_roots.append(node)
            seen.add(node)

    return unique_roots


def export_roots_to_abc(
    roots_list,
    fpath,
    start_f,
    end_f,
):
    """
    Export hierarchy-safe roots as Alembic and validate the output.
    """
    if not roots_list:
        raise RuntimeError(
            "No export roots supplied to AbcExport."
        )

    roots_list = hierarchy_safe_roots(roots_list)

    if not roots_list:
        raise RuntimeError(
            "No hierarchy-safe roots remain."
        )

    shading_records = []

    try:
        shading_records = consolidate_duplicate_shading_groups(
            roots_list
        )

        roots = " ".join(
            f'-root "{node}"'
            for node in roots_list
        )

        job_str = (
            f"-frameRange {start_f} {end_f} "
            f"{roots} "
            f"{ABC_EXPORT_FLAGS} "
            f'-file "{fpath}"'
        )

        if os.path.exists(fpath):
            try:
                os.remove(fpath)
            except Exception as exc:
                raise RuntimeError(
                    f"Cannot remove existing Alembic: "
                    f"{fpath}: {exc}"
                )

        print(
            "   [ABC] Namespace mode: source namespaces preserved for "
            "Maya lookup; actual AbcExport flag: -stripNamespaces"
        )
        print(
            "   [ABC] Naming: EP##_SH###_<ASSET>.abc | "
            "Namespace-free Alembic (-stripNamespaces)"
        )
        print(
            f"   [ABC] Exporting {len(roots_list)} root(s)"
        )
        print(
            "   [ABC] Hair-safe mode: preserving hair/facial-hair "
            "shading assignments"
        )

        if "-stripNamespaces" not in ABC_EXPORT_FLAGS:
            raise RuntimeError(
                "Production safety check failed: "
                "-stripNamespaces is missing from ABC_EXPORT_FLAGS."
            )

        cmds.AbcExport(
            j=job_str
        )

        if not os.path.exists(fpath):
            raise RuntimeError(
                f"AbcExport completed but file was not created: "
                f"{fpath}"
            )

        file_size = os.path.getsize(fpath)

        if file_size <= 0:
            try:
                os.remove(fpath)
            except Exception:
                pass

            raise RuntimeError(
                f"AbcExport produced an empty Alembic: "
                f"{fpath}"
            )

        print(
            f"   [ABC] Valid Alembic: "
            f"{file_size:,} bytes"
        )

        return fpath
    finally:
        restore_shading_groups(shading_records)


def export_selection_set(
    set_full_name,
    set_clean,
    shot_name,
    start_f,
    end_f,
    cache_root,
):
    """Export one character/cache objectSet."""
    try:
        print(
            f"   Resolving cache set: "
            f"'{set_full_name}'"
        )

        roots_list = get_export_roots(
            set_full_name
        )

        if not roots_list:
            print(
                f"   ERROR: Cache set "
                f"'{set_full_name}' resolved "
                f"to 0 exportable roots."
            )
            return None

        print(
            f"     Resolved "
            f"{len(roots_list)} export root(s)"
        )

        shot_cache_dir = os.path.join(
            cache_root,
            shot_name,
        )

        safe_makedirs(shot_cache_dir)

        shot_short = normalize_shot_short_name(
            shot_name
        )

        fname = canonical_cache_filename(
            shot_short,
            set_clean,
        )

        fpath = os.path.join(
            shot_cache_dir,
            fname,
        ).replace("\\", "/")

        print(
            f"   Exporting set "
            f"'{set_full_name}' -> {fpath}"
        )

        export_roots_to_abc(
            roots_list,
            fpath,
            start_f,
            end_f,
        )

        return fpath

    except Exception as exc:
        print(
            f"   ERROR exporting set "
            f"'{set_full_name}': "
            f"{type(exc).__name__}: {exc}"
        )
        return None


# ----------------------------------------------------------------------
# Prop detection/export
# ----------------------------------------------------------------------

def detect_prop_references():
    """
    Detect references under:
        .../Props/<PropName>/...
    """
    try:
        refs = cmds.file(
            query=True,
            reference=True,
        ) or []
    except Exception:
        refs = []

    props = []

    for ref_path in refs:
        normalized = ref_path.replace(
            "\\",
            "/",
        )

        match = re.search(
            r"/Props/([^/]+)/",
            normalized,
            re.IGNORECASE,
        )

        if match:
            props.append(
                (
                    match.group(1),
                    ref_path,
                )
            )

    return props


def get_prop_export_roots(ref_path):
    """Return hierarchy-safe top-level roots for a prop reference."""
    try:
        ref_node = cmds.file(
            ref_path,
            query=True,
            referenceNode=True,
        )
    except Exception as exc:
        print(
            f"   ERROR: Could not resolve "
            f"reference node for '{ref_path}': {exc}"
        )
        return []

    try:
        ref_nodes = set(
            cmds.referenceQuery(
                ref_node,
                nodes=True,
                dagPath=True,
            ) or []
        )
    except Exception as exc:
        print(
            f"   ERROR: Could not query reference "
            f"nodes for '{ref_path}': {exc}"
        )
        return []

    candidates = []
    seen = set()

    for node in ref_nodes:
        if not cmds.objExists(node):
            continue

        try:
            node_type = cmds.nodeType(node)
        except Exception:
            continue

        if node_type not in (
            "transform",
            "joint",
        ):
            continue

        long_node = (
            cmds.ls(
                node,
                long=True,
            ) or [node]
        )[0]

        if long_node not in seen:
            seen.add(long_node)
            candidates.append(long_node)

    candidate_set = set(candidates)

    top_candidates = []

    for node in candidates:
        ancestors = cmds.listRelatives(
            node,
            allParents=True,
            fullPath=True,
        ) or []

        has_reference_ancestor = any(
            ancestor in ref_nodes
            or ancestor in candidate_set
            for ancestor in ancestors
        )

        if not has_reference_ancestor:
            top_candidates.append(node)

    final_roots = []

    for node in sorted(
        top_candidates,
        key=lambda p: (p.count("|"), p),
    ):
        duplicate = False

        for root in final_roots:
            if node.startswith(root + "|"):
                print(
                    f"   [PROP ROOT] Removing descendant "
                    f"'{node}' because '{root}' is already "
                    f"an export root."
                )
                duplicate = True
                break

        if not duplicate:
            final_roots.append(node)

    print(
        f"   [PROP ROOT] Reference contains "
        f"{len(candidates)} transform/joint node(s); "
        f"using {len(final_roots)} hierarchy-safe root(s)."
    )

    return final_roots


def export_prop(
    prop_clean,
    ref_path,
    shot_name,
    start_f,
    end_f,
    cache_root,
):
    """Export one referenced prop as Alembic."""
    try:
        print(
            f"   Resolving prop reference: "
            f"'{ref_path}'"
        )

        roots_list = get_prop_export_roots(
            ref_path
        )

        if not roots_list:
            print(
                f"   ERROR: Prop '{prop_clean}' "
                f"resolved to 0 exportable roots."
            )
            return None

        shot_cache_dir = os.path.join(
            cache_root,
            shot_name,
        )

        safe_makedirs(shot_cache_dir)

        shot_short = normalize_shot_short_name(
            shot_name
        )

        fname = canonical_cache_filename(
            shot_short,
            prop_clean,
        )

        fpath = os.path.join(
            shot_cache_dir,
            fname,
        ).replace("\\", "/")

        print(
            f"   Exporting prop "
            f"'{prop_clean}' -> {fpath}"
        )

        export_roots_to_abc(
            roots_list,
            fpath,
            start_f,
            end_f,
        )

        if (
            not os.path.exists(fpath)
            or os.path.getsize(fpath) <= 0
        ):
            raise RuntimeError(
                f"Prop Alembic validation failed: "
                f"{fpath}"
            )

        print(
            f"   [PROP] OK -> {fpath} "
            f"({os.path.getsize(fpath):,} bytes)"
        )

        return fpath

    except Exception as exc:
        print(
            f"   ERROR exporting prop "
            f"'{prop_clean}': "
            f"{type(exc).__name__}: {exc}"
        )
        return None


# ----------------------------------------------------------------------
# Camera detection/export
# ----------------------------------------------------------------------

def get_export_cameras():
    """
    Find camera transforms whose short name is exactly unreal_cam.
    Supports namespaces.
    """
    cameras = []
    seen = set()

    camera_shapes = cmds.ls(
        type="camera",
        long=True,
    ) or []

    for shape in camera_shapes:
        parents = cmds.listRelatives(
            shape,
            parent=True,
            fullPath=True,
        ) or []

        if not parents:
            continue

        transform = parents[0]

        short_name = transform.split("|")[-1]

        if ":" in short_name:
            short_name = short_name.split(":")[-1]

        if short_name.lower() != "unreal_cam":
            continue

        if transform not in seen:
            seen.add(transform)
            cameras.append(transform)

    return cameras


def _fbx_mel(command):
    """Run an FBX MEL command."""
    try:
        return mel.eval(command)
    except Exception as exc:
        raise RuntimeError(
            f"FBX command failed: "
            f"{command} -> {exc}"
        )


def export_camera(
    cam_transform,
    shot_name,
    shot_file,
    start_f,
    end_f,
    cache_root,
):
    """
    Export unreal_cam as binary FBX 2018.

    Settings:
      Cameras ON
      Lights OFF
      Constraints OFF
      Input connections OFF
      Bake animation ON
      Y up
      FBX 2018
      Embedded textures ON
      Binary
      Export Selection
    """
    try:
        if not cmds.objExists(
            cam_transform
        ):
            raise RuntimeError(
                f"Camera transform does not exist: "
                f"{cam_transform}"
            )

        shapes = cmds.listRelatives(
            cam_transform,
            shapes=True,
            type="camera",
            fullPath=True,
        ) or []

        if not shapes:
            raise RuntimeError(
                f"No camera shape found under "
                f"{cam_transform}"
            )

        shot_cache_dir = os.path.join(
            cache_root,
            shot_name,
        )

        safe_makedirs(shot_cache_dir)

        shot_id = get_camera_export_id(
            shot_file,
            shot_name,
        )

        fname = f"{shot_id}_Cam.fbx"

        fpath = os.path.join(
            shot_cache_dir,
            fname,
        ).replace("\\", "/")

        print(
            f"   [CAMERA] Exporting: "
            f"{cam_transform}"
        )
        print(
            f"   [CAMERA] Frame range: "
            f"{start_f} - {end_f}"
        )
        print(
            f"   [CAMERA] Output: {fpath}"
        )

        cmds.select(
            clear=True
        )
        cmds.select(
            cam_transform,
            replace=True,
        )

        _fbx_mel(
            "FBXResetExport;"
        )

        _fbx_mel(
            "FBXExportCameras -v true;"
        )
        _fbx_mel(
            "FBXExportLights -v false;"
        )
        _fbx_mel(
            "FBXExportConstraints -v false;"
        )
        _fbx_mel(
            "FBXExportInputConnections -v false;"
        )

        _fbx_mel(
            "FBXExportBakeComplexAnimation -v true;"
        )
        _fbx_mel(
            f"FBXExportBakeComplexStart -v {float(start_f)};"
        )
        _fbx_mel(
            f"FBXExportBakeComplexEnd -v {float(end_f)};"
        )
        _fbx_mel(
            "FBXExportBakeComplexStep -v 1;"
        )

        _fbx_mel(
            "FBXExportUpAxis y;"
        )
        _fbx_mel(
            'FBXExportFileVersion -v "FBX201800";'
        )
        _fbx_mel(
            "FBXExportEmbeddedTextures -v true;"
        )
        _fbx_mel(
            "FBXExportSmoothingGroups -v true;"
        )
        _fbx_mel(
            "FBXExportHardEdges -v false;"
        )

        _fbx_mel(
            f'FBXExport -f "{fpath}" -s;'
        )

        if not os.path.exists(fpath):
            raise RuntimeError(
                f"FBX export completed but file "
                f"was not created: {fpath}"
            )

        print(
            f"   [CAMERA] OK -> {fpath}"
        )

        return fpath

    except Exception as exc:
        print(
            f"   ERROR exporting Unreal camera "
            f"'{cam_transform}': "
            f"{type(exc).__name__}: {exc}"
        )
        return None


# ----------------------------------------------------------------------
# Environment detection
# ----------------------------------------------------------------------

def detect_environment_set():
    """
    Detect:
        .../SETS/<SetName>/...
    from scene references.
    """
    try:
        refs = cmds.file(
            query=True,
            reference=True,
        ) or []
    except Exception:
        refs = []

    for ref_path in refs:
        normalized = ref_path.replace(
            "\\",
            "/",
        )

        match = re.search(
            r"/SETS/([^/]+)/",
            normalized,
            re.IGNORECASE,
        )

        if match:
            return match.group(1)

    return None


# ----------------------------------------------------------------------
# Manifest / shot-to-set
# ----------------------------------------------------------------------

def write_shot_manifest(
    shot_name,
    shot_short,
    start_f,
    end_f,
    camera_fbx,
    abc_paths,
    environment_set,
    cache_root,
):
    """Write shot_manifest.json."""
    shot_cache_dir = os.path.join(
        cache_root,
        shot_name,
    )

    safe_makedirs(shot_cache_dir)

    manifest_path = os.path.join(
        shot_cache_dir,
        "shot_manifest.json",
    )

    manifest = {
        "shot_name": shot_name,
        "shot_short": shot_short,
        "start_frame": start_f,
        "end_frame": end_f,
        "camera_fbx": (
            camera_fbx.replace("\\", "/")
            if camera_fbx
            else None
        ),
        "abc_caches": [
            p.replace("\\", "/")
            for p in abc_paths
        ],
        "environment_set": environment_set,
        "environment_set_note": (
            "The animation scene references a lightweight "
            "grey-lambert DUMMY version of the set. "
            "The fully textured/lit APPROVED version is "
            "under D:/TTB/assets/SETS_FOR_UE/."
        ),
    }

    try:
        with open(
            manifest_path,
            "w",
            encoding="utf-8",
        ) as fh:
            json.dump(
                manifest,
                fh,
                indent=2,
            )

        print(
            f"   [MANIFEST] Wrote: "
            f"{manifest_path}"
        )

        return manifest_path

    except Exception as exc:
        print(
            f"   [MANIFEST] WARNING: Failed "
            f"to write manifest: {exc}"
        )
        return None


def update_shot_to_set_map(
    shot_short,
    environment_set,
    map_path,
):
    """Add a missing shot->UE level mapping."""
    if not map_path:
        return

    if not environment_set:
        print(
            "   [SHOT_TO_SET] WARNING: No environment "
            "set detected; manual entry required."
        )
        return

    try:
        if os.path.exists(map_path):
            with open(
                map_path,
                "r",
                encoding="utf-8",
            ) as fh:
                shot_map = json.load(fh)
        else:
            shot_map = {}

    except Exception as exc:
        print(
            f"   [SHOT_TO_SET] WARNING: Could not read "
            f"{map_path}: {exc}"
        )
        return

    if shot_short in shot_map:
        return

    ue_level_path = (
        f"/Game/Environments/"
        f"{environment_set}/"
        f"{environment_set}_Master"
    )

    shot_map[shot_short] = ue_level_path

    try:
        with open(
            map_path,
            "w",
            encoding="utf-8",
        ) as fh:
            json.dump(
                shot_map,
                fh,
                indent=2,
                sort_keys=True,
            )

        print(
            f"   [SHOT_TO_SET] Added "
            f"'{shot_short}' -> "
            f"'{ue_level_path}'"
        )

    except Exception as exc:
        print(
            f"   [SHOT_TO_SET] WARNING: Could not "
            f"write {map_path}: {exc}"
        )


# ----------------------------------------------------------------------
# Complete-shot Hardware 2.0 verification
# ----------------------------------------------------------------------

def verify_all_exports_in_one_scene(
    abc_paths,
    fbx_path,
    shot_name,
    start_f,
    end_f,
    cache_root,
):
    """
    Import all successful Alembics + exported Unreal camera into a
    clean Maya scene and render one complete-shot Hardware 2.0 MOV.

    Intermediate frames and temporary Maya scene are deleted after MOV
    creation.
    """
    try:
        if not abc_paths:
            print(
                "   [VERIFY] No Alembic caches; "
                "skipping verification."
            )
            return None

        if not fbx_path or not os.path.exists(
            fbx_path
        ):
            print(
                "   [VERIFY] Unreal camera FBX "
                "not available; skipping."
            )
            return None

        ffmpeg = find_ffmpeg()

        if not ffmpeg:
            raise RuntimeError(
                "ffmpeg.exe could not be found. "
                "Set FFMPEG_EXE at the top of this script "
                "or configure FFMPEG_PATH/PATH."
            )

        print(
            "   [VERIFY] Starting complete-shot "
            "Hardware 2.0 verification..."
        )

        cmds.file(
            new=True,
            force=True,
        )

        try:
            cmds.loadPlugin(
                "AbcImport",
                quiet=True,
            )
        except Exception:
            pass

        # Import all Alembics.
        imported_count = 0

        for abc_path in abc_paths:
            if not abc_path or not os.path.exists(
                abc_path
            ):
                print(
                    f"   [VERIFY] WARNING: Missing "
                    f"Alembic: {abc_path}"
                )
                continue

            print(
                f"   [VERIFY] Importing: "
                f"{os.path.basename(abc_path)}"
            )

            # IMPORTANT V20 FIX:
            # V19 Alembics use -stripNamespaces. Multiple character/prop
            # caches can therefore contain identical leaf node names.
            # Do NOT use connect="/" here: it can reconnect later Alembics
            # onto nodes imported by an earlier cache, causing geometry such
            # as hair/eyelashes to disappear in the verification render.
            # Import each Alembic as independent geometry into the clean
            # verification scene and let Maya resolve any DAG name clashes.
            cmds.AbcImport(
                abc_path,
                mode="import",
                fitTimeRange=False,
            )

            imported_count += 1

        print(
            f"   [VERIFY] Imported "
            f"{imported_count} Alembic cache(s)."
        )

        # Detect cameras before/after FBX import.
        cameras_before = set(
            cmds.listRelatives(
                cmds.ls(type="camera"),
                parent=True,
                fullPath=True,
            ) or []
        )

        print(
            f"   [VERIFY] Importing camera: "
            f"{os.path.basename(fbx_path)}"
        )

        cmds.file(
            fbx_path,
            i=True,
            type="FBX",
            ignoreVersion=True,
            ra=True,
            mergeNamespacesOnClash=False,
            options="v=0;",
        )

        cameras_after = set(
            cmds.listRelatives(
                cmds.ls(type="camera"),
                parent=True,
                fullPath=True,
            ) or []
        )

        new_cameras = sorted(
            cameras_after - cameras_before
        )

        verify_camera = None

        if new_cameras:
            unreal_named = [
                c
                for c in new_cameras
                if "unreal_cam" in c.lower()
            ]

            verify_camera = (
                unreal_named[0]
                if unreal_named
                else new_cameras[0]
            )

        if not verify_camera:
            all_cameras = cmds.listRelatives(
                cmds.ls(type="camera"),
                parent=True,
                fullPath=True,
            ) or []

            unreal_named = [
                c
                for c in all_cameras
                if "unreal_cam" in c.lower()
            ]

            if unreal_named:
                verify_camera = unreal_named[0]

        if not verify_camera:
            raise RuntimeError(
                "Could not identify imported Unreal camera."
            )

        print(
            f"   [VERIFY] Render camera: "
            f"{verify_camera}"
        )

        width = 960
        height = 540

        cmds.playbackOptions(
            min=start_f,
            max=end_f,
            animationStartTime=start_f,
            animationEndTime=end_f,
        )

        cmds.currentTime(
            start_f,
            edit=True,
        )

        # Hardware 2.0 renderer.
        cmds.setAttr(
            "defaultRenderGlobals.currentRenderer",
            "mayaHardware2",
            type="string",
        )

        try:
            cmds.setAttr(
                "defaultResolution.width",
                width,
            )
            cmds.setAttr(
                "defaultResolution.height",
                height,
            )
            cmds.setAttr(
                "defaultResolution.deviceAspectRatio",
                float(width) / float(height),
            )
        except Exception:
            pass

        try:
            cmds.setAttr(
                "hardwareRenderingGlobals.multiSampleEnable",
                1,
            )
            cmds.setAttr(
                "hardwareRenderingGlobals.lineAAEnable",
                1,
            )
            cmds.setAttr(
                "hardwareRenderingGlobals.motionBlurEnable",
                0,
            )
            cmds.setAttr(
                "hardwareRenderingGlobals.ssaoEnable",
                0,
            )
        except Exception:
            pass

        # PNG sequence naming.
        try:
            cmds.setAttr(
                "defaultRenderGlobals.imageFormat",
                32,
            )
            cmds.setAttr(
                "defaultRenderGlobals.animation",
                1,
            )
            cmds.setAttr(
                "defaultRenderGlobals.outFormatControl",
                0,
            )
            cmds.setAttr(
                "defaultRenderGlobals.putFrameBeforeExt",
                1,
            )
            cmds.setAttr(
                "defaultRenderGlobals.periodInExt",
                1,
            )
            cmds.setAttr(
                "defaultRenderGlobals.extensionPadding",
                4,
            )
        except Exception:
            pass

        # Render only imported Unreal camera.
        all_renderable_cameras = cmds.listRelatives(
            cmds.ls(type="camera"),
            parent=True,
            fullPath=True,
        ) or []

        for cam in all_renderable_cameras:
            try:
                cmds.setAttr(
                    cam + ".renderable",
                    0,
                )
            except Exception:
                pass

        try:
            cmds.setAttr(
                verify_camera + ".renderable",
                1,
            )
        except Exception as exc:
            raise RuntimeError(
                f"Could not make Unreal camera "
                f"renderable: {exc}"
            )

        # Verification lights.
        try:
            cmds.directionalLight(
                name="VERIFY_HW2_KeyLight",
                rotation=(-35.0, 35.0, 0.0),
                intensity=1.5,
            )

            cmds.directionalLight(
                name="VERIFY_HW2_FillLight",
                rotation=(-20.0, -145.0, 0.0),
                intensity=0.625,
            )

            cmds.ambientLight(
                name="VERIFY_HW2_AmbientFill",
                intensity=0.35,
                ambientShade=0,
            )

        except Exception as exc:
            print(
                f"   [VERIFY] WARNING: Could not create "
                f"verification lights: {exc}"
            )

        verify_dir = os.path.join(
            cache_root,
            shot_name,
        )

        safe_makedirs(
            verify_dir
        )

        verify_scene = os.path.join(
            verify_dir,
            f"{shot_name}_VERIFY_TEMP.ma",
        ).replace("\\", "/")

        cmds.file(
            rename=verify_scene
        )

        cmds.file(
            save=True,
            type="mayaAscii",
        )

        print(
            f"   [VERIFY] Scene saved: "
            f"{verify_scene}"
        )

        render_root = os.path.join(
            verify_dir,
            f"{shot_name}_VERIFY_RENDER",
        )

        safe_makedirs(
            render_root
        )

        render_exe = os.path.join(
            os.path.dirname(sys.executable),
            "Render.exe",
        )

        if not os.path.exists(
            render_exe
        ):
            raise RuntimeError(
                f"Maya Render.exe not found: "
                f"{render_exe}"
            )

        print(
            f"   [VERIFY] Hardware 2.0 render: "
            f"frames {start_f} - {end_f}"
        )

        render_cmd = [
            render_exe,
            "-r",
            "hw2",
            "-s",
            str(int(start_f)),
            "-e",
            str(int(end_f)),
            "-cam",
            verify_camera,
            "-rd",
            render_root,
            verify_scene,
        ]

        print(
            "   [VERIFY] Render command:"
        )
        print(
            "   " + " ".join(render_cmd)
        )

        render_process = subprocess.Popen(
            render_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True,
        )

        render_output, _ = (
            render_process.communicate()
        )

        if render_output:
            for line in render_output.splitlines():
                print(
                    "   [HW2] " + line
                )

        if render_process.returncode != 0:
            raise RuntimeError(
                "Hardware 2.0 render failed "
                f"with exit code "
                f"{render_process.returncode}"
            )

        # Find rendered frames.
        frame_file_re = re.compile(
            r"\.(png|exr|jpg|jpeg|tif|tiff)"
            r"(\.\d+)?$",
            re.IGNORECASE,
        )

        frame_files = []

        for root, _, files in os.walk(
            render_root
        ):
            for filename in files:
                if frame_file_re.search(
                    filename
                ):
                    frame_files.append(
                        os.path.join(
                            root,
                            filename,
                        )
                    )

        frame_files.sort()

        expected_count = int(
            end_f - start_f + 1
        )

        if len(frame_files) < expected_count:
            raise RuntimeError(
                f"Hardware 2.0 rendered "
                f"{len(frame_files)} frame(s), "
                f"expected {expected_count}."
            )

        print(
            f"   [VERIFY] Rendered "
            f"{len(frame_files)} frame(s)."
        )

        # Determine FFmpeg input pattern.
        first_frame = frame_files[0]
        first_name = os.path.basename(
            first_frame
        )

        match = re.search(
            r"(\d+)(?=\.[^.]+$)",
            first_name,
        )

        if not match:
            match = re.search(
                r"(\d+)$",
                first_name,
            )

        if not match:
            raise RuntimeError(
                f"Could not determine frame "
                f"number pattern from "
                f"{first_frame}"
            )

        digits = len(
            match.group(1)
        )

        frame_pattern_name = (
            first_name[:match.start(1)]
            + f"%0{digits}d"
            + first_name[match.end(1):]
        )

        frame_pattern = os.path.join(
            os.path.dirname(first_frame),
            frame_pattern_name,
        )

        movie_path = os.path.join(
            verify_dir,
            f"{shot_name}_verify.mov",
        ).replace("\\", "/")

        fps = 24

        print(
            f"   [VERIFY] Encoding MOV: "
            f"{width}x{height} @ {fps}fps"
        )

        ffmpeg_cmd = [
            ffmpeg,
            "-y",
            "-framerate",
            str(fps),
            "-start_number",
            str(int(start_f)),
            "-i",
            frame_pattern,
            "-vf",
            f"scale={width}:{height}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-r",
            str(fps),
            movie_path,
        ]

        ffmpeg_process = subprocess.Popen(
            ffmpeg_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True,
        )

        ffmpeg_output, _ = (
            ffmpeg_process.communicate()
        )

        if ffmpeg_output:
            for line in ffmpeg_output.splitlines()[-8:]:
                print(
                    "   [FFMPEG] " + line
                )

        if (
            ffmpeg_process.returncode != 0
            or not os.path.exists(movie_path)
        ):
            raise RuntimeError(
                "ffmpeg failed to create "
                "verification MOV."
            )

        print(
            f"   [VERIFY] OK -> {movie_path}"
        )

        # Clean intermediate files.
        try:
            shutil.rmtree(
                render_root,
                ignore_errors=True,
            )

            if os.path.exists(
                verify_scene
            ):
                os.remove(
                    verify_scene
                )

            print(
                "   [VERIFY] Cleaned intermediate "
                "render frames and temp scene."
            )

        except Exception as exc:
            print(
                f"   [VERIFY] WARNING: Cleanup failed: "
                f"{exc}"
            )

        return movie_path

    except Exception as exc:
        print(
            f"   ERROR during complete-shot "
            f"Hardware 2.0 verification: "
            f"{type(exc).__name__}: {exc}"
        )
        return None


# ----------------------------------------------------------------------
# Per-shot processing
# ----------------------------------------------------------------------

def process_shot_file(
    shot_file,
    shots_root,
    cache_root,
    start_frame_override=None,
    end_frame_override=None,
    skip_verification=False,
    dry_run=False,
    shot_to_set_map=None,
):
    """Process one Maya shot from beginning to end."""
    shot_name = derive_shot_name(
        shot_file,
        shots_root,
    )

    result = {
        "shot_file": shot_file,
        "shot_name": shot_name,
        "status": "pending",
        "exported_sets": [],
        "exported_cameras": [],
        "verification_pbs": [],
        "errors": [],
        "started_at": datetime.datetime.now().isoformat(
            timespec="seconds"
        ),
    }

    try:
        print(
            f"  [SHOT] Opening: {shot_file}"
        )

        cmds.file(
            new=True,
            force=True,
        )

        open_result = cmds.file(
            shot_file,
            open=True,
            force=True,
        )

        if not open_result:
            raise RuntimeError(
                f"Could not open shot file: "
                f"{shot_file}"
            )

        if not cmds.ls():
            raise RuntimeError(
                f"Scene appears empty after opening: "
                f"{shot_file}"
            )

        # Required plugins.
        for plugin in (
            "AbcExport",
            "AbcImport",
        ):
            try:
                cmds.loadPlugin(
                    plugin,
                    quiet=True,
                )
            except Exception as exc:
                raise RuntimeError(
                    f"Could not load Maya plugin "
                    f"{plugin}: {exc}"
                )

        fbx_loaded = False

        for fbx_plugin in (
            "fbxmaya",
            "fbxmio",
        ):
            try:
                cmds.loadPlugin(
                    fbx_plugin,
                    quiet=True,
                )
                fbx_loaded = True
                break
            except Exception:
                continue

        if not fbx_loaded:
            print(
                "  WARNING: FBX plugin could not be "
                "loaded explicitly. Camera export "
                "may fail."
            )

        if mel is None:
            raise RuntimeError(
                "maya.mel is unavailable."
            )

        # Frame range.
        if start_frame_override is not None:
            start_f = start_frame_override
        else:
            start_f = cmds.playbackOptions(
                q=True,
                minTime=True,
            )

        if end_frame_override is not None:
            end_f = end_frame_override
        else:
            end_f = cmds.playbackOptions(
                q=True,
                maxTime=True,
            )

        print(
            f"  Frame range: {start_f} - {end_f}"
        )

        # Environment.
        environment_set = (
            detect_environment_set()
        )

        if environment_set:
            print(
                f"  Environment set: "
                f"{environment_set}"
            )
        else:
            print(
                "  WARNING: Environment set not detected."
            )

        # Smooth controls.
        _, smooth_failed = (
            prepare_smooth_attributes_for_export()
        )

        if smooth_failed:
            result["errors"].append(
                f"Failed to prepare "
                f"{len(smooth_failed)} smooth "
                f"attribute(s)"
            )

        # --------------------------------------------------------------
        # Cache sets
        # --------------------------------------------------------------
        cache_sets = get_cache_sets()

        print(
            f"  Found {len(cache_sets)} "
            f"cache set(s)."
        )

        for set_full, set_clean in cache_sets:
            if dry_run:
                print(
                    f"   [DRY-RUN] Would export "
                    f"set '{set_full}'"
                )

                result["exported_sets"].append(
                    (set_clean, None)
                )
                continue

            abc_path = export_selection_set(
                set_full,
                set_clean,
                shot_name,
                start_f,
                end_f,
                cache_root,
            )

            if abc_path:
                result["exported_sets"].append(
                    (set_clean, abc_path)
                )
            else:
                result["errors"].append(
                    f"Failed to export set "
                    f"'{set_full}'"
                )

        # --------------------------------------------------------------
        # Props
        # --------------------------------------------------------------
        prop_refs = (
            detect_prop_references()
        )

        if prop_refs:
            print(
                f"  Found {len(prop_refs)} "
                f"prop reference(s)."
            )

        prop_name_counts = {}

        for prop_name, ref_path in prop_refs:
            prop_name_counts[prop_name] = (
                prop_name_counts.get(
                    prop_name,
                    0,
                ) + 1
            )

            instance_num = (
                prop_name_counts[prop_name]
            )

            prop_clean = (
                prop_name
                if instance_num == 1
                else f"{prop_name}_{instance_num}"
            )

            if dry_run:
                print(
                    f"   [DRY-RUN] Would export "
                    f"prop '{prop_clean}'"
                )

                result["exported_sets"].append(
                    (prop_clean, None)
                )

                continue

            abc_path = export_prop(
                prop_clean,
                ref_path,
                shot_name,
                start_f,
                end_f,
                cache_root,
            )

            if abc_path:
                result["exported_sets"].append(
                    (prop_clean, abc_path)
                )
            else:
                result["errors"].append(
                    f"Failed to export prop "
                    f"'{prop_clean}'"
                )

        # --------------------------------------------------------------
        # Cameras
        # --------------------------------------------------------------
        cameras = get_export_cameras()

        print(
            f"  Found {len(cameras)} "
            f"unreal_cam camera(s)."
        )

        for cam in cameras:
            if dry_run:
                print(
                    f"   [DRY-RUN] Would export "
                    f"camera '{cam}'"
                )

                result["exported_cameras"].append(
                    cam
                )

                continue

            fb_path = export_camera(
                cam,
                shot_name,
                shot_file,
                start_f,
                end_f,
                cache_root,
            )

            if fb_path:
                result["exported_cameras"].append(
                    (cam, fb_path)
                )
            else:
                result["errors"].append(
                    f"Failed to export camera "
                    f"'{cam}'"
                )

        # --------------------------------------------------------------
        # Collect paths
        # --------------------------------------------------------------
        abc_paths = [
            item[1]
            for item in result["exported_sets"]
            if isinstance(item, (tuple, list))
            and len(item) >= 2
            and item[1]
        ]

        camera_fbx = None

        if result["exported_cameras"]:
            first_camera = (
                result["exported_cameras"][0]
            )

            if (
                isinstance(
                    first_camera,
                    (tuple, list),
                )
                and len(first_camera) >= 2
            ):
                camera_fbx = first_camera[1]

        # --------------------------------------------------------------
        # Manifest
        # --------------------------------------------------------------
        if not dry_run and (
            abc_paths or camera_fbx
        ):
            shot_short = (
                normalize_shot_short_name(
                    shot_name
                )
            )

            write_shot_manifest(
                shot_name,
                shot_short,
                start_f,
                end_f,
                camera_fbx,
                abc_paths,
                environment_set,
                cache_root,
            )

            update_shot_to_set_map(
                shot_short,
                environment_set,
                shot_to_set_map,
            )

        # --------------------------------------------------------------
        # Verification
        # --------------------------------------------------------------
        if (
            not skip_verification
            and not dry_run
        ):
            print(
                "   [VERIFY] Starting complete-shot "
                "verification..."
            )

            pb_path = (
                verify_all_exports_in_one_scene(
                    abc_paths,
                    camera_fbx,
                    shot_name,
                    start_f,
                    end_f,
                    cache_root,
                )
            )

            if pb_path:
                result["verification_pbs"].append(
                    pb_path
                )
            else:
                result["errors"].append(
                    "Complete-shot verification failed"
                )

        # --------------------------------------------------------------
        # Status
        # --------------------------------------------------------------
        if dry_run:
            result["status"] = "success"

        elif result["errors"]:
            if (
                result["exported_sets"]
                or result["exported_cameras"]
            ):
                result["status"] = "partial"
            else:
                result["status"] = "failed"

            result["error"] = "; ".join(
                result["errors"]
            )

        elif (
            result["exported_sets"]
            or result["exported_cameras"]
        ):
            result["status"] = "success"

        else:
            result["status"] = "failed"
            result["error"] = (
                "No sets or cameras exported."
            )

    except Exception as exc:
        result["status"] = "error"
        result["error"] = (
            f"{type(exc).__name__}: {exc}"
        )

        print(
            f"  ERROR processing shot: {exc}"
        )

        traceback.print_exc()

    finally:
        result["finished_at"] = (
            datetime.datetime.now().isoformat(
                timespec="seconds"
            )
        )

        try:
            cmds.file(
                new=True,
                force=True,
            )
        except Exception:
            pass

    return result


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description=(
            "Standalone Kechua batch exporter: "
            "Alembic cache sets + props + "
            "Unreal camera FBX + optional "
            "Hardware 2.0 verification MOV."
        )
    )

    parser.add_argument(
        "--shots_root",
        required=True,
        help="Root folder containing approved Maya shots.",
    )

    parser.add_argument(
        "--cache_root",
        required=True,
        help="Root folder for exported shot caches.",
    )

    parser.add_argument(
        "--pattern",
        default="*.mb",
        help="Maya file pattern. Default: *.mb",
    )

    parser.add_argument(
        "--start_frame",
        type=float,
        help="Override start frame for all shots.",
    )

    parser.add_argument(
        "--end_frame",
        type=float,
        help="Override end frame for all shots.",
    )

    parser.add_argument(
        "--skip_verification",
        action="store_true",
        help="Skip complete-shot Hardware 2.0 verification MOV.",
    )

    parser.add_argument(
        "--dry_run",
        action="store_true",
        help="Show actions without writing exports.",
    )

    parser.add_argument(
        "--log",
        help="Optional batch log file.",
    )

    parser.add_argument(
        "--shot_to_set_map",
        default=None,
        help=(
            "Optional shot_to_set.json path. "
            "Existing entries are never overwritten."
        ),
    )

    args = parser.parse_args()

    shots_root = os.path.abspath(
        args.shots_root
    )

    cache_root = os.path.abspath(
        args.cache_root
    )

    if not os.path.isdir(
        shots_root
    ):
        print(
            f"ERROR: shots_root not found: "
            f"{shots_root}"
        )
        sys.exit(1)

    if not os.path.isdir(
        cache_root
    ):
        print(
            f"ERROR: cache_root not found: "
            f"{cache_root}"
        )
        sys.exit(1)

    # --------------------------------------------------------------
    # Find Maya files recursively.
    # --------------------------------------------------------------
    recursive_pattern = os.path.join(
        shots_root,
        "**",
        args.pattern,
    )

    flat_pattern = os.path.join(
        shots_root,
        args.pattern,
    )

    shot_files = glob.glob(
        recursive_pattern,
        recursive=True,
    )

    shot_files += glob.glob(
        flat_pattern,
        recursive=False,
    )

    shot_files = list(
        dict.fromkeys(
            shot_files
        )
    )

    shot_files = [
        f
        for f in shot_files
        if f.lower().endswith(
            (".mb", ".ma")
        )
    ]

    shot_files.sort()

    if not shot_files:
        print(
            f"No Maya files found matching "
            f"'{args.pattern}' under "
            f"{shots_root}"
        )
        sys.exit(0)

    print(
        f"Found {len(shot_files)} "
        f"shot file(s). Starting batch..."
    )

    if args.dry_run:
        print(
            "*** DRY RUN - no files will be written ***"
        )

    # --------------------------------------------------------------
    # Logging
    # --------------------------------------------------------------
    log_fh = None

    if args.log:
        log_arg = args.log

        # Windows CMD expands %date...% expressions before Python sees
        # them, but malformed/portable command strings can arrive here
        # literally. Never allow those tokens to become invalid Windows
        # filenames. Replace any such tokenized date path with YYYYMMDD.
        if "%date" in log_arg.lower():
            log_arg = re.sub(
                r"%date[^%]*%",
                "",
                log_arg,
                flags=re.IGNORECASE,
            )
            directory = os.path.dirname(log_arg)
            basename = os.path.basename(log_arg)
            stamp = datetime.datetime.now().strftime("%Y%m%d")
            basename = re.sub(
                r"batch_export_.*?\.log$",
                f"batch_export_{stamp}.log",
                basename,
                flags=re.IGNORECASE,
            )
            log_arg = os.path.join(directory, basename)

        log_path = os.path.abspath(
            log_arg
        )

        log_dir = os.path.dirname(
            log_path
        )

        if log_dir:
            safe_makedirs(
                log_dir
            )

        log_fh = open(
            log_path,
            "w",
            encoding="utf-8",
        )

    def log(message):
        print(message)

        if log_fh:
            log_fh.write(
                message + "\n"
            )
            log_fh.flush()

    log(
        "Batch started at "
        + datetime.datetime.now().isoformat(
            timespec="seconds"
        )
    )

    log(
        f"shots_root: {shots_root}"
    )

    log(
        f"cache_root: {cache_root}"
    )

    log(
        f"pattern: {args.pattern}"
    )

    log(
        f"skip_verification: "
        f"{args.skip_verification}"
    )

    log(
        f"dry_run: {args.dry_run}"
    )

    log("-" * 70)

    summary = {
        "total": len(shot_files),
        "success": 0,
        "partial": 0,
        "failed": 0,
        "total_sets": 0,
        "total_cameras": 0,
        "total_verification": 0,
        "errors": [],
    }

    # --------------------------------------------------------------
    # Process shots
    # --------------------------------------------------------------
    for index, shot_file in enumerate(
        shot_files,
        1,
    ):
        log(
            f"[{index}/{len(shot_files)}] "
            f"Processing: {shot_file}"
        )

        result = process_shot_file(
            shot_file,
            shots_root,
            cache_root,
            start_frame_override=(
                args.start_frame
            ),
            end_frame_override=(
                args.end_frame
            ),
            skip_verification=(
                args.skip_verification
            ),
            dry_run=args.dry_run,
            shot_to_set_map=(
                args.shot_to_set_map
            ),
        )

        status = result["status"]

        if status == "success":
            summary["success"] += 1

        elif status == "partial":
            summary["partial"] += 1

        else:
            summary["failed"] += 1

        summary["total_sets"] += len(
            result["exported_sets"]
        )

        summary["total_cameras"] += len(
            result["exported_cameras"]
        )

        summary["total_verification"] += len(
            result["verification_pbs"]
        )

        if result.get("error"):
            summary["errors"].append(
                {
                    "file": shot_file,
                    "error": result["error"],
                }
            )

        log(
            f"   RESULT: {status.upper()} | "
            f"sets/props: "
            f"{len(result['exported_sets'])} | "
            f"cameras: "
            f"{len(result['exported_cameras'])} | "
            f"verification: "
            f"{len(result['verification_pbs'])}"
        )

        if result.get("error"):
            log(
                f"   ERROR: {result['error']}"
            )

    # --------------------------------------------------------------
    # Summary
    # --------------------------------------------------------------
    log("-" * 70)

    log(
        "Batch finished at "
        + datetime.datetime.now().isoformat(
            timespec="seconds"
        )
    )

    log(
        f"Total shots: {summary['total']} | "
        f"Success: {summary['success']} | "
        f"Partial: {summary['partial']} | "
        f"Failed: {summary['failed']}"
    )

    log(
        f"Total Alembic exports: "
        f"{summary['total_sets']}"
    )

    log(
        f"Total camera FBX exports: "
        f"{summary['total_cameras']}"
    )

    log(
        f"Total verification MOVs: "
        f"{summary['total_verification']}"
    )

    if summary["errors"]:
        log("Errors:")

        for error in summary["errors"]:
            log(
                f"  - {error['file']}: "
                f"{error['error']}"
            )

    if log_fh:
        log_fh.close()

    # Non-zero if any shot did not finish completely.
    sys.exit(
        1
        if summary["failed"] or summary["partial"]
        else 0
    )


if __name__ == "__main__":
    main()
