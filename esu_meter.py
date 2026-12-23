"""ESU Meter -- Hantek 6022BE live ESU output readout for techs. Double-click, plug in the scope, key the ESU.

CH1 = voltage (HV probe), CH2 = current (Pearson coil). Shows Vrms / Vpp / frequency / crest / Irms and
power three ways into the load. Firmware: Hantek6022API FW0210, uploaded on every connect (the scope has
no permanent firmware storage). Calibration: the offsets/gains in the scope's EEPROM (calibrate_6022 -e).

  python esu_meter.py             # the window
  python esu_meter.py --selftest  # maths check, no scope needed
"""
import csv, json, queue, sys, threading, time
from datetime import datetime
from pathlib import Path
import numpy as np

VPROBES = {'HV probe 1000:1': 1000.0, 'HV probe 100:1': 100.0, 'x10 probe': 10.0, 'x1 probe': 1.0, 'Off': 0.0}
COILS = {'Pearson 0.1 V/A (1 MOhm)': 0.1, 'Pearson 0.05 V/A (50 Ohm)': 0.05, 'Off': 0.0}
GAINS = (1, 2, 5, 10)                  # +-5 V, +-2.5 V, +-1 V, +-0.5 V at the BNC
SAMPLES = 65536                        # per channel: 5.5 ms at 12 MS/s
MIN_CODES = 3     # rms in ADC codes that counts as "ESU keyed". Idle measured <1 code rms (2026-11-24);
                  # 6 missed low CUT settings (~6 codes at x10). Calibration knob.
RAIL_FRAC = 0.001  # >0.1% of samples at code 0/255 = clipped. Calibration knob.
NO_DRIVER = ('No Windows driver for the scope (USB ID %s, shows as "%s"). One-time fix on this PC: '
             'Zadig > Options > List All Devices > pick it > WinUSB > Install Driver. Then reopen this program.')
IN_USE = ('The scope is in use by another program - close ESU Test / ESU Meter / OpenHantek, '
          'then it reconnects by itself.')
PREFS = Path.home() / '.esu_meter.json'
# 6022 voltage-channel calibration, shared by ESU Test (Run + Live) and ESU Meter, one factor per probe
# ratio. Made by ESU Test > Run > "Probe comp": the probe on the 6022's CAL square, corner vs flat top
# (trim the probe to 0%, or save the remaining error). Why: an HV probe compensated on another scope sits
# on a wrong high-frequency plateau on the 6022's input (2026-11-24: +11.9% corner on CAL, and V/I read
# 56.0 ohm on a 50.0 ohm load). Above a few kHz that error is one flat factor, so one value covers every
# ESU carrier.
CAL_FILE = Path.home() / '.esu_6022_cal.json'


def vcal(probe):
    """Voltage correction for this probe ratio, 1.0 if never calibrated."""
    try:
        return float(json.loads(CAL_FILE.read_text())[str(float(probe))]['k'])
    except Exception:
        return 1.0


def save_vcal(probe, k, note):
    try:
        d = json.loads(CAL_FILE.read_text())
    except Exception:
        d = {}
    d[str(float(probe))] = dict(k=k, note=note, date=datetime.now().isoformat(timespec='seconds'))
    CAL_FILE.write_text(json.dumps(d, indent=1))
OUT_DIR = Path.home() / 'Documents' / 'ESU Meter'


def chan_stats(raw, volts, fs, freq=True):
    """raw = ADC codes, volts = same samples scaled to the probe tip / coil amps.
    freq=False skips the FFT (freq = nan): on a 1M-sample grab it costs more than the USB read."""
    v = volts - volts.mean()           # an ESU delivers no DC; any DC here is scope offset
    k = float('nan')
    if freq:
        w = np.abs(np.fft.rfft(v * np.hanning(len(v))))
        w[:3] = 0
        k = int(np.argmax(w))
        if 0 < k < len(w) - 1:         # parabolic peak interpolation
            a, b, c = np.log(w[k - 1:k + 2] + 1e-12)
            k += 0.5 * (a - c) / (a - 2 * b + c)
    rms = float(np.sqrt(np.mean(v ** 2)))
    sd = float(np.std(raw.astype(float)))
    return dict(rms=rms, pp=float(np.ptp(v)), freq=k * fs / len(v),
                crest=float(np.max(np.abs(v)) / rms) if rms else 0.0,
                pp_codes=int(np.ptp(raw)), sd=sd, keyed=sd >= MIN_CODES,
                clipped=bool(np.mean((raw <= 1) | (raw >= 254)) > RAIL_FRAC), v=v)


