# ESU Tester — Guide

This guide tells you how to test the output power of an electrosurgical unit (ESU).
You use a Hantek oscilloscope, a high-voltage (HV) probe, a Pearson current coil and a load bank.

Read the documents in this order. Each one is short.

| # | Document | Read it when |
|---|---|---|
| 1 | [Setup](01-setup.md) | You use a new PC, or the program does not find the scope. |
| 2 | [Reference files](02-reference-files.md) | You must test a machine model that has no profile yet. |
| 3 | [Run a test](03-running-a-test.md) | You test an ESU. **Most people only need this one.** Section 3.7 explains every button. |
| 4 | [Troubleshooting](04-troubleshooting.md) | A number looks wrong, or a yellow warning shows. |
| 5 | [Live meter (V / A / W)](05-live-meter.md) | You only want to see the output live. You do not need a report. |
| 6 | [Maintainers](06-maintainers.md) | You must change the program or build a new exe. |

A printable copy of all six is in [ESU-Tester-Guide.pdf](ESU-Tester-Guide.pdf).
In the program, click **Help** on the toolbar to open it.

## The program

There is one program: `esu_test.exe`. It works with the Hantek DSO2C50 **and** the 6022BE.

| Tab | What it does |
|---|---|
| 1. Machine profile | Make or open the spec for one machine model. |
| 2. Run | Walks you through every mode and setting. Grades each point PASS/FAIL. Makes a PDF report. |
| 3. Live meter | Shows watts, volts, amps and frequency live, with a graph. No PASS/FAIL. |

## Words used in this guide

| Word | Meaning |
|---|---|
| ESU | The electrosurgical generator under test. |
| Key / fire | Push the ESU footswitch (pedal) so that the ESU makes output. |
| Load | The resistor bank that the ESU output goes into. Unit: ohm (Ω). |
| Profile | A `.csv` file. It lists the modes, settings and expected watts for one machine model. |
| CH1, CH2 | Scope channel 1 and channel 2. |
| Turns | How many times the ESU lead goes **through** the Pearson coil. |

> **WARNING — HIGH VOLTAGE.** ESU output is more than 1000 V peak.
> Never connect a scope channel directly to the ESU output. Always use the HV probe on CH1.
> Always put the HV probe ground clip on the **return** side of the load.
