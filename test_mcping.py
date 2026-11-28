#!/usr/bin/env python3
"""Unit and integration tests for mcping using a localhost mock SLP TCP server."""

import contextlib
import io
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest

import mcping


class MockSLPServer:
    """Minimal localhost TCP server speaking Minecraft 1.7+ Server List Ping."""

    def __init__(self, payloads, echo_ping=True, ping_delay=0.0, fail_on_calls=None):
        self.payloads = payloads if isinstance(payloads, list) else [payloads]
        self.echo_ping = echo_ping
        self.ping_delay = ping_delay
        self.fail_on_calls = set(fail_on_calls or ())
        self.received_handshakes = []
        self.calls = 0

        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.host, self.port = self._sock.getsockname()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def close(self):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    def _serve(self):
        self._sock.settimeout(0.1)
        while not self._stop.is_set():
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.calls += 1
            call_num = self.calls
            threading.Thread(
                target=self._handle_client,
                args=(conn, call_num),
                daemon=True,
            ).start()

    def _handle_client(self, conn, call_num):
        with conn:
            conn.settimeout(2.0)
            if call_num in self.fail_on_calls:
                return

            try:
                hs_pkt = mcping.read_packet(conn)
                pkt_id, off = mcping.unpack_varint(hs_pkt, 0)
                proto, off = mcping.unpack_varint(hs_pkt, off)
                host_len, off = mcping.unpack_varint(hs_pkt, off)
                hs_host = hs_pkt[off : off + host_len].decode("utf-8")
                off += host_len
                hs_port = struct.unpack(">H", hs_pkt[off : off + 2])[0]
                off += 2
                next_state, _ = mcping.unpack_varint(hs_pkt, off)
                self.received_handshakes.append(
                    {
                        "packet_id": pkt_id,
                        "protocol": proto,
                        "host": hs_host,
                        "port": hs_port,
                        "next_state": next_state,
                    }
                )

                req_pkt = mcping.read_packet(conn)
                req_id, _ = mcping.unpack_varint(req_pkt, 0)
                if req_id != 0x00:
                    return

                idx = min(call_num - 1, len(self.payloads) - 1)
                payload_obj = self.payloads[idx]
                status_pkt_id = payload_obj.get("_override_packet_id", 0x00)
                clean_payload = {k: v for k, v in payload_obj.items() if k != "_override_packet_id"}
                body = mcping.pack_string(json.dumps(clean_payload))
                mcping.send_packet(conn, status_pkt_id, body)

                ping_pkt = mcping.read_packet(conn)
                ping_id, poff = mcping.unpack_varint(ping_pkt, 0)
                if ping_id == 0x01 and poff + 8 <= len(ping_pkt):
                    token = struct.unpack(">q", ping_pkt[poff : poff + 8])[0]
                    if self.ping_delay > 0:
                        time.sleep(self.ping_delay)
                    reply_token = token if self.echo_ping else token ^ 0xFF
                    mcping.send_packet(conn, 0x01, struct.pack(">q", reply_token))
            except (OSError, ConnectionError, ValueError):
                return


SAMPLE_STATUS = {
    "version": {"name": "Paper 1.21.4", "protocol": 769},
    "players": {
        "max": 100,
        "online": 18,
        "sample": [
            {"name": "§aAlex", "id": "00000000-0000-0000-0000-000000000001"},
            {"name": "§bSteve", "id": "00000000-0000-0000-0000-000000000002"},
        ],
    },
    "description": "§a§lSurvival Realm\n§7Season 4 §eNow Live!",
    "favicon": "data:image/png;base64,iVBORw0KGgo=",
}


class TestVarIntAndFraming(unittest.TestCase):
    def test_varint_roundtrip(self):
        for val in (0, 1, 127, 128, 255, 765, 25565, 2097151, 2147483647):
            encoded = mcping.pack_varint(val)
            decoded, next_offset = mcping.unpack_varint(encoded, 0)
            self.assertEqual(decoded, val)
            self.assertEqual(next_offset, len(encoded))

    def test_varint_specific_wire_encodings(self):
        self.assertEqual(mcping.pack_varint(0), b"\x00")
        self.assertEqual(mcping.pack_varint(127), b"\x7f")
        self.assertEqual(mcping.pack_varint(128), b"\x80\x01")
        self.assertEqual(mcping.pack_varint(25565), b"\xdd\xc7\x01")

    def test_varint_errors(self):
        with self.assertRaises(ValueError):
            mcping.unpack_varint(b"\x80\x80\x80\x80\x80\x01", 0)
        with self.assertRaises(ValueError):
            mcping.unpack_varint(b"\x80", 0)

    def test_packet_send_and_read_over_socketpair(self):
        s_client, s_server = socket.socketpair()
        try:
            mcping.send_packet(s_client, 0x00, mcping.pack_string("hello"))
            raw = mcping.read_packet(s_server)
            pkt_id, off = mcping.unpack_varint(raw, 0)
            str_len, off = mcping.unpack_varint(raw, off)
            self.assertEqual(pkt_id, 0x00)
            self.assertEqual(raw[off : off + str_len], b"hello")
        finally:
            s_client.close()
            s_server.close()

    def test_parse_host_port(self):
        self.assertEqual(mcping.parse_host_port("mc.example.com"), ("mc.example.com", 25565))
        self.assertEqual(mcping.parse_host_port("mc.example.com", 25577), ("mc.example.com", 25577))
        self.assertEqual(mcping.parse_host_port("127.0.0.1:25566"), ("127.0.0.1", 25566))
        self.assertEqual(mcping.parse_host_port("[::1]:25568"), ("::1", 25568))
        self.assertEqual(mcping.parse_host_port("[::1]"), ("::1", 25565))
        with self.assertRaises(ValueError):
            mcping.parse_host_port("127.0.0.1:99999")
        with self.assertRaises(ValueError):
            mcping.parse_host_port("127.0.0.1:abc")


