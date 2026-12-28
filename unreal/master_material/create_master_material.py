"""
KECHUA | PIPELINE MANAGER  -  Unreal Master Material Builder (UE 5.5)

Run INSIDE Unreal Editor (Python), with the project open:
    Tools > Execute Python Script...  ->  pick this file
or in the Output Log (Cmd: Python):
    py "D:/TTB/TOOLS/unreal_pipeline/create_master_material.py"

What it does
  * Opens a small PySide6 window with check boxes for the material inputs.
  * Builds a simple master material with texture + multiplier PARAMETERS
    (so artists only make Material Instances and change parameters).
  * Optionally creates a Material Instance next to it.

You can also call it without UI:
    import create_master_material as cmm
    cmm.create_master_material(name="M_Master_Basic", folder="/Game/Materials")
"""
import sys

try:
    import unreal
except ImportError:  # lets you syntax-check outside Unreal
    unreal = None

# Folder where PySide6 was installed with:  pip install PySide6 --target <this folder>
# (use Python 3.11 - same as Unreal 5.5)
PYSIDE_PATH = r"D:\TTB\TOOLS\unreal_pipeline\pyside6_libs"

# Engine textures used as safe defaults so the master compiles with no errors.
DEFAULT_TEXTURES = {
    "white": "/Engine/EngineResources/WhiteSquareTexture",
    "black": "/Engine/EngineResources/Black",
    "normal": "/Engine/EngineMaterials/DefaultNormal",
}

# key, label, default-on
CHANNELS = [
    ("base_color", "Base Color", True),
    ("roughness", "Roughness", True),
    ("metallic", "Metallic", True),
    ("normal", "Normal", True),
    ("ao", "Ambient Occlusion", True),
    ("specular", "Specular (value only)", False),
    ("emissive", "Emissive", False),
    ("opacity_mask", "Opacity Mask (Masked blend)", False),
    ("sss", "Subsurface / SSS (skin, wax, leaves)", False),
    ("height", "Height / Bump (parallax offset)", False),
]


