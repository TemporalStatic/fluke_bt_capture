# fluke_bt_capture

![Fluke BT510 Meter](https://i.imgur.com/cqdAfjK.png)

A lightweight, reliable Linux CLI utility for downloading stored sequence data, DMM readings, and threshold settings from Fluke BT500‑series battery testers (e.g., BT510).  

---

## Features

- Detects and connects to Fluke BT500‑series testers over USB (FTDI cable).
- Downloads:
  - **Profiles (sequence recordings)** → saved as CSV files, one per site.
  - **DMM readings** (Battery, VDC, VAC, Ripple) → saved as a combined CSV.
  - **Threshold settings** → saved as a single CSV.
- Organizes everything neatly under a `captures/` directory:

---

## Requirements

This script is pure Python with minimal dependencies:

- Linux (any distro) with Python **3.9+**
- [pyserial](https://pypi.org/project/pyserial/) (`pip install pyserial`)

No vendor drivers are needed. The FTDI USB‑UART driver is already included in Linux kernels. 

---

## Installation

Clone the repo and install dependencies:

```bash
git clone https://github.com/TemporalStatic/fluke_bt_capture.git
cd fluke_bt_capture
pip install pyserial
```

---

## Usage

Run the script directly:

```bash
python3 fluke_bt_capture.py
```

You’ll be prompted to connect your meter and power it on:

```
Probing for Fluke BT500-series (FTDI). Plug it in if not already…

Detected serial device:
  Device       : /dev/ttyUSB0
  Manufacturer : FTDI
  Product      : FT232R USB UART
  VID:PID      : 0x0403:0x6001

Is this your Fluke BT5xx meter? [Y/n]:
```

Once confirmed, the script will:

- Connect to the meter and enter **REMOTE** mode.
- Download profiles, DMM readings, and thresholds.
- Save them under `captures/` folder in the same directory as the script

```
Success!
  [✓] Download has completed.
```
---

## Output

Stores each sequence reading in a separate CSV sorted by profile. Additionally saves the thresholds and meter readings.

  ```
  captures/
  └── fluke_bt510/
      ├── site1/
      │   ├── site1-UPS-1-1_2025_08_27.csv
      │ 	├── site1-UPS-1-2_2025_08_27.csv
      │   └── ...
      ├── site2/
      │   └── site2-UPS-1-1_2025_09_04.csv
      ├── readings/
      │   └── fluke_bt510_dmm_readings_2025_09_04.csv
      └── fluke_bt510_thresholds.csv
  ```




---

## License

MIT, do whatever you like, no warranty, no support, use at your own risk, not liable for what you do.

---

## Attribution

This tool is an independent personal project to add functionality for Linux systems to the meter we own and have relied on for years!   
This script is **not affiliated with, authorized by, or endorsed by Fluke Corporation in any way**.

---
