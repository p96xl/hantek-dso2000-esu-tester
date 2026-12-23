# 1. Setup (one time per PC)

Do this one time on each PC. After that, go to [Run a test](03-running-a-test.md).

## 1.1 Get the programs

1. Go to the **Releases** page of this repository on GitHub.
2. Download `esu_test.exe`.
3. Put the files in a folder that you can find again (for example `Documents\ESU`).

You do not need to install Python. Everything is in the exe.

> **NOTE:** Windows can show "Windows protected your PC". Click **More info**, then **Run anyway**.
> The exe is not signed. This is normal for this program.

## 1.2 Install the USB driver — Hantek DSO2C50

The program talks to the scope over USB. Windows needs the WinUSB driver for this.

1. On the scope, push **Utility**. Go to **I/O**. Set **USB Device** to **Computer** (not Printer).
2. Connect the scope to the PC with the USB cable. Use the square USB port on the back of the scope.
3. Download **Zadig** from <https://zadig.akeo.ie>.
4. Start Zadig. Click **Options**, then **List All Devices**.
5. In the list, select the scope **USBTMC** interface.
6. Make sure that the driver on the right is **WinUSB**.
7. Click **Install Driver** (or **Replace Driver**). Wait until it shows "successful".

## 1.3 Install the USB driver — Hantek 6022BE

The 6022BE shows up as **two** different USB devices. Each one needs the driver.

1. Connect the 6022BE to the PC.
2. Start Zadig. Click **Options**, then **List All Devices**.
3. Select the device with USB ID **04B4 6022**. Set the driver to **WinUSB**. Click **Install Driver**.
4. Start `esu_test.exe`. On tab **2. Run**, set **Scope** to **Hantek 6022BE**.
    Go to tab **3. Live meter**. Click **Start live view**.
    It loads firmware into the scope. Then a red box says "No Windows driver for the scope". This is correct.
5. Go back to Zadig. Select **DSO-6022BE** (USB ID **04B5 6022**). Set **WinUSB**. Click **Install Driver**.
6. Click **Start live view** again. The text must change to "no output — key the ESU".

> **NOTE:** If you use PulseView, it loads different firmware. After PulseView, disconnect the
> 6022BE and connect it again before you use these programs.

## 1.4 Set up the scope channels (DSO2C50)

Do this on the scope front panel. The scope keeps these settings.

| Channel | Probe menu | Coupling |
|---|---|---|
| CH1 | The ratio printed on the HV probe (for example **100X** for a 100:1 probe) | DC |
| CH2 | **1X** | DC |

> **CAUTION:** The probe ratio on CH1 must be the same as the probe. If it is wrong, every voltage
> and every watt is wrong by that factor. The program does not know which probe you connected.

The 6022BE has no probe menu. Select the probe in the program (see [Run a test](03-running-a-test.md), 3.2 step 6).

## 1.5 Check that it works

1. Start `esu_test.exe`.
2. On tab **2. Run**, select the **Scope**.
3. Go to tab **3. Live meter**. Click **Start live view**.
4. The big text must change from "connecting…" to "no output — key the ESU". This means the PC sees the scope.
5. Click **Stop**.

If you see a red error box, go to [Troubleshooting](04-troubleshooting.md), section 4.1.
