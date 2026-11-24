#!/usr/bin/env python3
"""
ESU output test bench — Hantek DSO2C50 over SCPI/USBTMC (PyVISA).

Ch1 = voltage across load (1000:1 HV probe), Ch2 = current (Pearson 110A).
Pulls both traces via the DSO2000 PRIVate waveform export, computes RF power
three ways, plots the capture, and writes an HTML report (print to PDF).

Setup + method: vault note Projects/Hardware/ESU-Output-Test-Bench.md
Waveform protocol reverse-engineered from github.com/phmarek/hantek-dso2000.

Install:  pip install pyvisa pyvisa-py pyusb numpy matplotlib
Driver (offline): Zadig once -> bind scope USBTMC interface to WinUSB.
Run:      python esu_test.py --sn ELLMAN123 --mode "cut 50W" --load 500 --setpoint 50
          python esu_test.py --list        list VISA resources + IDN
          python esu_test.py --calcheck     capture CH1, print Vpp (verify probe-comp)
          python esu_test.py --demo         self-test, no scope
"""
import argparse, base64, datetime, os, struct, sys, warnings

warnings.filterwarnings('ignore', category=UserWarning, module=r'pyvisa_py')  # silence TCPIP/HiSLIP discovery noise

# libusb-1.0.dll lives next to this script or bundled in the exe (_MEIPASS).
_dll_dir = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
os.environ['PATH'] = _dll_dir + os.pathsep + os.environ.get('PATH', '')

# ---- bench constants — SET THESE FOR YOUR RIG -----------------------------
# Scope is the source of truth: set each scope channel's PROBE ratio to your real probe
# (CH1 = your HV probe's 10x/1000x; CH2 = 1x for the Pearson BNC). Then :CHANnel:SCALe?
# already reports true volts and the program does NOT re-scale voltage.
PROBE_RATIO = 1.0      # leave at 1 — the scope's own probe setting handles CH1 voltage scaling
# Current is unavoidable in software: the Pearson is 0.1 V/A and the scope only shows volts.
COIL_V_PER_A = 0.1     # Pearson 110A: 0.1 (1 MO input) or 0.05 (50 O input). Amps = CH2_volts / this. CH2 probe = 1x.
CODES_PER_DIV = 25.0   # DSO2000 ADC = 25 codes/div. VERIFIED on our DSO2C50 fw 1.0.8 (2026-09-09)
                       # by stepping :CHANnel1:OFFSet one division at a time: +25,+25,+26,-24,-25 codes.
ADC_RAIL = 127         # signed-int8 saturation. MEASURED, and it is NOT the screen edge: the ADC rails
                       # at +/-128 codes = +/-5.12 divisions, while the screen is 8 div (+/-100 codes).
                       # So a trace drawn clipped at the top of the screen still carries VALID data out
                       # to 1.28x the screen edge; only past +/-127 does it truly saturate and read low.
# ---------------------------------------------------------------------------

BLOCK = 2000           # samples are interleaved in 2000-byte per-channel blocks
VDIV, HDIV = 8, 14     # DSO2000 grid: 8 vertical, 14 horizontal divisions
# :ACQuire:POINts is a PICKER, not a number. Anything else is silently ignored and the scope
# stays where it was -- which is how --envdepth 10000 spent weeks asking for a depth that does
# not exist, sleeping 0.6 s for the write to settle, and measuring at 4000 the whole time.
# 400000 reads back as 40000 in 2-channel mode, so these two are the real choices.
DEPTHS = (4000, 40000)


def _snap125(x, lo, hi, up=True):
    """Snap x to a 1-2-5 gear, clamped. up=True: smallest gear >= x (never overflow the range,
    for V/div). up=False: nearest gear (for timebase, so cycle count lands on target)."""
    import math
    if x <= 0:
        return lo
    dec = 10 ** math.floor(math.log10(x))
    gears = [m * dec for m in (1, 2, 5, 10)]
    if up:
        pick = next((g for g in gears if g >= x - 1e-15), gears[-1])
    else:
        pick = min(gears, key=lambda g: abs(g - x))
    return min(max(pick, lo), hi)


def clip_state(v, scale, offset):
    """Where a channel's samples sit against the ADC rail, in raw codes.
    Returns (peak_code, fraction_of_samples_at_the_rail). Undoes the volts conversion in
    capture(): samp = (volts + offset)/scale*CODES_PER_DIV."""
    import numpy as np
    codes = np.abs((np.asarray(v, float) + offset) / scale * CODES_PER_DIV)
    return float(codes.max()), float(np.mean(codes >= ADC_RAIL))


def clip_warn(scope, chans, targets=(1, 2)):
    """Print the clipping verdict per channel; return the set that is genuinely saturated.

    Two DIFFERENT states get confused by eye, which is why this prints both:
      * past the screen edge (>4 div) but under the rail -> looks clipped, reads CORRECTLY.
        This is the one that causes needless re-reads.
      * at the +/-127 rail -> flat-topped samples, Vrms and power read LOW. Real, silent error.
    """
    bad = set()
    for ch in targets:
        if ch not in chans:
            continue
        scale = float(scope.query(f':CHANnel{ch}:SCALe?'))
        offset = float(scope.query(f':CHANnel{ch}:OFFSet?'))
        top, railed = clip_state(chans[ch], scale, offset)
        if railed > 0.005:
            bad.add(ch)
            print(f"  !! CH{ch} SATURATED — {railed:.1%} of samples at the +/-{ADC_RAIL}-code ADC rail. "
                  f"Vrms and power READ LOW. Raise CH{ch} V/div (now {scale:g} V/div).")
        elif top > 4 * CODES_PER_DIV:
            print(f"  (CH{ch} runs {top / (4 * CODES_PER_DIV):.2f}x past the SCREEN edge but is not "
                  f"saturated — peak {top:.0f} of {ADC_RAIL} codes. This reading is VALID.)")
        elif top < CODES_PER_DIV:
            # The MIRROR of saturation, and the reason this branch exists: too sensitive rails
            # and is caught above; too COARSE is silent. Vrms is sqrt(mean(V^2)), so the
            # scope's own noise floor (~2 codes rms) adds IN QUADRATURE, and with little
            # signal to swamp it every rms-derived number reads HIGH. It bites hardest at low
            # settings, which is exactly where the crest hint is least likely to be right.
            infl = (1 + (2.0 / max(top / 1.41, 1e-9)) ** 2) ** 0.5 - 1
            print(f"  !! CH{ch} UNDER-RANGED — peak only {top:.0f} of {ADC_RAIL} codes "
                  f"({top / CODES_PER_DIV:.1f} of 8 div at {scale:g} V/div). Vrms reads ~"
                  f"{infl:.0%} HIGH and Vrms^2/R ~{(1 + infl) ** 2 - 1:.0%} high — the noise "
                  f"floor adds in quadrature and there is little signal to swamp it.")
            print(f"     The next burst of this mode is ranged from the crest it just measured, "
                  f"so ReRead this point and it will be right.")
    return bad


CREST_MAX = 10.0       # fulg runs ~4-6; 10 leaves room and still rejects a 4000 V reply by 400x


def fire_test(item, thr, min_hz=100.0):
    """(fired, released) predicates for one detector reading. None always means 'do not know'
    — never 'idle' — so a dropped query cannot be mistaken for the pedal coming up.

    FREQuency: an idle channel measures no frequency at all, so the test is existence, not
    level. min_hz is only there to reject a stale VPP reply that leaked into the queue —
    those are volts (0.002 .. a few) and a keyed reading is kilohertz, so the two never
    overlap. A real aliased carrier can land below min_hz occasionally; the detector polls
    about once a second through a multi-second burst, so it catches the next one."""
    if str(item).upper().startswith('FREQ'):
        return (lambda v: v is not None and v > min_hz,
                lambda v: v == 0.0)
    return (lambda v: v is not None and v > thr,
            lambda v: v is not None and v <= thr * 0.5)


def vpp_bound(max_watts, load, turns):
    """Largest Vpp the current channel can physically show — from the RIG, not from the scope.

    Ipeak = crest x sqrt(P/R), and the Pearson turns that into COIL_V_PER_A x turns volts per
    amp, so Vpp = 2 x crest x sqrt(P/R) x COIL_V_PER_A x turns. Every term is known from the
    command line. That is the whole point: the fire-detector needs a sanity bound on a
    :MEASure reply, and asking the scope for one is what desyncs the reply buffer."""
    import math
    return 2 * CREST_MAX * math.sqrt(max_watts / load) * COIL_V_PER_A * turns


KEYED_MIN_DIV = 0.25   # CH1 Vpp below this many divisions = no burst. Calibration knob. Measured on the
                       # DSO2C50 at 50 V/div, pedal up: 1 code pp in a 4K frame, 2 codes in a 40K frame.
                       # This is ~6 codes. A real CMC-V burst far below its expected power read 15 codes,
                       # and it must reach the report as a FAIL, not get thrown away as "no burst".


def looks_keyed(vpp, scale):
    """Did this frame contain a burst? vpp and scale both as the scope sees them, so the answer
    is about the range in use and holds at any setting, into any load, for any waveform."""
    return vpp >= KEYED_MIN_DIV * scale


DIRECT_TB = 2e-6       # s/div for a direct capture: 28 us window, ~8 cycles at 300 kHz, ~112 at 4 MHz
DIRECT_TB_MAX = 2e-5   # slower than this cannot resolve a carrier (autoscale caps at the same value)


def fast_timebase(scope):
    """Put a direct capture on a timebase that resolves the carrier. Nothing else guarantees it:
    envelope captures leave a ms/div window behind, and the scope keeps it across a Stop/restart.
    At that rate 1 MHz is undersampled: every 1-2-5 rate divides it exactly, so the samples can
    sit near one carrier phase, read far too low, and hand back an alias for a frequency.
    A timebase already fast enough (autoscale's pick, or the tech's) is left alone."""
    import time
    was = float(scope.query(':TIMebase:SCALe?'))
    if was <= DIRECT_TB_MAX:
        return False
    scope.write(f':TIMebase:SCALe {DIRECT_TB:g}')
    time.sleep(0.3)
    print(f"  (timebase was {was:g} s/div, too slow to resolve a carrier -- now {DIRECT_TB:g} s/div)")
    return True


LIVE_TB = 2e-4      # live view: 200 us/div = 1.25 MS/s, 3.2 ms record. Slower 1-2-5 rates divide exactly into
                    # a 1 MHz carrier: on a CMC-V, 1 ms/div read 0.07 W where 2 us/div and this rate read 0.26 W.
LIVE_TREND = 0.03   # a change under 3% is noise, not the knob


LIVE_RAIL_FRAC = 0.001   # >4 of 4000 samples at the ADC rail = clipped. Calibration knob.


def live_edges(x, scale, offset):
    """(bottom, top) of the trace in screen divisions from centre. +/-4 is the screen edge."""
    import numpy as np
    return (float(np.min(x)) + offset) / scale, (float(np.max(x)) + offset) / scale


def live_center(x, scale, offset):
    """New :OFFSet (volts) that puts the trace's midpoint at screen centre, or None if it is
    already within half a division. Scope convention: shown = volts + offset."""
    import numpy as np
    mid = (float(np.max(x)) + float(np.min(x))) / 2
    return None if abs(mid + offset) / scale < 0.5 else -mid


def live_next_scale(peak, scale, railed=False, lo=1e-3, off=False):
    """V/div for the next frame: peak near 3 of 8 divisions. Railed = true peak unknown, step up.
    lo = the finest V/div allowed. Without it, ranging on noise zooms in until the noise itself
    spans enough codes to look like a signal, and the view locks onto it.
    off = the trace left the screen: one 1-2-5 notch coarser. Only coming back under 1 div
    (25 codes) steps it finer again, so the gap between the two stops it bouncing."""
    codes = peak / scale * CODES_PER_DIV
    if railed or codes >= ADC_RAIL:
        return _snap125(scale * 2.5, lo, 1e4)
    if off:
        return _snap125(scale * 1.5, lo, 1e4)
    if 25 <= codes <= 100:
        return max(scale, lo)
    return _snap125(peak / 3.0, lo, 1e4)


def live_trend(w, last):
    if last is None:
        return ''
    if abs(w - last) <= LIVE_TREND * max(abs(last), 1e-3):
        return 'same'
    return 'UP' if w > last else 'DOWN'


def live_band(w, band):
    if not band:
        return ''
    return 'LOW' if w < band[0] else 'HIGH' if w > band[1] else 'OK'


# Finest V/div the live view will ever use, and where it starts. Idle noise at these reads well
# under LIVE_MIN_CODES, so "no output" stays no output. CH1 = HV probe volts (after the scope's
# probe ratio), CH2 = Pearson volts (0.01 V/div = 33 mA/div at 3 turns). Calibration knobs.
LIVE_FLOOR = {1: 5.0, 2: 0.01}


def live_setup(scope):
    """Start at the floor (a weak output must still show); live_read ranges up from there."""
    import time
    st = {'vs': LIVE_FLOOR[1], 'is': LIVE_FLOOR[2], 'last': None, 'ask': {}, 'trig': None}
    scope.write(':TRIGger:SWEep AUTO')     # AUTO, not NORMal: an idle frame must still acquire
    scope.write(':TRIGger:MODe EDGE')
    scope.write(':ACQuire:POINts 4000')
    scope.write(f':TIMebase:SCALe {LIVE_TB:g}')
    for ch, key in ((1, 'vs'), (2, 'is')):
        scope.write(f':CHANnel{ch}:OFFSet 0')
        scope.write(f':CHANnel{ch}:SCALe {st[key]:g}')
        st['ask'][ch] = (st[key], 0.0)
    time.sleep(0.6)
    return st


LIVE_MIN_CODES = 6    # rms in ADC codes that counts as signal. Idle noise is ~2 codes rms. Calibration knob.


def live_has(x, scale):
    """Signal on this channel? Judged from the frame already captured -- the scope's own
    FREQuency counter answers the same question but costs ~1 s per query on fw 1.0.8.
    RMS, not peak-to-peak: over 4000 samples noise peaks reach ~7x its rms, so 2 codes rms of
    pure noise spans ~14 codes p-p and would pass any p-p test set low enough to catch a burst."""
    import numpy as np
    return float(np.std(x)) / scale * CODES_PER_DIV >= LIVE_MIN_CODES


def live_clamped(ask, got, scale):
    """Scope refused what we asked: V/div off by >1%, or OFFSet off by >0.2 div (range limit)."""
    out = []
    if abs(got[0] - ask[0]) > 0.01 * ask[0]:
        out.append(f"V/div clamped at {got[0]:g} (asked {ask[0]:g})")
    if abs(got[1] - ask[1]) > 0.2 * scale:
        out.append(f"offset clamped at {got[1]:g} V (asked {ask[1]:g})")
    return out


def live_read(scope, st, turns, band=None):
    """One frame -> dict for the live view. Re-ranges and re-triggers for the next frame.
    One capture, no other queries: the scale/offset come back from capture() itself."""
    import numpy as np, time
    got = {}
    ch, dt = capture(scope, acq='NORMal', cal_out=got)
    # The scope's own scale/offset, not what we asked for: it clamps both at its range limits,
    # and judging clipping against a V/div it never applied would be wrong.
    sc, offs = {c: got[c][0] for c in got}, {c: got[c][1] for c in got}
    st['vs'], st['is'] = sc[1], sc[2]
    # Clipping is judged on RAW codes (offset included), not on the mean-removed trace: a trace
    # pushed off-centre rails on ONE side while its mean-removed peak still looks fine.
    # LIVE_RAIL_FRAC, not clip_warn's 0.5%: a spiky coag waveform rails on a handful of samples
    rail = {c: clip_state(ch[c], sc[c], offs[c])[1] > LIVE_RAIL_FRAC for c in (1, 2)}
    edge = {c: live_edges(ch[c], sc[c], offs[c]) for c in (1, 2)}
    has = {c: live_has(ch[c], sc[c]) for c in (1, 2)}
    # Mean removed: the reading is about the RF, not where its ground sits. A probe ground below
    # the ESU's reference shifts every sample by the same DC, and that must not count as power.
    v, i = ch[1] - ch[1].mean(), ch[2] - ch[2].mean()
    r = {'t': time.strftime('%H:%M:%S'), 'on': has[1] or has[2],
         'vpp': float(np.ptp(v)), 'ipp': float(np.ptp(i)), 'vs': sc[1], 'is': sc[2],
         'bounds': [f"CH{c} {m}" for c in (1, 2) for m in live_clamped(st['ask'][c], got[c], sc[c])]}
    if r['on']:
        amps = i / COIL_V_PER_A / turns
        vrms, irms = float(np.sqrt(np.mean(v ** 2))), float(np.sqrt(np.mean(amps ** 2)))
        w = float(np.mean(v * amps))
        railed = rail[1] or rail[2]
        # Ohms only when BOTH channels carry signal: V over a CH2 that is just noise (~2 mA) is
        # hundreds of kilohms of nothing. Open output, or the lead isn't through the Pearson.
        r.update(w=w, vrms=vrms, irms=irms, ohm=vrms / irms if has[1] and has[2] else float('nan'), railed=railed,
                 trend=live_trend(w, st['last']), grade=live_band(w, band))
        st['last'] = None if railed else w
        r['bounds'] += [f"CH{c} {side} {'CLIPPED' if rail[c] else 'off screen (still valid)'}"
                        for c in (1, 2) for side, d in zip(('BOTTOM', 'TOP'), edge[c]) if abs(d) > VDIV / 2]
        r['bounds'] += [m for c, m in ((1, 'CH1 no voltage'), (2, 'CH2 no current: open load, or lead not through the Pearson?'))
                        if not has[c]]
        # Trigger on whichever channel carries a signal (CH1 first), at that trace's own midpoint:
        # a level of 0 V misses a waveform whose ground reference has pulled it all below zero.
        # Rewritten only when the source changes or the level drifts half a division.
        t = 1 if has[1] else 2
        mid = (float(np.max(ch[t])) + float(np.min(ch[t]))) / 2
        if not st['trig'] or st['trig'][0] != t or abs(st['trig'][1] - mid) > 0.5 * sc[t]:
            scope.write(f':TRIGger:EDGe:SOURce CHANnel{t}')
            scope.write(f':TRIGger:EDGe:LEVel {mid:g}')
            st['trig'] = (t, mid)
    # Range and centre only on a real signal: doing it on idle noise is the zoom-in feedback loop.
    # Centre each trace on its own midpoint, not on 0 V: a DC shift (e.g. a probe ground sitting
    # below the ESU's reference) or an asymmetric coag waveform otherwise runs off ONE side.
    for c in (1, 2):
        if not (has[c] or rail[c]):
            continue
        want = live_center(ch[c], sc[c], offs[c])
        ns = live_next_scale(float(np.ptp(ch[c])) / 2, sc[c], rail[c], LIVE_FLOOR[c],
                             any(abs(d) > VDIV / 2 for d in edge[c]))
        if want is not None:
            scope.write(f':CHANnel{c}:OFFSet {want:g}')
        if ns != sc[c]:
            scope.write(f':CHANnel{c}:SCALe {ns:g}')
        st['ask'][c] = (ns, offs[c] if want is None else want)
    return r


def live_read_6022(sc, st, turns, band=None):
    """live_read() for the Hantek 6022BE (an esu_meter.Scope): same dict, so the Live tab and
    live_line() cannot tell the scopes apart. Ranges step on every frame, like the DSO path."""
    import numpy as np, time
    import esu_meter as em
    g, hv = st['g'], st.get('probe', HV_PROBE_6022)
    g1, g2 = g[1], g[2]
    r1, r2, fs = sc.grab(2, g1, g2)
    s1 = em.chan_stats(r1, sc.volts(r1, g1, 1) * hv, fs)
    s2 = em.chan_stats(r2, sc.volts(r2, g2, 2) / COIL_V_PER_A / turns, fs)
    g[1], g[2] = em.next_gain(g1, s1), em.next_gain(g2, s2)
    # 'vs'/'is' = the range as an 8-division V/div, so the idle line reads like the DSO's
    r = {'t': time.strftime('%H:%M:%S'), 'on': s1['keyed'] or s2['keyed'],
         'vpp': s1['pp'], 'ipp': s2['pp'] * COIL_V_PER_A * turns,
         'vs': 1.25 / g1 * hv, 'is': 1.25 / g2, 'bounds': []}
    if r['on']:
        v, a = s1['v'], s2['v']
        w, railed = float(np.mean(v * a)), s1['clipped'] or s2['clipped']
        r.update(w=w, vrms=s1['rms'], irms=s2['rms'], railed=railed,
                 ohm=s1['rms'] / s2['rms'] if s1['keyed'] and s2['keyed'] and s2['rms'] else float('nan'),
                 trend=live_trend(w, st['last']), grade=live_band(w, band))
        st['last'] = None if railed else w
        r['bounds'] += [f"CH{c} CLIPPED" for c, s in ((1, s1), (2, s2)) if s['clipped']]
        r['bounds'] += [m for s, m in ((s1, 'CH1 no voltage'),
                                       (s2, 'CH2 no current: open load, or lead not through the Pearson?'))
                        if not s['keyed']]
    return r


def live_line(r):
    """The one-line text form, shared by the CLI and the wizard's readout."""
    if not r['on']:
        return (f"{r['t']}  no output   (CH1 {r['vpp']:.3g} Vpp at {r['vs']:g} V/div, "
                f"CH2 {r['ipp']:.3g} Vpp at {r['is']:g} V/div)" + live_bounds(r))
    return (f"{r['t']}  OUTPUT  {r['w']:8.2f} W  {r['vrms']:7.1f} Vrms  {r['irms']:6.3f} A  "
            f"{'--' if r['ohm'] != r['ohm'] else f"{r['ohm']:.0f}":>6} ohm  {r['trend']:5}{r['grade']:5}{'RAILED, re-ranging' if r['railed'] else ''}"
            + live_bounds(r))


def live_bounds(r):
    return ('  !! ' + ', '.join(r['bounds'])) if r.get('bounds') else ''


def plot_points(ws, width, height, band=None, pad=40):
    """Watts history -> (y_max, [x0, y0, x1, y1, ...]) canvas coords, newest at the right edge.
    None = no output, drawn at 0 W. y_max leaves 15% headroom over the data and the band."""
    vals = [w or 0.0 for w in ws]
    top = max(vals + [band[1] if band else 0.0, 1.0]) * 1.15
    n = max(len(vals) - 1, 1)
    xy = []
    for k, w in enumerate(vals):
        xy += [pad + (width - pad - 8) * k / n, height - pad - (height - 2 * pad) * w / top]
    return top, xy


def screen_pp(scale):
    """Peak-to-peak the 8-division screen spans at this V/div. The fire-detector's natural
    unit: "has the trace left the baseline" is a question about the range in use, not about
    volts, so a threshold stated as a fraction of this stays right when the range changes."""
    return VDIV * scale


def vpp_ceiling(scale):
    """Largest peak-to-peak a channel can physically report at this V/div: the ADC rails at
    +/-127 codes and there are 25 codes/div. Any :MEASure VPP above it is a bad reply, not a
    big signal — fw 1.0.8's measurement path is documented in refs/ as returning a FREQUENCY
    for VRMS (16670 / 25000 / 5556 against real volts) and as desyncing its reply buffer when
    other queries are interleaved with it."""
    return 2 * ADC_RAIL / CODES_PER_DIV * scale        # = 1.27 screens


def predict_vdiv(watts, load, turns, vmult, crest=3.5):
    """(CH1, CH2) V/div computed from the wattage we EXPECT — no scope query, no iteration.

    This is the whole answer to "why is ranging slow". Measure-step-remeasure costs 2-5 s with
    the pedal DOWN, and it is solving for a number we already know: the wizard is testing a
    named mode at a named setting whose expected output is sitting in the profile. Set the
    ranges while the pedal is still UP and the keyed window is just the capture.

    Peak lands at 3 of 8 divisions, same target autoscale aims for, which leaves 2.7x to the
    screen edge and 3.4x to the ADC rail. Being wrong is cheap and self-correcting: clip_warn
    catches a railed frame and re-ranges the old way for that one burst.

    `crest` is peak/rms — cut (CW) is 1.41, coag and fulg run 4-6. The first burst of a mode
    uses --crest-hint; every burst after uses the crest that mode actually measured."""
    import math
    if not watts or watts <= 0 or load <= 0:
        return None
    vpk = crest * math.sqrt(watts * load) / max(vmult, 1e-9)      # scope sees V_true / vmult
    ipk = crest * math.sqrt(watts / load) * COIL_V_PER_A * turns  # Pearson volts, N turns
    return _snap125(vpk / 3.0, 1e-3, 1e4), _snap125(ipk / 3.0, 1e-3, 1e4)


def expected_w(bands, mode, setting):
    """Midpoint of the OEM band for this mode+setting, or 0.0 if the table has no such row."""
    try:
        want = float(setting)
    except (TypeError, ValueError):
        return 0.0
    for s_, lo, hi in bands.get(str(mode).strip().lower(), []):
        if s_ == want:
            return (lo + hi) / 2
    return 0.0


def range_by_vpp(scope, targets=(1, 2), tries=2):
    """Set V/div from the scope's own :MEASure:VPP instead of transferring a whole frame.

    autoscale() pulls a full 4K waveform per pass (~2.3 s each) purely to compute a peak.
    VPP is one query (~1 s) and is the ONE :MEASure item proven alive on fw 1.0.8 — it is
    what the fire-detector already runs on. Read on the LONG envelope window it is also more
    correct than autoscale's fast pass, which ranges off whatever point of the envelope a
    14 us slice happened to land on.

    Every second of this is a second the ESU is keyed into the load, so it matters more than
    the wall clock: a hot heatsink changes the number being measured."""
    import time
    for _ in range(tries):
        moved = False
        # ALL the :MEASure calls, then a device clear, THEN the ordinary queries. Never
        # alternating: that is what desyncs this firmware's reply buffer, and the stale answer
        # comes back as whatever was asked before it. A run reported CH2 at 4000 V/div — the
        # answer to an earlier :ACQuire:POINts? — beside a 0.002 V Vpp on the same channel.
        vpps = {c: scope_meas(scope, 'VPP', c) for c in targets}
        drain(scope)
        scales = {c: float(scope.query(f':CHANnel{c}:SCALe?')) for c in targets}
        for ch in targets:
            vpp, scale = vpps[ch], scales[ch]
            full = vpp_ceiling(scale)                     # peak-to-peak the ADC can actually hold
            if not vpp or vpp != vpp or vpp > full * 1.05:   # None/NaN/impossible -> leave it alone
                continue
            # Railed: VPP *is* the rail, so the true amplitude is unknown — step up and re-look,
            # same reasoning as autoscale. Otherwise put the p-p across ~6 of 8 divisions.
            want = (_snap125(scale * 2.5, 1e-3, 1e5) if vpp >= full * 0.98
                    else _snap125(vpp / 6.0, 1e-3, 1e5))
            if want != scale:
                scope.write(f':CHANnel{ch}:OFFSet 0')
                scope.write(f':CHANnel{ch}:SCALe {want:g}')
                moved = True
        if not moved:
            return
        time.sleep(0.3)


def autoscale(scope, targets=(1, 2), cycles=6, set_timebase=True, passes=4):
    """Fill the ADC so a small signal stops reading as noise.
    The #1 cause of a 'noisy' trace here is a signal spanning only a few ADC codes.
    Per channel: measure peak, set V/div so peak sits at ~3 of 8 divisions (6-div span,
    headroom left). Then set the timebase from CH1's frequency to show ~`cycles` cycles.

    ITERATES, because one pass cannot recover from a railed start: when the trace is already
    clipped the measured peak IS the rail, so the true amplitude is unknown and all we can do
    is step the range up and look again.

    set_timebase=False now leaves the timebase completely alone. It used to force 1 us/div
    regardless -- which is what broke envelope mode: V/div got chosen from a 14 us slice of an
    ~8 ms envelope, the slice landed on the envelope flank, the peak read far too low, and the
    real burst peaks then railed on the long window."""
    import numpy as np, time
    if set_timebase:
        # ponytail: ESU carriers are 0.3-4 MHz. Start fast so dom_freq can't lock onto an alias --
        # at a slow timebase the scope drops to ~125 kSa/s, dom_freq returns the beat (e.g. 309 Hz),
        # and we'd set an even slower timebase from it. That loop latches and never recovers.
        scope.write(':TIMebase:SCALe 1e-6')          # 14 us window: ~56 cyc @4 MHz, ~4 cyc @300 kHz
        time.sleep(0.2)
    chans, dt = capture(scope)                       # quick read under HRES + BWLimit
    for _ in range(passes):
        moved = False
        for ch in targets:
            if ch not in chans:
                continue
            scale = float(scope.query(f':CHANnel{ch}:SCALe?'))
            offset = float(scope.query(f':CHANnel{ch}:OFFSet?'))
            _, railed = clip_state(chans[ch], scale, offset)
            if railed > 0.005:
                per_div = _snap125(scale * 2.5, 1e-3, 1e5)   # railed: true peak unknown, step up and re-look
            else:
                pk = float(np.max(np.abs(chans[ch]))) or 1e-3
                per_div = _snap125(pk / 3.0, 1e-3, 1e5)      # peak at ~3 div; snap up so it can't clip
            if per_div != scale:
                scope.write(f':CHANnel{ch}:OFFSet 0')
                scope.write(f':CHANnel{ch}:SCALe {per_div:g}')
                moved = True
        if not moved:
            break
        time.sleep(0.3)
        chans, dt = capture(scope)                   # re-look under the new range
    if set_timebase and 1 in chans:
        f = dom_freq(chans[1], dt)
        if f and np.isfinite(f):
            if not 1e5 <= f <= 1e7:                  # outside any ESU band -> we're seeing an alias
                print(f"  WARNING: measured {f:,.0f} Hz -- not an ESU carrier (0.3-4 MHz). "
                      "Aliased or no RF present; power numbers will be wrong.")
            # nearest gear so the on-screen cycle count actually lands near `cycles`
            # hi=2e-5 caps at 20 us/div -- keeps the sample rate above the carrier no matter what f says
            scope.write(f':TIMebase:SCALe {_snap125((cycles / f) / HDIV, 2e-9, 2e-5, up=False):g}')
    time.sleep(0.3)                                  # let the new gears settle before the real capture


def looks_numeric(text):
    """True if this reply is a bare number — i.e. a stray measurement, not an identity string.
    Beware `any(c.isalpha())`: 1.316e+03 contains a letter and sailed through that test."""
    try:
        float(text)
        return True
    except (TypeError, ValueError):
        return False


