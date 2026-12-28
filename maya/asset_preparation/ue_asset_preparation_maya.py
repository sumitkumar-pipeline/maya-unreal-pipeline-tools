# -*- coding: utf-8 -*-
# UE ASSET PREPARATION TOOL - Maya 2022
# v3: locked default-shader rescue + explicit face assignment
#
# WHAT CHANGED FROM v2 (read this before running on production assets)
#   v2 refused any mesh whose material lived on the DEFAULT shading groups
#   (initialShadingGroup / initialParticleSE). Those meshes are the ones Unreal
#   imports with no material slot, and they are exactly the ones whose
#   membership connection is stored LOCKED in the .ma:
#
#       connectAttr "Googles_GeoShape.iog" ":initialShadingGroup.dsm" -l on -na;
#
#   `-l on` is a locked connection, so `sets -e -forceElement` fails with
#   "Destination is locked". v3 therefore:
#
#   1. Detects a default-only mesh instead of raising.
#   2. REMOVES THE LOCK by three escalating mechanisms, in this order:
#        a. unlock connection locks on the shape, then on the shading group
#           (this is enough for the `connectAttr -l on` case above)
#        b. break the specific iog -> dagSetMembers plug if the lock persists
#        c. per-face fallback assignment
#   3. Assigns UE_Default_Lambert_SG to every face, so Unreal gets a real
#      material slot instead of the locked default.
#   4. Optionally (KEEP_DEFAULT_LAMBERT) leaves that lambert on the mesh.
#      Default is True - a mesh with no material cannot export usefully.
#
#   Side effect, stated plainly: connexion locks on the touched shape and on the
#   default shading group are turned off in this session. Node/tranform locks
#   (.tx/.ty/.rz ...) are NOT touched - those belong to the rig.
#
# Every mesh reports which mechanism was needed, and any mesh that could not be
# fixed is listed at the end instead of silently passing.

import re
import traceback
import maya.cmds as cmds

TEMP_MAT = "UE_Default_Lambert"
TEMP_SG = "UE_Default_Lambert_SG"

DEFAULT_SGS = ("initialShadingGroup", "initialParticleSE")

# Leave the default lambert on meshes that had no real material.
# Set to False to restore the default shading group instead (Unreal will then
# import the mesh with no material slot - usually what you do NOT want).
KEEP_DEFAULT_LAMBERT = True

# Batch size for per-face fallback assignment.
FACE_CHUNK = 2000

STATS = {
    "default_only": [],      # meshes that were fully on a default SG
    "partial_default": [],   # meshes partly on a default SG
    "needed_plug_break": [],
    "needed_chunk_fallback": [],
    "failed": [],
}


def log(msg=""):
    print("[UE_PREP] " + str(msg))


def short_name(node):
    return str(node).split("|")[-1]


def leaf_without_namespace(node):
    return short_name(node).split(":")[-1]


def is_default_sg(sg):
    return short_name(sg) in DEFAULT_SGS


def material_from_sg(sg):
    conns = cmds.listConnections(
        sg + ".surfaceShader",
        source=True,
        destination=False
    ) or []
    return conns[0] if conns else None


def unreal_sg_name(material):
    name = leaf_without_namespace(material)

    if name.lower().endswith("_sg"):
        return name

    return name + "_SG"


def mesh_identifiers(shape):
    ids = set()

    ids.add(short_name(shape))
    ids.add(leaf_without_namespace(shape))

    parents = cmds.listRelatives(shape, parent=True, fullPath=True) or []

    for parent in parents:
        ids.add(short_name(parent))
        ids.add(leaf_without_namespace(parent))

    return ids


def component_mesh_name(component):
    if ".f[" not in str(component):
        return None

    return str(component).split(".f[", 1)[0]


def expand_face_members(members, shape):
    valid_names = mesh_identifiers(shape)
    faces = set()

    for member in members or []:

        member = str(member)

        if ".f[" not in member:
            continue

        mesh_part = component_mesh_name(member)

        if not mesh_part:
            continue

        mesh_leaf = short_name(mesh_part)
        mesh_leaf_no_ns = leaf_without_namespace(mesh_part)

        if mesh_leaf not in valid_names and mesh_leaf_no_ns not in valid_names:
            continue

        match = re.search(r"\.f\[(\d+)(?::(\d+))?\]", member)

        if not match:
            continue

        start = int(match.group(1))
        end = int(match.group(2) or start)

        if end < start:
            start, end = end, start

        for index in range(start, end + 1):
            faces.add(index)

    return faces


