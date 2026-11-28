<div align="center">
  <img src="logo.png" alt="mcping logo" width="110" />
  <h1>mcping</h1>
  <p>A zero-dependency Minecraft Java Server List Ping CLI with ANSI MOTD rendering, multi-ping latency stats, and JSON output.</p>

  <p>
    <a href="https://github.com/Hinikaa/mcping/actions/workflows/ci.yml">
      <img src="https://github.com/Hinikaa/mcping/actions/workflows/ci.yml/badge.svg" alt="CI" />
    </a>
    <a href="LICENSE">
      <img src="https://img.shields.io/github/license/Hinikaa/mcping" alt="License" />
    </a>
    <img src="https://img.shields.io/badge/Python-3.10%2B-9ece6a" alt="Python 3.10+" />
    <img src="https://img.shields.io/badge/platform-Linux%20%7C%20macOS-lightgrey" alt="Linux and macOS" />
  </p>
</div>

![mcping demo](demo.gif)

## What is mcping?

`mcping` pings Minecraft Java Edition servers (1.7+) over a raw TCP socket using the same Server List Ping (SLP) handshake, status request, and ping/pong round-trip the vanilla client uses — with no Minecraft client and no third-party Python packages.

It translates both legacy `§` formatting codes (including 24-bit `§x§R§R§G§G§B§B` hex sequences) and nested JSON chat components into ANSI terminal colors, surfaces player samples and Forge/FML mod lists when present, measures real application-level latency across multiple probes with `-c`, and outputs clean `--json` for scripts and monitoring checks.

## Install

### Run directly (no install required)

`mcping.py` is a single self-contained file using only the Python 3.10+ standard library:

```sh
git clone https://github.com/Hinikaa/mcping.git
cd mcping
python3 mcping.py --help
```

### Install as a CLI command (`mcping`)

Install locally with `pip` or `pipx` via `pyproject.toml`:

```sh
pip install .
# or in an isolated environment:
pipx install .
```

Run the test suite:

```sh
python3 -m unittest discover -v
```

## Quick tour

### Single status check

Point `mcping` at a hostname, `host:port`, `[ipv6]:port`, or `host port`:

```text
$ python3 mcping.py 127.0.0.1:25565 --no-color
version:  Paper 1.21.4 (protocol 769)
motd:     Emerald Grove SMP • 1.21.4
          Season 4 Now Live! play.emeraldgrove.net
players:  42/100
sample:   Alex, Steve, Notch
mods:     FML (3): mcp@9.42, forge@14.23.5.2860, create@0.5.1.f
latency:  8.1ms
favicon:  present (base64 PNG, use --json to extract)
```

In a terminal without `--no-color` (and without `NO_COLOR` set), MOTD colors, player sample colors, and field labels render with ANSI 16-color and 24-bit RGB escape sequences.

### Multi-ping latency stats (`-c`)

Pass `-c COUNT` to run multiple independent SLP probes and compute `min`/`avg`/`max` latency and success counts:

```text
$ python3 mcping.py 127.0.0.1:25565 -c 3 --no-color
version:  Paper 1.21.4 (protocol 769)
motd:     Emerald Grove SMP • 1.21.4
          Season 4 Now Live! play.emeraldgrove.net
players:  42/100
sample:   Alex, Steve, Notch
mods:     FML (3): mcp@9.42, forge@14.23.5.2860, create@0.5.1.f
ping #1:  8.1ms
ping #2:  8.1ms
ping #3:  8.3ms
latency:  min=8.1ms  avg=8.2ms  max=8.3ms  (3/3 ok)
favicon:  present (base64 PNG, use --json to extract)
```

If some probes fail mid-run while at least one succeeds, failed probes print inline (`ping #2:  error (...)`) and `mcping` exits `0` with the surviving count in `(ok/total ok)`.

### JSON output (`--json`)

Use `--json` to emit the server's raw SLP JSON payload augmented with `_latency_ms` (and `_pings_ms` + `_latency_stats` when `-c > 1`):

