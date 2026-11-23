"""Live ESU output check from the command line: W, Vrms, A and load ohms, about every 2 s.

    python esu_live.py                  V probe on CH1, Pearson on CH2
    python esu_live.py --band 16 24     start already grading against a watt band

While it runs, type a command and press Enter -- no need to quit and restart:
    band 16 24   grade LOW / OK / HIGH against 16-24 W      band   = grading off
    turns 3      ESU lead passes through the Pearson
    q            quit (Ctrl-C works too)

A channel above ~6 ADC codes rms counts as signal (idle noise is ~2), and only a channel
with signal is re-ranged, never finer than LIVE_FLOOR -- so noise can't zoom it into a loop. The trigger follows it (CH1 first), at
the trace's own midpoint, so a waveform pulled below 0 V by its ground reference still triggers.
Each trace is kept centred on its own midpoint (scope OFFSet) and the DC is removed before any
maths. A frame that still leaves the screen says so: "off screen (still valid)" = past the grid
but inside the ADC; "CLIPPED" = reading is low; "clamped" = the scope refused the V/div or
offset asked for (range limit).

The wizard's "4. Live" tab is the same reading as a graph. Close the wizard first: only one
program can hold the scope's USB. The logic and its self-check live in esu_test.py (--demo).
"""
import argparse, queue, threading
import esu_test as e

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('--turns', type=int, default=3, help='ESU lead passes through the Pearson (default 3)')
ap.add_argument('--band', type=float, nargs=2, metavar=('MIN_W', 'MAX_W'), help='grade each reading')
a = ap.parse_args()
band, turns = a.band, a.turns

cmds = queue.Queue()
# ponytail: line input on a daemon thread -- stdlib, works on Windows and Linux alike
threading.Thread(target=lambda: [cmds.put(input().strip().lower()) for _ in iter(int, 1)], daemon=True).start()


def apply(c):
    """One typed command -> new band / turns. q raises KeyboardInterrupt, same as Ctrl-C."""
    global band, turns
    w = c.split()
    if not w:
        return
    if w[0] in ('q', 'quit', 'exit'):
        raise KeyboardInterrupt
    if w[0] == 'band':
        band = (float(w[1]), float(w[2])) if len(w) == 3 else None
        print(f"-> band {band[0]:g}-{band[1]:g} W" if band else '-> grading off')
    elif w[0] == 'turns' and len(w) == 2:
        turns = int(w[1])
        print(f"-> {turns} turns")
    else:
        print("?  band MIN MAX | band | turns N | q")


s = e.connect()
try:
    st = e.live_setup(s)
    print(f"CH1 probe ratio on the scope: {s.query(':CHANnel1:PROBe?').strip()}  (must match the probe)")
    print('Reading. Key the ESU; 20 s on / 40 s off on a CMC-V.')
    print('Commands (type + Enter): band MIN MAX  band  turns N  q\n')
    while True:
        while not cmds.empty():
            try:
                apply(cmds.get())
            except (ValueError, IndexError):
                print("?  band needs two numbers, turns one: band 16 24 / turns 3")
            st['last'] = None    # a turns change is not a trend
        print(e.live_line(e.live_read(s, st, turns, band)), flush=True)
except (KeyboardInterrupt, EOFError):
    print('\nstopped')
finally:
    s.close()