def sg_members(sg):
    return cmds.sets(sg, query=True, nodesOnly=False) or []


def get_sg_face_data(sg, shape):
    members = sg_members(sg)
    explicit_faces = expand_face_members(members, shape)

    transform = cmds.listRelatives(shape, parent=True, fullPath=True) or []
    transform = transform[0] if transform else None

    object_names = set(mesh_identifiers(shape))
    object_level = False

    for member in members:

        member = str(member)

        if ".f[" in member:
            continue

        if short_name(member) in object_names:
            object_level = True
            break

        if transform and member == transform:
            object_level = True
            break

    return explicit_faces, object_level


# ---------------------------------------------------------------- locks ----

def is_referenced(node):
    try:
        return bool(cmds.referenceQuery(node, inr=True))
    except Exception:
        return False


def connection_locked(attr):
    try:
        return bool(cmds.connectionInfo(attr, isLocked=True))
    except Exception:
        return False


def any_connection_locked(node):
    """True if any connection on this node reports locked."""
    for attr in (node + ".iog", node + ".dsm", node + ".surfaceShader", node + ".og"):
        if connection_locked(attr):
            return True
    return False


def unlock_default_shading_group():
    """
    THE ACTUAL FIX, verified on Mike WinterKit_Rig.ma in Maya 2022.

    `initialShadingGroup` is a READ-ONLY node with lockUnpublished=True. The .ma
    stores its memberships as locked connections:

        connectAttr "Googles_GeoShape.iog" ":initialShadingGroup.dsm" -l on -na;

    While the node is lockUnpublished, Maya refuses to unlock or disconnect those
    plugs - the error reads "Destination is locked", and setAttr says "unpublished
    attribute on a locked container". Turning lockUnpublished off on the default
    shading group clears it, after which forceElement works immediately.

    Measured, Maya 2022 on that file:
        lockNode("initialShadingGroup", lockUnpublished=False)  -> dst locked: False
        disconnectAttr(shape.instObjGroups[0], iSG.dsm[3])     -> ok
        sets -e -forceElement lambert8SG                       -> ok, faces follow

    lockNode has NO -lockConnection flag in 2022 (that was the v3 mistake).
    """
    freed = []

    for sg in DEFAULT_SGS:
        if not cmds.objExists(sg):
            continue
        try:
            if cmds.lockNode(sg, query=True, lockUnpublished=True):
                cmds.lockNode(sg, lockUnpublished=False)
                freed.append(sg)
                log("lockUnpublished cleared on {}".format(sg))
        except Exception as exc:
            log("could not clear lockUnpublished on {} ({})".format(sg, exc))

    return freed


def locked_dsm_plugs(shape):
    """Every (sourcePlug, destinationPlug) pair that binds this shape to a
    shadingEngine, plus whether the destination reports locked."""
    pairs = []

    try:
        dsts = cmds.listConnections(shape + ".iog", connections=True, plugs=True) or []
    except Exception:
        return pairs

    # listConnections returns [src, dst] per connection for this query
    for i in range(0, len(dsts) - 1, 2):
        src, dst = dsts[i], dsts[i + 1]
        if not str(src).startswith(shape):
            src, dst = dst, src
        if str(src).startswith(shape) and "dagSetMembers" in str(dst):
            pairs.append((src, dst))

    return pairs


def legacy_unlock_connection_locks(node, label=""):
    """
    Kept only as a diagnostic: lockNode -lockConnection does not exist in
    Maya 2022, so this reports rather than fixes. Do not rely on it.
    """
    try:
        cmds.lockNode(node, lockConnection=False)
    except Exception:
        return False

    if any_connection_locked(node):
        return False

    if label:
        log("connection locks cleared on {} ({})".format(node, label))
    return True


def lock_scan(shape):
    """Diagnostic only: report what is locked on this shape and its SGs."""
    report = []

    for _, dst in locked_dsm_plugs(shape):
        try:
            report.append("%s locked=%s lockedAncestor=%r" % (
                dst,
                cmds.connectionInfo(dst, isLocked=True),
                cmds.connectionInfo(dst, getLockedAncestor=True)))
        except Exception:
            pass

    return report


def break_plug(shape, sg):
    """Hard-break the locked iog -> dagSetMembers connection (after unlock)."""
    broken = 0

    for src, dst in locked_dsm_plugs(shape):
        try:
            cmds.disconnectAttr(src, dst)
            broken += 1
            log("broke plug {} -> {}".format(src, dst))
        except Exception as exc:
            log("could not break {} -> {} ({})".format(src, dst, str(exc).split("\n")[0]))

    return broken