def connect(resource=None):
    import pyvisa
    try:
        rm = pyvisa.ResourceManager()          # NI-VISA if present
    except Exception:
        rm = pyvisa.ResourceManager('@py')     # else pure-python + libusb
    if resource is None:
        try:
            res = list(rm.list_resources('USB?*::INSTR'))   # filtered -> skips slow TCPIP/serial probing
        except Exception:
            res = []
        if not res:
            res = [r for r in rm.list_resources() if 'USB' in r and 'INSTR' in r]
        if not res:
            raise RuntimeError("No USBTMC instrument found. Saw: " + str(rm.list_resources()) +
                     "\n  1) Scope: Utility -> I/O -> USB Device = Computer/USBTMC.\n"
                     "  2) Bind the scope's USBTMC interface to WinUSB with Zadig (once).")
        resource = res[0]
    scope = rm.open_resource(resource)
    scope.timeout = 15000
    drain(scope, deep=True)                    # a previous run's orphaned replies outlive it
    idn = ''
    for attempt in range(4):                   # the queue can hold more than one orphan
        idn = scope.query('*IDN?').strip()
        if not looks_numeric(idn):
            break
        # "1.316e+03" is a stray FREQuency reply, not an identity. An earlier version tested
        # for letters and passed it straight through, because 'e' is a letter.
        print(f"  (stale reply in the scope's queue: *IDN? answered {idn!r} — clearing)")
        drain(scope)
    print("Connected:", idn)
    return scope


def capture(scope, acq='HRESolution', count=64, bwlimit=True, fresh=True, cal_out=None):
    """Return {phys_ch: np.array(volts)}, and seconds/sample.
    acq: NORMal | AVERage | PEAK | HRESolution (HRES = oversample-average, best for noise on a single frame).
    bwlimit: enable the channel 20MHz limit (cuts noise; Pearson caps at 20MHz anyway).
    fresh: RUN briefly so a new frame acquires under these settings before reading."""
    import numpy as np, time
    for ch in (1, 2):
        scope.write(f':CHANnel{ch}:BWLimit {1 if bwlimit else 0}')
    if acq:
        scope.write(f':ACQuire:TYPE {acq}')
        if acq.upper().startswith('AVER'):
            scope.write(f':ACQuire:COUNt {int(count)}')
    if fresh:
        # let a fresh frame build under the new settings. AVERage needs many triggers -> wait longer.
        scope.write(':RUN')
        time.sleep(1.5 if acq and acq.upper().startswith('AVER') else 0.4)
    scope.write(':STOP')                        # freeze for a coherent read
    # Every text value we need is read BEFORE the binary transfer. A `.query()` issued AFTER
    # a waveform block read decodes whatever bytes are left in the output queue and dies with
    # "'ascii' codec can't decode byte 0x80 in position 94" — 0x80 is a waveform sample, not
    # text. Text first, then drain, then binary: the two never share the queue.
    cal = {}
    for c in (1, 2):
        try:
            cal[c] = (float(scope.query(f':CHANnel{c}:SCALe?')),
                      float(scope.query(f':CHANnel{c}:OFFSet?')))
        except Exception:
            pass
    if cal_out is not None:
        cal_out.update(cal)                     # live view reuses these instead of re-querying
    drain(scope)                                # nothing text-shaped pending before we go binary
    buf = bytearray()
    total, meta, guard, retries, restarts = None, None, 0, 0, 0
    while guard < 10000:
        scope.write('PRIVate:WAVeform:DATA:ALL?')
        raw = bytes(scope.read_raw())
        if len(raw) < 29 or raw[:2] != b'#9':   # 29-byte header (#9 + 9+9+9 digits). Short/empty = scope not ready.
            if len(buf) == 0 and retries < 20:  # only retry before real data has landed (re-query restarts at off=0)
                retries += 1; time.sleep(0.15); continue
            raise RuntimeError(f"bad/empty waveform packet (len {len(raw)}, {raw[:16]!r}) after {retries} retries — "
                               "check a signal is present and the scope is triggering/acquiring")
        total = int(raw[11:20]); off = int(raw[20:29])   # off = bytes already uploaded = this chunk's start
        if off == 0:
            meta = raw[29:128]                  # channel-enable etc. live in the first packet's header
        elif meta is None:
            # Joined a transfer already in flight: the channel-enable header rides ONLY on the
            # off==0 packet, so this frame cannot be decoded. Happens when a previous capture
            # was abandoned part-way and the scope is still delivering it. Restart the frame
            # instead of unpacking None, which surfaced as "a bytes-like object is required".
            if restarts < 3:
                restarts += 1
                print(f"  (joined a waveform transfer at offset {off} — restarting the frame)")
                drain(scope, deep=True)
                buf, total = bytearray(), None
                time.sleep(0.2)
                continue
            raise RuntimeError(
                "never saw the start of a waveform frame in 3 tries — the scope is still "
                "delivering an abandoned transfer. Unplug/replug the USB cable, or power-cycle "
                "the scope, and run again.")
        payload = raw[128:][:total - off]       # fw 1.0.8: 128-byte header on EVERY packet; clamp to bytes still needed
        if len(buf) < off:
            buf.extend(bytes(off - len(buf)))
        buf[off:off + len(payload)] = payload
        guard += 1
        if off + len(payload) >= total:
            break
    if meta is None or total is None:
        raise RuntimeError("waveform transfer ended without a header packet — nothing to decode")
    raw_all = bytes(buf[:total])
    drain(scope)                                # binary residue gone BEFORE any text query
    # dt stays here, after the transfer, because that is where it was proven to read correctly
    # — hoisting it above the block read would change what the scope reports it against.
    try:
        dt = float(scope.query(':WAVeform:XINCrement?'))
    except Exception:
        dt = 1.0 / float(scope.query(':ACQuire:SRATe?'))

    # meta: channel-enable flags tell us how many channels are interleaved
    m = struct.unpack('cc 16x 7s7s7s7s cccc 9s 6s 9x 9s 6s 10x', meta)
    enables = m[6:10]                            # c1e..c4e
    enabled = [p for p, e in zip((1, 2, 3, 4), enables) if e not in (b'\x00', b'0')]
    n = len(enabled) or 1
    if len(raw_all) % n:
        raise RuntimeError(f"{len(raw_all)} samples not divisible by {n} enabled channels "
                           f"(enables={enables}) — check CH enable detection")
    data = np.frombuffer(raw_all, dtype=np.int8).astype(float)
    out = {}
    for ordinal, phys in enumerate(enabled):
        # gather this channel's 2000-sample blocks
        idx = np.concatenate([np.arange(i, min(i + BLOCK, len(data)))
                              for i in range(ordinal * BLOCK, len(data), BLOCK * n)]).astype(int)
        samp = data[idx]
        if phys not in cal:
            raise RuntimeError(f"CH{phys} is enabled on the scope but its scale/offset could not "
                               f"be read — samples would be scaled by a guess")
        scale, offset = cal[phys]
        out[phys] = samp / CODES_PER_DIV * scale - offset
    return out, dt


def dom_freq(x, dt):
    """Dominant frequency, CALCULATED from the trace — this firmware's :MEASure SCPI is dead,
    so the scope's own counter can't be read over USB. Method: measure the period from
    linearly-interpolated zero-crossings across the whole record (precise for a clean carrier),
    validated against a Hann-FFT peak so harmonic/noise miscounts fall back to the FFT estimate."""
    import numpy as np
    x = np.asarray(x, float)
    x = x - np.mean(x)
    N = len(x); span = N * dt
    sp = np.abs(np.fft.rfft(x * np.hanning(N))); sp[0] = 0
    k = int(np.argmax(sp))
    if k <= 0:
        return float('nan')
    if k < len(sp) - 1:                              # parabolic-interpolated FFT peak: robust ballpark
        y1, y2, y3 = sp[k - 1], sp[k], sp[k + 1]; d = y1 - 2 * y2 + y3
        f_fft = (k + (0.5 * (y1 - y3) / d if d else 0.0)) / span
    else:
        f_fft = k / span
    neg = x < 0                                      # refine via upward zero crossings (x[i]<0, x[i+1]>=0)
    ups = np.where(neg[:-1] & ~neg[1:])[0]
    if len(ups) >= 2:
        tc = ups + x[ups] / (x[ups] - x[ups + 1])    # sub-sample crossing index (linear interp)
        f_zc = (len(tc) - 1) / ((tc[-1] - tc[0]) * dt)
        if abs(f_zc - f_fft) < 1.5 / span:           # within ~1 FFT bin -> trust the precise one
            return f_zc
    return f_fft


def drain(scope, deep=False):
    """Throw away anything still sitting in the scope's output queue (USBTMC Device Clear).

    deep=True also reads off and discards whatever arrives next. Device Clear does NOT always
    abort a block transfer the scope has already begun, so a process that died mid-waveform
    leaves the rest of that frame queued for whoever connects next — which is how a fresh run
    joins a transfer at offset 128000 and finds no header. Costs one short timeout, so it is
    used at connect and on a mid-stream restart, not on the per-poll path.

    THE root cause of every desync in this tool. A :MEASure query that times out is not
    cancelled -- the scope still produces that reply, it just arrives after we stopped
    listening, and the NEXT query reads it instead of its own answer. One timeout poisons
    every reading after it, and the queue SURVIVES THE PROCESS: a fresh run's `*IDN?` came
    back as `2.000e-03` (the previous run's orphaned CH2 Vpp) and `1.190e+03` (an orphaned
    FREQuency). That is where the 4000 V/div and the 12 kV arm threshold came from."""
    try:
        scope.clear()
    except Exception:
        pass
    if not deep:
        return
    old = getattr(scope, 'timeout', None)
    try:
        scope.timeout = 150
        for _ in range(8):                      # bounded: a stuck scope must not hang the run
            if not scope.read_raw():
                break
    except Exception:
        pass                                    # a timeout here is the goal: the queue is empty
    finally:
        if old is not None:
            try: scope.timeout = old
            except Exception: pass


def measure_on(scope):
    """Turn the scope's measurement system on before the fire-detector polls it. With Measure
    off, :MEASure:...:FREQuency? answers 0 even while the ESU is keyed, so nothing ever fires
    (bench, 2026-11-05: the Run tab sat ARMED through real bursts until Measure was switched on
    at the scope). ONCE, before polling starts: the desync warning on scope_meas is about
    changing measure settings BETWEEN polls, and drain() drops anything the write left behind."""
    import time
    scope.write(':MEASure:ENABle ON')
    time.sleep(0.5)
    drain(scope)


def scope_meas(scope, item, ch=1):
    """Read a hardware measurement off the scope: :MEASure:CHANnel<n>:ITEM? <item> -> float, or None.
    fw 1.0.8 quirks (proven via scpi_scan.py): query the item DIRECTLY — do NOT :MEASure:ENABle,
    set :ITEM, or interleave :SYSTem:ERRor?; any of those desync the response buffer. VRMS is broken
    (returns the frequency) so only FREQuency/PERiod/VPP/VMAX/VAVG are usable. Occasional timeout -> None."""
    old = scope.timeout
    src = 'MATH' if str(ch).upper() == 'MATH' else f'CHANnel{ch}'   # MATH is a source like a channel
    try:
        scope.timeout = 3000                    # short: a flaky query fails fast instead of hanging 15 s
        return float(scope.query(f':MEASure:{src}:ITEM? {item}').strip())
    except Exception:
        # The reply to THIS query is still coming. Drop it now or the next query gets it.
        drain(scope)
        return None
    finally:
        scope.timeout = old


def burst_spread(V, chunks=8):
    """RMS scatter across sub-windows of one capture. ~0 for a CW mode (cut).
    Large when the capture straddles a modulation envelope (blend/coag/fulg) -- which means
    the window is too SHORT to average the envelope, so Vrms and power are whatever the
    trigger happened to land on. Not a signal fault; a windowing fault."""
    import numpy as np
    n = len(V) // chunks
    if n < 16:
        return 0.0
    r = np.array([np.sqrt(np.mean(V[i * n:(i + 1) * n] ** 2)) for i in range(chunks)])
    return float(r.std() / r.mean()) if r.mean() else 0.0


def metrics(V, I, R, dt, freq=None):
    """V, I already in real volts/amps. Returns the measurement + 3 power estimates.
    freq: if given (e.g. the scope's own counter), used verbatim; else computed from the trace."""
    import numpy as np
    V = np.asarray(V, float); I = np.asarray(I, float)
    # An ESU delivers no DC, and a Pearson coil CANNOT pass DC -- its core would have to hold
    # a steady flux. So any DC here is scope baseline error, and every number below is
    # quadratic or bilinear in it: Vrms^2 gains Vdc^2, and mean(v*i) gains Vdc*Idc OUTRIGHT.
    # That last one is a fixed watt offset, invisible at 100 W and a real error at 10 W --
    # and mean(v*i) is the number the wizard grades on.
    vdc, idc = float(np.mean(V)), float(np.mean(I))
    V = V - vdc; I = I - idc
    # A resistive load cannot hand power back. V and I more than 120 deg apart means one channel is
    # upside down -- the Pearson clamped the other way round, or probe tip/ground swapped (2026-11-24,
    # CMC-V coag 10: -1.2 W at 171.6 deg, V/I still exactly 50 ohm). Flip I, keep the flag so the log
    # says so: the magnitude is right, the hookup is not.
    inverted = float(np.mean(V * I)) < -0.5 * float(np.sqrt(np.mean(V ** 2) * np.mean(I ** 2)))
    if inverted:
        I = -I
    Vrms = float(np.sqrt(np.mean(V**2))); Irms = float(np.sqrt(np.mean(I**2)))
    Vpk = float(np.max(np.abs(V)))
    return {
        'Vrms': Vrms, 'Vpp': float(np.ptp(V)), 'Vpeak': Vpk,
        'Irms': Irms, 'Ipeak': float(np.max(np.abs(I))),
        'Freq_Hz': freq if freq is not None else dom_freq(V, dt),
        'CrestFactor': Vpk / Vrms if Vrms else float('nan'),
        'P_from_V (Vrms^2/R)': Vrms**2 / R,
        'P_from_I (Irms^2*R)': Irms**2 * R,
        'P_from_VxI (mean v*i)': float(np.mean(V * I)),
        # |phase| between V and I via power factor. Magnitude only -- read lead/lag off the scope.
        # Should be ~0 on a resistive load; a big angle means reactance (stray C) is in the I path.
        'Phase_deg': float(np.degrees(np.arccos(
            np.clip(np.mean(V * I) / (Vrms * Irms), -1, 1)))) if Vrms and Irms else float('nan'),
        'BurstSpread': burst_spread(V),
        # kept so a suspicious reading can be traced back to its baseline, not re-argued
        'Vdc': vdc, 'Idc': idc, 'P_dc_removed': vdc * idc,
        'I_inverted': inverted,
    }


SPREAD_MAX = 0.25       # RMS scatter across one capture above which it is not an average


def wants_burst(row, m):
    """A profile row that is not finished: never read, read and FAILED, or read through a
    window too short to have averaged anything. A green row is done."""
    if m is None:
        return True
    return (modulated_miss(row, m) or
            (bool(row['expected_W']) and not verdict(m['P_from_VxI (mean v*i)'],
                                                     row['expected_W'], row['tol_pct'])[0]))


def next_target(rows, meas, cursor=None, last=-1):
    """Row the next burst lands on.

    An explicit ReRead / Re-run pick (`cursor`) always wins -- that is how the tech says where
    to start. Otherwise walk DOWN from `last`, the row the previous burst landed on: the next
    row that still wants a burst, skipping the green ones. Starting a sweep halfway through a
    machine therefore STAYS halfway through it instead of snapping back to row 0 after every
    burst, which is what it used to do.

    Only when nothing below wants one does it wrap, and the wrap looks for UNREAD rows only.
    A point that is genuinely out of spec stays red and gets re-offered on the way down, but it
    can never become the permanent target and trap the run on itself. -> index or None."""
    if cursor is not None and cursor < len(rows):
        return cursor
    nxt = next((i for i in range(last + 1, len(rows)) if wants_burst(rows[i], meas.get(i))), None)
    if nxt is not None:
        return nxt
    return next((i for i in range(len(rows)) if i not in meas), None)


def modulated_miss(row, m):
    """True when a point taken `direct` turns out to have straddled an envelope. The number is
    then one slice of a burst, so whichever way its PASS/FAIL fell it means nothing -- the row
    wants another burst, in envelope mode."""
    return not row.get('envelope') and m.get('BurstSpread', 0) > SPREAD_MAX


def warn_modulated(m):
    """Print a warning if this capture can't be trusted as an average-power reading.
    Modulated ESU modes (blend/coag/fulg) need a window spanning whole envelope periods."""
    if m['BurstSpread'] > SPREAD_MAX:
        print(f"  WARNING: envelope varies {100 * m['BurstSpread']:.0f}% across this capture -- the "
              "window is shorter than the modulation period.\n"
              "           Vrms and power are whatever the trigger landed on, NOT average power. "
              "See README 'Modulated modes'.")
        return True
    return False


def warn_inverted(m):
    if m.get('I_inverted'):
        print("  !! current was UPSIDE DOWN against voltage (V-I ~180 deg): the Pearson is on backwards, or the\n"
              "     probe tip/ground are swapped. Sign corrected -- the watts are right, but fix the hookup.")


def warn_disagree(m, R):
    """The three power numbers agreeing IS the trust rule. When they split, say which way and
    what it means -- printing three numbers and hoping the tech remembers the README is how a
    rig fault gets written down as a machine fault.

    `Vrms^2/R` assumes every measured volt sits across R. `mean(v*i)` and `Irms^2*R` do not.
    So a V-I phase angle splits them by exactly cos(phi), and the split is DIAGNOSTIC: resolve
    the measured impedance into its real and reactive parts and the cause names itself."""
    import math
    pv, pi = m['P_from_V (Vrms^2/R)'], m['P_from_I (Irms^2*R)']
    pvi = m['P_from_VxI (mean v*i)']
    if not pvi or not m['Irms'] or max(abs(pv - pvi), abs(pi - pvi)) / abs(pvi) < 0.15:
        return False
    va = m['Vrms'] * m['Irms']
    pf = pvi / va if va else 0.0
    z = m['Vrms'] / m['Irms']
    r_re, x = z * pf, z * math.sqrt(max(0.0, 1.0 - pf * pf))
    print(f"  !! the three power numbers DISAGREE: Vrms^2/R={pv:.1f}  Irms^2*R={pi:.1f}  "
          f"v*i={pvi:.1f} W")
    print(f"     V and I are {m['Phase_deg']:.0f} deg apart, so this is not the pure resistance "
          f"the spec assumes:")
    print(f"     |Z| {z:.1f} ohm = {r_re:.1f} REAL + {x:.1f} reactive   (profile says {R:g} ohm)")
    if abs(r_re - R) / R < 0.1:
        print(f"     The REAL part matches the profile -- which is why Irms^2*R and v*i agree, "
              f"and why {pvi:.1f} W is the power. Vrms^2/R reads high only because Vrms also "
              f"counts the volts across the reactance.")
        print("     Look at the RIG, not the machine: HV probe compensation at this carrier, "
              "and lead/load inductance.")
    else:
        print(f"     The REAL part is {r_re:.1f} ohm, not {R:g}. Grade against the load you "
              f"actually have, or find why it moved (heating? wrong tap?).")
    return True


def plot(t, V, I, path, smooth=0):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np
    Id = I
    if smooth and smooth > 1:                    # DISPLAY-ONLY moving average — does not touch the RMS/power numbers
        k = np.ones(int(smooth)) / int(smooth)
        Id = np.convolve(I, k, mode='same')
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(8, 5), sharex=True)
    a1.plot(t * 1e6, V, lw=0.8); a1.set_ylabel('Voltage (V)'); a1.grid(alpha=.3)
    a2.plot(t * 1e6, Id, lw=0.8, color='tab:red'); a2.set_ylabel('Current (A)')
    a2.set_xlabel('time (µs)'); a2.grid(alpha=.3)
    fig.tight_layout(); fig.savefig(path, dpi=110); plt.close(fig)
    return path


def report(info, mets, img_path, out_path):
    b64 = base64.b64encode(open(img_path, 'rb').read()).decode()
    rows = "".join(f"<tr><td>{k}</td><td>{v:.4g}</td></tr>" for k, v in mets.items())
    hdr = "".join(f"<tr><td><b>{k}</b></td><td>{v}</td></tr>" for k, v in info.items())
    html = f"""<!doctype html><meta charset=utf-8>
<style>body{{font:14px sans-serif;margin:2em}}table{{border-collapse:collapse;margin:1em 0}}
td{{border:1px solid #ccc;padding:4px 10px}}h1{{font-size:20px}}img{{max-width:720px;border:1px solid #999}}</style>
<h1>ESU Output Test Report</h1>
<table>{hdr}</table>
<h2>Measurements</h2><table>{rows}</table>
<h2>Capture</h2><img src="data:image/png;base64,{b64}">
"""
    open(out_path, 'w', encoding='utf-8').write(html)   # utf-8: report contains non-ASCII (⚠, µ, ²)
    print("Report ->", out_path, "(open in browser, Ctrl+P -> Save as PDF)")


def generate(resource, sn, mode, setpoint, load, out, smooth=0, acq='HRESolution', count=64,
             turns=1, auto=True, cycles=6, vmult=1.0):
    """Capture, compute, write report. Returns (metrics dict, report path). Shared by CLI + GUI.
    turns: # of passes of the ESU wire through the Pearson coil (Pearson reads amp-TURNS,
           so N passes gives N x the signal off the noise floor; we divide amps back by N).
    auto:  autoscale the scope V/div + timebase to fill the ADC before capturing."""
    import numpy as np
    scope = connect(resource)
    try:
        if auto:
            autoscale(scope, cycles=cycles)
        chans, dt = capture(scope, acq=acq, count=count)
        if 1 not in chans or 2 not in chans:
            raise RuntimeError(f"Need CH1 (voltage) and CH2 (current) enabled; captured {sorted(chans)}")
        railed = clip_warn(scope, chans)
        if railed and auto:                     # one re-range + re-capture, then report honestly
            autoscale(scope, cycles=cycles)
            chans, dt = capture(scope, acq=acq, count=count)
            railed = clip_warn(scope, chans)
        V = chans[1] * PROBE_RATIO * vmult     # real volts across load (vmult = load-tap ratio, e.g. 3 if probing 1 of 3 equal series Rs)
        I = chans[2] / COIL_V_PER_A / turns     # real amps: undo the coil V/A and the N turns
        fs = scope_meas(scope, 'FREQuency')     # scope's own counter (matches the display); None if it times out
        fs = fs if fs and 1e3 < fs < 1e8 else None
        mets = metrics(V, I, load, dt, freq=fs)  # metrics from RAW current — smoothing is display-only
        img = plot(np.arange(len(V)) * dt, V, I, out.replace('.html', '.png'), smooth)
        # resolution guard: warn if a channel's signal barely spans the ADC (coarse V/div = garbage numbers)
        codes = {ch: np.ptp(chans[ch]) / (float(scope.query(f':CHANnel{ch}:SCALe?')) / CODES_PER_DIV)
                 for ch in (1, 2)}
        warn = "; ".join(f"CH{ch} spans only {c:.0f} ADC codes — reduce CH{ch} V/div"
                         for ch, c in codes.items() if c < 10)
        if warn:
            print("  !! LOW RESOLUTION: " + warn)
        mets['CH2 ADC codes (pp)'] = codes[2]
        if railed:
            warn = (warn + "; " if warn else "") + \
                   "SATURATED on " + ", ".join(f"CH{c}" for c in sorted(railed)) + " — power reads LOW"
        info = {
            'Unit S/N': sn, 'Mode': mode, 'Front-panel setpoint (W)': setpoint,
            'Load (ohm)': load, 'Pearson coil turns': turns, 'Voltage tap x': vmult,
            'Date': datetime.datetime.now().isoformat(timespec='seconds'),
            'Instrument': scope.query('*IDN?').strip(), 'Samples/ch': len(V), 'dt (s)': dt,
        }
        if warn:
            info['⚠ WARNING'] = "LOW ADC RESOLUTION — " + warn + " on the scope for a valid measurement"
        report(info, mets, img, out)
        return mets, out
    finally:
        scope.close()


def run(args):
    mets, _ = generate(args.resource, args.sn, args.mode, args.setpoint, args.load,
                       args.out, args.smooth, args.acq, args.count, args.turns,
                       not args.no_autoscale, args.cycles, args.vmult)
    print("  P (Vrms^2/R) = %.1f W | P (Irms^2*R) = %.1f W | P (mean v*i) = %.1f W  [phase %.0f deg]"
          % (mets['P_from_V (Vrms^2/R)'], mets['P_from_I (Irms^2*R)'],
             mets['P_from_VxI (mean v*i)'], mets['Phase_deg']))
    # mean(v*i) never uses R, so Vrms^2/P_real is an R-independent cross-check on the whole chain.
    # It scales as Vrms/Irms, so a gap is EITHER the typed load OR the V/I scaling (probe
    # attenuation, coil V/A, termination) -- it can't tell you which. ~10% is normal at 4 MHz.
    p_real = mets['P_from_VxI (mean v*i)']
    if p_real > 0:
        r_impl = mets['Vrms'] ** 2 / p_real
        err = abs(r_impl - args.load) / args.load
        flag = "  <-- >20%: check load AND probe/coil scaling" if err > 0.20 else ""
        print("  implied Z = %.0f ohm vs --load %g (%+.0f%%)%s" % (r_impl, args.load, 100 * (r_impl / args.load - 1), flag))
    warn_modulated(mets)
    if mets['P_from_VxI (mean v*i)'] < 0:
        # A passive load cannot source power. Only a polarity error can do this.
        print("  WARNING: real power is NEGATIVE -- a passive load cannot source power, so one "
              "probe is backwards. Flip the voltage probe or the current coil and re-run.")


