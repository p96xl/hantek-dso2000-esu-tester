# 4. Troubleshooting

Find your problem in the left column. Do the fixes in the order given. Stop when it works.

**First rule:** most wrong readings are a **hookup** problem, not an ESU problem.
Check the hookup before you write FAIL.

## 4.0 Quick hookup check (do this first, every time)

| # | Check | Correct |
|---|---|---|
| 1 | Which probe is on CH1? | The **HV probe**. |
| 2 | Which is on CH2? | The **Pearson coil**. |
| 3 | HV probe ground clip | On the **return** side of the load. |
| 4 | Leads through the coil | **One** lead only. |
| 5 | Passes through the coil | The same number as **Coil turns** in the program. |
| 6 | Load bank | The ohms that the banner shows. |
| 7 | DSO2C50 CH1 probe menu | The ratio printed on the HV probe. |
| 8 | Coupling, CH1 and CH2 | DC. |

## 4.1 The program cannot find or use the scope

| What you see | Cause | Fix |
|---|---|---|
| "SCOPE NOT FOUND" | Scope off, cable out, or wrong USB mode. | 1. Turn the scope on. 2. Check the USB cable (square port on the back). 3. DSO2C50: **Utility > I/O > USB Device = Computer**. |
| "SCOPE NOT FOUND" on a new PC | No driver. | Do [Setup](01-setup.md) 1.2 or 1.3. |
| "ANOTHER PROGRAM HAS THE SCOPE" | OpenHantek, PulseView, an old `esu_meter.exe`, or a second copy of this program is open. | Close the other program. Only one program can use the scope. |
| "The scope is in use (Live tab or Probe comp)" | Live view is running. | Tab 3: click **Stop**. |
| "THE SCOPE STOPPED ANSWERING" | USB link stuck. | Disconnect the USB cable. Wait 5 s. Connect it. Click **START test**. |
| Strange numbers after a crash (example: 4000 V/div, 12 kV) | Old replies are stuck in the scope. | Disconnect and connect the USB cable. The program clears the scope when it connects. |
| 6022BE: "Plug in the Hantek 6022BE" but it is connected | PulseView firmware is in the scope. | Disconnect the 6022BE. Connect it again. |
| 6022BE: "Windows will not let us open it" | Second driver step not done. | Do [Setup](01-setup.md) 1.3, step 5. |
| 6022BE: "Loading scope firmware…" for a long time | Scope stuck. | Disconnect and connect the 6022BE. |

## 4.2 A yellow warning strip shows

![A hookup warning](img/wizard-warning.png)

| Warning text | Cause | Fix |
|---|---|---|
| "current was UPSIDE DOWN" or "CURRENT IS BACKWARDS" | The Pearson coil is turned the wrong way, **or** the HV probe tip and ground clip are swapped. | Turn the coil around, or swap tip and clip. The watts shown are corrected, but fix the hookup. |
| "the three power numbers DISAGREE" + "REAL part matches the profile" | The load is correct. The voltage path has reactance (probe compensation, long leads). | The v·i number is correct. Make the leads short. 6022BE: do **Probe comp**. |
| "the three power numbers DISAGREE" + "REAL part is X ohm, not Y" | Hookup or setup is wrong. | Do the checks in 4.0, in order. The most common: **CH1 and CH2 swapped**, then **CH1 probe ratio**, then **coil turns**, then **load bank setting**. |
| "V/I = X Ω but Load says Y Ω" (Live meter) | Same as above. | Same as above. Also check **Load Ω** on tab 3. |
| "envelope varies NN% across this capture" | A modulated mode was captured as direct. | Set that mode to **ENVELOPE** in the profile (tab 1). Re-read the row. |
| "burst N DISCARDED" | You released the pedal too early. | Hold the pedal until the banner goes **red**. |
| "CHn UNDER-RANGED" | The signal is too small on the scope. The reading is too **high**. | Re-read the row (the next try uses a better range). If it shows again, put more turns of the lead through the coil and type the new number in **Coil turns**. |
| "CHn SATURATED" | The signal is too big for the scope range. The reading is too **low**. | Re-read the row. If it shows again on CH1, check the HV probe ratio. |
| "runs past the SCREEN edge but is not saturated" | Information only. | Nothing. The reading is good. |

## 4.3 The number is wrong, but there is no warning

| What you see | Most likely cause | Fix |
|---|---|---|
| Watts are about **10×** or **100×** wrong | CH1 probe ratio on the scope is not the probe ratio. | Set the CH1 probe menu to the HV probe ratio. (6022BE: **6022 CH1 probe** box.) |
| Watts are about **2×** or **3×** wrong | **Coil turns** is not the real number of passes. | Count the passes. Type the correct number. |
| Current is almost **zero**, voltage is good | Two leads go through the coil (they cancel), or the coil BNC is not connected. | Put only the active lead through the coil. Check the CH2 cable. |
| Voltage is almost zero, current is good | HV probe not connected, or tip and clip both on the same side of the load. | Tip on active side, clip on return side. |
| All rows FAIL by a similar percent | Wrong load setting, or wrong profile. | Check the load bank. Check the model name on tab 1. |
| All rows of one mode FAIL | Wrong leads / jacks for that mode, or wrong load (bipolar often uses a different load). | Read the wiring on the banner. Check the load bank. |
| Low settings read high, high settings OK | The signal is too small at low settings. | Add coil turns (see 4.2, "UNDER-RANGED"). |
| Blend / coag readings jump a lot | Mode set to **direct**. | Set the mode to **ENVELOPE** in the profile. |
| Frequency is not about the ESU carrier (example: 989 kHz on a 4 MHz ESU) | Modulated mode, short window. | Same as above. The watts from ENVELOPE are correct. |

## 4.4 The run does not move

| What you see | Cause | Fix |
|---|---|---|
| Green "PRESS THE PEDAL", you fire, nothing happens | The ESU does not make output (no load, wrong jack, setting too low), or CH2 sees no current. | Check the leads and the load. Check that the lead goes through the coil. Check **Fire CH** = 2. |
| Banner stuck on red "RELEASE THE PEDAL" | The program did not see the release. | Click **Force re-arm**. |
| Banner stuck on BASELINING | You fired during baselining. | Release the pedal. Wait. |
| START test is grey | No profile is open, or a run / live view is running. | Open a profile. Stop the other run. |
| Save report is grey | Nothing is measured yet. | Measure at least one row. |

## 4.5 Files

| What you see | Cause | Fix |
|---|---|---|
| "Could not write … (is it open in Excel?)" | The file is open in Excel or a PDF viewer. | Close the file. Save again. |
| "Not a machine profile" | The CSV columns are wrong, or it was saved as `.xlsx`. | Compare it with `refs/examples/example-minmax.csv`. Save as **CSV**. See [Reference files](02-reference-files.md). |
| Rows are orange on tab 1 | No expected watts on those rows. | Type the spec. Click **Apply**. |
| "SKIPPED … not covered" (command line) | The setting is outside the profile table. | Add rows for those settings to the profile. |

## 4.6 Still not fixed

1. Copy the text in the black log box at the bottom of tab 2 (click in it, **Ctrl+A**, **Ctrl+C**).
2. Paste it into the work order or an email.
3. Write down: the scope model, the profile name, the hookup, and what you did.
4. Read [Maintainers](06-maintainers.md) for where the deeper notes are.
