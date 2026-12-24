#!/usr/bin/env python3
"""Comprehensive automated test suite for AirScan Hybrid Pro."""

from __future__ import annotations

import ctypes
import json
import os
import queue
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import hybrid_ui as app


class TempWorkspaceMixin:
    """Redirect hybrid_ui global file paths to an isolated temp directory for each test."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = self._tmpdir.name
        self._orig_paths = (app.CSV_FILE, app.CONF_FILE, app.SETTINGS_FILE, app.REC_DIR)
        app.CSV_FILE = os.path.join(self.tmp, "channels.csv")
        app.CONF_FILE = os.path.join(self.tmp, "rtl_airband.conf")
        app.SETTINGS_FILE = os.path.join(self.tmp, "settings.json")
        app.REC_DIR = os.path.join(self.tmp, "recordings")
        os.makedirs(app.REC_DIR, exist_ok=True)

    def tearDown(self) -> None:
        app.CSV_FILE, app.CONF_FILE, app.SETTINGS_FILE, app.REC_DIR = self._orig_paths
        self._tmpdir.cleanup()


class TestSettingsAndValidation(TempWorkspaceMixin, unittest.TestCase):
    def test_load_creates_defaults_when_missing(self) -> None:
        s = app.load_settings()
        self.assertTrue(os.path.exists(app.SETTINGS_FILE))
        self.assertEqual(s["rx_mode"], "scan")
        self.assertEqual(s["device_1"]["gain"], 33.0)

    def test_deep_merge_partial_device_and_corrupt_fields(self) -> None:
        with open(app.SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({
                "rx_mode": "INVALID_MODE",
                "retention_hours": -5,
                "locked_out": ["122.8", "bad", 133.55, "122.800"],
                "attenuated": {"122.8": 12, "bad": 6, "122.7": 0, "121.5": -6},
                "device_1": {"gain": 999.0},
                "device_2": None,
            }, f)
        s = app.load_settings()
        self.assertEqual(s["rx_mode"], "scan")
        self.assertEqual(s["retention_hours"], 0)
        self.assertEqual(s["locked_out"], ["122.800", "133.550"])
        self.assertEqual(s["attenuated"], {"122.800": 12})
        self.assertEqual(s["device_1"]["gain"], 49.6)
        self.assertEqual(s["device_1"]["squelch"], 19.0)
        self.assertIn("AIR", s["device_1"]["device"])
        self.assertEqual(s["device_2"]["name"], "SDR2")

    def test_corrupt_json_falls_back_to_defaults(self) -> None:
        with open(app.SETTINGS_FILE, "w", encoding="utf-8") as f:
            f.write("{broken json")
        s = app.load_settings()
        self.assertEqual(s["rx_mode"], "scan")
        self.assertEqual(s["retention_hours"], 72)

    def test_save_settings_strips_internal_keys_and_is_atomic(self) -> None:
        s = app.load_settings()
        s["_mc_keys"] = ["122.800"]
        s["_mc_center"] = 122.75
        app.save_settings(s)
        with open(app.SETTINGS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        self.assertNotIn("_mc_keys", raw)
        self.assertNotIn("_mc_center", raw)
        self.assertFalse(os.path.exists(app.SETTINGS_FILE + ".tmp"))


class TestClusterAndConfigGeneration(TempWorkspaceMixin, unittest.TestCase):
    def _write_sample_csv(self) -> None:
        with open(app.CSV_FILE, "w", encoding="utf-8-sig", newline="\n") as f:
            f.write(
                '"Frequency"," Name"\n'
                '# comment line\n'
                '122.8," Baraga/Local"\n'
                '122.7," Houghton \\"CTAF\\""\n'
                '133.55," ZMP West UP"\n'
                '122.9," MULTICOM / SAR"\n'
                '123.45," Plane-to-Plane"\n'
            )

    def test_find_best_cluster_avoids_dc_spike(self) -> None:
        # 122.800 is exact midpoint of 122.700 and 122.900 -> DC spike avoidance must shift center
        cluster, ctr = app.find_best_cluster([122.7, 122.8, 122.9, 134.6])
        self.assertEqual(cluster, [122.7, 122.8, 122.9])
        for f in cluster:
            self.assertGreaterEqual(abs(f - ctr), 0.025)
            self.assertLessEqual(abs(f - ctr), 1.18)

    def test_build_scan_config_and_escaping(self) -> None:
        self._write_sample_csv()
        s = app.load_settings()
        s["attenuated"] = {"122.800": 12}
        s["locked_out"] = ["133.550", "999.999"]
        mapping = app.build_config_from_csv(s)
        self.assertEqual(len(mapping), 5)
        with open(app.CONF_FILE, "r", encoding="utf-8") as f:
            conf = f.read()
        self.assertIn('mode = "scan";', conf)
        self.assertIn("122800000", conf)
        self.assertNotIn("133550000", conf)
        self.assertIn("31.0", conf)  # base 19.0 + 12 dB
        self.assertIn('Houghton \\\\CTAF\\\\', conf)
        self.assertFalse(os.path.exists(app.CONF_FILE + ".tmp"))

    def test_build_multichannel_config_order_matches_mc_keys(self) -> None:
        self._write_sample_csv()
        s = app.load_settings()
        s["rx_mode"] = "multichannel"
        app.build_config_from_csv(s)
        with open(app.CONF_FILE, "r", encoding="utf-8") as f:
            conf = f.read()
        self.assertIn('mode = "multichannel";', conf)
        # Verify channels appear in rtl_airband.conf in the EXACT SAME order as s["_mc_keys"]!
        import re
        conf_freqs = [f"{int(x) / 1e6:.3f}" for x in re.findall(r"\bfreq\s*=\s*(\d+);", conf)]
        self.assertEqual(conf_freqs, s["_mc_keys"])
        self.assertEqual(conf_freqs, sorted(conf_freqs, key=float))

    def test_dual_dongle_multichannel_never_empty(self) -> None:
        with open(app.CSV_FILE, "w", encoding="utf-8", newline="\n") as f:
            f.write(
                "Frequency,Name,Dongle\n"
                "122.800,Ch1,1\n"
                "133.550,Ch2,2\n"
                "134.600,Ch3,2\n"
            )
        s = app.load_settings()
        s["dual_dongle_mode"] = True
        s["rx_mode"] = "multichannel"
        s["locked_out"] = ["122.800"]  # All device_1 channels locked out!
        app.build_config_from_csv(s)
        with open(app.CONF_FILE, "r", encoding="utf-8") as f:
            conf = f.read()
        self.assertIn('serial = "SDR2";', conf)
        self.assertEqual(s["_mc_keys"], ["133.550", "134.600"])

    def test_all_locked_raises_config_error(self) -> None:
        with open(app.CSV_FILE, "w", encoding="utf-8", newline="\n") as f:
            f.write("Frequency,Name\n122.800,Only\n")
        s = app.load_settings()
        s["locked_out"] = ["122.800"]
        with self.assertRaises(app.ConfigError):
            app.build_config_from_csv(s)

    @unittest.skipUnless(shutil.which("rtl_airband"), "rtl_airband binary not installed")
    def test_generated_configs_accepted_by_real_rtl_airband(self) -> None:
        self._write_sample_csv()
        for mode in ("scan", "multichannel"):
            s = app.load_settings()
            s["rx_mode"] = mode
            s["device_1"]["device"] = 'serial = "TEST_NONEXISTENT_SN_000";'
            app.build_config_from_csv(s)
            res = subprocess.run(
                ["rtl_airband", "-f", "-e", "-c", app.CONF_FILE],
                capture_output=True,
                text=True,
                timeout=5,
            )
            combined = res.stdout + res.stderr
            self.assertNotIn("Configuration error", combined, f"Config syntax error in {mode} mode: {combined}")
            self.assertIn("TEST_NONEXISTENT_SN_000", combined)


class TestAirbandParser(unittest.TestCase):
    def test_scan_mode_basic_and_sub100_over1000_mhz(self) -> None:
        p = app.AirbandParser()
        raw = " -45/-52* 122.800 \n  -60/-58  28.500 \n -30/-50* 1090.000 \n"
        updates, lines = p.feed(raw, "scan", [], flush=False)
        self.assertEqual(
            updates,
            [
                ("-45", "-52", True, "122.800"),
                ("-60", "-58", False, "28.500"),
                ("-30", "-50", True, "1090.000"),
            ],
        )
        self.assertTrue(len(lines) >= 3)

    def test_multichannel_rtl_airband_v5_cursor_f_format(self) -> None:
        """Regression test: rtl_airband v5.3.0 uses ESC[row;colf (not H!) for multichannel updates."""
        p = app.AirbandParser()
        mc_keys = ["122.700", "122.800", "122.900"]
        stream = (
            "\x1B[1;1H 122.700   122.800   122.900  "
            "\x1B[2;1f -45/-52* "
            "\x1B[2;11f -48/-50  "
            "\x1B[2;21f -25/-55* "
        )
        updates, _ = p.feed(stream, "multichannel", mc_keys, flush=False)
        self.assertEqual(
            updates,
            [
                ("-45", "-52", True, "122.700"),
                ("-48", "-50", False, "122.800"),
                ("-25", "-55", True, "122.900"),
            ],
        )

    def test_multichannel_one_byte_fragmentation(self) -> None:
        """Streaming 1 byte at a time must produce identical parsed readings."""
        p = app.AirbandParser()
        mc_keys = ["119.100", "119.975", "121.500"]
        stream = (
            "\x1B[1;1H 119.100   119.975   121.500  "
            "\x1B[2;1f -41/-53* "
            "\x1B[2;11f -55/-54  "
            "\x1B[2;21f -22/-50* "
        )
        collected = []
        for ch in stream:
            u, _ = p.feed(ch, "multichannel", mc_keys, flush=False)
            collected.extend(u)
        u, _ = p.feed("", "multichannel", mc_keys, flush=True)
        collected.extend(u)
        self.assertEqual(
            collected,
            [
                ("-41", "-53", True, "119.100"),
                ("-55", "-54", False, "119.975"),
                ("-22", "-50", True, "121.500"),
            ],
        )

    def test_scan_mode_one_byte_fragmentation(self) -> None:
        """Scan mode split between sig/noise and frequency must never drop or corrupt readings."""
        p = app.AirbandParser()
        stream = "\x1B[2;1f -34/-52* 123.725 \x1B[2;1f -58/-56  122.800 "
        collected = []
        for ch in stream:
            u, _ = p.feed(ch, "scan", [], flush=False)
            collected.extend(u)
        u, _ = p.feed("", "scan", [], flush=True)
        collected.extend(u)
        self.assertEqual(
            collected,
            [
                ("-34", "-52", True, "123.725"),
                ("-58", "-56", False, "122.800"),
            ],
        )

    def test_multichannel_multi_row_headers(self) -> None:
        p = app.AirbandParser()
        mc_keys = ["122.700", "122.800", "133.550", "134.600"]
        stream = (
            "\x1B[1;1H 122.700   122.800  "
            "\x1B[3;1H 133.550   134.600  "
            "\x1B[2;1f -40/-50* "
            "\x1B[4;11f -30/-55* "
        )
        updates, _ = p.feed(stream, "multichannel", mc_keys, flush=False)
        self.assertEqual(
            updates,
            [
                ("-40", "-50", True, "122.700"),
                ("-30", "-55", True, "134.600"),
            ],
        )

    def test_multichannel_values_before_header_stride_fallback(self) -> None:
        p = app.AirbandParser()
        mc_keys = ["122.700", "122.800", "122.900"]
        stream = "\x1B[2;11f -35/-55* \x1B[2;21f -50/-51  "
        updates, _ = p.feed(stream, "multichannel", mc_keys, flush=False)
        self.assertEqual(
            updates,
            [
                ("-35", "-55", True, "122.800"),
                ("-50", "-51", False, "122.900"),
            ],
        )


class TestStateLogicAndRegressions(TempWorkspaceMixin, unittest.TestCase):
    def test_stale_locked_out_does_not_break_counts_or_lockout_guard(self) -> None:
        """Regression test: 15 stale locked_out entries with 11 active CSV channels caused -4 active & blocked lockout."""
        freq_data = {f"122.{i}00": {"dongle": "1"} for i in range(1, 5)}
        stale_locked = {f"30{i}.000" for i in range(1, 10)}
        att = {"122.100": 6, "999.000": 12}

        act, lck, att_cnt = app.count_channel_states(freq_data, stale_locked, att)
        self.assertEqual((act, lck, att_cnt), (4, 0, 1))
        self.assertTrue(app.can_deactivate_channel(freq_data, stale_locked, "122.100"))

        # Lock out 3 of 4 channels -> last remaining cannot be locked out
        locked = stale_locked | {"122.100", "122.200", "122.300"}
        act2, lck2, _ = app.count_channel_states(freq_data, locked, att)
        self.assertEqual((act2, lck2), (1, 3))
        self.assertFalse(app.can_deactivate_channel(freq_data, locked, "122.400"))

    def test_scan_mode_clears_previous_active_channel_and_counts_next_hit(self) -> None:
        """Regression test: moving to another freq in scan mode must clear prior VOICE/REC so hits count again."""
        freq_data = {
            "122.800": {"sig": "--", "noise": "--", "active": False, "was_active": False, "hits": 0, "last": "--", "last_epoch": 0.0, "dongle": "1"},
            "122.700": {"sig": "--", "noise": "--", "active": False, "was_active": False, "hits": 0, "last": "--", "last_epoch": 0.0, "dongle": "1"},
            "133.550": {"sig": "--", "noise": "--", "active": False, "was_active": False, "hits": 0, "last": "--", "last_epoch": 0.0, "dongle": "2"},
        }
        # Hit 1 on 122.800 (dongle 1) and active on 133.550 (dongle 2)
        app.apply_airband_updates(freq_data, [("-20", "-50", True, "122.800"), ("-25", "-55", True, "133.550")], "scan", "10:00:00 AM", 100.0)
        self.assertTrue(freq_data["122.800"]["active"])
        self.assertEqual(freq_data["122.800"]["hits"], 1)
        self.assertTrue(freq_data["133.550"]["active"])

        # Dongle 1 hops to 122.700 (inactive) -> must clear 122.800, MUST NOT disturb dongle 2 (133.550)
        app.apply_airband_updates(freq_data, [("-52", "-51", False, "122.700")], "scan", "10:00:01 AM", 101.0)
        self.assertFalse(freq_data["122.800"]["active"])
        self.assertTrue(freq_data["133.550"]["active"])

        # Dongle 1 returns to 122.800 with another voice transmission -> hits must become 2!
        app.apply_airband_updates(freq_data, [("-22", "-50", True, "122.800")], "scan", "10:00:05 AM", 105.0)
        self.assertTrue(freq_data["122.800"]["active"])
        self.assertEqual(freq_data["122.800"]["hits"], 2)

    def test_cursor_stays_pinned_to_selected_freq_on_resort(self) -> None:
        freq_data = {
            "122.700": {"hits": 1, "last_epoch": 10.0},
            "122.800": {"hits": 5, "last_epoch": 20.0},
            "122.900": {"hits": 2, "last_epoch": 30.0},
        }
        items = app.sort_items(freq_data, sort_mode=1)  # Hits: 122.800, 122.900, 122.700
        idx, sel = app.resolve_cursor(items, "122.700", 0)
        self.assertEqual((idx, sel), (2, "122.700"))
        # 122.700 jumps to top of hits
        freq_data["122.700"]["hits"] = 10
        items2 = app.sort_items(freq_data, sort_mode=1)
        idx2, sel2 = app.resolve_cursor(items2, sel, idx)
        self.assertEqual((idx2, sel2), (0, "122.700"))

    def test_snr_meter_clamping_and_formatting(self) -> None:
        self.assertEqual(app.compute_snr_meter("--", "--"), ("-- dB", "░░░░░░░░", -1.0))
        self.assertEqual(app.compute_snr_meter("-50", "-40"), (" 0 dB", "░░░░░░░░", 0.0))
        self.assertEqual(app.compute_snr_meter("-20", "-52"), ("32 dB", "████████", 32.0))
        lbl, bar, val = app.compute_snr_meter("200", "0")
        self.assertEqual(lbl, "99 dB")
        self.assertEqual(bar, "████████")
        self.assertEqual(val, 200.0)

    def test_csv_append_and_atomic_remove_use_lf(self) -> None:
        with open(app.CSV_FILE, "w", encoding="utf-8", newline="\n") as f:
            f.write("Frequency,Name\n122.800,Baraga\n")
        app.append_channel_to_csv("124.200", "New Freq")
        with open(app.CSV_FILE, "rb") as f:
            raw = f.read()
        self.assertNotIn(b"\r", raw)
        self.assertIn(b"124.200,New Freq\n", raw)

        self.assertTrue(app.remove_channel_from_csv("122.800"))
        with open(app.CSV_FILE, "rb") as f:
            raw2 = f.read()
        self.assertNotIn(b"122.800", raw2)
        self.assertIn(b"124.200,New Freq\n", raw2)
        self.assertNotIn(b"\r", raw2)

    def test_housekeeper_prunes_old_files_and_skips_symlinks(self) -> None:
        now = 1_700_000_000.0
        old_f = os.path.join(app.REC_DIR, "old.mp3")
        new_f = os.path.join(app.REC_DIR, "new.mp3")
        outside = os.path.join(self.tmp, "outside.mp3")
        link_f = os.path.join(app.REC_DIR, "link.mp3")

        for p in (old_f, new_f, outside):
            with open(p, "w", encoding="utf-8") as f:
                f.write("audio")
        os.utime(old_f, (now - 10 * 3600, now - 10 * 3600))
        os.utime(new_f, (now - 1 * 3600, now - 1 * 3600))
        os.utime(outside, (now - 100 * 3600, now - 100 * 3600))
        os.symlink(outside, link_f)

        removed = app.prune_old_recordings(app.REC_DIR, max_age_hours=5, now=now)
        self.assertEqual(removed, 1)
        self.assertFalse(os.path.exists(old_f))
        self.assertTrue(os.path.exists(new_f))
        self.assertTrue(os.path.exists(outside))
        self.assertTrue(os.path.islink(link_f))

    def test_probe_sdr_hardware_detects_vid_pid_and_configured_serial(self) -> None:
        fake_usb = os.path.join(self.tmp, "usb")
        d1 = os.path.join(fake_usb, "1-1")
        d2 = os.path.join(fake_usb, "1-2")
        os.makedirs(d1)
        os.makedirs(d2)
        with open(os.path.join(d1, "idVendor"), "w", encoding="utf-8") as f:
            f.write("0bda\n")
        with open(os.path.join(d1, "idProduct"), "w", encoding="utf-8") as f:
            f.write("2838\n")
        with open(os.path.join(d1, "serial"), "w", encoding="utf-8") as f:
            f.write("00000001\n")
        with open(os.path.join(d2, "serial"), "w", encoding="utf-8") as f:
            f.write("MY_CUSTOM_SDR\n")

        s = app.load_settings()
        s["device_1"]["device"] = 'serial = "MY_CUSTOM_SDR";'
        res = app.probe_sdr_hardware(s, usb_dir=fake_usb)
        self.assertIn("00000001", res)
        self.assertIn("MY_CUSTOM_SDR", res)


class TestSupervisorPTYAndBackoff(TempWorkspaceMixin, unittest.TestCase):
    def test_supervisor_reads_pty_output_and_stops_cleanly(self) -> None:
        mock_bin = os.path.join(self.tmp, "mock_airband.sh")
        with open(mock_bin, "w", encoding="utf-8") as f:
            f.write(
                "#!/bin/sh\n"
                "printf '\\033[1;1H 122.800  \\033[2;1f -30/-55* '\n"
                "sleep 5\n"
            )
        os.chmod(mock_bin, os.stat(mock_bin).st_mode | stat.S_IEXEC)

        q: queue.Queue[str] = queue.Queue(maxsize=50)
        sup = app.AirbandSupervisor(q, binary=mock_bin)
        sup.start(app.CONF_FILE)
        try:
            deadline = time.time() + 3.0
            chunks = []
            while time.time() < deadline:
                try:
                    chunks.append(q.get(timeout=0.1))
                    if "-30/-55*" in "".join(chunks):
                        break
                except queue.Empty:
                    pass
            p = app.AirbandParser()
            updates, _ = p.feed("".join(chunks), "multichannel", ["122.800"], flush=True)
            self.assertEqual(updates, [("-30", "-55", True, "122.800")])
        finally:
            sup.stop()
        self.assertEqual(sup.master_fd, -1)
        self.assertIsNone(sup.proc)

    def test_watchdog_exponential_backoff_and_healthy_reset(self) -> None:
        q: queue.Queue[str] = queue.Queue()
        sup = app.AirbandSupervisor(q)
        # Simulated exited process (proc is None -> poll() returns -1)
        self.assertTrue(sup.should_restart(now=100.0))
        self.assertEqual(sup.backoff, 6.0)
        self.assertFalse(sup.should_restart(now=105.0))  # within 6s backoff
        self.assertTrue(sup.should_restart(now=106.5))
        self.assertEqual(sup.backoff, 12.0)

    def test_curses_ui_end_to_end_pty_smoke(self) -> None:
        """Launch hybrid_ui.py --no-resize in a 100x24 PTY with a mock rtl_airband and verify live UI + clean quit."""
        import fcntl
        import pty
        import select
        import struct
        import termios

        fake_bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(fake_bin_dir)
        mock_airband = os.path.join(fake_bin_dir, "rtl_airband")
        with open(mock_airband, "w", encoding="utf-8") as f:
            f.write(
                "#!/bin/sh\n"
                "while true; do\n"
                "  printf ' -22/-52* 122.800 \\n'\n"
                "  sleep 0.1\n"
                "done\n"
            )
        os.chmod(mock_airband, os.stat(mock_airband).st_mode | stat.S_IEXEC)

        # Isolated copy of hybrid_ui.py inside temp dir so it uses temp channels.csv/settings.json
        ui_copy = os.path.join(self.tmp, "hybrid_ui.py")
        shutil.copy2(os.path.join(ROOT_DIR, "hybrid_ui.py"), ui_copy)
        with open(os.path.join(self.tmp, "channels.csv"), "w", encoding="utf-8", newline="\n") as f:
            f.write("Frequency,Name\n122.800,Baraga/Local\n122.700,Houghton CTAF\n")

        m_fd, s_fd = pty.openpty()
        fcntl.ioctl(s_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 100, 0, 0))
        env = os.environ.copy()
        env["TERM"] = "xterm-256color"
        env["PATH"] = fake_bin_dir + os.pathsep + env.get("PATH", "")

        proc = subprocess.Popen(
            [sys.executable, ui_copy, "--no-resize"],
            stdin=s_fd,
            stdout=s_fd,
            stderr=s_fd,
            env=env,
            close_fds=True,
        )
        os.close(s_fd)
        captured = bytearray()
        try:
            deadline = time.time() + 3.0
            sent_keys = False
            while time.time() < deadline:
                r, _, _ = select.select([m_fd], [], [], 0.1)
                if r:
                    try:
                        data = os.read(m_fd, 4096)
                        if not data:
                            break
                        captured.extend(data)
                    except OSError:
                        break
                if not sent_keys and b"VOICE/REC" in captured:
                    os.write(m_fd, b"srq")
                    sent_keys = True
                if proc.poll() is not None:
                    break
            if proc.poll() is None:
                os.write(m_fd, b"q")
                proc.wait(timeout=3.0)
        finally:
            os.close(m_fd)
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)

        screen_text = captured.decode("utf-8", "ignore")
        self.assertEqual(proc.returncode, 0, f"UI exited with {proc.returncode}; output: {screen_text[-300:]}")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "crash.log")), "Unexpected crash.log generated")
        self.assertIn("AIRSCAN HYBRID PRO", screen_text)
        self.assertIn("122.800", screen_text)
        self.assertIn("VOICE/REC", screen_text)


class TestThemes(TempWorkspaceMixin, unittest.TestCase):
    def test_theme_normalization_and_cycling(self) -> None:
        self.assertEqual(app.normalize_theme_key("radar"), "radar")
        self.assertEqual(app.normalize_theme_key("  HIGH-CONTRAST "), "high_contrast")
        self.assertEqual(app.normalize_theme_key("unknown_theme"), app.DEFAULT_THEME)
        self.assertEqual(app.normalize_theme_key(None), app.DEFAULT_THEME)

        cur = app.THEME_ORDER[0]
        seen = [cur]
        for _ in range(len(app.THEME_ORDER)):
            cur = app.cycle_theme_key(cur, 1)
            seen.append(cur)
        self.assertEqual(seen[0], seen[-1])
        self.assertEqual(len(set(seen)), len(app.THEME_ORDER))

    def test_all_themes_define_complete_256_and_8_color_palettes(self) -> None:
        expected_pairs = set(range(app.PAIR_BASE, app.PAIR_SEL_ALERT + 1))
        for key in app.THEME_ORDER:
            th = app.THEMES[key]
            self.assertEqual(th.key, key)
            self.assertTrue(th.name and th.description)
            self.assertEqual(set(th.palette_256.keys()), expected_pairs)
            self.assertEqual(set(th.palette_8.keys()), expected_pairs)
            for fg, bg in th.palette_256.values():
                self.assertTrue(-1 <= fg <= 255, f"{key} invalid 256 fg {fg}")
                self.assertTrue(-1 <= bg <= 255, f"{key} invalid 256 bg {bg}")
            for fg, bg in th.palette_8.values():
                self.assertTrue(-1 <= fg <= 7, f"{key} invalid 8-color fg {fg}")
                self.assertTrue(-1 <= bg <= 7, f"{key} invalid 8-color bg {bg}")

    def test_settings_persists_valid_theme_and_sanitizes_invalid(self) -> None:
        with open(app.SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({"theme": "Midnight"}, f)
        s = app.load_settings()
        self.assertEqual(s["theme"], "midnight")

        with open(app.SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump({"theme": "nonexistent"}, f)
        s2 = app.load_settings()
        self.assertEqual(s2["theme"], app.DEFAULT_THEME)

    def test_snr_meter_custom_theme_glyphs(self) -> None:
        self.assertEqual(app.compute_snr_meter("--", "--", "■", "·"), ("-- dB", "········", -1.0))
        self.assertEqual(app.compute_snr_meter("-20", "-52", "▰", "▱"), ("32 dB", "▰▰▰▰▰▰▰▰", 32.0))

    def test_cli_list_themes_and_invalid_theme_flag(self) -> None:
        res_list = subprocess.run(
            [sys.executable, os.path.join(ROOT_DIR, "hybrid_ui.py"), "--list-themes"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(res_list.returncode, 0)
        for tk in app.THEME_ORDER:
            self.assertIn(tk, res_list.stdout)

        res_bad = subprocess.run(
            [sys.executable, os.path.join(ROOT_DIR, "hybrid_ui.py"), "--theme", "does_not_exist"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(res_bad.returncode, 1)
        self.assertIn("Unknown theme", res_bad.stderr)

    def test_curses_ui_theme_cycle_and_theme_studio_pty(self) -> None:
        import fcntl
        import pty
        import select
        import struct
        import termios

        fake_bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(fake_bin_dir)
        mock_airband = os.path.join(fake_bin_dir, "rtl_airband")
        with open(mock_airband, "w", encoding="utf-8") as f:
            f.write(
                "#!/bin/sh\n"
                "while true; do\n"
                "  printf ' -28/-52* 122.800 \\n'\n"
                "  sleep 0.1\n"
                "done\n"
            )
        os.chmod(mock_airband, os.stat(mock_airband).st_mode | stat.S_IEXEC)

        ui_copy = os.path.join(self.tmp, "hybrid_ui.py")
        shutil.copy2(os.path.join(ROOT_DIR, "hybrid_ui.py"), ui_copy)
        with open(os.path.join(self.tmp, "channels.csv"), "w", encoding="utf-8", newline="\n") as f:
            f.write("Frequency,Name\n122.800,Baraga/Local\n122.700,Houghton CTAF\n")

        m_fd, s_fd = pty.openpty()
        fcntl.ioctl(s_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 100, 0, 0))
        env = os.environ.copy()
        env["TERM"] = "xterm-256color"
        env["PATH"] = fake_bin_dir + os.pathsep + env.get("PATH", "")

        proc = subprocess.Popen(
            [sys.executable, ui_copy, "--no-resize", "--theme", "radar"],
            stdin=s_fd,
            stdout=s_fd,
            stderr=s_fd,
            env=env,
            close_fds=True,
        )
        os.close(s_fd)
        captured = bytearray()
        stage = 0
        try:
            deadline = time.time() + 5.0
            while time.time() < deadline:
                r, _, _ = select.select([m_fd], [], [], 0.1)
                if r:
                    try:
                        data = os.read(m_fd, 4096)
                        if not data:
                            break
                        captured.extend(data)
                    except OSError:
                        break
                if stage == 0 and b"ATC Radar" in captured:
                    # Cycle once: radar -> cockpit
                    os.write(m_fd, b"t")
                    stage = 1
                elif stage == 1 and b"Cockpit Amber" in captured:
                    # Open Theme Studio
                    os.write(m_fd, b"T")
                    stage = 2
                elif stage == 2 and b"THEME STUDIO" in captured:
                    # Preview theme 5 (Synthwave) and cancel with Esc -> reverts to cockpit
                    os.write(m_fd, b"5\x1b")
                    stage = 3
                elif stage == 3 and b"Theme picker cancelled" in captured:
                    # Re-open Theme Studio, pick theme 4 (Midnight Glass), apply with Enter, then quit
                    os.write(m_fd, b"T")
                    stage = 4
                elif stage == 4 and b"THEME STUDIO" in captured.split(b"Theme picker cancelled", 1)[-1]:
                    os.write(m_fd, b"4\r")
                    stage = 5
                elif stage == 5 and b"Theme saved: Midnight Glass" in captured:
                    os.write(m_fd, b"q")
                    stage = 6
                if proc.poll() is not None:
                    break
            if proc.poll() is None:
                os.write(m_fd, b"q")
                proc.wait(timeout=3.0)
        finally:
            os.close(m_fd)
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)

        screen_text = captured.decode("utf-8", "ignore")
        self.assertEqual(proc.returncode, 0, f"UI exited with {proc.returncode}; tail: {screen_text[-300:]}")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "crash.log")))
        self.assertEqual(stage, 6, f"Did not reach final stage (stage={stage})")
        with open(os.path.join(self.tmp, "settings.json"), "r", encoding="utf-8") as sf:
            saved = json.load(sf)
        self.assertEqual(saved["theme"], "midnight")


class TestCLibEngine(unittest.TestCase):
    def test_libengine_exports_and_bounds_safety(self) -> None:
        so_path = os.path.join(ROOT_DIR, "libengine.so")
        self.assertTrue(os.path.exists(so_path), "libengine.so missing")
        lib = ctypes.CDLL(so_path)
        lib.check_radio_count.restype = ctypes.c_int
        lib.get_radio_name.argtypes = [ctypes.c_int]
        lib.get_radio_name.restype = ctypes.c_char_p
        lib.get_radio_serial.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        lib.get_radio_serial.restype = ctypes.c_int

        cnt = lib.check_radio_count()
        self.assertGreaterEqual(cnt, 0)
        self.assertEqual(lib.get_radio_name(-1), b"No Radio Found")
        self.assertEqual(lib.get_radio_name(9999), b"No Radio Found")

        buf = ctypes.create_string_buffer(16)
        self.assertEqual(lib.get_radio_serial(-1, buf, 16), -1)
        self.assertEqual(lib.get_radio_serial(0, None, 16), -1)
        self.assertEqual(lib.get_radio_serial(0, buf, 0), -1)


if __name__ == "__main__":
    unittest.main()
