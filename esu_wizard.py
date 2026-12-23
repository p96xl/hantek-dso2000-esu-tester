"""ESU Calibration Wizard -- the Qt (PySide6) window. Started by `esu_test.py` with no arguments.

This file is ONLY the window. Every measurement, grading and file format lives in esu_test.py
and is unchanged; the old tkinter wizard was ported here one function at a time, so the
names (prender, rsync, worker, ...) match the git history of esu_test.py.

What is new compared with the tkinter wizard:
  * One big toolbar (icon over text, like a CAD ribbon) for every action a tech needs.
  * Start runs a pre-flight check and shows a hookup checklist before it touches the scope.
  * A hookup warning (backwards coil, swapped channels, wrong load) shows in a yellow strip
    under the banner, not only in the log.
  * Closing with unsaved results or an unsaved profile asks first.

Docs for techs: docs/ in the repo (also docs/ESU-Tester-Guide.pdf).
"""
import contextlib, os, queue, threading, time, traceback, types

from PySide6 import QtCore, QtGui, QtWidgets as W

DOCS_URL = 'https://github.com/p96xl/hantek-dso2000-esu-tester/tree/main/docs'

# Colour, not wording, is what a tech reads from across the bench -- the ESU is usually on a
# different table from the PC. Green = key it, red = let go, blue = do not move.
PHASE = {'idle':     ('#4a4a4a', "IDLE"),
         'baseline': ('#8a6d00', "BASELINING — DO NOT FIRE"),
         'armed':    ('#12802f', "▶  PRESS THE PEDAL"),
         'capture':  ('#0b4f9e', "■  HOLD IT — CAPTURING"),
         'release':  ('#a51c1c', "✋  RELEASE THE PEDAL"),
         'done':     ('#12802f', "ALL POINTS MEASURED")}

TAG_BG = {'pass': '#d8f5d8', 'fail': '#f8d8d8', 'aim': '#fff3c4', 'susp': '#ffe0b2'}

# A log line that starts with one of these is a hookup/trust problem: copy it to the warning strip.
WARN_MARKS = ('!!', 'WARNING', 'STOPPED')

STYLE = """
* { font-size: 11pt; }
QToolBar { spacing: 4px; padding: 4px; background: #eef1f5; border-bottom: 1px solid #c8ced6; }
QToolButton { min-width: 92px; padding: 6px 8px; border: 1px solid transparent; border-radius: 6px; }
QToolButton:hover { background: #dde6f2; border-color: #9fb6d6; }
QToolButton:disabled { color: #9aa1a9; }
QPushButton { min-height: 36px; padding: 4px 14px; }
QTabBar::tab { min-height: 34px; padding: 4px 18px; font-weight: bold; }
QHeaderView::section { padding: 4px; font-weight: bold; }
"""


def friendly(exc):
    """The scope's own error text is for engineers. Prefix the one fix a tech can do."""
    t = f"{exc}"
    low = t.lower()
    if 'no usbtmc' in low or 'no backend' in low or 'resource not found' in low:
        return ("SCOPE NOT FOUND.\n"
                "1. Is the scope ON and the USB cable in (the square port on the back)?\n"
                "2. Scope: Utility > I/O > USB Device = Computer (not Printer).\n"
                "3. First time on this PC? Do the Zadig driver step (docs: 01-setup).\n\n" + t)
    if 'timeout' in low or 'timed out' in low:
        return ("THE SCOPE STOPPED ANSWERING.\nUnplug the USB cable, wait 5 s, plug it in, press Start.\n\n" + t)
    if 'in use' in low or 'busy' in low or 'access' in low:
        return ("ANOTHER PROGRAM HAS THE SCOPE.\nClose ESU Meter, OpenHantek, PulseView and any second copy "
                "of this program. Then press Start.\n\n" + t)
    return t


