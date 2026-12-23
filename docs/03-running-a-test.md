# 3. Run a test

Time: about 15–30 minutes for one ESU.

![The run screen](img/wizard-run.png)

> **WARNING — HIGH VOLTAGE.** Never touch the load, the probe or the leads while the ESU is keyed.
> Never key the ESU with no load connected.

## 3.1 Connect the equipment

Do these steps with the ESU **off**.

1. Connect the ESU output leads to the load bank. Use the jacks that the profile wiring says.
2. Set the load bank to the ohms in the profile. (The run screen shows the ohms for each row.)
3. Put **one** ESU lead (the active lead) through the **Pearson coil**.
    - Count how many times the lead goes **through** the coil. This is the **turns** number.
    - Put only **one** lead through the coil. Two leads through the coil cancel out and read zero.
4. Connect the Pearson coil BNC to scope **CH2**.
5. Connect the **HV probe** to scope **CH1**.
    - Probe tip: on the **active** side of the load.
    - Ground clip: on the **return** side of the load.
6. DSO2C50 only: check that the CH1 probe menu is the ratio of the HV probe. See [Setup](01-setup.md), 1.4.
7. Connect the scope USB cable to the PC.

```
   ESU ACTIVE ──────┬──── through Pearson coil (N turns) ───┐
                    │                                        │
               HV probe TIP (CH1)                        LOAD BANK
                                                             │
   ESU RETURN ──────┴──── HV probe GROUND CLIP ──────────────┘

   Pearson coil BNC ──> CH2          HV probe BNC ──> CH1
```

## 3.2 Start the program

1. Start `esu_test.exe`.
2. Click **Open profile** on the toolbar. Select the profile for this ESU model.
   The program goes to tab **2. Run**.
3. Type the ESU serial number in **Unit S/N**.
4. Type the turns number in **Coil turns**.
5. Select the **Scope** (Hantek DSO2C50 or Hantek 6022BE).
6. 6022BE only: select the HV probe ratio in **6022 CH1 probe**.
7. Leave **V-tap mult** at 1.0, **Fire CH** at 2 and **Headroom** at 2.

## 3.3 Measure

1. Click **START test** on the toolbar.
2. A checklist shows. Read it. Check each item on the bench. Then click **Hookup checked — START**.
   If something is missing, a red box tells you what to fix.
3. Look at the big colour banner. Do what it says:

    | Banner colour | Text | What you do |
    |---|---|---|
    | Yellow-brown | BASELINING — DO NOT FIRE | Do not touch the pedal. Wait. |
    | **Green** | ▶ PRESS THE PEDAL | Set the ESU to the **mode and level on the banner**. Then push the pedal and hold it. |
    | **Blue** | ■ HOLD IT — CAPTURING | Keep the pedal pushed. Do not touch anything. |
    | **Red** | ✋ RELEASE THE PEDAL | Release the pedal. |
    | Grey | IDLE | Nothing is running. |

4. The row in the table fills in. **Green** = PASS. **Red** = FAIL.
5. The banner shows the next mode and level. Do step 3 again.
6. When the banner says **⚠ CHANGE THE LEADS**, stop. Move the leads as the banner says. Then continue.
7. When the banner says **ALL POINTS MEASURED**, go to 3.5.

> **CAUTION:** A **yellow strip** under the banner means the hookup is wrong.
> Stop. Read it. Fix the hookup. Then measure the row again (3.4).
> See [Troubleshooting](04-troubleshooting.md).

## 3.4 Measure a row again

- **One row:** click the row in the table. Click **Re-read row** on the toolbar. Fire again.
- **A whole mode:** click any row of that mode. Click **Re-run mode**. Fire each level again.
- **The banner is stuck on RELEASE but you released the pedal:** click **Force re-arm**.

A red (FAIL) row: measure it again **one** time. Check the hookup first.
If it fails again, the ESU is out of spec. Write it in the report.

An **orange** row that says **⚠ MODULATED — re-read as envelope**: the profile has this mode as
`direct`, but it is modulated. Fix the profile (set the mode to ENVELOPE). Then re-read the row.

## 3.5 Save the report

1. Click **Save report** on the toolbar.
2. Keep the name it gives (`<model>_<serial>_results.pdf`). Select the folder.
3. Click **Save**. Click **Yes** to open it. Check it.
4. Attach the PDF to the work order.

To get the raw numbers for Excel, select **CSV data** in the file type box.

> **NOTE:** If you close the program before you save, it asks you first. Unsaved results are lost.

## 3.6 Tabs you do not use every day

