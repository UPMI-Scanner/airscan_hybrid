# AirScan Hybrid Pro (`airscan_hybrid`)

A lightweight Python `curses` terminal dashboard and supervisor for `rtl_airband` on Linux (Debian / Ubuntu / BunsenLabs), built for reliable multi-day AM aviation (Airband) monitoring with an RTL-SDR dongle.

![AirScan Hybrid Pro](screenshot.png)

## What's New (Latest Updates)

- **1-Key Scan / Multichannel Mode Toggle (`[M]`):** Instantly switch between fast sequential Scan mode and zero-delay simultaneous Multichannel monitoring without editing config files.
- **Per-Frequency Attenuator (`[A]`):** Adjust attenuation individually per frequency to tame strong local interference or overload without deafening weaker distant aircraft.
- **In-App Add Frequency (`[N]`):** Add new aviation frequencies directly from inside the dashboard on the fly.
- **Auto-Restart Watchdog:** Continuously monitors `rtl_airband` and restarts automatically if the SDR process stalls or drops during multi-day runs.
- **Atomic Config & Memory Saves:** Writes state and frequency updates safely via atomic file replacement so power loss or crashes never corrupt your config.
- **72-Hour Automated Housekeeping:** Automatically prunes old recordings and logs after 3 days so disk space stays clean during 24/7 operation.

## Core Features

- **DSP Simultaneous Monitoring:** Tracks multiple active aviation frequencies inside your RTL-SDR bandwidth slice using `rtl_airband`.
- **Live Hit Tracking & Active Filtering:** Counts hits per channel, highlights active transmissions, and filters noisy channels.
- **Auto-Resizing Terminal UI & Crash Logging:** Fits any terminal size and logs errors.

## Installation & Running (Debian / Ubuntu / BunsenLabs)

Requires `python3` (3.10+) and a working `rtl_airband` install with an RTL-SDR dongle.

```bash
git clone https://[github.com/UPMI-Scanner/airscan_hybrid.git](https://github.com/UPMI-Scanner/airscan_hybrid.git)
cd airscan_hybrid
chmod +x hybrid_ui.py
./hybrid_ui.py
```

### Quick Controls

- **`[M]`** — Toggle Scan vs. Multichannel mode
- **`[A]`** — Toggle/adjust per-frequency attenuator
- **`[N]`** — Add a new frequency in-app
- **`[Q]`** — Cleanly stop `rtl_airband` and exit
