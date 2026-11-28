#!/usr/bin/env python3
"""Minecraft Server List Ping (modern protocol, 1.7+), pure stdlib.

Speaks the same handshake -> status request -> status response -> ping/pong
exchange the vanilla client uses to populate the multiplayer server list,
without needing a Minecraft client or any third-party library.
"""

import argparse
import json
import os
import re
import socket
import struct
import sys
import time

__version__ = "0.2.0"

_HEX_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{6})$")

# Map legacy Minecraft section-sign color codes to standard ANSI SGR codes.
_LEGACY_COLOR_MAP = {
    "0": "30",  # black
    "1": "34",  # dark_blue
    "2": "32",  # dark_green
    "3": "36",  # dark_aqua
    "4": "31",  # dark_red
    "5": "35",  # dark_purple
    "6": "33",  # gold
    "7": "37",  # gray
    "8": "90",  # dark_gray
    "9": "94",  # blue
    "a": "92",  # green
    "b": "96",  # aqua
    "c": "91",  # red
    "d": "95",  # light_purple
    "e": "93",  # yellow
    "f": "97",  # white
}

_NAMED_COLOR_MAP = {
    "black": "30",
    "dark_blue": "34",
    "dark_green": "32",
    "dark_aqua": "36",
    "dark_red": "31",
    "dark_purple": "35",
    "gold": "33",
    "gray": "37",
    "grey": "37",
    "dark_gray": "90",
    "dark_grey": "90",
    "blue": "94",
    "green": "92",
    "aqua": "96",
    "red": "91",
    "light_purple": "95",
    "yellow": "93",
    "white": "97",
}

_LEGACY_FORMAT_CODES = {"k", "l", "m", "n", "o", "r"}


def pack_varint(value):
    """Encode an integer using Minecraft's 7-bit VarInt framing."""
    value &= 0xFFFFFFFF
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def unpack_varint(data, offset):
    """Decode a VarInt from *data* starting at *offset*, returning (value, next_offset)."""
    value = 0
    position = 0
    while True:
        if offset >= len(data):
            raise ValueError("unexpected end of data while reading varint")
        b = data[offset]
        offset += 1
        value |= (b & 0x7F) << position
        if not (b & 0x80):
            return value, offset
        position += 7
        if position >= 32:
            raise ValueError("varint too long")


def recv_varint(sock):
    """Read a VarInt directly from a connected TCP socket."""
    value = 0
    position = 0
    while True:
        b = sock.recv(1)
        if not b:
            raise ConnectionError("connection closed while reading varint")
        byte = b[0]
        value |= (byte & 0x7F) << position
        if not (byte & 0x80):
            return value
        position += 7
        if position >= 32:
            raise ValueError("varint too long")


def recv_exact(sock, n):
    """Read exactly *n* bytes from *sock* or raise ConnectionError on EOF."""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("connection closed before expected data arrived")
        buf.extend(chunk)
    return bytes(buf)


def pack_string(s):
    """Encode a UTF-8 string prefixed by its VarInt byte length."""
    data = s.encode("utf-8")
    return pack_varint(len(data)) + data


def send_packet(sock, packet_id, body=b""):
    """Frame and send a single SLP packet over *sock*."""
    payload = pack_varint(packet_id) + body
    sock.sendall(pack_varint(len(payload)) + payload)


def read_packet(sock):
    """Read a single length-prefixed SLP packet from *sock*."""
    length = recv_varint(sock)
    if length < 0:
        raise ValueError(f"invalid packet length: {length}")
    return recv_exact(sock, length)


def _color_spec_to_sgr(color_name):
    """Convert a JSON chat color name or #RRGGBB hex string into an SGR fragment."""
    if not color_name:
        return None
    lowered = str(color_name).lower()
    if lowered in _NAMED_COLOR_MAP:
        return _NAMED_COLOR_MAP[lowered]
    match = _HEX_COLOR_RE.match(lowered)
    if match:
        hx = match.group(1)
        r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        return f"38;2;{r};{g};{b}"
    return None


def _style_to_ansi(style):
    """Build an ANSI SGR sequence for the given style state dict."""
    codes = []
    if style.get("fg"):
        codes.append(style["fg"])
    if style.get("bold"):
        codes.append("1")
    if style.get("italic"):
        codes.append("3")
    if style.get("underlined"):
        codes.append("4")
    if style.get("strikethrough"):
        codes.append("9")
    if not codes:
        return ""
    return f"\x1b[{';'.join(codes)}m"


