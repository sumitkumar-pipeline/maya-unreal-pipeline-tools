r"""
unreal_mesh_validator.py
=========================
Maya 2022 tool: scans meshes for topology issues that break or corrupt
Unreal Engine's FBX/Alembic import. The specific error this targets:

    "Unable to import mesh due to a face consisting of N vertices,
    expecting triangles (3) or quads (4)."

That happens because of n-gons -- polygon faces with 5 or more
vertices, which Unreal's importer flatly rejects. This tool also flags
two other common Unreal-import problems while it's at it: meshes with
no UV set at all, and non-manifold geometry.

Run this on a rig/asset file directly, or on a shot file with
characters/props referenced in -- it works on whatever meshes are
findable in the current scene, at either scope you choose.

USAGE (inside Maya 2022's Script Editor, Python tab):
    exec(open(r"D:\path\to\unreal_mesh_validator.py").read())

This opens a small tool window. It's deliberately interactive (not a
headless/batch script) since n-gon and non-manifold issues usually need
a human to look at the actual geometry and decide how to fix it --
auto-triangulating blindly can create bad-looking topology on organic
meshes, which is why the auto-fix button asks for confirmation and only
touches the specific faces you've flagged, never the whole mesh.

NOT YET TESTED against a live Maya session -- the individual API calls
here (cmds.polyEvaluate, maya.api.OpenMaya.MItMeshPolygon, polyUVSet,
polyInfo, polyTriangulate) are standard, stable, and unchanged since
long before Maya 2022, so confidence is high, but please run it on a
non-critical file first to confirm the UI behaves as expected before
relying on the auto-fix button on real production assets.
"""

import maya.cmds as cmds
import maya.api.OpenMaya as om2


TOOL_WINDOW = "unrealMeshValidatorWindow"


# ----------------------------------------------------------------------
# Detection
# ----------------------------------------------------------------------
def _is_intermediate(shape):
    """Skip Maya's hidden 'Orig' history shapes -- not real render geo."""
    try:
        return bool(cmds.getAttr(shape + ".intermediateObject"))
    except Exception:
        return False


def get_mesh_shapes_from(nodes):
    """Resolves a list of transforms/shapes down to unique, non-intermediate mesh shapes."""
    shapes = set()
    for node in nodes:
        if not cmds.objExists(node):
            continue
        if cmds.nodeType(node) == "mesh":
            shapes.add(node)
            continue
        descendants = (
            cmds.listRelatives(node, allDescendents=True, type="mesh", fullPath=True) or []
        )
        shapes.update(descendants)
        own_shapes = cmds.listRelatives(node, shapes=True, type="mesh", fullPath=True) or []
        shapes.update(own_shapes)

    return sorted(s for s in shapes if not _is_intermediate(s))


def find_ngon_faces(mesh_shapes):
    """
    Returns a list of (face_name, vertex_count) for every face with more
    than 4 vertices, across the given mesh shapes.

    Uses the Maya Python API (MItMeshPolygon) rather than looping
    cmds.polyInfo per face -- on a dense mesh (100k+ faces, as seen in
    this pipeline's character rigs), a per-face cmds call in a Python
    loop would be dramatically slower than native C++ iteration.
    """
    bad_faces = []

    for shape in mesh_shapes:
        if not cmds.objExists(shape) or cmds.nodeType(shape) != "mesh":
            continue

        sel = om2.MSelectionList()
        try:
            sel.add(shape)
        except Exception:
            continue

        dag_path = sel.getDagPath(0)
        face_iter = om2.MItMeshPolygon(dag_path)

        while not face_iter.isDone():
            vcount = face_iter.polygonVertexCount()
            if vcount > 4:
                idx = face_iter.index()
                bad_faces.append((f"{shape}.f[{idx}]", vcount))
            face_iter.next()

    return bad_faces


def find_missing_uv_meshes(mesh_shapes):
    """Meshes with zero UV sets -- Unreal typically needs at least one to import cleanly."""
    missing = []
    for shape in mesh_shapes:
        if not cmds.objExists(shape) or cmds.nodeType(shape) != "mesh":
            continue
        uv_sets = cmds.polyUVSet(shape, query=True, allUVSets=True) or []
        if not uv_sets:
            missing.append(shape)
    return missing