| Tab | Use |
|---|---|
| 1. Machine profile | Make or change a profile. See [Reference files](02-reference-files.md). |
| 3. Live meter | Watch watts, volts and amps live while you turn the dial. No grading, no report. See [Live meter](05-live-meter.md). |
| Probe comp (toolbar) | 6022BE only. Adjust the HV probe to the scope. See 3.8. |

## 3.7 What every button does

Point at a button in the program: the same text shows in the bar at the bottom of the window.

**Toolbar (top)**

| Button | What it does |
|---|---|
| **Open profile** | Open the machine profile (.csv) for the ESU model you test. Do this first. |
| **Save profile** | Save the profile after you change it on tab 1. Save it on the shared drive. |
| **START test** | Checks your inputs, shows the hookup checklist, then waits for you to key the ESU. Follow the colour banner. |
| **STOP** | Stops the test after the current burst. The results stay on the screen. |
| **Re-read row** | Measures the selected row again. Use it when one reading looks wrong, or after you fix the hookup. Click the row on tab 2 first. |
| **Re-run mode** | Clears every row of one mode and measures them all again. Use it after you fix the leads or the hookup for that mode. Click any row of the mode on tab 2 first. |
| **Force re-arm** | Use it only when the banner is stuck, for example on RELEASE THE PEDAL after you released it. The program gets ready for the next burst. Nothing is lost. |
| **Save report** | Saves the PDF report of all measured rows. Select CSV in the file type box to get the numbers for Excel. |
| **Probe comp** | Hantek 6022BE only. Adjusts the HV probe to the scope, so the voltage is correct at high frequency. Do it for a new probe, or when the three power numbers do not agree. Steps: guide section 3.8. |
| **Help** | Opens the guide (PDF). |

**Tab 2. Run — boxes**

| Box | What to type |
|---|---|
| **Unit S/N** | The serial number of the ESU. It goes on the report. You must fill it in. |
| **Coil turns** | How many times the ESU lead goes **through** the Pearson coil. |
| **V-tap mult** | Leave **1.0**. Change it only if the HV probe is across part of the load. |
| **Fire CH** | Leave **2**. The channel that sees the ESU start (the current coil). |
| **Headroom** | Leave **2**. Spare scope range, so a burst does not clip. |
| **Scope** | The scope on the bench: Hantek DSO2C50 or Hantek 6022BE. |
| **6022 CH1 probe** | 6022BE only: the ratio printed on the HV probe. |

**Tab 1. Machine profile**

| Button | What it does |
|---|---|
| **ENVELOPE  (modulated: blend / coag / fulg)** | Sets the selected rows to ENVELOPE capture. Use it for every mode that is not pure cut (blend, coag, fulgurate, spray). The service manual tells you which. |
| **direct  (CW: cut)** | Sets the selected rows to direct capture. Use it for pure cut (continuous wave) only. |
| **Add** | Adds one row for each setting of this mode, from the first setting to the last, at this step. |
| **Apply** | Puts the numbers above into every selected row. An empty box keeps the old value. |
| **Delete selected** | Deletes the selected rows from the profile. Save the profile to keep the change. |

**Tab 3. Live meter**

| Button | What it does |
|---|---|
| **Start live view** | Starts the live meter. Then key the ESU. Stop it before you press START test. |
| **Stop** | Stops the live meter, so the scope is free for a test. |
| **Save reading** | Adds the numbers on the screen to Documents\ESU Test\live_readings.csv (opens in Excel). Type a note first. |

## 3.8 Probe comp (6022BE only)

An HV probe must be adjusted ("compensated") to the scope it is used on.
If it is not, the voltage is wrong at ESU frequencies, and the three power numbers do not agree.
Do this one time for each new probe, and again if the three power numbers do not agree.

> **NOTE:** This works for **100:1** and **x10** probes. A **1000:1** probe makes the CAL signal too
> small to see. The program tells you so.

1. Make sure nothing is running (no test, no live meter).
2. On tab **2. Run**, set **Scope** to **Hantek 6022BE**.
3. Set **6022 CH1 probe** to the ratio printed on the probe.
4. Connect the probe to **CH1**. Put the probe tip on the scope **CAL** hook. Put the ground clip on the CAL ground.
5. Click **Probe comp** on the toolbar. A window opens. It shows "corner +x.x %" and a line.
6. Turn the small trimmer screw on the probe, slowly. Stop when the number is **green** (within ±2 %) and the line is flat.
7. Then click **Clear correction (trimmed flat)**.
   If you cannot get it green: click **Save as correction**. The program then corrects the voltage by itself.
8. Click **Close**.
