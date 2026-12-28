# -*- coding: utf-8 -*-
"""
Kechua Pipeline Manager -- Module 03: Movie Render.

A SEPARATE application from Module 02 (Unreal Shot Build) on purpose.

Module 02 BUILDS shots: streams the set, imports caches, spawns actors, builds
the sequence. That is slow and has many failure modes. Module 03 only RENDERS
shots that are already built. Two tools, two jobs: a crash in the render UI
cannot take down the shot builder, and vice versa.

Nothing here creates sequences or modifies the project. It launches
movie_batch_runner.py, which launches UnrealEditor-Cmd.exe once per shot.

Run:  python movie_render_ui.py
"""

import json
import os
import sys
from pathlib import Path

from PySide6.QtCore import QProcess
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QLabel, QLineEdit, QPushButton,
    QFileDialog, QGridLayout, QVBoxLayout, QHBoxLayout, QTextEdit,
    QMessageBox, QCheckBox, QGroupBox, QStatusBar, QProgressBar,
    QListWidget, QAbstractItemView, QSpinBox, QComboBox, QListWidgetItem,
)

TITLE = "Kechua Pipeline Manager | Movie Render"
HERE = Path(__file__).resolve().parent

DEFAULTS = {
    "python": sys.executable,
    "runner": str(HERE / "movie_batch_runner.py"),
    "render_script": str(HERE / "movie_render.py"),
    "presets": str(HERE / "render_presets.json"),
    "manifests_dir": r"D:\TTB\scenes\EP04\Animation\cache",
    "content_root": r"D:\TTBPOST\Content",
    "project": r"D:\TTBPOST\TTBPOST.uproject",
    "engine_cmd": r"C:\Program Files\Epic Games\UE_5.5\Engine\Binaries\Win64\UnrealEditor-Cmd.exe",
    "output_root": r"D:\TTB\Renders",
    "log_dir": str(HERE / "batch_logs"),
    "episode": "EP04",
    "format": "mov",
    "preset": "LOW",
    "timeout": 60,
    "test_limit": 3,
}

# Rough per-shot cost, shown before the user commits to a long run.
PRESET_COST = {
    "LOW": "review: 720p, 2x8 samples, Lumen on -> ~1-2 s/frame (half HD)",
    "MID": "version 01: 1080p, 2x8 samples, Lumen on -> about half of HIGH",
    "HIGH": "delivery: 1080p, 2x16 samples, Lumen on -> 5-10 min per shot",
}


def settings_path():
    p = Path(os.environ.get("APPDATA", str(Path.home()))) / "Kechua" / "PipelineManager"
    p.mkdir(parents=True, exist_ok=True)
    return p / "movie_render_settings.json"


def load_cfg():
    d = dict(DEFAULTS)
    try:
        d.update(json.loads(settings_path().read_text(encoding="utf-8")))
    except Exception:
        pass
    return d