def find_non_manifold_meshes(mesh_shapes):
    """
    Meshes with non-manifold edges (shared by more than 2 faces). Not
    always a hard blocker in Unreal, but a common source of shading/
    normal artifacts worth flagging alongside the n-gon check.
    """
    flagged = []
    for shape in mesh_shapes:
        if not cmds.objExists(shape) or cmds.nodeType(shape) != "mesh":
            continue
        try:
            nonmanifold_edges = cmds.polyInfo(shape, nonManifoldEdges=True)
        except Exception:
            nonmanifold_edges = None
        if nonmanifold_edges:
            flagged.append(shape)
    return flagged


# ----------------------------------------------------------------------
# UI actions
# ----------------------------------------------------------------------
def run_check(scope, report_list_ctrl, status_text_ctrl):
    if scope == "selected":
        nodes = cmds.ls(selection=True, long=True) or []
        if not nodes:
            cmds.confirmDialog(
                title="Nothing Selected",
                message="Select one or more objects first, or use 'Check Entire Scene'.",
                button=["OK"],
            )
            return
    else:
        all_mesh_shapes = cmds.ls(type="mesh", long=True) or []
        nodes = cmds.listRelatives(all_mesh_shapes, parent=True, fullPath=True) or []

    shapes = get_mesh_shapes_from(nodes)

    cmds.textScrollList(report_list_ctrl, edit=True, removeAll=True)

    if not shapes:
        cmds.text(status_text_ctrl, edit=True, label="No mesh shapes found in the given scope.")
        return

    cmds.text(status_text_ctrl, edit=True, label=f"Checking {len(shapes)} mesh(es)...")
    cmds.refresh()

    ngon_faces = find_ngon_faces(shapes)
    missing_uv = find_missing_uv_meshes(shapes)
    nonmanifold = find_non_manifold_meshes(shapes)

    for face, vcount in ngon_faces:
        cmds.textScrollList(report_list_ctrl, edit=True, append=f"[N-GON] {face}  ({vcount} verts)")
    for shape in missing_uv:
        cmds.textScrollList(report_list_ctrl, edit=True, append=f"[NO UV] {shape}")
    for shape in nonmanifold:
        cmds.textScrollList(report_list_ctrl, edit=True, append=f"[NON-MANIFOLD] {shape}")

    total_issues = len(ngon_faces) + len(missing_uv) + len(nonmanifold)

    if total_issues == 0:
        cmds.text(
            status_text_ctrl, edit=True,
            label=f"Checked {len(shapes)} mesh(es) -- all clear, safe for Unreal import.",
        )
    else:
        cmds.text(
            status_text_ctrl, edit=True,
            label=(
                f"Checked {len(shapes)} mesh(es) -- found {len(ngon_faces)} n-gon face(s), "
                f"{len(missing_uv)} mesh(es) missing UVs, "
                f"{len(nonmanifold)} mesh(es) with non-manifold geometry."
            ),
        )


def _get_flagged_ngon_faces(report_list_ctrl):
    items = cmds.textScrollList(report_list_ctrl, query=True, allItems=True) or []
    return [i.split("] ", 1)[1].split("  (")[0] for i in items if i.startswith("[N-GON]")]


def _get_flagged_nonmanifold_shapes(report_list_ctrl):
    items = cmds.textScrollList(report_list_ctrl, query=True, allItems=True) or []
    return [i.split("] ", 1)[1] for i in items if i.startswith("[NON-MANIFOLD]")]


def _nonmanifold_edges_for(shape):
    """Re-queries the specific non-manifold edges on one shape (not just the fact that it has some)."""
    if not cmds.objExists(shape):
        return []
    try:
        edges = cmds.polyInfo(shape, nonManifoldEdges=True) or []
    except Exception:
        edges = []
    return edges


def _group_faces_by_shape(face_items):
    """
    Groups face component names (e.g. 'pCubeShape1.f[12]') by their parent
    mesh shape.

    Several Maya poly-modify commands -- polyTriangulate among them -- only
    accept components from a single object per call and raise
    "RuntimeError: Doesn't work with multiple objects selected" the moment
    the input spans more than one mesh. "Check Entire Scene" can easily
    flag n-gons across several meshes in one pass, so auto-fix has to
    triangulate shape-by-shape rather than handing the whole mixed list to
    one call.
    """
    groups = {}
    for face in face_items:
        shape = face.split(".f[", 1)[0]
        groups.setdefault(shape, []).append(face)
    return groups


def select_flagged_faces(report_list_ctrl):
    face_items = _get_flagged_ngon_faces(report_list_ctrl)

    if not face_items:
        cmds.confirmDialog(
            title="Nothing to Select",
            message="No flagged n-gon faces in the current report. Run a check first.",
            button=["OK"],
        )
        return

    cmds.select(face_items, replace=True)
    print(f"[Unreal Mesh Validator] Selected {len(face_items)} flagged n-gon face(s).")