class TestMotdRendering(unittest.TestCase):
    def test_legacy_section_codes_color_and_strip(self):
        raw = "§a§lEmerald §r§eGold §x§9§e§c§e§6§aHex"
        colored = mcping.render_motd(raw, color=True)
        plain = mcping.render_motd(raw, color=False)

        self.assertIn("\x1b[92;1mEmerald", colored)
        self.assertIn("\x1b[0m", colored)
        self.assertIn("\x1b[93mGold", colored)
        self.assertIn("\x1b[38;2;158;206;106mHex", colored)
        self.assertEqual(plain, "Emerald Gold Hex")
        self.assertEqual(mcping.flatten_motd(raw), "Emerald Gold Hex")

    def test_legacy_color_resets_formatting(self):
        raw = "§lBold§cRed"
        colored = mcping.render_motd(raw, color=True)
        # Bold starts, then §c resets bold and applies red (91) without ;1
        self.assertIn("\x1b[1mBold", colored)
        self.assertIn("\x1b[0m\x1b[91mRed", colored)

    def test_json_chat_component_and_inheritance(self):
        comp = {
            "text": "Play ",
            "color": "green",
            "bold": True,
            "extra": [
                {"text": "SkyBlock"},
                {"text": " v2", "color": "#9ece6a", "bold": False},
                " §e!",
            ],
        }
        colored = mcping.render_motd(comp, color=True)
        plain = mcping.flatten_motd(comp)
        self.assertEqual(plain, "Play SkyBlock v2 !")
        self.assertIn("\x1b[92;1mPlay ", colored)
        self.assertIn("\x1b[92;1mSkyBlock", colored)
        self.assertIn("\x1b[38;2;158;206;106m v2", colored)
        self.assertIn("\x1b[93m!", colored)