def release_default_assignment(shape):
    """
    Free this shape's default-SG membership so it can be reassigned.

    Order matters and was measured on the real asset:
      1. lockUnpublished off on initialShadingGroup  (the actual unlock)
      2. if a plug still reports locked, disconnect it explicitly
    Returns 'unlocked', 'plugged' or 'none'.
    """
    freed = unlock_default_shading_group()

    still_locked = any(
        cmds.connectionInfo(dst, isLocked=True)
        for _, dst in locked_dsm_plugs(shape)
        if cmds.objExists(dst)
    )

    if still_locked:
        if break_plug(shape, None):
            STATS["needed_plug_break"].append(shape)
            return "plugged"
        return "none"

    # Unlocked. Now cut the stale default membership so the mesh ends up with a
    # single, unambiguous shading engine instead of reporting both the old
    # default and the new material.
    for src, dst in locked_dsm_plugs(shape):
        try:
            cmds.disconnectAttr(src, dst)
        except Exception as exc:
            log("could not drop {} -> {} ({})".format(
                src, dst, str(exc).split("\n")[0]))

    if freed:
        return "unlocked"

    # Nothing was locked to begin with.
    return "none"


# ------------------------------------------------------------- materials ---

def get_or_create_target_sg(material):
    wanted = unreal_sg_name(material)

    connected = cmds.listConnections(material, type="shadingEngine") or []

    for sg in connected:

        if short_name(sg) == wanted:

            current = material_from_sg(sg)

            if current != material:
                cmds.connectAttr(
                    material + ".outColor",
                    sg + ".surfaceShader",
                    force=True
                )

            return sg

    if cmds.objExists(wanted):

        if cmds.nodeType(wanted) == "shadingEngine":

            current = material_from_sg(wanted)

            if current != material:
                cmds.connectAttr(
                    material + ".outColor",
                    wanted + ".surfaceShader",
                    force=True
                )

            return wanted

    for sg in connected:

        if is_default_sg(sg):
            continue

        try:

            if not cmds.objExists(wanted):

                renamed = cmds.rename(sg, wanted)

                if material_from_sg(renamed) != material:
                    cmds.connectAttr(
                        material + ".outColor",
                        renamed + ".surfaceShader",
                        force=True
                    )

                return renamed

        except Exception:
            pass

    sg = cmds.sets(
        renderable=True,
        noSurfaceShader=True,
        empty=True,
        name=wanted
    )

    cmds.connectAttr(
        material + ".outColor",
        sg + ".surfaceShader",
        force=True
    )

    return sg


def get_temp_lambert():
    created_material = False
    created_sg = False

    if cmds.objExists(TEMP_MAT):
        material = TEMP_MAT
    else:
        material = cmds.shadingNode("lambert", asShader=True, name=TEMP_MAT)
        created_material = True

    if cmds.objExists(TEMP_SG):
        sg = TEMP_SG
    else:
        sg = cmds.sets(
            renderable=True,
            noSurfaceShader=True,
            empty=True,
            name=TEMP_SG
        )
        created_sg = True

    current = cmds.listConnections(
        sg + ".surfaceShader",
        source=True,
        destination=False
    ) or []

    if material not in current:
        cmds.connectAttr(
            material + ".outColor",
            sg + ".surfaceShader",
            force=True
        )

    return material, sg, created_material, created_sg


def assign_faces(shape, indices, sg, chunked=False):
    """
    Assign a shadingEngine to face components.

    chunked=True splits the work so one locked/stale plug cannot abort the whole
    mesh, and reports how many chunks failed.
    """
    indices = sorted(indices)

    if not indices:
        return 0, 0

    if not chunked:
        cmds.sets(face_components(shape, indices), forceElement=sg)
        return 1, 0

    ok = 0
    bad = 0

    for start in range(0, len(indices), FACE_CHUNK):
        part = indices[start:start + FACE_CHUNK]
        try:
            cmds.sets(face_components(shape, part), forceElement=sg)
            ok += 1
        except Exception as exc:
            bad += 1
            log("chunk failed {}..{} ({})".format(part[0], part[-1], exc))

    return ok, bad


# ---------------------------------------------------------------- helpers --

def selected_meshes():
    meshes = []
    seen = set()

    selection = cmds.ls(selection=True, long=True) or []

    for obj in selection:

        if cmds.nodeType(obj) == "mesh":
            shapes = [obj]
        else:
            shapes = cmds.listRelatives(
                obj,
                shapes=True,
                noIntermediate=True,
                fullPath=True
            ) or []

        for shape in shapes:

            if cmds.nodeType(shape) != "mesh":
                continue

            if shape in seen:
                continue

            seen.add(shape)
            meshes.append(shape)

    return meshes