def select_flagged_nonmanifold(report_list_ctrl):
    shapes = _get_flagged_nonmanifold_shapes(report_list_ctrl)

    if not shapes:
        cmds.confirmDialog(
            title="Nothing to Select",
            message="No flagged non-manifold mesh(es) in the current report. Run a check first.",
            button=["OK"],
        )
        return

    all_edges = []
    for shape in shapes:
        all_edges.extend(_nonmanifold_edges_for(shape))

    if not all_edges:
        # Shouldn't normally happen -- it means the mesh changed since the
        # check ran. Fall back to selecting the shapes themselves.
        cmds.select(shapes, replace=True)
        print(
            "[Unreal Mesh Validator] Couldn't re-locate specific non-manifold "
            "edges (mesh may have changed since the check) -- selected the "
            f"flagged mesh(es) instead: {len(shapes)}."
        )
        return

    cmds.select(all_edges, replace=True)
    print(
        f"[Unreal Mesh Validator] Selected {len(all_edges)} non-manifold edge(s) "
        f"across {len(shapes)} mesh(es)."
    )


def open_nonmanifold_cleanup(report_list_ctrl, status_text_ctrl):
    """
    Selects the flagged non-manifold mesh(es) and opens Maya's own native
    Mesh > Cleanup... option box (performPolyCleanup, the same MEL proc that
    menu item calls), scoped to that selection.

    Deliberately NOT a one-click auto-fix like the n-gon triangulate button.
    Unlike an n-gon -- where "triangulate this exact face" is an unambiguous
    operation -- a correct non-manifold fix usually means splitting a vertex
    or removing a specific duplicate/overlapping face, and the *right* way
    to resolve a given case varies with how the bad geometry was created.
    Maya's own Cleanup tool already encodes that logic correctly and
    consistently; re-implementing it here with a hardcoded options string
    would risk guessing at argument ordering that differs across Maya
    versions. Routing through performPolyCleanup instead means whatever
    fix gets applied is exactly what Maya's built-in tool would do, with
    you reviewing and confirming inside Maya's own dialog before it runs.
    """
    shapes = _get_flagged_nonmanifold_shapes(report_list_ctrl)

    if not shapes:
        cmds.confirmDialog(
            title="Nothing to Fix",
            message="No flagged non-manifold mesh(es) in the current report. Run a check first.",
            button=["OK"],
        )
        return

    cmds.select(shapes, replace=True)

    import maya.mel as mel
    try:
        # "1" = open the option box rather than silently applying
        # last-used settings. Confirm "Non-manifold Geometry" is ticked
        # in the dialog (it's not always the default-on option) before
        # clicking Apply.
        mel.eval("performPolyCleanup 1;")
    except Exception as exc:
        cmds.confirmDialog(
            title="Couldn't Open Cleanup",
            message=(
                f"Selected {len(shapes)} flagged mesh(es), but couldn't open "
                f"Maya's Cleanup option box automatically ({exc}). "
                f"With the selection still active, open it yourself via "
                f"Mesh > Cleanup..."
            ),
            button=["OK"],
        )
        cmds.text(
            status_text_ctrl, edit=True,
            label=f"Selected {len(shapes)} flagged mesh(es) -- open Mesh > Cleanup... manually.",
        )
        return

    cmds.text(
        status_text_ctrl, edit=True,
        label=(
            f"Selected {len(shapes)} flagged mesh(es) and opened Maya's Cleanup "
            f"dialog -- confirm 'Non-manifold Geometry' is checked, then Apply."
        ),
    )


