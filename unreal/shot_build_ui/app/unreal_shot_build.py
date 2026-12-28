# -*- coding: utf-8 -*-
"""Kechua Pipeline Manager - Unreal Shot Build V1. Uses the supplied batch runner."""
import json, os, sys, re
from pathlib import Path
from PySide6.QtCore import QProcess
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QLabel,QLineEdit,QPushButton,
 QFileDialog,QGridLayout,QVBoxLayout,QHBoxLayout,QTextEdit,QMessageBox,QCheckBox,QGroupBox,
 QStatusBar,QProgressBar,QListWidget,QAbstractItemView,QSpinBox)

TITLE='Kechua Pipeline Manager | Unreal Shot Build'
ROOT=r'D:\TTB\TOOLS\maya_pipeline'
DEFAULTS={
 'python':sys.executable,
 'runner':str(Path(__file__).resolve().parents[1]/'unreal'/'batch_runner_ui.py'),
 'build_script':r'D:\TTB\TOOLS\unreal_pipeline\build_shot.py',
 'manifests_dir':r'D:\TTB\scenes\EP03\cache',
 'registry':r'D:\TTB\TOOLS\unreal_pipeline\set_registry.json',
 'project':r'D:\TTBPOST\TTBPOST.uproject',
 'engine_cmd':r'C:\Program Files\Epic Games\UE_5.5\Engine\Binaries\Win64\UnrealEditor-Cmd.exe',
 'log_dir':r'D:\TTBPOST\Content\Cine\batch_logs',
 'render_root':r'D:\TTBPOST\Content\Cine','episode':'EP03','timeout':45}

def settings_path():
 p=Path(os.environ.get('APPDATA',str(Path.home())))/'Kechua'/'PipelineManager';p.mkdir(parents=True,exist_ok=True);return p/'unreal_shot_build_settings.json'
def load_cfg():
 d=dict(DEFAULTS)
 try:d.update(json.loads(settings_path().read_text(encoding='utf-8')))
 except Exception:pass
 return d
def save_cfg(d):settings_path().write_text(json.dumps(d,indent=2),encoding='utf-8')

