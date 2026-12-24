#!/usr/bin/env python3
"""AirScan Hybrid Pro — Modernized Curses Dashboard for RTLSDR-Airband."""

from __future__ import annotations

import argparse
import codecs
import copy
import csv
import curses
import json
import os
import pty
import queue
import re
import select
import shutil
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

APP_VERSION = "2.2.0"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CSV_FILE = os.path.join(BASE_DIR, "channels.csv")
CONF_FILE = os.path.join(BASE_DIR, "rtl_airband.conf")
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
REC_DIR = os.path.join(BASE_DIR, "recordings")

ATT_STEPS = (0, 6, 12, 18)  # Per-frequency SNR attenuator steps (dB)
RTL_SDR_USB_IDS = {("0bda", "2832"), ("0bda", "2838")}
ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
CURSOR_POS_RE = re.compile(r"^\x1B\[(?:(\d+);(\d+))?[Hf]$")
SCAN_READING_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*/\s*(-?\d+(?:\.\d+)?)\s*(\*?)\s+(\d{2,4}\.\d{1,4})\b")
MC_READING_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*/\s*(-?\d+(?:\.\d+)?)\s*(\*?)")
TRAILING_SCAN_PARTIAL_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*/\s*(-?\d+(?:\.\d+)?)\s*\*?\s*$")
FREQ_TOKEN_RE = re.compile(r"\b(\d{2,4}\.\d{2,4})\b")
INCOMPLETE_ANSI_RE = re.compile(r"\x1B(?:\[[0-?]*[ -/]*)?$")
SERIAL_CFG_RE = re.compile(r'serial\s*=\s*"([^"]+)"')

WATCHDOG_MIN_BACKOFF = 3.0
WATCHDOG_MAX_BACKOFF = 30.0
WATCHDOG_HEALTHY_SECS = 30.0

# Semantic curses color pair IDs (1..16; safe on all 8-color and 256-color terminals)
PAIR_BASE = 1
PAIR_HEADER = 2
PAIR_ACCENT = 3
PAIR_BORDER = 4
PAIR_ACTIVE = 5
PAIR_GOOD = 6
PAIR_WARN = 7
PAIR_ALERT = 8
PAIR_BADGE = 9
PAIR_LOG = 10
PAIR_MUTED = 11
PAIR_SELECTED = 12
PAIR_SEL_ACCENT = 13
PAIR_SEL_GOOD = 14
PAIR_SEL_WARN = 15
PAIR_SEL_ALERT = 16


@dataclass(frozen=True)
class Theme:
    key: str
    name: str
    description: str
    palette_256: Dict[int, Tuple[int, int]]
    palette_8: Dict[int, Tuple[int, int]]
    divider: str = "─"
    meter_fill: str = "█"
    meter_empty: str = "░"
    cursor: str = "▸"
    active_icon: str = "●"


def _make_palette(
    *,
    bg: int,
    sel_bg: int,
    base: int,
    header: Tuple[int, int],
    accent: int,
    border: int,
    active: Tuple[int, int],
    good: int,
    warn: int,
    alert: int,
    badge: Tuple[int, int],
    log: int,
    muted: int,
    sel_base: Optional[int] = None,
    sel_accent: Optional[int] = None,
    sel_good: Optional[int] = None,
    sel_warn: Optional[int] = None,
    sel_alert: Optional[int] = None,
) -> Dict[int, Tuple[int, int]]:
    return {
        PAIR_BASE: (base, bg),
        PAIR_HEADER: header,
        PAIR_ACCENT: (accent, bg),
        PAIR_BORDER: (border, bg),
        PAIR_ACTIVE: active,
        PAIR_GOOD: (good, bg),
        PAIR_WARN: (warn, bg),
        PAIR_ALERT: (alert, bg),
        PAIR_BADGE: badge,
        PAIR_LOG: (log, bg),
        PAIR_MUTED: (muted, bg),
        PAIR_SELECTED: (base if sel_base is None else sel_base, sel_bg),
        PAIR_SEL_ACCENT: (accent if sel_accent is None else sel_accent, sel_bg),
        PAIR_SEL_GOOD: (good if sel_good is None else sel_good, sel_bg),
        PAIR_SEL_WARN: (warn if sel_warn is None else sel_warn, sel_bg),
        PAIR_SEL_ALERT: (alert if sel_alert is None else sel_alert, sel_bg),
    }


THEMES: Dict[str, Theme] = {
    "classic": Theme(
        key="classic",
        name="Classic AirScan",
        description="Original cyan & green on default terminal bg",
        divider="─",
        meter_fill="█",
        meter_empty="░",
        cursor="▸",
        active_icon="●",
        palette_256=_make_palette(
            bg=-1,
            sel_bg=236,
            base=255,
            header=(16, 45),
            accent=51,
            border=37,
            active=(16, 46),
            good=46,
            warn=226,
            alert=203,
            badge=(16, 220),
            log=177,
            muted=245,
        ),
        palette_8=_make_palette(
            bg=-1,
            sel_bg=-1,
            base=curses.COLOR_WHITE,
            header=(curses.COLOR_BLACK, curses.COLOR_CYAN),
            accent=curses.COLOR_CYAN,
            border=curses.COLOR_CYAN,
            active=(curses.COLOR_BLACK, curses.COLOR_GREEN),
            good=curses.COLOR_GREEN,
            warn=curses.COLOR_YELLOW,
            alert=curses.COLOR_RED,
            badge=(curses.COLOR_BLACK, curses.COLOR_YELLOW),
            log=curses.COLOR_MAGENTA,
            muted=curses.COLOR_WHITE,
        ),
    ),
    "radar": Theme(
        key="radar",
        name="ATC Radar",
        description="Phosphor green aviation radar scope",
        divider="━",
        meter_fill="▰",
        meter_empty="▱",
        cursor="►",
        active_icon="◉",
        palette_256=_make_palette(
            bg=232,
            sel_bg=22,
            base=120,
            header=(16, 40),
            accent=46,
            border=28,
            active=(16, 82),
            good=82,
            warn=220,
            alert=196,
            badge=(16, 178),
            log=114,
            muted=65,
            sel_base=194,
            sel_accent=82,
            sel_good=154,
            sel_warn=226,
            sel_alert=203,
        ),
        palette_8=_make_palette(
            bg=curses.COLOR_BLACK,
            sel_bg=curses.COLOR_BLACK,
            base=curses.COLOR_GREEN,
            header=(curses.COLOR_BLACK, curses.COLOR_GREEN),
            accent=curses.COLOR_GREEN,
            border=curses.COLOR_GREEN,
            active=(curses.COLOR_BLACK, curses.COLOR_GREEN),
            good=curses.COLOR_GREEN,
            warn=curses.COLOR_YELLOW,
            alert=curses.COLOR_RED,
            badge=(curses.COLOR_BLACK, curses.COLOR_YELLOW),
            log=curses.COLOR_GREEN,
            muted=curses.COLOR_GREEN,
        ),
    ),
    "cockpit": Theme(
        key="cockpit",
        name="Cockpit Amber",
        description="Warm night-vision flight deck avionics",
        divider="─",
        meter_fill="█",
        meter_empty="░",
        cursor="▸",
        active_icon="◆",
        palette_256=_make_palette(
            bg=233,
            sel_bg=58,
            base=223,
            header=(16, 214),
            accent=214,
            border=130,
            active=(16, 220),
            good=220,
            warn=208,
            alert=196,
            badge=(16, 208),
            log=179,
            muted=137,
            sel_base=230,
            sel_accent=220,
            sel_good=226,
            sel_warn=214,
            sel_alert=203,
        ),
        palette_8=_make_palette(
            bg=curses.COLOR_BLACK,
            sel_bg=curses.COLOR_BLACK,
            base=curses.COLOR_YELLOW,
            header=(curses.COLOR_BLACK, curses.COLOR_YELLOW),
            accent=curses.COLOR_YELLOW,
            border=curses.COLOR_YELLOW,
            active=(curses.COLOR_BLACK, curses.COLOR_YELLOW),
            good=curses.COLOR_GREEN,
            warn=curses.COLOR_YELLOW,
            alert=curses.COLOR_RED,
            badge=(curses.COLOR_BLACK, curses.COLOR_RED),
            log=curses.COLOR_YELLOW,
            muted=curses.COLOR_WHITE,
        ),
    ),
    "midnight": Theme(
        key="midnight",
        name="Midnight Glass",
        description="Modern slate & sky-blue glass cockpit",
        divider="─",
        meter_fill="█",
        meter_empty="░",
        cursor="▸",
        active_icon="●",
        palette_256=_make_palette(
            bg=234,
            sel_bg=24,
            base=254,
            header=(16, 39),
            accent=75,
            border=60,
            active=(16, 48),
            good=48,
            warn=221,
            alert=203,
            badge=(16, 221),
            log=117,
            muted=244,
            sel_base=231,
            sel_accent=117,
            sel_good=84,
            sel_warn=221,
            sel_alert=210,
        ),
        palette_8=_make_palette(
            bg=curses.COLOR_BLACK,
            sel_bg=curses.COLOR_BLACK,
            base=curses.COLOR_WHITE,
            header=(curses.COLOR_WHITE, curses.COLOR_BLUE),
            accent=curses.COLOR_CYAN,
            border=curses.COLOR_BLUE,
            active=(curses.COLOR_BLACK, curses.COLOR_GREEN),
            good=curses.COLOR_GREEN,
            warn=curses.COLOR_YELLOW,
            alert=curses.COLOR_RED,
            badge=(curses.COLOR_BLACK, curses.COLOR_YELLOW),
            log=curses.COLOR_CYAN,
            muted=curses.COLOR_WHITE,
        ),
    ),
    "cyber": Theme(
        key="cyber",
        name="Synthwave",
        description="Neon magenta & cyan night-wave palette",
        divider="═",
        meter_fill="▓",
        meter_empty="░",
        cursor="»",
        active_icon="◆",
        palette_256=_make_palette(
            bg=233,
            sel_bg=53,
            base=255,
            header=(231, 162),
            accent=51,
            border=97,
            active=(16, 51),
            good=49,
            warn=226,
            alert=197,
            badge=(16, 213),
            log=213,
            muted=103,
            sel_base=231,
            sel_accent=51,
            sel_good=49,
            sel_warn=226,
            sel_alert=204,
        ),
        palette_8=_make_palette(
            bg=curses.COLOR_BLACK,
            sel_bg=curses.COLOR_BLACK,
            base=curses.COLOR_WHITE,
            header=(curses.COLOR_WHITE, curses.COLOR_MAGENTA),
            accent=curses.COLOR_CYAN,
            border=curses.COLOR_MAGENTA,
            active=(curses.COLOR_BLACK, curses.COLOR_CYAN),
            good=curses.COLOR_GREEN,
            warn=curses.COLOR_YELLOW,
            alert=curses.COLOR_RED,
            badge=(curses.COLOR_BLACK, curses.COLOR_MAGENTA),
            log=curses.COLOR_MAGENTA,
            muted=curses.COLOR_WHITE,
        ),
    ),
    "nord": Theme(
        key="nord",
        name="Arctic Nord",
        description="Calm polar frost colors for long sessions",
        divider="─",
        meter_fill="■",
        meter_empty="·",
        cursor="▸",
        active_icon="●",
        palette_256=_make_palette(
            bg=235,
            sel_bg=238,
            base=253,
            header=(235, 110),
            accent=110,
            border=60,
            active=(235, 108),
            good=108,
            warn=179,
            alert=174,
            badge=(235, 179),
            log=139,
            muted=245,
            sel_base=255,
            sel_accent=117,
            sel_good=150,
            sel_warn=222,
            sel_alert=210,
        ),
        palette_8=_make_palette(
            bg=curses.COLOR_BLACK,
            sel_bg=curses.COLOR_BLACK,
            base=curses.COLOR_WHITE,
            header=(curses.COLOR_BLACK, curses.COLOR_CYAN),
            accent=curses.COLOR_CYAN,
            border=curses.COLOR_BLUE,
            active=(curses.COLOR_BLACK, curses.COLOR_GREEN),
            good=curses.COLOR_GREEN,
            warn=curses.COLOR_YELLOW,
            alert=curses.COLOR_RED,
            badge=(curses.COLOR_BLACK, curses.COLOR_YELLOW),
            log=curses.COLOR_MAGENTA,
            muted=curses.COLOR_WHITE,
        ),
    ),
    "high_contrast": Theme(
        key="high_contrast",
        name="High Contrast",
        description="Maximum legibility for bright environments",
        divider="═",
        meter_fill="█",
        meter_empty="·",
        cursor="►",
        active_icon="●",
        palette_256=_make_palette(
            bg=16,
            sel_bg=25,
            base=231,
            header=(16, 231),
            accent=51,
            border=250,
            active=(16, 46),
            good=46,
            warn=226,
            alert=196,
            badge=(16, 226),
            log=231,
            muted=249,
            sel_base=231,
            sel_accent=51,
            sel_good=46,
            sel_warn=226,
            sel_alert=203,
        ),
        palette_8=_make_palette(
            bg=curses.COLOR_BLACK,
            sel_bg=curses.COLOR_BLACK,
            base=curses.COLOR_WHITE,
            header=(curses.COLOR_BLACK, curses.COLOR_WHITE),
            accent=curses.COLOR_CYAN,
            border=curses.COLOR_WHITE,
            active=(curses.COLOR_BLACK, curses.COLOR_GREEN),
            good=curses.COLOR_GREEN,
            warn=curses.COLOR_YELLOW,
            alert=curses.COLOR_RED,
            badge=(curses.COLOR_BLACK, curses.COLOR_YELLOW),
            log=curses.COLOR_WHITE,
            muted=curses.COLOR_WHITE,
        ),
    ),
}

