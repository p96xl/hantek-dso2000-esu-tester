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
| 3. Load convert | Change a spec to a load that your load bank can make. |
| 4. Live | Watch the watts live while you turn the dial. No grading, no report. |
| Probe comp (toolbar) | 6022BE only. Adjust the HV probe on the scope's CAL output. Do this when you get a new probe, and if the three power numbers do not agree. |
