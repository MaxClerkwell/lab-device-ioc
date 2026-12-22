# Tutorial: operating the 33250A function generator

This tutorial shows how to run the 33250A server and how to control the generator through
**REST** and through **EPICS**. Both interfaces talk to the same instrument state, so you can mix
them: change something with `curl`, see it in EPICS, and the other way round.

> **Golden rule: watch the generator's display.**
> The server shows what it *programmed*, not what actually comes out of the connector. After every
> change in this tutorial, look at the front panel of the 33250A and check that it shows what you
> asked for: waveform, frequency, levels (and the *High Z* / *50 Ω* load symbol), and whether
> the **Output** key is lit. If display and expectation differ, stop and find out why before
> connecting anything to the setup. When the display disagrees with the server, trust the display.
>
> Also keep in mind that the generator is usually wired to a real circuit. **Switch the output off
> before changing cables, loads or waveforms, and only switch it on when you are sure of the settings.**

Contents: [1. Start the server](#1-start-the-server) ·
[2. REST](#2-rest) · [3. EPICS](#3-epics) · [4. Troubleshooting](#4-troubleshooting)

---

## 1. Start the server

### On lab5

The server is **not** started automatically. Start it by hand when you need it and stop it with Ctrl-C:

```bash
ssh lab5
cd ~/lab-device-ioc
uv run 33250A --config ~/33250a-config.json    # leave this terminal open; Ctrl-C stops the server
```

The settings for lab5 are in `~/33250a-config.json` (a copy of `examples/config/lab5.json`: generator on
`/dev/ttyS0`, REST in the lab network, EPICS prefix `PND:LMD:FG:`, no token). Edit that file to change them.

By default REST and the live page listen on port 8000 of the **lab network address (192.168.10.1)** only, so
from any computer in the lab network:

```
http://192.168.10.1:8000/        live page
http://192.168.10.1:8000/docs    interactive API documentation
```

They are not served on lab5's second network (the institute network), even though its firewall has port 8000 open.
Use `--host 0.0.0.0` to serve all networks, or `--host 127.0.0.1` for lab5 only (then reach it with
`ssh -L 8000:localhost:8000 lab5`). By default **no token** is required: anyone in the lab network can change the
generator. See [2.11](#211-if-the-server-uses-a-token) to require one. To keep the server running after you log out,
start it inside `tmux` or `screen`. On a machine without the address 192.168.10.1 (for example your own computer)
the server listens on `127.0.0.1` and says so in the log.

When the server stops it releases the front panel, so the keys on the generator work again.

### With a config file

Instead of many options you can keep the settings in a JSON file (ready-made files in `examples/config/`, start from `lab5.json` or the commented `full.json`):

```bash
uv run 33250A --config ~/33250a-config.json              # settings from the file
uv run 33250A --config ~/33250a-config.json --http-port 9000   # command line options win over the file
uv run 33250A --config ~/33250a-config.json --print-config      # show the effective settings, start nothing
```

```json
{
  "instrument": { "port": "/dev/ttyS0" },
  "rest":  { "active": true, "port": 8000, "token": null },
  "epics": { "active": true, "prefix": "PND:LMD:FG:" }
}
```

`"active": false` in `rest` or `epics` switches that interface off. Keys that are left out keep their default.
A typo in a key name is an error, not silently ignored.

### By hand (any machine, or for trying things out)

```bash
cd lab-device-ioc
uv run 33250A --simulate           # no hardware, a simulated generator (safe for practice)
uv run 33250A --port /dev/ttyS0    # real generator on a named serial port
uv run 33250A                      # search all serial ports for a 33250A
uv run 33250A --help               # every option
```

Only one program can own the serial port, so do not run two copies at once.

### Check that it works

```bash
curl -s localhost:8000/health
# {"status":"ok","connected":true,"last_error":""}
curl -s localhost:8000/device
# {"device":"Agilent 33250A","idn":"Agilent Technologies,33250A,...","port":"/dev/ttyS0 @ 57600 Baud 8N1",...}
```

**Verify:** the generator should show its remote indicator (the keys are locked while a program controls it).
`"connected": false` means the server cannot reach the instrument, see [Troubleshooting](#4-troubleshooting).

---

## 2. REST

The complete reference (every field, unit, error) is the interactive documentation at
`http://localhost:8000/docs`. You can try every request there with *Try it out*; the request bodies
offer the shipped example profiles in a drop-down. This part is the short version with `curl`.

All examples use `localhost:8000`. On lab5 itself the server listens on `192.168.10.1`, so use `192.168.10.1:8000`
(or start with `--host 127.0.0.1`); from another lab computer use `192.168.10.1:8000` as well.

### 2.1 Read the current state

```bash
curl -s localhost:8000/state | python3 -m json.tool
```

```json
{
  "connected": true,
  "state": {
    "func": "RAMP", "frequency": 1.0,
    "high": 0.0, "low": -0.5, "amplitude": 0.5, "offset": -0.25,
    "load": 50.0, "output": true,
    "phase": 0.0, "ramp_symmetry": 0.0, "square_duty": 50.0,
    "pulse_width": 0.0001, "pulse_edge_leading": 5e-09, "pulse_edge_trailing": 5e-09
  },
  "age_seconds": 0.42
}
```

Units are volts, seconds and hertz. `load` is in ohms or the text `inf` for high impedance.

**Verify:** compare with the display: waveform, frequency, high/low level, load. The server re-reads
the instrument every second, so a change made with the keys on the generator shows up here within a second.

### 2.2 The profile idea

A **profile** is a small YAML (or JSON) text with the settings you want. **Everything you leave out stays as it is.**

```yaml
func: RAMP            # SIN, SQU, RAMP, PULS, NOIS, DC, USER
ramp_symmetry: 0      # 0 = falling sawtooth, 50 = triangle, 100 = rising sawtooth
frequency: 1 Hz       # units allowed: 10 kHz, 500 mV, 1 us, 5 ns ...
high: 0 V
low: -500 mV
load: 50              # ohms, or "inf" for high impedance
# output: true        # the output is ONLY switched if you write this line
```

Two rules protect your setup:

* A profile **never switches the output** unless it contains `output: true` or `output: false`.
* An invalid profile is rejected **completely**; nothing is half-applied.

Levels can be given as `high`/`low` **or** as `amplitude`/`offset`, never both. Levels above the
server limit (default 5 V, `--voltage-limit`) are refused.

### 2.3 Preview before you apply (dry run)

```bash
curl -s -X POST 'localhost:8000/apply?dry_run=true' \
     -H 'Content-Type: application/x-yaml' \
     --data-binary $'func: RAMP\nramp_symmetry: 0\nfrequency: 1 Hz\nhigh: 0 V\nlow: -500 mV\nload: 50'
```

The answer lists the exact commands that would be sent (`"commands": ["FUNC RAMP", "OUTP:LOAD 50", ...]`).
Nothing is sent to the generator. **Verify:** the display does not change.

### 2.4 Example: falling ramp 0 V → −500 mV in 1 s

Apply the shipped example profile `ramp_down_500mV`:

```bash
curl -s -X POST localhost:8000/profiles/ramp_down_500mV/apply | python3 -m json.tool
```

Check the answer:

* `"ok": true` means the generator reported no error **and** reading back matches the request.
* `device_errors` and `mismatches` must be empty. Otherwise read them: they say what went wrong.

**Verify on the generator:** waveform *Ramp*, frequency 1 Hz, symmetry 0 %, high level 0 V and
low level −500 mV, and that the load symbol matches what you expect. Connect an oscilloscope if the
output is on: you should see a falling sawtooth that jumps back to 0 V once per second.

### 2.5 Switch the output on and off

```bash
curl -s -X PUT localhost:8000/output -H 'Content-Type: application/json' -d '{"enabled": true}'
curl -s -X PUT localhost:8000/output -H 'Content-Type: application/json' -d '{"enabled": false}'
```

**Verify:** the *Output* key on the generator lights up and goes dark again. `output_on` and
`output_off` also exist as stored profiles (`POST /profiles/output_off/apply`).

### 2.6 Change one setting only

```bash
curl -s -X POST localhost:8000/apply --data-binary 'frequency: 2 Hz'
curl -s -X POST localhost:8000/apply --data-binary 'frequency: 1 Hz'
```

Only the frequency changes. **Verify:** the display shows 2 Hz and then 1 Hz again.
(Without a `Content-Type` header the body is read as YAML, which also covers JSON.)

### 2.6a Burst: N periods per trigger

In burst mode the generator outputs `burst_cycles` periods per trigger. With `burst_trigger: bus` it
waits for a software trigger (`POST /trigger`, the EPICS PV `TRIGGER`, or the *Trigger* key on the front
panel). Example: rising sawtooth 0 to 250 mV at 10 Hz, 5 periods per trigger (0.5 s per burst):

```bash
curl -X POST http://192.168.10.1:8000/apply -H 'Content-Type: application/json' \
  -d '{"func":"ramp","ramp_symmetry":100,"frequency":"10 Hz","high":"0.25 V","low":"0 V",
       "burst":true,"burst_cycles":5,"burst_trigger":"bus"}'
curl -X POST http://192.168.10.1:8000/trigger      # one burst; returns immediately
```

Other trigger sources: `imm` (the generator repeats the burst by itself every `burst_period`, which must
be at least `burst_cycles / frequency`) and `ext` (rear external trigger input). `burst: false` returns
to continuous output. `POST /trigger` fails with 422 if burst mode is off or the source is not `bus`.

### 2.7 More examples

Pulse into a high-impedance input (the shipped `test_pulse_high_z`):

```bash
curl -s -X POST 'localhost:8000/profiles/test_pulse_high_z/apply?dry_run=true'   # look first
```

```yaml
func: pulse
frequency: 1 kHz
pulse_width: 1 us
pulse_edge: 10 ns       # rise and fall time
high: 0.1 V
low: 0 V
load: inf
```

Sine described by amplitude and offset:

```bash
curl -s -X POST localhost:8000/apply --data-binary $'func: sine\nfrequency: 10 kHz\namplitude: 100 mV\noffset: 0 V\nload: 50'
```

Constant voltage (the generator as a small DC source, shipped as `dc_minus_300mV`):

```bash
curl -s -X POST localhost:8000/apply --data-binary $'func: DC\noffset: -300 mV\nload: inf'
```

**The load deserves a second look.** The generator calculates its levels for the load you tell it.
With `load: 50` and a high-impedance input connected, **twice** the programmed voltage appears.
When you change the load while the output is on, the server switches the output off during the
change and back on afterwards. **Verify:** the display shows the load you intended (`High Z` or `50 Ω`).

### 2.8 Store your own profiles

```bash
# save (validated first, nothing is sent to the generator)
curl -s -X PUT localhost:8000/profiles/my_scan \
     --data-binary $'# my slow scan\nfunc: RAMP\nramp_symmetry: 0\nfrequency: 0.5 Hz\nhigh: 0 V\nlow: -1 V\nload: inf'

curl -s localhost:8000/profiles | python3 -m json.tool       # list (builtin + user)
curl -s localhost:8000/profiles/my_scan                       # read the YAML back
curl -s -X POST localhost:8000/profiles/my_scan/apply         # use it
curl -s -X DELETE localhost:8000/profiles/my_scan             # remove it (user profiles only)
```

User profiles are plain files in `~/.local/share/lab-device-ioc/33250A/profiles/` on the server
machine (`--profiles-dir` changes this). Putting them under version control is a good idea.
The JSON schema for editor completion is at `/schema/profile`.

### 2.9 Housekeeping

```bash
curl -s localhost:8000/system/errors               # read and clear the generator's error queue
curl -s -X POST localhost:8000/system/local        # release the front panel so the keys work
curl -s -X POST localhost:8000/state/refresh       # read the instrument right now
```

`/system/local` is handy when you want to adjust something by hand. The next change from the
server locks the panel again.

### 2.10 Live updates (WebSocket)

Open `http://localhost:8000/` for a live page (state table, waveform preview, last applied profile).
From a script:

```python
import asyncio, json, websockets

async def main():
    async with websockets.connect("ws://localhost:8000/ws") as ws:
        async for message in ws:
            m = json.loads(message)
            print(m["type"], m.get("state", {}).get("frequency"))

asyncio.run(main())
```

**Verify:** the page shows the same numbers as the generator display. It shows *programmed* values;
it cannot tell you what the output really delivers.

### 2.11 If the server uses a token

Start the server with a token on the command line (or set the environment variable `LAB_DEVICE_TOKEN`):

```bash
uv run 33250A --token "asdf"                  # use a long random secret in practice
LAB_DEVICE_TOKEN=asdf uv run 33250A           # same, keeps the secret out of the process list
```

The log then says `Changing requests require the API token`. Every changing request (`POST`, `PUT`,
`DELETE`) needs a header, otherwise the answer is HTTP 401:

```bash
curl -s -X POST localhost:8000/apply -H 'Authorization: Bearer <token>' --data-binary 'output: false'
```

Reading (`GET`) never needs a token. In the `/docs` page use the *Authorize* button.

---

## 3. EPICS

The server is an EPICS Channel Access server. PV names start with a prefix, by default `PND:LMD:FG:`
(`--prefix` changes it). Every setting has a **setpoint** PV (write here) and a **read-back** PV
ending in `_RBV` (what the instrument reports). The setpoint also follows changes made elsewhere,
for example through REST or the front panel.

### 3.0 Who can reach the PVs

The Channel Access server listens on **all network interfaces** (UDP and TCP port 5064), independent of the
`--host` option, which only affects REST and WebSocket. On lab5 the firewall (firewalld) accepts everything from
the lab network and keeps port 5064 closed on the institute network. Clients in the same network find the PVs by
broadcast; clients in another subnet need `EPICS_CA_ADDR_LIST` (see below). Channel Access has no
authentication, and `--token` does **not** protect it: anyone who can reach the port can write the PVs.
To restrict them, set `epics.interfaces` in the config file (or `--epics-interface ADDR`) or switch EPICS off with `--no-epics`.
**Caution:** when the server is bound to one address, clients can no longer find it by broadcast; they must set
`EPICS_CA_ADDR_LIST=<that address>` and `EPICS_CA_AUTO_ADDR_LIST=NO` (tested on lab5).

### 3.1 Tools

If EPICS Base is installed (`caget`, `caput`, `camonitor`) use those. Without it, the project brings
command line tools of caproto with it:

```bash
cd lab-device-ioc
uv run caproto-get PND:LMD:FG:FREQ_RBV
uv run caproto-put PND:LMD:FG:FREQ 1000
uv run caproto-monitor PND:LMD:FG:FREQ_RBV PND:LMD:FG:OUTP_RBV
```

If client and server run on different machines, point the client at the server:

```bash
export EPICS_CA_ADDR_LIST=<server-ip>
export EPICS_CA_AUTO_ADDR_LIST=NO
```

On lab5 itself nothing needs to be set. The examples below use `caget`/`caput`; replace them with
`uv run caproto-get` / `uv run caproto-put` if EPICS Base is missing.

### 3.2 PV overview

| PV (after the prefix) | Meaning | Type |
|---|---|---|
| `FUNC`, `FUNC_RBV` | waveform | enum `SIN` `SQU` `RAMP` `PULS` `NOIS` `DC` `USER` |
| `FREQ`, `FREQ_RBV` | frequency in Hz | float |
| `HIGH`, `LOW` (`_RBV`) | upper / lower level in V | float |
| `AMPL`, `OFFS` (`_RBV`) | amplitude (Vpp) / offset in V | float |
| `LOAD`, `LOAD_RBV` | load | enum `50 Ohm` / `High-Z` |
| `LOAD_OHM_RBV` | load in ohms (0 = High-Z) | float |
| `OUTP`, `OUTP_RBV` | output | enum `Off` / `On` |
| `PHAS` | start phase in degrees | float |
| `RAMP_SYMM` | ramp symmetry in percent | float |
| `SQU_DCYC` | square duty cycle in percent | float |
| `PULS_WIDT`, `PULS_LEAD`, `PULS_TRAIL` | pulse width, rise, fall time in s | float |
| `PROFILE` | name of a stored profile | string |
| `PROFILE_SEL` | pick one of the first 16 profiles | enum |
| `APPLY` | write `1` / `Apply` to apply `PROFILE` | enum |
| `STATUS` | result of the last operation | string |
| `CONNECTED` | `Connected` while the instrument answers | enum |
| `IDN` | instrument identification | string |
| `LOCAL` | write `1` to release the front panel | enum |

### 3.3 Read the state

```bash
caget PND:LMD:FG:CONNECTED PND:LMD:FG:IDN
caget PND:LMD:FG:FUNC_RBV PND:LMD:FG:FREQ_RBV PND:LMD:FG:HIGH_RBV PND:LMD:FG:LOW_RBV
caget PND:LMD:FG:LOAD_OHM_RBV PND:LMD:FG:OUTP_RBV
```

**Verify:** the numbers must match the generator display. `CONNECTED` must say `Connected`.

### 3.4 Change a single setting

```bash
caput PND:LMD:FG:FREQ 2
caget PND:LMD:FG:FREQ_RBV PND:LMD:FG:STATUS      # FREQ_RBV = 2, STATUS = "OK frequency"
caput PND:LMD:FG:FREQ 1
```

**Verify:** the display shows 2 Hz, then 1 Hz. `STATUS` begins with `OK` on success, with `PROBLEM`
when the generator reported an error or did not take the value, and with `ERROR` when the request
was refused (for example a level above the server limit).

Writes are processed one at a time by the server, so give a batch of `caput` commands a moment to
settle before you read back.

### 3.5 Example: falling ramp 0 V → −500 mV in 1 s

Setting several values one by one works, but each `caput` is applied immediately. The comfortable way
is a stored profile:

```bash
caput -S PND:LMD:FG:PROFILE ramp_down_500mV
caput PND:LMD:FG:APPLY 1
caget PND:LMD:FG:STATUS                           # OK applied ramp_down_500mV
caget PND:LMD:FG:FUNC_RBV PND:LMD:FG:FREQ_RBV PND:LMD:FG:HIGH_RBV PND:LMD:FG:LOW_RBV
```

`-S` makes `caput` write the text as a string. In an operator panel (Phoebus / CS-Studio) put a
combo box on `PROFILE_SEL` (choose the profile), a text input on `PROFILE`, and a button that writes
`1` to `APPLY`.

**Verify on the generator:** *Ramp*, 1 Hz, symmetry 0 %, 0 V to −500 mV. The profile does not touch the output.

### 3.6 Switch the output

```bash
caput PND:LMD:FG:OUTP On          # also accepts 1
caget PND:LMD:FG:OUTP_RBV         # On
caput PND:LMD:FG:OUTP Off
```

**Verify:** the *Output* key on the generator lights up and goes dark again.

### 3.7 Choose the load

```bash
caput PND:LMD:FG:LOAD "High-Z"
caget PND:LMD:FG:LOAD_OHM_RBV         # 0 means high impedance
caput PND:LMD:FG:LOAD "50 Ohm"
```

A load change with the output on briefly switches the output off and back on. Loads other than
50 Ω and High-Z can be set through REST (`load: 75`).

**Verify:** the display shows the load you chose. Remember that the levels refer to that load.

### 3.7a Trigger a burst

With burst mode on and `burst_trigger: bus` (see 2.6a), write 1 to `PND:LMD:FG:TRIGGER` to start one burst:

```bash
caput PND:LMD:FG:TRIGGER 1
```

### 3.8 Release the front panel

```bash
caput PND:LMD:FG:LOCAL 1
```

### 3.9 Watching changes

```bash
camonitor PND:LMD:FG:FREQ_RBV PND:LMD:FG:OUTP_RBV PND:LMD:FG:STATUS
```

Run this in one terminal and change settings with REST in another. Both interfaces share
one state, so the monitor should print every change within about a second.

---

## 4. Troubleshooting

| Symptom | What to check |
|---|---|
| `"connected": false` or `CONNECTED = Disconnected` | Is the generator on? Cable plugged in and a **null-modem** cable? Generator set to RS-232 (*Utility → I/O*)? The log in the terminal shows the last error. The server reconnects by itself every few seconds. |
| Server will not start: "No 33250A answered" | Wrong port or baud rate. `uv run 33250A --list-ports` shows candidates; try `--port /dev/ttyS0`. The generator was set to 57600 baud, 8N1. |
| "address already in use" | Another copy runs (or another program uses the port). Stop it, or choose another `--http-port`. |
| `"ok": false` after an apply | Read `device_errors` and `mismatches` in the answer. `curl localhost:8000/system/errors` shows the generator's own error queue. |
| HTTP 422 | The profile is invalid or breaks a limit; the answer lists what is wrong. Nothing was changed. |
| HTTP 401 | The server needs a token, see [2.11](#211-if-the-server-uses-a-token). |
| Keys on the generator do nothing | It is in remote mode. `curl -X POST localhost:8000/system/local` or `caput PND:LMD:FG:LOCAL 1`. |
| Server and display disagree | Trust the display. Run `curl -X POST localhost:8000/state/refresh`, and look at the log in the terminal for errors. |
| `caget` cannot find the PVs | Wrong prefix, or client on another machine without `EPICS_CA_ADDR_LIST`. |
| Output voltage is double or half of what you expected | The load setting does not match the real load (50 Ω vs. High-Z). |

For a full list of settings and their limits, see the interactive documentation at `/docs`.