def powers(v, i, load):
    """Three independent watts; when they disagree the hookup is wrong (see vault Power-Measurement-Method)."""
    p = {}
    if v is not None:
        p['P = V²/R'] = float(np.mean(v ** 2)) / load
    if i is not None:
        p['P = I²·R'] = float(np.mean(i ** 2)) * load
    if v is not None and i is not None:
        p['P = V·I'] = float(np.mean(v * i))
    return p


def next_gain(g, st):
    i = GAINS.index(g)
    if st['clipped'] and i > 0:
        return GAINS[i - 1]
    if not st['clipped'] and i + 1 < len(GAINS) and st['pp_codes'] * GAINS[i + 1] / g < 220:
        return GAINS[i + 1]
    return g


class Scope:
    def __init__(self, say):
        from PyHT6022.LibUsbScope import Oscilloscope
        s = Oscilloscope()
        if not s.setup():
            raise RuntimeError('Plug in the Hantek 6022BE (already plugged in? unplug it and plug it back in)')
        self._open(s)
        if not s.is_device_firmware_present:
            say('Loading scope firmware...')
            # Not s.flash_firmware(): it waits forever for the scope to come back, and on a PC without the
            # WinUSB driver for the second identity (04B5:6022) it never does. Same upload, with a deadline.
            from PyHT6022.Firmware import dso6022be_firmware
            for p in dso6022be_firmware:
                s.device_handle.controlWrite(0x40, s.RW_FIRMWARE_REQUEST, p.value, s.RW_FIRMWARE_INDEX,
                                             p.data, timeout=5000)
            s.close_handle(release_interface=False)
            deadline = time.time() + 10
            while not (s.setup() and s.is_device_firmware_present):
                if time.time() > deadline:
                    raise RuntimeError(NO_DRIVER % ('04B5 6022', 'DSO-6022BE'))
                time.sleep(0.2)
            self._open(s)
        s.get_calibration_values()
        s.set_interface(0)
        self.s, self.nch = s, None

    @staticmethod
    def _open(s):
        try:
            ok = s.open_handle()
        except Exception as e:           # Windows: in use = LIBUSB_ERROR_ACCESS (seen 2026-11-24);
            ok = type(e).__name__        # no WinUSB driver = NOT_SUPPORTED / NOT_FOUND
        if ok is False or ok in ('USBErrorAccess', 'USBErrorBusy'):   # False = claimInterface refused
            raise RuntimeError(IN_USE)
        if ok is not True:
            bare = s.device.getVendorID() == s.NO_FIRMWARE_VENDOR_ID
            raise RuntimeError(NO_DRIVER % ('%04X %04X' % (s.device.getVendorID(), s.device.getProductID()),
                                            'Unknown Device' if bare else 'DSO-6022BE'))

    def grab(self, nch, g1, g2, n=None):
        s = self.s
        if nch != self.nch:
            s.set_num_channels(nch)
            s.set_sample_rate(24 if nch == 1 else 12)   # 2 channels share the USB bandwidth
            self.nch = nch
        s.set_ch1_voltage_range(g1)
        if nch == 2:
            s.set_ch2_voltage_range(g2)
        s.read_data(4096, raw=True, timeout=1000)       # drop data captured on the old range
        c1, c2 = s.read_data(n or SAMPLES, raw=True, timeout=2000)
        return np.frombuffer(c1, np.uint8), np.frombuffer(c2, np.uint8), (24e6 if nch == 1 else 12e6)

    def volts(self, raw, g, ch):
        # PyHT6022's scale_read_data() formula with the EEPROM calibration, vectorised: the library
        # returns a Python list, which on a 1M-sample grab costs ~0.1 s each way.
        s = self.s
        gain, off = (s.gain1, s.offset1) if ch == 1 else (s.gain2, s.offset2)
        return (raw.astype(float) - 128 - off[g]) * (5.12 * gain[g] / (g << 7))

    def close(self):
        try:
            self.s.close_handle()
        except Exception:
            pass