class TestMockSLPServerIntegration(unittest.TestCase):
    def test_status_handshake_and_ping_pong(self):
        with MockSLPServer(SAMPLE_STATUS, ping_delay=0.005) as srv:
            info, latency = mcping.status(srv.host, srv.port, timeout=2.0)

        self.assertEqual(info["version"]["name"], "Paper 1.21.4")
        self.assertEqual(info["players"]["online"], 18)
        self.assertIsNotNone(latency)
        self.assertGreaterEqual(latency, 1.0)
        self.assertEqual(len(srv.received_handshakes), 1)
        hs = srv.received_handshakes[0]
        self.assertEqual(hs["packet_id"], 0x00)
        self.assertEqual(hs["protocol"], 765)
        self.assertEqual(hs["host"], "127.0.0.1")
        self.assertEqual(hs["port"], srv.port)
        self.assertEqual(hs["next_state"], 1)

    def test_mismatched_pong_returns_none_latency(self):
        with MockSLPServer(SAMPLE_STATUS, echo_ping=False) as srv:
            info, latency = mcping.status(srv.host, srv.port, timeout=2.0)

        self.assertEqual(info["version"]["name"], "Paper 1.21.4")
        self.assertIsNone(latency)

    def test_unexpected_status_packet_id_raises(self):
        bad_payload = dict(SAMPLE_STATUS)
        bad_payload["_override_packet_id"] = 0x05
        with MockSLPServer(bad_payload) as srv:
            with self.assertRaises(ValueError):
                mcping.status(srv.host, srv.port, timeout=2.0)

    def test_cli_multi_ping_stats_and_no_color(self):
        modded_payload = dict(SAMPLE_STATUS)
        modded_payload["modinfo"] = {
            "type": "FML",
            "modList": [
                {"modid": "mcp", "version": "9.42"},
                {"modid": "forge", "version": "14.23.5.2860"},
            ],
        }
        with MockSLPServer(modded_payload, ping_delay=0.003) as srv:
            buf_colored = io.StringIO()
            with contextlib.redirect_stdout(buf_colored):
                rc = mcping.main([f"{srv.host}:{srv.port}", "-c", "3", "--interval", "0"])
            self.assertEqual(rc, 0)
            out_colored = buf_colored.getvalue()
            self.assertIn("\x1b[", out_colored)
            self.assertIn("Survival Realm", out_colored)
            self.assertIn("ping #1:", out_colored)
            self.assertIn("ping #3:", out_colored)
            self.assertIn("min=", out_colored)
            self.assertIn("avg=", out_colored)
            self.assertIn("max=", out_colored)
            self.assertIn("(3/3 ok)", out_colored)
            self.assertIn("mods:", out_colored)
            self.assertIn("mcp@9.42", out_colored)

            buf_plain = io.StringIO()
            with contextlib.redirect_stdout(buf_plain):
                rc2 = mcping.main([srv.host, str(srv.port), "--no-color"])
            self.assertEqual(rc2, 0)
            out_plain = buf_plain.getvalue()
            self.assertNotIn("\x1b[", out_plain)
            self.assertIn("motd:     Survival Realm", out_plain)
            self.assertIn("sample:   Alex, Steve", out_plain)

    def test_no_color_env_var(self):
        with MockSLPServer(SAMPLE_STATUS) as srv:
            old = os.environ.get("NO_COLOR")
            os.environ["NO_COLOR"] = "1"
            try:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mcping.main([f"{srv.host}:{srv.port}"])
                self.assertEqual(rc, 0)
                self.assertNotIn("\x1b[", buf.getvalue())
            finally:
                if old is None:
                    os.environ.pop("NO_COLOR", None)
                else:
                    os.environ["NO_COLOR"] = old

    def test_forge_data_extraction(self):
        payload = {
            "version": {"name": "Forge 1.20.1", "protocol": 763},
            "players": {"max": 20, "online": 2},
            "description": {"text": "Modded SMP", "color": "aqua"},
            "forgeData": {
                "fmlNetworkVersion": 3,
                "mods": [
                    {"modId": "minecraft", "modmarker": "1.20.1"},
                    {"modId": "create", "modmarker": "0.5.1.f"},
                ],
            },
        }
        with MockSLPServer(payload) as srv:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = mcping.main([f"{srv.host}:{srv.port}", "--no-color"])
            self.assertEqual(rc, 0)
            self.assertIn("FML3 (2): minecraft@1.20.1, create@0.5.1.f", buf.getvalue())

    def test_partial_ping_failure_reports_counts(self):
        with MockSLPServer(SAMPLE_STATUS, ping_delay=0.002, fail_on_calls={2}) as srv:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = mcping.main([f"{srv.host}:{srv.port}", "-c", "3", "--interval", "0", "--no-color"])
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("ping #2:  error", out)
            self.assertIn("(2/3 ok)", out)

    def test_json_output_single_and_multi(self):
        with MockSLPServer(SAMPLE_STATUS, ping_delay=0.002) as srv:
            buf1 = io.StringIO()
            with contextlib.redirect_stdout(buf1):
                rc1 = mcping.main([f"{srv.host}:{srv.port}", "--json"])
            self.assertEqual(rc1, 0)
            data1 = json.loads(buf1.getvalue())
            self.assertEqual(data1["version"]["protocol"], 769)
            self.assertIsInstance(data1["_latency_ms"], float)
            self.assertNotIn("_pings_ms", data1)

            buf3 = io.StringIO()
            with contextlib.redirect_stdout(buf3):
                rc3 = mcping.main([f"{srv.host}:{srv.port}", "-c", "3", "--interval", "0", "--json"])
            self.assertEqual(rc3, 0)
            data3 = json.loads(buf3.getvalue())
            self.assertEqual(len(data3["_pings_ms"]), 3)
            stats = data3["_latency_stats"]
            self.assertEqual(stats["count"], 3)
            self.assertEqual(stats["ok"], 3)
            self.assertEqual(stats["failed"], 0)
            self.assertLessEqual(stats["min_ms"], stats["avg_ms"])
            self.assertLessEqual(stats["avg_ms"], stats["max_ms"])

    def test_cli_script_execution_and_flags(self):
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcping.py")
        ver = subprocess.run([sys.executable, script, "--version"], capture_output=True, text=True)
        self.assertEqual(ver.returncode, 0)
        self.assertIn(mcping.__version__, ver.stdout)

        hlp = subprocess.run([sys.executable, script, "--help"], capture_output=True, text=True)
        self.assertEqual(hlp.returncode, 0)
        self.assertIn("--no-color", hlp.stdout)

        with MockSLPServer(SAMPLE_STATUS, ping_delay=0.002) as srv:
            res = subprocess.run(
                [sys.executable, script, f"{srv.host}:{srv.port}", "-c", "2", "--interval", "0"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0)
            self.assertIn("Paper 1.21.4", res.stdout)
            self.assertIn("(2/2 ok)", res.stdout)

    def test_timeout_and_invalid_args(self):
        with MockSLPServer(SAMPLE_STATUS, ping_delay=0.25) as srv:
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc = mcping.main([f"{srv.host}:{srv.port}", "--timeout", "0.05"])
            self.assertEqual(rc, 1)
            self.assertIn("error:", err_buf.getvalue())

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc_bad_timeout = mcping.main(["127.0.0.1", "--timeout", "0"])
        self.assertEqual(rc_bad_timeout, 2)
        self.assertIn("--timeout", err_buf.getvalue())

        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc_bad_count = mcping.main(["127.0.0.1", "-c", "0"])
        self.assertEqual(rc_bad_count, 2)
        self.assertIn("--count", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
