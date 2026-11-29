#!/usr/bin/env python3
"""AirScan Hybrid Pro — Modernized Curses Dashboard for RTLSDR-Airband (SN: AIR)."""

from __future__ import annotations

import copy, csv, ctypes, curses, json, os, pty, queue, re, shutil, subprocess, sys, threading, time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CSV_FILE = os.path.join(BASE_DIR, "channels.csv")
CONF_FILE = os.path.join(BASE_DIR, "rtl_airband.conf")
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
REC_DIR = os.path.join(BASE_DIR, "recordings")
ATT_STEPS = (0, 6, 12, 18)  # Per-frequency SNR attenuator steps (dB)

DEFAULT_SETTINGS: Dict[str, Any] = {
    "dual_dongle_mode": False,
    "rx_mode": "scan",
    "retention_hours": 72,
    "locked_out": [],
    "attenuated": {},
    "device_1": {"name": "AIR", "device": 'serial = "AIR";', "gain": 33.0, "squelch": 19.0},
    "device_2": {"name": "SDR2", "device": 'serial = "SDR2";', "gain": 33.0, "squelch": 19.0},
}

os.makedirs(REC_DIR, exist_ok=True)


def probe_sdr_hardware() -> str:
    sers = []
    usb_dir = "/sys/bus/usb/devices"
    if os.path.isdir(usb_dir):
        for name in os.listdir(usb_dir):
            sp = os.path.join(usb_dir, name, "serial")
            if os.path.isfile(sp):
                try:
                    val = open(sp, encoding="utf-8", errors="ignore").read().strip()
                    if val in ("AIR", "OP25") or "RTL" in val.upper():
                        sers.append(val)
                except OSError:
                    pass
    if sers:
        return f"USB SDRs: {', '.join(sorted(set(sers)))}"
    return "RTL-SDR Ready"