def envelope_power(scope, args, repeats=3):
    """Average power for MODULATED modes (blend / coag / fulg) — and a valid cross-check on CW.

    Method: ONE LONG WINDOW, plain `mean(v*i)`.
    V and I are sampled simultaneously, so v(t)*i(t) is correct at every instant no matter how
    badly the 4 MHz carrier is aliased. Average over a window spanning many modulation periods
    and the carrier phase averages out along with the envelope. No peak detect, no /2, no phase
    correction — those were all artifacts of trying to reconstruct the envelope.

    Verified in simulation to 0.0-1.6% on cut(CW) / cutcoag / hemo / fulg at 50 and 125 kSa/s.

    The one failure mode is COHERENT sampling: if the sample rate divides the carrier exactly,
    every sample lands at the same phase and the answer can be anything. Guarded by repeating
    the capture and requiring agreement — that is the only honest check.

    NOTE: `:ACQuire:TYPE PEAK` is NOT honoured by fw 1.0.8 (verified 2026-07-27 — it returns
    ordinary decimated samples). An earlier version assumed peak detect worked and read exactly
    HALF on CW as a result. Acquisition type and timebase are both read back below."""
    import numpy as np, time

    # 1. FAST timebase: autoscale V/div (amplitude moves a lot across a sweep) and confirm a
    #    real carrier is present. Retry -- a fast window can land in a gap between bursts.
    carrier, mf, fresh_mf = float('nan'), None, False
    cached = getattr(args, '_carrier', None)
    if cached and not args.recarrier:
        # The carrier is a property of the MACHINE, not of the dial setting, so re-hunting it
        # at every sweep point costs ~7 s to re-learn a number that cannot have changed.
        carrier, mf = cached
        print(f"  carrier {carrier:,.0f} Hz (cached — --recarrier to re-measure)")
        # Cache the CARRIER, never the RANGE. V/div is a property of the DIAL SETTING and
        # moves ~20x across a 0 -> 10 walk, so reusing the last setting's range is exactly how
        # the top of a sweep ends up clipped. Skipping this is also what let the deliberate
        # post-burst headroom accumulate instead of being zoomed back in.
        # Range STRAIGHT ON THE LONG WINDOW with VPP: ~2 s of queries instead of ~6 s of
        # full-frame autoscale passes, and it sees the real envelope peaks rather than a
        # 14 us slice of them. The carrier hunt is the only thing the cache skips.
        if args.no_autoscale or getattr(args, '_ranged', False):
            print("  (ranges pre-set with the pedal up — no ranging in the keyed window)")
        else:
            scope.write(f':TIMebase:SCALe {_snap125(args.envwin / HDIV, 2e-9, 50):g}')
            time.sleep(0.3)
            range_by_vpp(scope)
    # A hunt that failed once on this machine will fail again for the same reason -- the
    # mode's duty cycle -- so it is remembered for the run. Paying 6 captures a burst, every
    # burst, to re-learn "no" is where the 30 s bursts came from. 3 tries, not 6: on a CW mode
    # the first one hits, and on a 10%-duty one the 4th/5th/6th only add 3% to the odds.
    give_up = getattr(args, '_nocarrier', False)
    tries = 0 if (cached or give_up) and not args.recarrier else 3
    for attempt in range(tries):
        scope.write(f':TIMebase:SCALe {_snap125(1e-6, 2e-9, 50, up=False):g}')
        time.sleep(0.2)
        if not args.no_autoscale and not getattr(args, '_ranged', False):
            autoscale(scope, cycles=args.cycles, set_timebase=False)   # V/div only
        chans, dt = capture(scope, acq='NORMal', count=args.count)
        if 1 not in chans or 2 not in chans:
            raise RuntimeError("need CH1 (voltage) + CH2 (current) enabled")
        mf = metrics(chans[1] * PROBE_RATIO * args.vmult,
                     chans[2] / COIL_V_PER_A / args.turns, args.load, dt)
        if 1e5 <= mf['Freq_Hz'] <= 1e7:
            carrier, fresh_mf = mf['Freq_Hz'], True
            break
        print(f"  (retry {attempt + 1}: fast window saw {mf['Freq_Hz']:,.0f} Hz -- between bursts)")
    else:
        if tries:
            # NOT fatal. `carrier` is a REPORTED value and the input to the coherent-sampling
            # check; mean(v*i) -- the number this whole function exists to produce -- does not
            # use it at all. A 14 us window misses a low-duty burst most of the time, so
            # raising here discards a long average that would have been perfectly good.
            # "Is the ESU keying?" is answered far better below, on the long window itself.
            args._nocarrier = True
            print(f"  (no carrier in {tries} fast windows — normal on a low-duty mode: a 14 us "
                  "peek lands between bursts. NOT retried again this run; frequency reports as "
                  "unknown. --recarrier forces a fresh hunt)")
        fresh_mf = False
    if mf is not None and carrier == carrier:      # never cache a NaN -- it would stick all run
        args._carrier = (carrier, mf)

    # 2. LONG window. NORMal, never HRES -- HRES boxcar-averages the carrier to nothing.
    scope.write(f':TIMebase:SCALe {_snap125(args.envwin / HDIV, 2e-9, 50):g}')
    time.sleep(0.3)
    got = float(scope.query(':TIMebase:SCALe?'))
    if got * HDIV < args.envwin * 0.5:
        raise RuntimeError(f"timebase did not take: asked {args.envwin / HDIV:g} s/div, scope is at "
                           f"{got:g} ({got * HDIV * 1e3:.1f} ms window). Set it by hand.")

    # V/div is chosen HERE, on the long window -- the only window that actually contains the
    # envelope peaks. Scaling it on the fast window above picks the range from whatever point
    # of the envelope that 14 us slice happened to land on, and a landing on the flank sets a
    # range the real peaks then rail against. set_timebase=False keeps this long window.
    # NOTE: no autoscale here on purpose. Ranging costs a capture (or four) BEFORE the real
    # one; capturing first and re-ranging only when clip_warn actually fires costs nothing in
    # the common case. The fast-window pass above has already set a sane V/div.

    # ONE DEEP CAPTURE instead of `repeats` shallow ones. Measured on the DSO2C50: 4K memory
    # gives an 80 ms record in 2.3 s, 40K gives 800 ms in 5.4 s -- the sample rate does NOT
    # drop, the record just gets 10x longer. So one 40K frame holds ~96 envelope periods at
    # 120 Hz where three 4K frames held ~10 between them: more data, in a third of the time.
    # The agreement check that `repeats` provided now comes from THIRDS of the one record,
    # which is the same statistic over a longer baseline (267 ms each vs 80 ms).
    prev_depth = None
    try:
        prev_depth = scope.query(':ACQuire:POINts?').strip()
    except Exception:
        pass
    want_depth = min(DEPTHS, key=lambda d: abs(d - int(args.envdepth)))
    if want_depth != int(args.envdepth):
        print(f"  (memory depth {args.envdepth} is not selectable on this scope — using {want_depth})")
        args.envdepth = want_depth
    if prev_depth and prev_depth != str(want_depth):
        scope.write(f':ACQuire:POINts {want_depth}')
        time.sleep(0.6)
    chans, dte = capture(scope, acq='NORMal', count=args.count)
    if clip_warn(scope, chans):
        print("  (re-ranging and re-capturing — a saturated frame reads low)")
        autoscale(scope, cycles=args.cycles, set_timebase=False)
        chans, dte = capture(scope, acq='NORMal', count=args.count)
    # NOT restored here on purpose: the write plus its 0.6 s settle would then be paid again
    # on the very next burst, with the ESU keyed into the load the whole time. fire_loop puts
    # the depth back once when the run ends.

    Vf = chans[1] * PROBE_RATIO * args.vmult
    If = chans[2] / COIL_V_PER_A / args.turns
    m = metrics(Vf, If, args.load, dte)
    # This replaces the fast-window hunt as the "was the pedal actually down?" test. It asks about
    # Vpp, not Vrms: a low-duty or spiky waveform has plenty of swing and almost no rms, and a
    # fixed volts limit means something different on every V/div. Read the scale AFTER the
    # capture: the re-range above may have changed it, and the frame is in by now.
    ch1_scale = float(scope.query(':CHANnel1:SCALe?'))
    if not looks_keyed(m['Vpp'] / max(args.vmult, 1e-9), ch1_scale):
        raise RuntimeError(f"CH1 swing too small across the whole {len(Vf) * dte * 1e3:.0f} ms "
                           f"window: Vpp {m['Vpp']:.3g} V, under {KEYED_MIN_DIV:g} div at "
                           f"{ch1_scale:g} V/div (Irms {m['Irms']:.3g} A, Vrms {m['Vrms']:.3g} V). "
                           "Pedal up, or check the CH1 probe ratio and lead")
    n3 = len(Vf) // 3                                     # thirds replace the 3 repeats
    Ps = np.array([float(np.mean(Vf[i*n3:(i+1)*n3] * If[i*n3:(i+1)*n3])) for i in range(3)])
    spread = float(Ps.std() / abs(Ps.mean())) if Ps.mean() else float('nan')
    m['Freq_Hz'] = carrier
    print(f"  carrier {f'{carrier:,.0f} Hz' if carrier == carrier else 'UNKNOWN'}, "
          f"{len(Vf) * dte * 1e3:.0f} ms record ({len(Vf)} pts) | thirds: "
          + " | ".join(f"{p:.1f}" for p in Ps) + f"  -> {m['P_from_VxI (mean v*i)']:.1f} W (spread {100 * spread:.1f}%)")
    if spread > 0.05:
        print("  WARNING: the thirds of this record disagree >5% -- the window is still shorter "
              "than the modulation period. Raise --envwin or --envdepth; this reading is not trustworthy")
    # Coherent sampling gives a STABLE wrong answer, so `spread` can't see it. The fast capture
    # resolves the carrier, so its Vpeak is the true peak; phase-uniform slow sampling over
    # thousands of samples must still land near it. Much lower = samples stuck at one phase.
    # (A low Vrms/Vpeak ratio does NOT work as the test -- modulated modes read low legitimately.)
    # Only against a Vpeak measured in THIS call: a cached mf came from a different dial
    # setting, so the ratio would be amplitude drift, not missed peaks. Sample rate and carrier
    # are both unchanged between reuses, so coherence cannot newly appear -- the fresh pass settles it.
    hit = m['Vpeak'] / mf['Vpeak'] if fresh_mf and mf['Vpeak'] else float('nan')
    if hit < 0.8:
        print(f"  WARNING: long-window Vpeak is only {hit:.0%} of the carrier-resolved Vpeak -- "
              "samples are missing the peaks (sample rate near a divisor of the carrier). "
              "Nudge --envwin to shift the sample rate, then re-run.")
    return m, spread, carrier


def envelope(args):
    """--envelope: measure a modulated mode. Run it on CUT first to validate the method."""
    scope = connect(args.resource)
    try:
        m, _, _ = envelope_power(scope, args)
        print(f"  Vrms={m['Vrms']:.1f} Irms={m['Irms']:.3f} phase={m['Phase_deg']:.0f}deg")
    finally:
        scope.close()


def session_name(parts):
    """--session ellman 1234 cut  ->  'ellman_1234_cut'. Unquoted words are joined so the
    natural shell form works; anything path-unsafe becomes '_'."""
    import re
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', '_'.join(parts)).strip('_') or 'session'


def upsert(rows, index, key, row, named):
    """Named session: a repeat (mode,setting) REPLACES the earlier row in place, so the sweep
    keeps its original order and --compare sees one row per setting. Bare session: append
    everything. Returns the row that was replaced, else None."""
    if named and key in index:
        old = rows[index[key]]
        rows[index[key]] = row
        return old
    if named:
        index[key] = len(rows)
    rows.append(row)
    return None


def verdict(got, expected, tol_pct):
    """PASS iff got is inside expected +/- tol_pct. Returns (ok, lo, hi, pct_dev)."""
    lo, hi = expected * (1 - tol_pct / 100), expected * (1 + tol_pct / 100)
    dev = 100 * (got / expected - 1) if expected else float('nan')
    return lo <= got <= hi, lo, hi, dev


# (marker, filled, spec line style) per mode — shape + fill + dash tell modes apart on a
# black-and-white printout; colour is only a bonus. Cycles past 8 modes.
MODE_STYLE = [('o', True, '-'), ('^', True, '--'), ('s', True, ':'), ('s', False, '-.'),
              ('D', True, '-'), ('o', False, '--'), ('^', False, ':'), ('v', True, '-.')]


def draw_vs_spec(ax, curves, rows):
    """Spec curve + tolerance band + measured points per mode. Shared by --compare and the
    wizard's PDF so the two reports can never disagree about what a pass looks like.
    curves: {mode: [(setting, expected_W, tol_pct, load)]}  rows: [{mode, setting, got, ok}]"""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch
    handles = []
    for i, mode in enumerate(sorted({r['mode'] for r in rows})):
        c = f'C{i}'
        mk, filled, ls = MODE_STYLE[i % len(MODE_STYLE)]
        face = c if filled else 'white'
        pts = curves[mode]
        xs = [p[0] for p in pts]
        ax.plot(xs, [p[1] for p in pts], ls=ls, color=c, lw=1.4)
        ax.fill_between(xs, [p[1] * (1 - p[2] / 100) for p in pts],
                        [p[1] * (1 + p[2] / 100) for p in pts], color=c, alpha=0.12, lw=0)
        mine = [r for r in rows if r['mode'] == mode]
        ax.scatter([r['setting'] for r in mine], [r['got'] for r in mine], marker=mk, s=70,
                   facecolor=face, edgecolor='k', linewidths=1.1, zorder=5)
        handles.append(Line2D([], [], color=c, ls=ls, marker=mk, ms=8, mfc=face, mec='k', label=mode))
    bad = [r for r in rows if not r['ok']]
    if bad:
        ax.scatter([r['setting'] for r in bad], [r['got'] for r in bad], marker='x', s=180,
                   color='k', linewidths=2, zorder=6)
        handles.append(Line2D([], [], ls='', marker='x', ms=10, mew=2, color='k', label='FAIL'))
    ax.set_xlabel('Digital setting'); ax.set_ylabel('Power (W)')
    ax.grid(alpha=0.3)
    if handles:
        handles.append(Patch(facecolor='0.85', label='shaded = tolerance'))
        ax.legend(handles=handles, fontsize=8)


def compare(args):
    """Score a saved session against an OEM reference table and chart it.

    Reference CSV columns: mode,setting,load_ohm,expected_W,tol_pct (+ optional model),
    or min_W,max_W in place of expected_W,tol_pct -- see csv_band().
    Point it at any machine's table with --ref; the default is only a convenience.

    The OEM table is a CURVE, so expected_W is INTERPOLATED between tabulated settings --
    sweep at whatever granularity you like. Settings outside the table's range are reported
    as skipped, never silently dropped, and never extrapolated.

    Measured column is P_meanVI: mean(v*i) uses neither the typed load nor assumes the load
    is resistive, so it's the only one worth grading against."""
    import csv, os, glob, numpy as np, matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    # --ref takes a bare machine name (resolved in refs/) or an explicit path.
    refdir = refs_dir()
    ref = args.ref
    if not os.path.exists(ref):
        cand = os.path.join(refdir, ref if ref.endswith('.csv') else ref + '.csv')
        if os.path.exists(cand):
            ref = cand
        else:
            have = sorted(os.path.basename(p)[:-4] for p in glob.glob(os.path.join(refdir, '*.csv')))
            raise SystemExit(f"No reference '{args.ref}'. Machines in refs/: "
                             + (", ".join(have) if have else "(none yet)")
                             + "\n  Add one as refs/<machine>.csv — see refs/README.md")
    args.ref = ref
    curves, models = {}, set()
    with open(args.ref, newline='', encoding='utf-8-sig') as f:
        for r in csv.DictReader(f):
            curves.setdefault(r['mode'].strip().lower(), []).append(
                (float(r['setting']), *csv_band(r), float(r['load_ohm'])))
            if r.get('model'):
                models.add(r['model'].strip())
    for c in curves.values():
        c.sort()

    def ref_at(mode, setting):
        """Interpolate (expected_W, tol_pct, load_ohm) on the mode's curve. None if off the ends."""
        c = curves.get(mode)
        if not c:
            return None
        xs = [p[0] for p in c]
        if not xs[0] <= setting <= xs[-1]:
            return None
        return tuple(float(np.interp(setting, xs, [p[i] for p in c])) for i in (1, 2, 3))

    rows, skipped = [], []
    with open(args.compare, newline='', encoding='utf-8-sig') as f:
        for r in csv.DictReader(f):
            try:
                setting = float(r['setting'])
            except (ValueError, KeyError):
                continue
            # pre-existing sweeps have no mode column -- fall back to --mode
            mode = (r.get('mode') or args.mode or '').strip().lower()
            hit = ref_at(mode, setting)
            if hit is None:
                skipped.append((mode, setting)); continue
            exp, tol, load = hit
            got = float(r['P_meanVI'])
            ok, lo, hi, dev = verdict(got, exp, tol)
            rows.append(dict(mode=mode, setting=setting, got=got, exp=exp, lo=lo, hi=hi,
                             dev=dev, ok=ok, load=load, meas_load=float(r.get('load_ohm') or load),
                             method=(r.get('method') or '').strip(),
                             spread=float(r.get('spread_pct') or 0)))

    if skipped:
        modes = sorted({m for m, _ in skipped})
        print(f"  SKIPPED {len(skipped)} row(s) not covered by {args.ref}: modes={modes}, "
              f"settings {min(s for _, s in skipped):g}-{max(s for _, s in skipped):g}")
        print(f"  reference covers: " + ", ".join(
            f"{m} {c[0][0]:g}-{c[-1][0]:g}" for m, c in sorted(curves.items())))
    if not rows:
        print(f"No rows in {args.compare} could be graded against {args.ref}.")
        return

    # name the reference in the report -- grading a machine against another model's table
    # is the one failure mode here that produces a confident, wrong PASS.
    print(f"\n{args.compare}  vs  {args.ref}" + (f"  [{', '.join(sorted(models))}]" if models else ""))
    mw = colw([r['mode'] for r in rows] + ['mode'], 10)
    print(f"{'mode':<{mw}}{'set':>5}{'meas W':>9}{'spec W':>9}{'window':>17}{'dev':>8}   result")
    for r in sorted(rows, key=lambda x: (x['mode'], x['setting'])):
        print(f"{r['mode']:<{mw}}{r['setting']:>5.0f}{r['got']:>9.1f}{r['exp']:>9.1f}"
              f"{r['lo']:>8.1f}-{r['hi']:<8.1f}{r['dev']:>+7.1f}%   {'PASS' if r['ok'] else 'FAIL'}"
              + (f"  [{r['method']}]" if r['method'] else "")
              + (f"  <-- repeats scattered {r['spread']:.0f}%, NOT trustworthy" if r['spread'] > 5 else ""))
        if abs(r['meas_load'] - r['load']) / r['load'] > 0.05:
            print(f"{'':<{mw}}  ^ load was {r['meas_load']:.0f} ohm, spec assumes {r['load']:.0f} ohm")
    npass = sum(r['ok'] for r in rows)
    print(f"\n{npass}/{len(rows)} within tolerance")

    fig, ax = plt.subplots(figsize=(9, 5.5))
    draw_vs_spec(ax, curves, rows)
    ax.set_title(f'{os.path.basename(args.compare)} — measured vs OEM spec')
    out = args.compare.replace('.csv', '') + '_vs_spec.png'
    fig.tight_layout(); fig.savefig(out, dpi=130)
    print("Chart ->", out)


def session(args):
    """Power-sweep mode: connect + autoscale ONCE, then capture on each Enter with the
    scope held open — skips the per-test reconnect + re-autoscale (the slow parts).
    Each capture prints the 3-way power and writes a row to <name>_sweep.csv.

    NAMED session -> a record: re-capturing a (mode, setting) REPLACES the earlier row in
    place, so a redo overwrites the bad reading instead of leaving both for --compare to
    trip over. BARE --session -> a scratch log: every capture is kept, nothing overwritten."""
    import csv, os, time, numpy as np
    named, env = bool(args.session), False
    scope = connect(args.resource)
    try:
        if not args.no_autoscale:
            print("Set the ESU to your HIGHEST sweep power first, then autoscaling so nothing clips at the top...")
            autoscale(scope, cycles=args.cycles)
        csvpath = session_name(args.session) + '_sweep.csv'
        HDR = ['mode', 'setting', 'load_ohm', 'method', 'P_Vrms2R', 'P_Irms2R', 'P_meanVI',
               'Vrms', 'Irms', 'Freq_Hz', 'Phase_deg', 'spread_pct']
        rows, index = [], {}          # index maps (mode,setting)->row position; named runs only
        if os.path.exists(csvpath):   # resume: reread so a re-run keeps overwriting, not duplicating
            with open(csvpath, newline='', encoding='utf-8-sig') as fh:
                for r in csv.DictReader(fh):
                    rows.append([r.get(c, '') for c in HDR])   # tolerates older column sets
                    if named:
                        index[(r.get('mode', ''), r.get('setting', ''))] = len(rows) - 1
            print(f"Resuming {csvpath} ({len(rows)} existing row(s))")

        def save():
            with open(csvpath, 'w', newline='', encoding='utf-8') as fh:
                wr = csv.writer(fh); wr.writerow(HDR); wr.writerows(rows)

        print(f"\nLogging to {csvpath} (mode={args.mode}, load={args.load:g} ohm)")
        print("  redo policy: " + ("re-capturing a setting OVERWRITES it" if named
                                   else "append-only (bare --session), every capture kept"))
        print("Sweep. Type the DIAL SETTING + Enter to capture.")
        print("  'm <mode>'=switch mode  'l <ohms>'=change load  'e'=envelope mode (modulated"
              " modes)  'a'=re-autoscale  'q'=quit")
        while True:
            s = input(f"[{args.mode}] setting> ").strip()
            if s.lower() in ('q', 'quit', 'exit'):
                break
            if s.lower() in ('a', 'auto'):
                autoscale(scope, cycles=args.cycles); print("  re-autoscaled."); continue
            if s.lower().startswith('m ') or s.lower() == 'm':
                # one session per machine, not per mode -- rows carry their own mode column
                new = s[1:].strip()
                if not new:
                    print(f"  mode is '{args.mode}'. Use 'm hemo' to switch."); continue
                args.mode = new
                print(f"  mode -> {args.mode}  (remember to change the load if this mode needs a "
                      f"different one; currently {args.load:g} ohm, set with 'l <ohms>')")
                continue
            if s.lower() in ('e', 'env'):
                env = not env
                if not env:
                    autoscale(scope, cycles=args.cycles)      # back to a carrier-length window
                print(f"  envelope mode {'ON — autoscale + long window on every capture' if env else 'OFF'}")
                continue
            if s.lower().startswith('l '):
                try:
                    args.load = float(s[1:].strip())
                except ValueError:
                    print("  need a number, e.g. 'l 200'"); continue
                print(f"  load -> {args.load:g} ohm"); continue
            if env:
                m, spread, _ = envelope_power(scope, args)
            else:
                spread = 0.0
                chans, dt = capture(scope, acq=args.acq, count=args.count)
                if 1 not in chans or 2 not in chans:
                    print("  !! need CH1 (voltage) + CH2 (current) enabled"); continue
                # a sweep walks the dial UP, so the range set at the last setting rails at the
                # next one. Re-range and re-capture instead of logging a low number.
                if clip_warn(scope, chans) and not args.no_autoscale:
                    print("  (re-ranging and re-capturing)")
                    autoscale(scope, cycles=args.cycles)
                    chans, dt = capture(scope, acq=args.acq, count=args.count)
                    clip_warn(scope, chans)
                fs = scope_meas(scope, 'FREQuency')
                m = metrics(chans[1] * PROBE_RATIO * args.vmult,
                            chans[2] / COIL_V_PER_A / args.turns, args.load, dt,
                            freq=fs if fs and 1e3 < fs < 1e8 else None)
            print("  P: Vrms2/R=%.1f  Irms2*R=%.1f  v*i=%.1f W  |  Vrms=%.1f Irms=%.3f f=%.0fHz ph=%.0fdeg" % (
                m['P_from_V (Vrms^2/R)'], m['P_from_I (Irms^2*R)'], m['P_from_VxI (mean v*i)'],
                m['Vrms'], m['Irms'], m['Freq_Hz'], m['Phase_deg']))
            if not env:
                warn_modulated(m)               # in env mode the wide window is the fix already
            row = [args.mode, s, args.load, 'envelope' if env else 'direct',
                   m['P_from_V (Vrms^2/R)'], m['P_from_I (Irms^2*R)'],
                   m['P_from_VxI (mean v*i)'], m['Vrms'], m['Irms'], m['Freq_Hz'],
                   m['Phase_deg'], round(100 * spread, 1)]
            old = upsert(rows, index, (args.mode, s), row, named)
            if old is not None:
                print(f"  overwrote earlier capture at {args.mode} {s} "
                      f"({float(old[6]):.1f} W -> {m['P_from_VxI (mean v*i)']:.1f} W)")
            save()                          # rewrite after every capture -- a crash loses nothing
        print(f"Sweep saved -> {csvpath} ({len(rows)} row(s))")
    finally:
        scope.close()


# ---- machine profiles: refs/<machine>.csv, the same table --compare and --watch already read ----
PROF_HDR = ['model', 'mode', 'setting', 'load_ohm', 'expected_W', 'tol_pct',
            'envelope', 'wiring']


def tri(v):
    """The per-row envelope flag. A mode is modulated or it is not, so this is a plain bool:
    an absent column or an empty cell reads as 'direct'. A CW mode measured direct is correct,
    and a modulated one measured direct gets caught by the BurstSpread flag on the run tab --
    so the safe default is also the fast one."""
    return str('' if v is None else v).strip().lower() in ('1', 'true', 'yes', 'y', 'on',
                                                           'env', 'envelope')


def app_dir():
    """Directory to read/write bench data from. Next to the EXE when frozen — a PyInstaller
    onefile unpacks to a temp _MEIPASS that is DELETED on exit, so a profile saved there
    would silently vanish before the tech ever reopened it."""
    return os.path.dirname(sys.executable if getattr(sys, 'frozen', False)
                           else os.path.abspath(__file__))


def refs_dir():
    """Where the CLI resolves a bare --ref name. The wizard never looks here — it opens and
    saves profiles through a file dialog, so they can live anywhere (a shared drive)."""
    return os.path.join(app_dir(), 'refs')


def prefs(**upd):
    """Last-used folders, per Windows user (~/.esu_test.json) — so it works whatever folder
    the exe was copied to, including a read-only one. Pass keys to update."""
    import json
    p = os.path.join(os.path.expanduser('~'), '.esu_test.json')
    try:
        with open(p, encoding='utf-8') as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    if upd:
        d.update(upd)
        try:
            with open(p, 'w', encoding='utf-8') as f:
                json.dump(d, f)
        except OSError:
            pass            # losing a remembered folder is not worth an error dialog
    return d


def band_from(style, a, b):
    """The two ways an OEM states a spec -> the (expected_W, tol_pct) pair the CSV stores.
    'minmax' (Ellman: "17-25 W")  |  'pm' (Valleylab: "300 W +/- 20%").
    Symmetric about the midpoint, so min/max round-trips EXACTLY — see demo()."""
    if style == 'minmax':
        lo, hi = sorted((float(a), float(b)))
        return (lo + hi) / 2, (100.0 * (hi - lo) / (hi + lo) if (hi + lo) else 0.0)
    return float(a), float(b)


def band_to(style, expected_W, tol_pct):
    """Inverse of band_from — render a stored band in whichever style the tech is reading from."""
    if style == 'minmax':
        return expected_W * (1 - tol_pct / 100), expected_W * (1 + tol_pct / 100)
    return expected_W, tol_pct


def csv_band(r):
    """A CSV row's band as (expected_W, tol_pct). A profile states it either way: min_W,max_W
    (what a tech typing an Excel template from the manual's "17-25 W" has) or expected_W,tol_pct."""
    if (r.get('min_W') or '').strip():
        return band_from('minmax', r['min_W'], r['max_W'])
    return float(r['expected_W']), float(r['tol_pct'])


def profile_slug(name):
    import re
    return re.sub(r'[^a-z0-9]+', '-', str(name).lower()).strip('-') or 'machine'


def load_profile(path):
    """-> (model, [{mode, setting, load_ohm, expected_W, tol_pct, envelope, wiring}, ...], style)
    sorted mode then setting. style is 'minmax' if the file states min_W,max_W, else 'pm' --
    so Save writes it back the way it came. envelope/wiring are optional columns; see tri()."""
    import csv
    rows, model = [], ''
    with open(path, newline='', encoding='utf-8-sig') as f:
        rd = csv.DictReader(f)
        style = 'minmax' if 'min_W' in (rd.fieldnames or []) else 'pm'
        for r in rd:
            if not (r.get('mode') or '').strip():
                continue                 # Excel loves to leave trailing all-comma rows
            model = model or r.get('model', '')
            e, t = csv_band(r)
            rows.append({'mode': r['mode'].strip().lower(), 'setting': float(r['setting']),
                         'load_ohm': float(r['load_ohm']), 'expected_W': e,
                         'tol_pct': t, 'envelope': tri(r.get('envelope')),
                         'wiring': (r.get('wiring') or '').strip()})
    rows.sort(key=lambda r: (r['mode'], r['setting']))
    return model, rows, style


def save_profile(path, model, rows, style='pm'):
    """style 'minmax' writes min_W,max_W in place of expected_W,tol_pct -- same band either way."""
    import csv
    hdr = PROF_HDR if style != 'minmax' else [
        {'expected_W': 'min_W', 'tol_pct': 'max_W'}.get(h, h) for h in PROF_HDR]
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f); w.writerow(hdr)
        for r in rows:
            a, b = band_to(style, r['expected_W'], r['tol_pct'])
            if style == 'minmax':        # 24.999999999 -> 25; the % form is written unrounded
                a, b = round(a, 6), round(b, 6)
            w.writerow([model, r['mode'], g(r['setting']), g(r['load_ohm']),
                        g(a), g(b),
                        int(bool(r.get('envelope'))),
                        r.get('wiring', '')])
    return path


# ---- converting an OEM spec from its own test load to a load you can actually build ----
# An ESU is not a fixed source: what it delivers into 100 ohm when the manual specified 75 ohm
# depends on how that generator regulates, which is a per-machine fact. So every model here is
# named, the wizard shows all of them side by side, and the tech picks one -- the tool never
# quietly guesses. The manual's own power-vs-load diagram ('curve') is the only rigorous one.
LOAD_MODELS = [
    ('regulated', 'power-regulated: same watts at both loads',
     'Most modern generators hold power flat over a load range. Check the manual has a flat '
     'power-vs-load diagram across BOTH loads before trusting this.'),
    ('curve', "manual's power-vs-load diagram (enter points)",
     'The rigorous one: read a few R:W points off the diagram for this mode. Relative watts are '
     'enough -- only the ratio between the two loads is used.'),
    ('matched', 'matched source: P = 4·Rs·R/(Rs+R)²',
     "Assumes the generator's source impedance equals the load the spec was written for, i.e. the "
     'spec load is the design match point. Mild correction for a small load change.'),
    ('voltage', 'voltage source: P = 1/R',
     'The voltage-limited region (low settings on many units). Biggest correction of the four.'),
    ('current', 'current source: P = R',
     'The current-limited region.'),
]


def parse_curve(text):
    """'50:80 75:100 100:95' (ohms:watts off the manual's diagram) -> ([R], [W]), R ascending."""
    pts = []
    for tok in text.replace(',', ' ').split():
        r, _, w = tok.partition(':')
        if not w:
            raise ValueError(f"'{tok}' is not R:W")
        pts.append((float(r), float(w)))
    if len(pts) < 2:
        raise ValueError('need at least two R:W points')
    pts.sort()
    return [p[0] for p in pts], [p[1] for p in pts]


def load_factor(model, rs, r, curve=None):
    """Multiply an expected-watts spec written for load `rs` by this to get it at load `r`."""
    if rs <= 0 or r <= 0:
        raise ValueError('loads must be > 0 ohm')
    if model == 'curve':
        xs, ws = curve if curve else (None, None)
        if not xs:
            raise ValueError('enter the power-vs-load points first')
        if not (xs[0] <= rs <= xs[-1] and xs[0] <= r <= xs[-1]):
            raise ValueError(f'the curve only covers {xs[0]:g}-{xs[-1]:g} ohm; '
                             f'it must cover both {rs:g} and {r:g}')
        import numpy as np
        w_rs = float(np.interp(rs, xs, ws))
        if not w_rs:
            raise ValueError(f'the curve reads 0 W at {rs:g} ohm')
        return float(np.interp(r, xs, ws)) / w_rs
    return {'regulated': 1.0,
            'matched': 4 * rs * r / (rs + r) ** 2,
            'voltage': rs / r,
            'current': r / rs}[model]


def convert_rows(rows, modes, target_r, model, curve=None):
    """Copy of `rows` with the selected modes' spec restated at `target_r`. Tolerance is left
    alone -- the model moves the expected value, it does not make the window wider."""
    modes = {m.strip().lower() for m in modes}
    out = []
    for r in rows:
        r = dict(r)
        if r['mode'] in modes and r['load_ohm'] != target_r:
            r['expected_W'] *= load_factor(model, r['load_ohm'], target_r, curve)
            r['load_ohm'] = float(target_r)
        out.append(r)
    return out


def setting_range(lo, hi, step):
    """Dial settings lo..hi every `step`, always ending ON hi — the top of the dial is a point
    worth testing even when the step does not land on it (0-125 by 10 -> ..., 120, 125)."""
    if step <= 0:
        raise ValueError("step must be > 0")
    lo, hi = sorted((lo, hi))
    n = int((hi - lo) / step + 1e-9)
    out = [round(lo + k * step, 6) for k in range(n + 1)]
    if hi - out[-1] > 1e-9:
        out.append(hi)
    return [float(x) for x in out]


def g(x):
    """Trim 3.0 -> 3 so a hand-edited profile CSV stays readable."""
    return int(x) if float(x).is_integer() else x


def ref_bands(ref):
    """Load a reference CSV as {mode: [(setting, lo_W, hi_W)]} — the inverse of the
    expected/tol form, so a measured wattage can be mapped back to candidate dial settings."""
    import csv
    if not os.path.exists(ref):
        name = ref if ref.endswith('.csv') else ref + '.csv'
        ref = os.path.join(refs_dir(), name)
        if not os.path.exists(ref):
            return {}
    out = {}
    with open(ref, newline='', encoding='utf-8-sig') as f:
        for r in csv.DictReader(f):
            if not (r.get('mode') or '').strip():
                continue
            e, t = csv_band(r)
            out.setdefault(r['mode'].strip().lower(), []).append(
                (float(r['setting']), e * (1 - t / 100), e * (1 + t / 100)))
    for v in out.values():
        v.sort()
    return out