def auto_fix_ngons(report_list_ctrl, status_text_ctrl):
    face_items = _get_flagged_ngon_faces(report_list_ctrl)

    if not face_items:
        cmds.confirmDialog(
            title="Nothing to Fix",
            message="No flagged n-gon faces in the current report. Run a check first.",
            button=["OK"],
        )
        return

    shape_groups = _group_faces_by_shape(face_items)

    result = cmds.confirmDialog(
        title="Confirm Auto-Fix",
        message=(
            f"This will triangulate {len(face_items)} flagged n-gon face(s) "
            f"across {len(shape_groups)} mesh(es) in place (cmds.polyTriangulate, "
            f"run per-mesh). Only these specific faces are touched, not the "
            f"whole mesh -- but this permanently changes topology on those "
            f"faces. Continue?"
        ),
        button=["Triangulate", "Cancel"],
        defaultButton="Cancel",
        cancelButton="Cancel",
    )
    if result != "Triangulate":
        return

    # polyTriangulate (like several poly-modify commands) errors out with
    # "Doesn't work with multiple objects selected" if the face list spans
    # more than one mesh, so each shape's faces are selected and
    # triangulated in their own call rather than all at once.
    triangulated_count = 0
    failed_shapes = []
    for shape, faces in shape_groups.items():
        try:
            cmds.select(faces, replace=True)
            cmds.polyTriangulate(faces)
            triangulated_count += len(faces)
        except Exception as exc:
            failed_shapes.append((shape, str(exc)))

    print(
        f"[Unreal Mesh Validator] Triangulated {triangulated_count} n-gon "
        f"face(s) across {len(shape_groups) - len(failed_shapes)} mesh(es)."
    )

    if failed_shapes:
        failure_lines = "\n".join(f"  {shape}: {err}" for shape, err in failed_shapes)
        print(f"[Unreal Mesh Validator] Failed on {len(failed_shapes)} mesh(es):\n{failure_lines}")
        cmds.confirmDialog(
            title="Done With Errors",
            message=(
                f"Triangulated {triangulated_count} face(s) successfully, but "
                f"{len(failed_shapes)} mesh(es) failed -- see the Script Editor "
                f"output for details. Re-run the check to see what's left."
            ),
            button=["OK"],
        )
        cmds.text(
            status_text_ctrl, edit=True,
            label=f"Triangulated {triangulated_count} face(s), {len(failed_shapes)} mesh(es) failed -- see Script Editor.",
        )
    else:
        cmds.confirmDialog(
            title="Done",
            message="Triangulation complete. Re-run the check to confirm the scene is now clean.",
            button=["OK"],
        )
        cmds.text(status_text_ctrl, edit=True, label="Faces triangulated -- re-run the check to confirm.")


# ----------------------------------------------------------------------
# Window
# ----------------------------------------------------------------------
def show_tool():
    if cmds.window(TOOL_WINDOW, exists=True):
        cmds.deleteUI(TOOL_WINDOW)

    window = cmds.window(TOOL_WINDOW, title="Unreal Mesh Validator", widthHeight=(480, 500))
    cmds.columnLayout(adjustableColumn=True, rowSpacing=6, columnAttach=("both", 8))

    cmds.text(
        label=(
            "Checks for n-gon faces (5+ verts), missing UVs, and non-manifold\n"
            "geometry that break or corrupt Unreal Engine's FBX/Alembic import."
        ),
        align="left",
    )

    cmds.separator(height=10)

    cmds.rowLayout(numberOfColumns=2, columnWidth2=(220, 220))
    check_selected_btn = cmds.button(label="Check Selected", height=32)
    check_scene_btn = cmds.button(label="Check Entire Scene", height=32)
    cmds.setParent("..")

    cmds.separator(height=10)

    report_list = cmds.textScrollList(numberOfRows=14, allowMultiSelection=True)

    status_text = cmds.text(
        label="Run a check to see results here.", align="left", wordWrap=True, height=40
    )

    cmds.separator(height=10)

    cmds.rowLayout(numberOfColumns=2, columnWidth2=(220, 220))
    select_btn = cmds.button(label="Select Flagged N-Gon Faces", height=32)
    fix_btn = cmds.button(label="Auto-Fix (Triangulate N-Gons)", height=32)
    cmds.setParent("..")

    cmds.rowLayout(numberOfColumns=2, columnWidth2=(220, 220))
    select_nonmanifold_btn = cmds.button(label="Select Flagged Non-Manifold", height=32)
    fix_nonmanifold_btn = cmds.button(label="Fix Non-Manifold (Maya Cleanup)", height=32)
    cmds.setParent("..")

    cmds.button(
        check_selected_btn, edit=True,
        command=lambda *_: run_check("selected", report_list, status_text),
    )
    cmds.button(
        check_scene_btn, edit=True,
        command=lambda *_: run_check("scene", report_list, status_text),
    )
    cmds.button(select_btn, edit=True, command=lambda *_: select_flagged_faces(report_list))
    cmds.button(fix_btn, edit=True, command=lambda *_: auto_fix_ngons(report_list, status_text))
    cmds.button(
        select_nonmanifold_btn, edit=True,
        command=lambda *_: select_flagged_nonmanifold(report_list),
    )
    cmds.button(
        fix_nonmanifold_btn, edit=True,
        command=lambda *_: open_nonmanifold_cleanup(report_list, status_text),
    )

    cmds.showWindow(window)


show_tool()
