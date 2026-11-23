"""Live ESU output check from the command line: is anything coming out, and is it going up or down?

    python esu_live.py                  print V, A, W about every 3 s
    python esu_live.py --band 16 24     start already grading against a watt band

While it runs, type a command and press Enter -- no need to quit and restart:
    b            both probes (V on CH1, Pearson on CH2): W, Vrms, A, ohm
    v            voltage probe only (CH1): Vrms
    i            current probe only (CH2): mA rms
    band 16 24   grade LOW / OK / HIGH against 16-24 W      band   = grading off
    turns 3      ESU lead passes through the Pearson
    q            quit (Ctrl-C works too)

Each trace is kept centred on its own midpoint (scope OFFSet), so a DC shift or a lopsided
waveform can't run off the bottom. A frame that still leaves the screen says so:
"off screen (still valid)" = past the grid but inside the ADC; "CLIPPED" = reading is low.

The wizard's "4. Live" tab is the same reading as a graph. Close the wizard first: only one
program can hold the scope's USB. The logic and its self-check live in esu_test.py (--demo).
"""
import argparse, queue, threading
import esu_test as e

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('--turns', type=int, default=3, help='ESU lead passes through the Pearson (default 3)')
ap.add_argument('--band', type=float, nargs=2, metavar=('MIN_W', 'MAX_W'), help='grade each reading')
a = ap.parse_args()
only, band, turns = None, a.band, a.turns

cmds = queue.Queue()
# ponytail: line input on a daemon thread -- stdlib, works on Windows and Linux alike
threading.Thread(target=lambda: [cmds.put(input().strip().lower()) for _ in iter(int, 1)], daemon=True).start()


def apply(c):
    """One typed command -> new (only, band, turns). q raises KeyboardInterrupt, same as Ctrl-C."""
    global only, band, turns
    w = c.split()
    if not w:
        return
    if w[0] in ('q', 'quit', 'exit'):
        raise KeyboardInterrupt
    if w[0] in ('b', 'v', 'i'):
        only = None if w[0] == 'b' else w[0]
        print(f"-> {({'b': 'both probes', 'v': 'voltage only (CH1)', 'i': 'current only (CH2)'})[w[0]]}")
    elif w[0] == 'band':
        band = (float(w[1]), float(w[2])) if len(w) == 3 else None
        print(f"-> band {band[0]:g}-{band[1]:g} W" if band else '-> grading off')
    elif w[0] == 'turns' and len(w) == 2:
        turns = int(w[1])
        print(f"-> {turns} turns")
    else:
        print("?  b | v | i | band MIN MAX | band | turns N | q")


s = e.connect()
try:
    st = e.live_setup(s)
    print(f"CH1 probe ratio on the scope: {s.query(':CHANnel1:PROBe?').strip()}  (must match the probe)")
    print('Reading. Key the ESU; 20 s on / 40 s off on a CMC-V.')
    print('Commands (type + Enter): b  v  i  band MIN MAX  band  turns N  q\n')
    while True:
        while not cmds.empty():
            try:
                apply(cmds.get())
            except (ValueError, IndexError):
                print("?  band needs two numbers, turns one: band 16 24 / turns 3")
            st['last'] = None    # a mode change is not a trend
        print(e.live_line(e.live_read(s, st, turns, band, only)), flush=True)
except (KeyboardInterrupt, EOFError):
    print('\nstopped')
finally:
    s.close()