def save_cfg(d):
    try:
        settings_path().write_text(json.dumps(d, indent=2), encoding="utf-8")
    except Exception:
        pass


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(TITLE)
        self.resize(1040, 860)
        self.setMinimumSize(920, 720)
        self.cfg = load_cfg()

        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self.read_output)
        self.proc.finished.connect(self.finished)
        self.proc.errorOccurred.connect(self.proc_error)

        w = QWidget()
        self.setCentralWidget(w)
        root = QVBoxLayout(w)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(10)

        title = QLabel("KECHUA  |  PIPELINE MANAGER")
        title.setObjectName("title")
        sub = QLabel("Module 03: Movie Render   •   renders already-built shots only")
        sub.setObjectName("sub")
        root.addWidget(title)
        root.addWidget(sub)

        # ---------------- configuration ----------------
        g = QGroupBox("RENDER CONFIGURATION")
        grid = QGridLayout(g)
        grid.setColumnStretch(1, 1)
        self.ed = {}
        rows = [
            ("python", "Python executable", "exe"),
            ("runner", "Batch runner script", "py"),
            ("render_script", "movie_render.py (in-Unreal)", "py"),
            ("presets", "Render presets JSON", "json"),
            ("manifests_dir", "Maya cache / manifests root", "dir"),
            ("content_root", "Unreal Content folder", "dir"),
            ("project", "Unreal project (.uproject)", "uproject"),
            ("engine_cmd", "UnrealEditor-Cmd.exe", "exe"),
            ("output_root", "Render output root", "dir"),
            ("log_dir", "Batch log folder", "dir"),
        ]
        for r, (k, label, kind) in enumerate(rows):
            grid.addWidget(QLabel(label), r, 0)
            e = QLineEdit(str(self.cfg.get(k, "")))
            e.setClearButtonEnabled(True)
            self.ed[k] = e
            grid.addWidget(e, r, 1)
            b = QPushButton("Browse…")
            b.setFixedWidth(90)
            b.clicked.connect(lambda _, key=k, t=kind: self.browse(key, t))
            grid.addWidget(b, r, 2)
        root.addWidget(g)

        # ---------------- format / preset / episode ----------------
        opts = QHBoxLayout()

        opts.addWidget(QLabel("Episode"))
        self.episode = QLineEdit(str(self.cfg.get("episode", "EP04")))
        self.episode.setMaximumWidth(90)
        opts.addWidget(self.episode)

        opts.addWidget(QLabel("Format"))
        self.format = QComboBox()
        self.format.addItems(["mov", "exr", "png"])
        self.format.setCurrentText(str(self.cfg.get("format", "mov")))
        opts.addWidget(self.format)

        opts.addWidget(QLabel("Quality preset"))
        self.preset = QComboBox()
        self.preset.addItems(["LOW", "MID", "HIGH"])
        self.preset.setCurrentText(str(self.cfg.get("preset", "LOW")))
        opts.addWidget(self.preset)

        opts.addWidget(QLabel("Shot timeout (min)"))
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 360)
        self.timeout.setValue(int(self.cfg.get("timeout", 60)))
        opts.addWidget(self.timeout)

        self.test_mode = QCheckBox("Test mode: limit to 3 shots")
        self.test_mode.setChecked(True)
        opts.addWidget(self.test_mode)
        opts.addStretch()
        root.addLayout(opts)

        self.cost = QLabel("")
        self.cost.setObjectName("cost")
        root.addWidget(self.cost)

        # ---------------- shot selection ----------------
        sg = QGroupBox("SHOT SELECTION  (only shots with _LVL + _SEQ can render)")
        sl = QHBoxLayout(sg)
        left = QVBoxLayout()
        self.count = QLabel("Manifests: not scanned")
        self.count.setObjectName("count")
        left.addWidget(self.count)
        self.shots = QListWidget()
        self.shots.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        left.addWidget(self.shots, 1)
        sl.addLayout(left, 1)

        right = QVBoxLayout()
        self.refresh = QPushButton("REFRESH MANIFESTS")
        self.select_all = QPushButton("SELECT ALL")
        self.clear = QPushButton("CLEAR SELECTION")
        right.addWidget(self.refresh)
        right.addWidget(self.select_all)
        right.addWidget(self.clear)
        right.addStretch()
        self.selected = QLabel("0 selected")
        right.addWidget(self.selected)
        sl.addLayout(right)
        root.addWidget(sg, 1)

        self.refresh.clicked.connect(self.scan)
        self.select_all.clicked.connect(self.shots.selectAll)
        self.clear.clicked.connect(self.shots.clearSelection)
        self.shots.itemSelectionChanged.connect(self.update_selected)
        self.format.currentTextChanged.connect(self.update_cost)
        self.preset.currentTextChanged.connect(self.update_cost)

        # ---------------- actions ----------------
        actions = QHBoxLayout()
        self.validate = QPushButton("VALIDATE PATHS")
        self.open_out = QPushButton("OPEN OUTPUT FOLDER")
        self.run = QPushButton("START MOVIE RENDER")
        self.run.setObjectName("primary")
        self.stop = QPushButton("STOP")
        self.stop.setEnabled(False)
        actions.addWidget(self.validate)
        actions.addWidget(self.open_out)
        actions.addStretch()
        actions.addWidget(self.stop)
        actions.addWidget(self.run)
        root.addLayout(actions)

        self.validate.clicked.connect(self.validate_paths)
        self.open_out.clicked.connect(self.open_output)
        self.run.clicked.connect(self.run_render)
        self.stop.clicked.connect(self.stop_render)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setVisible(False)
        self.progress.setMaximumHeight(8)
        root.addWidget(self.progress)

        root.addWidget(QLabel("ACTIVITY LOG"))
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        root.addWidget(self.log, 1)

        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage("Ready")
        self.setStyleSheet(
            "QMainWindow,QWidget{background:#171c24;color:#e8edf3;"
            "font-family:'Segoe UI';font-size:10pt}"
            "QLabel#title{font-size:19pt;font-weight:700;color:white}"
            "QLabel#sub{color:#9baabd}"
            "QLabel#count{color:#8dd4d1;font-weight:700}"
            "QLabel#cost{color:#c9a86a}"
            "QGroupBox{border:1px solid #394454;border-radius:8px;margin-top:12px;"
            "padding:14px 10px 10px;font-weight:700;color:#b8c7d9}"
            "QGroupBox::title{subcontrol-origin:margin;left:12px;padding:0 5px}"
            "QLineEdit,QTextEdit,QListWidget,QComboBox,QSpinBox{background:#10151c;"
            "border:1px solid #394454;border-radius:5px;padding:7px;color:#e8edf3}"
            "QPushButton{background:#293443;border:1px solid #46566a;border-radius:5px;"
            "padding:8px 13px;min-height:22px}"
            "QPushButton:hover{background:#35465a}"
            "QPushButton:disabled{color:#657181;background:#202832}"
            "QPushButton#primary{background:#147d83;border-color:#1a9aa0;color:white;"
            "font-weight:700}"
            "QProgressBar{background:#10151c;border:1px solid #394454;border-radius:3px}"
            "QProgressBar::chunk{background:#1a9aa0}"
        )

        self.update_cost()
        self.scan()

    # ------------------------------------------------------------------
    def vals(self):
        return {k: e.text().strip() for k, e in self.ed.items()}

    def browse(self, k, t):
        cur = self.ed[k].text().strip()
        filt = {
            "exe": "Executable (*.exe);;All files (*.*)",
            "py": "Python (*.py);;All files (*.*)",
            "json": "JSON (*.json);;All files (*.*)",
            "uproject": "Unreal project (*.uproject);;All files (*.*)",
        }
        if t == "dir":
            p = QFileDialog.getExistingDirectory(self, "Select folder",
                                                cur if os.path.isdir(cur) else "")
        else:
            p, _ = QFileDialog.getOpenFileName(self, "Select file",
                                               cur if os.path.exists(cur) else "", filt[t])
        if p:
            self.ed[k].setText(p)
            if k in ("manifests_dir", "content_root"):
                self.scan()

    def update_cost(self):
        preset = self.format.currentText() and self.preset.currentText()
        self.cost.setText("Preset {}: {}".format(preset, PRESET_COST.get(preset, "")))

    def scan(self):
        """List manifests, and mark which ones actually have a built level+sequence."""
        self.shots.clear()
        d = Path(self.ed["manifests_dir"].text().strip())
        content = Path(self.ed["content_root"].text().strip())
        episode = self.episode.text().strip() or "EP04"
        items = []
        if d.is_dir():
            for p in sorted(d.rglob("shot_manifest.json")):
                try:
                    data = json.loads(p.read_text(encoding="utf-8-sig"))
                    name = data.get("shot_short") or p.parent.name
                    ep = data.get("episode") or name.split("_")[0]
                except Exception:
                    name = p.parent.name
                    ep = name.split("_")[0]
                folder = content / "Cine" / ep / name
                built = ((folder / "{}_LVL.umap".format(name)).is_file()
                         and (folder / "{}_SEQ.uasset".format(name)).is_file())
                items.append((name, str(p), built))

        seen = set()
        built_count = 0
        for name, path, built in items:
            key = name.upper()
            if key in seen:
                continue
            seen.add(key)
            if built:
                built_count += 1
            tag = "BUILT" if built else "not built"
            it = QListWidgetItem("{}    [{}]    {}".format(name, tag, Path(path).parent))
            it.setData(256, path)
            it.setData(257, name)
            if not built:
                it.setForeground(__import__("PySide6.QtGui", fromlist=["QColor"]).QColor("#657181"))
            self.shots.addItem(it)

        self.count.setText("Manifests detected: {}   •   built and renderable: {}".format(
            self.shots.count(), built_count))
        self.update_selected()
        self.statusBar().showMessage("Manifest scan complete")

    def update_selected(self):
        self.selected.setText("{} selected".format(len(self.shots.selectedItems())))

    def validate_paths(self):
        v = self.vals()
        checks = [
            ("Python", Path(v["python"]).is_file()),
            ("Batch runner", Path(v["runner"]).is_file()),
            ("movie_render.py", Path(v["render_script"]).is_file()),
            ("Render presets", Path(v["presets"]).is_file()),
            ("Manifest root", Path(v["manifests_dir"]).is_dir()),
            ("Content folder", Path(v["content_root"]).is_dir()),
            ("Unreal project", Path(v["project"]).is_file()),
            ("UnrealEditor-Cmd", Path(v["engine_cmd"]).is_file()),
        ]
        self.log.append("===== MOVIE RENDER VALIDATION =====")
        ok = True
        for label, good in checks:
            self.log.append("[{}] {}".format("OK" if good else "MISSING", label))
            ok &= good
        self.log.append("Manifests detected: {}".format(self.shots.count()))
        ok &= self.shots.count() > 0
        self.log.append("VALIDATION " + ("PASSED" if ok else "FAILED"))
        self.statusBar().showMessage("Validation passed" if ok else "Validation failed")
        return ok

    def open_output(self):
        root = Path(self.ed["output_root"].text().strip())
        target = root / (self.episode.text().strip() or "EP04")
        target.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(target))  # noqa: S606  (Windows shell open)
        except Exception as e:
            QMessageBox.information(self, TITLE, "Output folder:\n{}".format(target))
            self.log.append("[OPEN] {}".format(e))

    def run_render(self):
        if self.proc.state() != QProcess.ProcessState.NotRunning:
            return
        v = self.vals()
        if not self.validate_paths():
            QMessageBox.critical(self, TITLE, "Please correct the missing paths first.")
            return

        selected = [i for i in self.shots.selectedItems() if "BUILT" in i.text()]
        limit = 0
        if self.test_mode.isChecked() and not selected:
            limit = 3

        if not selected and not limit:
            ans = QMessageBox.warning(
                self, TITLE,
                "No shots selected. This will render EVERY built shot in this manifest root.\n"
                "That can run for many hours. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if ans != QMessageBox.StandardButton.Yes:
                return

        Path(v["log_dir"]).mkdir(parents=True, exist_ok=True)
        Path(v["output_root"]).mkdir(parents=True, exist_ok=True)

        args = [
            v["runner"],
            "--manifests-dir", v["manifests_dir"],
            "--content-root", v["content_root"],
            "--project", v["project"],
            "--engine-cmd", v["engine_cmd"],
            "--render-script", v["render_script"],
            "--presets", v["presets"],
            "--preset", self.preset.currentText(),
            "--format", self.format.currentText(),
            "--output-root", v["output_root"],
            "--episode", self.episode.text().strip() or "EP04",
            "--log-dir", v["log_dir"],
            "--timeout-minutes", str(self.timeout.value()),
            "--skip-existing",
        ]
        if selected:
            args += ["--shots"] + [str(i.data(257)) for i in selected]
        elif limit:
            args += ["--limit", str(limit)]

        save_cfg({
            **v,
            "episode": self.episode.text().strip(),
            "format": self.format.currentText(),
            "preset": self.preset.currentText(),
            "timeout": self.timeout.value(),
        })

        self.log.append("\n===== STARTING MOVIE RENDER =====")
        self.log.append("Preset: {}   Format: {}".format(
            self.preset.currentText(), self.format.currentText()))
        self.log.append("Shots: " + (", ".join(str(i.data(257)) for i in selected)
                                     if selected else "first {} built shot(s)".format(limit)))
        self.log.append("Command: " + " ".join(
            '"' + a + '"' if " " in a else a for a in [v["python"]] + args))

        self.proc.setWorkingDirectory(str(Path(v["runner"]).parent))
        self.proc.start(v["python"], args)
        self.run.setEnabled(False)
        self.stop.setEnabled(True)
        self.progress.setVisible(True)
        self.statusBar().showMessage("Movie render running…")

    def read_output(self):
        self.log.append(bytes(self.proc.readAllStandardOutput())
                        .decode("utf-8", errors="replace").rstrip())

    def finished(self, code, status):
        self.read_output()
        self.run.setEnabled(True)
        self.stop.setEnabled(False)
        self.progress.setVisible(False)
        self.log.append("\n===== RUNNER FINISHED | exit code {} =====".format(code))
        self.statusBar().showMessage(
            "Movie render finished" if code == 0 else "Movie render finished with errors")
        QMessageBox.information(
            self, TITLE,
            "Movie render finished. Check the summary and per-shot logs.\n"
            "Exit code: {}".format(code))

    def proc_error(self, e):
        self.log.append("[PROCESS ERROR] " + str(e))
        self.run.setEnabled(True)
        self.stop.setEnabled(False)
        self.progress.setVisible(False)

    def stop_render(self):
        if self.proc.state() != QProcess.ProcessState.NotRunning:
            self.proc.kill()
            self.log.append("[STOP] Render process terminated by user.")


def main():
    app = QApplication(sys.argv)
    w = Window()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