```json
$ python3 mcping.py 127.0.0.1:25565 -c 3 --json
{
  "version": {
    "name": "Paper 1.21.4",
    "protocol": 769
  },
  "players": {
    "max": 100,
    "online": 42,
    "sample": [
      {
        "name": "\u00a7aAlex",
        "id": "00000000-0000-0000-0000-000000000001"
      },
      {
        "name": "\u00a7bSteve",
        "id": "00000000-0000-0000-0000-000000000002"
      },
      {
        "name": "\u00a7eNotch",
        "id": "00000000-0000-0000-0000-000000000003"
      }
    ]
  },
  "description": "\u00a7a\u00a7lEmerald Grove SMP \u00a78\u2022 \u00a771.21.4\n\u00a76Season 4 \u00a7fNow Live! \u00a77play.emeraldgrove.net",
  "modinfo": {
    "type": "FML",
    "modList": [
      {
        "modid": "mcp",
        "version": "9.42"
      },
      {
        "modid": "forge",
        "version": "14.23.5.2860"
      },
      {
        "modid": "create",
        "version": "0.5.1.f"
      }
    ]
  },
  "favicon": "data:image/png;base64,iVBORw0KGgo=",
  "_latency_ms": 8.125355000326332,
  "_pings_ms": [
    8.08672499988461,
    8.101631000499765,
    8.187709000594623
  ],
  "_latency_stats": {
    "count": 3,
    "ok": 3,
    "failed": 0,
    "min_ms": 8.08672499988461,
    "avg_ms": 8.125355000326332,
    "max_ms": 8.187709000594623
  }
}
```

## Options & reference

| Flag / Argument | Default | Description |
|---|---|---|
| `host` | *(required)* | Server hostname or IP (supports `host:port` and `[ipv6]:port`) |
| `port` | `25565` | Optional positional TCP port (overrides any port suffix on `host`) |
| `-c`, `--count COUNT` | `1` | Number of SLP ping round-trips to run |
| `-i`, `--interval INTERVAL` | `0.2` | Seconds to sleep between probes when `-c > 1` |
| `--timeout TIMEOUT` | `5.0` | TCP socket timeout in seconds |
| `--json` | `false` | Print raw status JSON with `_latency_ms` / `_latency_stats` |
| `--no-color` | `false` | Disable ANSI escape codes (also honors non-empty `NO_COLOR`) |
| `-V`, `--version` | — | Print `mcping 0.2.0` and exit |
| `-h`, `--help` | — | Show help message and exit |

**Exit codes:** `0` when at least one SLP probe succeeds, `1` when all probes fail or time out, `2` on invalid CLI arguments or host/port syntax.

## What mcping doesn't do

- **No legacy 1.6-and-earlier ping (`0xFE`).** Only modern 1.7+ JSON Server List Ping is supported.
- **No Bedrock Edition support.** Bedrock servers speak RakNet over UDP, which is a completely different protocol.
- **No DNS SRV record lookups.** `_minecraft._tcp.<host>` records are not queried; pass the target hostname and port directly.
- **No continuous watch loop or RCON/Query.** `mcping` runs a bounded count (`-c`) of SLP status + ping/pong probes and exits cleanly for shell pipelines and cron/healthchecks.

## How it compares

| Feature | `mcping` | `mcstatus` | `nmap -sV` (`minecraft-info`) | Raw `nc` / TCP check |
|---|---|---|---|---|
| Dependencies | **Python 3.10+ stdlib only** | `dnspython`, `asyncio` stack | Nmap + Lua NSE scripts | Shell tools |
| Install size | **1 file (`~21 KB`)** | PyPI package + deps | System binary + NSE | Built-in |
| True SLP ping/pong latency | **yes (`-c` min/avg/max)** | yes | no (connect only) | no |
| ANSI `§` & JSON MOTD colors | **yes (16-color + 24-bit hex)** | partial / plain | plain | no |
| Forge/FML mod list parsing | **yes (`modinfo` + `forgeData`)** | yes | basic | no |
| JSON output | **yes (`--json`)** | yes | XML / grepable | no |

## Under the hood

`mcping.py` is a single ~640-line Python module built around four small layers:

- **VarInt & packet framing:** `pack_varint`, `unpack_varint`, `recv_varint`, `send_packet`, and `read_packet` implement Minecraft's 7-bit VarInt wire format and length-prefixed TCP packets directly over `socket`.
- **Verified ping/pong timing:** After reading the `0x00` status JSON response, `status()` sends packet `0x01` with an 8-byte big-endian millisecond token, times the response with `time.monotonic()`, and validates that the echoed payload matches before reporting latency.
- **Recursive MOTD & style renderer:** `_apply_legacy_text()` and `_render_component()` handle legacy `§0`–`§f` colors, `§l`/`§m`/`§n`/`§o`/`§r` modifiers (where color codes reset prior formatting just like the vanilla client), Spigot/BungeeCord `§x§R§R§G§G§B§B` RGB sequences, and nested JSON chat component inheritance (`color`, `#RRGGBB`, `extra`, `translate`).
- **Offline TCP test suite:** `test_mcping.py` spins up an in-process localhost `MockSLPServer` over real TCP sockets plus `socket.socketpair()` framing tests, covering VarInt encoding, MOTD rendering, Forge `modinfo`/`forgeData`, `NO_COLOR`, `--timeout`, partial failures, and `--json` output without touching external servers.

## License

MIT License — see [`LICENSE`](LICENSE).
