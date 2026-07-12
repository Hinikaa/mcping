#!/usr/bin/env python3
"""Minecraft Server List Ping (modern protocol, 1.7+), pure stdlib.

Speaks the same handshake -> status request -> status response -> ping/pong
exchange the vanilla client uses to populate the multiplayer server list,
without needing a Minecraft client or any third-party library.
"""

import argparse
import json
import socket
import struct
import sys
import time


def pack_varint(value):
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
    value = 0
    position = 0
    while True:
        b = data[offset]
        offset += 1
        value |= (b & 0x7F) << position
        if not (b & 0x80):
            return value, offset
        position += 7
        if position >= 32:
            raise ValueError("varint too long")


def recv_varint(sock):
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
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("connection closed before expected data arrived")
        buf.extend(chunk)
    return bytes(buf)


def pack_string(s):
    data = s.encode("utf-8")
    return pack_varint(len(data)) + data


def send_packet(sock, packet_id, body=b""):
    payload = pack_varint(packet_id) + body
    sock.sendall(pack_varint(len(payload)) + payload)


def read_packet(sock):
    length = recv_varint(sock)
    return recv_exact(sock, length)


def flatten_motd(desc):
    """MOTD is either a plain string or a Minecraft chat component object."""
    if isinstance(desc, str):
        return desc
    if isinstance(desc, dict):
        text = desc.get("text", "")
        for part in desc.get("extra", []):
            text += flatten_motd(part)
        return text
    return str(desc)


def status(host, port=25565, timeout=5.0):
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
        _packet_id, offset = unpack_varint(response, 0)
        json_len, offset = unpack_varint(response, offset)
        info = json.loads(response[offset:offset + json_len].decode("utf-8"))

        payload = int(time.time() * 1000)
        send_packet(sock, 0x01, struct.pack(">q", payload))
        start = time.monotonic()
        pong = read_packet(sock)
        latency_ms = (time.monotonic() - start) * 1000
        _pong_id, poffset = unpack_varint(pong, 0)
        echoed = struct.unpack(">q", pong[poffset:poffset + 8])[0]
        if echoed != payload:
            latency_ms = None  # server didn't echo our payload, don't report a bogus number

        return info, latency_ms


def print_human(info, latency_ms):
    version = info.get("version", {})
    players = info.get("players", {})
    print(f"version:  {version.get('name', '?')} (protocol {version.get('protocol', '?')})")
    print(f"motd:     {flatten_motd(info.get('description', ''))}")
    print(f"players:  {players.get('online', '?')}/{players.get('max', '?')}")
    sample = players.get("sample") or []
    if sample:
        names = ", ".join(p.get("name", "?") for p in sample)
        print(f"sample:   {names}")
    if latency_ms is not None:
        print(f"latency:  {latency_ms:.0f}ms")
    if info.get("favicon"):
        print("favicon:  present (base64 PNG, use --json to extract)")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Ping a Minecraft Java server for status.")
    parser.add_argument("host")
    parser.add_argument("port", nargs="?", type=int, default=25565)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--json", action="store_true", help="print raw status JSON")
    args = parser.parse_args(argv)

    try:
        info, latency_ms = status(args.host, args.port, args.timeout)
    except (OSError, ConnectionError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    if args.json:
        info["_latency_ms"] = latency_ms
        print(json.dumps(info, indent=2))
    else:
        print_human(info, latency_ms)
    return 0


if __name__ == "__main__":
    sys.exit(main())
