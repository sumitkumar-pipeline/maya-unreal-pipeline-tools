# -*- coding: utf-8 -*-
"""Kechua Pipeline Manager V1 - standalone PySide6 UI for the existing Maya exporter."""
import json, os, sys
from pathlib import Path
from datetime import datetime
from PySide6.QtCore import QProcess
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QLabel, QLineEdit,
    QPushButton, QFileDialog, QGridLayout, QVBoxLayout, QHBoxLayout, QTextEdit,
    QMessageBox, QCheckBox, QGroupBox, QStatusBar, QProgressBar)

APP_TITLE = "Kechua Pipeline Manager"
ROOT = r"D:\TTB\TOOLS\maya_pipeline"
DEFAULTS = {
    "mayapy": r"C:\Program Files\Autodesk\Maya2022\bin\mayapy.exe",
    "export_script": ROOT + r"\maya\batch_export_selection_sets_with_camera.py",
    "shots_root": r"D:\TTB\scenes\EP03\Animation\Approved",
    "cache_root": r"D:\TTB\scenes\EP03\cache",
    "pattern": "*.ma", "log_folder": ROOT + r"\logs", "shot_to_set_map": "",
    "dry_run": False, "skip_verification": False}

def settings_path():
    p = Path(os.environ.get("APPDATA", str(Path.home()))) / "Kechua" / "PipelineManager"
    p.mkdir(parents=True, exist_ok=True)
    return p / "settings.json"

def load_settings():
    d = dict(DEFAULTS)
    try:
        saved = json.loads(settings_path().read_text(encoding="utf-8"))
        if isinstance(saved, dict): d.update(saved)
    except Exception: pass
    return d