THEME_ORDER: Tuple[str, ...] = tuple(THEMES.keys())
DEFAULT_THEME = "classic"

DEFAULT_SETTINGS: Dict[str, Any] = {
    "dual_dongle_mode": False,
    "rx_mode": "scan",
    "theme": DEFAULT_THEME,
    "retention_hours": 72,
    "locked_out": [],
    "attenuated": {},
    "device_1": {"name": "AIR", "device": 'serial = "AIR";', "gain": 33.0, "squelch": 19.0},
    "device_2": {"name": "SDR2", "device": 'serial = "SDR2";', "gain": 33.0, "squelch": 19.0},
}


def normalize_theme_key(value: Any) -> str:
    """Normalize a theme name to a valid key in THEMES, falling back to DEFAULT_THEME."""
    if not isinstance(value, str):
        return DEFAULT_THEME
    cleaned = value.strip().lower().replace("-", "_").replace(" ", "_")
    return cleaned if cleaned in THEMES else DEFAULT_THEME


def get_theme(theme_key: Any) -> Theme:
    return THEMES[normalize_theme_key(theme_key)]


def cycle_theme_key(current_key: str, step: int = 1) -> str:
    cur = normalize_theme_key(current_key)
    idx = THEME_ORDER.index(cur)
    return THEME_ORDER[(idx + step) % len(THEME_ORDER)]


def apply_theme(
    theme_key: Any,
    stdscr: Optional[curses.window] = None,
    use_default_bg_ok: bool = True,
) -> Tuple[Theme, bool]:
    """Initialize curses color pairs for theme_key. Returns (Theme, use_underline_sel)."""
    theme = get_theme(theme_key)
    if not curses.has_colors():
        return theme, True

    use_256 = getattr(curses, "COLORS", 0) >= 256
    palette = theme.palette_256 if use_256 else theme.palette_8
    for pair_id, (fg, bg) in palette.items():
        eff_fg = fg if (fg >= 0 or use_default_bg_ok) else curses.COLOR_WHITE
        eff_bg = bg if (bg >= 0 or use_default_bg_ok) else curses.COLOR_BLACK
        try:
            curses.init_pair(pair_id, eff_fg, eff_bg)
        except curses.error:
            pass

    if stdscr is not None:
        try:
            stdscr.bkgd(" ", curses.color_pair(PAIR_BASE))
        except curses.error:
            pass

    base_bg = palette[PAIR_BASE][1]
    sel_bg = palette[PAIR_SELECTED][1]
    use_underline_sel = (sel_bg == base_bg)
    return theme, use_underline_sel


class ConfigError(ValueError):
    """Raised when channel/settings configuration cannot produce a valid airband config."""


