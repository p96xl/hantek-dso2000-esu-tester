# 5. Live meter — volts, amps and watts (tab 3)

Tab **3. Live meter** shows the ESU output **live** while you key the ESU and turn the dial.
It does not grade PASS/FAIL and does not go into the report. Use it for a quick check or for repair work.
It works with both scopes (DSO2C50 and 6022BE).

![The Live meter](img/wizard-live.png)

> **WARNING — HIGH VOLTAGE.** Never connect a scope channel directly to the ESU output.
> CH1 must always have the HV probe. The probe ground clip goes on the **return** side of the load.

## 5.1 Connect

Connect the same way as for a test: [Run a test](03-running-a-test.md), 3.1.
CH1 = HV probe across the load. CH2 = Pearson coil.

## 5.2 Use it

1. Start `esu_test.exe`.
2. On tab **2. Run**, set **Scope**, **Coil turns** and (6022BE only) **6022 CH1 probe**.
   You do not need a profile.
3. Go to tab **3. Live meter**.
4. Type the load bank setting in **Load Ω**.
5. (Optional) Type a watt band in **min** and **max**. The text then says LOW, OK or HIGH.
6. Click **Start live view**. Wait until the text says "no output — key the ESU".
7. Key the ESU. The numbers and the graph change. The text says **LIVE**.
8. Release the pedal. The last numbers stay on the screen. The text says **HELD**.
9. To keep a reading: type a note (mode, setting, serial). Click **Save reading**.
   The reading goes into `Documents\ESU Test\live_readings.csv`. Open it in Excel.
10. Click **Stop** when you are done. You must stop it before you click **START test**.

One reading takes about 1–3 seconds. This is the speed of the scope.

## 5.3 What the numbers mean

| Number | Meaning |
|---|---|
| Power | Watts into the load (V·I). This is the main number. |
| V rms | RMS voltage across the load. |
| I rms | RMS current through the load. |
| V peak-peak | Peak-to-peak voltage. |
| Frequency | ESU carrier frequency. |
| Load seen | V rms ÷ I rms. It must be almost the same as **Load Ω**. |
| Power three ways | The power calculated as V²/R, I²·R and V·I. |
| Graph | Watts over the last few minutes. Green dashed lines = your band. |

**The three-ways rule:** the three power numbers must be almost the same.
If they agree, the reading is good. If they do not agree, the **hookup** is wrong.
A yellow strip tells you what to check.

## 5.4 Messages

![The coil is backwards](img/wizard-live-warning.png)

| Message | What to do |
|---|---|
| "no output — key the ESU" | Normal. Key the ESU. |
| "LIVE (re-ranging)" | Normal for one reading. |
| "HELD — last activation N s ago" | Normal after you release the pedal. |
| "CHn CLIPPED" (small grey line) stays on | The signal is too big. Check the HV probe ratio (DSO2C50 probe menu, or **6022 CH1 probe** on tab 2). |
| "CH2 no current" | The lead is not through the coil, or the load is open. |
| Yellow strip: "CURRENT IS BACKWARDS" | Turn the coil around, or swap the probe tip and clip. The power shown is corrected. |
| Yellow strip: "V/I = X Ω but Load says Y Ω" | Do the checks in [Troubleshooting](04-troubleshooting.md), 4.0. |
| "Could not write … is it open in Excel?" | Close `live_readings.csv` in Excel. Click **Save reading** again. |
| Red box when you click Start | See [Troubleshooting](04-troubleshooting.md), 4.1. |