# --------------------------------------------------------------------------
# Core builder
# --------------------------------------------------------------------------
def create_master_material(name="M_Master_Basic", folder="/Game/Materials",
                           channels=None, uv_tiling=True, two_sided=False,
                           make_instance=True, overwrite=False, log=print):
    """Create the master material. Returns the asset path. Raises on failure."""
    if unreal is None:
        raise RuntimeError("This must run inside Unreal Editor.")

    if channels is None:
        channels = {k: on for k, _l, on in CHANNELS}
    on = lambda k: bool(channels.get(k))

    folder = folder.rstrip("/")
    asset_path = f"{folder}/{name}"
    eal = unreal.EditorAssetLibrary
    mel = unreal.MaterialEditingLibrary

    if eal.does_asset_exist(asset_path):
        if not overwrite:
            raise RuntimeError(f"{asset_path} already exists (tick 'Overwrite' or change the name).")
        eal.delete_asset(asset_path)
        log(f"Deleted existing {asset_path}")

    if not eal.does_directory_exist(folder):
        eal.make_directory(folder)

    tools = unreal.AssetToolsHelpers.get_asset_tools()
    mat = tools.create_asset(name, folder, unreal.Material, unreal.MaterialFactoryNew())
    if mat is None:
        raise RuntimeError("Could not create the material asset.")
    log(f"Created {asset_path}")

    # ---- helpers --------------------------------------------------------
    row = {"y": 0}
    X_TEX, X_MULT = -1100, -650

    def next_y():
        y = row["y"]
        row["y"] += 280
        return y

    def new_expr(cls, x, y):
        return mel.create_material_expression(mat, cls, x, y)

    def scalar_param(pname, value, group, x, y):
        e = new_expr(unreal.MaterialExpressionScalarParameter, x, y)
        e.set_editor_property("parameter_name", pname)
        e.set_editor_property("default_value", float(value))
        e.set_editor_property("group", group)
        return e

    def vector_param(pname, rgba, group, x, y):
        e = new_expr(unreal.MaterialExpressionVectorParameter, x, y)
        e.set_editor_property("parameter_name", pname)
        e.set_editor_property("default_value", unreal.LinearColor(*rgba))
        e.set_editor_property("group", group)
        return e

    def load_default(kind):
        try:
            asset = unreal.load_asset(DEFAULT_TEXTURES[kind])
        except Exception:
            asset = None
        if asset is None:
            log(f"WARNING: default texture for '{kind}' not found - assign a texture in the master.")
        return asset

    def texture_param(pname, group, kind, x, y):
        e = new_expr(unreal.MaterialExpressionTextureSampleParameter2D, x, y)
        e.set_editor_property("parameter_name", pname)
        e.set_editor_property("group", group)
        tex = load_default(kind)
        if tex is not None:
            e.set_editor_property("texture", tex)
        if kind == "normal":
            sampler = unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL
        else:
            srgb = True
            try:
                srgb = bool(tex.get_editor_property("srgb"))
            except Exception:
                pass
            sampler = (unreal.MaterialSamplerType.SAMPLERTYPE_COLOR if srgb
                       else unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
        try:
            e.set_editor_property("sampler_type", sampler)
        except Exception as ex:
            log(f"WARNING: sampler type for {pname}: {ex}")
        return e

    def multiply(a, a_out, b, b_out, x, y):
        m = new_expr(unreal.MaterialExpressionMultiply, x, y)
        mel.connect_material_expressions(a, a_out, m, "A")
        mel.connect_material_expressions(b, b_out, m, "B")
        return m

    def to_property(expr, out, prop):
        ok = mel.connect_material_property(expr, out, prop)
        if not ok:
            log(f"WARNING: could not connect to {prop}")

    # ---- UV chain: TexCoord -> (x Tiling) -> (BumpOffset) ----------------
    uv_expr, uv_out = None, ""
    if uv_tiling:
        y = next_y()
        tc = new_expr(unreal.MaterialExpressionTextureCoordinate, X_TEX, y)
        tile = scalar_param("UV_Tiling", 1.0, "00 UV", X_TEX, y + 140)
        uv_expr = multiply(tc, "", tile, "", X_MULT, y)
        uv_out = ""

    def feed_uv(tex_expr, expr=None, out=None):
        e = expr if expr is not None else uv_expr
        o = out if out is not None else uv_out
        if e is not None:
            mel.connect_material_expressions(e, o, tex_expr, "UVs")

    # ---- Height / bump first (it drives UVs of the other textures) --------
    if on("height"):
        y = next_y()
        h_tex = texture_param("Height_Tex", "Height", "black", X_TEX, y)
        feed_uv(h_tex)  # height itself is sampled with the plain tiled UV
        ratio = scalar_param("Height_Ratio", 0.02, "Height", X_TEX, y + 300)
        bump = new_expr(unreal.MaterialExpressionBumpOffset, X_MULT, y)
        mel.connect_material_expressions(h_tex, "R", bump, "Height")
        if uv_expr is not None:
            mel.connect_material_expressions(uv_expr, uv_out, bump, "Coordinate")
        try:
            mel.connect_material_expressions(ratio, "", bump, "HeightRatioInput")
        except Exception:
            pass
        uv_expr, uv_out = bump, ""   # all other textures now use the offset UV
        log("Height / bump: textures use BumpOffset UVs (parallax).")

    # ---- Standard texture channels ---------------------------------------
    def tex_channel(key, label, group, kind, out, prop, mults):
        y = next_y()
        t = texture_param(f"{label.replace(' ', '')}_Tex", group, kind, X_TEX, y)
        feed_uv(t)
        node, node_out = t, out
        py = y + 300
        for (ptype, pname, value) in mults:
            p = (vector_param if ptype == "vector" else scalar_param)(pname, value, group, X_TEX, py)
            node = multiply(node, node_out, p, "", X_MULT, y)
            node_out = ""
            py += 140
        to_property(node, node_out, prop)
        return t

    MP = unreal.MaterialProperty
    if on("base_color"):
        tex_channel("base_color", "BaseColor", "Base Color", "white", "RGB",
                    MP.MP_BASE_COLOR, [("vector", "BaseColor_Tint", (1, 1, 1, 1))])
    if on("roughness"):
        tex_channel("roughness", "Roughness", "Roughness", "white", "R",
                    MP.MP_ROUGHNESS, [("scalar", "Roughness_Value", 0.5)])
    if on("metallic"):
        tex_channel("metallic", "Metallic", "Metallic", "black", "R",
                    MP.MP_METALLIC, [("scalar", "Metallic_Value", 1.0)])
    if on("normal"):
        tex_channel("normal", "Normal", "Normal", "normal", "RGB", MP.MP_NORMAL, [])
    if on("ao"):
        tex_channel("ao", "AO", "Ambient Occlusion", "white", "R", MP.MP_AMBIENT_OCCLUSION, [])
    if on("emissive"):
        tex_channel("emissive", "Emissive", "Emissive", "black", "RGB", MP.MP_EMISSIVE_COLOR,
                    [("vector", "Emissive_Color", (1, 1, 1, 1)),
                     ("scalar", "Emissive_Intensity", 1.0)])
    if on("opacity_mask"):
        tex_channel("opacity_mask", "OpacityMask", "Opacity", "white", "R", MP.MP_OPACITY_MASK, [])
        mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_MASKED)

    if on("specular"):
        y = next_y()
        s = scalar_param("Specular_Value", 0.5, "Specular", X_MULT, y)
        to_property(s, "", MP.MP_SPECULAR)

    if on("sss"):
        tex_channel("sss", "SSS", "Subsurface", "white", "RGB", MP.MP_SUBSURFACE_COLOR,
                    [("vector", "SSS_Color", (1.0, 0.3, 0.2, 1.0))])
        y = next_y()
        strength = scalar_param("SSS_Strength", 0.5, "Subsurface", X_MULT, y)
        to_property(strength, "", MP.MP_OPACITY)
        try:
            mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_SUBSURFACE)
        except Exception as ex:
            log(f"WARNING: set Shading Model to 'Subsurface' manually in the master ({ex}).")

    if two_sided:
        mat.set_editor_property("two_sided", True)

    try:
        mel.layout_material_expressions(mat)
    except Exception:
        pass
    mel.recompile_material(mat)
    eal.save_loaded_asset(mat)
    log(f"Master material ready: {asset_path}")

    if make_instance:
        inst_name = "MI_" + (name[2:] if name.startswith("M_") else name) + "_Default"
        inst = tools.create_asset(inst_name, folder, unreal.MaterialInstanceConstant,
                                  unreal.MaterialInstanceConstantFactoryNew())
        if inst is not None:
            inst.set_editor_property("parent", mat)
            eal.save_loaded_asset(inst)
            log(f"Material instance created: {folder}/{inst_name}")

    return asset_path