def _apply_legacy_text(text, color=True, base_style=None):
    """Render Minecraft § formatting codes inside *text* to ANSI or strip them."""
    style = dict(base_style or {})
    out = []
    used_ansi = False
    dirty = bool(
        style.get("fg")
        or style.get("bold")
        or style.get("italic")
        or style.get("underlined")
        or style.get("strikethrough")
    )

    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\u00a7" and i + 1 < n:
            code = text[i + 1].lower()
            # Support BungeeCord/Spigot RGB sequence: §x§R§R§G§G§B§B
            if code == "x" and i + 13 < n and all(
                text[i + 2 + j * 2] == "\u00a7" and text[i + 3 + j * 2] in "0123456789abcdefABCDEF"
                for j in range(6)
            ):
                hex_digits = "".join(text[i + 3 + j * 2] for j in range(6))
                if color:
                    r, g, b = int(hex_digits[0:2], 16), int(hex_digits[2:4], 16), int(hex_digits[4:6], 16)
                    style = {"fg": f"38;2;{r};{g};{b}"}
                    dirty = True
                i += 14
                continue

            if code in _LEGACY_COLOR_MAP:
                if color:
                    # Color codes reset active formatting in Minecraft.
                    style = {"fg": _LEGACY_COLOR_MAP[code]}
                    dirty = True
                i += 2
                continue

            if code in _LEGACY_FORMAT_CODES:
                if color:
                    if code == "l":
                        style["bold"] = True
                    elif code == "o":
                        style["italic"] = True
                    elif code == "n":
                        style["underlined"] = True
                    elif code == "m":
                        style["strikethrough"] = True
                    elif code == "r":
                        style = {}
                        out.append("\x1b[0m")
                        used_ansi = True
                        dirty = False
                        i += 2
                        continue
                    dirty = True
                i += 2
                continue

        if color and dirty:
            seq = _style_to_ansi(style)
            out.append("\x1b[0m" + seq if used_ansi else seq)
            used_ansi = True
            dirty = False
        out.append(ch)
        i += 1

    return "".join(out), used_ansi


def _render_component(desc, color=True, parent_style=None):
    """Recursively render a Minecraft chat component or legacy string."""
    base = dict(parent_style or {})
    if isinstance(desc, str):
        return _apply_legacy_text(desc, color=color, base_style=base)

    if isinstance(desc, list):
        chunks = []
        used = False
        for item in desc:
            rendered, item_used = _render_component(item, color=color, parent_style=base)
            chunks.append(rendered)
            used = used or item_used
        return "".join(chunks), used

    if isinstance(desc, dict):
        style = dict(base)
        if "color" in desc:
            sgr = _color_spec_to_sgr(desc.get("color"))
            if sgr is not None:
                style["fg"] = sgr
            elif desc.get("color") == "reset":
                style.pop("fg", None)
        for key in ("bold", "italic", "underlined", "strikethrough"):
            if key in desc:
                style[key] = bool(desc[key])

        raw_text = desc.get("text")
        if raw_text is None:
            raw_text = desc.get("translate", "")
        chunks = []
        used = False
        if raw_text:
            rendered, part_used = _apply_legacy_text(str(raw_text), color=color, base_style=style)
            chunks.append(rendered)
            used = used or part_used

        for part in desc.get("extra", []):
            rendered, part_used = _render_component(part, color=color, parent_style=style)
            if used and color and not rendered.startswith("\x1b[0m"):
                chunks.append("\x1b[0m")
            chunks.append(rendered)
            used = used or part_used
        return "".join(chunks), used

    return str(desc), False


def render_motd(desc, color=True):
    """Render an SLP description (plain string, § codes, or JSON chat component)."""
    rendered, used_ansi = _render_component(desc, color=color)
    if color and used_ansi and not rendered.endswith("\x1b[0m"):
        rendered += "\x1b[0m"
    return rendered


def flatten_motd(desc):
    """MOTD is either a plain string or a Minecraft chat component object."""
    return render_motd(desc, color=False)


def parse_host_port(host_arg, port_arg=None):
    """Parse ``host``, ``host:port``, or ``[ipv6]:port`` plus optional explicit port."""
    host = host_arg.strip()
    parsed_port = None

    if host.startswith("["):
        end_idx = host.find("]")
        if end_idx == -1:
            raise ValueError(f"invalid IPv6 host specification: {host_arg!r}")
        inner = host[1:end_idx]
        rest = host[end_idx + 1 :]
        if rest:
            if not rest.startswith(":"):
                raise ValueError(f"invalid host specification: {host_arg!r}")
            try:
                parsed_port = int(rest[1:])
            except ValueError as exc:
                raise ValueError(f"invalid port in {host_arg!r}") from exc
        host = inner
    elif host.count(":") == 1:
        h_part, p_part = host.split(":", 1)
        if not h_part:
            raise ValueError(f"missing host in {host_arg!r}")
        try:
            parsed_port = int(p_part)
        except ValueError as exc:
            raise ValueError(f"invalid port in {host_arg!r}") from exc
        host = h_part

    if not host:
        raise ValueError("host must not be empty")

    port = port_arg if port_arg is not None else (parsed_port if parsed_port is not None else 25565)
    if not (1 <= port <= 65535):
        raise ValueError(f"port out of range (1-65535): {port}")
    return host, port