class Window(QMainWindow):
 def __init__(self):
  super().__init__();self.setWindowTitle(TITLE);self.resize(1000,820);self.setMinimumSize(900,700);self.cfg=load_cfg()
  self.proc=QProcess(self);self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
  self.proc.readyReadStandardOutput.connect(self.read_output);self.proc.finished.connect(self.finished);self.proc.errorOccurred.connect(self.proc_error)
  w=QWidget();self.setCentralWidget(w);root=QVBoxLayout(w);root.setContentsMargins(22,18,22,18);root.setSpacing(10)
  h=QLabel('KECHUA  |  PIPELINE MANAGER');h.setObjectName('title');sub=QLabel('Maya → Unreal production automation   •   Module 02: Unreal Shot Build');sub.setObjectName('sub');root.addWidget(h);root.addWidget(sub)
  g=QGroupBox('UNREAL BUILD CONFIGURATION');grid=QGridLayout(g);grid.setColumnStretch(1,1);self.ed={}
  rows=[('python','Python executable','exe'),('runner','Batch runner script','py'),('build_script','Unreal build_shot.py','py'),('manifests_dir','Maya cache / manifests root','dir'),('registry','Set registry JSON','json'),('project','Unreal project (.uproject)','uproject'),('engine_cmd','UnrealEditor-Cmd.exe','exe'),('log_dir','Batch log folder','dir'),('render_root','Review render output root','dir')]
  for r,(k,label,kind) in enumerate(rows):
   grid.addWidget(QLabel(label),r,0);e=QLineEdit(str(self.cfg.get(k,'')));e.setClearButtonEnabled(True);self.ed[k]=e;grid.addWidget(e,r,1)
   b=QPushButton('Browse…');b.setFixedWidth(90);b.clicked.connect(lambda _,key=k,t=kind:self.browse(key,t));grid.addWidget(b,r,2)
  root.addWidget(g)
  opts=QHBoxLayout();opts.addWidget(QLabel('Episode'));self.episode=QLineEdit(self.cfg.get('episode','EP03'));self.episode.setMaximumWidth(100);opts.addWidget(self.episode)
  opts.addWidget(QLabel('Shot timeout (minutes)'));self.timeout=QSpinBox();self.timeout.setRange(1,360);self.timeout.setValue(int(self.cfg.get('timeout',45)));opts.addWidget(self.timeout)
  self.skip=QCheckBox('First test: limit to 3 shots');self.skip.setChecked(True);opts.addWidget(self.skip);opts.addStretch();root.addLayout(opts)
  sg=QGroupBox('SHOT SELECTION');sl=QHBoxLayout(sg);left=QVBoxLayout();self.count=QLabel('Manifests: not scanned');self.count.setObjectName('count');left.addWidget(self.count)
  self.shots=QListWidget();self.shots.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection);left.addWidget(self.shots,1);sl.addLayout(left,1)
  right=QVBoxLayout();self.refresh=QPushButton('REFRESH MANIFESTS');self.select_all=QPushButton('SELECT ALL');self.clear=QPushButton('CLEAR SELECTION');right.addWidget(self.refresh);right.addWidget(self.select_all);right.addWidget(self.clear);right.addStretch();self.selected=QLabel('0 selected');right.addWidget(self.selected);sl.addLayout(right);root.addWidget(sg,1)
  self.refresh.clicked.connect(self.scan);self.select_all.clicked.connect(self.selectall);self.clear.clicked.connect(self.shots.clearSelection);self.shots.itemSelectionChanged.connect(self.update_selected);self.shots.itemDoubleClicked.connect(lambda _:self.update_selected())
  actions=QHBoxLayout();self.validate=QPushButton('VALIDATE PATHS');self.run=QPushButton('START SHOT BUILD');self.run.setObjectName('primary');self.stop=QPushButton('STOP');self.stop.setEnabled(False)
  actions.addWidget(self.validate);actions.addStretch();actions.addWidget(self.stop);actions.addWidget(self.run);root.addLayout(actions)
  self.validate.clicked.connect(self.validate_paths);self.run.clicked.connect(self.run_build);self.stop.clicked.connect(self.stop_build)
  self.progress=QProgressBar();self.progress.setRange(0,0);self.progress.setVisible(False);self.progress.setMaximumHeight(8);root.addWidget(self.progress)
  root.addWidget(QLabel('ACTIVITY LOG'));self.log=QTextEdit();self.log.setReadOnly(True);self.log.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap);root.addWidget(self.log,1)
  self.setStatusBar(QStatusBar());self.statusBar().showMessage('Ready')
  self.setStyleSheet("""QMainWindow,QWidget{background:#171c24;color:#e8edf3;font-family:'Segoe UI';font-size:10pt} QLabel#title{font-size:19pt;font-weight:700;color:white} QLabel#sub{color:#9baabd} QGroupBox{border:1px solid #394454;border-radius:8px;margin-top:12px;padding:14px 10px 10px;font-weight:700;color:#b8c7d9} QGroupBox::title{subcontrol-origin:margin;left:12px;padding:0 5px} QLineEdit,QTextEdit,QListWidget{background:#10151c;border:1px solid #394454;border-radius:5px;padding:7px;color:#e8edf3} QPushButton{background:#293443;border:1px solid #46566a;border-radius:5px;padding:8px 13px;min-height:22px} QPushButton:hover{background:#35465a} QPushButton:disabled{color:#657181;background:#202832} QPushButton#primary{background:#147d83;border-color:#1a9aa0;color:white;font-weight:700} QLabel#count{color:#8dd4d1;font-weight:700} QProgressBar{background:#10151c;border:1px solid #394454;border-radius:3px} QProgressBar::chunk{background:#1a9aa0}""")
  self.scan()
 def vals(self):return {k:e.text().strip() for k,e in self.ed.items()}
 def browse(self,k,t):
  cur=self.ed[k].text().strip(); filt={'exe':'Executable (*.exe);;All files (*.*)','py':'Python (*.py);;All files (*.*)','json':'JSON (*.json);;All files (*.*)','uproject':'Unreal project (*.uproject);;All files (*.*)'}
  if t=='dir':p=QFileDialog.getExistingDirectory(self,'Select folder',cur if os.path.isdir(cur) else '')
  else:p,_=QFileDialog.getOpenFileName(self,'Select file',cur if os.path.exists(cur) else '',filt[t])
  if p:self.ed[k].setText(p);self.scan() if k=='manifests_dir' else None
 def scan(self):
  self.shots.clear();d=Path(self.ed['manifests_dir'].text().strip());items=[]
  if d.is_dir():
   for p in sorted(d.rglob('shot_manifest.json')):
    try:
     data=json.loads(p.read_text(encoding='utf-8-sig'));name=data.get('shot_short') or p.parent.name
    except Exception:name=p.parent.name
    items.append((str(name),str(p)))
  seen=set()
  for name,path in items:
   key=name.upper()
   if key in seen:continue
   seen.add(key);from PySide6.QtWidgets import QListWidgetItem
   it=QListWidgetItem(f'{name}    |    {Path(path).parent}');it.setData(256,path);it.setData(257,name);self.shots.addItem(it)
  self.count.setText(f'Manifests detected: {self.shots.count()}');self.update_selected();self.statusBar().showMessage('Manifest scan complete')
 def update_selected(self):self.selected.setText(f'{len(self.shots.selectedItems())} selected')
 def selectall(self):self.shots.selectAll()
 def validate_paths(self):
  v=self.vals();checks=[('Python',Path(v['python']).is_file()),('Batch runner',Path(v['runner']).is_file()),('Build script',Path(v['build_script']).is_file()),('Manifest root',Path(v['manifests_dir']).is_dir()),('Set registry',Path(v['registry']).is_file()),('Unreal project',Path(v['project']).is_file()),('UnrealEditor-Cmd',Path(v['engine_cmd']).is_file())]
  self.log.append('===== UNREAL SHOT BUILD VALIDATION =====');ok=True
  for label,good in checks:self.log.append(f"[{'OK' if good else 'MISSING'}] {label}");ok &= good
  self.log.append(f"Manifests detected: {self.shots.count()}");ok &= self.shots.count()>0
  self.log.append('VALIDATION '+('PASSED' if ok else 'FAILED'));self.statusBar().showMessage('Validation passed' if ok else 'Validation failed')
 def run_build(self):
  if self.proc.state()!=QProcess.ProcessState.NotRunning:return
  v=self.vals();self.validate_paths();required=['python','runner','build_script','manifests_dir','registry','project','engine_cmd']
  missing=[k for k in required if not (Path(v[k]).is_file() if k not in ('manifests_dir',) else Path(v[k]).is_dir())]
  if missing:QMessageBox.critical(self,TITLE,'Please correct these paths:\n'+'\n'.join(missing));return
  selected=self.shots.selectedItems();limit=3 if self.skip.isChecked() and not selected else 0
  if not selected and limit==0:
   ans=QMessageBox.warning(self,TITLE,'No shots selected. This will build ALL detected manifests. Continue?',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
   if ans!=QMessageBox.StandardButton.Yes:return
  Path(v['log_dir']).mkdir(parents=True,exist_ok=True)
  args=[v['runner'],'--manifests-dir',v['manifests_dir'],'--registry',v['registry'],'--project',v['project'],'--engine-cmd',v['engine_cmd'],'--build-shot-script',v['build_script'],'--log-dir',v['log_dir'],'--timeout-minutes',str(self.timeout.value()),'--render-root',v['render_root'],'--episode',self.episode.text().strip() or 'EP03']
  if selected:args+=['--shots']+[str(i.data(257)) for i in selected]
  elif limit:args+=['--limit','3']
  save_cfg({**v,'episode':self.episode.text().strip(),'timeout':self.timeout.value()})
  self.log.append('\n===== STARTING UNREAL SHOT BUILD =====');self.log.append('Selected shots: '+(', '.join(str(i.data(257)) for i in selected) if selected else ('first 3 manifests (test mode)' if limit else 'ALL manifests')))
  self.log.append('Command: '+v['python']+' '+ ' '.join('"'+a+'"' if ' ' in a else a for a in args))
  self.proc.setWorkingDirectory(str(Path(v['runner']).parent));self.proc.start(v['python'],args)
  self.run.setEnabled(False);self.stop.setEnabled(True);self.progress.setVisible(True);self.statusBar().showMessage('Unreal shot build running…')
 def read_output(self):self.log.append(bytes(self.proc.readAllStandardOutput()).decode('utf-8',errors='replace').rstrip())
 def finished(self,code,status):
  self.read_output();self.run.setEnabled(True);self.stop.setEnabled(False);self.progress.setVisible(False)
  self.log.append(f'\n===== RUNNER FINISHED | exit code {code} =====');self.statusBar().showMessage('Build batch finished' if code==0 else 'Build finished with errors');QMessageBox.information(self,TITLE,'Batch runner finished. Check the summary and per-shot logs. Exit code: '+str(code))
 def proc_error(self,e):self.log.append('[PROCESS ERROR] '+str(e));self.run.setEnabled(True);self.stop.setEnabled(False);self.progress.setVisible(False)
 def stop_build(self):
  if self.proc.state()!=QProcess.ProcessState.NotRunning:self.proc.kill();self.log.append('[STOP] Runner process terminated by user.')

def main():
 app=QApplication(sys.argv);w=Window();w.show();sys.exit(app.exec())
if __name__=='__main__':main()