def save_settings(d):
    settings_path().write_text(json.dumps(d, indent=2), encoding="utf-8")

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__(); self.setWindowTitle(APP_TITLE + " | Maya Cache Export")
        self.resize(940, 710); self.setMinimumSize(820, 620); self.cfg = load_settings()
        self.proc = QProcess(self); self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self.read_output)
        self.proc.finished.connect(self.finished); self.proc.errorOccurred.connect(self.proc_error)
        central = QWidget(); self.setCentralWidget(central); root = QVBoxLayout(central)
        root.setContentsMargins(22,18,22,18); root.setSpacing(11)
        title = QLabel("KECHUA  |  PIPELINE MANAGER"); title.setObjectName("title")
        sub = QLabel("Maya → Unreal production automation   •   Module 01: Cache Export"); sub.setObjectName("sub")
        root.addWidget(title); root.addWidget(sub)
        group = QGroupBox("EXPORT CONFIGURATION"); grid = QGridLayout(group); grid.setColumnStretch(1,1)
        self.edits = {}
        rows = [("mayapy","Maya Python (mayapy.exe)","exe"),("export_script","Maya Exporter Script (.py)","py"),
            ("shots_root","Approved Shots Root","dir"),("cache_root","Cache Output Root","dir"),
            ("pattern","Shot File Pattern",None),("log_folder","Log Folder","dir"),
            ("shot_to_set_map","Shot-to-Set Map (optional)","json")]
        for r,(key,label,kind) in enumerate(rows):
            grid.addWidget(QLabel(label),r,0); e=QLineEdit(str(self.cfg.get(key,""))); e.setClearButtonEnabled(True)
            self.edits[key]=e; grid.addWidget(e,r,1)
            if kind:
                b=QPushButton("Browse…"); b.setFixedWidth(90); b.clicked.connect(lambda _,k=key,t=kind:self.browse(k,t)); grid.addWidget(b,r,2)
        root.addWidget(group)
        opts=QHBoxLayout(); self.dry=QCheckBox("Dry Run (no exports)"); self.skip=QCheckBox("Skip verification MOV")
        self.dry.setChecked(bool(self.cfg.get("dry_run"))); self.skip.setChecked(bool(self.cfg.get("skip_verification")))
        opts.addWidget(self.dry); opts.addWidget(self.skip); opts.addStretch(); root.addLayout(opts)
        actions=QHBoxLayout(); self.validate=QPushButton("VALIDATE PATHS"); self.refresh=QPushButton("REFRESH SHOT COUNT")
        self.run=QPushButton("RUN CACHE EXPORT"); self.run.setObjectName("primary"); self.stop=QPushButton("STOP"); self.stop.setEnabled(False)
        self.validate.clicked.connect(self.validate_paths); self.refresh.clicked.connect(self.refresh_count)
        self.run.clicked.connect(self.run_export); self.stop.clicked.connect(self.stop_export)
        actions.addWidget(self.validate); actions.addWidget(self.refresh); actions.addStretch(); actions.addWidget(self.stop); actions.addWidget(self.run); root.addLayout(actions)
        self.count=QLabel("Shot files: scanning…"); self.count.setObjectName("count"); root.addWidget(self.count)
        self.progress=QProgressBar(); self.progress.setRange(0,1); self.progress.setTextVisible(False); self.progress.setMaximumHeight(8); root.addWidget(self.progress)
        root.addWidget(QLabel("ACTIVITY LOG")); self.log=QTextEdit(); self.log.setReadOnly(True); self.log.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap); root.addWidget(self.log,1)
        self.setStatusBar(QStatusBar()); self.statusBar().showMessage("Ready")
        self.setStyleSheet("""
        QMainWindow,QWidget{background:#171c24;color:#e8edf3;font-family:'Segoe UI';font-size:10pt}
        QLabel#title{font-size:19pt;font-weight:700;color:white} QLabel#sub{color:#9baabd}
        QGroupBox{border:1px solid #394454;border-radius:8px;margin-top:12px;padding:14px 10px 10px;font-weight:700;color:#b8c7d9}
        QGroupBox::title{subcontrol-origin:margin;left:12px;padding:0 5px}
        QLineEdit,QTextEdit{background:#10151c;border:1px solid #394454;border-radius:5px;padding:7px;color:#e8edf3}
        QPushButton{background:#293443;border:1px solid #46566a;border-radius:5px;padding:8px 13px;min-height:22px}
        QPushButton:hover{background:#35465a} QPushButton:disabled{color:#657181;background:#202832}
        QPushButton#primary{background:#147d83;border-color:#1a9aa0;color:white;font-weight:700}
        QLabel#count{color:#8dd4d1;font-weight:700} QProgressBar{background:#10151c;border:1px solid #394454;border-radius:3px}
        QProgressBar::chunk{background:#1a9aa0}
        """)
        self.refresh_count()

    def values(self): return {k:v.text().strip() for k,v in self.edits.items()}
    def browse(self,key,kind):
        current=self.edits[key].text().strip()
        if kind=="dir": p=QFileDialog.getExistingDirectory(self,"Select folder",current if os.path.isdir(current) else "")
        else:
            filt={"exe":"Executable (*.exe);;All files (*.*)","py":"Python (*.py);;All files (*.*)","json":"JSON (*.json);;All files (*.*)"}[kind]
            p,_=QFileDialog.getOpenFileName(self,"Select file",current if os.path.exists(current) else "",filt)
        if p:self.edits[key].setText(p)
    def shot_files(self):
        v=self.values(); root=Path(v["shots_root"]); pattern=v["pattern"] or "*.ma"
        return sorted(x for x in root.glob(pattern) if x.is_file()) if root.is_dir() else []
    def refresh_count(self):
        try: n=len(self.shot_files()); self.count.setText(f"Shot files detected: {n}"); self.statusBar().showMessage("Shot count refreshed"); return n
        except Exception as e: self.count.setText("Shot count: scan failed"); self.log.append(f"[ERROR] {e}"); return 0
    def validate_paths(self):
        self.log.clear(); v=self.values(); self.log.append("===== PIPELINE PATH VALIDATION =====")
        checks=[("mayapy.exe",Path(v["mayapy"]).is_file()),("Exporter script",Path(v["export_script"]).is_file()),
                ("Shots root",Path(v["shots_root"]).is_dir())]
        ok=True
        for name,exists in checks:self.log.append(f"[{'OK' if exists else 'MISSING'}] {name}");ok &= exists
        for name,p in [("Cache root",v["cache_root"]),("Log folder",v["log_folder"])]:
            exists=Path(p).is_dir(); parent=Path(p).parent.is_dir(); self.log.append(f"[{'OK' if exists else 'CREATE' if parent else 'CHECK'}] {name}: {p}");ok &= exists or parent
        n=self.refresh_count();self.log.append(f"Matching shot files: {n}");ok &= n>0
        self.log.append("\nVALIDATION "+("PASSED" if ok else "FAILED"));self.statusBar().showMessage("Validation passed" if ok else "Validation failed")
    def run_export(self):
        if self.proc.state()!=QProcess.ProcessState.NotRunning:return
        v=self.values(); n=self.refresh_count()
        required=[("mayapy.exe",Path(v["mayapy"]).is_file()),("Exporter script",Path(v["export_script"]).is_file()),("Shots root",Path(v["shots_root"]).is_dir())]
        missing=[x for x,ok in required if not ok]
        if missing:QMessageBox.critical(self,APP_TITLE,"Missing required paths:\n"+"\n".join(missing));return
        if n==0:QMessageBox.warning(self,APP_TITLE,"No matching shot files found.");return
        if not v["cache_root"] or not v["log_folder"]:QMessageBox.warning(self,APP_TITLE,"Cache Root and Log Folder are required.");return
        try:Path(v["cache_root"]).mkdir(parents=True,exist_ok=True);Path(v["log_folder"]).mkdir(parents=True,exist_ok=True)
        except Exception as e:QMessageBox.critical(self,APP_TITLE,f"Cannot create output/log folder:\n{e}");return
        stamp=datetime.now().strftime("%Y%m%d_%H%M%S"); logfile=str(Path(v["log_folder"])/f"batch_export_{stamp}.log")
        args=[v["export_script"],"--shots_root",v["shots_root"],"--cache_root",v["cache_root"],"--pattern",v["pattern"] or "*.ma","--log",logfile]
        if self.skip.isChecked():args.append("--skip_verification")
        if self.dry.isChecked():args.append("--dry_run")
        if v["shot_to_set_map"]:args.extend(["--shot_to_set_map",v["shot_to_set_map"]])
        cfg=dict(v);cfg.update(dry_run=self.dry.isChecked(),skip_verification=self.skip.isChecked());save_settings(cfg)
        self.log.clear();self.log.append("===== MAYA CACHE EXPORT =====");self.log.append(f"Shot files detected: {n}");self.log.append(f"Log: {logfile}");self.log.append("Starting mayapy…")
        self.log.append("Arguments: "+" ".join(f'"{a}"' if " " in a else a for a in [v["mayapy"],*args]))
        self.proc.setWorkingDirectory(str(Path(v["export_script"]).parent));self.proc.start(v["mayapy"],args)
        if not self.proc.waitForStarted(5000):self.log.append("[ERROR] Could not start mayapy.exe");return
        self.set_running(True);self.statusBar().showMessage("Cache export running…")
    def read_output(self):
        data=bytes(self.proc.readAllStandardOutput()).decode("utf-8",errors="replace")
        if data:self.log.moveCursor(self.log.textCursor().MoveOperation.End);self.log.insertPlainText(data);self.log.ensureCursorVisible()
    def finished(self,code,status):
        self.read_output();self.set_running(False)
        if code==0:self.log.append("\n[COMPLETE] Export process finished successfully.");self.statusBar().showMessage("Export completed")
        else:self.log.append(f"\n[FAILED] Export process exit code: {code}");self.statusBar().showMessage(f"Export failed: {code}")
    def proc_error(self,error):self.log.append("[PROCESS ERROR] "+self.proc.errorString());self.set_running(False)
    def stop_export(self):
        if self.proc.state()!=QProcess.ProcessState.NotRunning:
            self.proc.terminate()
            if not self.proc.waitForFinished(3000):self.proc.kill()
            self.log.append("[STOPPED] Export stopped by user.");self.set_running(False)
    def set_running(self,r):
        for w in (self.run,self.validate,self.refresh):w.setEnabled(not r)
        self.stop.setEnabled(r);self.progress.setRange(0,0 if r else 0);self.progress.setVisible(r)
    def closeEvent(self,event):
        if self.proc.state()!=QProcess.ProcessState.NotRunning:
            ans=QMessageBox.question(self,APP_TITLE,"Export is running. Stop it and close?",QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
            if ans!=QMessageBox.StandardButton.Yes:event.ignore();return
            self.stop_export()
        event.accept()

def main():
    app=QApplication(sys.argv);app.setApplicationName(APP_TITLE);w=MainWindow();w.show();sys.exit(app.exec())
if __name__=="__main__":main()