def identify(bands, mode, watts):
    """Which dial settings could produce this reading? Returns (candidates, note).

    Often the answer is NOT one setting. The OEM bands overlap heavily at the top of every
    mode — on Dento CUT a reading of 55 W sits inside settings 5,6,7,8,9 and 10 at once, so
    claiming a single setting there would be invention, not measurement."""
    b = bands.get(str(mode).strip().lower())
    if not b:
        return None, f"no reference curve for mode '{mode}'"
    hits = [int(s) for s, lo, hi in b if lo <= watts <= hi]
    if not hits:
        # Report the DISTANCE to the nearest band, not just "no match". A reading 0.05 W past
        # a band edge is measurement scatter; one 20 W away is a real fault. Saying
        # "out of spec" for both is how a good unit gets failed.
        near = min(b, key=lambda x: min(abs(watts - x[1]), abs(watts - x[2])))
        gap = min(abs(watts - near[1]), abs(watts - near[2]))
        pct = 100 * gap / watts if watts else float('inf')
        edge = f"setting {int(near[0])} ({near[1]:.1f}-{near[2]:.1f} W)"
        if pct <= 5:
            return [int(near[0])], (f"{watts:.1f} W is {gap:.2f} W ({pct:.1f}%) outside {edge} — "
                                    "within measurement scatter, read it as that setting")
        return [], (f"{watts:.1f} W matches NO setting; nearest is {edge}, {gap:.1f} W ({pct:.0f}%) away. "
                    "Check the load and --turns before calling the unit faulty.")
    if len(hits) == 1:
        return hits, f"unambiguous — setting {hits[0]}"
    return hits, f"AMBIGUOUS — {watts:.1f} W is inside settings {hits}; the OEM bands overlap here"


# DSO2000 V/div gears. Ranging moves in 1-2-5 steps, so "back off two steps" is index math.
GEARS = [m * 10 ** e for e in range(-3, 2) for m in (1, 2, 5)]


def _gear_step(v, gears):
    """The V/div `gears` steps away from `v` (positive = coarser), clamped to the range."""
    i = min(range(len(GEARS)), key=lambda k: abs(GEARS[k] - v))
    return GEARS[max(0, min(len(GEARS) - 1, i + gears))]


def step_vdiv(scope, gears, chans=(1, 2)):
    """Back every channel off by `gears` 1-2-5 steps.

    Run after each burst so the NEXT one starts with headroom. An ESU is walked 0 -> 10, so a
    range that fitted the last setting is guaranteed to clip the next one -- and it clips on
    screen while the tech is holding the pedal, long before any autoscale gets to run. The
    measurement itself re-ranges per burst, so this headroom does not accumulate over a sweep.

    NOT for the detector channel -- see settle() in fire_loop."""
    for ch in chans:
        try:
            s = float(scope.query(f':CHANnel{ch}:SCALe?'))
        except Exception:
            continue
        scope.write(f':CHANnel{ch}:SCALe {_gear_step(s, gears):g}')


def fire_loop(scope, args, stop=None, phase=None, force=None, retarget=None):
    """Generator: arm on the current channel, yield (metrics, railed) for every burst, re-arm.

    The fire-detector shared by --watch (prints + CSV) and the wizard (thread + queue).
    Detection is the CURRENT channel because it is the only genuinely quiet one: measured idle
    it sits at exactly one ADC code (2 mV at 50 mV/div) with zero scatter, while the voltage
    channel carries several volts of pickup. Current only flows when the ESU is actually
    delivering into the load, so it cannot false-trigger on RF pickup.

    Detection runs at ~1 Hz (a :MEASure query costs ~1 s on fw 1.0.8). Ample for a 10 s burst,
    and the latency is a FEATURE: the scope free-runs in AUTO sweep so the frame is always
    current, and capturing ~1 s in skips the turn-on transient.

    `stop` / `force` are callables polled between reads so a GUI can end the loop, or skip a
    stuck release-wait, without killing the thread. `retarget` returns True once when the
    caller has aimed somewhere else while we are ARMED — a ReRead of setting 2 after setting 9
    — and the ranges are re-predicted on the spot, so the scope is already set for the point
    the tech is about to fire, not the one before it. `phase` is called with 'baseline' /
    'armed' / 'capture' / 'release' so a GUI can show the tech what to do with the pedal.
    The caller may mutate `args` (mode/setpoint/load) right after each yield -- that lands
    before the next capture, which is why aiming at the next test point works."""
    import time
    ch = args.fire_ch

    def ph(k):
        if phase:
            phase(k)

    import statistics
    try:
        base_scale = float(scope.query(f':CHANnel{ch}:SCALe?'))   # ONCE, before any :MEASure
    except Exception:
        base_scale = 0.0
    try:
        depth_direct = scope.query(':ACQuire:POINts?').strip()     # before any :MEASure, like above
    except Exception:
        depth_direct = None
    was_env = False          # envelope leaves deep memory and a ~50 ms/div window behind
    freq_mode = str(args.fire_item).upper().startswith('FREQ')
    args._crest = getattr(args, '_crest', {})    # measured peak/rms per mode, feeds predict_vdiv

    def level():
        """One detector reading, or None if the scope did not answer or answered impossibly.

        In VPP mode the bound comes from the RIG, not from a scope query: at a known load and
        turns count there is a largest Vpp any real ESU mode can produce. Asking the scope for
        a bound is what used to break things -- a timed-out :MEASure is not cancelled, its
        reply lands in the next query, and that is where 4000 V/div came from. drain() now
        drops the orphan, and this is the second line of defence.

        Returns None, not 0.0, so a bad reply cannot read as 'pedal released' either."""
        v = scope_meas(scope, args.fire_item, ch)
        if v is None or freq_mode:
            return v
        cap = vpp_bound(args.max_watts, args.load, args.turns)
        if not 0 <= v <= cap:
            print(f"  (ignoring impossible CH{ch} VPP reply {v:.4g} V — {args.max_watts:g} W into "
                  f"{args.load:g} ohm at {args.turns} turn(s) tops out at {cap:.4g} V)")
            return None
        return v

    thr = 0.0
    if freq_mode:
        # An idle channel measures no frequency AT ALL. Bench-verified on the DSO2C50
        # 2026-09-10, 8 runs: idle read exactly 0.0 every time, keyed read 1.3-2.9 kHz every
        # time. Those keyed numbers are aliased nonsense -- the detector sits at the envelope
        # timebase where a 0.3-4 MHz carrier is ~80x undersampled -- but their EXISTENCE is
        # not nonsense, and existence is the entire question a fire-detector asks.
        #
        # So: no baseline to sit through, no threshold to derive, no idle floor to measure, no
        # V/div to know, and nothing left that a desynced reply can corrupt into a 12 kV trip
        # level. This is strictly less machinery than the VPP path, which stays only as a
        # fallback for a scope where FREQuency turns out not to behave this way.
        print(f"\nDetector: CH{ch} FREQuency — no baseline needed, "
              f"anything above {args.fire_min_hz:g} Hz is a fire")
    else:
        ph('baseline')
        print(f"\nBaselining CH{ch} — DO NOT FIRE for ~4 s...")
        base = [v for v in (level() for _ in range(4)) if v is not None]
        if len(base) < 2:
            raise RuntimeError(f"CH{ch} gave only {len(base)} usable VPP readings out of 4 — check "
                               f"the channel is on and the Pearson is connected")
        # MEDIAN, not max. A real baseline came back min=0.002 max=0.05 — one ADC code and
        # twenty-five of them. Taking the max let the artifact set the trigger level.
        quiet = statistics.median(base)
        if quiet <= 0:
            raise RuntimeError(f"CH{ch} reads 0 V idle — the detector has nothing to work from.")
        thr = args.fire_threshold or quiet * args.fire_gain
        amps = thr / COIL_V_PER_A / args.turns
        print(f"  idle CH{ch} Vpp: min={min(base):.4g} median={quiet:.4g} max={max(base):.4g} V")
        print(f"  ARMED — fires above {thr:.4g} V = {args.fire_gain:g}x idle "
              f"(~{amps:.3g} A, ~{amps ** 2 * args.load:.2f} W into {args.load:g} ohm)")
    fired, released = fire_test(args.fire_item, thr, args.fire_min_hz)
    ph('armed')

    def settle():
        """Between bursts: detector channel back on its sensitive BASELINE range, headroom on
        the others.

        A widened detector is a deaf detector. CH2 at 50 mV/div trips at ~3 ADC codes = 60 mA
        = ~1.8 W into 500 ohm; back it off the same 2 gears as CH1 and the same 3 codes are
        ~29 W, so every low setting walks straight past it. So the detector does NOT get
        headroom -- it will visibly rail on screen when the pedal goes down at a high setting,
        and that is fine: it is a trigger, not a measurement. The real capture re-ranges both
        channels before it reads anything. The threshold is a fraction of screen so it would
        survive the detector being left wide, but sensitivity would not: at 4x the range, the
        same 1% of screen is 4x the current."""
        crest = args._crest.get(str(args.mode)) or args.crest_hint
        want = predict_vdiv(getattr(args, 'expect_w', 0.0), args.load, args.turns, args.vmult, crest)
        args._ranged = bool(want)
        if want:
            # Both channels, from the profile's expected watts, with the pedal UP.
            scope.write(f':CHANnel1:SCALe {want[0]:g}')
            scope.write(f':CHANnel2:SCALe {want[1]:g}')
            print(f"  pre-ranged for {getattr(args, 'expect_w', 0.0):.4g} W "
                  f"(crest {crest:.2g}): CH1 {want[0]:g} V/div, CH2 {want[1]:g} V/div")
            return
        if base_scale:
            scope.write(f':CHANnel{ch}:SCALe {base_scale:g}')   # write, never query: no reply to desync
        others = [c for c in (1, 2) if c != ch]
        if args.headroom and others:
            step_vdiv(scope, args.headroom, chans=others)
            print(f"  detector CH{ch} back to {base_scale:g} V/div; "
                  f"CH{others[0]} backed off {args.headroom} step(s) so the next setting cannot clip")

    def rearm():
        ph('release')
        print("  release the pedal to re-arm...")
        t0, said, quiet_runs = time.time(), 0, 0
        while not (stop and stop()):
            if force and force():
                print("  re-armed by hand"); break
            v = level()
            if released(v):
                quiet_runs += 1
                if quiet_runs >= 2:      # two in a row: one dropped reply must not re-arm us
                    break
                continue
            quiet_runs = 0
            if v is None:
                continue
            if time.time() - t0 > 6 * (said + 1):
                said += 1
                print(f"  still keyed: CH{ch} {args.fire_item} reads {v:.6g}")
        ph('armed')
        print("  ARMED\n")

    if getattr(args, 'expect_w', 0.0):
        settle()                                 # burst 1 gets pre-ranged too, not just 2+
    n = 0
    while not (stop and stop()):
        if retarget and retarget():
            settle()                             # aimed elsewhere while armed: re-range now
        v = level()
        if not fired(v):
            continue
        n += 1
        ph('capture')
        t_key = time.time()
        if not args.envelope:
            hold = "~5 s"
        elif getattr(args, '_carrier', None) or getattr(args, '_nocarrier', False):
            hold = "~7 s"
        else:
            hold = "~13 s — this one hunts the carrier, the rest are ~7 s"
        print(f"--- BURST {n} detected --- capturing (keep it keyed {hold})")
        if args.envelope:
            # Long-window mean(v*i) -- the only honest average for a MODULATED mode.
            # envelope_power re-ranges and re-captures itself, and caches the carrier, so
            # only the first burst pays the ~7 s hunt. A burst released too early raises
            # instead of logging a number read out of a gap: drop it and re-arm.
            try:
                m, _, _ = envelope_power(scope, args)
            except RuntimeError as e:
                print(f"  burst {n} DISCARDED: {e}")
                n -= 1; settle(); rearm(); continue
            railed = False
            was_env = True
        else:
            if was_env:
                # The previous point was an envelope point. envelope_power deliberately leaves
                # the deep memory and the long window in place (re-arming them every burst
                # costs ~0.6 s with the pedal down) -- so undo it HERE, the one place that
                # actually needs a carrier-length window back.
                was_env = False
                if depth_direct:
                    try: scope.write(f':ACQuire:POINts {depth_direct}')
                    except Exception: pass
                autoscale(scope, cycles=args.cycles)
            fast_timebase(scope)
            chans, dt = capture(scope, acq='NORMal', count=args.count)
            railed = clip_warn(scope, chans)
            V = chans[1] * PROBE_RATIO * args.vmult
            I = chans[2] / COIL_V_PER_A / args.turns
            m = metrics(V, I, args.load, dt)
        # ponytail: the scope's own VRMS/FREQ/MATH reads used to live here and are GONE.
        # Each costs ~1 s of a 10 s burst and all three were proven worthless on live RF
        # 2026-09-09: VRMS returns a frequency (one burst gave VRMS == FREQ exactly), FREQ
        # is an alias at any envelope timebase, and MATH VAVG read 0.000e+00 through four
        # real bursts. --math still forces the MATH read for anyone re-testing that claim.
        print(f"  P: Vrms2/R={m['P_from_V (Vrms^2/R)']:.1f}  Irms2*R={m['P_from_I (Irms^2*R)']:.1f}"
              f"  v*i={m['P_from_VxI (mean v*i)']:.1f} W   Vrms={m['Vrms']:.1f} Irms={m['Irms']:.3f}"
              f" f={m['Freq_Hz']:,.0f}Hz ph={m['Phase_deg']:.0f}deg")
        if args.math:
            print(f"  scope MATH VAVG={scope_meas(scope, 'VAVG', 'MATH')}  (diagnostic; proven dead on fw 1.0.8)")
        warn_modulated(m)
        warn_inverted(m)
        warn_disagree(m, args.load)
        cf = m.get('CrestFactor')
        if cf and 1.0 < cf < 12:                # remember what THIS mode really looks like
            args._crest[str(args.mode)] = cf
        # The carrier is a property of the MACHINE, and a direct capture sits on a
        # carrier-length window, so it has already resolved one for free. Priming the cache
        # here means the first ENVELOPE point does not have to hunt at all -- which matters
        # because the hunt's 14 us peek lands in a gap ~90% of the time on a low-duty mode
        # (fulg is ~10% of a 2.5 ms period: six tries miss outright half the time). Before
        # the profile owned the flag, the run measured CW rows in envelope mode too and the
        # cache was always primed by an easy one; now the first envelope row may BE the hard
        # one. --recarrier still forces a fresh hunt.
        f0 = m.get('Freq_Hz', 0.0)
        if not args.envelope and 1e5 <= f0 <= 1e7 and not getattr(args, '_carrier', None):
            args._carrier, args._nocarrier = (f0, m), False
            print(f"  carrier {f0:,.0f} Hz learned from this direct burst "
                  f"(the envelope points will not have to hunt for it)")
        # The number that matters for the heatsink: how long the ESU was actually keyed.
        print(f"  burst window {time.time() - t_key:.1f} s")
        yield m, railed
        if railed:
            print("  !! that burst was SATURATED — re-ranging now, fire again for a valid number")
            autoscale(scope, cycles=args.cycles)
        settle()
        rearm()


HV_PROBE_6022 = 1000.0   # default CH1 probe ratio. The 6022 has no probe setting of its own, so it lives here
HV_PROBES_6022 = {'1000:1': 1000.0, '100:1': 100.0, 'x10': 10.0}   # the Run tab's 'CH1 probe' choices
CAPTURE_N_6022 = 2 ** 20  # samples/ch per grab while KEYED: 87 ms contiguous (94 ms wall, measured
                         # 2026-11-24). Short 5.5 ms grabs held 2-3 periods of the CMC-V's ~370-550 Hz
                         # coag modulation -> +-30% grab-to-grab, which let a still-falling coag pass
                         # as settled at 0.68 s (+22%). 87 ms = ~40 periods. Detection keeps the 5.5 ms.
BLOCKS_6022 = (1, 6)     # 87 ms grabs per point AFTER settling: direct / envelope (~0.5 s of a
                         # modulated mode). Calibration knob if a coag/fulg point scatters between ReReads.
# Turn-on settling. Some older units (Codman CMC-V, 2026-11-24) overshoot on keying and take ~1 s
# to come down; a fixed wait graded the overshoot. Instead: track per-grab power (~100/s) and
# capture once the last SETTLE_WIN of power matches the SETTLE_WIN ending SETTLE_LAG earlier.
SETTLE_WIN, SETTLE_LAG = 0.5, 0.5   # s. Long grabs run ~6.4/s with processing (measured): >= 3 per window
SETTLE_TOL = 0.02        # 2% -- or 3 standard errors of the per-grab scatter, whichever is larger
                         # (a modulated mode scatters grab to grab). Calibration knob.
SETTLE_MAX = 6.0         # s keyed without settling -> record it flagged NOT SETTLED with the fitted value
QUIET_6022 = 0.25        # s below threshold before a keyed burst counts as released (one low grab is not)
KEY_K = 4.0              # keyed = raw sd above KEY_K x the idle sd seen while armed (floor esu_meter.MIN_CODES)
# Selective reads (Yuriy 2026-11-24, 'predict + grade'): the FIRST point of each mode settles fully and
# teaches the mode's turn-on: droops (overshoot > OVER_MIN) or flat, and the curve shape. Later points:
# flat -> read once FLAT_READ_S in; droops -> key ~1 s, predict_final() with the learned shape, grade
# the prediction (report column 'predicted'). At most VERIFY_EVERY-1 predictions in a row, then one settles and checks
# what the prediction would have said; off by more than PRED_TOL -> that mode settles every point.
OVER_MIN = 0.05
FLAT_READ_S = 0.5
VERIFY_EVERY = 4
PRED_TOL = 0.03          # calibration knob


def settled_at(T, P, now):
    """True once power has stopped moving: mean of the last SETTLE_WIN vs the SETTLE_WIN ending
    SETTLE_LAG before it. A comparison across a lag, not a slope, so per-grab scatter averages out."""
    import numpy as np
    T, P = np.asarray(T, float), np.asarray(P, float)
    a = P[(T > now - SETTLE_LAG - SETTLE_WIN) & (T <= now - SETTLE_LAG)]
    b = P[T > now - SETTLE_WIN]
    if len(a) < 3 or len(b) < 3:
        return False
    se = np.hypot(a.std() / len(a) ** .5, b.std() / len(b) ** .5)
    return abs(b.mean() - a.mean()) <= max(SETTLE_TOL * abs(b.mean()), 3 * se)


def fit_settle(T, P):
    """Fit the turn-on curve two ways and return the better: P_inf + A/sqrt(t) (the shape
    suggested 2026-11-24) and P_inf + A*exp(-t/tau) (a regulation loop catching up). Both are
    linear in (P_inf, A) once tau is fixed, so: least squares, tau by grid. Returns
    dict(model, p_inf, rms, tau) (tau None for 1/sqrt) or None with too little curve to fit."""
    import numpy as np
    T, P = np.asarray(T, float), np.asarray(P, float)
    k = T > 0.02
    T, P = T[k], P[k]
    if len(T) < 8:
        return None
    best = [(_shape_ls(T, P, None) + (None,))]
    best += [min((_shape_ls(T, P, tau) + (tau,) for tau in np.geomspace(0.03, 5, 80)), key=lambda r: r[1])]
    p_inf, rms, tau = min(best, key=lambda r: r[1])
    return dict(model='1/sqrt(t)' if tau is None else 'exp tau=%.2fs' % tau, p_inf=float(p_inf), rms=rms, tau=tau)


def _shape_ls(T, P, tau):
    """Least-squares P_inf for one fixed curve shape: tau None = A/sqrt(t), else A*exp(-t/tau)."""
    import numpy as np
    x = 1 / np.sqrt(T) if tau is None else np.exp(-T / tau)
    X = np.c_[np.ones_like(x), x]
    c = np.linalg.lstsq(X, P, rcond=None)[0]
    return float(c[0]), float(np.sqrt(np.mean((X @ c - P) ** 2)))


def predict_final(T, P, tau):
    """P_inf from the first second or so of a keying, with the curve SHAPE learned on an earlier,
    fully settled point of the same mode. With the shape fixed only (P_inf, A) are fitted, which
    is well conditioned on a short stretch of curve. None with too few grabs."""
    import numpy as np
    T, P = np.asarray(T, float), np.asarray(P, float)
    k = T > 0.02
    return _shape_ls(T[k], P[k], tau)[0] if k.sum() >= 4 else None


# Probe compensation off the 6022's own CAL output (Yuriy 2026-11-24: trust the probe check, not an ESU).
# A 100 Hz square through the HV probe, averaged over 100 cycles (CAL and sampling share the FX2
# crystal), rising edge aligned. Right after the edge the probe sits on its HIGH-frequency ratio --
# what every ESU carrier sees; the flat top is its exact resistive ratio. Measured on the 100:1:
# +11.9% at the corner, gone by ~300 us, matching V/I 56 ohm on a 50.0 ohm load.
CAL_HZ, CAL_FS, CAL_RATE_ID = 100, 100e3, 110      # 100 Hz CAL, 100 kS/s (library rate id 110)
CORNER_US = (10, 60)     # the corner is the decay fitted over this window and extrapolated back to the
                         # edge. Not the first sample: the stock CAL edge jitters by a sample, which
                         # pulls the first averaged sample low. Calibration knob.