class Plot(W.QWidget):
    """A canvas: set .draw = fn(painter, w, h) and call update()."""
    def __init__(self, w, h, bg):
        super().__init__()
        self.setMinimumSize(w, h)
        self.bg, self.draw = QtGui.QColor(bg), None

    def paintEvent(self, _ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.fillRect(self.rect(), self.bg)
        if self.draw:
            self.draw(p, self.width(), self.height())


def pen(color, width=1, dash=False):
    pn = QtGui.QPen(QtGui.QColor(color), width)
    if dash:
        pn.setStyle(QtCore.Qt.DashLine)
    return pn


def table(cols, widths):
    t = W.QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    t.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(W.QAbstractItemView.SelectRows)
    t.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(30)
    for i, w in enumerate(widths):
        t.setColumnWidth(i, w)
    t.horizontalHeader().setStretchLastSection(True)
    return t


def selected(t):
    return sorted({ix.row() for ix in t.selectionModel().selectedRows()})


def fill(t, rows, colors=None):
    """rows: list of value tuples. colors: list of background colours (or None) per row."""
    keep = set(selected(t))
    t.setRowCount(0)
    t.setRowCount(len(rows))
    for i, vals in enumerate(rows):
        for j, v in enumerate(vals):
            it = W.QTableWidgetItem(str(v))
            it.setTextAlignment(QtCore.Qt.AlignCenter)
            if colors and colors[i]:
                it.setBackground(QtGui.QColor(colors[i]))
            t.setItem(i, j, it)
    for i in keep:
        if i < len(rows):
            t.selectRow(i) if len(keep) == 1 else t.selectionModel().select(
                t.model().index(i, 0), QtCore.QItemSelectionModel.Select | QtCore.QItemSelectionModel.Rows)


def run(e):
    """e = the esu_test module (passed in, not imported: in the exe esu_test is __main__)."""
    app = W.QApplication.instance() or W.QApplication([])
    app.setStyleSheet(STYLE)
    install_excepthook()
    win = Wizard(e)
    win.show()
    app.exec()
    win.S.stop = win.S.lstop = True


class Wizard(W.QMainWindow):
    def __init__(self, e):
        super().__init__()
        self.e = e
        self.S = S = types.SimpleNamespace(
            rows=[], meas={}, cursor=None, last=-1, stop=True, thread=None, path='', q=queue.Queue(),
            force=False, reaim=False, cnames=[], dirty=False, unsaved_results=False,
            lstop=True, lthread=None, lw=[], lb=None)
        self.setWindowTitle("ESU Calibration Wizard")
        self.resize(1180, 900)
        self.toolbar()
        self.nb = W.QTabWidget()
        self.setCentralWidget(self.nb)
        self.tab_profile()
        self.tab_run()
        self.tab_convert()
        self.tab_live()
        self.prender()
        self.ldraw()
        self.pump_t = QtCore.QTimer(self, timeout=self.pump, interval=120)
        self.pump_t.start()
        self.buttons()

    # ---------------------------------------------------------------- helpers
    def err(self, title, msg):
        W.QMessageBox.critical(self, title, msg)

    def info(self, title, msg):
        W.QMessageBox.information(self, title, msg)

    def ask(self, title, msg):
        return W.QMessageBox.question(self, title, msg) == W.QMessageBox.Yes

    def busy(self):
        S = self.S
        return (S.thread and S.thread.is_alive()) or (S.lthread and S.lthread.is_alive())

    def model(self):
        return self.e_model.text().strip()

    # ---------------------------------------------------------------- toolbar
    def toolbar(self):
        tb = W.QToolBar("Actions")
        tb.setMovable(False)
        tb.setIconSize(QtCore.QSize(40, 40))
        tb.setToolButtonStyle(QtCore.Qt.ToolButtonTextUnderIcon)
        self.addToolBar(tb)
        sp = W.QStyle.StandardPixmap
        st = self.style()

        def act(text, icon, fn, tip):
            a = QtGui.QAction(st.standardIcon(icon), text, self)
            a.setToolTip(tip)
            a.triggered.connect(fn)
            tb.addAction(a)
            return a

        self.a_open = act("Open\nprofile", sp.SP_DialogOpenButton, self.do_open, "Open a machine profile (.csv)")
        self.a_save = act("Save\nprofile", sp.SP_DialogSaveButton, self.do_save, "Save the machine profile")
        tb.addSeparator()
        self.a_start = act("START\ntest", sp.SP_MediaPlay, self.start, "Check the setup, then arm the fire-detect")
        self.a_stop = act("STOP", sp.SP_MediaStop, self.stop, "Stop after the current burst")
        self.a_reread = act("Re-read\nrow", sp.SP_BrowserReload, self.reread, "Measure the selected row(s) again")
        self.a_rerun = act("Re-run\nmode", sp.SP_MediaSeekBackward, self.rerun_mode,
                           "Measure every row of the selected mode again")
        self.a_force = act("Force\nre-arm", sp.SP_MediaSkipForward, self.force_rearm,
                           "Stuck on a phase? Re-arm the fire-detect")
        tb.addSeparator()
        self.a_report = act("Save\nreport", sp.SP_FileDialogDetailedView, self.save_results,
                            "Save the PDF report (or CSV)")
        self.a_comp = act("Probe\ncomp", sp.SP_FileDialogContentsView, self.probe_comp,
                          "Hantek 6022BE only: compensate the HV probe on the CAL square")
        tb.addSeparator()
        act("Help", sp.SP_DialogHelpButton,
            lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(DOCS_URL)), "Open the guide in the browser")

    def buttons(self):
        """Grey out what cannot be pressed right now -- the cheapest idiot-proofing there is."""
        S = self.S
        run_ = bool(S.thread and S.thread.is_alive())
        live = bool(S.lthread and S.lthread.is_alive())
        self.a_start.setEnabled(not run_ and not live and bool(S.rows))
        self.a_stop.setEnabled(run_)
        self.a_open.setEnabled(not run_)
        self.a_comp.setEnabled(not run_ and not live)
        self.a_report.setEnabled(bool(S.meas))
        self.l_start.setEnabled(not run_ and not live)
        self.l_stop.setEnabled(live)

    # ---------------------------------------------------------------- tab 1: machine profile
    def tab_profile(self):
        e, S = self.e, self.S
        pf = W.QWidget()
        self.nb.addTab(pf, " 1. Machine profile ")
        lay = W.QVBoxLayout(pf)

        bar = W.QHBoxLayout()
        bar.addWidget(W.QLabel("Model / label"))
        self.e_model = W.QLineEdit()
        self.e_model.setPlaceholderText("e.g. Ellman Surgitron 4.0 Dual RF 120 IEC")
        self.e_model.setMinimumWidth(360)
        self.e_model.textEdited.connect(lambda _t: setattr(S, 'dirty', True))
        bar.addWidget(self.e_model)
        self.l_path = W.QLabel("(new profile — not saved yet)")
        self.l_path.setStyleSheet("color:#666")
        bar.addWidget(self.l_path, 1)
        lay.addLayout(bar)

        sty = W.QHBoxLayout()
        sty.addWidget(W.QLabel("Spec is written as:"))
        self.r_minmax = W.QRadioButton("min – max   (Ellman)")
        self.r_pm = W.QRadioButton("nominal ± %   (Valleylab)")
        self.r_minmax.setChecked(True)
        for r in (self.r_minmax, self.r_pm):
            r.toggled.connect(lambda on: on and self.prender())
            sty.addWidget(r)
        sty.addStretch()
        lay.addLayout(sty)

        self.ptv = table(['Mode', 'Setting', 'Load Ω', 'Min W', 'Max W', 'Envelope', 'Wiring / leads'],
                         (120, 80, 80, 110, 110, 100, 300))
        lay.addWidget(self.ptv, 1)

        envf = W.QHBoxLayout()
        envf.addWidget(W.QLabel("Selected row(s) are:"))
        b = W.QPushButton("ENVELOPE  (modulated: blend / coag / fulg)")
        b.clicked.connect(lambda: self.set_env(True))
        envf.addWidget(b)
        b = W.QPushButton("direct  (CW: cut)")
        b.clicked.connect(lambda: self.set_env(False))
        envf.addWidget(b)
        n = W.QLabel("— a mode is one or the other; set it once per machine")
        n.setStyleSheet("color:#666")
        envf.addWidget(n)
        envf.addStretch()
        lay.addLayout(envf)

        addf = W.QGroupBox("Add a mode")
        g = W.QHBoxLayout(addf)
        self.e_mode, self.e_lo, self.e_hi, self.e_st, self.e_ld = (W.QLineEdit(x) for x in ('', '0', '10', '1', '500'))
        self.e_mode.setPlaceholderText("cut / coag / blend …")
        for lbl, w in (("Mode", self.e_mode), ("settings", self.e_lo), ("to", self.e_hi),
                       ("step", self.e_st), ("load Ω", self.e_ld)):
            g.addWidget(W.QLabel(lbl))
            w.setMaximumWidth(160 if w is self.e_mode else 70)
            g.addWidget(w)
        b = W.QPushButton("Add")
        b.clicked.connect(self.add_mode)
        g.addWidget(b)
        g.addStretch()
        lay.addWidget(addf)

        setf = W.QGroupBox("Set the spec for the selected row(s) — a blank field keeps that value "
                           "('-' in wiring clears it)")
        g = W.QGridLayout(setf)
        self.l_a, self.l_b = W.QLabel("Min W"), W.QLabel("Max W")
        self.e_a, self.e_b, self.e_l2, self.e_wir = W.QLineEdit(), W.QLineEdit(), W.QLineEdit(), W.QLineEdit()
        for w in (self.e_a, self.e_b, self.e_l2):
            w.setMaximumWidth(90)
        self.e_wir.setPlaceholderText("e.g. Active -> right MONOPOLAR jack; return -> REM jack")
        g.addWidget(self.l_a, 0, 0); g.addWidget(self.e_a, 0, 1)
        g.addWidget(self.l_b, 0, 2); g.addWidget(self.e_b, 0, 3)
        g.addWidget(W.QLabel("load Ω"), 0, 4); g.addWidget(self.e_l2, 0, 5)
        b = W.QPushButton("Apply"); b.clicked.connect(self.apply_spec); g.addWidget(b, 0, 6)
        b = W.QPushButton("Delete selected"); b.clicked.connect(self.drop_rows); g.addWidget(b, 0, 7)
        g.addWidget(W.QLabel("wiring"), 1, 0); g.addWidget(self.e_wir, 1, 1, 1, 7)
        lay.addWidget(setf)
        self.pf = pf

    def style_(self):
        return 'minmax' if self.r_minmax.isChecked() else 'pm'

    def prender(self):
        e, S = self.e, self.S
        mm = self.style_() == 'minmax'
        a_t, b_t = ('Min W', 'Max W') if mm else ('Nominal W', '± %')
        self.ptv.setHorizontalHeaderItem(3, W.QTableWidgetItem(a_t))
        self.ptv.setHorizontalHeaderItem(4, W.QTableWidgetItem(b_t))
        self.l_a.setText(a_t); self.l_b.setText(b_t)
        rows = []
        for r in S.rows:
            a, b = e.band_to(self.style_(), r['expected_W'], r['tol_pct'])
            rows.append((r['mode'], e.g(r['setting']), e.g(r['load_ohm']), f"{a:.4g}", f"{b:.4g}",
                         'ENVELOPE' if r.get('envelope') else 'direct', r.get('wiring', '')))
        # A row with no spec cannot be graded: colour it so it is seen before the run, not after.
        fill(self.ptv, rows, [None if r['expected_W'] or not r['setting'] else '#ffe0b2' for r in S.rows])
        self.rsync()
        self.crefresh()
        self.buttons()

    def set_env(self, on):
        sel = selected(self.ptv)
        if not sel:
            return self.info("Envelope", "Select the row(s) first (click, Shift+click for a block).")
        for i in sel:
            self.S.rows[i]['envelope'] = on
        self.S.dirty = True
        self.prender()

    def add_mode(self):
        e, S = self.e, self.S
        try:
            pts = e.setting_range(float(self.e_lo.text()), float(self.e_hi.text()), float(self.e_st.text() or 1))
            ld = float(self.e_ld.text())
        except ValueError as x:
            return self.err("Add mode", f"Settings, step and load must be numbers.\n{x}")
        name = self.e_mode.text().strip().lower()
        if not name:
            return self.err("Add mode", "Type the mode name first (cut, cutcoag, coag, fulg …).")
        if ld <= 0:
            return self.err("Add mode", "Load must be more than 0 Ω.")
        have = {(r['mode'], r['setting']) for r in S.rows}
        for s in pts:
            if (name, s) not in have:
                S.rows.append({'mode': name, 'setting': s, 'load_ohm': ld, 'expected_W': 0.0, 'tol_pct': 0.0,
                               'envelope': False, 'wiring': ''})
        S.rows.sort(key=lambda r: (r['mode'], r['setting']))
        S.meas.clear(); S.cursor = None; S.last = -1     # the sort renumbers every row
        S.dirty = True
        self.prender()

    def apply_spec(self):
        e, S = self.e, self.S
        sel = selected(self.ptv)
        if not sel:
            return self.info("Set spec", "Select one or more rows first.")
        st, a_in, b_in, ld = self.style_(), self.e_a.text().strip(), self.e_b.text().strip(), self.e_l2.text().strip()
        wir = self.e_wir.text().strip()
        try:
            nums = [float(x) for x in (a_in, b_in, ld) if x]     # validate before touching any row
        except ValueError:
            return self.err("Set spec", "Min / max / load must be numbers.")
        if any(x < 0 for x in nums):
            return self.err("Set spec", "No negative numbers.")
        if st == 'minmax' and a_in and b_in and float(a_in) > float(b_in):
            return self.err("Set spec", "Min W is bigger than Max W. Swap them.")
        for i in sel:
            r = S.rows[i]
            a, b = e.band_to(st, r['expected_W'], r['tol_pct'])
            r['expected_W'], r['tol_pct'] = e.band_from(st, a_in or a, b_in or b)
            if ld:
                r['load_ohm'] = float(ld)
            if wir:
                r['wiring'] = '' if wir == '-' else wir     # '-' clears it; blank keeps it
        S.dirty = True
        self.prender()

    def drop_rows(self):
        S = self.S
        sel = selected(self.ptv)
        if not sel or not self.ask("Delete", f"Delete {len(sel)} row(s)?"):
            return
        for i in reversed(sel):
            del S.rows[i]
        S.meas.clear(); S.cursor = None; S.last = -1
        S.dirty = True
        self.prender()

    def setpath(self, p):
        self.S.path = p
        self.l_path.setText(p)
        self.e.prefs(profile_dir=os.path.dirname(p))

    def do_open(self):
        e, S = self.e, self.S
        if S.dirty and S.rows and not self.ask("Open", "The profile on screen is not saved. Open another anyway?"):
            return
        p, _ = W.QFileDialog.getOpenFileName(self, "Open machine profile", e.prefs().get('profile_dir', ''),
                                             "Machine profile (*.csv);;All files (*.*)")
        if not p:
            return
        try:
            mdl, rows, sty = e.load_profile(p)
        except (OSError, KeyError, ValueError) as x:
            return self.err("Open", f"Not a machine profile:\n{p}\n\n{x}\n\nSee docs: 02-reference-files.")
        if not rows:
            return self.err("Open", f"Profile is empty:\n{p}")
        S.rows, S.meas, S.cursor, S.last, S.dirty, S.unsaved_results = rows, {}, None, -1, False, False
        (self.r_minmax if sty == 'minmax' else self.r_pm).setChecked(True)   # Save writes it back the same way
        self.e_model.setText(mdl or os.path.splitext(os.path.basename(p))[0])
        self.setpath(p)
        self.prender()
        self.nb.setCurrentWidget(self.rf)

    def do_save(self):
        e, S = self.e, self.S
        if not S.rows:
            return self.info("Save", "Nothing to save. Add a mode first.")
        start = S.path or os.path.join(e.prefs().get('profile_dir', ''),
                                       e.profile_slug(self.model() or 'machine') + '.csv')
        p, _ = W.QFileDialog.getSaveFileName(self, "Save machine profile", start, "Machine profile (*.csv)")
        if not p:
            return
        if not p.lower().endswith('.csv'):
            p += '.csv'
        try:
            e.save_profile(p, self.model() or os.path.splitext(os.path.basename(p))[0], S.rows, self.style_())
        except (OSError, UnicodeError) as x:
            return self.err("Save", f"Could not write {p}\n(is it open in Excel?)\n\n{x}")
        S.dirty = False
        self.setpath(p)

    # ---------------------------------------------------------------- tab 2: run
    def tab_run(self):
        e, S = self.e, self.S
        rf = W.QWidget()
        self.nb.addTab(rf, " 2. Run ")
        self.rf = rf
        lay = W.QVBoxLayout(rf)
        f1 = W.QHBoxLayout()
        self.fields = {}
        for lbl, key, dflt, w, tip in (
                ("Unit S/N", 'sn', '', 150, "Serial number of the ESU under test. Goes on the report."),
                ("Coil turns", 'turns', '3', 50, "How many times the ESU lead passes THROUGH the Pearson coil."),
                ("V-tap mult", 'vmult', '1.0', 50, "1.0 unless the HV probe is across only part of the load."),
                ("Fire CH", 'fire_ch', '2', 40, "Channel that detects the ESU keying. Leave 2 (current)."),
                ("Headroom", 'headroom', '2', 40, "V/div steps of spare range. Leave 2.")):
            l = W.QLabel(lbl); l.setToolTip(tip)
            f1.addWidget(l)
            x = W.QLineEdit(dflt); x.setMaximumWidth(w); x.setToolTip(tip)
            f1.addWidget(x)
            self.fields[key] = x
        self.fields['sn'].setPlaceholderText("required")
        self.SCOPES = ('Hantek DSO2C50', 'Hantek 6022BE')
        f1.addWidget(W.QLabel("Scope"))
        self.sbox = W.QComboBox(); self.sbox.addItems(self.SCOPES)
        self.sbox.setCurrentText(e.prefs().get('scope', self.SCOPES[0]))
        self.sbox.currentTextChanged.connect(lambda t: e.prefs(scope=t))
        f1.addWidget(self.sbox)
        # 6022 only: the DSO2C50 takes its probe ratio from its own CH1 probe menu
        f1.addWidget(W.QLabel("6022 CH1 probe"))
        self.hbox = W.QComboBox(); self.hbox.addItems(list(e.HV_PROBES_6022))
        self.hbox.setCurrentText(e.prefs().get('hvprobe', '1000:1'))
        self.hbox.currentTextChanged.connect(lambda t: e.prefs(hvprobe=t))
        f1.addWidget(self.hbox)
        f1.addStretch()
        lay.addLayout(f1)

        self.ban = W.QFrame()
        bl = W.QVBoxLayout(self.ban)
        self.b_act, self.b_pt, self.b_exp, self.b_wir = (W.QLabel() for _ in range(4))
        for w, size, bold, col in ((self.b_act, 26, True, 'white'), (self.b_pt, 40, True, 'white'),
                                   (self.b_exp, 15, False, '#e8e8e8'), (self.b_wir, 17, True, '#cfe8ff')):
            w.setAlignment(QtCore.Qt.AlignCenter)
            w.setWordWrap(True)
            w.setStyleSheet(f"font-size:{size}pt; font-weight:{'bold' if bold else 'normal'}; color:{col};"
                            "background:transparent")
            bl.addWidget(w)
        self.b_pt.setText("— open a profile (toolbar: Open profile) —")
        lay.addWidget(self.ban)
        self.setphase('idle')

        self.warnbar = W.QLabel("")
        self.warnbar.setWordWrap(True)
        self.warnbar.setStyleSheet("background:#ffd24a; color:#3a2a00; font-size:13pt; font-weight:bold; padding:8px")
        self.warnbar.hide()
        lay.addWidget(self.warnbar)

        self.rtv = table(['Mode', 'Setting', 'Expected', 'Measured W', 'Verdict'], (140, 90, 230, 130, 260))
        lay.addWidget(self.rtv, 1)
        self.logbox = W.QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setMaximumBlockCount(5000)
        self.logbox.setFixedHeight(150)
        self.logbox.setStyleSheet("background:#111; color:#cfc; font-family:Consolas,monospace; font-size:10pt")
        lay.addWidget(self.logbox)

    def setphase(self, k):
        bg, txt = PHASE[k]
        self.ban.setStyleSheet(f"QFrame {{ background:{bg}; border-radius:6px; }}")
        self.b_act.setText(txt)

    def target(self):
        S = self.S
        return self.e.next_target(S.rows, S.meas, S.cursor, S.last)

    def rsync(self):
        e, S = self.e, self.S
        aim = self.target()
        rows, cols = [], []
        for i, r in enumerate(S.rows):
            lo, hi = e.band_to('minmax', r['expected_W'], r['tol_pct'])
            m = S.meas.get(i)
            if m is None:
                w, vd, tag = '', '', ('aim' if i == aim else '')
            else:
                w = m['P_from_VxI (mean v*i)']
                ok, _, _, dev = e.verdict(w, r['expected_W'], r['tol_pct'])
                spec = bool(r['expected_W'])
                vd = f"{'PASS' if ok else 'FAIL'}  ({dev:+.0f}%)" if spec else 'no spec'
                w, tag = f"{w:.1f}", (('pass' if ok else 'fail') if spec else '')
                # A direct capture whose RMS moved this much across its own window measured one
                # slice of an envelope, so its PASS/FAIL is meaningless. Say so.
                if e.modulated_miss(r, m):
                    vd, tag = "⚠ MODULATED — re-read as envelope", 'susp'
                if i == aim:
                    tag = 'aim'
            rows.append((r['mode'], e.g(r['setting']), f"{lo:.4g} – {hi:.4g} W @ {e.g(r['load_ohm'])}Ω", w, vd))
            cols.append(TAG_BG.get(tag))
        fill(self.rtv, rows, cols)
        # Text only -- the colour is driven by the pedal phase, so the two never fight.
        if not S.rows:
            self.b_pt.setText("— open a profile (toolbar: Open profile) —")
            self.b_exp.setText(""); self.b_wir.setText("")
        elif aim is None:
            self.b_pt.setText("ALL POINTS MEASURED")
            self.b_exp.setText("press Save report, or select a row and press Re-read row")
            self.b_wir.setText("")
        else:
            r = S.rows[aim]
            lo, hi = e.band_to('minmax', r['expected_W'], r['tol_pct'])
            meth = 'envelope' if r.get('envelope') else 'direct'
            self.b_pt.setText(f"{r['mode'].upper()}   ·   LEVEL {e.g(r['setting'])}")
            self.b_exp.setText(f"expect {lo:.4g} – {hi:.4g} W  into {e.g(r['load_ohm'])} Ω   ·   {meth} capture")
            # The leads only matter when they CHANGE: compare against the row above.
            wir = (r.get('wiring') or '').strip()
            prev = (S.rows[aim - 1].get('wiring') or '').strip() if aim else ''
            chg = bool(wir) and wir != prev
            self.b_wir.setText((("⚠  CHANGE THE LEADS:  " if chg else "leads:  ") + wir) if wir else "")
            self.b_wir.setStyleSheet(f"font-size:17pt; font-weight:bold; background:transparent;"
                                     f"color:{'#ffd24a' if chg else '#cfe8ff'}")
            self.rtv.scrollToItem(self.rtv.item(aim, 0), W.QAbstractItemView.PositionAtCenter)
        self.buttons()

    def reread(self):
        S = self.S
        sel = selected(self.rtv)
        if not sel:
            self.nb.setCurrentWidget(self.rf)
            return self.info("Re-read row", "On tab 2, click the row to measure again, then press Re-read row.")
        for i in sel:
            S.meas.pop(i, None)
        S.cursor = sel[0]
        S.reaim = True          # re-range the scope for it now, not at the next burst
        self.rsync()

    def rerun_mode(self):
        S = self.S
        sel = selected(self.rtv)
        if not sel:
            self.nb.setCurrentWidget(self.rf)
            return self.info("Re-run mode", "On tab 2, click any row of the mode, then press Re-run mode.")
        mode = S.rows[sel[0]]['mode']
        idxs = [i for i, r in enumerate(S.rows) if r['mode'] == mode]
        for i in idxs:
            S.meas.pop(i, None)
        S.cursor = idxs[0]
        S.reaim = True
        self.rsync()

    def log(self, line):
        self.logbox.appendPlainText(line)
        if line.lstrip().startswith(WARN_MARKS):
            self.warnbar.setText(("⚠  " + line.strip(' !')).strip())
            self.warnbar.show()
        elif not self.warnbar.isHidden() and line.startswith('     ') and len(self.warnbar.text()) < 900:
            self.warnbar.setText(self.warnbar.text() + "\n" + line.strip())   # continuation of a warning

    def worker(self, args):
        e, S = self.e, self.S
        # ponytail: redirect_stdout is process-global, which is safe only because this is the
        # ONE worker thread and the GUI thread never prints. Two workers would interleave.
        with contextlib.redirect_stdout(e._QueueWriter(S.q)):
            scope = depth0 = None
            try:
                if not args.scope6022:
                    scope = e.connect(args.resource)
                    try: depth0 = scope.query(':ACQuire:POINts?').strip()
                    except Exception: depth0 = None
                    e.drain(scope)                     # drop any stale reply before :MEASure polling
                    e.measure_on(scope)
                    scope.write(':TRIGger:SWEep AUTO')

                def aim():
                    i = self.target()
                    if i is not None:
                        r = S.rows[i]
                        args.mode, args.setpoint, args.load = r['mode'], e.g(r['setting']), r['load_ohm']
                        args.expect_w = r['expected_W']             # pre-range while the pedal is up
                        args.envelope = bool(r.get('envelope'))     # the PROFILE decides, not the tech
                    S.q.put(('sync',))

                def took_force():
                    if S.force:
                        S.force = False
                        return True
                    return False

                def took_reaim():
                    if S.reaim:
                        S.reaim = False
                        aim()                    # new expected watts -> new predicted ranges
                        return True
                    return False

                aim()
                kw = dict(stop=lambda: S.stop, force=took_force, retarget=took_reaim,
                          phase=lambda k: S.q.put(('phase', k)))
                for m, railed in (e.fire_loop_6022(args, **kw) if args.scope6022 else e.fire_loop(scope, args, **kw)):
                    i = self.target()
                    if i is None:
                        print("  no pending point — pick a row and press Re-read row")
                    else:
                        # ponytail: single atomic dict/attr writes; a Re-read pressed in the same
                        # instant a burst lands is lost -- press it again. A lock buys nothing.
                        S.meas[i] = m
                        S.cursor = None
                        S.last = i          # the next aim walks DOWN from here
                        S.unsaved_results = True
                    aim()
            except Exception as x:
                print(f"STOPPED: {friendly(x)}")
                S.q.put(('fatal', friendly(x)))
            finally:
                S.stop = True
                try: scope.write(f':ACQuire:POINts {depth0}')   # envelope mode left it deep
                except Exception: pass
                try: scope.close()
                except Exception: pass
                S.q.put(('sync',))
                S.q.put(('done',))

    def preflight(self):
        """Everything that can be checked before the scope is touched. Returns (args, checklist)
        or None after telling the tech exactly what to fix."""
        e, S = self.e, self.S
        f = {k: w.text().strip() for k, w in self.fields.items()}
        bad = []
        if not S.rows:
            bad.append("No machine profile. Toolbar: Open profile (or build one on tab 1).")
        if not f['sn']:
            bad.append("Type the Unit S/N (the serial number on the ESU). It goes on the report.")
        try:
            turns = int(f['turns'])
            if not 1 <= turns <= 10:
                raise ValueError
        except ValueError:
            bad.append("Coil turns must be a whole number 1–10: count the passes of the lead THROUGH the coil.")
            turns = 0
        try:
            vmult = float(f['vmult'] or 1)
            if vmult <= 0:
                raise ValueError
        except ValueError:
            bad.append("V-tap mult must be a number above 0. Use 1.0 if you are not sure.")
            vmult = 0
        if f['fire_ch'] not in ('1', '2'):
            bad.append("Fire CH must be 1 or 2. Use 2.")
        try:
            headroom = int(f['headroom'] or 0)
        except ValueError:
            bad.append("Headroom must be a whole number. Use 2.")
            headroom = 0
        if bad:
            self.err("Cannot start yet", "Fix this first:\n\n• " + "\n• ".join(bad))
            return None
        nospec = [r for r in S.rows if not r['expected_W'] and r['setting']]
        if nospec and not self.ask("No spec", f"{len(nospec)} row(s) have no expected watts (orange on tab 1).\n"
                                              "They will read as 'no spec' instead of PASS/FAIL.\n\nStart anyway?"):
            return None
        if S.dirty and not self.ask("Profile not saved", "The profile has changes that are not saved.\n"
                                                         "Start anyway? (Save profile is on the toolbar.)"):
            return None
        args = e.make_parser().parse_args([])      # every default, from the one place
        args.load = S.rows[0]['load_ohm']
        args.turns, args.vmult, args.fire_ch, args.headroom = turns, vmult, int(f['fire_ch']), headroom
        args.acq = 'NORMal'
        args.scope6022 = self.sbox.currentText() == 'Hantek 6022BE'   # read here, not in the thread
        args.hvprobe = e.HV_PROBES_6022[self.hbox.currentText()]
        loads = [str(e.g(x)) for x in sorted({r['load_ohm'] for r in S.rows})]
        ch1 = (f"the {self.hbox.currentText()} HV probe (set it on the 6022 CH1 probe box above)" if args.scope6022
               else "the HV probe. Scope CH1 probe menu = the ratio printed on the probe (100X for 100:1)")
        check = (f"Machine:  {self.model() or '(no model name)'}\n"
                 f"Unit S/N:  {f['sn']}\n"
                 f"Scope:  {self.sbox.currentText()}\n\n"
                 "CHECK THE HOOKUP BEFORE YOU PRESS OK:\n"
                 f"  1. CH1 = {ch1}.\n"
                 "      Probe tip on the ACTIVE side of the load, ground clip on the RETURN side.\n"
                 f"  2. CH2 = Pearson coil. The ESU lead goes through it {turns} time(s).\n"
                 f"  3. Load bank set to: {', '.join(loads)} Ω (what the profile says).\n"
                 "  4. Scope channels on DC coupling. Nothing else using the scope.\n\n"
                 "Wrong hookup? The program will warn you in a yellow strip. Read it.")
        return args, check

    def start(self):
        S = self.S
        if self.busy():
            return self.err("Start", "The scope is in use (Live tab or Probe comp). Stop that first.")
        got = self.preflight()
        if not got:
            return
        args, check = got
        box = W.QMessageBox(W.QMessageBox.Question, "Ready to start?", check,
                            W.QMessageBox.Ok | W.QMessageBox.Cancel, self)
        box.button(W.QMessageBox.Ok).setText("Hookup checked — START")
        if box.exec() != W.QMessageBox.Ok:
            return
        S.stop = False
        self.warnbar.hide()
        self.nb.setCurrentWidget(self.rf)
        S.thread = threading.Thread(target=self.worker, args=(args,), daemon=True)
        S.thread.start()
        self.buttons()

    def stop(self):
        self.S.stop = True
        self.setphase('idle')
        self.log("stopping after the current burst…")

    def force_rearm(self):
        if not (self.S.thread and self.S.thread.is_alive()):
            return self.info("Force re-arm", "Nothing is running. Press START first.")
        self.S.force = True
        self.log("forcing re-arm…")

    def save_results(self):
        e, S = self.e, self.S
        if not S.meas:
            return self.info("Save report", "Nothing measured yet.")
        sn = (self.fields['sn'].text().strip() or 'NA').replace(' ', '_')
        name = e.profile_slug(os.path.splitext(os.path.basename(S.path))[0] if S.path else self.model() or 'machine')
        start = os.path.join(e.prefs().get('results_dir', ''), f"{name}_{sn}_results.pdf")
        p, flt = W.QFileDialog.getSaveFileName(self, "Save test results", start, "PDF report (*.pdf);;CSV data (*.csv)")
        if not p:
            return
        if not p.lower().endswith(('.pdf', '.csv')):
            p += '.csv' if 'csv' in flt.lower() else '.pdf'
        try:
            if p.lower().endswith('.csv'):
                e.results_csv(p, sn, self.model(), S.rows, dict(S.meas))
            else:
                e.results_pdf(p, sn, self.model() or name, S.rows, dict(S.meas))
        except (OSError, UnicodeError) as x:
            return self.err("Save report", f"Could not write {p}\n(is it open in another program?)\n\n{x}")
        e.prefs(results_dir=os.path.dirname(p))
        S.unsaved_results = False
        if self.ask("Saved", f"{p}\n\nOpen it now?"):
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(p))

    # ---------------------------------------------------------------- probe comp (6022 only)
    def probe_comp(self):
        """Live averaged CAL corner, error %, trim to 0 or save the correction. The correction
        goes to esu_meter.CAL_FILE for the selected probe ratio; Run, Live and ESU Meter use it."""
        import numpy as np
        import esu_meter as em
        e, S = self.e, self.S
        if self.sbox.currentText() != 'Hantek 6022BE':
            return self.info("Probe comp", "Probe comp is for the Hantek 6022BE only.\n"
                                           "Pick it in Scope on tab 2 first.")
        if self.busy():
            return self.err("Probe comp", "Stop the run / Live view first.")
        pname = self.hbox.currentText()
        probe = e.HV_PROBES_6022[pname]
        if probe > 200:
            return self.err("Probe comp", f"The CAL square is 2 V: through a {pname} probe that is "
                                          f"{2000 / probe:.0f} mV, too small for the 6022 to see. "
                                          "Use it for 100:1 or x10.")
        dlg = W.QDialog(self)
        dlg.setWindowTitle(f"Probe comp — {pname} probe on CH1")
        lay = W.QVBoxLayout(dlg)
        t = W.QLabel("Probe on CH1: tip on the CAL hook, ground clip on CAL ground. Turn the probe's trimmer "
                     "until the corner reads 0% (green). Can't get there? Press Save as correction.")
        t.setWordWrap(True)
        lay.addWidget(t)
        big = W.QLabel("starting…"); big.setStyleSheet("font-size:26pt; font-weight:bold; font-family:Consolas")
        sub = W.QLabel(""); sub.setStyleSheet("color:#555"); sub.setWordWrap(True)
        cv = Plot(560, 220, 'white')
        saved = W.QLabel("")
        for w in (big, sub, cv, saved):
            lay.addWidget(w)
        st = dict(stop=False, last=None, shape=None)
        q2 = queue.Queue()

        def show_saved():
            k = em.vcal(probe)
            saved.setText(f"Correction in use for {pname}: x{k:.3f}" + ("  (none)" if k == 1.0 else ""))

        def draw(p, CW, CH):
            def ypix(f):                              # fraction of step -> pixel; +-30% visible
                return CH / 2 - f / 0.30 * (CH / 2 - 10)
            for f, col in ((0.02, '#bfe3c6'), (-0.02, '#bfe3c6'), (0, '#888')):
                p.setPen(pen(col, 1, f != 0)); p.drawLine(QtCore.QPointF(0, ypix(f)), QtCore.QPointF(CW, ypix(f)))
            p.setPen(pen('#555')); p.drawText(12, 16, "0–500 µs after the CAL edge")
            sh = st['shape']
            if sh is None:
                return
            n = min(len(sh), int(500e-6 * e.CAL_FS))
            pts = [QtCore.QPointF(i * (CW - 20) / max(1, n - 1) + 10, ypix(float(np.clip(sh[i], -0.3, 0.3))))
                   for i in range(n)]
            p.setPen(pen('#0b4f9e', 2)); p.drawPolyline(pts)

        cv.draw = draw

        def poll():
            try:
                while True:
                    kind, x = q2.get_nowait()
                    if kind == 'err':
                        big.setText("—"); big.setStyleSheet(big.styleSheet() + ";color:#a51c1c"); sub.setText(x)
                    elif kind == 'clip':
                        big.setText("CLIPPED"); sub.setText(x)
                    else:
                        st['last'], st['shape'] = x, x['shape']
                        ok = abs(x['err']) <= 0.02
                        big.setText(f"corner {x['err']:+.1%}")
                        big.setStyleSheet(f"font-size:26pt; font-weight:bold; font-family:Consolas;"
                                          f"color:{'#12802f' if ok else '#a51c1c'}")
                        vs = x['step']
                        sub.setText(f"{'over' if x['err'] > 0 else 'under'}compensated -> correction x{x['k']:.3f}"
                                    f"     DC step {vs:.2f} V (CAL is ~2 V"
                                    + ("" if 1.6 <= vs <= 2.4 else " — check the probe is on CAL and the ratio") + ")")
                        cv.update()
            except queue.Empty:
                pass

        def worker():
            sc = None
            try:
                sc = em.Scope(lambda m: q2.put(('err', m)))
                s6 = sc.s
                s6.set_calibration_frequency(e.CAL_HZ)
                s6.set_num_channels(2); s6.set_sample_rate(e.CAL_RATE_ID)
                s6.set_ch1_voltage_range(10); s6.set_ch2_voltage_range(10)   # +-0.5 V: 20 mVpp at 100:1
                per = int(e.CAL_FS / e.CAL_HZ)
                s6.read_data(20000, raw=True, timeout=3000)
                while not st['stop']:
                    c1, _ = s6.read_data(100 * per, raw=True, timeout=5000)
                    raw = np.frombuffer(c1, np.uint8)
                    if np.mean((raw <= 1) | (raw >= 254)) > 0.001:
                        q2.put(('clip', "over the +-0.5 V range: is the probe set to its divide position?"))
                        continue
                    r = e.comp_error(sc.volts(raw, 10, 1) * probe)
                    q2.put(('data', r) if r else ('err', "no square wave on CH1 — is the probe on the CAL hook?"))
            except Exception as x:
                q2.put(('err', friendly(x)))
            finally:
                if sc:
                    with contextlib.suppress(Exception):
                        sc.s.set_calibration_frequency(1000)
                    sc.close()

        def save():
            r = st['last']
            if not r:
                return
            em.save_vcal(probe, r['k'], f"probe comp on CAL: corner {r['err']:+.1%}")
            show_saved(); self.log(f"6022 V correction for {pname} probe saved: x{r['k']:.3f} (corner {r['err']:+.1%})")

        def clear():
            em.save_vcal(probe, 1.0, "cleared: probe trimmed flat on CAL")
            show_saved(); self.log(f"6022 V correction for {pname} probe cleared (x1.000)")

        bar = W.QHBoxLayout()
        for txt, fn in (("Save as correction", save), ("Clear correction (trimmed flat)", clear)):
            b = W.QPushButton(txt); b.clicked.connect(fn); bar.addWidget(b)
        bar.addStretch()
        b = W.QPushButton("Close"); b.clicked.connect(dlg.accept); bar.addWidget(b)
        lay.addLayout(bar)
        show_saved()
        tm = QtCore.QTimer(dlg, timeout=poll, interval=200); tm.start()
        S.thread = threading.Thread(target=worker, daemon=True)   # blocks Start / Live while open
        S.thread.start()
        self.buttons()
        dlg.exec()
        st['stop'] = True
        S.thread.join(2)
        self.buttons()

    # ---------------------------------------------------------------- tab 3: load convert
    def tab_convert(self):
        e = self.e
        cf = W.QWidget()
        self.nb.addTab(cf, " 3. Load convert ")
        lay = W.QVBoxLayout(cf)
        t = W.QLabel("Restate a spec written for an oddball load at a load your bank can build. "
                     "Source = the profile open on tab 1.")
        t.setWordWrap(True); lay.addWidget(t)
        self.c_src = W.QLabel("(no profile open)"); self.c_src.setStyleSheet("color:#666"); lay.addWidget(self.c_src)
        mid = W.QGridLayout()
        mid.addWidget(W.QLabel("Mode(s) to convert"), 0, 0)
        self.c_modes = W.QListWidget(); self.c_modes.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
        self.c_modes.setMaximumWidth(300)
        mid.addWidget(self.c_modes, 1, 0, len(e.LOAD_MODELS) + 1, 1)
        mid.addWidget(W.QLabel("Convert to Ω"), 0, 1)
        self.c_r = W.QLineEdit(); self.c_r.setMaximumWidth(90); mid.addWidget(self.c_r, 0, 2)
        self.c_model = W.QButtonGroup(self)
        for i, (k, lbl, _) in enumerate(e.LOAD_MODELS):
            rb = W.QRadioButton(lbl); rb.setProperty('k', k)
            rb.setChecked(k == 'regulated')
            self.c_model.addButton(rb)
            mid.addWidget(rb, 1 + i, 1, 1, 3)
        self.c_model.buttonClicked.connect(lambda _b: self.crender())
        mid.addWidget(W.QLabel("R:W points"), len(e.LOAD_MODELS) + 1, 1)
        self.c_curve = W.QLineEdit(); mid.addWidget(self.c_curve, len(e.LOAD_MODELS) + 1, 2, 1, 2)
        lay.addLayout(mid)
        self.c_note = W.QLabel(""); self.c_note.setWordWrap(True); lay.addWidget(self.c_note)
        self.c_warn = W.QLabel(""); self.c_warn.setWordWrap(True); self.c_warn.setStyleSheet("color:#a51c1c")
        lay.addWidget(self.c_warn)
        self.ctv = table(['Mode', 'Setting', 'Spec as written', 'Restated', '×'], (110, 80, 240, 240, 70))
        lay.addWidget(self.ctv, 1)
        b = W.QPushButton("Write converted profile…"); b.clicked.connect(self.cwrite)
        lay.addWidget(b, 0, QtCore.Qt.AlignRight)
        self.c_modes.itemSelectionChanged.connect(self.crender)
        self.c_r.textChanged.connect(lambda _t: self.crender())
        self.c_curve.textChanged.connect(lambda _t: self.crender())

    def cmodel(self):
        return self.c_model.checkedButton().property('k')

    def cpicked(self):
        """Selected mode names, read from the parallel list -- a mode name may contain spaces."""
        return [self.S.cnames[self.c_modes.row(it)] for it in self.c_modes.selectedItems()
                if self.c_modes.row(it) < len(self.S.cnames)]

    def crefresh(self):
        """Mode list + source label follow whatever tab 1 has open."""
        e, S = self.e, self.S
        keep = set(self.cpicked())
        self.c_modes.blockSignals(True)
        self.c_modes.clear()
        loads = {}
        for r in S.rows:
            loads.setdefault(r['mode'], set()).add(r['load_ohm'])
        S.cnames = [m for m, _ in sorted(loads.items())]
        for m in S.cnames:
            it = W.QListWidgetItem(f"{m}   ({', '.join(f'{e.g(x)}Ω' for x in sorted(loads[m]))})")
            self.c_modes.addItem(it)
            it.setSelected(m in keep)
        self.c_modes.blockSignals(False)
        self.c_src.setText((S.path or "(unsaved profile on tab 1)") if S.rows else "(no profile open)")
        self.crender()

    def crender(self):
        e, S = self.e, self.S
        self.ctv.setRowCount(0)
        self.c_warn.setText("")
        picked, model = self.cpicked(), self.cmodel()
        self.c_note.setText(next(d for k, _, d in e.LOAD_MODELS if k == model))
        if not picked or not self.c_r.text().strip():
            return
        try:
            target = float(self.c_r.text())
            curve = e.parse_curve(self.c_curve.text()) if model == 'curve' else None
            rows = e.convert_rows(S.rows, picked, target, model, curve)
        except (ValueError, ZeroDivisionError, KeyError) as x:
            return self.c_warn.setText(str(x))
        # Show what EVERY model says, so the size of the assumption is on screen next to the answer.
        srcs = sorted({r['load_ohm'] for r in S.rows if r['mode'] in set(picked) and r['load_ohm'] != target})
        spread, worst = [], 1.0
        for rs in srcs:
            fs = {k: e.load_factor(k, rs, target) for k, _, _ in e.LOAD_MODELS if k != 'curve'}
            spread.append(f"{e.g(rs)}Ω→{e.g(target)}Ω: " + " · ".join(f"{k} ×{v:.3f}" for k, v in fs.items()))
            worst = max(worst, max(fs.values()) / min(fs.values()))
        if not spread:
            return
        msg = "every model at this load — " + "   |   ".join(spread)
        if worst > 1.05:
            msg += (f"\nThe models disagree by {100 * (worst - 1):.0f}%, which is more than any tolerance you "
                    "are grading against. Read the manual's power-vs-load diagram for this mode and use "
                    "'curve', or measure one setting at both loads on a known-good unit — do not guess.")
        self.c_warn.setText(msg)
        out = []
        for a, b in zip(S.rows, rows):
            if a['load_ohm'] == b['load_ohm'] and a['expected_W'] == b['expected_W']:
                continue
            la, ha = e.band_to('minmax', a['expected_W'], a['tol_pct'])
            lb, hb = e.band_to('minmax', b['expected_W'], b['tol_pct'])
            out.append((b['mode'], e.g(b['setting']), f"{la:.4g} – {ha:.4g} W @ {e.g(a['load_ohm'])}Ω",
                        f"{lb:.4g} – {hb:.4g} W @ {e.g(b['load_ohm'])}Ω",
                        f"{(b['expected_W'] / a['expected_W']) if a['expected_W'] else 1:.3f}"))
        fill(self.ctv, out)

    def cwrite(self):
        e, S = self.e, self.S
        picked = self.cpicked()
        if not S.rows or not picked:
            return self.info("Convert", "Open a profile on tab 1 and pick the mode(s).")
        mdl = self.cmodel()
        try:
            target = float(self.c_r.text())
            curve = e.parse_curve(self.c_curve.text()) if mdl == 'curve' else None
            rows = e.convert_rows(S.rows, picked, target, mdl, curve)
        except (ValueError, ZeroDivisionError) as x:
            return self.err("Convert", str(x))
        base = os.path.splitext(os.path.basename(S.path))[0] if S.path else (self.model() or 'machine')
        start = os.path.join(os.path.dirname(S.path) if S.path else e.prefs().get('profile_dir', ''),
                             f"{e.profile_slug(base)}-{e.g(target)}ohm.csv")
        p, _ = W.QFileDialog.getSaveFileName(self, "Write converted profile", start, "Machine profile (*.csv)")
        if not p:
            return
        # The note rides in the model column, so every report off this profile says it is derived.
        note = f"{self.model() or base} [{'+'.join(picked)} spec restated at {e.g(target)} ohm, {mdl} model]"
        try:
            e.save_profile(p, note, rows, self.style_())
        except (OSError, UnicodeError) as x:
            return self.err("Convert", f"Could not write {p}\n\n{x}")
        if self.ask("Converted", f"{p}\n\nOpen it on tab 1 now?"):
            S.rows, S.meas, S.cursor, S.last, S.dirty = rows, {}, None, -1, False
            self.e_model.setText(note)
            self.setpath(p)
            self.prender()
            self.nb.setCurrentWidget(self.pf)

    # ---------------------------------------------------------------- tab 4: live
    # A plotter, not a test: watts over time while the tech turns the knob. Nothing is graded
    # into the results. Same reading as `python esu_live.py`.
    def tab_live(self):
        lf = W.QWidget()
        self.nb.addTab(lf, " 4. Live ")
        lay = W.QVBoxLayout(lf)
        bar = W.QHBoxLayout()
        bar.addWidget(W.QLabel("Band (W, optional)  min"))
        self.l_lo = W.QLineEdit(); self.l_lo.setMaximumWidth(80); bar.addWidget(self.l_lo)
        bar.addWidget(W.QLabel("max"))
        self.l_hi = W.QLineEdit(); self.l_hi.setMaximumWidth(80); bar.addWidget(self.l_hi)
        bar.addWidget(W.QLabel("   Coil turns + scope come from tab 2.   ~3 s per reading."))
        bar.addStretch()
        self.l_start = W.QPushButton("▶  Start live view"); self.l_start.clicked.connect(self.lstart)
        self.l_stop = W.QPushButton("■  Stop"); self.l_stop.clicked.connect(self.lstop)
        for b in (self.l_start, self.l_stop):
            b.setMinimumHeight(48); b.setStyleSheet("font-size:13pt; font-weight:bold")
            bar.addWidget(b)
        lay.addLayout(bar)
        self.l_txt = W.QLabel("press Start live view, then key the ESU")
        self.l_txt.setAlignment(QtCore.Qt.AlignCenter)
        self.l_txt.setStyleSheet("font-size:30pt; font-weight:bold; color:#4a4a4a")
        self.l_sub = W.QLabel(""); self.l_sub.setAlignment(QtCore.Qt.AlignCenter)
        self.l_sub.setStyleSheet("font-size:13pt")
        self.l_cv = Plot(960, 440, '#101418')
        self.l_cv.draw = self.ldraw_paint
        for w in (self.l_txt, self.l_sub):
            lay.addWidget(w)
        lay.addWidget(self.l_cv, 1)
        for w in (self.l_lo, self.l_hi):
            w.textChanged.connect(lambda _t: (setattr(self.S, 'lb', self.lband()), self.ldraw()))

    def lband(self):
        try:
            lo, hi = float(self.l_lo.text()), float(self.l_hi.text())
            return (min(lo, hi), max(lo, hi))
        except ValueError:
            return None

    def ldraw(self):
        self.l_cv.update()

    def ldraw_paint(self, p, LW, LH):
        band = self.lband()
        top, xy = self.e.plot_points(self.S.lw, LW, LH, band)
        p.setFont(QtGui.QFont(p.font().family(), 9))
        for k in range(6):                                   # gridlines, 0 .. top
            y = LH - 40 - (LH - 80) * k / 5
            p.setPen(pen('#2a3038')); p.drawLine(QtCore.QPointF(40, y), QtCore.QPointF(LW - 8, y))
            p.setPen(pen('#8a96a3'))
            p.drawText(QtCore.QRectF(0, y - 8, 36, 16), QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter, f"{top * k / 5:.3g}")
        p.drawText(40, 18, "W")
        for b in (band or ()):
            y = LH - 40 - (LH - 80) * b / top
            p.setPen(pen('#3fb950', 1, True)); p.drawLine(QtCore.QPointF(40, y), QtCore.QPointF(LW - 8, y))
        pts = [QtCore.QPointF(xy[i], xy[i + 1]) for i in range(0, len(xy) - 1, 2)]
        if len(pts) >= 2:
            p.setPen(pen('#ffd24a', 2)); p.drawPolyline(pts)
        if pts:
            p.setBrush(QtGui.QColor('#ffd24a')); p.setPen(QtCore.Qt.NoPen); p.drawEllipse(pts[-1], 4, 4)

    def lshow(self, r):
        S = self.S
        S.lw = (S.lw + [r['w'] if r['on'] else None])[-120:]    # ~6 minutes at ~3 s a reading
        if r['on']:
            arrow = {'UP': '▲ ', 'DOWN': '▼ ', 'same': '= '}.get(r['trend'], '')
            col = {'LOW': '#c0392b', 'HIGH': '#c0392b', 'OK': '#12802f'}.get(r['grade'], '#0b4f9e')
            self.l_txt.setText(f"{arrow}{r['w']:.2f} W   {r['grade']}")
            self.l_txt.setStyleSheet(f"font-size:30pt; font-weight:bold; color:{col}")
            self.l_sub.setText(f"{r['vrms']:.1f} Vrms   {r['irms']:.3f} A   {r['ohm']:.0f} Ω"
                               + ("   RAILED, re-ranging" if r['railed'] else ""))
        else:
            self.l_txt.setText("no output")
            self.l_txt.setStyleSheet("font-size:30pt; font-weight:bold; color:#4a4a4a")
            self.l_sub.setText(f"CH1 {r['vpp']:.3g} Vpp at {r['vs']:g} V/div   CH2 {r['ipp']:.3g} Vpp at {r['is']:g} V/div")
        self.ldraw()

    def lworker(self, turns, is6022, probe):
        e, S = self.e, self.S
        scope = None
        try:
            if is6022:
                import esu_meter as em
                scope, st = em.Scope(print), {'g': {1: 1, 2: 1}, 'last': None, 'probe': probe * em.vcal(probe)}
                while not S.lstop:
                    S.q.put(('live', e.live_read_6022(scope, st, turns, S.lb)))
                    time.sleep(0.3)              # ~3 frames/s: readable, and the trend history spans ~40 s
                return
            scope = e.connect(None)
            st = e.live_setup(scope)
            while not S.lstop:
                S.q.put(('live', e.live_read(scope, st, turns, S.lb)))
        except Exception as x:
            S.q.put(('liveerr', friendly(x)))
        finally:
            with contextlib.suppress(Exception):
                scope.close()
            S.q.put(('livedone',))

    def lstart(self):
        S = self.S
        if self.busy():
            return self.err("Live", "The scope is in use (a test run or Probe comp). Stop it first.")
        try:
            turns = int(self.fields['turns'].text() or 3)
            if not 1 <= turns <= 10:
                raise ValueError
        except ValueError:
            return self.err("Live", "Coil turns on tab 2 must be a whole number 1–10.")
        S.lstop, S.lw, S.lb = False, [], self.lband()
        self.l_txt.setText("connecting…")
        S.lthread = threading.Thread(target=self.lworker, daemon=True,
                                     args=(turns, self.sbox.currentText() == 'Hantek 6022BE',
                                           self.e.HV_PROBES_6022[self.hbox.currentText()]))
        S.lthread.start()
        self.buttons()

    def lstop(self):
        self.S.lstop = True
        self.l_txt.setText("stopping…")

    # ---------------------------------------------------------------- message pump + close
    def pump(self):
        S = self.S
        try:
            while True:
                msg = S.q.get_nowait()
                k = msg[0]
                if k == 'log': self.log(msg[1])
                elif k == 'sync': self.rsync()
                elif k == 'phase':
                    self.setphase(msg[1])
                    if msg[1] == 'capture':
                        self.warnbar.hide()      # a new burst: the last one's warning no longer applies
                elif k == 'live': self.lshow(msg[1])
                elif k in ('liveerr', 'fatal'): self.err("Scope problem", msg[1])
                elif k == 'livedone':
                    self.l_txt.setText("stopped")
                    self.l_txt.setStyleSheet("font-size:30pt; font-weight:bold; color:#4a4a4a")
                    self.buttons()
                elif k == 'done':
                    self.setphase('idle'); self.log("— stopped —")
                    self.buttons()
        except queue.Empty:
            pass

    def closeEvent(self, ev):
        S = self.S
        why = []
        if S.unsaved_results:
            why.append("measured results that are not saved as a report")
        if S.dirty and S.rows:
            why.append("profile changes that are not saved")
        if why and not self.ask("Close?", "You have " + " and ".join(why) + ".\nThey will be lost. Close anyway?"):
            return ev.ignore()
        S.stop = S.lstop = True
        ev.accept()


def install_excepthook():
    """--windowed has no console, so an unhandled exception is silence: put it on screen."""
    import sys
    def hook(t, v, tb):
        W.QMessageBox.critical(None, "Unexpected error", "".join(traceback.format_exception(t, v, tb)))
    sys.excepthook = hook