def face_components(shape, indices):
    return ["{}.f[{}]".format(shape, i) for i in sorted(indices)]


def face_sg_assignments(shape, face_count, skip_temp=None):
    """Query the real shadingEngine of every face (not set strings)."""
    explicit = set()
    temporary = set()

    for face_index in range(face_count):

        component = "{}.f[{}]".format(shape, face_index)
        face_sgs = cmds.listSets(object=component) or []

        valid = []

        for sg in face_sgs:

            if cmds.nodeType(sg) != "shadingEngine":
                continue

            if is_default_sg(sg):
                continue

            valid.append(sg)

        if valid:
            explicit.add(face_index)

        for sg in valid:
            if sg == skip_temp:
                temporary.add(face_index)

    return explicit, temporary


# ------------------------------------------------------------------ main --

def process_mesh(shape):

    face_count = int(cmds.polyEvaluate(shape, face=True))

    original_sgs = []
    default_sgs = []

    for sg in (cmds.listConnections(shape, type="shadingEngine") or []):

        if sg in original_sgs or sg in default_sgs:
            continue

        if is_default_sg(sg):
            default_sgs.append(sg)
            continue

        original_sgs.append(sg)

    default_only = not original_sgs

    log("")
    log("----------------------------------------")
    log("Processing: {}".format(shape))
    log("Faces: {}".format(face_count))
    log("Original Shading Groups: {}".format(len(original_sgs)))
    log("Default Shading Groups: {}".format(len(default_sgs)))

    if default_only:
        STATS["default_only"].append(shape)
        log("DEFAULT-SHADER MESH: no real material assigned.")
    elif default_sgs:
        STATS["partial_default"].append(shape)
        log("PARTIALLY default-shaded: some faces have no real material.")

    report = release_default_assignment(shape)
    log("Lock release: {}".format(report))

    if default_only and report == "none":
        log("PROBLEM: default assignment still locked and could not be broken.")

    assignments = []

    for sg in original_sgs:

        material = material_from_sg(sg)

        if not material:
            log("WARNING: No material connected to {}".format(sg))
            continue

        faces, object_level = get_sg_face_data(sg, shape)

        log("")
        log("Original SG: {}".format(sg))
        log("Material: {}".format(material))
        log("Current explicit faces: {}".format(len(faces)))

        if object_level:
            log("Object-level assignment detected.")

        if not faces and (len(original_sgs) == 1 or object_level):
            faces = set(range(face_count))
            log("Treating ALL {} faces as members of {}".format(face_count, sg))

        if not faces:
            log("WARNING: No usable faces found for {}".format(sg))
            continue

        target_sg = get_or_create_target_sg(material)

        assignments.append((target_sg, material, faces))

    original_coverage = set()

    for target_sg, material, faces in assignments:
        original_coverage.update(faces)

    all_faces = set(range(face_count))
    uncovered = all_faces - original_coverage

    if uncovered and not (default_only or default_sgs):
        raise RuntimeError(
            "Original material assignments do not cover all faces: "
            "{}/{}".format(len(original_coverage), face_count)
        )

    if uncovered:
        log(
            "{} faces have no real material -> will receive {}".format(
                len(uncovered), TEMP_SG
            )
        )

    temp_material, temp_sg, created_mat, created_sg = get_temp_lambert()

    # ---------------------------------------------------------------
    # STEP 1 : temporary Lambert over every face (this is also the
    #          fix for the locked default assignment).
    # ---------------------------------------------------------------
    log("")
    log("Assigning temporary Lambert to {} faces...".format(face_count))

    used_chunks = False

    try:
        assign_faces(shape, list(range(face_count)), temp_sg)
        log("Lambert assigned in one pass.")
    except Exception as exc:
        log("one-pass assign failed ({}) -> chunked fallback".format(exc))
        used_chunks = True
        ok, bad = assign_faces(shape, list(range(face_count)), temp_sg, chunked=True)
        log("chunks ok={} failed={}".format(ok, bad))
        if used_chunks:
            STATS["needed_chunk_fallback"].append(shape)

    # ---------------------------------------------------------------
    # STEP 2 : restore original material to its exact faces
    # ---------------------------------------------------------------
    for target_sg, material, faces in assignments:

        components = face_components(shape, faces)

        log("Restoring {} faces -> {}".format(len(components), target_sg))

        try:
            assign_faces(shape, list(faces), target_sg)
        except Exception as exc:
            log("restore failed ({}) -> chunked fallback".format(exc))
            assign_faces(shape, list(faces), target_sg, chunked=True)

    cmds.refresh(force=True)

    # ---------------------------------------------------------------
    # STEP 3 : VALIDATION - query each face's real shadingEngine
    # ---------------------------------------------------------------
    log("")
    log("VALIDATION")

    explicit_faces, temporary_faces = face_sg_assignments(
        shape, face_count, skip_temp=temp_sg
    )

    log("Explicit faces: {}/{}".format(len(explicit_faces), face_count))

    keep_lambert = bool(default_only and KEEP_DEFAULT_LAMBERT)

    if keep_lambert:
        # The whole point of the rescue: these faces are SUPPOSED to keep the
        # lambert, so it becomes a real material instead of a temporary one.
        # face_sg_assignments already counted them in explicit_faces.
        log("Default-shader mesh: keeping {} as its material.".format(temp_sg))
        temporary_faces = set()

    if temporary_faces:
        raise RuntimeError(
            "Temporary Lambert remains assigned to {} faces.".format(
                len(temporary_faces)
            )
        )

    if explicit_faces != all_faces:
        missing = all_faces - explicit_faces
        raise RuntimeError(
            "Face validation failed. Missing explicit SG assignment on "
            "{} faces.".format(len(missing))
        )

    log("ALL FACES HAVE EXPLICIT SHADING GROUPS")

    for target_sg, material, faces in assignments:

        connected_material = material_from_sg(target_sg)

        if connected_material != material:
            raise RuntimeError(
                "Material/SG connection mismatch: {} -> {}".format(
                    target_sg, connected_material
                )
            )

    # ---------------------------------------------------------------
    # STEP 4 : clean up - never delete a SG that is still assigned
    # ---------------------------------------------------------------
    if created_sg and cmds.objExists(temp_sg) and not keep_lambert:

        still_used = any(
            temp_sg in (cmds.listSets(object="{}.f[{}]".format(shape, i)) or [])
            for i in range(min(face_count, 32))
        )

        if not still_used:
            try:
                cmds.delete(temp_sg)
            except Exception:
                pass

    if created_mat and cmds.objExists(temp_material) and not keep_lambert:
        if not cmds.objExists(temp_sg) or not keep_lambert:
            try:
                if not (cmds.listConnections(temp_material, type="shadingEngine") or []):
                    cmds.delete(temp_material)
            except Exception:
                pass

    return True