# --------------------------------------------------------------------------
# UI (PySide6 running inside Unreal)
# --------------------------------------------------------------------------
_UI_REFS = {}   # keep references alive (otherwise the window is garbage collected)

STYLE = """
QWidget { background:#121722; color:#dfe6f1; font-size:12px; }
QGroupBox { border:1px solid #2a3344; border-radius:8px; margin-top:14px; padding:12px 10px 8px 10px; }
QGroupBox::title { subcontrol-origin: margin; left:12px; padding:0 6px; color:#8fb8ff; font-weight:bold; }
QLineEdit, QPlainTextEdit { background:#0c1019; border:1px solid #2a3344; border-radius:6px; padding:5px; }
QPushButton { background:#252d3d; border:1px solid #38445c; border-radius:6px; padding:7px 14px; }
QPushButton:hover { background:#2f3a50; }
QPushButton#go { background:#13857f; border:none; font-weight:bold; }
QPushButton#go:hover { background:#18a099; }
QCheckBox { spacing:10px; color:#e8eef9; font-size:13px; padding:4px 2px; }
QCheckBox:checked { color:#ffffff; font-weight:bold; }
QCheckBox::indicator { width:18px; height:18px; border:2px solid #9fb4d3; border-radius:4px; background:#05080e; }
QCheckBox::indicator:hover { border:2px solid #ffffff; }
QCheckBox::indicator:checked { background:#19d3c5; border:2px solid #ffffff; }
QCheckBox::indicator:checked:hover { background:#4df0e3; }
"""


def _import_qt():
    try:
        from PySide6 import QtWidgets, QtCore
        return QtWidgets, QtCore
    except ImportError:
        import os
        if not os.path.isdir(PYSIDE_PATH):
            raise
        if PYSIDE_PATH not in sys.path:
            sys.path.insert(0, PYSIDE_PATH)
        # Python may have cached "this folder is not importable" from an earlier
        # attempt made before PySide6 was installed - clear that cache.
        import importlib
        sys.path_importer_cache.pop(PYSIDE_PATH, None)
        importlib.invalidate_caches()
        try:  # Windows: make sure the Qt DLLs can be found
            os.add_dll_directory(os.path.join(PYSIDE_PATH, "PySide6"))
            os.add_dll_directory(os.path.join(PYSIDE_PATH, "shiboken6"))
        except Exception:
            pass
        from PySide6 import QtWidgets, QtCore   # raises if still missing
        return QtWidgets, QtCore


