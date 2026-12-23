# 5. ESU Meter — live volts, amps and watts

`esu_meter.exe` shows the ESU output **live** while you key the ESU.
It does not grade PASS/FAIL and does not make a report. Use it for a quick check or for repair work.

- Scope: **Hantek 6022BE only.**
- For a DSO2C50, use tab **4. Live** in `esu_test.exe`. It shows the watts as a graph.

![Tab 4, Live](img/wizard-live.png)

![ESU Meter](img/meter.png)

> **WARNING — HIGH VOLTAGE.** Never connect the 6022BE directly to the ESU output.
> CH1 must always have the HV probe. The probe ground clip goes on the **return** side of the load.

## 5.1 Connect

Connect the same way as for a test: [Run a test](03-running-a-test.md), 3.1.
CH1 = HV probe across the load. CH2 = Pearson coil.

## 5.2 Use it

1. Connect the 6022BE to the PC.
2. Start `esu_meter.exe`.
3. The top bar goes **green**: "Scope connected - key the ESU". (Yellow = read the text. See 5.4.)
4. Set the boxes. The program keeps them for next time.

   | Box | Set to |
   |---|---|
   | CH1 voltage | The HV probe that you use (example: **HV probe 1000:1**). |
   | CH2 current | **Pearson 0.1 V/A (1 MOhm)** (the normal one). |
   | Coil turns | How many times the lead goes **through** the coil. |
   | Load (Ohm) | The load bank setting. |

5. Key the ESU. The numbers show **LIVE**.
6. Release the pedal. The last numbers stay on the screen. It shows **HELD**.
7. To keep a reading: type a note (mode, setting, serial). Click **Save reading**.
   The reading goes into `Documents\ESU Meter\readings.csv`. Open it in Excel.

## 5.3 What the numbers mean

| Number | Meaning |
|---|---|
| Power | Watts into the load. This is the main number. |
| V rms | RMS voltage across the load. |
| I rms | RMS current through the load. |
| V peak-peak | Peak-to-peak voltage. |
| Frequency | ESU carrier frequency. |
| Crest factor | Peak ÷ RMS. About 1.4 for cut. Higher for coag. |
| Small grey line | The power calculated three ways: V²/R, I²·R, V·I. |

**The three-ways rule:** the three power numbers must be almost the same.
If they agree, the reading is good. If they do not agree, the **hookup** is wrong.
A yellow strip tells you what to check. See [Troubleshooting](04-troubleshooting.md), 4.2.

## 5.4 Messages

![The coil is backwards](img/meter-warning.png)

| Message | What to do |
|---|---|
| "Waiting for activation (key the ESU)" | Normal. Key the ESU. |
| "Adjusting range…" | Normal for one second. |
| "Clipped - adjusting range…" stays on | The signal is too big. Check that CH1 has the 1000:1 HV probe and that the box says so. |
| "Plug in the Hantek 6022BE" but it is connected | Disconnect it and connect it again. |
| "Windows will not let us open it" | Driver step not done. See [Setup](01-setup.md), 1.3. |
| "The scope is in use by another program" | Close ESU Test, OpenHantek and PulseView. |
| "Could not write … is it open in Excel?" | Close `readings.csv` in Excel. Click **Save reading** again. |
| Yellow strip: "CURRENT IS BACKWARDS" | Turn the coil around, or swap the probe tip and clip. |
| Yellow strip: "V/I = X Ohm but Load says Y Ohm" | Do the checks in [Troubleshooting](04-troubleshooting.md), 4.0. |