def extract_mods(info):
    """Extract Forge/FML mod list metadata if present in an SLP status payload."""
    modinfo = info.get("modinfo")
    if isinstance(modinfo, dict):
        mod_list = modinfo.get("modList") or []
        mod_type = modinfo.get("type") or "FML"
        mods = [
            (str(m.get("modid", "?")), str(m.get("version", "")))
            for m in mod_list
            if isinstance(m, dict)
        ]
        if mods or modinfo.get("type"):
            return mod_type, mods

    forge_data = info.get("forgeData")
    if isinstance(forge_data, dict):
        mod_list = forge_data.get("mods") or []
        fml_ver = forge_data.get("fmlNetworkVersion")
        mod_type = f"FML{fml_ver}" if fml_ver is not None else "Forge"
        mods = [
            (
                str(m.get("modId") or m.get("modid") or "?"),
                str(m.get("modmarker") or m.get("version") or ""),
            )
            for m in mod_list
            if isinstance(m, dict)
        ]
        if mods or fml_ver is not None:
            return mod_type, mods

    return None


def compute_latency_stats(latencies):
    """Compute min/avg/max latency in milliseconds over valid measurements."""
    valid = [ms for ms in latencies if ms is not None]
    if not valid:
        return None
    return {
        "min_ms": min(valid),
        "avg_ms": sum(valid) / len(valid),
        "max_ms": max(valid),
    }


def should_use_color(no_color_flag=False, env=None):
    """Determine whether ANSI color sequences should be emitted."""
    if no_color_flag:
        return False
    environ = os.environ if env is None else env
    if environ.get("NO_COLOR", "") != "":
        return False
    return True


def status(host, port=25565, timeout=5.0):
    """Perform a modern SLP status + ping/pong exchange and return (info, latency_ms)."""
    with socket.create_connection((host, port), timeout=timeout) as sock:
        handshake = (
            pack_varint(765)  # protocol version; servers ignore this for status
            + pack_string(host)
            + struct.pack(">H", port)
            + pack_varint(1)  # next state: 1 = status
        )
        send_packet(sock, 0x00, handshake)
        send_packet(sock, 0x00)  # status request, empty body

        response = read_packet(sock)
        packet_id, offset = unpack_varint(response, 0)
        if packet_id != 0x00:
            raise ValueError(f"unexpected status packet id: 0x{packet_id:02x}")
        json_len, offset = unpack_varint(response, offset)
        if offset + json_len > len(response):
            raise ValueError("truncated status JSON payload")
        info = json.loads(response[offset : offset + json_len].decode("utf-8"))

        payload = int(time.time() * 1000)
        send_packet(sock, 0x01, struct.pack(">q", payload))
        start = time.monotonic()
        pong = read_packet(sock)
        latency_ms = (time.monotonic() - start) * 1000
        pong_id, poffset = unpack_varint(pong, 0)
        if pong_id != 0x01 or poffset + 8 > len(pong):
            latency_ms = None
        else:
            echoed = struct.unpack(">q", pong[poffset : poffset + 8])[0]
            if echoed != payload:
                latency_ms = None  # server didn't echo our payload, don't report a bogus number

        return info, latency_ms


def _format_mod_summary(mod_type, mods, limit=10):
    if not mods:
        return mod_type
    shown = []
    for name, ver in mods[:limit]:
        shown.append(f"{name}@{ver}" if ver else name)
    suffix = f", (+{len(mods) - limit} more)" if len(mods) > limit else ""
    return f"{mod_type} ({len(mods)}): {', '.join(shown)}{suffix}"


def _format_sample_summary(sample, color=True, limit=15):
    names = [render_motd(p.get("name", "?"), color=color) for p in sample[:limit]]
    suffix = f" (+{len(sample) - limit} more)" if len(sample) > limit else ""
    return ", ".join(names) + suffix


def _paint(text, sgr, color=True):
    if not color:
        return text
    return f"\x1b[{sgr}m{text}\x1b[0m"


