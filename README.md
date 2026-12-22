# AirScan Hybrid Pro (`airscan_hybrid`)

A lightweight Python `curses` terminal dashboard and supervisor for `rtl_airband` on Linux (Debian / Ubuntu / BunsenLabs), built for reliable multi-day AM aviation (Airband) monitoring with single or dual RTL-SDR dongles.

![AirScan Hybrid Pro](screenshot.png)

## Features

- **1-Key Scan / Multichannel Mode Toggle (`[M]`):** Switch between fast sequential Scan mode and zero-delay simultaneous Multichannel monitoring without editing config files.
- **Per-Frequency Attenuator (`[A]`):** Cycle per-channel SNR squelch attenuation (`OFF`, `+6 dB`, `+12 dB`, `+18 dB`) to tame local interference without deafening distant aircraft.
- **In-App Channel Management (`[N]` / `[D]` / `[L]`):** Add new frequencies, delete channels with confirmation, or toggle channel lockouts directly from the dashboard.
- **Live RF Gain & Squelch Tuning (`[G/g]` / `[+/-]`):** Adjust base squelch SNR threshold and RF gain on the fly with instant atomic config rebuild and reload.
- **Watchdog with Exponential Backoff:** Continuously supervises `rtl_airband` (`-f -e`), surfaces backend errors directly in the status log, and restarts automatically with backoff if the SDR drops.
- **Atomic Config & Settings Persistence:** Writes `settings.json`, `rtl_airband.conf`, and `channels.csv` updates via `fsync` + atomic replace so power loss or crashes never corrupt files.
- **Automated Recording Housekeeping:** Periodically prunes old recordings based on `retention_hours` in `settings.json` (default: 72 hours; `0` disables).
- **Live Hit Tracking, SNR Meters & Sorting (`[S]`):** Tracks session hits, last-active timestamps, live SNR bars, and keeps cursor selection pinned to the chosen channel across live re-sorting.

## Installation & Running (Debian / Ubuntu / BunsenLabs)

Requires `python3` (3.10+) and a working `rtl_airband` install with an RTL-SDR dongle.

```bash
git clone https://github.com/UPMI-Scanner/airscan_hybrid.git
cd airscan_hybrid
chmod +x hybrid_ui.py
./hybrid_ui.py
```

### CLI Options

- `./hybrid_ui.py --check-config` — Validate `settings.json` and `channels.csv`, generate `rtl_airband.conf`, and exit.
- `./hybrid_ui.py --no-resize` — Launch without sending the terminal resize escape sequence.
- `./hybrid_ui.py --version` — Display version and exit.

### Controls

- **`[↑/↓]` / `[PgUp/PgDn]` / `[Home/End]`** — Navigate channel list
- **`[N]`** — Add a new frequency to `channels.csv`
- **`[D]`** — Delete the selected frequency (with confirmation)
- **`[M]`** — Toggle Scan vs. Multichannel mode
- **`[A]`** — Cycle per-frequency attenuator (`OFF` / `+6` / `+12` / `+18 dB`)
- **`[L]`** or **`[Space]`** — Toggle channel lockout/skip
- **`[S]`** — Cycle sort order (`Freq` / `Hits` / `Recent`)
- **`[+]` / `[-]`** — Adjust base squelch SNR threshold (`±1.0 dB`)
- **`[G]` / `[g]`** — Adjust RF gain (`±1.0 dB`)
- **`[R]`** — Reset session hit counters
- **`[Q]`** — Cleanly stop `rtl_airband` and exit

## Testing & Building `libengine.so`

Run the automated test suite (no SDR hardware required):

```bash
python3 -m unittest discover -s tests -v
```

Rebuild the optional C RTL-SDR probe library (`libengine.so`, requires `librtlsdr-dev`):

```bash
gcc -Wall -Wextra -Werror -O2 -fPIC -shared -o libengine.so dsp_engine.c -lrtlsdr
```
