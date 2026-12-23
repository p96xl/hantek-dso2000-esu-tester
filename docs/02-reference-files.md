# 2. Reference files (machine profiles)

A **profile** is one `.csv` file for one machine **model**. It tells the program:

- which modes to test (cut, coag, blend, bipolar …),
- which dial settings to test,
- the load in ohms for each mode,
- the expected watts and the tolerance,
- how to capture the mode (direct or envelope),
- (optional) how to connect the leads.

You make a profile **one time** per machine model. You use it again for every unit of that model.
Keep profiles on a shared drive so that all technicians use the same file.

> **CAUTION:** Use the profile for the **correct model**. A profile for a different model can give a
> PASS that is wrong. The model name is printed on the report. Check it.

Profiles are not on GitHub. The numbers come from vendor service manuals.
Two made-up examples are in `refs/examples/`.

## 2.1 Get the numbers from the service manual

Find these in the service manual of the ESU. Write them down before you start.

1. The **power output vs. setting** table or graph, for each mode.
2. The **load** (in ohms) that each mode was measured into. Bipolar often uses a different load.
3. The **tolerance**. Example: "±20 %" or "17–25 W".
4. Which modes are **modulated** (blend, coag, fulgurate, spray). Pure **cut** is not modulated.

## 2.2 Make a profile in the program (recommended)

![Tab 1, machine profile](img/wizard-profile.png)

1. Start `esu_test.exe`. Go to tab **1. Machine profile**.
2. Type the machine model in **Model / label**. Example: `Ellman Surgitron 4.0 Dual RF 120 IEC`.
3. Select how the manual writes the spec:
    - **min – max** if the manual gives a range ("25 – 37 W").
    - **nominal ± %** if the manual gives a value and a percent ("31 W ± 20 %").
4. Add each mode. In **Add a mode**:
    1. Type the mode name. Example: `cut`.
    2. Type the first setting, the last setting and the step. Example: `0` to `100` step `10`.
    3. Type the load in ohms. Example: `500`.
    4. Click **Add**. One row shows for each setting.
5. Do step 4 again for each mode.
6. Type the expected watts:
    1. Click a row. To select more rows, hold **Shift** or **Ctrl** and click.
    2. Type **Min W** and **Max W** (or **Nominal W** and **± %**).
    3. Click **Apply**.
    4. Do this for all rows. A row with no spec is **orange**.
7. Set the capture method for each **modulated** mode:
    1. Select all rows of that mode.
    2. Click **ENVELOPE**.
    3. Cut (CW) stays **direct**.
8. (Optional) Type the lead connections. Select the first row of a mode. Type in **wiring**. Click **Apply**.
   Example: `Active -> right MONOPOLAR jack; return -> REM jack`.
   The run screen shows "CHANGE THE LEADS" when this text changes from one row to the next.
9. Click **Save profile** on the toolbar. Save it on the shared drive.
   Name it after the model. Example: `ellman-surgitron-4.0.csv`.

> **NOTE:** Keep the **setting 0 = 0 W** row of each mode. It helps the program grade the low settings.
> The program does not ask you to fire at setting 0.

## 2.3 Make a profile in Excel (other method)

1. Copy `refs/examples/example-minmax.csv` (or `example-pct.csv`).
2. Open the copy in Excel. Change the numbers. Save as **CSV**.
3. Open it in the program to check it (toolbar: **Open profile**).

The columns:

| Column | Must have? | What to type |
|---|---|---|
| `model` | Yes | The machine model. It is printed on the report. |
| `mode` | Yes | The mode name. Example: `cut`, `coag`, `bipolar`. |
| `setting` | Yes | The dial setting (number). |
| `load_ohm` | Yes | The load for this mode, in ohms. |
| `min_W`, `max_W` | One pair | The watt range. |
| `expected_W`, `tol_pct` | One pair | The nominal watts and the tolerance in %. Use this pair **or** `min_W`,`max_W`, not both. |
| `envelope` | No | `1` for a modulated mode (blend / coag / fulg). `0` or empty for cut. |
| `wiring` | No | Lead connections. The run banner shows it. |

## 2.4 Rules

- Use **one** file for each model. Put all modes of that model in the same file.
- The mode name on the front panel and in the manual can be different. Use the front-panel name.
- You can test settings that are not in the table. The program interpolates between rows.
  It does **not** grade settings outside the table.
- The spec load is a load you cannot make (example: 75 Ω)? Use tab **3. Load convert**.
  It writes a new profile at a load you can make. Read the red text on that tab before you use it.
