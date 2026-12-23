"""Hantek 6022BE support for esu_test.py: USB driver wrapper (Scope), channel maths, probe calibration.
The live readout that used to be this file's own window (esu_meter.exe) is now the wizard's Live tab.

CH1 = voltage (HV probe), CH2 = current (Pearson coil). Shows Vrms / Vpp / frequency / crest / Irms and
power three ways into the load. Firmware: Hantek6022API FW0210, uploaded on every connect (the scope has
no permanent firmware storage). Calibration: the offsets/gains in the scope's EEPROM (calibrate_6022 -e).

  python esu_meter.py             # maths self-check, no scope needed
"""
import json, time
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


def fmt(x, spec, unit):
    """Fixed unit + fixed decimals, padded: digits and decimal points stay put as values change."""
    w = len(spec % 0.0)
    return '%s %-3s' % (('—'.rjust(w)) if x is None or x != x else spec % x, unit)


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
    assert fmt(3.14159, '%8.1f', 'W') == '     3.1 W  ' and len(fmt(None, '%8.1f', 'W')) == len(fmt(1234.5, '%8.1f', 'W'))
    print('selftest OK')


if __name__ == '__main__':
    selftest()