def load_settings() -> Dict[str, Any]:
    if not os.path.exists(SETTINGS_FILE):
        save_settings(DEFAULT_SETTINGS); return copy.deepcopy(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        s = copy.deepcopy(DEFAULT_SETTINGS)
        if isinstance(data, dict):
            s.update(data)
            clean_a: Dict[str, int] = {}
            if isinstance(s.get("attenuated"), dict):
                for k, v in s["attenuated"].items():
                    try:
                        if int(v) > 0: clean_a[f"{float(k):.3f}"] = int(v)
                    except (ValueError, TypeError): pass
            s["attenuated"] = clean_a
        return s
    except (json.JSONDecodeError, OSError):
        return copy.deepcopy(DEFAULT_SETTINGS)

def save_settings(settings: Dict[str, Any]) -> None:
    tmp = SETTINGS_FILE + ".tmp"
    clean = {k: v for k, v in settings.items() if not k.startswith("_")}
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(clean, f, indent=2); f.flush(); os.fsync(f.fileno())
        os.replace(tmp, SETTINGS_FILE)
    except OSError: pass


def find_best_cluster(freqs_mhz: List[float], max_span: float = 2.30) -> Tuple[List[float], float]:
    s, best = sorted(freqs_mhz), []
    for i, f0 in enumerate(s):
        g = [x for x in s[i:] if x - f0 <= max_span]
        if len(g) > len(best): best = g
    if not best: return [], 0.0
    ctr = round((best[0] + best[-1]) / 2.0, 4)
    if any(abs(f - ctr) < 0.025 for f in best):
        for off in (0.05, -0.05, 0.075, -0.075):
            c = round(ctr + off, 4)
            if all(0.025 <= abs(f - c) <= 1.18 for f in best): ctr = c; break
    return best, ctr

def build_config_from_csv(settings: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    """Parse channels.csv and build rtl_airband.conf with per-frequency attenuator thresholds."""
    mapping: Dict[str, Dict[str, str]] = {}
    d1_f, d1_l, d1_sq = [], [], []
    d2_f, d2_l, d2_sq = [], [], []
    is_dual = bool(settings.get("dual_dongle_mode", False))
    locked = set(settings.get("locked_out", []))
    atten: Dict[str, int] = settings.get("attenuated", {})
    base_sq1 = float(settings["device_1"].get("squelch", 19.0))
    base_sq2 = float(settings["device_2"].get("squelch", 19.0))

    with open(CSV_FILE, "r", encoding="utf-8") as f:
        for row in csv.reader(f):
            if len(row) < 2:
                continue
            fq_s, nm_s = row[0].strip().replace('"', ""), row[1].strip().replace('"', "")
            if "freq" in fq_s.lower():
                continue
            dongle = row[2].strip() if (is_dual and len(row) >= 3 and row[2].strip() in ("1", "2")) else "1"
            try:
                f_mhz = float(fq_s)
                key = f"{f_mhz:.3f}"
                if key in mapping:
                    continue
                mapping[key] = {"name": nm_s, "dongle": dongle}
                if key in locked:
                    continue
                f_hz = str(int(round(f_mhz * 1_000_000)))
                att_db = int(atten.get(key, 0))
                if is_dual and dongle == "2":
                    d2_f.append(f_hz); d2_l.append(f'"{nm_s}"'); d2_sq.append(f"{base_sq2 + att_db:.1f}")
                else:
                    d1_f.append(f_hz); d1_l.append(f'"{nm_s}"'); d1_sq.append(f"{base_sq1 + att_db:.1f}")
            except ValueError:
                continue

    if not d1_f and not d2_f:
        sys.exit("[CRITICAL ERROR] 'channels.csv' contains no active frequencies.")

    rx_mode = settings.get("rx_mode", "scan")
    mc_keys: List[str] = []
    mc_center = 0.0

    def _dev_block(cfg: Dict[str, Any], freqs: List[str], labels: List[str], sqs: List[str], tpl: str) -> str:
        nonlocal mc_keys, mc_center
        dev = cfg.get("device", 'serial = "AIR";')
        dev = dev if dev.endswith(";") else dev + ";"
        gn = float(cfg.get("gain", 33.0))
        if rx_mode == "multichannel":
            clust, mc_center = find_best_cluster([int(x) / 1e6 for x in freqs])
            cset, chs = {f"{x:.3f}" for x in clust}, []
            for f_hz, lbl, sq in zip(freqs, labels, sqs):
                k = f"{int(f_hz) / 1e6:.3f}"
                if k in cset:
                    mc_keys.append(k)
                    chs.append("\n".join([
                        "    {",
                        f"      freq = {f_hz}; label = {lbl}; squelch_snr_threshold = {sq};",
                        f'      outputs: ({{ type = "pulse"; stream_name = "{k}"; }}, {{ type = "file"; directory = "{REC_DIR}"; filename_template = "{tpl}_mc"; include_freq = true; }});',
                        "    }",
                    ]))
            mc_keys.sort(key=float)
            return "\n".join([
                "  {",
                f'    type = "rtlsdr"; {dev} gain = {gn:.1f}; mode = "multichannel"; centerfreq = {int(round(mc_center * 1e6))};',
                "    channels: (",
                ",\n".join(chs),
                "    );",
                "  }",
            ])
        return "\n".join([
            "  {",
            f'    type = "rtlsdr"; {dev} gain = {gn:.1f}; mode = "scan";',
            "    channels: ({",
            f"      freqs = ( {', '.join(freqs)} );",
            f"      labels = ( {', '.join(labels)} );",
            f"      squelch_snr_threshold = ( {', '.join(sqs)} );",
            f'      outputs: ({{ type = "pulse"; }}, {{ type = "file"; directory = "{REC_DIR}"; filename_template = "{tpl}"; include_freq = true; }});',
            "    });",
            "  }",
        ])

    blocks = []
    if d1_f:
        blocks.append(_dev_block(settings["device_1"], d1_f, d1_l, d1_sq, "airband_d1"))
    if is_dual and d2_f and rx_mode != "multichannel":
        blocks.append(_dev_block(settings["device_2"], d2_f, d2_l, d2_sq, "airband_d2"))

    with open(CONF_FILE, "w", encoding="utf-8") as f:
        f.write("devices:\n(\n" + ",\n".join(blocks) + "\n);\n")
    settings["_mc_keys"] = mc_keys
    settings["_mc_center"] = mc_center
    return mapping


def start_housekeeper(directory: str, max_age_hours: int, stop_event: threading.Event) -> None:
    if max_age_hours <= 0:
        return
    def worker() -> None:
        while not stop_event.is_set():
            cutoff = time.time() - (max_age_hours * 3600)
            if os.path.exists(directory):
                for entry in os.scandir(directory):
                    if entry.is_file() and entry.stat().st_mtime < cutoff:
                        try: os.remove(entry.path)
                        except OSError: pass
            stop_event.wait(600)
    threading.Thread(target=worker, daemon=True, name="Housekeeper").start()


def compute_snr_meter(sig_raw: str, noise_raw: str) -> Tuple[str, str, float]:
    try:
        snr = max(0.0, float(sig_raw) - float(noise_raw))
        filled = int(min(snr, 32.0) / 4.0)
        return f"{int(snr):>2} dB", "█" * filled + "░" * (8 - filled), snr
    except (ValueError, TypeError):
        return "-- dB", "░░░░░░░░", -1.0


def parse_airband_chunk(raw: str, rx_mode: str, mc_keys: List[str], col_map: Dict[int, str]) -> List[Tuple[str, str, bool, str]]:
    clean = re.sub(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])", " ", raw)
    out: List[Tuple[str, str, bool, str]] = []
    for sig, noise, star, fq in re.findall(r"([\-\d]+)\s*/\s*([\-\d]+)\s*(\*?)\s+([\d\.]+)", clean):
        try: out.append((sig, noise, star == "*", f"{float(fq):.3f}"))
        except ValueError: pass
    if out or rx_mode != "multichannel" or not mc_keys: return out
    segs = re.findall(r"\x1B\[(\d+);(\d+)H([^\x1B]*)", raw)
    for _r, c_s, txt in segs:
        for fq in re.findall(r"\b(\d{3}\.\d{2,4})\b", txt):
            nf = f"{float(fq):.3f}"
            if nf in mc_keys: col_map[int(c_s)] = nf
    for _r, c_s, txt in segs:
        col, ms = int(c_s), re.findall(r"([\-\d]+)\s*/\s*([\-\d]+)\s*(\*?)", txt)
        if len(ms) == len(mc_keys):
            for idx, (s, n, st) in enumerate(ms): out.append((s, n, st == "*", mc_keys[idx]))
        elif len(ms) == 1:
            s, n, st = ms[0]
            nf = col_map.get(col) or next((v for k, v in col_map.items() if abs(k - col) <= 4), "")
            if not nf and col >= 1:
                col_map[col] = ""
                sc = sorted(col_map)
                if len(sc) <= len(mc_keys):
                    for idx, x in enumerate(sc): col_map[x] = mc_keys[idx]
                    nf = col_map.get(col, "")
            if nf: out.append((s, n, st == "*", nf))
    return out

def append_channel_to_csv(freq_str: str, name_str: str) -> None:
    need_nl = False
    if os.path.exists(CSV_FILE) and os.path.getsize(CSV_FILE) > 0:
        with open(CSV_FILE, "rb") as rf:
            rf.seek(-1, os.SEEK_END)
            need_nl = rf.read(1) != b"\n"
    with open(CSV_FILE, "a", newline="", encoding="utf-8") as wf:
        if need_nl: wf.write("\n")
        csv.writer(wf).writerow([freq_str, name_str])
        wf.flush(); os.fsync(wf.fileno())


def prompt_text(stdscr: curses.window, label: str, max_len: int = 19) -> Optional[str]:
    buf: List[str] = []
    curses.flushinp(); stdscr.nodelay(False)
    try:
        try: curses.curs_set(1)
        except curses.error: pass
        while True:
            my, mx = stdscr.getmaxyx()
            line = f" {label}{''.join(buf)}"
            try:
                stdscr.addstr(my - 2, 0, line[:max(0, mx - 1)].ljust(max(0, mx - 1)), curses.color_pair(8) | curses.A_BOLD)
                stdscr.move(my - 2, min(mx - 2, len(line))); stdscr.refresh()
            except curses.error: pass
            ch = stdscr.getch()
            if ch == 27: return None
            if ch in (10, 13, curses.KEY_ENTER): return "".join(buf).strip()
            if ch in (curses.KEY_BACKSPACE, 127, 8):
                if buf: buf.pop()
            elif 32 <= ch <= 126 and len(buf) < max_len:
                buf.append(chr(ch))
    finally:
        stdscr.nodelay(True)
        try: curses.curs_set(0)
        except curses.error: pass


def sort_items(freq_data: Dict[str, dict], sort_mode: int) -> List[Tuple[str, dict]]:
    items = list(freq_data.items())
    if sort_mode == 1:
        items.sort(key=lambda x: (-x[1]["hits"], float(x[0])))
    elif sort_mode == 2:
        items.sort(key=lambda x: (-x[1]["last_epoch"], float(x[0])))
    else:
        items.sort(key=lambda x: float(x[0]))
    return items


def curses_ui(stdscr: curses.window) -> None:
    curses.curs_set(0)
    stdscr.nodelay(True)
    curses.use_default_colors()
    for idx, (fg, bg) in enumerate([
        (curses.COLOR_GREEN, -1), (curses.COLOR_CYAN, -1), (curses.COLOR_BLACK, curses.COLOR_CYAN),
        (curses.COLOR_YELLOW, -1), (curses.COLOR_MAGENTA, -1), (curses.COLOR_RED, -1),
        (curses.COLOR_WHITE, -1), (curses.COLOR_BLACK, curses.COLOR_YELLOW),
    ], 1):
        curses.init_pair(idx, fg, bg)

    settings = load_settings()
    is_dual = bool(settings.get("dual_dongle_mode", False))
    config_labels = build_config_from_csv(settings)
    msg_queue: queue.Queue[str] = queue.Queue(maxsize=400)
    stop_evt = threading.Event()
    start_housekeeper(REC_DIR, int(settings.get("retention_hours", 72)), stop_evt)

    sort_mode, scroll_offset, cursor_idx, restarts = 0, 0, 0, 0
    sort_names = ["Freq", "Hits", "Recent"]
    locked_freqs = set(settings.get("locked_out", []))
    attenuated: Dict[str, int] = settings.setdefault("attenuated", {})

    freq_data: Dict[str, dict] = {
        f: {"sig": "--", "noise": "--", "active": False, "last": "--:--:-- --",
            "last_epoch": 0.0, "label": m["name"], "dongle": m["dongle"], "hits": 0, "was_active": False}
        for f, m in config_labels.items()
    }

    def spawn_airband() -> Tuple[subprocess.Popen, int]:
        m_fd, s_fd = pty.openpty()
        p = subprocess.Popen(["rtl_airband", "-c", CONF_FILE, "-f"], stdout=s_fd, stderr=s_fd, close_fds=True, env=os.environ)
        os.close(s_fd)
        return p, m_fd

    def stop_airband(p: subprocess.Popen, m_fd: int) -> None:
        if m_fd >= 0:
            try: os.close(m_fd)
            except OSError: pass
        if p.poll() is None:
            p.terminate()
            try: p.wait(timeout=2.0)
            except subprocess.TimeoutExpired: p.kill()

    proc, m_fd = spawn_airband()
    master_ref = [m_fd]
    col_map: Dict[int, str] = {}
    last_raw = f"Ready | Memory: {len(attenuated)} atten, {len(locked_freqs)} locked | {probe_sdr_hardware()}"

    def reload_airband() -> None:
        nonlocal proc
        old_fd = master_ref[0]
        master_ref[0] = -1
        stop_airband(proc, old_fd)
        time.sleep(0.2)
        save_settings(settings)
        col_map.clear()
        build_config_from_csv(settings)
        proc, new_fd = spawn_airband()
        master_ref[0] = new_fd

    def output_reader() -> None:
        ansi_re = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
        while not stop_evt.is_set():
            fd = master_ref[0]
            if fd < 0:
                time.sleep(0.05); continue
            try:
                chunk = os.read(fd, 4096).decode("utf-8", "ignore")
                if not chunk:
                    time.sleep(0.05); continue
                try: msg_queue.put_nowait(chunk)
                except queue.Full: pass
            except OSError:
                time.sleep(0.05)

    threading.Thread(target=output_reader, daemon=True, name="Reader").start()

    def safe_addstr(y: int, x: int, text: str, attr: int = 0) -> None:
        my, mx = stdscr.getmaxyx()
        if 0 <= y < my and 0 <= x < mx:
            stdscr.addstr(y, x, text[:max(0, mx - x - 1)], attr)

    last_wd = 0.0
    try:
        while True:
            if proc.poll() is not None and (time.time() - last_wd) > 3.0:
                last_wd = time.time(); restarts += 1
                last_raw = f"[WATCHDOG] rtl_airband exited ({proc.returncode}) — restarting (#{restarts})..."
                reload_airband()

            try:
                key = stdscr.getch()
                if key in (ord("q"), ord("Q")): break
                elif key in (ord("s"), ord("S")): sort_mode = (sort_mode + 1) % 3; scroll_offset = 0
                elif key in (ord("m"), ord("M")):
                    nxt = "multichannel" if settings.get("rx_mode", "scan") == "scan" else "scan"
                    settings["rx_mode"] = nxt
                    for it in freq_data.values(): it.update({"active": False, "sig": "--", "noise": "--"})
                    last_raw = f"Switching to {nxt.upper()} mode — reloading..."
                    reload_airband()
                elif key in (ord("r"), ord("R")):
                    for it in freq_data.values(): it["hits"] = 0
                elif key in (ord("+"), ord("="), ord("-"), ord("_")):
                    delta = 1.0 if key in (ord("+"), ord("=")) else -1.0
                    sq = max(1.0, min(50.0, float(settings["device_1"].get("squelch", 19.0)) + delta))
                    settings["device_1"]["squelch"] = sq
                    if is_dual: settings["device_2"]["squelch"] = sq
                    last_raw = f"Base Squelch -> {sq:.1f} dB (reloading...)"
                    reload_airband()
                elif key in (ord("G"), ord("g")):
                    delta = 1.0 if key == ord("G") else -1.0
                    gn = max(0.0, min(49.6, float(settings["device_1"].get("gain", 33.0)) + delta))
                    settings["device_1"]["gain"] = gn
                    if is_dual: settings["device_2"]["gain"] = gn
                    last_raw = f"RF Gain -> {gn:.1f} dB (reloading...)"
                    reload_airband()
                elif key == curses.KEY_UP: cursor_idx = max(0, cursor_idx - 1)
                elif key == curses.KEY_DOWN: cursor_idx = min(max(0, len(freq_data) - 1), cursor_idx + 1)
                elif key in (ord("a"), ord("A")):
                    items_now = sort_items(freq_data, sort_mode)
                    if 0 <= cursor_idx < len(items_now):
                        sel_f = items_now[cursor_idx][0]
                        cur_a = int(attenuated.get(sel_f, 0))
                        nxt_a = ATT_STEPS[(ATT_STEPS.index(cur_a) + 1) % len(ATT_STEPS)] if cur_a in ATT_STEPS else ATT_STEPS[1]
                        if nxt_a == 0: attenuated.pop(sel_f, None)
                        else: attenuated[sel_f] = nxt_a
                        last_raw = f"Attenuator {sel_f} MHz ({freq_data[sel_f]['label']}) -> {'OFF' if nxt_a == 0 else f'+{nxt_a} dB'} (reloading...)"
                        reload_airband()
                elif key in (ord("l"), ord("L"), ord(" ")):
                    items_now = sort_items(freq_data, sort_mode)
                    if 0 <= cursor_idx < len(items_now):
                        sel_f = items_now[cursor_idx][0]
                        if sel_f in locked_freqs:
                            locked_freqs.remove(sel_f); act_s = "UNLOCKED"
                        elif len(locked_freqs) >= len(freq_data) - 1:
                            last_raw = "Cannot lock out the last active frequency!"; continue
                        else:
                            locked_freqs.add(sel_f); act_s = "LOCKED OUT"
                            freq_data[sel_f].update({"active": False, "sig": "--", "noise": "--"})
                        settings["locked_out"] = sorted(locked_freqs)
                        last_raw = f"{sel_f} MHz ({freq_data[sel_f]['label']}) {act_s} (reloading...)"
                        reload_airband()
                elif key in (ord("n"), ord("N")):
                    fq_in = prompt_text(stdscr, "New Freq MHz (e.g. 124.200 | Esc=cancel): ", 12)
                    if not fq_in:
                        last_raw = "Add frequency cancelled."
                    else:
                        try:
                            f_mhz = float(fq_in)
                            if not (24.0 <= f_mhz <= 1700.0): raise ValueError
                            nf = f"{f_mhz:.3f}"
                            if nf in freq_data:
                                last_raw = f"Frequency {nf} MHz already exists."
                            else:
                                nm_in = prompt_text(stdscr, f"Name for {nf} MHz (max 19 chars | Esc=cancel): ", 19)
                                if nm_in is None:
                                    last_raw = "Add frequency cancelled."
                                else:
                                    nm = nm_in.replace(",", " ").replace('"', "").strip() or f"Ch {nf}"
                                    append_channel_to_csv(nf, nm)
                                    freq_data[nf] = {"sig": "--", "noise": "--", "active": False, "last": "--:--:-- --", "last_epoch": 0.0, "label": nm, "dongle": "1", "hits": 0, "was_active": False}
                                    last_raw = f"Added {nf} MHz ({nm}) to channels.csv — reloading..."
                                    reload_airband()
                        except ValueError:
                            last_raw = f"Invalid frequency '{fq_in}' — enter MHz (e.g. 124.200)."
                elif key == curses.KEY_RESIZE: curses.update_lines_cols()
            except curses.error:
                pass

            rx_mode = settings.get("rx_mode", "scan")
            mc_keys = settings.get("_mc_keys", [])
            while not msg_queue.empty():
                chunk = msg_queue.get()
                clean = re.sub(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])", " ", chunk)
                lines = [ln.strip() for ln in clean.split("\n") if ln.strip()]
                if lines: last_raw = lines[-1]
                for sig, noise, is_act, nf in parse_airband_chunk(chunk, rx_mode, mc_keys, col_map):
                    if nf in freq_data:
                        tr = freq_data[nf]
                        if is_act and not tr["was_active"]: tr["hits"] += 1
                        tr.update({"sig": sig, "noise": noise, "active": is_act, "was_active": is_act})
                        if is_act: tr["last"], tr["last_epoch"] = datetime.now().strftime("%I:%M:%S %p"), time.time()

            stdscr.erase()
            my, mx = stdscr.getmaxyx()
            if my < 14 or mx < 100:
                safe_addstr(0, 0, "Terminal too small (Minimum: 100x14).")
                stdscr.refresh(); curses.napms(100); continue

            act_cnt = len(freq_data) - len(locked_freqs)
            sweep_s = act_cnt / 5.0
            cur_gn = float(settings["device_1"].get("gain", 33.0))
            cur_sq = float(settings["device_1"].get("squelch", 19.0))
            clk = datetime.now().strftime("%I:%M:%S %p")
            mc_ctr = settings.get("_mc_center", 0.0)
            m_tag = f"MULTI ({len(mc_keys)}ch @ {mc_ctr:.3f}MHz / 0ms)" if rx_mode == "multichannel" else f"SCAN ({act_cnt}ch / {sweep_s:.1f}s)"
            hdr = f" AIRSCAN HYBRID PRO  |  {m_tag}  |  GAIN: {cur_gn:.1f}dB  |  SQL: {cur_sq:.1f}dB  |  {clk} "
            safe_addstr(0, 0, hdr.ljust(mx - 1), curses.color_pair(3) | curses.A_BOLD)

            stat = f" Active: {act_cnt}  Locked: {len(locked_freqs)}  Atten: {len(attenuated)}  Watchdog: ON (Rst:{restarts})  Recs: {settings.get('retention_hours', 72)}h "
            safe_addstr(1, 1, stat, curses.color_pair(2))
            safe_addstr(2, 1, "─" * (mx - 3), curses.color_pair(2) | curses.A_DIM)
            safe_addstr(3, 2, f"{'':<3}{'FREQ (MHz)':<12}{'CHANNEL NAME':<20}{'ATT':<6}{'SNR':>5}  {'METER':<9}{'SIG/NOISE':>11}  {'HITS':<6}{'LAST ACTIVE':^13}  {'STATUS':<10}", curses.color_pair(2) | curses.A_BOLD)

            items = sort_items(freq_data, sort_mode)
            max_rows = max(1, my - 7)
            cursor_idx = min(cursor_idx, max(0, len(items) - 1))
            if cursor_idx < scroll_offset: scroll_offset = cursor_idx
            elif cursor_idx >= scroll_offset + max_rows: scroll_offset = cursor_idx - max_rows + 1
            visible = items[scroll_offset:scroll_offset + max_rows]

            for i, (f_str, e) in enumerate(visible):
                y = 4 + i
                sel, lck, att = (scroll_offset + i == cursor_idx), (f_str in locked_freqs), int(attenuated.get(f_str, 0))
                snr_db, bar, snr_v = compute_snr_meter(e["sig"], e["noise"])
                sn_s = f"{e['sig']}/{e['noise']}" if e["sig"] != "--" else "--/--"
                att_s = f"+{att}dB" if att > 0 else "  -- "
                m_col = curses.color_pair(1 if snr_v >= 15 else (4 if snr_v >= 6 else (6 if snr_v >= 0 else 2))) | (curses.A_BOLD if snr_v >= 0 else curses.A_DIM)

                if e["active"]:
                    row = f" ● {f_str:>7} MHz  {e['label'][:19]:<20}{att_s:<6}{snr_db:>5}  {bar:<9}{sn_s:>11}  #{e['hits']:<5}{e['last']:^13}  VOICE/REC "
                    safe_addstr(y, 2, row, curses.color_pair(1) | curses.A_BOLD | curses.A_REVERSE)
                else:
                    hl = curses.A_UNDERLINE if sel else 0
                    oob = (rx_mode == "multichannel" and not lck and f_str not in mc_keys)
                    if lck: st, st_c = "LOCKED OUT", curses.color_pair(6) | curses.A_BOLD
                    elif oob: st, st_c = "OUT OF BND", curses.color_pair(7) | curses.A_DIM
                    elif rx_mode == "multichannel": st, st_c = ("ATTEN 0ms", curses.color_pair(4) | curses.A_BOLD) if att > 0 else ("LIVE (0ms)", curses.color_pair(1) | curses.A_BOLD)
                    else: st, st_c = ("ATTENUATED", curses.color_pair(4) | curses.A_BOLD) if att > 0 else ("SCANNING", curses.color_pair(2))
                    safe_addstr(y, 2, f" {'▸' if sel else ' '} ", (curses.color_pair(4) | curses.A_BOLD if sel else curses.color_pair(7)) | hl)
                    safe_addstr(y, 5, f"{f_str:>7} MHz  ", (curses.color_pair(6) | curses.A_DIM if lck else curses.color_pair(2) | curses.A_BOLD) | hl)
                    safe_addstr(y, 17, f"{e['label'][:19]:<20}", (curses.color_pair(6) | curses.A_DIM if lck else curses.color_pair(7) | curses.A_BOLD) | hl)
                    safe_addstr(y, 37, f"{att_s:<6}", (curses.color_pair(8) | curses.A_BOLD if att > 0 else curses.color_pair(7) | curses.A_DIM) | hl)
                    safe_addstr(y, 43, f"{snr_db:>5}  {bar:<9}", m_col | hl)
                    safe_addstr(y, 59, f"{sn_s:>11}  ", curses.color_pair(7) | hl)
                    safe_addstr(y, 72, f"#{e['hits']:<5}", curses.color_pair(4) | curses.A_BOLD | hl)
                    safe_addstr(y, 78, f"{e['last']:^13}  ", (curses.color_pair(1) if e["hits"] > 0 else curses.color_pair(7) | curses.A_DIM) | hl)
                    safe_addstr(y, 93, f"{st:<10}", st_c | hl)

            safe_addstr(my - 3, 1, "─" * (mx - 3), curses.color_pair(2) | curses.A_DIM)
            safe_addstr(my - 2, 2, f"LOG: {last_raw[:mx - 9].replace(chr(13), '').replace(chr(10), '')}", curses.color_pair(5))
            ctrls = f"[↑/↓]Sel [N]New [M]Mode [A]Atten [L]Lock [S]Sort:{sort_names[sort_mode]} [+/-]SQL [G/g]Gain [R]Rst [Q]Quit"
            safe_addstr(my - 1, 2, ctrls, curses.color_pair(7) | curses.A_BOLD)
            stdscr.refresh()
            curses.napms(80)
    finally:
        save_settings(settings)
        stop_evt.set()
        stop_airband(proc, master_ref[0])


if __name__ == "__main__":
    if not shutil.which("rtl_airband"):
        sys.exit("[CRITICAL ERROR] 'rtl_airband' binary not found in PATH.")
    if not os.path.exists(CSV_FILE):
        sys.exit(f"[CRITICAL ERROR] Channel file missing: {CSV_FILE}")
    sys.stdout.write("\x1b[8;32;112t"); sys.stdout.flush(); time.sleep(0.1)
    try:
        curses.wrapper(curses_ui)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        import traceback
        with open(os.path.join(BASE_DIR, "crash.log"), "w", encoding="utf-8") as fp:
            fp.write(traceback.format_exc())
        print(f"\n[!] AirScan Hybrid Pro error: {exc} (saved to crash.log)\n")