def print_human(info, latency_ms, color=True, ping_results=None):
    """Print human-readable status output with optional ANSI colors and multi-ping stats."""
    version = info.get("version", {})
    players = info.get("players", {})

    ver_line = f"{version.get('name', '?')} (protocol {version.get('protocol', '?')})"
    print(f"{_paint('version:', '32;1', color)}  {ver_line}")

    motd_text = render_motd(info.get("description", ""), color=color)
    motd_lines = motd_text.splitlines() or [""]
    print(f"{_paint('motd:', '32;1', color)}     {motd_lines[0]}")
    for extra_line in motd_lines[1:]:
        print(f"          {extra_line}")

    online = players.get("online", "?")
    max_players = players.get("max", "?")
    print(f"{_paint('players:', '32;1', color)}  {online}/{max_players}")

    sample = players.get("sample") or []
    if sample:
        print(f"{_paint('sample:', '32;1', color)}   {_format_sample_summary(sample, color=color)}")

    mod_info = extract_mods(info)
    if mod_info is not None:
        mod_type, mods = mod_info
        print(f"{_paint('mods:', '32;1', color)}     {_format_mod_summary(mod_type, mods)}")

    if ping_results is not None and len(ping_results) > 1:
        for idx, (ms, err) in enumerate(ping_results, start=1):
            if err is not None:
                print(f"{_paint(f'ping #{idx}:', '90', color)}  {_paint(f'error ({err})', '31', color)}")
            elif ms is None:
                print(f"{_paint(f'ping #{idx}:', '90', color)}  n/a")
            else:
                print(f"{_paint(f'ping #{idx}:', '90', color)}  {ms:.1f}ms")
        stats = compute_latency_stats([ms for ms, _ in ping_results])
        ok_count = sum(1 for _, err in ping_results if err is None)
        if stats is not None:
            summary = (
                f"min={stats['min_ms']:.1f}ms  "
                f"avg={stats['avg_ms']:.1f}ms  "
                f"max={stats['max_ms']:.1f}ms  "
                f"({ok_count}/{len(ping_results)} ok)"
            )
            print(f"{_paint('latency:', '32;1', color)}  {summary}")
    elif latency_ms is not None:
        print(f"{_paint('latency:', '32;1', color)}  {latency_ms:.1f}ms")

    if info.get("favicon"):
        print(f"{_paint('favicon:', '32;1', color)}  present (base64 PNG, use --json to extract)")


def build_parser():
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="mcping",
        description="Ping a Minecraft Java server (1.7+) via Server List Ping.",
        epilog=(
            "examples:\n"
            "  mcping mc.hypixel.net\n"
            "  mcping 127.0.0.1:25565 -c 3\n"
            "  mcping play.example.net 25566 --json"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("host", help="server hostname or IP (supports host:port)")
    parser.add_argument("port", nargs="?", type=int, default=None, help="TCP port (default: 25565)")
    parser.add_argument(
        "-c",
        "--count",
        type=int,
        default=1,
        help="number of SLP ping round-trips to run (default: 1)",
    )
    parser.add_argument(
        "-i",
        "--interval",
        type=float,
        default=0.2,
        help="seconds to wait between pings when -c > 1 (default: 0.2)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="TCP socket timeout in seconds (default: 5.0)",
    )
    parser.add_argument("--json", action="store_true", help="print raw status JSON")
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable ANSI colors (also honors NO_COLOR env var)",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main(argv=None):
    """CLI entrypoint for mcping."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.count < 1:
        print("error: --count must be >= 1", file=sys.stderr)
        return 2
    if args.timeout <= 0:
        print("error: --timeout must be > 0", file=sys.stderr)
        return 2
    if args.interval < 0:
        print("error: --interval must be >= 0", file=sys.stderr)
        return 2

    try:
        host, port = parse_host_port(args.host, args.port)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    color = should_use_color(args.no_color)
    latest_info = None
    ping_results = []
    last_error = None

    for idx in range(args.count):
        if idx > 0 and args.interval > 0:
            time.sleep(args.interval)
        try:
            info, latency_ms = status(host, port, args.timeout)
            latest_info = info
            ping_results.append((latency_ms, None))
        except (OSError, ConnectionError, ValueError, json.JSONDecodeError) as exc:
            last_error = exc
            ping_results.append((None, str(exc)))

    if latest_info is None:
        print(f"error: {last_error}", file=sys.stderr)
        return 1

    valid_latencies = [ms for ms, err in ping_results if err is None]
    stats = compute_latency_stats(valid_latencies)
    single_latency = valid_latencies[-1] if valid_latencies else None

    if args.json:
        payload = dict(latest_info)
        if args.count == 1:
            payload["_latency_ms"] = single_latency
        else:
            payload["_latency_ms"] = stats["avg_ms"] if stats else None
            payload["_pings_ms"] = [ms for ms, _ in ping_results]
            payload["_latency_stats"] = {
                "count": args.count,
                "ok": sum(1 for _, err in ping_results if err is None),
                "failed": sum(1 for _, err in ping_results if err is not None),
                "min_ms": stats["min_ms"] if stats else None,
                "avg_ms": stats["avg_ms"] if stats else None,
                "max_ms": stats["max_ms"] if stats else None,
            }
        print(json.dumps(payload, indent=2))
    else:
        print_human(
            latest_info,
            single_latency,
            color=color,
            ping_results=ping_results if args.count > 1 else None,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