def prepare_selected_asset():

    print("")
    print("========================================")
    print("UNREAL ASSET PREPARATION  (v3)")
    print("========================================")

    meshes = selected_meshes()

    log("Meshes found: {}".format(len(meshes)))

    passed = 0
    failed = 0

    for mesh in meshes:

        try:

            if process_mesh(mesh):
                passed += 1

        except Exception as exc:

            failed += 1
            STATS["failed"].append(mesh)

            log("ERROR: {}".format(exc))
            traceback.print_exc()

    print("")
    print("========================================")
    print("FINAL RESULT")
    print("========================================")
    print("Meshes processed : {}".format(len(meshes)))
    print("PASS             : {}".format(passed))
    print("FAILED           : {}".format(failed))
    print("Default-shader meshes rescued : {}".format(len(STATS["default_only"])))
    print("Partially default meshes      : {}".format(len(STATS["partial_default"])))
    print("Needed plug break             : {}".format(len(STATS["needed_plug_break"])))
    print("Needed chunked fallback       : {}".format(len(STATS["needed_chunk_fallback"])))
    print("========================================")

    if STATS["failed"]:
        print("FAILED MESHES:")
        for m in STATS["failed"]:
            print("   " + str(m))

    try:

        cmds.confirmDialog(
            title="Unreal Asset Preparation",
            message=(
                "PASS: {}\n"
                "FAILED: {}\n"
                "Default-shader rescued: {}"
            ).format(passed, failed, len(STATS["default_only"])),
            button=["OK"],
            icon=("information" if failed == 0 else "warning")
        )

    except Exception:
        pass


if __name__ == "__main__":

    try:

        prepare_selected_asset()

    except Exception as exc:

        traceback.print_exc()

        try:

            cmds.confirmDialog(
                title="Unreal Preparation - ERROR",
                message=str(exc),
                button=["OK"],
                icon="critical"
            )

        except Exception:
            pass