def worker(get_cfg, out, stop):
    scope, g1, g2 = None, 1, 1
    while not stop.is_set():
        try:
            if scope is None:
                scope = Scope(lambda m: out.put(('status', m)))
                out.put(('status', 'Scope connected - key the ESU'))
            cfg = get_cfg()
            use_v, use_i = cfg['vprobe'] > 0, cfg['coil'] > 0
            if not (use_v or use_i):
                out.put(('status', 'Both channels are Off'))
                time.sleep(0.5)
                continue
            nch = 2 if use_i else 1
            r1, r2, fs = scope.grab(nch, g1, g2)
            v = i = s1 = s2 = None
            ranging = False
            if use_v:
                s1 = chan_stats(r1, scope.volts(r1, g1, 1) * cfg['vprobe'], fs)
                v = s1['v']
                n = next_gain(g1, s1); ranging |= n != g1; g1 = n
            if use_i:
                s2 = chan_stats(r2, scope.volts(r2, g2, 2) / (cfg['coil'] * cfg['turns']), fs)
                i = s2['v']
                n = next_gain(g2, s2); ranging |= n != g2; g2 = n
            out.put(('data', dict(v=s1, i=s2, p=powers(v, i, cfg['load']), ranging=ranging,
                                  keyed=any(s and s['keyed'] for s in (s1, s2)))))
        except Exception as e:      # unplugged, driver, USB hiccup: drop the handle and retry
            if scope:
                scope.close()
            scope = None
            out.put(('status', str(e) or type(e).__name__))
            time.sleep(1.0)
    if scope:
        scope.close()


def fmt(x, spec, unit):
    """Fixed unit + fixed decimals, padded: digits and decimal points stay put as values change."""
    w = len(spec % 0.0)
    return '%s %-3s' % (('—'.rjust(w)) if x is None or x != x else spec % x, unit)


def hookup(p, s1, s2, load):
    """One plain sentence when the readings say the HOOKUP is wrong, else ''. Only judged with both
    channels showing signal: a resistive load makes V/I = the load and V·I positive, nothing else does."""
    if not (s1 and s2 and s1['keyed'] and s2['keyed'] and s2['rms'] and load == load):
        return ''
    if p.get('P = V·I', 0) < -0.3 * (p['P = V²/R'] * p['P = I²·R']) ** 0.5:
        return ('CURRENT IS BACKWARDS: turn the Pearson coil around, or the HV probe tip and ground '
                'clip are swapped. Power shown is sign-corrected; fix the hookup anyway.')
    z = s1['rms'] / s2['rms']
    if abs(z / load - 1) > 0.25:
        return ('V/I = %.0f Ohm but Load says %.0f Ohm. Check: CH1/CH2 swapped? CH1 probe setting = the '
                'probe? Coil turns = real passes? Load box = the load bank?' % (z, load))
    return ''


