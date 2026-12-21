# lab-device-server

Servers for laboratory instruments. Each instrument gets one process that owns the
connection (serial port, ...) and offers the same state through several interfaces:

| Interface | Purpose |
|---|---|
| **REST** (FastAPI, OpenAPI docs at `/docs`) | scripts, notebooks, `curl`, other services |
| **WebSocket** `/ws` + live page at `/` | live display of the instrument state |
| **EPICS Channel Access** (caproto) | control system, operator panels |

All interfaces call the same driver under one lock, so there is exactly one instrument state.

Currently supported:

| Command | Instrument |
|---|---|
| `33250A` | Agilent/Keysight 33250A function / arbitrary waveform generator (RS-232) |

See [tutorial.md](tutorial.md) for step-by-step usage with examples (REST and EPICS).

## Quick start

```bash
uv run 33250A                 # find the instrument on any serial port, serve on port 8000 (lab network address 192.168.10.1 on lab5, else localhost)
uv run 33250A --port /dev/ttyS0          # name the serial port explicitly
uv run 33250A --simulate                 # no hardware: built-in simulated instrument
uv run 33250A --list-ports               # show candidate serial ports and exit
uv run 33250A --help                     # all options
```

Then open `http://<host>:8000/docs` for the API documentation and `http://<host>:8000/` for the live page
(`localhost` on the machine running the server). The server is started by hand; there is no automatic start.

### Serial port discovery

Without `--port` the server probes `/dev/serial/by-id/*`, `/dev/ttyUSB*`, `/dev/ttyACM*` and
`/dev/ttyS*`. It sends `*IDN?` at 57600, 9600, 19200, 38400, 4800, 2400 and 1200 baud (8N1) and
accepts the first port that answers as a 33250A. The last working port is remembered in
`~/.cache/lab-device-server/33250A.json` and tried first next time. Probing writes `*IDN?` to every
serial device it checks, so name the port with `--port` if other equipment hangs on the same machine.

Hardware notes for RS-232: use a **null-modem** cable, set the instrument to RS-232 under
*Utility → I/O*, and the user running the server needs access to the device
(group `dialout` on Debian).

### Configuration file

Everything can also be set in a JSON file: `uv run 33250A --config myconfig.json`. Ready-made files are in `examples/config/`:

| File | Purpose |
|---|---|
| `full.json` | every key with its default and an explanation (keys starting with `_` are comments) |
| `lab5.json` | the production setup on lab5 |
| `simulate.json` | practice without hardware, everything on localhost |
| `rest-only.json`, `epics-only.json` | one interface only |
| `protected.json` | REST with token, tighter voltage limit |
| `second-instance.json` | a second server on the same machine without clashes |

Keys you leave out keep their default.

```json
{
  "instrument": { "port": "/dev/ttyS0", "poll_interval": 1.0, "voltage_limit": 5.0 },
  "rest":  { "active": true,  "host": "192.168.10.1", "port": 8000, "token": null },
  "epics": { "active": true,  "prefix": "PND:LMD:FG:", "interfaces": ["192.168.10.1"], "port": null },
  "logging": { "level": "info" }
}
```

* `rest.active` / `epics.active` switch each interface on or off (at least one must stay on).
* `epics.interfaces` restricts the Channel Access server to the given local addresses (default: all). Note: bound to a single address, the server cannot be found by broadcast; clients then need `EPICS_CA_ADDR_LIST` set to that address.
* Priority, lowest to highest: built-in defaults, config file, command line options.
* Unknown keys and invalid values are rejected with a message naming the key. Keys starting with `_` are comments.
* `uv run 33250A --config myconfig.json --print-config` shows the effective configuration and exits.

### Options (33250A)

Every option below overrides the same setting from the config file (`section.key` in brackets).


| Option | Default | Meaning |
|---|---|---|
| `--port DEVICE` | auto | serial port |
| `--baud N` | auto | baud rate |
| `--simulate` | off | use the simulated instrument |
| `--host` | `192.168.10.1` | address for REST/WebSocket: the lab network address of lab5, `127.0.0.1` if this machine does not have it, `0.0.0.0` for all networks. Does not affect EPICS |
| `--http-port` | `8000` | HTTP port |
| `--token T` / `LAB_DEVICE_TOKEN` | none | bearer token required for changing requests; without it anyone in the lab network can change settings |
| `--voltage-limit V` | `5.0` | refuse levels above this magnitude |
| `--profiles-dir DIR` | `~/.local/share/lab-device-server/33250A/profiles` | where saved profiles live |
| `--prefix P` | `PND:LMD:FG:` | EPICS PV prefix |
| `--no-epics` / `--no-rest` | off | switch an interface off (`epics.active` / `rest.active`) |
| `--epics-interface ADDR` | all | bind Channel Access to this local address, repeatable (`epics.interfaces`) |
| `--epics-port N` | 5064 | Channel Access port (`epics.port`) |
| `--config FILE` | none | JSON configuration file |
| `--poll-interval S` | `1.0` | how often the instrument is re-read |
| `--keep-remote` | off | leave the front panel locked on exit |

## Profiles

A profile describes the instrument state in YAML or JSON. **Every field is optional and missing
fields stay unchanged**, so a profile can be a full configuration or a single change.

```yaml
func: RAMP            # SIN, SQU, RAMP, PULS, NOIS, DC, USER
ramp_symmetry: 0      # 0 = falling sawtooth, 50 = triangle, 100 = rising sawtooth
frequency: 1 Hz
high: 0 V
low: -500 mV
load: 50              # ohm, or "inf" for high impedance
# output: true        # only switched if given
```

```bash
curl -X POST 'localhost:8000/apply?dry_run=true' -H 'Content-Type: application/x-yaml' \
     --data-binary @src/lab_device_server/devices/agilent33250a/profiles/ramp_down_500mV.yaml
curl -X POST localhost:8000/profiles/ramp_down_500mV/apply
curl localhost:8000/state
```

Example profiles ship with the server (`src/lab_device_server/devices/agilent33250a/profiles/`) and
appear as selectable examples in the API docs. The full reference of fields, units, ordering rules
and safety behaviour is in the OpenAPI documentation at `/docs`; the JSON schema for editor
completion is at `/schema/profile`.

Safety behaviour in short: the output is only switched when a profile says so; invalid profiles
are rejected as a whole; levels above `--voltage-limit` are refused; changing the load while the
output is on switches the output off during the changeover.

## EPICS

With the default prefix, e.g. `caget PND:LMD:FG:FREQ_RBV`, `caput PND:LMD:FG:FREQ 1000`.
Every setting has a setpoint PV and a `_RBV` read-back PV. `PROFILE` + `APPLY` apply a stored
profile, `STATUS` shows the result. See the docstring of
`src/lab_device_server/devices/agilent33250a/ioc.py` for the complete PV list.
If the server runs on a different machine than the client, set `EPICS_CA_ADDR_LIST`.

## Adding another instrument

1. Create `src/lab_device_server/devices/<name>/` with a driver (use `core.scpi.ScpiLink`), a profile model,
   an API module (`create_app`) and an optional `ioc.py`.
2. Add a `cli.py` with `main()` (see `agilent33250a/cli.py`) and register it in `pyproject.toml` under
   `[project.scripts]`, e.g. `"<name>" = "lab_device_server.devices.<name>.cli:main"`.
3. Provide a simulator transport so the tests run without hardware.

`core/` contains what is shared: SCPI link with serial transport and port discovery, unit parsing,
the event hub for WebSocket/EPICS and the runner that serves HTTP and EPICS in one event loop.

## Development

```bash
uv run pytest           # tests use the simulated instrument
```
