# 6. Maintainers

For the person who must change the program or build a new exe.
You need basic Python. You do not need to know Qt.

## 6.1 Files

| File | What is in it | Change it when |
|---|---|---|
| `esu_test.py` | **All** measurement, scope, grading, profile and report code. Also the command line. | A number, a scope command, or a file format must change. |
| `esu_wizard.py` | Only the wizard **window** (Qt / PySide6). It calls functions in `esu_test.py`. | A button, a label, a check before Start, a message. |
| `esu_meter.py` | The ESU Meter: 6022BE USB driver code, maths **and** its window. | The live meter must change. |
| `esu_live.py` | Command-line live view (DSO2C50). | Rarely. |
| `build.bat` | Builds `dist\esu_test.exe`. **Only** source of truth for the build. | A new library is needed. |
| `build_meter.bat` | Builds `dist\esu_meter.exe`. | Same. |
| `.github/workflows/release.yml` | Runs both `.bat` files on GitHub and attaches the exes to a Release. | Rarely. |
| `refs/README.md` | Profile format (for engineers). | A profile column is added. |
| `refs/dso2c50-scpi-commands.md` | Which DSO2C50 SCPI commands work and which lie. | You find a new scope quirk. |
| `docs/` | This guide. | Anything a technician sees changes. |

The top-level `README.md` has the engineering notes: why each method is used, and what failed.
Read "The parts that were actually hard" before you change any measurement code.

## 6.2 Run from source

```
pip install -r requirements.txt
python esu_test.py            # the wizard
python esu_meter.py           # the meter
python esu_test.py --help     # every command-line mode
```

## 6.3 Test (do this before every build)

No scope is needed.

```
python esu_test.py --demo        # must end with "demo OK"
python esu_meter.py --selftest   # must print "selftest OK"
```

`build.bat` runs `--demo` and `build_meter.bat` runs `--selftest`. A failed test stops the build.
If you change measurement code, add one `assert` to `demo()` (in `esu_test.py`) that fails when your change breaks.

## 6.4 Build the exes

**On your PC (Windows):**

1. Install Python 3.12 or 3.13 from python.org. Select "Add to PATH".
2. Open a Command Prompt in the repository folder.
3. Type `build.bat`. Wait (5–10 minutes the first time).
4. Type `build_meter.bat`.
5. The exes are in `dist\`.

**On GitHub (no Python needed):**

1. Push a tag: `git tag v2.0.1` then `git push origin v2.0.1`.
2. GitHub builds both exes and makes a Release with them and the PDF guide.
3. Or: **Actions** tab > **build-exe** > **Run workflow**. The exes are in the run's artifacts.

## 6.5 Remake the PDF guide

The PDF is made from the `docs/*.md` files:

```
pip install markdown
python docs/make_pdf.py          # writes docs/ESU-Tester-Guide.html, then prints it to PDF with Edge or Chrome
```

## 6.6 Rules that keep it safe

- **Measurement code is bench-verified.** Do not "clean it up" without a scope and a known-good ESU to re-check.
- **Never trust the scope's own `:MEASure` numbers** except `VPP` and `FREQuency` (for keying only). See the README section "When the scope lies".
- **Grade on `mean(v·i)`.** The other two power numbers are cross-checks.
- **Profiles stay off GitHub.** They are vendor service-manual data. `refs/*.csv` is in `.gitignore`.
- **Every message to a technician** is short, says what to do, and names the button. Copy the style in `docs/`.

## 6.7 Where the real profiles are

The profiles in use are **not** in this repository. Look on the bench shared drive.
If you cannot find them, a copy of each profile is in the `refs/` folder of the PC that built the last exe.