def show_ui():
    try:
        QtWidgets, QtCore = _import_qt()
    except Exception as ex:   # ImportError, DLL load failures, etc.
        import os, traceback
        unreal.log_warning(f"[MasterMaterial] Could not import PySide6: {type(ex).__name__}: {ex}")
        unreal.log_warning(f"[MasterMaterial] Python {sys.version.split()[0]} | "
                           f"folder exists: {os.path.isdir(PYSIDE_PATH)}")
        if os.path.isdir(PYSIDE_PATH):
            unreal.log_warning(f"[MasterMaterial] folder contents: {sorted(os.listdir(PYSIDE_PATH))[:12]}")
        for line in traceback.format_exc().splitlines():
            unreal.log_warning(line)
        return

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dlg = QtWidgets.QDialog()
    dlg.setWindowTitle("Kechua Pipeline | Master Material Builder")
    dlg.setStyleSheet(STYLE)
    dlg.resize(520, 640)
    lay = QtWidgets.QVBoxLayout(dlg)

    title = QtWidgets.QLabel("<b style='font-size:16px'>KECHUA | MASTER MATERIAL</b><br>"
                             "<span style='color:#8a96ab'>Simple master with texture + value parameters</span>")
    lay.addWidget(title)

    # target
    g1 = QtWidgets.QGroupBox("TARGET")
    f1 = QtWidgets.QFormLayout(g1)
    name_edit = QtWidgets.QLineEdit("M_Master_Basic")
    folder_edit = QtWidgets.QLineEdit("/Game/Materials")
    f1.addRow("Material name", name_edit)
    f1.addRow("Content folder", folder_edit)
    lay.addWidget(g1)

    # channels
    g2 = QtWidgets.QGroupBox("INPUTS TO INCLUDE")
    grid = QtWidgets.QGridLayout(g2)
    boxes = {}
    for i, (key, label, default_on) in enumerate(CHANNELS):
        cb = QtWidgets.QCheckBox(label)
        cb.setChecked(default_on)
        boxes[key] = cb
        grid.addWidget(cb, i // 2, i % 2)
    lay.addWidget(g2)

    # options
    g3 = QtWidgets.QGroupBox("OPTIONS")
    v3 = QtWidgets.QVBoxLayout(g3)
    cb_tiling = QtWidgets.QCheckBox("UV Tiling parameter")
    cb_tiling.setChecked(True)
    cb_two = QtWidgets.QCheckBox("Two sided")
    cb_inst = QtWidgets.QCheckBox("Also create a Material Instance")
    cb_inst.setChecked(True)
    cb_over = QtWidgets.QCheckBox("Overwrite if it already exists")
    for w in (cb_tiling, cb_two, cb_inst, cb_over):
        v3.addWidget(w)
    lay.addWidget(g3)

    log_box = QtWidgets.QPlainTextEdit()
    log_box.setReadOnly(True)
    lay.addWidget(log_box, 1)

    def log(msg):
        log_box.appendPlainText(str(msg))
        unreal.log(f"[MasterMaterial] {msg}")

    btn_row = QtWidgets.QHBoxLayout()
    btn_close = QtWidgets.QPushButton("Close")
    btn_go = QtWidgets.QPushButton("CREATE MASTER MATERIAL")
    btn_go.setObjectName("go")
    btn_row.addWidget(btn_close)
    btn_row.addStretch(1)
    btn_row.addWidget(btn_go)
    lay.addLayout(btn_row)

    def on_create():
        try:
            create_master_material(
                name=name_edit.text().strip() or "M_Master_Basic",
                folder=folder_edit.text().strip() or "/Game/Materials",
                channels={k: cb.isChecked() for k, cb in boxes.items()},
                uv_tiling=cb_tiling.isChecked(),
                two_sided=cb_two.isChecked(),
                make_instance=cb_inst.isChecked(),
                overwrite=cb_over.isChecked(),
                log=log,
            )
        except Exception as ex:
            log(f"ERROR: {ex}")

    btn_go.clicked.connect(on_create)
    btn_close.clicked.connect(dlg.close)

    # Let Qt run inside Unreal's own loop
    handle = unreal.register_slate_post_tick_callback(lambda _dt: app.processEvents())

    def cleanup(*_a):
        try:
            unreal.unregister_slate_post_tick_callback(handle)
        except Exception:
            pass
        _UI_REFS.clear()

    dlg.finished.connect(cleanup)
    _UI_REFS["dlg"] = dlg
    _UI_REFS["app"] = app
    dlg.show()


if __name__ == "__main__":
    show_ui()