def _atomic_write_text(path: str, content: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def escape_libconfig_str(value: str) -> str:
    """Escape a string for safe inclusion inside libconfig double quotes."""
    cleaned = value.replace("\r", " ").replace("\n", " ").replace("\x00", "").strip()
    return cleaned.replace("\\", "\\\\").replace('"', '\\"')


def normalize_freq_key(value: Any) -> Optional[str]:
    """Normalize a frequency in MHz to a canonical '%.3f' key, or None if invalid."""
    try:
        freq = float(str(value).strip())
        if not (0.0 < freq < 100000.0):
            return None
        return f"{freq:.3f}"
    except (ValueError, TypeError):
        return None


def _extract_configured_serials(settings: Optional[Dict[str, Any]]) -> Set[str]:
    serials: Set[str] = set()
    if not isinstance(settings, dict):
        return serials
    for dev_key in ("device_1", "device_2"):
        dev_cfg = settings.get(dev_key)
        if isinstance(dev_cfg, dict):
            dev_str = str(dev_cfg.get("device", ""))
            m = SERIAL_CFG_RE.search(dev_str)
            if m:
                serials.add(m.group(1).strip())
    return serials


def probe_sdr_hardware(settings: Optional[Dict[str, Any]] = None, usb_dir: str = "/sys/bus/usb/devices") -> str:
    """Passively probe USB sysfs for RTL-SDR dongles without claiming USB interfaces."""
    found: List[str] = []
    configured_serials = _extract_configured_serials(settings)
    if os.path.isdir(usb_dir):
        try:
            entries = os.listdir(usb_dir)
        except OSError:
            entries = []
        for name in entries:
            dev_path = os.path.join(usb_dir, name)
            vid_path = os.path.join(dev_path, "idVendor")
            pid_path = os.path.join(dev_path, "idProduct")
            ser_path = os.path.join(dev_path, "serial")
            vid = pid = ser = ""
            try:
                if os.path.isfile(vid_path) and os.path.isfile(pid_path):
                    with open(vid_path, encoding="utf-8", errors="ignore") as vf:
                        vid = vf.read().strip().lower()
                    with open(pid_path, encoding="utf-8", errors="ignore") as pf:
                        pid = pf.read().strip().lower()
                if os.path.isfile(ser_path):
                    with open(ser_path, encoding="utf-8", errors="ignore") as sf:
                        ser = sf.read().strip()
            except OSError:
                continue

            is_rtlsdr = (vid, pid) in RTL_SDR_USB_IDS
            is_known_ser = bool(ser) and (
                ser in configured_serials or ser in ("AIR", "OP25") or "RTL" in ser.upper()
            )
            if is_rtlsdr or is_known_ser:
                found.append(ser if ser else f"{vid}:{pid}")

    if found:
        return f"USB SDRs: {', '.join(sorted(set(found)))}"
    return "RTL-SDR Ready"


def _merge_device_cfg(default_dev: Dict[str, Any], raw_dev: Any) -> Dict[str, Any]:
    merged = copy.deepcopy(default_dev)
    if not isinstance(raw_dev, dict):
        return merged
    if isinstance(raw_dev.get("name"), str) and raw_dev["name"].strip():
        merged["name"] = raw_dev["name"].strip()
    if isinstance(raw_dev.get("device"), str) and raw_dev["device"].strip():
        merged["device"] = raw_dev["device"].strip()
    try:
        merged["gain"] = max(0.0, min(49.6, float(raw_dev.get("gain", merged["gain"]))))
    except (ValueError, TypeError):
        pass
    try:
        merged["squelch"] = max(1.0, min(50.0, float(raw_dev.get("squelch", merged["squelch"]))))
    except (ValueError, TypeError):
        pass
    return merged


def load_settings() -> Dict[str, Any]:
    if not os.path.exists(SETTINGS_FILE):
        defaults = copy.deepcopy(DEFAULT_SETTINGS)
        save_settings(defaults)
        return defaults
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        s = copy.deepcopy(DEFAULT_SETTINGS)
        if isinstance(data, dict):
            s["dual_dongle_mode"] = bool(data.get("dual_dongle_mode", s["dual_dongle_mode"]))
            rx_mode = str(data.get("rx_mode", s["rx_mode"])).strip().lower()
            s["rx_mode"] = rx_mode if rx_mode in ("scan", "multichannel") else "scan"
            s["theme"] = normalize_theme_key(data.get("theme", s["theme"]))
            try:
                s["retention_hours"] = max(0, int(data.get("retention_hours", s["retention_hours"])))
            except (ValueError, TypeError):
                pass

            clean_locked: Set[str] = set()
            raw_locked = data.get("locked_out", [])
            if isinstance(raw_locked, list):
                for item in raw_locked:
                    nf = normalize_freq_key(item)
                    if nf:
                        clean_locked.add(nf)
            s["locked_out"] = sorted(clean_locked)

            clean_att: Dict[str, int] = {}
            raw_att = data.get("attenuated", {})
            if isinstance(raw_att, dict):
                for k, v in raw_att.items():
                    nf = normalize_freq_key(k)
                    try:
                        att_val = int(v)
                    except (ValueError, TypeError):
                        continue
                    if nf and att_val > 0:
                        clean_att[nf] = att_val
            s["attenuated"] = clean_att

            s["device_1"] = _merge_device_cfg(DEFAULT_SETTINGS["device_1"], data.get("device_1"))
            s["device_2"] = _merge_device_cfg(DEFAULT_SETTINGS["device_2"], data.get("device_2"))
        return s
    except (json.JSONDecodeError, OSError):
        return copy.deepcopy(DEFAULT_SETTINGS)


def save_settings(settings: Dict[str, Any]) -> None:
    clean = {k: v for k, v in settings.items() if not k.startswith("_")}
    try:
        _atomic_write_text(SETTINGS_FILE, json.dumps(clean, indent=2) + "\n")
    except OSError:
        pass


def find_best_cluster(freqs_mhz: List[float], max_span: float = 2.30) -> Tuple[List[float], float]:
    """Find the largest cluster of frequencies within RTL-SDR usable bandwidth and pick a DC-safe center."""
    s = sorted(freqs_mhz)
    best: List[float] = []
    for i, f0 in enumerate(s):
        group = [x for x in s[i:] if x - f0 <= max_span]
        if len(group) > len(best):
            best = group
    if not best:
        return [], 0.0
    ctr = round((best[0] + best[-1]) / 2.0, 4)
    if any(abs(f - ctr) < 0.025 for f in best):
        for off in (0.05, -0.05, 0.075, -0.075, 0.10, -0.10, 0.125, -0.125):
            candidate = round(ctr + off, 4)
            if all(0.025 <= abs(f - candidate) <= 1.18 for f in best):
                ctr = candidate
                break
    return best, ctr


def build_config_from_csv(settings: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    """Parse channels.csv and atomically build rtl_airband.conf with per-frequency attenuator thresholds."""
    if not os.path.exists(CSV_FILE):
        raise ConfigError(f"Channel file missing: {CSV_FILE}")

    mapping: Dict[str, Dict[str, str]] = {}
    d1_entries: List[Tuple[str, float, str, str, str]] = []  # (key, f_mhz, f_hz, label, sq)
    d2_entries: List[Tuple[str, float, str, str, str]] = []
    is_dual = bool(settings.get("dual_dongle_mode", False))
    locked = set(settings.get("locked_out", []))
    atten: Dict[str, int] = settings.get("attenuated", {})
    base_sq1 = float(settings["device_1"].get("squelch", 19.0))
    base_sq2 = float(settings["device_2"].get("squelch", 19.0))

    os.makedirs(REC_DIR, exist_ok=True)
    rec_dir_escaped = escape_libconfig_str(REC_DIR)

    with open(CSV_FILE, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 2:
                continue
            fq_s = row[0].strip().replace('"', "")
            nm_s = row[1].strip().replace('"', "")
            if not fq_s or fq_s.startswith("#") or "freq" in fq_s.lower():
                continue
            dongle = row[2].strip() if (is_dual and len(row) >= 3 and row[2].strip() in ("1", "2")) else "1"
            key = normalize_freq_key(fq_s)
            if not key or key in mapping:
                continue
            f_mhz = float(key)
            clean_name = nm_s or f"Ch {key}"
            mapping[key] = {"name": clean_name, "dongle": dongle}
            if key in locked:
                continue
            f_hz = str(int(round(f_mhz * 1_000_000)))
            att_db = int(atten.get(key, 0))
            escaped_lbl = f'"{escape_libconfig_str(clean_name)}"'
            if is_dual and dongle == "2":
                d2_entries.append((key, f_mhz, f_hz, escaped_lbl, f"{base_sq2 + att_db:.1f}"))
            else:
                d1_entries.append((key, f_mhz, f_hz, escaped_lbl, f"{base_sq1 + att_db:.1f}"))

    if not d1_entries and not d2_entries:
        raise ConfigError("'channels.csv' contains no active (unlocked) frequencies.")

    rx_mode = settings.get("rx_mode", "scan")
    mc_keys: List[str] = []
    mc_centers: List[float] = []

    def _dev_block(cfg: Dict[str, Any], entries: List[Tuple[str, float, str, str, str]], tpl: str) -> str:
        dev = str(cfg.get("device", 'serial = "AIR";')).strip()
        dev = dev if dev.endswith(";") else dev + ";"
        gn = float(cfg.get("gain", 33.0))
        if rx_mode == "multichannel":
            clust, center = find_best_cluster([e[1] for e in entries])
            cset = {f"{x:.3f}" for x in clust}
            # Sort multichannel entries by frequency so config order ALWAYS matches mc_keys order!
            selected = sorted([e for e in entries if e[0] in cset], key=lambda e: e[1])
            chs = []
            for key, _f_mhz, f_hz, lbl, sq in selected:
                mc_keys.append(key)
                chs.append("\n".join([
                    "    {",
                    f"      freq = {f_hz}; label = {lbl}; squelch_snr_threshold = {sq};",
                    f'      outputs: ({{ type = "pulse"; stream_name = "{key}"; }}, '
                    f'{{ type = "file"; directory = "{rec_dir_escaped}"; filename_template = "{tpl}_mc"; include_freq = true; }});',
                    "    }",
                ]))
            mc_centers.append(center)
            return "\n".join([
                "  {",
                f'    type = "rtlsdr"; {dev} gain = {gn:.1f}; mode = "multichannel"; centerfreq = {int(round(center * 1e6))};',
                "    channels: (",
                ",\n".join(chs),
                "    );",
                "  }",
            ])

        freqs = [e[2] for e in entries]
        labels = [e[3] for e in entries]
        sqs = [e[4] for e in entries]
        return "\n".join([
            "  {",
            f'    type = "rtlsdr"; {dev} gain = {gn:.1f}; mode = "scan";',
            "    channels: ({",
            f"      freqs = ( {', '.join(freqs)} );",
            f"      labels = ( {', '.join(labels)} );",
            f"      squelch_snr_threshold = ( {', '.join(sqs)} );",
            f'      outputs: ({{ type = "pulse"; }}, '
            f'{{ type = "file"; directory = "{rec_dir_escaped}"; filename_template = "{tpl}"; include_freq = true; }});',
            "    });",
            "  }",
        ])

    blocks: List[str] = []
    if d1_entries:
        blocks.append(_dev_block(settings["device_1"], d1_entries, "airband_d1"))
    if is_dual and d2_entries:
        blocks.append(_dev_block(settings["device_2"], d2_entries, "airband_d2"))

    conf_content = "devices:\n(\n" + ",\n".join(blocks) + "\n);\n"
    _atomic_write_text(CONF_FILE, conf_content)
    settings["_mc_keys"] = mc_keys
    settings["_mc_center"] = mc_centers[0] if mc_centers else 0.0
    settings["_mc_centers"] = mc_centers
    return mapping


def prune_old_recordings(directory: str, max_age_hours: int, now: Optional[float] = None) -> int:
    """Remove regular files older than max_age_hours from directory. Never follows symlinks."""
    if max_age_hours <= 0 or not os.path.isdir(directory):
        return 0
    cutoff = (time.time() if now is None else now) - (max_age_hours * 3600)
    removed = 0
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                try:
                    if entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                        os.remove(entry.path)
                        removed += 1
                except OSError:
                    continue
    except OSError:
        pass
    return removed


def start_housekeeper(directory: str, max_age_hours: int, stop_event: threading.Event) -> Optional[threading.Thread]:
    if max_age_hours <= 0:
        return None

    def worker() -> None:
        while not stop_event.is_set():
            prune_old_recordings(directory, max_age_hours)
            stop_event.wait(600)

    t = threading.Thread(target=worker, daemon=True, name="Housekeeper")
    t.start()
    return t


def compute_snr_meter(
    sig_raw: str,
    noise_raw: str,
    filled_char: str = "█",
    empty_char: str = "░",
) -> Tuple[str, str, float]:
    try:
        snr = max(0.0, float(sig_raw) - float(noise_raw))
        filled = int(min(snr, 32.0) / 4.0)
        disp = min(99, int(round(snr)))
        return f"{disp:>2} dB", filled_char * filled + empty_char * (8 - filled), snr
    except (ValueError, TypeError):
        return "-- dB", empty_char * 8, -1.0


class AirbandParser:
    """Stateful streaming ANSI cursor-tracking parser for rtl_airband -f PTY output."""

    def __init__(self) -> None:
        self._carry: str = ""
        self._cur_row: int = 1
        self._cur_col: int = 1
        self._header_cols: Dict[int, Dict[int, str]] = {}
        self._fallback_cols: Dict[int, str] = {}

    def reset(self) -> None:
        self._carry = ""
        self._cur_row = 1
        self._cur_col = 1
        self._header_cols.clear()
        self._fallback_cols.clear()

    def _split_carry(self, text: str, rx_mode: str) -> Tuple[str, str]:
        if not text:
            return "", ""
        left, tail = text, ""
        # 1) Hold incomplete trailing ESC/CSI sequence for the next chunk.
        m_esc = INCOMPLETE_ANSI_RE.search(left)
        if m_esc:
            left, tail = left[:m_esc.start()], left[m_esc.start():]
        # 2) Hold trailing non-whitespace token (mid-number / mid-frequency) unless ended by ANSI sequence.
        elif not left[-1].isspace():
            last_esc_m = None
            for em in ANSI_ESCAPE_RE.finditer(left):
                last_esc_m = em
            ended_with_ansi = last_esc_m is not None and last_esc_m.end() == len(left)
            if not ended_with_ansi:
                last_ws = max(left.rfind(" "), left.rfind("\n"), left.rfind("\r"), left.rfind("\t"))
                after_esc = last_esc_m.end() if last_esc_m is not None else 0
                split_at = max(last_ws + 1, after_esc)
                cand_tail = left[split_at:]
                if 0 < len(cand_tail) <= 96:
                    left, tail = left[:split_at], cand_tail
        # 3) In scan mode, if left ends with 'sig/noise[*]' still waiting for its frequency token, hold it too.
        if rx_mode == "scan" and left:
            m_part = TRAILING_SCAN_PARTIAL_RE.search(left)
            if m_part and (len(left) - m_part.start() + len(tail)) <= 96:
                tail = left[m_part.start():] + tail
                left = left[:m_part.start()]
        return left, tail

    def _resolve_mc_freq(self, row: int, col: int, mc_keys: List[str]) -> str:
        # 1) Header row directly above this value row (row - 1).
        if (row - 1) in self._header_cols:
            row_map = self._header_cols[row - 1]
            best_col, best_dist = -1, 5
            for h_col in row_map:
                dist = abs(h_col - col)
                if dist < best_dist:
                    best_dist, best_col = dist, h_col
            if best_col >= 0:
                return row_map[best_col]

        # 2) Single known header row fallback.
        if len(self._header_cols) == 1:
            row_map = next(iter(self._header_cols.values()))
            best_col, best_dist = -1, 5
            for h_col in row_map:
                dist = abs(h_col - col)
                if dist < best_dist:
                    best_dist, best_col = dist, h_col
            if best_col >= 0:
                return row_map[best_col]

        # 3) No headers seen yet: rtl_airband 10-column stride (cols 1, 11, 21, ...) or column discovery.
        if not self._header_cols and col >= 1:
            stride_idx = (col - 1) // 10
            if 0 <= stride_idx < len(mc_keys) and abs((stride_idx * 10 + 1) - col) <= 3:
                return mc_keys[stride_idx]
            if col not in self._fallback_cols:
                self._fallback_cols[col] = ""
                sc = sorted(self._fallback_cols)
                if len(sc) <= len(mc_keys):
                    for idx, c in enumerate(sc):
                        self._fallback_cols[c] = mc_keys[idx]
            return self._fallback_cols.get(col, "")
        return ""

    def _process_text_fragment(
        self,
        frag: str,
        rx_mode: str,
        mc_keys: List[str],
        mc_key_set: Set[str],
        out: List[Tuple[str, str, bool, str]],
    ) -> None:
        if not frag:
            return
        row, col = self._cur_row, self._cur_col
        scan_matches = SCAN_READING_RE.findall(frag)
        if scan_matches:
            for sig, noise, star, fq in scan_matches:
                nf = normalize_freq_key(fq)
                if nf:
                    out.append((sig, noise, star == "*", nf))
        elif rx_mode == "multichannel" and mc_keys:
            for fm in FREQ_TOKEN_RE.finditer(frag):
                nf = normalize_freq_key(fm.group(1))
                if nf and nf in mc_key_set:
                    self._header_cols.setdefault(row, {})[col + fm.start()] = nf
            mc_matches = list(MC_READING_RE.finditer(frag))
            if mc_matches:
                if len(mc_matches) == len(mc_keys) and not self._header_cols:
                    for idx, mm in enumerate(mc_matches):
                        out.append((mm.group(1), mm.group(2), mm.group(3) == "*", mc_keys[idx]))
                else:
                    for mm in mc_matches:
                        nf = self._resolve_mc_freq(row, col + mm.start(), mc_keys)
                        if nf:
                            out.append((mm.group(1), mm.group(2), mm.group(3) == "*", nf))
        self._cur_col += len(frag)

    def feed(
        self,
        raw: str,
        rx_mode: str,
        mc_keys: List[str],
        flush: bool = False,
    ) -> Tuple[List[Tuple[str, str, bool, str]], List[str]]:
        combined = self._carry + raw
        if flush:
            buf, self._carry = combined, ""
        else:
            buf, self._carry = self._split_carry(combined, rx_mode)

        if not buf:
            return [], []

        clean = ANSI_ESCAPE_RE.sub(" ", buf)
        log_lines = [ln.strip() for ln in clean.replace("\r", "\n").split("\n") if ln.strip()]

        out: List[Tuple[str, str, bool, str]] = []
        mc_key_set = set(mc_keys)
        pos = 0
        for esc_m in ANSI_ESCAPE_RE.finditer(buf):
            if esc_m.start() > pos:
                self._consume_plain_text(buf[pos:esc_m.start()], rx_mode, mc_keys, mc_key_set, out)
            esc_seq = esc_m.group(0)
            cpos = CURSOR_POS_RE.match(esc_seq)
            if cpos:
                self._cur_row = int(cpos.group(1)) if cpos.group(1) else 1
                self._cur_col = int(cpos.group(2)) if cpos.group(2) else 1
            pos = esc_m.end()
        if pos < len(buf):
            self._consume_plain_text(buf[pos:], rx_mode, mc_keys, mc_key_set, out)

        return out, log_lines

    def _consume_plain_text(
        self,
        txt: str,
        rx_mode: str,
        mc_keys: List[str],
        mc_key_set: Set[str],
        out: List[Tuple[str, str, bool, str]],
    ) -> None:
        idx = 0
        n = len(txt)
        while idx < n:
            next_nl = txt.find("\n", idx)
            next_cr = txt.find("\r", idx)
            if next_nl == -1 and next_cr == -1:
                self._process_text_fragment(txt[idx:], rx_mode, mc_keys, mc_key_set, out)
                break
            stop = next_nl if next_cr == -1 else (next_cr if next_nl == -1 else min(next_nl, next_cr))
            if stop > idx:
                self._process_text_fragment(txt[idx:stop], rx_mode, mc_keys, mc_key_set, out)
            if txt[stop] == "\n":
                self._cur_row += 1
                self._cur_col = 1
            else:
                self._cur_col = 1
            idx = stop + 1


def parse_airband_chunk(
    raw: str,
    rx_mode: str,
    mc_keys: List[str],
    col_map: Dict[int, str],
) -> List[Tuple[str, str, bool, str]]:
    """Stateless/compat wrapper around AirbandParser for one-shot chunk parsing."""
    parser = AirbandParser()
    if col_map:
        parser._header_cols[1] = dict(col_map)
    updates, _ = parser.feed(raw, rx_mode, mc_keys, flush=True)
    if 1 in parser._header_cols:
        col_map.update(parser._header_cols[1])
    elif parser._fallback_cols:
        col_map.update(parser._fallback_cols)
    return updates


def apply_airband_updates(
    freq_data: Dict[str, Dict[str, Any]],
    updates: List[Tuple[str, str, bool, str]],
    rx_mode: str,
    now_str: Optional[str] = None,
    now_epoch: Optional[float] = None,
) -> None:
    """Apply parsed signal updates to freq_data, clearing stale scan-mode active markers."""
    ts_str = now_str if now_str is not None else datetime.now().strftime("%I:%M:%S %p")
    ts_epoch = now_epoch if now_epoch is not None else time.time()

    for sig, noise, is_act, nf in updates:
        if nf not in freq_data:
            continue
        tr = freq_data[nf]
        # In scan mode, only one channel per dongle can be tuned at a time;
        # clear any previously active channel on the same dongle when scan moves on.
        if rx_mode == "scan":
            dongle = tr["dongle"]
            for other_f, other_tr in freq_data.items():
                if other_f != nf and other_tr["dongle"] == dongle and (other_tr["active"] or other_tr["was_active"]):
                    other_tr["active"] = False
                    other_tr["was_active"] = False

        if is_act and not tr["was_active"]:
            tr["hits"] += 1
        tr["sig"] = sig
        tr["noise"] = noise
        tr["active"] = is_act
        tr["was_active"] = is_act
        if is_act:
            tr["last"] = ts_str
            tr["last_epoch"] = ts_epoch


def count_channel_states(
    freq_data: Dict[str, Dict[str, Any]],
    locked_freqs: Set[str],
    attenuated: Dict[str, int],
) -> Tuple[int, int, int]:
    """Return (active_count, locked_count, attenuated_count) scoped strictly to loaded channels."""
    keys = set(freq_data.keys())
    locked_in_csv = len(keys & locked_freqs)
    active_count = len(keys) - locked_in_csv
    atten_in_csv = sum(1 for k in keys if int(attenuated.get(k, 0)) > 0)
    return active_count, locked_in_csv, atten_in_csv


def can_deactivate_channel(freq_data: Dict[str, Dict[str, Any]], locked_freqs: Set[str], target_freq: str) -> bool:
    """Return True if locking out or deleting target_freq leaves at least one active channel."""
    remaining_active = [f for f in freq_data if f != target_freq and f not in locked_freqs]
    return len(remaining_active) >= 1


def append_channel_to_csv(freq_str: str, name_str: str, dongle: str = "1", is_dual: bool = False) -> None:
    need_nl = False
    if os.path.exists(CSV_FILE) and os.path.getsize(CSV_FILE) > 0:
        with open(CSV_FILE, "rb") as rf:
            rf.seek(-1, os.SEEK_END)
            need_nl = rf.read(1) != b"\n"
    with open(CSV_FILE, "a", newline="", encoding="utf-8") as wf:
        if need_nl:
            wf.write("\n")
        writer = csv.writer(wf, lineterminator="\n")
        row = [freq_str, name_str, dongle] if is_dual else [freq_str, name_str]
        writer.writerow(row)
        wf.flush()
        os.fsync(wf.fileno())


def remove_channel_from_csv(freq_key: str) -> bool:
    """Atomically remove all rows matching freq_key from channels.csv."""
    if not os.path.exists(CSV_FILE):
        return False
    kept_rows: List[List[str]] = []
    removed = False
    with open(CSV_FILE, "r", encoding="utf-8-sig", newline="") as rf:
        for row in csv.reader(rf):
            if len(row) >= 2:
                fq_s = row[0].strip().replace('"', "")
                if fq_s and not fq_s.startswith("#") and "freq" not in fq_s.lower():
                    if normalize_freq_key(fq_s) == freq_key:
                        removed = True
                        continue
            kept_rows.append(row)
    if not removed:
        return False

    tmp = CSV_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as wf:
        writer = csv.writer(wf, lineterminator="\n")
        writer.writerows(kept_rows)
        wf.flush()
        os.fsync(wf.fileno())
    os.replace(tmp, CSV_FILE)
    return True


class AirbandSupervisor:
    """Manages rtl_airband subprocess and PTY reader thread with race-free lifecycle."""

    def __init__(self, msg_queue: "queue.Queue[str]", binary: str = "rtl_airband") -> None:
        self.msg_queue = msg_queue
        self.binary = binary
        self.proc: Optional[subprocess.Popen] = None
        self.master_fd: int = -1
        self._reader_stop: Optional[threading.Event] = None
        self._reader_thread: Optional[threading.Thread] = None
        self.started_at: float = 0.0
        self.backoff: float = WATCHDOG_MIN_BACKOFF
        self.last_restart_attempt: float = 0.0

    def start(self, conf_file: str = CONF_FILE) -> None:
        self.stop()
        m_fd, s_fd = pty.openpty()
        try:
            proc = subprocess.Popen(
                [self.binary, "-c", conf_file, "-f", "-e"],
                stdout=s_fd,
                stderr=s_fd,
                close_fds=True,
                env=os.environ.copy(),
            )
        except Exception:
            os.close(s_fd)
            os.close(m_fd)
            raise
        os.close(s_fd)

        stop_evt = threading.Event()
        self.proc = proc
        self.master_fd = m_fd
        self._reader_stop = stop_evt
        self.started_at = time.time()

        t = threading.Thread(
            target=self._read_loop,
            args=(m_fd, stop_evt),
            daemon=True,
            name="AirbandReader",
        )
        self._reader_thread = t
        t.start()

    def _read_loop(self, fd: int, stop_evt: threading.Event) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("ignore")
        while not stop_evt.is_set():
            try:
                ready, _, _ = select.select([fd], [], [], 0.1)
            except (OSError, ValueError):
                break
            if not ready:
                continue
            try:
                raw_bytes = os.read(fd, 4096)
            except OSError:
                break
            if not raw_bytes:
                break
            chunk = decoder.decode(raw_bytes, final=False)
            if chunk:
                try:
                    self.msg_queue.put_nowait(chunk)
                except queue.Full:
                    try:
                        self.msg_queue.get_nowait()
                        self.msg_queue.put_nowait(chunk)
                    except queue.Empty:
                        pass
        tail = decoder.decode(b"", final=True)
        if tail:
            try:
                self.msg_queue.put_nowait(tail)
            except queue.Full:
                pass

    def stop(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
            except OSError:
                pass

        if self._reader_stop is not None:
            self._reader_stop.set()
        if self._reader_thread is not None and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=0.5)
        self._reader_thread = None
        self._reader_stop = None

        if self.master_fd >= 0:
            try:
                os.close(self.master_fd)
            except OSError:
                pass
            self.master_fd = -1

    def drain_queue(self) -> None:
        while True:
            try:
                self.msg_queue.get_nowait()
            except queue.Empty:
                break

    def poll(self) -> Optional[int]:
        if self.proc is None:
            return -1
        return self.proc.poll()

    def should_restart(self, now: Optional[float] = None) -> bool:
        """Check if process has exited and exponential backoff window has elapsed."""
        now_t = time.time() if now is None else now
        if self.poll() is None:
            if (now_t - self.started_at) >= WATCHDOG_HEALTHY_SECS:
                self.backoff = WATCHDOG_MIN_BACKOFF
            return False
        if (now_t - self.last_restart_attempt) < self.backoff:
            return False
        self.last_restart_attempt = now_t
        self.backoff = min(WATCHDOG_MAX_BACKOFF, self.backoff * 2.0)
        return True


def prompt_text(stdscr: curses.window, label: str, max_len: int = 19) -> Optional[str]:
    buf: List[str] = []
    curses.flushinp()
    stdscr.nodelay(False)
    try:
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        while True:
            my, mx = stdscr.getmaxyx()
            line = f" {label}{''.join(buf)}"
            try:
                width = max(0, mx - 1)
                stdscr.addstr(my - 2, 0, line[:width].ljust(width), curses.color_pair(PAIR_BADGE) | curses.A_BOLD)
                if mx >= 2:
                    stdscr.move(my - 2, min(mx - 2, len(line)))
                stdscr.refresh()
            except curses.error:
                pass
            ch = stdscr.getch()
            if ch == curses.KEY_RESIZE:
                curses.update_lines_cols()
                continue
            if ch == 27:
                return None
            if ch in (10, 13, curses.KEY_ENTER):
                return "".join(buf).strip()
            if ch in (curses.KEY_BACKSPACE, 127, 8):
                if buf:
                    buf.pop()
            elif 32 <= ch <= 126 and len(buf) < max_len:
                buf.append(chr(ch))
    finally:
        stdscr.nodelay(True)
        try:
            curses.curs_set(0)
        except curses.error:
            pass


def sort_items(freq_data: Dict[str, dict], sort_mode: int) -> List[Tuple[str, dict]]:
    items = list(freq_data.items())
    if sort_mode == 1:
        items.sort(key=lambda x: (-x[1]["hits"], float(x[0])))
    elif sort_mode == 2:
        items.sort(key=lambda x: (-x[1]["last_epoch"], float(x[0])))
    else:
        items.sort(key=lambda x: float(x[0]))
    return items


def resolve_cursor(items: List[Tuple[str, dict]], selected_freq: Optional[str], fallback_idx: int) -> Tuple[int, Optional[str]]:
    """Keep selection pinned to the same frequency even when live hits re-order the table."""
    if not items:
        return 0, None
    if selected_freq is not None:
        for idx, (fq, _) in enumerate(items):
            if fq == selected_freq:
                return idx, fq
    clamped = max(0, min(fallback_idx, len(items) - 1))
    return clamped, items[clamped][0]


def curses_ui(stdscr: curses.window, theme_override: Optional[str] = None) -> None:
    try:
        curses.set_escdelay(25)
    except (AttributeError, curses.error):
        pass
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    stdscr.nodelay(True)

    use_default_bg_ok = False
    if curses.has_colors():
        try:
            curses.use_default_colors()
            use_default_bg_ok = True
        except curses.error:
            use_default_bg_ok = False

    settings = load_settings()
    if theme_override is not None:
        settings["theme"] = normalize_theme_key(theme_override)
    active_theme, use_underline_sel = apply_theme(settings.get("theme", DEFAULT_THEME), stdscr, use_default_bg_ok)

    is_dual = bool(settings.get("dual_dongle_mode", False))
    config_labels = build_config_from_csv(settings)
    msg_queue: "queue.Queue[str]" = queue.Queue(maxsize=400)
    stop_evt = threading.Event()
    start_housekeeper(REC_DIR, int(settings.get("retention_hours", 72)), stop_evt)

    sort_mode, scroll_offset, cursor_idx, restarts = 0, 0, 0, 0
    sort_names = ["Freq", "Hits", "Recent"]
    locked_freqs: Set[str] = set(settings.get("locked_out", []))
    attenuated: Dict[str, int] = settings.setdefault("attenuated", {})
    theme_picker_open = False
    picker_idx = THEME_ORDER.index(active_theme.key)
    picker_prev_theme = active_theme.key

    freq_data: Dict[str, Dict[str, Any]] = {
        f: {
            "sig": "--",
            "noise": "--",
            "active": False,
            "last": "--:--:-- --",
            "last_epoch": 0.0,
            "label": m["name"],
            "dongle": m["dongle"],
            "hits": 0,
            "was_active": False,
        }
        for f, m in config_labels.items()
    }
    initial_items = sort_items(freq_data, sort_mode)
    selected_freq: Optional[str] = initial_items[0][0] if initial_items else None

    parser = AirbandParser()
    supervisor = AirbandSupervisor(msg_queue)
    supervisor.start(CONF_FILE)

    act_init, lck_init, att_init = count_channel_states(freq_data, locked_freqs, attenuated)
    last_raw = f"Ready | Active: {act_init}, Atten: {att_init}, Locked: {lck_init} | {probe_sdr_hardware(settings)}"
    last_msg_time = time.time()

    def safe_addstr(y: int, x: int, text: str, attr: int = 0) -> None:
        my, mx = stdscr.getmaxyx()
        if 0 <= y < my and 0 <= x < mx:
            try:
                stdscr.addstr(y, x, text[:max(0, mx - x - 1)], attr)
            except curses.error:
                pass

    def show_status_now(msg: str) -> None:
        nonlocal last_raw
        last_raw = msg
        my, mx = stdscr.getmaxyx()
        if my >= 4 and mx >= 20:
            safe_addstr(
                my - 2,
                2,
                f"LOG: {last_raw[:max(0, mx - 9)].replace(chr(13), '').replace(chr(10), '')}".ljust(max(0, mx - 3)),
                curses.color_pair(PAIR_LOG),
            )
            stdscr.refresh()

    def reset_live_readings() -> None:
        for it in freq_data.values():
            it["active"] = False
            it["was_active"] = False
            it["sig"] = "--"
            it["noise"] = "--"

    def reload_airband(save_and_rebuild: bool = True) -> None:
        supervisor.stop()
        supervisor.drain_queue()
        parser.reset()
        reset_live_readings()
        time.sleep(0.15)
        if save_and_rebuild:
            save_settings(settings)
            build_config_from_csv(settings)
        supervisor.start(CONF_FILE)

    try:
        while True:
            # Drain incoming PTY output BEFORE watchdog check so exit error messages are captured!
            rx_mode = settings.get("rx_mode", "scan")
            mc_keys = settings.get("_mc_keys", [])
            got_chunk = False
            while not msg_queue.empty():
                chunk = msg_queue.get_nowait()
                got_chunk = True
                last_msg_time = time.time()
                updates, log_lines = parser.feed(chunk, rx_mode, mc_keys, flush=False)
                if log_lines:
                    last_raw = log_lines[-1]
                if updates:
                    apply_airband_updates(freq_data, updates, rx_mode)
            if not got_chunk and parser._carry and (time.time() - last_msg_time) > 0.2:
                updates, log_lines = parser.feed("", rx_mode, mc_keys, flush=True)
                if log_lines:
                    last_raw = log_lines[-1]
                if updates:
                    apply_airband_updates(freq_data, updates, rx_mode)

            # Watchdog with exponential backoff
            if supervisor.should_restart():
                rc = supervisor.poll()
                restarts += 1
                err_hint = f" ({last_raw[:45]})" if last_raw and not last_raw.startswith("[WATCHDOG]") else ""
                show_status_now(
                    f"[WATCHDOG] rtl_airband exited ({rc}){err_hint} — restarting #{restarts} (backoff {supervisor.backoff:.0f}s)..."
                )
                try:
                    reload_airband(save_and_rebuild=False)
                except OSError as exc:
                    last_raw = f"[WATCHDOG] Restart failed: {exc}"

            items_now = sort_items(freq_data, sort_mode)
            cursor_idx, selected_freq = resolve_cursor(items_now, selected_freq, cursor_idx)

            try:
                key = stdscr.getch()
                if theme_picker_open:
                    if key == curses.KEY_RESIZE:
                        curses.update_lines_cols()
                    elif key in (27, ord("q"), ord("Q"), ord("T")):
                        active_theme, use_underline_sel = apply_theme(picker_prev_theme, stdscr, use_default_bg_ok)
                        theme_picker_open = False
                        last_raw = f"Theme picker cancelled (kept {active_theme.name})."
                    elif key in (10, 13, curses.KEY_ENTER, ord(" ")):
                        chosen_key = THEME_ORDER[picker_idx]
                        settings["theme"] = chosen_key
                        save_settings(settings)
                        active_theme, use_underline_sel = apply_theme(chosen_key, stdscr, use_default_bg_ok)
                        theme_picker_open = False
                        last_raw = f"Theme saved: {active_theme.name} ({active_theme.description})."
                    elif key == curses.KEY_UP:
                        picker_idx = (picker_idx - 1) % len(THEME_ORDER)
                        active_theme, use_underline_sel = apply_theme(THEME_ORDER[picker_idx], stdscr, use_default_bg_ok)
                    elif key in (curses.KEY_DOWN, ord("t")):
                        picker_idx = (picker_idx + 1) % len(THEME_ORDER)
                        active_theme, use_underline_sel = apply_theme(THEME_ORDER[picker_idx], stdscr, use_default_bg_ok)
                    elif key == curses.KEY_HOME:
                        picker_idx = 0
                        active_theme, use_underline_sel = apply_theme(THEME_ORDER[picker_idx], stdscr, use_default_bg_ok)
                    elif key == curses.KEY_END:
                        picker_idx = len(THEME_ORDER) - 1
                        active_theme, use_underline_sel = apply_theme(THEME_ORDER[picker_idx], stdscr, use_default_bg_ok)
                    elif ord("1") <= key <= ord("9"):
                        num_idx = key - ord("1")
                        if 0 <= num_idx < len(THEME_ORDER):
                            picker_idx = num_idx
                            active_theme, use_underline_sel = apply_theme(THEME_ORDER[picker_idx], stdscr, use_default_bg_ok)
                elif key in (ord("q"), ord("Q")):
                    break
                elif key == ord("t"):
                    nxt_theme = cycle_theme_key(active_theme.key, 1)
                    settings["theme"] = nxt_theme
                    save_settings(settings)
                    active_theme, use_underline_sel = apply_theme(nxt_theme, stdscr, use_default_bg_ok)
                    t_pos = THEME_ORDER.index(nxt_theme) + 1
                    last_raw = f"Theme -> {active_theme.name} ({t_pos}/{len(THEME_ORDER)}) — [t] next, [T] Theme Studio"
                elif key == ord("T"):
                    picker_prev_theme = active_theme.key
                    picker_idx = THEME_ORDER.index(active_theme.key)
                    theme_picker_open = True
                elif key in (ord("s"), ord("S")):
                    sort_mode = (sort_mode + 1) % 3
                    scroll_offset = 0
                elif key in (ord("m"), ord("M")):
                    nxt = "multichannel" if settings.get("rx_mode", "scan") == "scan" else "scan"
                    settings["rx_mode"] = nxt
                    show_status_now(f"Switching to {nxt.upper()} mode — reloading...")
                    try:
                        reload_airband(save_and_rebuild=True)
                    except ConfigError as exc:
                        settings["rx_mode"] = rx_mode
                        last_raw = f"Mode switch failed: {exc}"
                elif key in (ord("r"), ord("R")):
                    for it in freq_data.values():
                        it["hits"] = 0
                    last_raw = "Session hit counters reset."
                elif key in (ord("+"), ord("="), ord("-"), ord("_")):
                    delta = 1.0 if key in (ord("+"), ord("=")) else -1.0
                    sq = max(1.0, min(50.0, float(settings["device_1"].get("squelch", 19.0)) + delta))
                    settings["device_1"]["squelch"] = sq
                    if is_dual:
                        settings["device_2"]["squelch"] = sq
                    show_status_now(f"Base Squelch -> {sq:.1f} dB (reloading...)")
                    reload_airband(save_and_rebuild=True)
                elif key in (ord("G"), ord("g")):
                    delta = 1.0 if key == ord("G") else -1.0
                    gn = max(0.0, min(49.6, float(settings["device_1"].get("gain", 33.0)) + delta))
                    settings["device_1"]["gain"] = gn
                    if is_dual:
                        settings["device_2"]["gain"] = gn
                    show_status_now(f"RF Gain -> {gn:.1f} dB (reloading...)")
                    reload_airband(save_and_rebuild=True)
                elif key == curses.KEY_UP and items_now:
                    cursor_idx = max(0, cursor_idx - 1)
                    selected_freq = items_now[cursor_idx][0]
                elif key == curses.KEY_DOWN and items_now:
                    cursor_idx = min(len(items_now) - 1, cursor_idx + 1)
                    selected_freq = items_now[cursor_idx][0]
                elif key == curses.KEY_PPAGE and items_now:
                    my, _ = stdscr.getmaxyx()
                    page = max(1, my - 8)
                    cursor_idx = max(0, cursor_idx - page)
                    selected_freq = items_now[cursor_idx][0]
                elif key == curses.KEY_NPAGE and items_now:
                    my, _ = stdscr.getmaxyx()
                    page = max(1, my - 8)
                    cursor_idx = min(len(items_now) - 1, cursor_idx + page)
                    selected_freq = items_now[cursor_idx][0]
                elif key == curses.KEY_HOME and items_now:
                    cursor_idx = 0
                    selected_freq = items_now[0][0]
                elif key == curses.KEY_END and items_now:
                    cursor_idx = len(items_now) - 1
                    selected_freq = items_now[cursor_idx][0]
                elif key in (ord("a"), ord("A")) and selected_freq and selected_freq in freq_data:
                    sel_f = selected_freq
                    cur_a = int(attenuated.get(sel_f, 0))
                    nxt_a = ATT_STEPS[(ATT_STEPS.index(cur_a) + 1) % len(ATT_STEPS)] if cur_a in ATT_STEPS else ATT_STEPS[1]
                    if nxt_a == 0:
                        attenuated.pop(sel_f, None)
                    else:
                        attenuated[sel_f] = nxt_a
                    show_status_now(
                        f"Attenuator {sel_f} MHz ({freq_data[sel_f]['label']}) -> "
                        f"{'OFF' if nxt_a == 0 else f'+{nxt_a} dB'} (reloading...)"
                    )
                    reload_airband(save_and_rebuild=True)
                elif key in (ord("l"), ord("L"), ord(" ")) and selected_freq and selected_freq in freq_data:
                    sel_f = selected_freq
                    if sel_f in locked_freqs:
                        locked_freqs.remove(sel_f)
                        act_s = "UNLOCKED"
                    elif not can_deactivate_channel(freq_data, locked_freqs, sel_f):
                        last_raw = "Cannot lock out the last active frequency!"
                        continue
                    else:
                        locked_freqs.add(sel_f)
                        act_s = "LOCKED OUT"
                        freq_data[sel_f].update({"active": False, "was_active": False, "sig": "--", "noise": "--"})
                    settings["locked_out"] = sorted(locked_freqs)
                    show_status_now(f"{sel_f} MHz ({freq_data[sel_f]['label']}) {act_s} (reloading...)")
                    reload_airband(save_and_rebuild=True)
                elif key in (ord("d"), ord("D")) and selected_freq and selected_freq in freq_data:
                    sel_f = selected_freq
                    if sel_f not in locked_freqs and not can_deactivate_channel(freq_data, locked_freqs, sel_f):
                        last_raw = "Cannot delete the last active frequency!"
                        continue
                    lbl = freq_data[sel_f]["label"]
                    ans = prompt_text(stdscr, f"Delete {sel_f} MHz ({lbl})? [y/N]: ", 4)
                    if ans and ans.lower() in ("y", "yes"):
                        try:
                            remove_channel_from_csv(sel_f)
                            freq_data.pop(sel_f, None)
                            locked_freqs.discard(sel_f)
                            attenuated.pop(sel_f, None)
                            settings["locked_out"] = sorted(locked_freqs)
                            selected_freq = None
                            show_status_now(f"Deleted {sel_f} MHz ({lbl}) — reloading...")
                            reload_airband(save_and_rebuild=True)
                        except (OSError, ConfigError) as exc:
                            last_raw = f"Delete failed: {exc}"
                    else:
                        last_raw = "Delete cancelled."
                elif key in (ord("n"), ord("N")):
                    fq_in = prompt_text(stdscr, "New Freq MHz (e.g. 124.200 | Esc=cancel): ", 12)
                    if not fq_in:
                        last_raw = "Add frequency cancelled."
                    else:
                        try:
                            f_mhz = float(fq_in)
                            if not (24.0 <= f_mhz <= 1766.0):
                                raise ValueError
                            nf = f"{f_mhz:.3f}"
                            if nf in freq_data:
                                last_raw = f"Frequency {nf} MHz already exists."
                            else:
                                nm_in = prompt_text(stdscr, f"Name for {nf} MHz (max 19 chars | Esc=cancel): ", 19)
                                if nm_in is None:
                                    last_raw = "Add frequency cancelled."
                                else:
                                    nm = nm_in.replace(",", " ").replace('"', "").replace("\\", "").strip() or f"Ch {nf}"
                                    dongle = "1"
                                    if is_dual:
                                        d_in = prompt_text(stdscr, f"Dongle for {nf} MHz [1/2, default 1]: ", 2)
                                        if d_in is None:
                                            last_raw = "Add frequency cancelled."
                                            continue
                                        dongle = "2" if d_in.strip() == "2" else "1"
                                    append_channel_to_csv(nf, nm, dongle=dongle, is_dual=is_dual)
                                    freq_data[nf] = {
                                        "sig": "--",
                                        "noise": "--",
                                        "active": False,
                                        "last": "--:--:-- --",
                                        "last_epoch": 0.0,
                                        "label": nm,
                                        "dongle": dongle,
                                        "hits": 0,
                                        "was_active": False,
                                    }
                                    selected_freq = nf
                                    show_status_now(f"Added {nf} MHz ({nm}) to channels.csv — reloading...")
                                    reload_airband(save_and_rebuild=True)
                        except (ValueError, OSError, ConfigError) as exc:
                            if isinstance(exc, ValueError) and not isinstance(exc, ConfigError):
                                last_raw = f"Invalid frequency '{fq_in}' — enter MHz 24.0-1766.0 (e.g. 124.200)."
                            else:
                                last_raw = f"Failed to add frequency: {exc}"
                elif key == curses.KEY_RESIZE:
                    curses.update_lines_cols()
            except curses.error:
                pass

            stdscr.erase()
            my, mx = stdscr.getmaxyx()
            if my < 14 or mx < 100:
                safe_addstr(0, 0, f"Terminal too small ({mx}x{my}, minimum 100x14).")
                stdscr.refresh()
                curses.napms(100)
                continue

            rx_mode = settings.get("rx_mode", "scan")
            mc_keys = settings.get("_mc_keys", [])
            act_cnt, lck_cnt, att_cnt = count_channel_states(freq_data, locked_freqs, attenuated)
            sweep_s = act_cnt / 5.0
            cur_gn = float(settings["device_1"].get("gain", 33.0))
            cur_sq = float(settings["device_1"].get("squelch", 19.0))
            clk = datetime.now().strftime("%I:%M:%S %p")
            mc_ctr = float(settings.get("_mc_center", 0.0))
            m_tag = (
                f"MULTI ({len(mc_keys)}ch @ {mc_ctr:.3f}MHz / 0ms)"
                if rx_mode == "multichannel"
                else f"SCAN ({act_cnt}ch / {sweep_s:.1f}s)"
            )
            dual_tag = " [DUAL]" if is_dual else ""
            hdr = f" AIRSCAN HYBRID PRO{dual_tag}  |  {m_tag}  |  GAIN: {cur_gn:.1f}dB  |  SQL: {cur_sq:.1f}dB  |  {clk} "
            safe_addstr(0, 0, hdr.ljust(mx - 1), curses.color_pair(PAIR_HEADER) | curses.A_BOLD)

            stat = (
                f" Active: {act_cnt}  Locked: {lck_cnt}  Atten: {att_cnt}  "
                f"Watchdog: ON (Rst:{restarts})  Recs: {settings.get('retention_hours', 72)}h  "
                f"Theme: {active_theme.name} "
            )
            safe_addstr(1, 1, stat, curses.color_pair(PAIR_ACCENT))

            items = sort_items(freq_data, sort_mode)
            cursor_idx, selected_freq = resolve_cursor(items, selected_freq, cursor_idx)
            max_rows = max(1, my - 7)
            if cursor_idx < scroll_offset:
                scroll_offset = cursor_idx
            elif cursor_idx >= scroll_offset + max_rows:
                scroll_offset = cursor_idx - max_rows + 1
            visible = items[scroll_offset:scroll_offset + max_rows]

            rule_w = max(0, mx - 3)
            top_rule = active_theme.divider * rule_w
            if len(items) > max_rows and rule_w > 18:
                scroll_tag = f" {scroll_offset + 1}-{scroll_offset + len(visible)}/{len(items)} "
                top_rule = active_theme.divider * max(0, rule_w - len(scroll_tag) - 1) + scroll_tag + active_theme.divider
            safe_addstr(2, 1, top_rule, curses.color_pair(PAIR_BORDER))
            safe_addstr(
                3, 1,
                f"{'':<3}{'FREQ (MHz)':<12}{'CHANNEL NAME':<20}{'ATT':<6}{'SNR':>5} {'METER':<8} {'SIG/NOISE':>9}  {'HITS':<6}{'LAST ACTIVE':^12} {'STATUS':<10}",
                curses.color_pair(PAIR_ACCENT) | curses.A_BOLD,
            )

            mc_key_set = set(mc_keys)
            row_w = max(0, mx - 3)
            for i, (f_str, e) in enumerate(visible):
                y = 4 + i
                sel = (scroll_offset + i == cursor_idx)
                lck = (f_str in locked_freqs)
                att = int(attenuated.get(f_str, 0))
                snr_db, bar, snr_v = compute_snr_meter(
                    e["sig"], e["noise"], active_theme.meter_fill, active_theme.meter_empty
                )
                sn_s = f"{e['sig']}/{e['noise']}" if e["sig"] != "--" else "--/--"
                att_s = f"+{att}dB" if att > 0 else " --  "
                disp_lbl = (f"D{e['dongle']}:{e['label']}" if is_dual else e["label"])[:19]

                if e["active"]:
                    marker = active_theme.cursor if sel else active_theme.active_icon
                    row = (
                        f" {marker} {f_str:>7} MHz {disp_lbl:<20}{att_s:<6}{snr_db:>5} {bar:<8} "
                        f"{sn_s:>9}  #{e['hits']:<5}{e['last']:^12} VOICE/REC "
                    )
                    safe_addstr(y, 1, row.ljust(row_w), curses.color_pair(PAIR_ACTIVE) | curses.A_BOLD)
                else:
                    use_sel_bg = sel and not use_underline_sel
                    hl = curses.A_UNDERLINE if (sel and use_underline_sel) else 0
                    p_base = PAIR_SELECTED if use_sel_bg else PAIR_BASE
                    p_accent = PAIR_SEL_ACCENT if use_sel_bg else PAIR_ACCENT
                    p_good = PAIR_SEL_GOOD if use_sel_bg else PAIR_GOOD
                    p_warn = PAIR_SEL_WARN if use_sel_bg else PAIR_WARN
                    p_alert = PAIR_SEL_ALERT if use_sel_bg else PAIR_ALERT
                    p_muted = PAIR_SELECTED if use_sel_bg else PAIR_MUTED

                    if use_sel_bg:
                        safe_addstr(y, 1, " " * row_w, curses.color_pair(PAIR_SELECTED))

                    m_col = (
                        curses.color_pair(p_good if snr_v >= 15 else (p_warn if snr_v >= 6 else (p_alert if snr_v >= 0 else p_muted)))
                        | (curses.A_BOLD if snr_v >= 0 else curses.A_DIM)
                    )
                    oob = (rx_mode == "multichannel" and not lck and f_str not in mc_key_set)
                    if lck:
                        st, st_c = "LOCKED OUT", curses.color_pair(p_alert) | curses.A_BOLD
                    elif oob:
                        st, st_c = "OUT OF BND", curses.color_pair(p_muted) | curses.A_DIM
                    elif rx_mode == "multichannel":
                        st, st_c = (
                            ("ATTEN 0ms", curses.color_pair(p_warn) | curses.A_BOLD)
                            if att > 0
                            else ("LIVE (0ms)", curses.color_pair(p_good) | curses.A_BOLD)
                        )
                    else:
                        st, st_c = (
                            ("ATTENUATED", curses.color_pair(p_warn) | curses.A_BOLD)
                            if att > 0
                            else ("SCANNING", curses.color_pair(p_accent))
                        )

                    safe_addstr(
                        y, 1, f" {active_theme.cursor if sel else ' '} ",
                        (curses.color_pair(p_warn) | curses.A_BOLD if sel else curses.color_pair(p_base)) | hl,
                    )
                    safe_addstr(
                        y, 4, f"{f_str:>7} MHz ",
                        (curses.color_pair(p_alert) | curses.A_DIM if lck else curses.color_pair(p_accent) | curses.A_BOLD) | hl,
                    )
                    safe_addstr(
                        y, 16, f"{disp_lbl:<20}",
                        (curses.color_pair(p_alert) | curses.A_DIM if lck else curses.color_pair(p_base) | curses.A_BOLD) | hl,
                    )
                    safe_addstr(
                        y, 36, f"{att_s:<6}",
                        (curses.color_pair(PAIR_BADGE) | curses.A_BOLD if att > 0 else curses.color_pair(p_muted) | curses.A_DIM) | hl,
                    )
                    safe_addstr(y, 42, f"{snr_db:>5} {bar:<8} ", m_col | hl)
                    safe_addstr(y, 57, f"{sn_s:>9}  ", curses.color_pair(p_base) | hl)
                    safe_addstr(y, 68, f"#{e['hits']:<5}", curses.color_pair(p_warn) | curses.A_BOLD | hl)
                    safe_addstr(
                        y, 74, f"{e['last']:^12} ",
                        (curses.color_pair(p_good) if e["hits"] > 0 else curses.color_pair(p_muted) | curses.A_DIM) | hl,
                    )
                    safe_addstr(y, 87, f"{st:<10}", st_c | hl)

            safe_addstr(my - 3, 1, active_theme.divider * rule_w, curses.color_pair(PAIR_BORDER))
            safe_addstr(
                my - 2, 1,
                f" LOG: {last_raw[:max(0, mx - 8)].replace(chr(13), '').replace(chr(10), '')}",
                curses.color_pair(PAIR_LOG),
            )
            footer_items = [
                ("[↑/↓]", "Nav"),
                ("[N]", "ew"),
                ("[D]", "el"),
                ("[M]", "ode"),
                ("[A]", "tt"),
                ("[L]", "ock"),
                ("[S]", f"ort:{sort_names[sort_mode]}"),
                ("[t/T]", "Theme"),
                ("[+/-]", "SQL"),
                ("[G/g]", "Gain"),
                ("[R]", "st"),
                ("[Q]", "uit"),
            ]
            fx = 1
            for k_lbl, d_lbl in footer_items:
                if fx >= mx - 2:
                    break
                safe_addstr(my - 1, fx, k_lbl, curses.color_pair(PAIR_ACCENT) | curses.A_BOLD)
                fx += len(k_lbl)
                safe_addstr(my - 1, fx, d_lbl, curses.color_pair(PAIR_BASE))
                fx += len(d_lbl) + 1

            if theme_picker_open:
                modal_w = min(mx - 4, 70)
                modal_h = len(THEME_ORDER) + 5
                top = max(1, (my - modal_h) // 2)
                left = max(1, (mx - modal_w) // 2)
                inner_w = modal_w - 2
                color_mode = "256-color" if getattr(curses, "COLORS", 0) >= 256 else "8-color"
                title = f" THEME STUDIO ({color_mode}) "
                top_bar = "╭─" + title + "─" * max(0, inner_w - len(title) - 1) + "╮"
                safe_addstr(top, left, top_bar[:modal_w], curses.color_pair(PAIR_ACCENT) | curses.A_BOLD)

                for idx, tk in enumerate(THEME_ORDER):
                    row_y = top + 1 + idx
                    th = THEMES[tk]
                    is_hi = (idx == picker_idx)
                    is_saved = (tk == picker_prev_theme)
                    ptr = th.cursor if is_hi else " "
                    tag = "●" if is_saved else " "
                    name_col = f"{idx + 1}. {th.name}"[:18]
                    desc_max = max(0, inner_w - 26)
                    desc_col = th.description[:desc_max]
                    body = f" {ptr} {name_col:<18} {desc_col:<{desc_max}} {tag} "
                    body = body[:inner_w].ljust(inner_w)
                    safe_addstr(row_y, left, "│", curses.color_pair(PAIR_BORDER))
                    if is_hi:
                        hi_attr = (
                            curses.color_pair(PAIR_SELECTED)
                            | curses.A_BOLD
                            | (curses.A_REVERSE if use_underline_sel else 0)
                        )
                        safe_addstr(row_y, left + 1, body, hi_attr)
                    else:
                        safe_addstr(row_y, left + 1, body, curses.color_pair(PAIR_BASE))
                    safe_addstr(row_y, left + modal_w - 1, "│", curses.color_pair(PAIR_BORDER))

                sep_y = top + 1 + len(THEME_ORDER)
                safe_addstr(sep_y, left, "├" + "─" * inner_w + "┤", curses.color_pair(PAIR_BORDER))

                pal_y = sep_y + 1
                safe_addstr(pal_y, left, "│", curses.color_pair(PAIR_BORDER))
                safe_addstr(pal_y, left + 1, " " * inner_w, curses.color_pair(PAIR_BASE))
                px = left + 2
                safe_addstr(pal_y, px, "Palette: ", curses.color_pair(PAIR_MUTED))
                px += 9
                for sw_lbl, sw_pair in (
                    ("HEADER", PAIR_HEADER),
                    ("ACCENT", PAIR_ACCENT),
                    ("GOOD", PAIR_GOOD),
                    ("WARN", PAIR_WARN),
                    ("ALERT", PAIR_ALERT),
                    ("BADGE", PAIR_BADGE),
                    ("VOICE", PAIR_ACTIVE),
                ):
                    chip = f" {sw_lbl} "
                    if px + len(chip) < left + modal_w - 1:
                        safe_addstr(pal_y, px, chip, curses.color_pair(sw_pair) | curses.A_BOLD)
                        px += len(chip) + 1
                safe_addstr(pal_y, left + modal_w - 1, "│", curses.color_pair(PAIR_BORDER))

                hint_y = pal_y + 1
                hint_txt = " [↑/↓]Preview  [1-7]Jump  [Enter]Apply  [Esc]Cancel "
                safe_addstr(hint_y, left, "│", curses.color_pair(PAIR_BORDER))
                safe_addstr(hint_y, left + 1, hint_txt[:inner_w].center(inner_w), curses.color_pair(PAIR_ACCENT))
                safe_addstr(hint_y, left + modal_w - 1, "│", curses.color_pair(PAIR_BORDER))

                bot_y = hint_y + 1
                safe_addstr(bot_y, left, "╰" + "─" * inner_w + "╯", curses.color_pair(PAIR_BORDER))

            stdscr.refresh()
            curses.napms(80)
    finally:
        save_settings(settings)
        stop_evt.set()
        supervisor.stop()


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="AirScan Hybrid Pro — Curses Dashboard for RTLSDR-Airband")
    ap.add_argument("--check-config", action="store_true", help="Validate settings.json and channels.csv, write rtl_airband.conf, and exit.")
    ap.add_argument("--no-resize", action="store_true", help="Do not send terminal resize escape sequence on startup.")
    ap.add_argument("--theme", type=str, default=None, help=f"Start with a specific terminal theme ({', '.join(THEME_ORDER)}).")
    ap.add_argument("--list-themes", action="store_true", help="List all available terminal themes and exit.")
    ap.add_argument("--version", action="version", version=f"AirScan Hybrid Pro {APP_VERSION}")
    return ap.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    if args.list_themes:
        print("Available AirScan Hybrid Pro themes:")
        for tk in THEME_ORDER:
            th = THEMES[tk]
            print(f"  {tk:<14} {th.name:<16} — {th.description}")
        return 0

    theme_override: Optional[str] = None
    if args.theme is not None:
        cleaned = args.theme.strip().lower().replace("-", "_").replace(" ", "_")
        if cleaned not in THEMES:
            print(
                f"[ERROR] Unknown theme '{args.theme}'. Available themes: {', '.join(THEME_ORDER)}",
                file=sys.stderr,
            )
            return 1
        theme_override = cleaned

    if args.check_config:
        try:
            settings = load_settings()
            mapping = build_config_from_csv(settings)
            locked = set(settings.get("locked_out", []))
            att = settings.get("attenuated", {})
            act_cnt, lck_cnt, att_cnt = count_channel_states(mapping, locked, att)
            print(
                f"Config OK ({settings['rx_mode']} mode, theme={settings.get('theme', DEFAULT_THEME)}): "
                f"{len(mapping)} channels ({act_cnt} active, {lck_cnt} locked, {att_cnt} attenuated) -> {CONF_FILE}"
            )
            return 0
        except ConfigError as exc:
            print(f"[CRITICAL ERROR] {exc}", file=sys.stderr)
            return 1

    if not shutil.which("rtl_airband"):
        print("[CRITICAL ERROR] 'rtl_airband' binary not found in PATH.", file=sys.stderr)
        return 1
    if not os.path.exists(CSV_FILE):
        print(f"[CRITICAL ERROR] Channel file missing: {CSV_FILE}", file=sys.stderr)
        return 1

    # Pre-validate before entering curses so config errors report cleanly without terminal flicker.
    try:
        build_config_from_csv(load_settings())
    except ConfigError as exc:
        print(f"[CRITICAL ERROR] {exc}", file=sys.stderr)
        return 1

    if not args.no_resize:
        sys.stdout.write("\x1b[8;32;112t")
        sys.stdout.flush()
        time.sleep(0.1)

    try:
        curses.wrapper(curses_ui, theme_override)
    except KeyboardInterrupt:
        pass
    except ConfigError as exc:
        print(f"\n[CRITICAL ERROR] {exc}\n", file=sys.stderr)
        return 1
    except Exception as exc:
        with open(os.path.join(BASE_DIR, "crash.log"), "w", encoding="utf-8") as fp:
            fp.write(traceback.format_exc())
        print(f"\n[!] AirScan Hybrid Pro error: {exc} (saved to crash.log)\n", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
