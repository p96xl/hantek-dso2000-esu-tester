ESU METER  (esu_meter.exe, Hantek 6022BE)
=========================================
Full guide with pictures: docs/05-esu-meter.md (and docs/ESU-Tester-Guide.pdf).

USING IT
1. Plug in the Hantek 6022BE. Double-click esu_meter.exe.
2. Top bar turns green: "Scope connected - key the ESU".
3. Check the setup row: CH1 = HV probe 1000:1, CH2 = Pearson coil, turns, load ohms.
   (It remembers these.)
4. Key the ESU. Readings show LIVE. Release: the last reading stays, marked HELD.
5. Type a note (mode / setting / SN) and press "Save reading".
   Saved to Documents\ESU Meter\readings.csv (opens in Excel).

HOOKUP - NEVER put the scope straight on the ESU output.
 - CH1: 1000:1 HV probe across the load. Probe ground clip on the RETURN side only.
 - CH2: Pearson coil around one load lead (it is isolated, safe).
 - Power shows three ways (V2/R, I2.R, V.I). If they disagree a lot, check the hookup,
   the turns count and the load ohms.

IF IT SAYS...
 - "Plug in the Hantek 6022BE" while it is plugged in: unplug it, plug it back in.
   (Another program such as PulseView left its own firmware on the scope.)
 - "Windows will not let us open it": the one-time driver step below was not done.
 - "Loading scope firmware..." forever: unplug and replug the scope.
 - "Clipped - adjusting range": normal for a second. If it stays, the signal is too big
   for the probe setting - check the CH1 probe is the 1000:1 one.

ONE-TIME SETUP PER PC (whoever sets up the bench, not the tech)
 Windows needs the WinUSB driver for BOTH ways the scope shows up:
 1. Download Zadig (zadig.akeo.ie). Plug in the scope.
 2. Zadig: Options > List All Devices. Pick the Hantek 6022BE (USB ID 04B4 6022).
    Driver: WinUSB. Install Driver.
 3. Run esu_meter.exe once. It loads firmware; the scope re-appears as USB ID 04B5 6022
    and the app says "Windows will not let us open it".
 4. Zadig again: pick "DSO-6022BE" (USB ID 04B5 6022). Driver: WinUSB. Install Driver.
 Device Manager names, for orientation: bare scope = "Unknown Device #1" (04B4 6022),
 PulseView firmware = "fx2lafw" (1D50 608E), ESU Meter firmware = "DSO-6022BE" (04B5 6022).
 5. Close and reopen esu_meter.exe. Done for good on that PC.
 Note: PulseView on Windows uses different firmware. After using PulseView, unplug and
 replug the scope before running ESU Meter. OpenHantek6022 uses the same firmware as ESU Meter.

BUILD (developer): build_meter.bat on Windows -> dist\esu_meter.exe.