def comp_error(v, fs=CAL_FS, f=CAL_HZ):
    """v = CAL square in volts (any scale). -> dict(err, k, step, shape) or None.
    err = corner / flat - 1 (+ = overcompensated, reads high at RF); k = 1/(1+err), the voltage
    correction; shape = one averaged half-cycle after the rising edge, as a fraction of the step."""
    import numpy as np
    per = int(round(fs / f))
    if len(v) < 4 * per:
        return None
    a = np.asarray(v[:len(v) // per * per], float).reshape(-1, per).mean(0)
    e = int(np.argmax(np.diff(np.r_[a, a[:1]])))
    a = np.roll(a, -(e + 1))                     # index 0 = first sample after the rising edge
    h = per // 2
    top, base = a[int(.7 * h):h].mean(), a[h + int(.7 * h):].mean()
    step = top - base
    if step <= 0:
        return None
    shape = (a[:h] - base) / step - 1
    i0, i1 = (int(round(u * 1e-6 * fs)) for u in CORNER_US)
    t, y = np.arange(i0, i1 + 1) / fs, shape[i0:i1 + 1]
    best = None
    for tau in np.geomspace(5e-6, 2e-3, 120):    # shape = A exp(-t/tau): it decays to flat by definition
        x = np.exp(-t / tau)
        A = float(x @ y / (x @ x))
        r = float(np.sum((A * x - y) ** 2))
        if best is None or r < best[0]:
            best = (r, A)
    err = best[1]
    return dict(err=err, k=1 / (1 + err), step=float(step), shape=shape)


def predict_at(tau):
    """s keyed before predicting: 2 time constants (the overshoot is down to ~14%), at least 0.8 s;
    a 1/sqrt shape never flattens, so give it 1.5 s."""
    return 1.5 if tau is None else max(0.8, 2 * tau)


def fire_loop_6022(args, stop=None, phase=None, force=None, retarget=None):
    """fire_loop() for the Hantek 6022BE: same contract -- yield (metrics, railed) per burst.

    The 6022 streams (~100 grabs/s measured), so detection is immediate and ranges are found live
    while the pedal is down (no pre-aim; `retarget` is just drained). Keyed = EITHER channel's raw
    scatter above KEY_K x its own idle scatter, so a low CUT setting that only nudges the current
    channel still counts. The value is taken once power has SETTLED (settled_at), not at a fixed
    delay. V = CH1 x args.hvprobe x vmult, I = CH2 / coil / turns, then the SAME metrics() as the
    DSO path plus turn-on keys (TurnOn_peak_W, Settle_s, Settled, Fit_*)."""
    import time
    from collections import deque
    import numpy as np
    import esu_meter as em
    ph = phase or (lambda k: None)
    sc = em.Scope(print)
    clock = getattr(sc, 'clock', time.time)          # the demo's fake scope brings its own
    g = {1: 1, 2: 1}
    idle = {1: deque(maxlen=50), 2: deque(maxlen=50)}
    hv = getattr(args, 'hvprobe', HV_PROBE_6022)
    kv = 1.0 if getattr(args, 'vcal_off', False) else em.vcal(hv)   # calibrating: measure raw
    nblk = BLOCKS_6022[bool(args.envelope)]

    def grab(n=None):
        g1, g2 = g[1], g[2]
        r1, r2, fs = sc.grab(2, g1, g2, n)
        V = sc.volts(r1, g1, 1) * hv * kv * args.vmult
        I = sc.volts(r2, g2, 2) / COIL_V_PER_A / args.turns
        s1, s2 = em.chan_stats(r1, V, fs, n is None), em.chan_stats(r2, I, fs, n is None)
        g[1], g[2] = em.next_gain(g1, s1), em.next_gain(g2, s2)
        return V, I, 1 / fs, s1, s2

    def thr(c, k=1.0):
        base = float(np.median(idle[c])) if idle[c] else 0.0
        return k * max(em.MIN_CODES, KEY_K * base)

    def keyed(s1, s2, k=1.0):
        return s1['sd'] > thr(1, k) or s2['sd'] > thr(2, k)

    def quiet_for(s1, s2, since):
        """None while keyed; else when quiet started. 0.7x threshold = hysteresis."""
        return None if keyed(s1, s2, 0.7) else (since if since is not None else clock())

    try:
        print(f"  6022BE connected   CH1 {hv:g}:1 probe, V cal x{kv:.3f}"
              + ("" if kv != 1.0 or getattr(args, 'vcal_off', False) else "  (no probe correction -- Run tab: Probe comp)"))
        n = 0
        while not (stop and stop()):
            ph('armed')
            if retarget:
                retarget()
            *_, s1, s2 = grab()
            if not keyed(s1, s2):
                idle[1].append(s1['sd']); idle[2].append(s2['sd'])
                continue
            n += 1
            ph('capture')
            t_key = clock()
            print(f"--- BURST {n} detected --- capturing (hold it until RELEASE shows)")
            T, P, tail = [], [], deque(maxlen=nblk)
            got, settle, early, railed, quiet, pred = [], None, False, False, None, None
            learn = args.__dict__.setdefault('_turnon', {})      # per mode, lives for the run
            mk = str(getattr(args, 'mode', ''))
            lr = learn.get(mk)
            plan = ('settle' if lr is None or not lr['ok'] or lr['since'] >= VERIFY_EVERY - 1
                    else 'predict' if lr['droop'] else 'flat')
            if plan == 'settle' and lr is not None and lr['ok']:
                print(f"  (checking the {mk} prediction: this point settles fully)")
            while not (stop and stop()):
                V, I, dt, s1, s2 = grab(CAPTURE_N_6022)
                now = clock() - t_key
                quiet = quiet_for(s1, s2, quiet)
                if quiet is not None:
                    if clock() - quiet > QUIET_6022:
                        early = True
                        break
                    continue
                if s1['clipped'] or s2['clipped']:
                    if now > SETTLE_MAX and not P:   # over range even at +-5 V: never a clean grab
                        got, railed = [(V, I)], True
                        break
                    continue                      # ranging down: this grab is not a number
                T.append(now); P.append(float(np.mean(s1['v'] * s2['v'])))
                if plan == 'flat' and now >= FLAT_READ_S:
                    settle = settle if settle is not None else now
                elif plan == 'predict':
                    tail.append((V, I))
                    if now >= predict_at(lr['tau']):
                        pred = predict_final(T, P, lr['tau'])
                        if pred is not None:
                            got = list(tail)
                            break
                    continue
                if settle is None:
                    tail.append((V, I))
                    if settled_at(T, P, now):
                        settle = now
                    elif now > SETTLE_MAX:
                        got = list(tail)
                        break
                    continue
                got.append((V, I))
                if len(got) >= nblk:
                    break
            if early or not got:
                print(f"  burst {n} DISCARDED: released after {clock() - t_key:.1f} s, before power "
                      f"settled -- hold it longer")
                n -= 1
                continue
            m = metrics(np.concatenate([v for v, _ in got]), np.concatenate([i for _, i in got]),
                        args.load, dt, freq=dom_freq(got[0][0], dt))
            pk = float(np.max(np.convolve(P, np.ones(5) / 5, 'valid'))) if len(P) >= 5 else max(P)
            fit = fit_settle(T, P)
            measured = m['P_from_VxI (mean v*i)']
            if pred is not None and measured > 0 and pred > 0:
                # Graded as if settled: every power x pred/measured, every rms/peak x sqrt of it, so
                # the three methods still agree with each other and warn_disagree stays meaningful.
                r = pred / measured
                for k in ('P_from_V (Vrms^2/R)', 'P_from_I (Irms^2*R)', 'P_from_VxI (mean v*i)'):
                    m[k] *= r
                for k in ('Vrms', 'Vpp', 'Vpeak', 'Irms', 'Ipeak'):
                    m[k] *= r ** .5
            m.update(Predicted=pred is not None, P_measured_W=measured, V_cal=kv)
            final = m['P_from_VxI (mean v*i)']
            m.update(TurnOn_peak_W=pk, Settle_s=settle if settle is not None else float('nan'),
                     Settled=settle is not None,
                     Fit_model=fit['model'] if fit else '', Fit_P_inf_W=fit['p_inf'] if fit else float('nan'))
            print(f"  P: Vrms2/R={m['P_from_V (Vrms^2/R)']:.1f}  Irms2*R={m['P_from_I (Irms^2*R)']:.1f}"
                  f"  v*i={final:.1f} W   Vrms={m['Vrms']:.1f} Irms={m['Irms']:.3f}"
                  f" f={m['Freq_Hz']:,.0f}Hz ph={m['Phase_deg']:.0f}deg")
            over = pk / final - 1 if final > 0 else 0.0
            if pred is not None:
                pass                                  # its own PREDICTED line below
            elif settle is None:
                print(f"  !! NOT SETTLED after {SETTLE_MAX:g} s keyed -- power still moving. Recorded the "
                      f"last {nblk} grabs ({final:.1f} W); the turn-on curve fits {fit['model']} heading "
                      f"for {fit['p_inf']:.1f} W." if fit else f"  !! NOT SETTLED after {SETTLE_MAX:g} s keyed")
            elif over > 0.05:
                agree = fit and abs(fit['p_inf'] - final) <= SETTLE_TOL * 2 * abs(final)
                print(f"  turn-on overshoot: peak {pk:.1f} W -> {final:.1f} W ({over:+.0%}), settled after "
                      f"{settle:.2f} s" + (f"; fit {fit['model']} -> {fit['p_inf']:.1f} W "
                                           f"({'lines up' if agree else 'does NOT line up'})" if fit else ''))
            else:
                print(f"  settled after {settle:.2f} s")
            if pred is not None:
                lr['since'] += 1
                print(f"  PREDICTED {final:.2f} W from {T[-1]:.2f} s keyed (measured {measured:.2f} W so far; "
                      f"{mk} shape {'1/sqrt(t)' if lr['tau'] is None else 'exp tau=%.2fs' % lr['tau']} "
                      f"learned at an earlier point)")
            elif plan == 'flat':
                lr['since'] += 1
                print(f"  {mk} reads flat: taken at {settle:.2f} s")
            elif settle is not None:                  # a full settle: learn, or check the prediction
                droop = over > OVER_MIN and fit is not None
                ok = True
                if lr is not None and lr['ok'] and lr['droop']:
                    k = np.asarray(T) <= predict_at(lr['tau'])
                    guess = predict_final(np.asarray(T)[k], np.asarray(P)[k], lr['tau'])
                    if guess is not None:
                        err = guess / final - 1
                        ok = abs(err) <= PRED_TOL
                        print(f"  prediction check: would have said {guess:.2f} W, settled {final:.2f} W "
                              f"({err:+.1%}) -> {'OK' if ok else 'TOO FAR OFF: ' + mk + ' settles every point now'}")
                learn[mk] = dict(droop=droop, tau=fit['tau'] if droop else None, since=0, ok=ok)
                if lr is None:
                    print(f"  learned {mk}: " + (f"droops ({fit['model']}) -> next {mk} points predict from ~"
                                                 f"{predict_at(fit['tau']):.1f} s keyed" if droop
                                                 else f"flat -> next {mk} points read at {FLAT_READ_S:g} s"))
            warn_modulated(m)
            warn_inverted(m)
            warn_disagree(m, args.load)
            print(f"  burst window {clock() - t_key:.1f} s")
            yield m, railed
            if railed:
                print("  !! that burst was SATURATED even at the +-5 V range -- use the 1000:1 probe / fewer turns")
            ph('release')
            quiet = None
            while not (stop and stop()):
                if force and force():
                    break
                *_, s1, s2 = grab()
                quiet = quiet_for(s1, s2, quiet)
                if quiet is not None and clock() - quiet > 0.5:   # half a second of nothing = pedal up
                    break
    finally:
        sc.close()


def watch(args):
    """--watch: fire-detect, capture on its own, log each burst to CSV, re-arm.
    Combine with --envelope for a long-window average on modulated modes."""
    import csv, os, time
    scope = connect(args.resource)
    fh = None
    restore = {}
    try:
        for k in (':TRIGger:SWEep?', ':ACQuire:POINts?'):   # envelope mode leaves POINts deep
            try: restore[k] = scope.query(k).strip()
            except Exception: pass
        drain(scope)                             # drop any stale reply before :MEASure polling
        measure_on(scope)
        scope.write(':TRIGger:SWEep AUTO')       # free-run, so the frame is always fresh
        if args.math:                            # opt-in diagnostic only
            scope.write(':MATH:OPERator MULTiply')
            scope.write(':MATH:DISPlay ON')

        bands = ref_bands(args.ref)
        if bands:
            print(f"  reference: {args.ref}  (modes: {', '.join(sorted(bands))})")
        csvpath = (args.session_name or 'esu_watch') + '_bursts.csv'
        HDR = ['t', 'mode', 'setting', 'load_ohm', 'P_Vrms2R', 'P_Irms2R', 'P_meanVI',
               'Vrms', 'Irms', 'Freq_Hz', 'Phase_deg', 'clipped', 'settings']
        # An older log has the three dead scope columns. Appending rows of a different width
        # would silently misalign it, so move it aside rather than corrupt real bench data.
        if os.path.exists(csvpath):
            with open(csvpath, newline='', encoding='utf-8-sig') as _f:
                first = next(csv.reader(_f), [])
            if first and first != HDR:
                os.replace(csvpath, csvpath + '.old')
                print(f"  NOTE: {csvpath} had the old column set — kept as {csvpath}.old")
        new_file = not os.path.exists(csvpath)
        fh = open(csvpath, 'a', newline='', encoding='utf-8'); wr = csv.writer(fh)
        if new_file: wr.writerow(HDR); fh.flush()
        print(f"  logging to {csvpath}   (Ctrl-C to stop)")

        args.expect_w = expected_w(bands, args.mode, args.setpoint)
        for m, railed in fire_loop(scope, args):
            hits = None
            if bands:
                # grade on mean(v*i): it assumes neither the typed load nor a resistive one
                hits, note = identify(bands, args.mode, m['P_from_VxI (mean v*i)'])
                print(f"  setting: {note}")
            wr.writerow([time.strftime('%H:%M:%S'), args.mode, args.setpoint, args.load,
                         m['P_from_V (Vrms^2/R)'], m['P_from_I (Irms^2*R)'],
                         m['P_from_VxI (mean v*i)'], m['Vrms'], m['Irms'], m['Freq_Hz'],
                         m['Phase_deg'], bool(railed),
                         ' '.join(map(str, hits)) if hits else '']); fh.flush()
            # --mode/--setpoint can be edited between bursts; re-look the expected watts so the
            # next burst is pre-ranged for the point actually being tested.
            args.expect_w = expected_w(bands, args.mode, args.setpoint)
    except KeyboardInterrupt:
        print("\nstopped.")
    finally:
        try: fh.close()
        except Exception: pass
        for k, v in restore.items():
            try: scope.write(k[:-1] + ' ' + v)
            except Exception: pass
        scope.close()


def live(args):
    """Rolling live waveform: re-capture + redraw until you close the window.
    NOT true streaming — the DSO2000 has no streaming SCPI, only whole-frame block reads,
    so refresh is ~1-3 Hz at shallow memory. ponytail: poll-redraw is the ceiling this
    firmware allows; a faster path would need streaming SCPI the scope doesn't have."""
    import matplotlib.pyplot as plt
    import numpy as np
    scope = connect(args.resource)
    try:
        if not args.no_autoscale:
            autoscale(scope, cycles=args.cycles)
        plt.ion()
        fig, (a1, a2) = plt.subplots(2, 1, figsize=(8, 5), sharex=True)
        print("Live view — close the window to stop.")
        while plt.fignum_exists(fig.number):
            chans, dt = capture(scope, acq=args.acq, count=args.count)
            if 1 not in chans or 2 not in chans:
                print("need CH1 (voltage) + CH2 (current) enabled"); break
            V = chans[1] * PROBE_RATIO * args.vmult
            I = chans[2] / COIL_V_PER_A / args.turns
            t = np.arange(len(V)) * dt * 1e6
            fs = scope_meas(scope, 'FREQuency')
            fs = fs if fs and 1e3 < fs < 1e8 else None
            m = metrics(V, I, args.load, dt, freq=fs)
            a1.clear(); a2.clear()
            a1.plot(t, V, lw=.8); a1.set_ylabel('Voltage (V)'); a1.grid(alpha=.3)
            a1.set_title("v·i=%.1f W  |  Vrms=%.1f  Irms=%.3f  f=%.0f Hz" % (
                m['P_from_VxI (mean v*i)'], m['Vrms'], m['Irms'], m['Freq_Hz']))
            a2.plot(t, I, lw=.8, color='tab:red'); a2.set_ylabel('Current (A)')
            a2.set_xlabel('time (µs)'); a2.grid(alpha=.3)
            plt.pause(0.05)
    finally:
        scope.close()


def gui():
    """Dead-simple tech GUI: fill 4 fields, click, get a report. Stdlib tkinter, ships in the exe."""
    import tkinter as tk
    from tkinter import messagebox
    import webbrowser, traceback
    root = tk.Tk(); root.title("ESU Output Test")
    root.geometry("440x310")
    form = [("Unit S/N", "sn", ""), ("Mode", "mode", "cut 50W"),
            ("Setpoint (W)", "setpoint", ""), ("Load (ohm)", "load", "500"),
            ("Coil turns", "turns", "1"),           # passes of ESU wire through the Pearson: more turns = cleaner current
            ("Current smoothing", "smooth", "0")]   # display-only; 0=off, try 5-15 if the current plot looks noisy
    ent = {}
    for i, (label, key, default) in enumerate(form):
        tk.Label(root, text=label).grid(row=i, column=0, sticky="e", padx=8, pady=5)
        e = tk.Entry(root, width=30); e.insert(0, default)
        e.grid(row=i, column=1, padx=8, pady=5); ent[key] = e
    status = tk.StringVar(value="Ready. Plug in scope, set CH1=voltage / CH2=current.")

    def busy(msg):
        status.set(msg); root.update_idletasks()   # ponytail: sync capture (<1s at 4k pts); thread it only if deep memory feels laggy

    def do_test():
        busy("Testing connection...")
        try:
            s = connect(None); idn = s.query('*IDN?').strip(); s.close()
            status.set("Connected: " + idn)
        except Exception as e:
            status.set("No scope: " + str(e))

    def do_capture():
        busy("Capturing + building report...")
        try:
            sn = ent['sn'].get().strip() or 'NA'
            out = f"esu_report_{sn}.html".replace(' ', '_')
            mets, path = generate(None, sn, ent['mode'].get(), ent['setpoint'].get(),
                                  float(ent['load'].get()), out, int(ent['smooth'].get() or 0),
                                  turns=int(ent['turns'].get() or 3))
            status.set("P: Vrms²/R=%.1fW · Irms²·R=%.1fW · v·i=%.1fW · freq=%.0fHz" % (
                mets['P_from_V (Vrms^2/R)'], mets['P_from_I (Irms^2*R)'],
                mets['P_from_VxI (mean v*i)'], mets['Freq_Hz']))
            webbrowser.open(os.path.abspath(path))
        except Exception as e:
            status.set("Error: " + str(e))
            messagebox.showerror("Error", traceback.format_exc())

    r = len(form)
    tk.Button(root, text="Test Connection", command=do_test).grid(row=r, column=0, padx=8, pady=10)
    tk.Button(root, text="Capture & Report", command=do_capture, height=2,
              font=("", 10, "bold")).grid(row=r, column=1, padx=8, pady=10, sticky="we")
    tk.Label(root, textvariable=status, wraplength=420, justify="left",
             fg="#036").grid(row=r + 1, column=0, columnspan=2, padx=8, pady=8)
    root.mainloop()


def colw(names, floor, cap=999):
    """Width for the mode column. A mode name is FREE TEXT — 'bipolar, effect 8' is 17
    characters — and a hardcoded width silently shifts every column to its right out from
    under the header. Measure the data instead; `cap` is what still fits the paper."""
    return max(floor, min(cap, max((len(str(n)) for n in names), default=0)))


def clipw(s, w):
    return s if len(s) <= w else s[:w - 1] + '\u2026'


def results_csv(path, sn, model, rows, meas):
    """The measured points as data — what the wizard writes when the tech picks CSV in the
    save dialog's type box. One file or the other, never both: the PDF is the report. -> path"""
    import csv
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['sn', 'model', 'mode', 'setting', 'load_ohm', 'expected_W', 'tol_pct',
                    'measured_W', 'pass', 'method', 'wiring',
                    'Vrms', 'Irms', 'Freq_Hz', 'Phase_deg',
                    'turnon_peak_W', 'settle_s', 'settled', 'predicted', 'v_cal'])   # 6022BE only; blank from the DSO
        for i in sorted(meas):
            r, m = rows[i], meas[i]
            got = m['P_from_VxI (mean v*i)']
            ok = verdict(got, r['expected_W'], r['tol_pct'])[0] if r['expected_W'] else ''
            w.writerow([sn, model, r['mode'], g(r['setting']), g(r['load_ohm']),
                        g(r['expected_W']), g(r['tol_pct']), round(got, 2), ok,
                        'envelope' if r.get('envelope') else 'direct',
                        r.get('wiring', ''),
                        round(m['Vrms'], 1), round(m['Irms'], 4),
                        # an unresolved carrier is NaN, and round(nan) raises -- a blank cell
                        # is the honest answer and does not cost the tech the whole export
                        round(m['Freq_Hz']) if m['Freq_Hz'] == m['Freq_Hz'] else '',
                        round(m['Phase_deg'], 1),
                        round(m['TurnOn_peak_W'], 2) if 'TurnOn_peak_W' in m else '',
                        round(m['Settle_s'], 2) if m.get('Settle_s') == m.get('Settle_s') and 'Settle_s' in m else '',
                        m['Settled'] if 'Settled' in m else '',
                        m['Predicted'] if 'Predicted' in m else '',
                        round(m['V_cal'], 4) if 'V_cal' in m else ''])
    return path


def results_pdf(path, sn, model, rows, meas):
    """Wizard results -> PDF: the graded table, then the measured-vs-spec chart (same drawing
    as --compare) on the same page when it fits. rows = profile rows,
    meas = {row index: metrics}. -> (npass, ngraded)"""
    import datetime, matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.lines import Line2D
    curves, graded, lines = {}, [], []
    # 21 is what is left of a 7.3 in text column at 9 pt monospace once the fixed columns
    # below have taken their 75 characters. Longer names are clipped, not wrapped.
    mw = colw([rows[i]['mode'] for i in sorted(meas)] + ['mode'], 9, 21)
    for r in rows:
        if r['expected_W']:
            curves.setdefault(r['mode'], []).append(
                (r['setting'], r['expected_W'], r['tol_pct'], r['load_ohm']))
    for i in sorted(meas):
        r, m = rows[i], meas[i]
        got = m['P_from_VxI (mean v*i)']
        lo, hi = band_to('minmax', r['expected_W'], r['tol_pct'])
        if r['expected_W']:
            ok, _, _, dev = verdict(got, r['expected_W'], r['tol_pct'])
            graded.append(dict(mode=r['mode'], setting=r['setting'], got=got, ok=ok))
            vd = f"{'PASS' if ok else 'FAIL'} {dev:+.1f}%"
        else:
            vd = 'no spec'
        lines.append((r['mode'], f"{clipw(r['mode'], mw):<{mw}}{g(r['setting']):>4}  {lo:>6.4g} - {hi:<6.4g}{g(r['load_ohm']):>5}"
                     f"{got:>8.1f}  {vd:<12}{m['Vrms']:>7.1f}{m['Irms']:>7.3f}{m['Freq_Hz'] / 1e3:>7.0f}"
                     f"{m['Phase_deg']:>6.1f}"))
    cols = (f"{'mode':<{mw}}{'set':>4}  {'spec W':<15}{'load':>5}{'meas W':>8}  "
            f"{'result':<12}{'Vrms':>7}{'Irms':>7}{'kHz':>7}{'phase':>6}")
    npass = sum(x['ok'] for x in graded)
    missing = len(rows) - len(meas)

    # All layout in inches from the top of a Letter page.
    W, H, M = 8.5, 11.0, 0.6            # page, margin
    ROW, GAP, CHART = 0.23, 0.14, 4.4   # row pitch, extra gap between modes, chart plot height
    pages = []

    def new_page():
        pages.append(plt.figure(figsize=(W, H)))
        return M

    def text(y, s, **kw):
        pages[-1].text(M / W, 1 - y / H, s, family='monospace', va='top', **kw)

    def rule(y, **kw):
        pages[-1].add_artist(Line2D([M / W, 1 - M / W], [1 - y / H] * 2, **kw))

    y = new_page()
    pages[-1].text(M / W, 1 - y / H, f"ESU output test — {model}", fontsize=15, weight='bold', va='top')
    y += 0.34
    text(y, f"S/N {sn}    {datetime.datetime.now():%Y-%m-%d %H:%M}", fontsize=10); y += 0.24
    text(y, f"{npass}/{len(graded)} within tolerance"
         + (f"    ({missing} profile point(s) not measured)" if missing else ""), fontsize=10, weight='bold')
    y += 0.42
    prev = None
    for mode, ln in lines:
        if y + ROW + GAP > H - M:
            y, prev = new_page(), None
        if prev is None:                            # column header, repeated on every page
            text(y, cols, fontsize=9, weight='bold'); y += ROW
            rule(y - 0.05, color='k', lw=0.8); y += 0.04
        elif mode != prev:
            y += GAP
            rule(y - GAP / 2 - 0.04, color='0.7', lw=0.6)
        text(y, ln, fontsize=9); y += ROW
        prev = mode
    if graded:
        # title + x-axis labels need ~1 in around the plot itself
        if y + 0.5 + CHART + 0.6 > H - M:
            y = new_page() - 0.3
        ax = pages[-1].add_axes([0.9 / W, 1 - (y + 0.5 + CHART) / H, (W - 0.9 - M) / W, CHART / H])
        draw_vs_spec(ax, curves, graded)
        ax.set_title("Measured vs spec", fontsize=11, weight='bold')
    with PdfPages(path) as pdf:
        for fig in pages:
            pdf.savefig(fig); plt.close(fig)
    return npass, len(graded)


class _QueueWriter:
    """Line-buffered file object that forwards print() to the GUI log.
    ponytail: exists so every existing diagnostic print (clip warnings, envelope spread,
    coherent-sampling warning) shows up in the wizard instead of a console the exe has none of."""
    def __init__(self, q): self.q, self.buf = q, ''
    def write(self, s):
        self.buf += s
        while '\n' in self.buf:
            line, self.buf = self.buf.split('\n', 1)
            self.q.put(('log', line))
    def flush(self): pass


def wizard():
    """The tech workflow, one window: build or open a machine profile, walk mode x setting
    with fire-detect, grade every point against the profile, re-read what looks wrong.

    Stdlib tkinter/ttk only — no new dependency, ships inside the existing exe."""
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog
    import contextlib, queue, threading, time, types

    S = types.SimpleNamespace(rows=[], meas={}, cursor=None, last=-1, stop=True, thread=None, path='',
                              q=queue.Queue(), style=None, force=False, reaim=False,
                              crefresh=lambda: None, cnames=[])

    root = tk.Tk(); root.title("ESU Calibration Wizard")

    def oops(*_exc):
        """--windowed has no console, so an unhandled callback exception is silence: the tech
        clicks Save, nothing happens, nothing explains why. Put it on screen."""
        import traceback
        messagebox.showerror("Unexpected error", traceback.format_exc())

    root.report_callback_exception = oops
    root.geometry("1000x820")
    S.style = tk.StringVar(value='minmax')
    nb = ttk.Notebook(root); nb.pack(fill='both', expand=True)

    # ================= tab 1: machine profile =================
    pf = ttk.Frame(nb); nb.add(pf, text=' 1. Machine profile ')

    bar = ttk.Frame(pf); bar.pack(fill='x', padx=8, pady=(8, 2))
    ttk.Label(bar, text="Model / label").pack(side='left')
    model = ttk.Entry(bar, width=30); model.pack(side='left', padx=(4, 0))
    l_path = ttk.Label(bar, text="(new profile — not saved yet)", foreground='#666')

    sty = ttk.Frame(pf); sty.pack(fill='x', padx=8, pady=2)
    ttk.Label(sty, text="Spec is written as:").pack(side='left')

    ptv = ttk.Treeview(pf, columns=('mode', 'setting', 'load', 'a', 'b', 'env', 'wire'),
                       show='headings', height=13, selectmode='extended')
    for c, w in (('mode', 110), ('setting', 70), ('load', 70), ('a', 100), ('b', 100),
                 ('env', 80), ('wire', 300)):
        ptv.column(c, width=w, anchor='center')
    ptv.column('wire', anchor='w')
    ptv.heading('mode', text='Mode'); ptv.heading('setting', text='Setting')
    ptv.heading('load', text='Load Ω')
    ptv.heading('env', text='Envelope'); ptv.heading('wire', text='Wiring / leads')
    ptv.pack(fill='both', expand=True, padx=8, pady=6)

    def prender():
        sel = set(ptv.selection())
        ptv.delete(*ptv.get_children())
        mm = S.style.get() == 'minmax'
        ptv.heading('a', text='Min W' if mm else 'Nominal W')
        ptv.heading('b', text='Max W' if mm else '± %')
        l_a.configure(text='Min W' if mm else 'Nominal W')
        l_b.configure(text='Max W' if mm else '± %')
        for i, r in enumerate(S.rows):
            a, b = band_to(S.style.get(), r['expected_W'], r['tol_pct'])
            ptv.insert('', 'end', iid=str(i), values=(r['mode'], f"{g(r['setting'])}",
                       f"{g(r['load_ohm'])}", f"{a:.4g}", f"{b:.4g}",
                       'ENVELOPE' if r.get('envelope') else 'direct', r.get('wiring', '')))
        ptv.selection_set([i for i in sel if i in ptv.get_children()])
        rsync()
        S.crefresh()

    for txt, val in (("min – max   (Ellman)", 'minmax'), ("nominal ± %   (Valleylab)", 'pm')):
        ttk.Radiobutton(sty, text=txt, value=val, variable=S.style,
                        command=prender).pack(side='left', padx=8)

    envf = ttk.Frame(pf); envf.pack(fill='x', padx=8)
    ttk.Label(envf, text="Selected row(s) are:").pack(side='left')

    def set_env(on):
        sel = ptv.selection()
        if not sel:
            return messagebox.showinfo("Envelope", "select the row(s) first")
        for iid in sel:
            S.rows[int(iid)]['envelope'] = on
        prender()

    ttk.Button(envf, text="ENVELOPE  (modulated: blend / coag / fulg)",
               command=lambda: set_env(True)).pack(side='left', padx=6)
    ttk.Button(envf, text="direct  (CW: cut)",
               command=lambda: set_env(False)).pack(side='left')
    ttk.Label(envf, text="— a mode is one or the other; set it once per machine",
              foreground='#666').pack(side='left', padx=10)

    addf = ttk.LabelFrame(pf, text="Add a mode")
    addf.pack(fill='x', padx=8, pady=4)
    ttk.Label(addf, text="Mode").grid(row=0, column=0, padx=4, pady=6)
    e_mode = ttk.Entry(addf, width=14); e_mode.grid(row=0, column=1)
    ttk.Label(addf, text="settings").grid(row=0, column=2, padx=(12, 2))
    e_lo = ttk.Entry(addf, width=5); e_lo.insert(0, '0'); e_lo.grid(row=0, column=3)
    ttk.Label(addf, text="to").grid(row=0, column=4, padx=2)
    e_hi = ttk.Entry(addf, width=5); e_hi.insert(0, '10'); e_hi.grid(row=0, column=5)
    ttk.Label(addf, text="step").grid(row=0, column=6, padx=(12, 2))
    e_st = ttk.Entry(addf, width=5); e_st.insert(0, '1'); e_st.grid(row=0, column=7)
    ttk.Label(addf, text="load Ω").grid(row=0, column=8, padx=(12, 2))
    e_ld = ttk.Entry(addf, width=7); e_ld.insert(0, '500'); e_ld.grid(row=0, column=9)

    def add_mode():
        try:
            pts = setting_range(float(e_lo.get()), float(e_hi.get()), float(e_st.get() or 1))
            ld = float(e_ld.get())
        except ValueError as e:
            return messagebox.showerror("Add mode", f"settings, step and load must be numbers\n{e}")
        name = e_mode.get().strip().lower()
        if not name:
            return messagebox.showerror("Add mode", "name the mode (cut, cutcoag, coag, fulg …)")
        have = {(r['mode'], r['setting']) for r in S.rows}
        for s in pts:
            if (name, s) not in have:
                S.rows.append({'mode': name, 'setting': s, 'load_ohm': ld,
                               'expected_W': 0.0, 'tol_pct': 0.0,
                               'envelope': False, 'wiring': ''})
        S.rows.sort(key=lambda r: (r['mode'], r['setting']))
        S.meas.clear(); S.cursor = None; S.last = -1     # the sort renumbers every row
        prender()

    ttk.Button(addf, text="Add", command=add_mode).grid(row=0, column=10, padx=10)

    setf = ttk.LabelFrame(pf, text="Set the spec for the selected row(s) — a blank field keeps that "
                                   "value ('-' in wiring clears it)")
    setf.pack(fill='x', padx=8, pady=(0, 8))
    l_a = ttk.Label(setf, text="Min W"); l_a.grid(row=0, column=0, padx=4, pady=6)
    e_a = ttk.Entry(setf, width=9); e_a.grid(row=0, column=1)
    l_b = ttk.Label(setf, text="Max W"); l_b.grid(row=0, column=2, padx=(12, 2))
    e_b = ttk.Entry(setf, width=9); e_b.grid(row=0, column=3)
    ttk.Label(setf, text="load Ω").grid(row=0, column=4, padx=(12, 2))
    e_l2 = ttk.Entry(setf, width=7); e_l2.grid(row=0, column=5)
    ttk.Label(setf, text="wiring").grid(row=1, column=0, padx=4, pady=(0, 6))
    e_wir = ttk.Entry(setf, width=74); e_wir.grid(row=1, column=1, columnspan=7, sticky='w')

    def apply_spec():
        sel = ptv.selection()
        if not sel:
            return messagebox.showinfo("Set spec", "select one or more rows first")
        st, a_in, b_in, ld = S.style.get(), e_a.get().strip(), e_b.get().strip(), e_l2.get().strip()
        wir = e_wir.get().strip()
        try:
            [float(x) for x in (a_in, b_in, ld) if x]     # validate before touching any row
        except ValueError:
            return messagebox.showerror("Set spec", "values must be numbers")
        for iid in sel:
            r = S.rows[int(iid)]
            a, b = band_to(st, r['expected_W'], r['tol_pct'])
            r['expected_W'], r['tol_pct'] = band_from(st, a_in or a, b_in or b)
            if ld:
                r['load_ohm'] = float(ld)
            if wir:
                r['wiring'] = '' if wir == '-' else wir     # '-' clears it; blank keeps it
        prender()

    ttk.Button(setf, text="Apply", command=apply_spec).grid(row=0, column=6, padx=10)

    def drop_rows():
        for iid in sorted((int(i) for i in ptv.selection()), reverse=True):
            del S.rows[iid]
        S.meas.clear(); S.cursor = None; S.last = -1
        prender()

    ttk.Button(setf, text="Delete selected", command=drop_rows).grid(row=0, column=7, padx=4)

    def setpath(p):
        S.path = p
        l_path.configure(text=p)
        prefs(profile_dir=os.path.dirname(p))

    def do_open():
        p = filedialog.askopenfilename(parent=root, title="Open machine profile",
                                       initialdir=prefs().get('profile_dir'),
                                       filetypes=[("Machine profile", "*.csv"), ("All files", "*.*")])
        if not p:
            return
        try:
            mdl, rows, sty = load_profile(p)
        except (OSError, KeyError, ValueError) as e:
            return messagebox.showerror("Open", f"not a machine profile:\n{p}\n\n{e}")
        if not rows:
            return messagebox.showerror("Open", f"profile is empty:\n{p}")
        S.rows, S.meas, S.cursor, S.last = rows, {}, None, -1
        S.style.set(sty)                 # Save writes it back in the style it was opened in
        model.delete(0, 'end'); model.insert(0, mdl or os.path.splitext(os.path.basename(p))[0])
        setpath(p)
        prender()

    def do_save():
        if not S.rows:
            return messagebox.showinfo("Save", "nothing to save")
        p = filedialog.asksaveasfilename(
            parent=root, title="Save machine profile", defaultextension='.csv',
            initialdir=os.path.dirname(S.path) if S.path else prefs().get('profile_dir'),
            initialfile=os.path.basename(S.path) if S.path else profile_slug(model.get() or 'machine') + '.csv',
            filetypes=[("Machine profile", "*.csv")])
        if not p:
            return
        try:
            save_profile(p, model.get().strip() or os.path.splitext(os.path.basename(p))[0], S.rows,
                         S.style.get())
        except (OSError, UnicodeError) as e:
            return messagebox.showerror("Save", f"could not write {p}\n\n{e}")
        setpath(p)

    ttk.Button(bar, text="Open…", command=do_open).pack(side='left', padx=(12, 4))
    ttk.Button(bar, text="Save…", command=do_save).pack(side='left')
    l_path.pack(side='left', padx=12)

    # ================= tab 2: run =================
    rf = ttk.Frame(nb); nb.add(rf, text=' 2. Run ')
    f1 = ttk.Frame(rf); f1.pack(fill='x', padx=8, pady=8)
    fields = {}
    for i, (lbl, key, dflt, w) in enumerate((("Unit S/N", 'sn', '', 16), ("Coil turns", 'turns', '3', 5),
                                             ("V-tap mult", 'vmult', '1.0', 5), ("Fire CH", 'fire_ch', '2', 4),
                                             ("Headroom steps", 'headroom', '2', 4))):
        ttk.Label(f1, text=lbl).grid(row=0, column=2 * i, padx=(0 if i == 0 else 12, 4))
        e = ttk.Entry(f1, width=w); e.insert(0, dflt); e.grid(row=0, column=2 * i + 1)
        fields[key] = e
    SCOPES = ('Hantek DSO2C50', 'Hantek 6022BE')
    S.scope = tk.StringVar(value=prefs().get('scope', SCOPES[0]))
    ttk.Label(f1, text="Scope").grid(row=0, column=10, padx=(12, 4))
    sbox = ttk.Combobox(f1, textvariable=S.scope, values=SCOPES, state='readonly', width=16)
    sbox.grid(row=0, column=11)
    sbox.bind('<<ComboboxSelected>>', lambda _e: prefs(scope=S.scope.get()))
    # 6022 only: the DSO2C50 takes its probe ratio from its own CH1 probe menu
    S.hvp = tk.StringVar(value=prefs().get('hvprobe', '1000:1'))
    ttk.Label(f1, text="6022 CH1 probe").grid(row=0, column=12, padx=(12, 4))
    hbox = ttk.Combobox(f1, textvariable=S.hvp, values=list(HV_PROBES_6022), state='readonly', width=7)
    hbox.grid(row=0, column=13)
    hbox.bind('<<ComboboxSelected>>', lambda _e: prefs(hvprobe=S.hvp.get()))

    # Colour, not wording, is what a tech reads from across the bench — the ESU is usually
    # on a different table from the PC. Green = key it, red = let go, blue = do not move.
    PHASE = {'idle':     ('#4a4a4a', "IDLE"),
             'baseline': ('#8a6d00', "BASELINING — DO NOT FIRE"),
             'armed':    ('#12802f', "▶  PRESS THE PEDAL"),
             'capture':  ('#0b4f9e', "■  HOLD IT — CAPTURING"),
             'release':  ('#a51c1c', "✋  RELEASE THE PEDAL"),
             'done':     ('#12802f', "ALL POINTS MEASURED")}
    ban = tk.Frame(rf, bg=PHASE['idle'][0])
    ban.pack(fill='x', padx=8, pady=6)
    b_act = tk.Label(ban, text=PHASE['idle'][1], font=("", 26, "bold"), bg=PHASE['idle'][0], fg='white')
    b_act.pack(pady=(12, 0))
    b_pt = tk.Label(ban, text="— open a profile on tab 1 —", font=("", 40, "bold"),
                    bg=PHASE['idle'][0], fg='white')
    b_pt.pack()
    b_exp = tk.Label(ban, text="", font=("", 15), bg=PHASE['idle'][0], fg='#e8e8e8')
    b_exp.pack()
    b_wir = tk.Label(ban, text="", font=("", 17, "bold"), bg=PHASE['idle'][0], fg='#cfe8ff',
                     wraplength=940, justify='center')
    b_wir.pack(pady=(4, 12))

    def setphase(k):
        bg, txt = PHASE[k]
        for w in (ban, b_act, b_pt, b_exp, b_wir):
            w.configure(bg=bg)
        b_act.configure(text=txt)

    rtv = ttk.Treeview(rf, columns=('mode', 'setting', 'exp', 'meas', 'verdict'),
                       show='headings', height=12, selectmode='extended')
    for c, t, w in (('mode', 'Mode', 120), ('setting', 'Setting', 80), ('exp', 'Expected', 170),
                    ('meas', 'Measured W', 110), ('verdict', 'Verdict', 200)):
        rtv.heading(c, text=t); rtv.column(c, width=w, anchor='center')
    rtv.tag_configure('pass', background='#d8f5d8')
    rtv.tag_configure('fail', background='#f8d8d8')
    rtv.tag_configure('aim', background='#fff3c4')
    rtv.tag_configure('susp', background='#ffe0b2')
    rtv.pack(fill='both', expand=True, padx=8)

    def target():
        return next_target(S.rows, S.meas, S.cursor, S.last)

    def rsync():
        rtv.delete(*rtv.get_children())
        aim = target()
        for i, r in enumerate(S.rows):
            lo, hi = band_to('minmax', r['expected_W'], r['tol_pct'])
            m = S.meas.get(i)
            if m is None:
                w, vd, tag = '', '', ('aim' if i == aim else '')
            else:
                w = m['P_from_VxI (mean v*i)']
                ok, _, _, dev = verdict(w, r['expected_W'], r['tol_pct'])
                spec = bool(r['expected_W'])
                vd = f"{'PASS' if ok else 'FAIL'}  ({dev:+.0f}%)" if spec else 'no spec'
                w, tag = f"{w:.1f}", (('pass' if ok else 'fail') if spec else '')
                # Not detection -- this is the post-mortem. A direct capture whose RMS moved
                # this much across its own window measured one slice of an envelope, so the
                # PASS/FAIL above is meaningless whichever way it fell. Say so instead of
                # colouring it green.
                if modulated_miss(r, m):
                    vd, tag = "⚠ MODULATED — re-read as envelope", 'susp'
                if i == aim:
                    tag = 'aim'
            rtv.insert('', 'end', iid=str(i), values=(r['mode'], g(r['setting']),
                       f"{lo:.4g} – {hi:.4g} W @ {g(r['load_ohm'])}Ω", w, vd), tags=(tag,))
        # Text only — the colour is driven by the pedal phase, so the two never fight.
        if not S.rows:
            b_pt.configure(text="— open a profile on tab 1 —")
            b_exp.configure(text=""); b_wir.configure(text="")
        elif aim is None:
            b_pt.configure(text="ALL POINTS MEASURED")
            b_exp.configure(text="save the results, or select a row and hit ReRead")
            b_wir.configure(text="")
        else:
            r = S.rows[aim]
            lo, hi = band_to('minmax', r['expected_W'], r['tol_pct'])
            meth = 'envelope' if r.get('envelope') else 'direct'
            b_pt.configure(text=f"{r['mode'].upper()}   ·   LEVEL {g(r['setting'])}")
            b_exp.configure(text=f"expect {lo:.4g} – {hi:.4g} W  into {g(r['load_ohm'])} Ω"
                                 f"   ·   {meth} capture")
            # The leads only matter when they CHANGE. Comparing against the row above is what
            # turns a static note into the one thing the tech has to act on right now.
            wir = (r.get('wiring') or '').strip()
            prev = (S.rows[aim - 1].get('wiring') or '').strip() if aim else ''
            chg = bool(wir) and wir != prev
            b_wir.configure(text=(("⚠  CHANGE THE LEADS:  " if chg else "leads:  ") + wir) if wir else "",
                            fg='#ffd24a' if chg else '#cfe8ff')
            rtv.see(str(aim))

    def reread():
        sel = rtv.selection()
        if not sel:
            return messagebox.showinfo("ReRead", "select the row to read again")
        for iid in sel:
            S.meas.pop(int(iid), None)
        S.cursor = int(sel[0])
        S.reaim = True          # re-range the scope for it now, not at the next burst
        rsync()

    def rerun_mode():
        sel = rtv.selection()
        if not sel:
            return messagebox.showinfo("Re-run mode", "select any row of the mode to re-run")
        mode = S.rows[int(sel[0])]['mode']
        idxs = [i for i, r in enumerate(S.rows) if r['mode'] == mode]
        for i in idxs:
            S.meas.pop(i, None)
        S.cursor = idxs[0]
        S.reaim = True
        rsync()

    logbox = tk.Text(rf, height=7, wrap='none', bg='#111', fg='#cfc', font=('Consolas', 11))
    logbox.pack(fill='both', expand=False, padx=8, pady=6)

    def log(line):
        logbox.insert('end', line + '\n'); logbox.see('end')

    def worker(args):
        # ponytail: redirect_stdout is process-global, which is safe only because this is the
        # ONE worker thread and the Tk thread never prints. Two workers would interleave.
        with contextlib.redirect_stdout(_QueueWriter(S.q)):
            scope = depth0 = None
            try:
                if not args.scope6022:
                    scope = connect(args.resource)
                    try: depth0 = scope.query(':ACQuire:POINts?').strip()
                    except Exception: depth0 = None
                    drain(scope)                     # drop any stale reply before :MEASure polling
                    measure_on(scope)
                    scope.write(':TRIGger:SWEep AUTO')

                def aim():
                    i = target()
                    if i is not None:
                        r = S.rows[i]
                        args.mode, args.setpoint, args.load = r['mode'], g(r['setting']), r['load_ohm']
                        args.expect_w = r['expected_W']      # pre-range while the pedal is up
                        args.envelope = bool(r.get('envelope'))    # the PROFILE decides, not the tech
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
                for m, railed in (fire_loop_6022(args, **kw) if args.scope6022
                                  else fire_loop(scope, args, **kw)):
                    i = target()
                    if i is None:
                        print("  no pending point — pick a row and hit ReRead")
                    else:
                        # meas/cursor are also touched by ReRead on the Tk thread. Every op
                        # here is a single atomic dict/attr assignment, so the only possible
                        # loss is a ReRead pressed in the same instant a burst lands -- press
                        # it again. ponytail: a lock buys nothing a second click does not.
                        S.meas[i] = m
                        S.cursor = None
                        S.last = i          # the next aim walks DOWN from here
                    aim()
            except Exception as e:
                print(f"STOPPED: {e}")
            finally:
                S.stop = True
                try: scope.write(f':ACQuire:POINts {depth0}')   # envelope mode left it deep
                except Exception: pass
                try: scope.close()
                except Exception: pass
                S.q.put(('sync',))
                S.q.put(('done',))

    def start():
        if S.thread and S.thread.is_alive():
            return
        if not S.rows:
            return messagebox.showerror("Start", "open or build a machine profile on tab 1 first")
        if getattr(S, 'lthread', None) and S.lthread.is_alive():
            return messagebox.showerror("Start", "the Live tab is using the scope — Stop it first")
        try:
            args = make_parser().parse_args([])      # every default, from the one place
            args.load = S.rows[0]['load_ohm']
            args.turns = int(fields['turns'].get() or 3)
            args.vmult = float(fields['vmult'].get() or 1.0)
            args.fire_ch = int(fields['fire_ch'].get() or 2)
            args.headroom = int(fields['headroom'].get() or 0)
            args.acq = 'NORMal'
            args.scope6022 = S.scope.get() == 'Hantek 6022BE'    # tk vars: read here, not in the thread
            args.hvprobe = HV_PROBES_6022[S.hvp.get()]
        except ValueError:
            return messagebox.showerror("Start", "turns / mult / channel must be numbers")
        S.stop = False
        b_start.state(['disabled']); b_stop.state(['!disabled'])
        S.thread = threading.Thread(target=worker, args=(args,), daemon=True)
        S.thread.start()

    def stop():
        S.stop = True
        setphase('idle')
        log("stopping after the current burst…")

    def force_rearm():
        S.force = True
        log("forcing re-arm…")

    def save_results():
        if not S.meas:
            return messagebox.showinfo("Save", "nothing measured yet")
        sn = (fields['sn'].get().strip() or 'NA').replace(' ', '_')
        name = profile_slug(os.path.splitext(os.path.basename(S.path))[0] if S.path else model.get() or 'machine')
        p = filedialog.asksaveasfilename(
            parent=root, title="Save test results", defaultextension='.pdf',
            initialdir=prefs().get('results_dir'), initialfile=f"{name}_{sn}_results.pdf",
            filetypes=[("PDF report", "*.pdf"), ("CSV data", "*.csv")])
        if not p:
            return
        try:
            if p.lower().endswith('.csv'):
                results_csv(p, sn, model.get(), S.rows, dict(S.meas))
            else:
                results_pdf(p, sn, model.get().strip() or name, S.rows, dict(S.meas))
        except (OSError, UnicodeError) as e:
            return messagebox.showerror("Save", f"could not write {p}\n\n{e}")
        prefs(results_dir=os.path.dirname(p))
        messagebox.showinfo("Saved", p)

    def probe_comp():
        """Probe comp window: live averaged CAL corner, error %, trim to 0 or save the correction.
        The correction goes to esu_meter.CAL_FILE for the selected probe ratio; Run, Live and ESU
        Meter use it."""
        import numpy as np
        import esu_meter as em
        if S.scope.get() != 'Hantek 6022BE':
            return messagebox.showinfo("Probe comp", "Probe comp is for the Hantek 6022BE (pick it in Scope).")
        if (S.thread and S.thread.is_alive()) or (getattr(S, 'lthread', None) and S.lthread.is_alive()):
            return messagebox.showerror("Probe comp", "Stop the run / Live view first.")
        probe = HV_PROBES_6022[S.hvp.get()]
        if probe > 200:
            return messagebox.showerror("Probe comp", f"The CAL square is 2 V: through a {S.hvp.get()} probe that is "
                                        f"{2000 / probe:.0f} mV, too small for the 6022 to see. Use it for 100:1 or x10.")
        w = tk.Toplevel(root); w.title(f"Probe comp — {S.hvp.get()} probe on CH1")
        ttk.Label(w, text="Probe on CH1: tip on the CAL hook, ground clip on CAL ground. Turn the probe's "
                          "trimmer until the corner reads 0% (green). Can't get there? Save the correction.",
                  wraplength=560, justify='left').pack(anchor='w', padx=10, pady=(10, 4))
        big = tk.Label(w, text="starting…", font=('Consolas', 26, 'bold')); big.pack(padx=10)
        sub = tk.Label(w, text="", font=('Segoe UI', 10), fg='#555'); sub.pack(padx=10)
        CW, CH = 560, 220
        cv = tk.Canvas(w, width=CW, height=CH, bg='white', highlightthickness=1, highlightbackground='#ccc')
        cv.pack(padx=10, pady=6)
        saved = tk.Label(w, text="", font=('Segoe UI', 10)); saved.pack(padx=10)
        bar = ttk.Frame(w); bar.pack(fill='x', padx=10, pady=(4, 10))
        st = dict(stop=False, last=None)
        q2 = queue.Queue()

        def show_saved():
            k = em.vcal(probe)
            saved.configure(text=f"Correction in use for {S.hvp.get()}: x{k:.3f}" + ("  (none)" if k == 1.0 else ""))

        def ypix(f):                              # fraction of step -> pixel; +-30% visible
            return CH / 2 - f / 0.30 * (CH / 2 - 10)

        def draw(r):
            cv.delete('all')
            for f, col in ((0.02, '#bfe3c6'), (-0.02, '#bfe3c6'), (0, '#888')):
                cv.create_line(0, ypix(f), CW, ypix(f), fill=col, dash=() if f == 0 else (3, 3))
            n = min(len(r['shape']), int(500e-6 * CAL_FS))     # first 500 us after the edge
            pts = []
            for i in range(n):
                pts += [i * (CW - 20) / max(1, n - 1) + 10, ypix(float(np.clip(r['shape'][i], -0.3, 0.3)))]
            cv.create_line(*pts, fill='#0b4f9e', width=2)
            cv.create_text(12, 12, anchor='w', text="0–500 µs after the CAL edge", fill='#555')

        def poll():
            try:
                while True:
                    kind, x = q2.get_nowait()
                    if kind == 'err':
                        big.configure(text="—", fg='#a51c1c'); sub.configure(text=x)
                    elif kind == 'clip':
                        big.configure(text="CLIPPED", fg='#a51c1c'); sub.configure(text=x)
                    else:
                        st['last'] = x
                        ok = abs(x['err']) <= 0.02
                        big.configure(text=f"corner {x['err']:+.1%}", fg='#12802f' if ok else '#a51c1c')
                        vs = x['step']
                        sub.configure(text=f"{'over' if x['err'] > 0 else 'under'}compensated -> correction x{x['k']:.3f}"
                                           f"     DC step {vs:.2f} V (CAL is ~2 V"
                                           + ("" if 1.6 <= vs <= 2.4 else " — check the probe is on CAL and the ratio") + ")")
                        draw(x)
            except queue.Empty:
                pass
            if not st['stop']:
                w.after(200, poll)

        def worker():
            sc = None
            try:
                sc = em.Scope(lambda m: q2.put(('err', m)))
                s6 = sc.s
                s6.set_calibration_frequency(CAL_HZ)
                s6.set_num_channels(2); s6.set_sample_rate(CAL_RATE_ID)
                s6.set_ch1_voltage_range(10); s6.set_ch2_voltage_range(10)   # +-0.5 V: 20 mVpp at 100:1
                per = int(CAL_FS / CAL_HZ)
                s6.read_data(20000, raw=True, timeout=3000)
                while not st['stop']:
                    c1, _ = s6.read_data(100 * per, raw=True, timeout=5000)
                    raw = np.frombuffer(c1, np.uint8)
                    if np.mean((raw <= 1) | (raw >= 254)) > 0.001:
                        q2.put(('clip', "over the +-0.5 V range: is the probe set to its divide position?"))
                        continue
                    r = comp_error(sc.volts(raw, 10, 1) * probe)
                    q2.put(('data', r) if r else ('err', "no square wave on CH1 — is the probe on the CAL hook?"))
            except Exception as e:
                q2.put(('err', str(e)))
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
            show_saved(); log(f"6022 V correction for {S.hvp.get()} probe saved: x{r['k']:.3f} (corner {r['err']:+.1%})")

        def clear():
            em.save_vcal(probe, 1.0, "cleared: probe trimmed flat on CAL")
            show_saved(); log(f"6022 V correction for {S.hvp.get()} probe cleared (x1.000)")

        def close():
            st['stop'] = True
            w.after(400, w.destroy)

        ttk.Button(bar, text="Save as correction", command=save).pack(side='left')
        ttk.Button(bar, text="Clear correction (trimmed flat)", command=clear).pack(side='left', padx=6)
        ttk.Button(bar, text="Close", command=close).pack(side='right')
        w.protocol('WM_DELETE_WINDOW', close)
        show_saved()
        S.thread = threading.Thread(target=worker, daemon=True)   # blocks Start / Live while open
        S.thread.start()
        poll()

    btns = ttk.Frame(rf); btns.pack(fill='x', padx=8, pady=(0, 8))
    b_start = ttk.Button(btns, text="Start (arm fire-detect)", command=start); b_start.pack(side='left')
    b_stop = ttk.Button(btns, text="Stop", command=stop); b_stop.pack(side='left', padx=6)
    b_stop.state(['disabled'])
    ttk.Button(btns, text="ReRead selected", command=reread).pack(side='left', padx=(20, 6))
    ttk.Button(btns, text="Re-run whole mode", command=rerun_mode).pack(side='left')
    ttk.Button(btns, text="Force re-arm", command=force_rearm).pack(side='left', padx=6)
    ttk.Button(btns, text="Save results…", command=save_results).pack(side='right')
    ttk.Button(btns, text="Probe comp…", command=probe_comp).pack(side='right', padx=6)

    # ================= tab 3: load convert =================
    cf = ttk.Frame(nb); nb.add(cf, text=' 3. Load convert ')
    ttk.Label(cf, text="Restate a spec written for an oddball load at a load your bank can build. "
                       "Source = the profile open on tab 1.", wraplength=960,
              justify='left').pack(anchor='w', padx=8, pady=(8, 0))
    c_src = ttk.Label(cf, text="(no profile open)", foreground='#666')
    c_src.pack(anchor='w', padx=8)

    mid = ttk.Frame(cf); mid.pack(fill='x', padx=8, pady=6)
    ttk.Label(mid, text="Mode(s) to convert").grid(row=0, column=0, sticky='w')
    c_modes = tk.Listbox(mid, selectmode='extended', height=6, exportselection=False, width=26)
    c_modes.grid(row=1, column=0, rowspan=6, sticky='nw', padx=(0, 18))
    ttk.Label(mid, text="Convert to Ω").grid(row=0, column=1, sticky='w', padx=(0, 4))
    c_r = ttk.Entry(mid, width=8); c_r.grid(row=0, column=2, sticky='w')
    S.cmodel = tk.StringVar(value='regulated')
    for i, (k, lbl, _) in enumerate(LOAD_MODELS):
        ttk.Radiobutton(mid, text=lbl, value=k, variable=S.cmodel,
                        command=lambda: crender()).grid(row=1 + i, column=1, columnspan=3, sticky='w')
    ttk.Label(mid, text="R:W points").grid(row=len(LOAD_MODELS) + 1, column=1, sticky='w', padx=(20, 4))
    c_curve = ttk.Entry(mid, width=44)
    c_curve.grid(row=len(LOAD_MODELS) + 1, column=2, columnspan=2, sticky='w')

    c_note = ttk.Label(cf, text="", wraplength=960, justify='left')
    c_note.pack(anchor='w', padx=8)
    c_warn = ttk.Label(cf, text="", wraplength=960, justify='left', foreground='#a51c1c')
    c_warn.pack(anchor='w', padx=8)

    ctv = ttk.Treeview(cf, columns=('mode', 'setting', 'before', 'after', 'f'),
                       show='headings', height=11)
    for c, t, w in (('mode', 'Mode', 110), ('setting', 'Setting', 70),
                    ('before', 'Spec as written', 210), ('after', 'Restated', 210), ('f', '×', 70)):
        ctv.heading(c, text=t); ctv.column(c, width=w, anchor='center')
    ctv.pack(fill='both', expand=True, padx=8, pady=6)

    def cpicked():
        """Selected mode names. Read from the parallel list, never split out of the label --
        a mode name is free text and may contain spaces."""
        return [S.cnames[i] for i in c_modes.curselection() if i < len(S.cnames)]

    def crefresh():
        """Mode list + source label follow whatever tab 1 has open."""
        keep = set(cpicked())
        c_modes.delete(0, 'end')
        loads = {}
        for r in S.rows:
            loads.setdefault(r['mode'], set()).add(r['load_ohm'])
        S.cnames = [m for m, _ in sorted(loads.items())]
        for i, m in enumerate(S.cnames):
            c_modes.insert('end', f"{m}   ({', '.join(f'{g(x)}Ω' for x in sorted(loads[m]))})")
            if m in keep:
                c_modes.selection_set(i)
        c_src.configure(text=(S.path or "(unsaved profile on tab 1)") if S.rows else "(no profile open)")
        crender()

    def crender():
        ctv.delete(*ctv.get_children())
        c_warn.configure(text="")
        picked = cpicked()
        model = S.cmodel.get()
        c_note.configure(text=next(d for k, _, d in LOAD_MODELS if k == model))
        if not picked or not c_r.get().strip():
            return
        try:
            target = float(c_r.get())
            curve = parse_curve(c_curve.get()) if model == 'curve' else None
            rows = convert_rows(S.rows, picked, target, model, curve)
        except (ValueError, ZeroDivisionError, KeyError) as e:
            return c_warn.configure(text=str(e))
        # Show what EVERY model says, so the size of the assumption is on screen next to the answer.
        srcs = sorted({r['load_ohm'] for r in S.rows
                       if r['mode'] in set(picked) and r['load_ohm'] != target})
        spread, worst = [], 1.0
        for rs in srcs:
            fs = {k: load_factor(k, rs, target) for k, _, _ in LOAD_MODELS if k != 'curve'}
            spread.append(f"{g(rs)}Ω→{g(target)}Ω: " + " · ".join(f"{k} ×{v:.3f}" for k, v in fs.items()))
            worst = max(worst, max(fs.values()) / min(fs.values()))
        if not spread:
            return c_warn.configure(text="")
        msg = "every model at this load — " + "   |   ".join(spread)
        if worst > 1.05:
            msg += (f"\nThe models disagree by {100 * (worst - 1):.0f}%, which is more than any "
                    "tolerance you are grading against. Read the manual's power-vs-load diagram "
                    "for this mode and use 'curve', or measure one setting at both loads on a "
                    "known-good unit — do not guess.")
        c_warn.configure(text=msg)
        for i, (a, b) in enumerate(zip(S.rows, rows)):
            if a['load_ohm'] == b['load_ohm'] and a['expected_W'] == b['expected_W']:
                continue
            la, ha = band_to('minmax', a['expected_W'], a['tol_pct'])
            lb, hb = band_to('minmax', b['expected_W'], b['tol_pct'])
            ctv.insert('', 'end', values=(
                b['mode'], g(b['setting']), f"{la:.4g} – {ha:.4g} W @ {g(a['load_ohm'])}Ω",
                f"{lb:.4g} – {hb:.4g} W @ {g(b['load_ohm'])}Ω",
                f"{(b['expected_W'] / a['expected_W']) if a['expected_W'] else 1:.3f}"))

    def cwrite():
        picked = cpicked()
        if not S.rows or not picked:
            return messagebox.showinfo("Convert", "open a profile on tab 1 and pick the mode(s)")
        mdl = S.cmodel.get()
        try:
            target = float(c_r.get())
            curve = parse_curve(c_curve.get()) if mdl == 'curve' else None
            rows = convert_rows(S.rows, picked, target, mdl, curve)
        except (ValueError, ZeroDivisionError) as e:
            return messagebox.showerror("Convert", str(e))
        base = os.path.splitext(os.path.basename(S.path))[0] if S.path else (model.get() or 'machine')
        p = filedialog.asksaveasfilename(
            parent=root, title="Write converted profile", defaultextension='.csv',
            initialdir=os.path.dirname(S.path) if S.path else prefs().get('profile_dir'),
            initialfile=f"{profile_slug(base)}-{g(target)}ohm.csv",
            filetypes=[("Machine profile", "*.csv")])
        if not p:
            return
        # The note rides in the model column, so every report off this profile says it is derived.
        note = (f"{model.get().strip() or base} [{'+'.join(picked)} spec restated at "
                f"{g(target)} ohm, {mdl} model]")
        try:
            save_profile(p, note, rows, S.style.get())
        except (OSError, UnicodeError) as e:
            return messagebox.showerror("Convert", f"could not write {p}\n\n{e}")
        if messagebox.askyesno("Converted", f"{p}\n\nOpen it on tab 1 now?"):
            S.rows, S.meas, S.cursor, S.last = rows, {}, None, -1
            model.delete(0, 'end'); model.insert(0, note)
            setpath(p)
            prender()
            nb.select(pf)

    c_modes.bind('<<ListboxSelect>>', lambda e: crender())
    c_r.bind('<KeyRelease>', lambda e: crender())
    c_curve.bind('<KeyRelease>', lambda e: crender())
    ttk.Button(cf, text="Write converted profile…", command=cwrite).pack(anchor='e', padx=8, pady=(0, 8))
    S.crefresh = crefresh

    # ================= tab 4: live =================
    # A plotter, not a test: watts over time while the tech turns the knob. Nothing is graded
    # into the results. Same reading as `python esu_live.py`.
    lf = ttk.Frame(nb); nb.add(lf, text=' 4. Live ')
    S.lstop, S.lthread, S.lw = True, None, []
    lbar = ttk.Frame(lf); lbar.pack(fill='x', padx=8, pady=8)
    ttk.Label(lbar, text="Band (W, optional)  min").pack(side='left')
    l_lo = ttk.Entry(lbar, width=7); l_lo.pack(side='left', padx=4)
    ttk.Label(lbar, text="max").pack(side='left')
    l_hi = ttk.Entry(lbar, width=7); l_hi.pack(side='left', padx=4)
    ttk.Label(lbar, text="   Coil turns come from tab 2.   ~3 s per reading.").pack(side='left')
    l_txt = tk.Label(lf, text="press Start, then key the ESU", font=("", 30, "bold"), fg='#4a4a4a')
    l_txt.pack(pady=(4, 0))
    l_sub = tk.Label(lf, text="", font=("", 13)); l_sub.pack()
    LW, LH = 960, 440
    l_cv = tk.Canvas(lf, width=LW, height=LH, bg='#101418', highlightthickness=0)
    l_cv.pack(padx=8, pady=8)

    def lband():
        try:
            lo, hi = float(l_lo.get()), float(l_hi.get())
            return (min(lo, hi), max(lo, hi))
        except ValueError:
            return None

    def ldraw():
        band = lband()
        top, xy = plot_points(S.lw, LW, LH, band)
        l_cv.delete('all')
        for k in range(6):                                   # gridlines, 0 .. top
            y = LH - 40 - (LH - 80) * k / 5
            l_cv.create_line(40, y, LW - 8, y, fill='#2a3038')
            l_cv.create_text(34, y, text=f"{top * k / 5:.3g}", fill='#8a96a3', anchor='e')
        l_cv.create_text(40, 14, text="W", fill='#8a96a3', anchor='w')
        for b in (band or ()):
            y = LH - 40 - (LH - 80) * b / top
            l_cv.create_line(40, y, LW - 8, y, fill='#3fb950', dash=(6, 4))
        if len(xy) >= 4:
            l_cv.create_line(*xy, fill='#ffd24a', width=2)
        if xy:
            l_cv.create_oval(xy[-2] - 4, xy[-1] - 4, xy[-2] + 4, xy[-1] + 4, fill='#ffd24a', outline='')

    def lshow(r):
        S.lw = (S.lw + [r['w'] if r['on'] else None])[-120:]    # ~6 minutes at ~3 s a reading
        if r['on']:
            arrow = {'UP': '▲ ', 'DOWN': '▼ ', 'same': '= '}.get(r['trend'], '')
            col = {'LOW': '#c0392b', 'HIGH': '#c0392b', 'OK': '#12802f'}.get(r['grade'], '#0b4f9e')
            l_txt.configure(text=f"{arrow}{r['w']:.2f} W   {r['grade']}", fg=col)
            l_sub.configure(text=f"{r['vrms']:.1f} Vrms   {r['irms']:.3f} A   {r['ohm']:.0f} Ω"
                                 + ("   RAILED, re-ranging" if r['railed'] else ""))
        else:
            l_txt.configure(text="no output", fg='#4a4a4a')
            l_sub.configure(text=f"CH1 {r['vpp']:.3g} Vpp at {r['vs']:g} V/div   "
                                 f"CH2 {r['ipp']:.3g} Vpp at {r['is']:g} V/div")
        ldraw()

    def lworker(turns):
        scope = None
        try:
            if S.l6022:
                import esu_meter as em
                scope, st = em.Scope(print), {'g': {1: 1, 2: 1}, 'last': None, 'probe': S.lprobe * em.vcal(S.lprobe)}
                while not S.lstop:
                    S.q.put(('live', live_read_6022(scope, st, turns, S.lb)))
                    time.sleep(0.3)              # ~3 frames/s: readable, and the trend history spans ~40 s
                return
            scope = connect(None)
            st = live_setup(scope)
            while not S.lstop:
                S.q.put(('live', live_read(scope, st, turns, S.lb)))
        except Exception as exc:
            S.q.put(('liveerr', f"{type(exc).__name__}: {exc}"))
        finally:
            with contextlib.suppress(Exception):
                scope.close()
            S.q.put(('livedone',))

    def lstart():
        S.l6022 = S.scope.get() == 'Hantek 6022BE'     # tk var: read here, not in the thread
        S.lprobe = HV_PROBES_6022[S.hvp.get()]
        if S.thread and S.thread.is_alive():
            return messagebox.showerror("Live", "the Run tab is using the scope — Stop it first")
        if S.lthread and S.lthread.is_alive():
            return
        try:
            turns = int(fields['turns'].get() or 3)
        except ValueError:
            return messagebox.showerror("Live", "coil turns on tab 2 must be a number")
        S.lstop, S.lw, S.lb = False, [], lband()
        l_start.state(['disabled']); l_stop.state(['!disabled'])
        l_txt.configure(text="connecting…", fg='#4a4a4a')
        S.lthread = threading.Thread(target=lworker, args=(turns,), daemon=True)
        S.lthread.start()

    def lstop():
        S.lstop = True
        l_txt.configure(text="stopping…", fg='#4a4a4a')

    for w_ in (l_lo, l_hi):
        w_.bind('<KeyRelease>', lambda e: (setattr(S, 'lb', lband()), ldraw()))
    lbtn = ttk.Frame(lf); lbtn.pack(fill='x', padx=8, pady=(0, 8))
    l_start = ttk.Button(lbtn, text="Start live view", command=lstart); l_start.pack(side='left')
    l_stop = ttk.Button(lbtn, text="Stop", command=lstop); l_stop.pack(side='left', padx=6)
    l_stop.state(['disabled'])
    S.lb = None
    ldraw()

    def pump():
        try:
            while True:
                msg = S.q.get_nowait()
                if msg[0] == 'log': log(msg[1])
                elif msg[0] == 'sync': rsync()
                elif msg[0] == 'phase': setphase(msg[1])
                elif msg[0] == 'live': lshow(msg[1])
                elif msg[0] == 'liveerr': messagebox.showerror("Live", msg[1])
                elif msg[0] == 'livedone':
                    l_start.state(['!disabled']); l_stop.state(['disabled'])
                    l_txt.configure(text="stopped", fg='#4a4a4a')
                elif msg[0] == 'done':
                    b_start.state(['!disabled']); b_stop.state(['disabled'])
                    setphase('idle'); log("— stopped —")
        except queue.Empty:
            pass
        root.after(120, pump)

    prender()
    root.after(120, pump)
    root.mainloop()
    S.stop = True


def calcheck(resource=None):
    """Diagnostic: confirm HRES/BWLimit actually applied, and report per-channel noise stats."""
    import numpy as np
    scope = connect(resource)

    def q(cmd):
        try:
            return scope.query(cmd).strip()
        except Exception as e:
            return f'<{type(e).__name__}>'

    chans, dt = capture(scope)                        # sets HRES + BWLimit, then reads
    print("acquisition settings the scope reports back:")
    print("  :ACQuire:TYPE?     =", q(':ACQuire:TYPE?'), " (want HRES)")
    print("  :ACQuire:COUNt?    =", q(':ACQuire:COUNt?'))
    print("  :ACQuire:POINts?   =", q(':ACQuire:POINts?'), " (small = fast USB transfer; deep memory is slow)")
    print("  :ACQuire:SRATe?    =", q(':ACQuire:SRATe?'))
    for ch in (1, 2):
        print(f"  CH{ch}: BWLimit={q(f':CHANnel{ch}:BWLimit?')} SCALe={q(f':CHANnel{ch}:SCALe?')} "
              f"OFFSet={q(f':CHANnel{ch}:OFFSet?')}")
    print("captured (scope volts, before probe ratio / coil):")
    for ch, v in chans.items():
        print(f"  CH{ch}: mean={np.mean(v):+.4f}V  std(noise)={np.std(v):.4f}V  "
              f"Vpp={np.ptp(v):.4f}V  ~codes_pp={np.ptp(v) / (float(q(f':CHANnel{ch}:SCALe?')) / CODES_PER_DIV):.1f}")
    fs = scope_meas(scope, 'FREQuency')
    import numpy as np
    print(f"frequency: scope :MEASure counter = {fs}  vs computed from CH1 = {dom_freq(chans[1], dt):.0f} Hz"
          if fs else f"frequency: scope counter timed out; computed from CH1 = {dom_freq(chans[1], dt):.0f} Hz")
    print(f"dt={dt}s/sample. mean = DC offset, std = noise. If :ACQuire:TYPE? is NOT HRES, the firmware rejected it.")
    scope.close()


def list_resources():
    import pyvisa
    try:
        rm = pyvisa.ResourceManager()
    except Exception:
        rm = pyvisa.ResourceManager('@py')
    res = rm.list_resources()
    if not res:
        print("Nothing found. Scope in Computer/USBTMC mode? WinUSB bound via Zadig?")
        return
    for r in res:
        try:
            with rm.open_resource(r) as inst:
                inst.timeout = 3000
                print(f"{r}  ->  {inst.query('*IDN?').strip()}")
        except Exception as e:
            print(f"{r}  ->  (no IDN: {e})")


def probe(resource=None):
    """Dump the multi-packet structure of PRIVate:WAVeform:DATA:ALL? to diagnose reassembly."""
    scope = connect(resource)
    scope.timeout = 10000
    print("ACQuire:POINts? =", scope.query(':ACQuire:POINts?').strip())
    scope.write(':STOP')
    print("-- packet dump --")
    total = None; k = 0
    while k < 30:
        scope.write('PRIVate:WAVeform:DATA:ALL?')
        raw = bytes(scope.read_raw())
        if raw[:2] != b'#9':
            print(f"pkt{k}: BAD header {raw[:16]!r}"); break
        plen = int(raw[2:11]); total = int(raw[11:20]); off = int(raw[20:29])
        payload_len = len(raw) - (128 if off == 0 else 29)
        print(f"pkt{k}: rawlen={len(raw)} plen={plen} total={total} off={off} "
              f"payloadlen={payload_len} end={off + payload_len} head14={raw[:14]!r}")
        k += 1
        if off + payload_len >= total:
            break
    scope.write(':RUN')
    scope.close()


def demo():
    """Self-check: 100 Vrms sine across 500 ohm = 20 W; all three power methods agree."""
    import numpy as np
    t = np.linspace(0, 1e-3, 20000, endpoint=False)
    V = 100 * np.sqrt(2) * np.sin(2 * np.pi * 4000 * t)   # 100 Vrms, 4 kHz
    I = V / 500.0                                          # resistive 500 ohm
    m = metrics(V, I, 500, t[1] - t[0])
    for key in ('P_from_V (Vrms^2/R)', 'P_from_I (Irms^2*R)', 'P_from_VxI (mean v*i)'):
        assert abs(m[key] - 20) < 0.1, (key, m[key])
    assert abs(m['Freq_Hz'] - 4000) < 20, m['Freq_Hz']
    assert abs(m['Vrms'] - 100) < 0.1
    # --vmult scales V, so Vrms^2/R scales by vmult^2 (probe 1/3 the load -> vmult 3 -> 9x)
    assert abs(metrics(V * 3, I, 500, t[1] - t[0])['P_from_V (Vrms^2/R)']
               - 9 * metrics(V, I, 500, t[1] - t[0])['P_from_V (Vrms^2/R)']) < 1e-6
    # clip_state: a clean sine must NOT read as railed; a flat-topped one must.
    # 1 V/div, offset 0 -> the ADC rails at ADC_RAIL/CODES_PER_DIV = 5.08 V.
    clean = 4.0 * np.sin(2 * np.pi * 4000 * t)                    # peak 100 codes = the screen edge
    top, railed = clip_state(clean, 1.0, 0.0)
    assert railed == 0.0 and abs(top - 100) < 1, (top, railed)
    over = 5.0 * np.sin(2 * np.pi * 4000 * t)                     # past the screen, still under the rail
    top, railed = clip_state(over, 1.0, 0.0)
    assert railed == 0.0 and top > 4 * CODES_PER_DIV, (top, railed)   # valid data, only LOOKS clipped
    sat = np.clip(8.0 * np.sin(2 * np.pi * 4000 * t), -5.08, 5.08)    # genuinely flat-topped
    top, railed = clip_state(sat, 1.0, 0.0)
    assert railed > 0.3, railed
    # and the failure this exists to catch: a saturated capture under-reports power
    assert np.sqrt(np.mean(sat**2)) < 0.95 * np.sqrt(np.mean((8.0 * np.sin(2 * np.pi * 4000 * t))**2))
    # identify(): the OEM bands overlap, so a reading often maps to SEVERAL settings.
    B = {'fulg': [(0,0,4),(1,0,4),(2,6,8),(3,7,11),(4,17,25),(5,21,31),(6,25,37)]}
    assert identify(B, 'fulg', 18.34)[0] == [4]              # unambiguous
    assert identify(B, 'fulg', 28.62)[0] == [5, 6]           # overlap -- must NOT claim one
    assert identify(B, 'fulg', 10.84)[0] == [3]
    # 11.05 W is 0.05 W past setting 3's edge -- scatter, NOT a fault. Must not fail a good unit.
    assert identify(B, 'fulg', 11.05)[0] == [3] and 'scatter' in identify(B, 'fulg', 11.05)[1]
    assert identify(B, 'fulg', 99.0)[0] == [] and 'NO setting' in identify(B, 'fulg', 99.0)[1]
    assert identify(B, 'fulg', 14.0)[0] == []                # a real 3 W gap stays unmatched
    assert identify(B, 'cut', 10)[0] is None                 # mode absent from this table
    # a band round-trips exactly through the expected_W/tol_pct form the ref CSV stores
    b_lo, b_hi = 17, 25                       # named so they cannot shadow the demo's t/V/I
    b_exp = (b_lo + b_hi) / 2
    b_tol = 100.0 * (b_hi - b_lo) / (b_hi + b_lo)
    assert abs(b_exp * (1 - b_tol/100) - b_lo) < 1e-9 and abs(b_exp * (1 + b_tol/100) - b_hi) < 1e-9
    # _snap125 must round UP to the next 1-2-5 gear so the chosen range never clips the signal
    assert _snap125(0.1, 1e-3, 1e5) == 0.1 and _snap125(0.11, 1e-3, 1e5) == 0.2
    assert _snap125(3, 1e-3, 1e5) == 5 and _snap125(0.03, 1e-3, 1e5) == 0.05
    assert _snap125(1e-6, 1e-3, 1e5) == 1e-3 and _snap125(1e9, 1e-3, 1e5) == 1e5  # clamped
    assert _snap125(0.76, 1e-9, 50, up=False) == 1 and _snap125(0.6, 1e-9, 50, up=False) == 0.5  # nearest gear
    # frequency at a FRACTIONAL FFT bin (like 471 kHz in a 32 µs window) — interp must beat the ~31 kHz bin grid
    t2 = np.linspace(0, 32e-6, 4000, endpoint=False)
    f_est = dom_freq(np.sin(2 * np.pi * 471000 * t2), t2[1] - t2[0])
    assert abs(f_est - 471000) < 3000, f_est   # raw bin-picker would land on 500 kHz (29 kHz off)
    assert metrics(V, I, 500, t[1] - t[0], freq=472000)['Freq_Hz'] == 472000  # scope-supplied freq used verbatim
    # --session name joining, and the pass/fail band the comparison grades on
    assert session_name(['ellman', '1234', 'cut']) == 'ellman_1234_cut'
    assert session_name([]) == 'session' and session_name(['a/b c']) == 'a_b_c'
    assert verdict(76.4, 88, 20)[0] and verdict(105.1, 120, 20)[0]     # both real CUT points pass
    assert not verdict(69, 88, 20)[0] and not verdict(107, 88, 20)[0]  # just outside either edge
    assert verdict(70.4, 88, 20)[0] and verdict(105.6, 88, 20)[0]      # edges are inclusive
    # named session: a redo replaces in place and keeps sweep order; bare session keeps both
    rows, idx = [], {}
    for s, w in (('100', 106.1), ('70', 12.3), ('50', 74.6), ('70', 89.6)):
        upsert(rows, idx, ('cut', s), ['cut', s, w], True)
    assert [r[1] for r in rows] == ['100', '70', '50'], rows      # no duplicate, order preserved
    assert rows[1][2] == 89.6                                     # the redo won
    rows, idx = [], {}
    for s, w in (('70', 12.3), ('70', 89.6)):
        upsert(rows, idx, ('cut', s), ['cut', s, w], False)
    assert len(rows) == 2                                         # bare --session keeps both
    # long-window mean(v*i) recovers TRUE average power on modulated modes AND on CW, from
    # ordinary decimated samples -- no peak detect (fw 1.0.8 ignores :ACQuire:TYPE PEAK).
    import math
    fc, R, dtc = 3999533.0, 500.0, 1 / 400e6          # off-integer carrier, like the real unit
    tc = np.arange(0, 80e-3, dtc)
    Cs = math.tan(math.radians(13)) / (2 * math.pi * fc * R)
    for envf in (np.ones_like(tc),                                       # cut (CW)
                 np.abs(np.sin(2 * np.pi * 120 * tc)),                   # blend, full-wave
                 np.clip(np.sin(2 * np.pi * 60 * tc), 0, None)):         # coag, half-wave
        Vm = 300 * np.sqrt(2) * envf * np.sin(2 * np.pi * fc * tc)
        Im = Vm / R + Cs * np.gradient(Vm, dtc)
        dec = int(round((1 / 50e3) / dtc))            # slow window -> ~50 kSa/s, carrier aliased
        assert abs(np.mean(Vm[::dec] * Im[::dec]) / np.mean(Vm * Im) - 1) < 0.03
    # thirds-of-one-record must reproduce what 3 separate captures reported, and a record
    # SHORTER than the modulation period must still be flagged. This is the check that the
    # envelope speed-up did not quietly trade accuracy for wall-clock.
    # 3.9e6 / 50e3 = EXACTLY 78, which makes every sample land at the same carrier phase and
    # the product average to zero -- the coherent-sampling trap this code warns about. Use a
    # carrier that is not a whole multiple of the sample rate, as a real machine never is.
    fenv, Rr, fcar = 120.0, 500.0, 3913700.0
    # 10K memory (a 200 ms record) is the DEFAULT: every extra sample is more time the ESU is
    # keyed and the heatsink is drifting. 200 ms is not an arbitrary choice -- it is exactly 12
    # mains periods at 60 Hz AND 10 at 50 Hz, so a mains-locked envelope fits a WHOLE number of
    # periods either way and there is no partial-period error. 120 ms is 7.2 periods at 60 Hz
    # and reads ~1.5% high on half-wave coag; that is the failure this pins down.
    for shape, ef in (('full-wave blend', 120.0), ('half-wave coag', 60.0)):
        truth = None
        for dur in (4.0, 800e-3, 400e-3, 200e-3):          # 4 s = the reference answer
            tl = np.arange(0, dur, 1 / 50e3)
            env = (np.abs(np.sin(2 * np.pi * 0.5 * ef * tl * 2)) if ef == 120.0
                   else np.clip(np.sin(2 * np.pi * ef * tl), 0, None))
            Vl = 300 * np.sqrt(2) * env * np.sin(2 * np.pi * fcar * tl)
            Il = Vl / Rr
            P = float(np.mean(Vl * Il))
            if truth is None:
                truth = P
                continue
            assert abs(P / truth - 1) < 0.02, (shape, dur, P, truth)
            n3 = len(Vl) // 3
            thirds = np.array([np.mean(Vl[i*n3:(i+1)*n3] * Il[i*n3:(i+1)*n3]) for i in range(3)])
            assert thirds.std() / thirds.mean() < 0.02, (shape, dur, thirds)
        # and the length that does NOT fit whole periods must be visibly worse
        tb = np.arange(0, 120e-3, 1 / 50e3)
        envb = (np.abs(np.sin(2 * np.pi * ef * tb)) if ef == 120.0
                else np.clip(np.sin(2 * np.pi * ef * tb), 0, None))
        Vb = 300 * np.sqrt(2) * envb * np.sin(2 * np.pi * fcar * tb)
        n3 = len(Vb) // 3
        tb3 = np.array([np.mean(Vb[i*n3:(i+1)*n3] ** 2 / Rr) for i in range(3)])
        if ef == 60.0:
            assert tb3.std() / tb3.mean() > 0.05, tb3     # 120 ms half-wave: thirds disagree
    ts = np.arange(0, 8e-3, 1 / 50e3)                      # 8 ms: SHORTER than one envelope period
    Vs = 300 * np.sqrt(2) * np.abs(np.sin(2 * np.pi * fenv * ts)) * np.sin(2 * np.pi * fcar * ts)
    Is = Vs / Rr
    m3 = len(Vs) // 3
    sh = np.array([np.mean(Vs[i*m3:(i+1)*m3] * Is[i*m3:(i+1)*m3]) for i in range(3)])
    assert sh.std() / abs(sh.mean()) > 0.05, sh            # too-short window MUST trip the warning
    # and the failure the old peak-detect math produced on CW: exactly HALF
    Vm = 300 * np.sqrt(2) * np.sin(2 * np.pi * fc * tc); Im = Vm / R
    dec = int(round((1 / 50e3) / dtc))
    half = np.mean(np.abs(Vm[::dec]) * np.abs(Im[::dec])) / 2
    assert abs(half / np.mean(Vm * Im) - 0.5) < 0.02, half   # the 50% underread, reproduced
    # ---- pre-ranging from expected watts: the ranging that never happens is the fastest ----
    # Ellman cut ~50 W into 500 ohm, 3 turns through the Pearson, 1000:1 probe reported by the
    # scope so vmult=1. Peak should land near 3 of 8 divisions on both channels.
    v1, v2 = predict_vdiv(50, 500, 3, 1.0, crest=1.41)         # cut is CW: crest = sqrt(2)
    assert 2.0 <= 1.41 * math.sqrt(50 * 500) / v1 <= 4.0, (v1, 1.41 * math.sqrt(50 * 500) / v1)
    assert 2.0 <= 1.41 * math.sqrt(50 / 500) * COIL_V_PER_A * 3 / v2 <= 4.0, v2
    assert predict_vdiv(0, 500, 1, 1.0) is None and predict_vdiv(50, 0, 1, 1.0) is None
    # more watts must never mean a tighter range, and the ranges must track turns and vmult
    assert predict_vdiv(200, 500, 3, 1.0)[0] >= predict_vdiv(50, 500, 3, 1.0)[0]
    assert predict_vdiv(50, 500, 6, 1.0)[1] >= predict_vdiv(50, 500, 3, 1.0)[1]
    assert predict_vdiv(50, 500, 3, 3.0)[0] <= predict_vdiv(50, 500, 3, 1.0)[0]  # probing 1/3 of the load
    # a railed frame must stay possible to detect: the prediction leaves room to the ADC rail
    assert vpp_ceiling(v1) > 2 * 1.41 * math.sqrt(50 * 500), (vpp_ceiling(v1),)
    # expected_w pulls the band midpoint back out of a ref table, and says 0 when it cannot
    B = {'fulg': [(4.0, 17.0, 25.0), (5.0, 21.0, 31.0)]}
    assert expected_w(B, 'fulg', 4) == 21.0 and expected_w(B, 'FULG', '5') == 26.0
    assert expected_w(B, 'fulg', 9) == 0.0 and expected_w(B, 'cut', 4) == 0.0
    assert expected_w(B, 'fulg', '?') == 0.0 and expected_w({}, 'fulg', 4) == 0.0
    # ---- a direct capture must not inherit an envelope's slow timebase ----
    class _TB:
        def __init__(self, s): self.s, self.wrote = s, []
        def query(self, q): return str(self.s)
        def write(self, c): self.wrote.append(c)
    _t = _TB(5e-3)
    assert fast_timebase(_t) and _t.wrote == [f':TIMebase:SCALe {DIRECT_TB:g}'], _t.wrote
    _t = _TB(1e-6)
    assert not fast_timebase(_t) and not _t.wrote, _t.wrote    # already fast: leave it alone
    # ---- live view: what counts as output, ranging, trend, band, graph coords ----
    _t = np.arange(4000) * 8e-7
    _rf = np.sin(2 * np.pi * 1e6 * _t + 0.1)
    _n = np.random.default_rng(1)
    assert live_has(0.06 * _rf, 0.05) and live_has(15 * _rf, 5)        # CT burst / weak CMC-V burst
    assert not live_has(_n.normal(0, 0.4, 4000), 5)                   # idle noise ~2 codes rms
    assert live_clamped((20, -30), (20, -30.5), 20) == []             # readback rounding is not a clamp
    assert len(live_clamped((1e4, 0), (10, 0), 10)) == 1              # scope capped the V/div
    assert 'offset' in live_clamped((5, -400), (5, -40), 5)[0]        # offset hit its range limit
    _sk = 2 * np.sin(np.linspace(0, 20 * np.pi, 4000)) - 1.5                                         # sits low: bottom at -3.5 V
    assert live_edges(_sk, 1.0, 0.0) == (np.min(_sk), np.max(_sk))
    assert abs(live_center(_sk, 1.0, 0.0) - 1.5) < 1e-3         # offset +1.5 V lifts it to centre
    assert live_center(_sk, 1.0, 1.5) is None                    # already centred: leave it
    assert live_center(_rf, 1.0, 0.0) is None
    assert live_next_scale(400, 5) > 5 and live_next_scale(0.5, 50) < 50
    assert live_next_scale(90 / 25 * 20, 20, off=True) == 50 and live_next_scale(40 / 25 * 50, 50) == 50   # notch up, then stays
    assert live_next_scale(1e-3, 5, lo=5) == 5 and live_next_scale(0.5, 50, lo=5) == 5   # floor holds
    # the loop: idle noise at the floor must not read as signal, or ranging chases it forever
    assert not live_has(_n.normal(0, 0.4, 4000), LIVE_FLOOR[1]) and not live_has(_n.normal(0, 8e-4, 4000), LIVE_FLOOR[2])
    assert live_next_scale(150, 50) == 50 and live_next_scale(127 / 25 * 50, 50) == 200
    assert live_trend(5, None) == '' and live_trend(6, 5) == 'UP' and live_trend(4, 5) == 'DOWN'
    assert live_trend(5.05, 5) == 'same'
    assert live_band(5, (16, 24)) == 'LOW' and live_band(20, (16, 24)) == 'OK' and live_band(30, (16, 24)) == 'HIGH'
    _top, _xy = plot_points([None, 2.0, 4.0], 960, 440, (16, 24))
    assert abs(_top - 24 * 1.15) < 1e-9 and len(_xy) == 6 and _xy[1] == 400       # None plots at 0 W
    assert _xy[-2] == 952 and _xy[-1] < _xy[3] < _xy[1]                           # newest at the right
    assert plot_points([], 960, 440)[1] == []
    # ---- keyed check: swing on the screen, not rms. A spiky burst counts, idle noise does not ----
    _rng, _s = np.random.default_rng(7), 5.0                   # 5 V/div: 1 code = 0.2 V
    _idle = np.round(_rng.normal(0, 0.5, 40000)) * _s / CODES_PER_DIV     # bench idle: ~0.5 code rms
    assert not looks_keyed(np.ptp(_idle), _s), np.ptp(_idle)
    assert looks_keyed(15 * _s / CODES_PER_DIV, _s)            # the low CMC-V burst must be kept
    _spiky = _idle.copy(); _spiky[::400] += 2 * _s             # 1% duty, 2 div spikes
    assert np.sqrt(np.mean((_spiky - _spiky.mean()) ** 2)) < 1.5 and looks_keyed(np.ptp(_spiky), _s)
    assert looks_keyed(np.ptp(_spiky), 1.0) and not looks_keyed(np.ptp(_spiky), 50.0)  # scales with range
    # ---- a bare number in the reply queue is a stray measurement, never an identity ----
    # "1.316e+03" is a FREQuency reply that answered *IDN?. The first version of this test
    # asked `any(c.isalpha())` and passed it, because 'e' is a letter.
    for stray in ('1.316e+03', '2.000e-03', '0.000e+00', '2941.0', '  1190 '):
        assert looks_numeric(stray), stray
    for real in ('Hantek,DSO2C50,CN123456,1.0.8', 'RIGOL TECHNOLOGIES,DS1054Z,,00.04'):
        assert not looks_numeric(real), real
    assert not looks_numeric('') and not looks_numeric(None)
    # ---- fire-detect on FREQuency: idle measures NO frequency, keyed measures one ----
    # Bench data, DSO2C50 fw 1.0.8, 2026-09-10, CH2, 8 runs of 5 polls:
    #   not firing -> 0.0 every time        firing -> 1351 / 1786 / 1852 / 1923 / 2273 / 2941 Hz
    # (Those keyed numbers are aliased — the detector sits at the envelope timebase where a
    # 0.3-4 MHz carrier is ~80x undersampled. The value is nonsense; its existence is not.)
    f_fire, f_rel = fire_test('FREQuency', 0.0, 100.0)
    for idle in (0.0,):
        assert not f_fire(idle) and f_rel(idle)            # idle: no fire, counts as released
    for keyed in (1351.0, 1786.0, 1852.0, 1923.0, 2273.0, 2941.0):
        assert f_fire(keyed) and not f_rel(keyed), keyed   # every keyed reading observed
    assert not f_fire(None) and not f_rel(None)            # a dropped query is NOT 'idle'
    # a stale VPP reply leaking into the queue is volts, not kilohertz — must not read as fire
    for orphan in (0.002, 0.05, 1.19, 2.5):
        assert not f_fire(orphan), orphan
    # ---- the VPP path stays as a fallback and keeps its own logic ----
    v_fire, v_rel = fire_test('VPP', 0.008)
    assert v_fire(0.0537) and not v_fire(0.002)            # 2 W burst trips, 1 ADC code does not
    assert v_rel(0.002) and not v_rel(0.0537) and not v_rel(None)
    # ---- fire-detect: threshold from MEASURED IDLE, sanity bound from PHYSICS ----
    # Neither asks the scope for a range. Querying one between :MEASure polls is what desynced
    # the reply buffer and reported CH2 at 4000 V/div beside a 0.002 V Vpp on the same channel.
    import statistics as _st
    # the median is the whole point: one bad reply in four must not set the trigger level
    assert _st.median([0.002, 0.002, 0.002, 0.05]) == 0.002
    assert max([0.002, 0.002, 0.002, 0.05]) == 0.05      # what the old rule would have used
    thr_med, thr_max = 0.002 * 4, 0.05 * 4
    burst2W = 2 * math.sqrt(2) * math.sqrt(2.0 / 500) * COIL_V_PER_A * 3   # 2 W, 500 ohm, 3 turns
    assert burst2W > thr_med, (burst2W, thr_med)         # median: the smoke test still trips it
    assert burst2W < thr_max, (burst2W, thr_max)         # max: it would have been missed
    # the bound is the rig, not the screen — and it kills the 4000 V reply by a wide margin
    b = vpp_bound(1000, 500, 3)
    assert 4000 > b * 100, b
    assert b > 2 * math.sqrt(2) * math.sqrt(400.0 / 500) * COIL_V_PER_A * 3   # 400 W still passes
    assert vpp_bound(1000, 500, 6) == 2 * vpp_bound(1000, 500, 3)            # scales with turns
    assert abs(vpp_bound(1000, 200, 1) / vpp_bound(1000, 500, 1) - math.sqrt(500 / 200)) < 1e-9
    assert vpp_ceiling(0.05) > screen_pp(0.05)           # ADC holds more than the screen shows
    assert abs(vpp_ceiling(0.05) / screen_pp(0.05) - 1.27) < 1e-9
    # ---- a :MEASure reply the ADC cannot physically have produced must be thrown away ----
    # The real one: an idle CH2 at 50 mV/div came back as 4000 V, which set the fire-detect
    # threshold to 12 kV (~8e11 W into 500 ohm) and armed a detector nothing could ever trip.
    assert abs(vpp_ceiling(0.05) - 0.508) < 1e-9          # +/-127 codes at 25 codes/div
    assert 4000.0 > vpp_ceiling(0.05) * 1.05              # ...so that reply is rejected
    assert 0.5 <= vpp_ceiling(0.05) * 1.05                # a genuinely railed frame still passes
    assert vpp_ceiling(2.0) > vpp_ceiling(0.05)           # the bound tracks the range
    # ---- range headroom: back off N 1-2-5 steps, never off the end of the range ----
    assert _gear_step(0.05, 2) == 0.2 and _gear_step(0.05, -1) == 0.02
    assert _gear_step(0.06, 1) == 0.1                      # snaps to the nearest real gear first
    assert _gear_step(GEARS[-1], 3) == GEARS[-1] and _gear_step(GEARS[0], -3) == GEARS[0]   # clamped
    assert _gear_step(_gear_step(0.05, 2), -2) == 0.05     # a burst's autoscale can undo the headroom
    # ---- machine profiles: the two ways an OEM writes a spec must land on the SAME band ----
    # Ellman prints "25-37 W"; Valleylab prints "31 W +/- 19.35%". Identical window, so both
    # entry styles must store identical (expected_W, tol_pct) -- otherwise the same machine
    # grades differently depending on which manual the tech was reading.
    e1, t1 = band_from('minmax', 25, 37)
    e2, t2 = band_from('pm', 31, 100 * 6 / 31)
    assert abs(e1 - e2) < 1e-9 and abs(t1 - t2) < 1e-9, (e1, t1, e2, t2)
    assert abs(band_to('minmax', e1, t1)[0] - 25) < 1e-9 and abs(band_to('minmax', e1, t1)[1] - 37) < 1e-9
    assert band_from('minmax', 37, 25) == band_from('minmax', 25, 37)   # order must not matter
    assert band_to('pm', 31, 20) == (31, 20) and band_from('pm', 31, 20) == (31, 20)
    assert band_from('minmax', 0, 7) == (3.5, 100.0)          # Ellman's "0 to 7 W" bottom band
    assert band_from('minmax', 0, 0) == (0.0, 0.0)            # a dead setting must not divide by zero
    assert g(3.0) == 3 and g(3.5) == 3.5
    assert setting_range(10, 120, 10) == [float(x) for x in range(10, 121, 10)]
    assert setting_range(0, 125, 10)[-2:] == [120.0, 125.0] and setting_range(0, 10, 1) == [float(x) for x in range(11)]
    assert setting_range(0, 1, 0.1)[-1] == 1.0 and len(setting_range(0, 1, 0.1)) == 11   # no float drift
    # ---- restating a spec at a load the bench can actually build ----
    assert load_factor('regulated', 75, 100) == 1.0
    assert load_factor('voltage', 75, 100) == 0.75 and load_factor('current', 75, 100) == 100 / 75
    assert abs(load_factor('matched', 75, 100) - 4 * 75 * 100 / 175 ** 2) < 1e-12
    assert load_factor('matched', 75, 75) == 1.0 and load_factor('voltage', 75, 75) == 1.0
    for _m in ('regulated', 'voltage', 'current'):    # these round trip both ways
        assert abs(load_factor(_m, 75, 100) * load_factor(_m, 100, 75) - 1) < 1e-12, _m
    # 'matched' deliberately does NOT round trip: each direction assumes the load the spec was
    # written for IS the match point, so moving away from it derates whichever way you go.
    assert load_factor('matched', 75, 100) == load_factor('matched', 100, 75) < 1.0
    assert parse_curve('50:80, 75:100 100:95') == ([50.0, 75.0, 100.0], [80.0, 100.0, 95.0])
    assert abs(load_factor('curve', 75, 100, parse_curve('50:80 75:100 100:95')) - 0.95) < 1e-12
    assert abs(load_factor('curve', 50, 100, parse_curve('50:80 100:95')) - 95 / 80) < 1e-12
    for _bad, _args in ((ValueError, ('curve', 75, 300, parse_curve('50:80 100:95'))),   # extrapolation
                        (ValueError, ('voltage', 75, 0, None)),
                        (ValueError, ('curve', 75, 100, None))):
        try:
            load_factor(*_args)
        except _bad:
            pass
        else:
            raise AssertionError(f"load_factor{_args} should have raised")
    _src = [{'mode': 'bipolar', 'setting': 10.0, 'load_ohm': 75.0, 'expected_W': 10.0, 'tol_pct': 15.0},
            {'mode': 'cut', 'setting': 10.0, 'load_ohm': 500.0, 'expected_W': 40.0, 'tol_pct': 15.0}]
    _cv = convert_rows(_src, ['bipolar'], 100, 'voltage')
    assert _cv[0]['load_ohm'] == 100 and _cv[0]['expected_W'] == 7.5 and _cv[0]['tol_pct'] == 15.0
    assert _cv[1] == _src[1], "an unselected mode must come through untouched"
    assert _src[0]['expected_W'] == 10.0, "convert_rows must not mutate the source rows"
    assert profile_slug('Ellman Dento-Surg 90 FFP') == 'ellman-dento-surg-90-ffp'
    # and the profile must survive the round trip to disk that the wizard's Save/Open does
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        pp = os.path.join(td, 'dento.csv')
        save_profile(pp, 'Ellman', [
            {'mode': 'fulg', 'setting': 6.0, 'load_ohm': 500.0, 'expected_W': e1, 'tol_pct': t1},
            {'mode': 'cut', 'setting': 0.0, 'load_ohm': 500.0, 'expected_W': 3.5, 'tol_pct': 100.0}])
        mdl, back, _ = load_profile(pp)
        assert mdl == 'Ellman' and [r['mode'] for r in back] == ['cut', 'fulg']   # sorted on load
        lo, hi = band_to('minmax', back[1]['expected_W'], back[1]['tol_pct'])
        assert abs(lo - 25) < 1e-9 and abs(hi - 37) < 1e-9, (lo, hi)
        # the same file has to read back through the path --watch/--compare already use
        assert identify(ref_bands(pp), 'fulg', 30.0)[0] == [6]
        # a min/max profile (the Excel-template way) reads the same band and saves back as min/max
        _mp = os.path.join(td, 'mm.csv')
        save_profile(_mp, 'Ellman', back, 'minmax')
        with open(_mp, encoding='utf-8') as _f:
            assert _f.readline().startswith('model,mode,setting,load_ohm,min_W,max_W'), 'header'
            assert ',fulg,6,500,25,37,' in _f.read(), 'min/max must be written exactly'
        _, _mb, _ms = load_profile(_mp)
        assert _ms == 'minmax' and load_profile(pp)[2] == 'pm'
        assert all(abs(x['expected_W'] - y['expected_W']) < 1e-9 and abs(x['tol_pct'] - y['tol_pct']) < 1e-9
                   for x, y in zip(_mb, back))
        assert identify(ref_bands(_mp), 'fulg', 30.0)[0] == [6]
        # A profile note carries Ω. Windows' default encoding is cp1252, which CANNOT encode it:
        # writing without encoding='utf-8' raised UnicodeEncodeError inside a Tk callback, which
        # in a --windowed exe goes nowhere -- the tech clicked Save and nothing happened.
        _np = os.path.join(td, 'note.csv')
        save_profile(_np, 'ERBE 200S [bipolar restated at 100 ohm ≈ 75 Ω spec]', back)
        assert load_profile(_np)[0].endswith('75 Ω spec]'), 'non-ASCII must survive the round trip'
        # and Excel's UTF-8 BOM must not end up glued to the first column name
        with open(_np, 'w', newline='', encoding='utf-8-sig') as _f:
            _f.write('model,mode,setting,load_ohm,expected_W,tol_pct\nX,cut,1,500,10,20\n')
        assert load_profile(_np)[1][0]['mode'] == 'cut', 'a BOM must not break the header'
        # ...and a profile written before the envelope/wiring columns existed must still say
        # 'auto', i.e. defer to the run tab, rather than silently reading as 'direct'.
        assert load_profile(_np)[1][0]['envelope'] is False, 'a missing column reads as direct'
        # the per-row flag and the wiring note have to survive Save -> Open like everything else
        _ep = os.path.join(td, 'env.csv')
        save_profile(_ep, 'M', [
            {'mode': 'bipolar', 'setting': 1.0, 'load_ohm': 75.0, 'expected_W': 10.0,
             'tol_pct': 15.0, 'envelope': False, 'wiring': 'both leads -> BIPOLAR port'},
            {'mode': 'coag', 'setting': 2.0, 'load_ohm': 500.0, 'expected_W': 20.0,
             'tol_pct': 20.0, 'envelope': True, 'wiring': 'active -> MONOPOLAR (right), return -> REM'}])
        _b = load_profile(_ep)[1]
        assert [r['envelope'] for r in _b] == [False, True], [r['envelope'] for r in _b]
        assert _b[0]['wiring'].endswith('BIPOLAR port') and 'REM' in _b[1]['wiring']
        # and converting to another load must not drop either of them
        assert convert_rows(_b, ['bipolar'], 100.0, 'regulated')[0]['wiring'] == _b[0]['wiring']
        # Aiming: the run must walk DOWN from where it is, not snap back to row 0.
        _rows = [{'mode': 'cut', 'setting': float(i), 'load_ohm': 500.0,
                  'expected_W': 10.0, 'tol_pct': 10.0, 'envelope': False} for i in range(5)]
        _ok, _bad = {'P_from_VxI (mean v*i)': 10.0}, {'P_from_VxI (mean v*i)': 99.0}
        assert next_target(_rows, {}) == 0                       # fresh profile: the top
        assert next_target(_rows, {}, cursor=3) == 3             # ReRead wins outright
        # rows 0-2 green, just measured row 3 -> go to 4, NOT back to 0
        _m = {0: _ok, 1: _ok, 2: _ok, 3: _ok}
        assert next_target(_rows, _m, last=3) == 4
        # start halfway: 0-1 unread, 2 green and just measured -> forward to 3, not back to 0
        assert next_target(_rows, {2: _ok}, last=2) == 3
        # a red row BELOW is a target; a green one is stepped over
        assert next_target(_rows, {0: _ok, 1: _ok, 2: _ok, 3: _bad}, last=1) == 3
        # ...but a red row cannot trap the run on itself: once it is behind, aim moves on
        assert next_target(_rows, {0: _ok, 1: _ok, 2: _ok, 3: _bad}, last=3) == 4
        # nothing left below -> wrap to UNREAD only, so a standing FAIL does not loop forever
        assert next_target(_rows, {0: _bad, 1: _ok, 2: _ok, 3: _ok, 4: _ok}, last=4) is None
        assert next_target(_rows, {1: _ok, 2: _ok, 3: _ok, 4: _ok}, last=4) == 0
        # a direct point that straddled an envelope is not finished, whatever its verdict said
        _mod = dict(_ok, BurstSpread=0.6)
        assert wants_burst(_rows[0], _mod) is True
        assert wants_burst(dict(_rows[0], envelope=True), _mod) is False
        # A mode name is free text, so the table that prints it must MEASURE the column.
        # 'bipolar, effect 8' under a hardcoded :<9 pushed every later column off its header.
        # The 'is this an envelope?' post-mortem: a CW capture must not trip it, a capture
        # straddling an envelope must. Same threshold the printed warning uses.
        # 4.013 MHz, NOT 4.000: at 50 kSa/s a 4.000 MHz carrier is an exact x80 and every
        # sample lands on the same phase -- the coherent-sampling trap the README documents.
        _cw = np.sin(2 * np.pi * 4.013e6 * ts)
        _env = _cw * (0.5 + 0.5 * np.sign(np.sin(2 * np.pi * 120 * ts)))
        assert burst_spread(_cw) < SPREAD_MAX, burst_spread(_cw)
        assert burst_spread(_env) > SPREAD_MAX, burst_spread(_env)
        assert warn_modulated(metrics(_env, _env / 500, 500.0, ts[1] - ts[0])) is True
        # The flag is a BOOL. A missing column, a blank cell and an unset row are all
        # 'direct' -- there is no third state for a tech to have to reason about.
        assert tri('') is False and tri(None) is False and tri('0') is False
        assert tri('1') is True and tri('YES') is True and tri('envelope') is True
        assert colw(['cut', 'bipolar, effect 8'], 9, 21) == 17
        assert colw(['cut', 'coag'], 9, 21) == 9, 'short names must not shrink the column'
        assert colw(['x' * 40], 9, 21) == 21 and clipw('x' * 40, 21) == 'x' * 20 + '\u2026'
        _hdr = f"{'mode':<{17}}{'set':>4}"
        assert len(f"{clipw('bipolar, effect 8', 17):<{17}}{8:>4}") == len(_hdr)
        # wizard results PDF: one pass, one fail, one unmeasured-spec row
        mt = {'P_from_VxI (mean v*i)': 30.0, 'Vrms': 122.5, 'Irms': 0.245, 'Freq_Hz': 4e6, 'Phase_deg': 1.0}
        np_, ng = results_pdf(os.path.join(td, 'r.pdf'), 'SN1', 'Ellman', back,
                              {0: dict(mt, **{'P_from_VxI (mean v*i)': 9.0}), 1: mt})
        assert (np_, ng) == (1, 2), (np_, ng)
        with open(os.path.join(td, 'r.pdf'), 'rb') as f:
            assert f.read(5) == b'%PDF-'
        # the data the PDF was drawn from has to land as CSV too, header and rows in step
        _rc = results_csv(os.path.join(td, 'r.csv'), 'SN1', 'Ellman', back, {1: mt})
        _hd, _r1 = open(_rc, encoding='utf-8').read().strip().split('\n')
        assert len(_hd.split(',')) == len(_r1.split(',')), (_hd, _r1)
        assert _r1.split(',')[8] == 'True' and _r1.split(',')[9] == 'direct', _r1
        # DC is not physical here (a Pearson coil cannot pass it), and mean(v*i) gains
        # Vdc*Idc OUTRIGHT -- a fixed watt offset that is invisible at 100 W and a real
        # error at 10 W, on the very number the wizard grades against.
        _tq = np.arange(0, 2e-3, 1 / 20e6)
        _Vq = np.sqrt(2) * 70.7 * np.sin(2 * np.pi * 350e3 * _tq)
        _Iq = _Vq / 500.0
        _clean = metrics(_Vq, _Iq, 500.0, 1 / 20e6)
        _off = metrics(_Vq + 12.0, _Iq + 0.02, 500.0, 1 / 20e6)      # 12 V and 20 mA of baseline
        assert abs(_clean['P_from_VxI (mean v*i)'] - 10.0) < 0.05, _clean['P_from_VxI (mean v*i)']
        assert abs(_off['P_from_VxI (mean v*i)'] - 10.0) < 0.05, 'DC must not reach the power'
        assert abs(_off['P_dc_removed'] - 0.24) < 0.01, _off['P_dc_removed']
        assert abs(_off['Vdc'] - 12.0) < 0.1 and abs(_off['Idc'] - 0.02) < 1e-4
        # A V-I phase angle splits the three power numbers by cos(phi). Resolving |Z| into
        # its real and reactive parts is what turns that split from noise into a diagnosis:
        # 50 ohm REAL + reactance means the load is right and the RIG has something in it.
        _f, _sr = 350e3, 20e6
        _t = np.arange(0, 2e-3, 1 / _sr)
        _Vp = np.sqrt(2) * 61.6 * 0.690 * np.sin(2 * np.pi * _f * _t)          # |Z| 61.6 ohm
        _Ip = np.sqrt(2) * 0.690 * np.sin(2 * np.pi * _f * _t - np.radians(35))
        _md = metrics(_Vp, _Ip, 50.0, 1 / _sr)
        assert abs(_md['Phase_deg'] - 35) < 1, _md['Phase_deg']
        _z = _md['Vrms'] / _md['Irms']
        _pf = _md['P_from_VxI (mean v*i)'] / (_md['Vrms'] * _md['Irms'])
        assert abs(_z * _pf - 50.5) < 1.0, _z * _pf              # the REAL part is the load
        assert warn_disagree(_md, 50.0) is True
        # ...and an in-phase pair on the same load must stay quiet
        _Ir = np.sqrt(2) * (61.6 * 0.690 / 50.0) * np.sin(2 * np.pi * _f * _t)
        assert warn_disagree(metrics(_Vp, _Ir, 50.0, 1 / _sr), 50.0) is False
        # :ACQuire:POINts is a picker. Asking for a depth that is not on it changes nothing,
        # so --envdepth 10000 measured at 4000 (an 80 ms record) while claiming 200 ms.
        assert min(DEPTHS, key=lambda d: abs(d - 10000)) == 4000
        assert min(DEPTHS, key=lambda d: abs(d - 40000)) == 40000
        # 800 ms is the point of the 40000 default: whole mains periods at BOTH line
        # frequencies, which is what stops the thirds of the record disagreeing.
        assert abs((0.800 * 120) % 1) < 1e-9 and abs((0.800 * 100) % 1) < 1e-9
        assert abs((0.080 * 120) % 1) > 0.1, '80 ms is 9.6 periods at 60 Hz -- the partial one'
        # An unresolved carrier is NaN. round(nan) raises, which would have cost the tech
        # the whole results export over a frequency nothing grades against.
        _nanm = dict(mt, Freq_Hz=float('nan'))
        _nc = results_csv(os.path.join(td, 'nan.csv'), 'SN1', 'M', back, {1: _nanm})
        _hd, _r = open(_nc, encoding='utf-8').read().strip().split('\n')
        assert len(_hd.split(',')) == len(_r.split(',')) and _r.split(',')[13] == '', _r
    # 6022BE path, on a fake scope (no USB, 10 ms per grab on its own clock). 50 codes = 200 Vrms at
    # the HV tip and 0.4 Arms at the coil, 400 kHz, into 500 ohm = 80 W. Checks: the HV-probe and
    # coil/turns scaling (all three powers agree), a CMC-V-style turn-on overshoot is waited out and
    # the SETTLED value recorded, a low CUT setting (5 codes) with a one-grab dropout still counts,
    # and the turn-on fit tells the two curve shapes apart.
    import esu_meter as em, types as _types, numpy as np

    class _Fake6022:
        amp = staticmethod(lambda k: 50.0 if 3 < k <= 40 else 0.0)

        def __init__(self, say=None):
            self.k = 0

        def clock(self):
            return self.k * 0.01

        def grab(self, nch, g1, g2, n=None):   # n ignored: 1M-sample fakes only slow the demo
            self.k += 1
            t = np.arange(em.SAMPLES) / 12e6 + self.k * 1e-3
            raw = np.round(128 + self.amp(self.k) * np.sin(2 * np.pi * 400e3 * t)).astype(np.uint8)
            return raw, raw.copy(), 12e6

        def volts(self, raw, g, ch):
            return (raw.astype(float) - 128) * ((200 * 2 ** .5 / HV_PROBE_6022) if ch == 1
                                                else 0.4 * 2 ** .5 * COIL_V_PER_A) / 50

        def close(self):
            pass

    def _one(amp):
        _Fake6022.amp = staticmethod(amp)
        got = []
        for m, railed in fire_loop_6022(_types.SimpleNamespace(vmult=1.0, turns=1, fire_ch=2,
                                                                envelope=False, load=500.0),
                                        stop=lambda: bool(got)):
            got.append((m, railed))
        assert len(got) == 1 and not got[0][1], got
        return got[0][0]

    import tempfile as _tf, pathlib as _pl
    _real, _realcal = em.Scope, em.CAL_FILE
    em.Scope, em.CAL_FILE = _Fake6022, _pl.Path(_tf.mkdtemp()) / 'cal.json'   # never the PC's real cal
    try:
        # CMC-V: keys at 2x amplitude (4x power), regulates down with tau 0.3 s
        _m = _one(lambda k: 50.0 * (1 + np.exp(-(k - 4) * 0.01 / 0.3)) if 3 < k <= 400 else 0.0)
        for _k in ('P_from_V (Vrms^2/R)', 'P_from_I (Irms^2*R)', 'P_from_VxI (mean v*i)'):
            assert abs(_m[_k] - 80.0) < 1.6, (_k, _m[_k])          # the SETTLED 80 W, not the spike
        assert _m['Settled'] and 0.8 < _m['Settle_s'] < 2.5 and _m['TurnOn_peak_W'] > 200, _m
        assert _m['Fit_model'].startswith('exp') and abs(_m['Fit_P_inf_W'] - 80) < 2.4, _m['Fit_P_inf_W']
        assert abs(_m['Freq_Hz'] - 400e3) < 1e3, _m['Freq_Hz']
        # low CUT: 5 codes (was under the old 6-code threshold), one dead grab mid-burst
        _m = _one(lambda k: 5.0 if 3 < k <= 200 and k != 60 else 0.0)
        assert abs(_m['P_from_VxI (mean v*i)'] - 0.8) < 0.08, _m['P_from_VxI (mean v*i)']
        # fit: each shape is recognised and extrapolated
        _t = np.arange(1, 300) * 0.01
        _f = fit_settle(_t, 50 + 12 / np.sqrt(_t))
        assert _f['model'] == '1/sqrt(t)' and abs(_f['p_inf'] - 50) < 0.5, _f
        _f = fit_settle(_t, 50 + 40 * np.exp(-_t / 0.4))
        assert _f['model'].startswith('exp') and abs(_f['p_inf'] - 50) < 0.5, _f
        assert not settled_at(_t, 50 + 40 * np.exp(-_t / 0.4), 0.8) and settled_at(_t, 50 + 40 * np.exp(-_t / 0.4), 2.9)
        # selective reads: 5 keyings of a drooping mode (settings scale amplitude 0.6..1.0), then a
        # flat mode. Droop: #1 settles + learns, #2-#4 predicted, #5 settles to check the prediction.
        def _many(amps, droop, mode):
            def amp(k):
                i, j = divmod(k - 4, 500)                     # 400 grabs keyed, 100 idle, repeat
                if k <= 3 or i >= len(amps) or j >= 400:
                    return 0.0
                return 50.0 * amps[i] * (1 + (np.exp(-j * 0.01 / 0.3) if droop else 0.0))
            _Fake6022.amp = staticmethod(amp)
            a = _types.SimpleNamespace(vmult=1.0, turns=1, fire_ch=2, envelope=False, load=500.0, mode=mode)
            got = []
            for m, railed in fire_loop_6022(a, stop=lambda: len(got) >= len(amps)):
                got.append(m)
            return got
        _amps = [0.6, 0.7, 0.8, 0.9, 1.0]
        _ms = _many(_amps, True, 'coag')
        assert [x['Predicted'] for x in _ms] == [False, True, True, True, False], [x['Predicted'] for x in _ms]
        for _x, _s in zip(_ms, _amps):
            assert abs(_x['P_from_VxI (mean v*i)'] / (80 * _s ** 2) - 1) < 0.03, (_s, _x['P_from_VxI (mean v*i)'])
            assert abs(_x['P_from_V (Vrms^2/R)'] / _x['P_from_VxI (mean v*i)'] - 1) < 0.02   # scaled together
        _ms = _many([0.5, 1.0], False, 'cut')
        assert [x['Predicted'] for x in _ms] == [False, False] and _ms[1]['Settle_s'] < 0.6, _ms[1]['Settle_s']
        assert abs(_ms[1]['P_from_VxI (mean v*i)'] - 80) < 1.6
        # live view on the same fake
        _Fake6022.amp = staticmethod(lambda k: 50.0 if 3 < k <= 40 else 0.0)
        _f = _Fake6022(); _f.k = 5
        _r = live_read_6022(_f, {'g': {1: 1, 2: 1}, 'last': None}, 1)
        assert _r['on'] and abs(_r['w'] - 80) < 0.8 and abs(_r['ohm'] - 500) < 5 and not _r['railed'], _r
        _f.k = 100
        assert not live_read_6022(_f, {'g': {1: 1, 2: 1}, 'last': None}, 1)['on']
        # probe comp: a 100 Hz CAL square through an overcompensated probe (+12% corner, tau 90 us),
        # 20 mVpp on the +-0.5 V range = ~5 codes + 0.5 code noise, like the bench; and a flat one
        _rng = np.random.default_rng(1)
        _t = np.arange(200000) / CAL_FS
        _ph = (np.arange(len(_t)) % int(CAL_FS / CAL_HZ)) / (CAL_FS / CAL_HZ)   # integer phase: no fp drift
        _since = np.where(_ph < .5, _ph, _ph - .5) / CAL_HZ
        for _over, _want in ((0.12, 0.12), (0.0, 0.0)):
            _sq = np.where(_ph < .5, 1.0, 0.0)
            _sq += np.where(_ph < .5, 1, -1) * _over * np.exp(-_since / 90e-6)
            _codes = np.round(128 + _sq * 5.1 + _rng.normal(0, 0.5, len(_t)))
            _r = comp_error((_codes - 128) * 0.0039 * 100)
            assert abs(_r['err'] - _want) < 0.015 and abs(_r['k'] - 1 / (1 + _r['err'])) < 1e-9, (_over, _r['err'])
        # Pearson on backwards: same watts, flagged
        _tt = np.arange(4000) / 12e6
        _vv, _ii = 100 * np.sin(2 * np.pi * 1e6 * _tt + 0.15), np.sin(2 * np.pi * 1e6 * _tt)
        _a, _b = metrics(_vv, _ii, 100.0, 1 / 12e6), metrics(_vv, -_ii, 100.0, 1 / 12e6)
        assert _b['I_inverted'] and not _a['I_inverted'], (_a['I_inverted'], _b['I_inverted'])
        assert abs(_b['P_from_VxI (mean v*i)'] - _a['P_from_VxI (mean v*i)']) < 1e-9 and _b['P_from_VxI (mean v*i)'] > 0
        assert abs(_b['Phase_deg'] - _a['Phase_deg']) < 1e-6 < _a['Phase_deg'] < 10
        # V calibration: x0.9 on the 1000:1 probe scales V only -> v*i x0.9, V^2/R x0.81, I^2R untouched
        em.save_vcal(1000, 0.9, 'demo')
        assert em.vcal(1000) == 0.9 and em.vcal(100) == 1.0
        _m = _one(lambda k: 50.0 if 3 < k <= 200 else 0.0)
        assert abs(_m['P_from_VxI (mean v*i)'] - 72) < 1.4 and abs(_m['P_from_I (Irms^2*R)'] - 80) < 1.6, _m
        assert abs(_m['Vrms'] / _m['Irms'] - 450) < 9 and _m['V_cal'] == 0.9
    finally:
        em.Scope, em.CAL_FILE = _real, _realcal
    print("demo OK — 20 W by all three methods, freq 4 kHz + fractional-bin 471 kHz, Vrms 100 V, "
          "snap125, clip/rail detection, session/verdict, min-max == +/- profile round trip, "
          "6022BE: 80 W after a turn-on overshoot, low-CUT detect, turn-on fit, learn-then-predict, probe comp + V calibration, inverted-coil fix, live read")


def make_parser():
    """One source of truth for every flag and default. The wizard fills its own args
    from make_parser().parse_args([]) rather than retyping them — a duplicated default
    list is how the detector once ran without a --fire-frac attribute at all."""
    ap = argparse.ArgumentParser()
    ap.add_argument('--wizard', action='store_true', help='calibration wizard: build/open a machine profile (refs/<machine>.csv), walk mode x setting with fire-detect, grade every point. THE DEFAULT on double-click')
    ap.add_argument('--gui', action='store_true', help='the old one-shot capture+report window')
    ap.add_argument('--session', nargs='*', metavar='NAME', help='power-sweep: connect+autoscale once, capture on each Enter, log to <NAME>_sweep.csv. Words are joined: --session ellman 1234 cut -> ellman_1234_cut_sweep.csv')
    ap.add_argument('--envelope', action='store_true', help='measure a MODULATED mode (blend/coag/fulg) with a long-window mean(v*i); run on cut first to validate. COMBINE WITH --watch for fire-detected envelope bursts')
    ap.add_argument('--envdepth', type=int, default=40000, help='memory depth for envelope captures — a PICKER, not a number; anything else is silently ignored by the scope. 40000 = an 800 ms record in ~5.4 s, the default: 800 ms is exactly 96 mains periods at 60 Hz AND 80 at 50 Hz, so the record holds a WHOLE number of envelope periods either way and there is no partial-period error. 4000 = an 80 ms record in ~2.3 s — 3 s faster per burst, but 9.6 periods at 60 Hz, which is what makes the thirds-disagree warning fire on half-wave coag')
    ap.add_argument('--recarrier', action='store_true', help='re-measure the carrier at every envelope point instead of reusing the first (the carrier is a property of the machine, not the dial setting)')
    ap.add_argument('--envwin', type=float, default=50e-3, metavar='SEC', help='envelope averaging window in seconds (default 0.05 = 3 cycles of a 60 Hz envelope)')
    ap.add_argument('--compare', metavar='SWEEP.CSV', help='score a saved session against --ref and chart it (no scope needed)')
    ap.add_argument('--ref', default='ellman-surgitron-4.0', metavar='MACHINE', help='OEM reference table: a name resolved in refs/<name>.csv, or an explicit path. Columns: model,mode,setting,load_ohm,expected_W,tol_pct')
    ap.add_argument('--live', action='store_true', help='rolling live waveform window (poll+redraw; close window to stop)')
    ap.add_argument('--watch', action='store_true', help='FIRE-DETECT: wait for the ESU to key, capture automatically, log each burst, re-arm. No countdown needed.')
    ap.add_argument('--fire-ch', type=int, default=2, help='channel the fire-detector watches (default 2 = the Pearson current channel, the only quiet one)')
    ap.add_argument('--headroom', type=int, default=2, metavar='STEPS', help='--watch: back CH1/CH2 off this many 1-2-5 range steps after each burst, so walking a dial UP never clips the next reading on screen. Each measurement re-ranges, so it does not accumulate. 0 = off')
    ap.add_argument('--expect-w', type=float, default=0.0, metavar='W', dest='expect_w', help='watts this next burst is expected to produce. Both channels are then ranged for it with the pedal UP, and the keyed window is just the capture — no measure/step/re-measure. --watch fills this from the --ref table automatically; the wizard fills it from the profile')
    ap.add_argument('--crest-hint', type=float, default=2.0, metavar='X', help='peak/rms assumed when pre-ranging the FIRST burst of a mode from its expected watts (cut 1.41, soft coag ~1.8, fulg 4-6). NOT the midpoint, on purpose: the two ways to be wrong are not symmetric. Guess too LOW and the frame rails, which clip_warn catches and re-ranges on the spot. Guess too HIGH and the range is silently too coarse, which inflates every rms number and nothing notices. 2.0 errs toward the self-correcting side. Every burst after the first uses the crest that mode actually measured')
    ap.add_argument('--fire-item', default='FREQuency', metavar='ITEM', help='what the fire-detector reads: FREQuency (default — an idle channel measures no frequency at all, so there is no baseline, threshold or range to get wrong) or VPP (the older level-based path, kept as a fallback)')
    ap.add_argument('--fire-min-hz', type=float, default=100.0, metavar='HZ', help='--fire-item FREQuency: a reading above this is a fire. Only there to reject a stale VPP reply (volts) leaking into the queue; keyed readings are kilohertz')
    ap.add_argument('--fire-gain', type=float, default=4.0, metavar='X', help='fire-detect trips at this multiple of the MEDIAN idle reading (default 4). Derived entirely from measured idle — no scope range query, which is what desyncs this firmware')
    ap.add_argument('--max-watts', type=float, default=1000, metavar='W', help='most any mode on this machine could deliver. Only used to reject impossible VPP replies (a 4000 V one armed the detector at 320 V once); it is a sanity bound, not a limit on what gets measured')
    ap.add_argument('--fire-threshold', type=float, default=0.0, help='detector threshold in raw channel volts. Overrides --fire-gain and the measured idle outright; 0 = auto')
    ap.add_argument('--session-name', metavar='NAME', help='--watch: log to <NAME>_bursts.csv (default esu_watch_bursts.csv)')
    ap.add_argument('--math', action='store_true', help='--watch: re-test the scope MATH VAVG read (on-scope v*i). PROVEN DEAD on fw 1.0.8 and costs ~1 s per burst — diagnostic only, leave it off')
    ap.add_argument('--demo', action='store_true', help='run self-test, no scope')
    ap.add_argument('--list', action='store_true', help='list VISA resources + IDN')
    ap.add_argument('--calcheck', action='store_true', help='capture + print Vpp to verify scaling')
    ap.add_argument('--probe', action='store_true', help='dump waveform packet structure (diagnostic)')
    ap.add_argument('--resource', help='VISA resource (default: autodetect USB)')
    ap.add_argument('--sn', default='?', help='ESU unit serial number')
    ap.add_argument('--mode', default='?', help='e.g. "cut 50W" / "coag"')
    ap.add_argument('--setpoint', default='?', help='front-panel watts')
    ap.add_argument('--load', type=float, default=500, help='load resistance (ohm)')
    ap.add_argument('--turns', type=int, default=3, help='passes of the ESU wire through the Pearson coil (N turns = Nx signal, amps divided back by N)')
    ap.add_argument('--vmult', type=float, default=1.0, help='voltage tap multiplier = load-divider ratio when the probe is across only PART of the load (e.g. 3 when probing 1 of 3 equal series resistors). Corrects V so all 3 power methods agree.')
    ap.add_argument('--no-autoscale', action='store_true', help='skip auto V/div + timebase; use the scope as-is')
    ap.add_argument('--cycles', type=int, default=6, help='approx # of waveform cycles to show on screen (autoscale timebase)')
    ap.add_argument('--smooth', type=int, default=0, help='display-only current smoothing window (samples); 0=off')
    ap.add_argument('--acq', default='HRESolution', help='acquisition: NORMal|AVERage|PEAK|HRESolution (HRES cuts noise)')
    ap.add_argument('--count', type=int, default=64, help='averages when --acq AVERage')
    ap.add_argument('--out', default='esu_report.html')
    return ap


if __name__ == '__main__':
    # 20-odd prints here carry Ω, ±, µ or →. A Windows console defaults to cp1252, which cannot
    # encode any of them -- printing one killed the run mid-test. Never let a label crash a bench tool.
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError, OSError):
            pass
    ap = make_parser()
    a = ap.parse_args()
    if a.wizard or len(sys.argv) == 1: wizard()   # no args (double-click) -> the wizard
    elif a.gui: gui()
    elif a.compare: compare(a)
    elif a.watch: watch(a)                   # before --envelope: the two COMBINE, watch drives
    elif a.envelope: envelope(a)
    elif a.session is not None: session(a)   # [] when --session given bare -> still a session
    elif a.live: live(a)
    elif a.demo: demo()
    elif a.list: list_resources()
    elif a.calcheck: calcheck(a.resource)
    elif a.probe: probe(a.resource)
    else: run(a)