def gui():
    """The window (Qt / PySide6). Big numbers, one big Save button, a yellow strip when the hookup looks wrong."""
    from PySide6 import QtCore, QtWidgets as W
    try:
        prefs = json.loads(PREFS.read_text())
    except Exception:
        prefs = {}
    app = W.QApplication.instance() or W.QApplication([])
    app.setStyleSheet("* { font-size: 12pt; } QPushButton { min-height: 52px; padding: 4px 18px; "
                      "font-size: 14pt; font-weight: bold; }")
    win = W.QWidget()
    win.setWindowTitle('ESU Meter')
    win.setMinimumWidth(640)
    lay = W.QVBoxLayout(win)

    status = W.QLabel('Starting...')
    status.setStyleSheet('font-size:15pt; padding:8px; background:#ddd')
    lay.addWidget(status)
    warn = W.QLabel('')
    warn.setWordWrap(True)
    warn.setStyleSheet('background:#ffd24a; color:#3a2a00; font-size:13pt; font-weight:bold; padding:8px')
    warn.hide()
    lay.addWidget(warn)

    setup = W.QGridLayout()
    vp, co = W.QComboBox(), W.QComboBox()
    vp.addItems(list(VPROBES)); vp.setCurrentText(prefs.get('vprobe', 'HV probe 1000:1'))
    co.addItems(list(COILS)); co.setCurrentText(prefs.get('coil', 'Pearson 0.1 V/A (1 MOhm)'))
    turns = W.QSpinBox(); turns.setRange(1, 10); turns.setValue(int(prefs.get('turns', 1) or 1))
    load = W.QLineEdit(str(prefs.get('load', '500'))); load.setMaximumWidth(100)
    for r, (lab, w, tip) in enumerate((
            ('CH1 voltage', vp, 'The probe on CH1. Must match the ratio printed on the HV probe.'),
            ('CH2 current', co, 'The Pearson coil on CH2.'),
            ('Coil turns', turns, 'How many times the ESU lead passes THROUGH the coil.'),
            ('Load (Ohm)', load, 'The load bank setting, in ohms.'))):
        l = W.QLabel(lab); l.setToolTip(tip); w.setToolTip(tip)
        setup.addWidget(l, r // 2, (r % 2) * 2)
        setup.addWidget(w, r // 2, (r % 2) * 2 + 1)
    lay.addLayout(setup)

    grid = W.QGridLayout()
    names = ['Power', 'V rms', 'I rms', 'V peak-peak', 'Frequency', 'Crest factor']
    vals = {}
    for r, n in enumerate(names):
        grid.addWidget(W.QLabel(n), r, 0)
        vals[n] = W.QLabel('—')
        vals[n].setAlignment(QtCore.Qt.AlignRight)
        vals[n].setStyleSheet('font-family:Consolas,monospace; font-size:28pt; font-weight:bold')   # no jitter
        grid.addWidget(vals[n], r, 1)
    lay.addLayout(grid)
    other = W.QLabel('')
    other.setStyleSheet('font-family:Consolas,monospace; color:#555')
    lay.addWidget(other)

    held = W.QLabel('')
    held.setStyleSheet('font-size:14pt')
    lay.addWidget(held)
    bar = W.QHBoxLayout()
    bar.addWidget(W.QLabel('Note (mode / setting / SN):'))
    note = W.QLineEdit()
    bar.addWidget(note, 1)
    b_save = W.QPushButton('Save reading')
    bar.addWidget(b_save)
    lay.addLayout(bar)

    def cfg():
        try:
            ld = float(load.text())
        except ValueError:
            ld = 0.0
        pv = VPROBES.get(vp.currentText(), 0.0)
        return dict(vprobe=pv * vcal(pv), coil=COILS.get(co.currentText(), 0.0), turns=turns.value(),
                    load=ld if ld > 0 else float('nan'))

    state = dict(last=None, when=0.0)

    def setstatus(text, bg):
        status.setText(text)
        status.setStyleSheet('font-size:15pt; padding:8px; background:%s' % bg)

    def show(d):
        p = d['p']
        main = p.get('P = V·I', p.get('P = V²/R', p.get('P = I²·R')))
        h = hookup(p, d['v'], d['i'], cfg()['load'])
        if 'BACKWARDS' in h:
            main = -main               # same as esu_test.metrics: the size is right, the sign is the hookup
        s1, s2 = d['v'] or {}, d['i'] or {}
        src = s1 or s2
        vals['Power'].setText(fmt(main, '%8.1f', 'W'))
        vals['V rms'].setText(fmt(s1.get('rms'), '%8.1f', 'V'))
        vals['I rms'].setText(fmt(s2.get('rms'), '%8.3f', 'A'))
        vals['V peak-peak'].setText(fmt(s1.get('pp'), '%8.0f', 'V'))
        vals['Frequency'].setText(fmt(src.get('freq') / 1e3 if src else None, '%8.1f', 'kHz'))
        vals['Crest factor'].setText(fmt(src.get('crest'), '%8.2f', ''))
        other.setText('   '.join('%s: %s' % (k, fmt(x, '%6.1f', 'W')) for k, x in p.items()))
        warn.setText('⚠  ' + h)
        warn.setVisible(bool(h))

    def poll():
        try:
            while True:
                kind, x = q.get_nowait()
                if kind == 'status':
                    setstatus(x, '#bbf7d0' if 'connected' in x else '#fde68a')
                    continue
                clipped = any(s and s['clipped'] for s in (x['v'], x['i']))
                if x['keyed'] and not x['ranging'] and not clipped:
                    state.update(last=x, when=time.time())
                    show(x)
                    held.setText('LIVE'); held.setStyleSheet('font-size:14pt; color:#15803d; font-weight:bold')
                    setstatus('Reading', '#bbf7d0')
                elif x['keyed']:
                    setstatus('Clipped - adjusting range...' if clipped else 'Adjusting range...', '#fde68a')
                else:
                    if state['last']:
                        held.setText('HELD - last activation %d s ago' % (time.time() - state['when']))
                        held.setStyleSheet('font-size:14pt; color:#b45309; font-weight:bold')
                    setstatus('Waiting for activation (key the ESU)', '#e5e7eb')
        except queue.Empty:
            pass

    def save():
        d = state['last']
        if not d:
            W.QMessageBox.information(win, 'ESU Meter', 'Nothing to save yet - key the ESU first.')
            return
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        f = OUT_DIR / 'readings.csv'
        s1, s2, c = d['v'] or {}, d['i'] or {}, cfg()
        row = {'time': datetime.fromtimestamp(state['when']).isoformat(timespec='seconds'), 'note': note.text(),
               'load_ohm': c['load'], 'Vrms': s1.get('rms'), 'Vpp': s1.get('pp'), 'Irms': s2.get('rms'),
               'freq_Hz': (s1 or s2).get('freq'), 'crest': (s1 or s2).get('crest'),
               **{k: d['p'].get(k) for k in ('P = V²/R', 'P = I²·R', 'P = V·I')}}
        new = not f.exists()
        try:
            with open(f, 'a', newline='', encoding='utf-8-sig') as fh:
                w = csv.DictWriter(fh, fieldnames=list(row))
                if new:
                    w.writeheader()
                w.writerow(row)
        except PermissionError:
            W.QMessageBox.critical(win, 'ESU Meter', 'Could not write %s - is it open in Excel? Close it, then Save again.' % f)
            return
        held.setText('Saved to %s' % f); held.setStyleSheet('font-size:14pt; color:#1d4ed8')

    b_save.clicked.connect(save)
    q, stop = queue.Queue(), threading.Event()
    lock = threading.Lock()
    cur = [cfg()]

    def refresh_cfg():                 # widgets may only be read on the GUI thread
        with lock:
            cur[0] = cfg()

    def get_cfg():
        with lock:
            return dict(cur[0])

    t1 = QtCore.QTimer(win, timeout=refresh_cfg, interval=250); t1.start()
    t2 = QtCore.QTimer(win, timeout=poll, interval=100); t2.start()
    threading.Thread(target=worker, args=(get_cfg, q, stop), daemon=True).start()
    win.show()
    app.exec()
    try:
        PREFS.write_text(json.dumps(dict(vprobe=vp.currentText(), coil=co.currentText(), turns=turns.value(),
                                         load=load.text())))
    except Exception:
        pass
    stop.set()
    time.sleep(0.3)


def selftest():
    fs, n, R = 12e6, SAMPLES, 500.0
    t = np.arange(n) / fs
    vv = 200 * np.sin(2 * np.pi * 400e3 * t)              # 200 V peak into 500 Ohm
    raw = np.round(128 + 100 * np.sin(2 * np.pi * 400e3 * t)).astype(np.uint8)
    s = chan_stats(raw, vv + 3.0, fs)                      # DC offset must be removed
    assert abs(s['freq'] - 400e3) < 400, s['freq']
    assert abs(s['rms'] - 200 / 2 ** 0.5) < 0.5 and abs(s['crest'] - 2 ** 0.5) < 0.02
    assert s['keyed'] and not s['clipped']
    p = powers(s['v'], s['v'] / R, R)
    assert all(abs(x - 40.0) < 0.2 for x in p.values()), p  # 141.4 Vrms^2/500 = 40 W, all three agree
    assert chan_stats(np.full(n, 128, np.uint8), np.zeros(n), fs)['keyed'] is False
    assert chan_stats(np.clip(raw.astype(int) * 2 - 128, 0, 255).astype(np.uint8), vv, fs)['clipped']
    assert next_gain(1, dict(clipped=False, pp_codes=40)) == 2       # small signal -> more sensitive
    assert next_gain(2, dict(clipped=True, pp_codes=255)) == 1
    assert next_gain(1, dict(clipped=False, pp_codes=200)) == 1      # would clip at x2: stay
    v, i, si = s['v'], s['v'] / R, dict(s, rms=s['rms'] / R)
    assert hookup(powers(v, i, R), s, si, R) == ''                    # correct hookup: silent
    assert 'BACKWARDS' in hookup(powers(v, -i, R), s, si, R)           # coil the wrong way round
    assert 'V/I' in hookup(powers(v, i / 3, R), s, dict(si, rms=si['rms'] / 3), R)   # turns/ratio/swap
    assert fmt(3.14159, '%8.1f', 'W') == '     3.1 W  ' and len(fmt(None, '%8.1f', 'W')) == len(fmt(1234.5, '%8.1f', 'W'))
    print('selftest OK')


if __name__ == '__main__':
    selftest() if '--selftest' in sys.argv else gui()
