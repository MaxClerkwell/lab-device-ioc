"""REST + WebSocket API of the 33250A server (FastAPI).

The OpenAPI documentation (``/docs``, ``/redoc``) is written to be read on its own: it
explains the concepts, units, ordering rules, safety behaviour and contains runnable
examples for every endpoint, including the example profiles shipped with the server.
"""

from __future__ import annotations

import asyncio
import json
from importlib import resources
from typing import Any, Optional

import yaml
from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from ...core.scpi import ScpiError
from .driver import Agilent33250A, ValidationFailed
from .profile import Profile
from .profiles import ProfileError, ProfileStore, parse_profile

DESCRIPTION = """
Control server for an **Agilent/Keysight 33250A** function generator (80 MHz, arbitrary
waveform). One process owns the serial port and offers three equivalent ways to use the
instrument:

| Interface | Use it for |
|---|---|
| **REST** (this page) | scripts, notebooks, `curl`, other services |
| **WebSocket** `/ws` | live display of the instrument state (read-only) |
| **EPICS Channel Access** | control systems and operator panels (PV prefix configurable, default `PND:LMD:FG:`) |

All three go through the same driver and the same lock, so there is exactly **one** instrument
state: a change made through REST is visible in EPICS and on the WebSocket immediately, and the
other way round.

## The central idea: profiles

A **profile** is a (partial) description of the instrument state, written as YAML or JSON.
Every field is optional. **What is missing stays unchanged on the instrument.** That allows
both complete configurations ("ramp 0 to -500 mV at 1 Hz, 50 ohm") and single changes
("output off").

```yaml
func: RAMP
ramp_symmetry: 0      # falling sawtooth
frequency: 1 Hz
high: 0 V
low: -500 mV
load: 50
```

Apply it with `POST /apply` (body: YAML or JSON), store it under a name with
`PUT /profiles/{name}` and recall it later with `POST /profiles/{name}/apply`. The example
profiles shipped with the server are listed under **profiles**; their text is also shown as
selectable examples in the request bodies below.

### Units
Numbers are base units: **volts, seconds, hertz**. Text with an SI prefix is accepted wherever a
number is expected: `500 mV`, `1 us`, `10 kHz`, `5 ns`.

### Levels: `high`/`low` or `amplitude`/`offset`
Give the signal levels either as `high` and `low` or as `amplitude` (peak-to-peak) and `offset`,
never both. If you give only one of a pair, the other keeps its current value.

### Load (`load`)
The generator *displays and programs* levels for an assumed load impedance. With `load: 50` and a
high-impedance input connected, **twice** the programmed voltage appears. Always state the load
in profiles that matter. When the load changes while the output is on, the server switches the
output off during the changeover and back on afterwards, so that no wrong level reaches the setup.

### Output
The output is only ever switched if the profile says `output: true/false`. A profile without
`output` can never put a signal on the setup.

### Safety limits
The server refuses levels above a configurable magnitude (start option `--voltage-limit`,
default 5 V) before anything is sent to the instrument. Invalid profiles are rejected **as a whole**;
nothing is applied partially.

### How a profile is applied
1. The profile is validated (types, ranges, combinations, server limits).
2. The server plans the SCPI commands in a conflict-free order (see `?dry_run=true`).
3. Every command is sent and acknowledged with `*OPC?`.
4. The instrument error queue is read, and the resulting state is read back and compared with
   the request. The response lists device errors and mismatches.

### Front panel
Over RS-232 the instrument is in *remote* mode and its keys are locked. `POST /system/local`
releases the panel; the next write from the server locks it again. On shutdown the server
releases the panel.

### Authentication
If the server was started with `--token` (or `LAB_DEVICE_TOKEN`), all **changing** requests
(`POST`, `PUT`, `DELETE`) need the header `Authorization: Bearer <token>`. Reading is open.
Use the *Authorize* button above to try it here.
"""

TAGS = [
    {"name": "state", "description": "Read what the instrument is currently set to (cached, updated by polling)."},
    {"name": "apply", "description": "Change the instrument by applying a profile (YAML or JSON)."},
    {"name": "profiles", "description": "Named profiles: shipped examples and user profiles saved on the server."},
    {"name": "system", "description": "Instrument housekeeping: error queue, front panel, server health."},
    {"name": "live", "description": "WebSocket stream of state changes."},
]

bearer = HTTPBearer(auto_error=False, description="API token (only if the server was started with --token).")


# --------------------------------------------------------------------------- models


class StateResponse(BaseModel):
    connected: bool = Field(description="Whether the last communication with the instrument succeeded.")
    state: dict[str, Any] = Field(description="Current settings, see the example.")
    age_seconds: Optional[float] = Field(description="Seconds since the state was read from the instrument.")
    updated: Optional[str] = Field(description="Time of the last read (UTC, ISO 8601).")
    last_error: str = Field(description="Last communication error, empty if none.")

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "connected": True,
                    "state": {
                        "func": "RAMP", "frequency": 1.0, "high": 0.0, "low": -0.5, "amplitude": 0.5,
                        "offset": -0.25, "load": 50.0, "output": True, "phase": 0.0, "ramp_symmetry": 0.0,
                        "square_duty": 50.0, "pulse_width": 0.0001, "pulse_edge_leading": 5e-9,
                        "pulse_edge_trailing": 5e-9,
                    },
                    "age_seconds": 0.42,
                    "updated": "2026-12-21T19:50:12.123456+00:00",
                    "last_error": "",
                }
            ]
        }
    }


class ApplyResponse(BaseModel):
    ok: bool = Field(description="True if the instrument reported no errors and the read-back matches the request.")
    dry_run: bool = Field(description="True if nothing was sent (``dry_run=true``).")
    commands: list[str] = Field(description="The SCPI commands that were (or, for a dry run, would be) sent, in order.")
    device_errors: list[str] = Field(description="Entries from the instrument error queue, e.g. `-221,\"Settings conflict\"`.")
    mismatches: list[dict[str, Any]] = Field(description="Requested values that differ from the read-back state.")
    warnings: list[str] = Field(description="Notes that are not errors.")
    state: dict[str, Any] = Field(description="Instrument state after the operation.")


class ProblemResponse(BaseModel):
    detail: Any = Field(description="Explanation: a string or a list of problems.")


class ProfileInfo(BaseModel):
    name: str
    source: str = Field(description="`builtin` (shipped with the server, read-only) or `user` (saved on the server).")
    description: Optional[str] = None


class OutputRequest(BaseModel):
    enabled: bool = Field(description="True switches the output on, false off.")


# --------------------------------------------------------------------------- helpers

_IMPLICIT_ERRORS = {
    422: {"model": ProblemResponse, "description": "The profile is invalid or violates a limit. Nothing was applied."},
    502: {"model": ProblemResponse, "description": "Communication with the instrument failed."},
}


def _example_block(store: ProfileStore) -> tuple[dict[str, Any], dict[str, Any]]:
    """Named examples (JSON and YAML flavour) for the request bodies in the OpenAPI document."""
    json_examples: dict[str, Any] = {}
    yaml_examples: dict[str, Any] = {}
    for item in store.builtin_examples():
        data = yaml.safe_load(item.text)
        summary = (data.get("description") or item.name).strip().split("\n")[0][:120]
        json_examples[item.name] = {"summary": item.name, "description": summary, "value": data}
        yaml_examples[item.name] = {"summary": item.name, "description": summary, "value": item.text}
    return json_examples, yaml_examples


def _body_spec(store: ProfileStore, what: str) -> dict[str, Any]:
    json_ex, yaml_ex = _example_block(store)
    schema = Profile.model_json_schema()
    return {
        "requestBody": {
            "required": True,
            "description": (
                f"{what} Send **YAML** (`Content-Type: application/x-yaml`) or **JSON** "
                "(`application/json`); both describe the same fields. Pick an example from the drop-down."
            ),
            "content": {
                "application/x-yaml": {"schema": {"type": "string"}, "examples": yaml_ex},
                "application/json": {"schema": schema, "examples": json_ex},
            },
        }
    }


async def _read_profile(request: Request) -> tuple[Profile, str]:
    raw = (await request.body()).decode("utf-8", "replace")
    if not raw.strip():
        raise HTTPException(422, detail=["request body is empty; send a profile as YAML or JSON"])
    try:
        return parse_profile(raw), raw
    except ProfileError as exc:
        raise HTTPException(422, detail=exc.problems)


# --------------------------------------------------------------------------- app


def create_app(
    driver: Agilent33250A,
    store: ProfileStore,
    token: Optional[str] = None,
    on_profile_list_changed: Optional[Any] = None,
) -> FastAPI:
    app = FastAPI(
        title="33250A function generator",
        version="0.1.0",
        description=DESCRIPTION,
        openapi_tags=TAGS,
        contact={"name": "lab-device-ioc"},
    )

    async def require_token(creds: Optional[HTTPAuthorizationCredentials] = Depends(bearer)) -> None:
        if token and (creds is None or creds.credentials != token):
            raise HTTPException(401, detail="missing or wrong API token", headers={"WWW-Authenticate": "Bearer"})

    async def guarded(coro):
        try:
            return await coro
        except ValidationFailed as exc:
            raise HTTPException(422, detail=exc.problems)
        except ScpiError as exc:
            raise HTTPException(502, detail=str(exc))

    # ---------------------------------------------------------------- state

    @app.get(
        "/state", tags=["state"], response_model=StateResponse,
        summary="Current instrument settings",
        description=(
            "Returns the cached state. The server re-reads the instrument every poll interval "
            "(default 1 s), after every applied profile, and on `POST /state/refresh`, so changes "
            "made at the front panel appear within about a second.\n\n"
            "Fields of `state`:\n\n"
            "- `func` waveform (`SIN`, `SQU`, `RAMP`, `PULS`, `NOIS`, `DC`, `USER`)\n"
            "- `frequency` in Hz\n"
            "- `high`, `low`, `amplitude` (Vpp), `offset` in V, valid for the assumed `load`\n"
            "- `load` in ohms, or the string `inf` for high impedance\n"
            "- `output` true when the output is on\n"
            "- `phase` in degrees, `ramp_symmetry` and `square_duty` in percent\n"
            "- `pulse_width`, `pulse_edge_leading`, `pulse_edge_trailing` in seconds\n\n"
            "Parameters of waveforms that are not active are reported as well, because the "
            "instrument remembers them per waveform."
        ),
    )
    async def get_state() -> dict[str, Any]:
        return driver.snapshot()

    @app.post(
        "/state/refresh", tags=["state"], response_model=StateResponse, dependencies=[Depends(require_token)],
        responses={502: _IMPLICIT_ERRORS[502]},
        summary="Read the instrument now",
        description="Forces an immediate read instead of waiting for the next poll. Does not change any setting.",
    )
    async def refresh_state() -> dict[str, Any]:
        await guarded(driver.refresh())
        return driver.snapshot()

    # ---------------------------------------------------------------- apply

    @app.post(
        "/apply", tags=["apply"], response_model=ApplyResponse, dependencies=[Depends(require_token)],
        responses=_IMPLICIT_ERRORS,
        summary="Apply a profile (YAML or JSON)",
        description=(
            "Applies the settings in the request body. **Fields that are not mentioned stay as they "
            "are.**\n\n"
            "Use `dry_run=true` first if you want to see what would happen: the response lists the exact "
            "SCPI commands in the order they would be sent, and nothing is sent.\n\n"
            "Order of operations (chosen so the instrument never reports a settings conflict and no "
            "wrong level reaches the output): output off if the load changes -> waveform -> load -> "
            "frequency / pulse width (longer period first) -> edges, symmetry, duty, phase -> levels "
            "(the level that stays valid against the old counterpart first) -> output.\n\n"
            "```bash\n"
            "curl -X POST localhost:8000/apply -H 'Content-Type: application/x-yaml' \\\n"
            "     --data-binary $'func: RAMP\\nramp_symmetry: 0\\nfrequency: 1 Hz\\nhigh: 0 V\\nlow: -500 mV'\n"
            "```\n\n"
            "**Result.** `ok` is true only if the instrument queue reports no error *and* the read-back "
            "state matches. Otherwise inspect `device_errors` and `mismatches`."
        ),
        openapi_extra=_body_spec(store, "The profile to apply."),
    )
    async def apply_profile(request: Request, dry_run: bool = Query(
        False, description="Only compute and return the SCPI commands; send nothing."
    )) -> dict[str, Any]:
        profile, _ = await _read_profile(request)
        result = await guarded(driver.apply(profile, dry_run=dry_run, source="rest"))
        return result.as_dict()

    @app.put(
        "/output", tags=["apply"], response_model=ApplyResponse, dependencies=[Depends(require_token)],
        responses=_IMPLICIT_ERRORS,
        summary="Switch the output on or off",
        description=(
            "Shortcut for applying a profile that only contains `output`. Switch the output off "
            "before connecting or disconnecting cables."
        ),
    )
    async def set_output(body: OutputRequest) -> dict[str, Any]:
        result = await guarded(driver.apply(Profile(output=body.enabled), source="rest"))
        return result.as_dict()

    # ---------------------------------------------------------------- profiles

    @app.get(
        "/profiles", tags=["profiles"], response_model=list[ProfileInfo],
        summary="List profiles",
        description=(
            "Lists the shipped example profiles (`source: builtin`) and the profiles saved on this "
            "server (`source: user`). A user profile with the same name as a built-in one replaces it "
            "in this listing."
        ),
    )
    async def list_profiles() -> list[dict[str, Any]]:
        out = []
        for item in store.list():
            try:
                desc = item.profile().description
            except ProfileError:
                desc = "(invalid profile file)"
            out.append({"name": item.name, "source": item.source, "description": desc})
        return out

    @app.get(
        "/profiles/{name}", tags=["profiles"],
        response_class=PlainTextResponse,
        responses={200: {"content": {"application/x-yaml": {}}, "description": "The profile as YAML text."},
                   404: {"model": ProblemResponse, "description": "No such profile."}},
        summary="Read a profile as YAML",
        description="Returns the stored YAML text unchanged, including its comments.",
    )
    async def get_profile(name: str) -> PlainTextResponse:
        try:
            item = store.get(name)
        except ProfileError as exc:
            raise HTTPException(422, detail=exc.problems)
        if item is None:
            raise HTTPException(404, detail=f"no profile named {name!r}")
        return PlainTextResponse(item.text, media_type="application/x-yaml")

    @app.put(
        "/profiles/{name}", tags=["profiles"], response_model=ProfileInfo, dependencies=[Depends(require_token)],
        responses={422: _IMPLICIT_ERRORS[422]},
        summary="Save a profile on the server",
        description=(
            "Validates the profile and stores it as `<name>.yaml` in the server's profile directory "
            "(start option `--profiles-dir`). Existing user profiles with that name are replaced. "
            "Nothing is sent to the instrument. Names consist of letters, digits, `_`, `-` and `.`.\n\n"
            "The text is stored as sent, so comments in YAML are preserved."
        ),
        openapi_extra=_body_spec(store, "The profile to save."),
    )
    async def put_profile(name: str, request: Request) -> dict[str, Any]:
        _, raw = await _read_profile(request)
        try:
            item = store.save(name, raw)
        except ProfileError as exc:
            raise HTTPException(422, detail=exc.problems)
        if on_profile_list_changed:
            on_profile_list_changed()
        return {"name": item.name, "source": item.source, "description": item.profile().description}

    @app.delete(
        "/profiles/{name}", tags=["profiles"], status_code=204, dependencies=[Depends(require_token)],
        responses={404: {"model": ProblemResponse, "description": "No user profile with that name."}},
        summary="Delete a user profile",
        description="Deletes a profile saved on the server. Built-in examples cannot be deleted.",
    )
    async def delete_profile(name: str) -> None:
        try:
            deleted = store.delete(name)
        except ProfileError as exc:
            raise HTTPException(422, detail=exc.problems)
        if not deleted:
            raise HTTPException(404, detail=f"no user profile named {name!r}")
        if on_profile_list_changed:
            on_profile_list_changed()

    @app.post(
        "/profiles/{name}/apply", tags=["profiles", "apply"], response_model=ApplyResponse,
        dependencies=[Depends(require_token)], responses={**_IMPLICIT_ERRORS, 404: {"model": ProblemResponse, "description": "No such profile."}},
        summary="Apply a stored profile",
        description="Same as `POST /apply` with the stored profile as body. Supports `dry_run=true`.",
    )
    async def apply_stored(name: str, dry_run: bool = Query(
        False, description="Only compute and return the SCPI commands; send nothing."
    )) -> dict[str, Any]:
        try:
            item = store.get(name)
            if item is None:
                raise HTTPException(404, detail=f"no profile named {name!r}")
            profile = item.profile()
        except ProfileError as exc:
            raise HTTPException(422, detail=exc.problems)
        result = await guarded(driver.apply(profile, dry_run=dry_run, source=f"profile:{name}"))
        return result.as_dict()

    @app.get(
        "/schema/profile", tags=["profiles"],
        summary="JSON schema of a profile",
        description=(
            "The machine-readable schema of all profile fields. Editors can use it for completion and "
            "validation, e.g. with the YAML language server: add "
            "`# yaml-language-server: $schema=http://localhost:8000/schema/profile` as the first line."
        ),
    )
    async def profile_schema() -> dict[str, Any]:
        return Profile.model_json_schema()

    # ---------------------------------------------------------------- system

    @app.get(
        "/device", tags=["system"], summary="Instrument and connection information",
        description="Identification string (`*IDN?`), serial port and baud rate in use, poll interval and the configured voltage limit.",
    )
    async def device_info() -> dict[str, Any]:
        return driver.info()

    @app.get("/health", tags=["system"], summary="Liveness check",
             description="Returns `ok` while the server runs and `degraded` if the instrument is not reachable. Always answers HTTP 200.")
    async def health() -> dict[str, Any]:
        return {"status": "ok" if driver.connected else "degraded", "connected": driver.connected,
                "last_error": driver.last_error}

    @app.get(
        "/system/errors", tags=["system"], dependencies=[Depends(require_token)], responses={502: _IMPLICIT_ERRORS[502]},
        summary="Read and clear the instrument error queue",
        description=(
            "Returns the entries of the instrument's SCPI error queue (`SYST:ERR?`) and empties it. "
            "An empty list means no pending errors. Errors caused by applying a profile are already "
            "part of that response."
        ),
    )
    async def system_errors() -> list[str]:
        return await guarded(driver.read_errors())

    @app.post(
        "/trigger", tags=["apply"], dependencies=[Depends(require_token)],
        responses={422: _IMPLICIT_ERRORS[422], 502: _IMPLICIT_ERRORS[502]},
        summary="Trigger one burst",
        description=(
            "Sends a software trigger (`*TRG`). The generator then outputs one burst of `burst_cycles` "
            "periods. Requires burst mode on and trigger source `bus`, for example after applying "
            "`{\"burst\": true, \"burst_cycles\": 5, \"burst_trigger\": \"bus\"}`. The call returns "
            "immediately, it does not wait for the burst to finish. Equivalent to the *Trigger* key on the front panel."
        ),
    )
    async def trigger() -> dict[str, Any]:
        return await guarded(driver.trigger())

    @app.post(
        "/system/local", tags=["system"], status_code=204, dependencies=[Depends(require_token)],
        responses={502: _IMPLICIT_ERRORS[502]},
        summary="Release the front panel",
        description="Returns the instrument to local mode so its keys work again. The next change from the server switches it back to remote mode.",
    )
    async def system_local() -> None:
        await guarded(driver.go_local())

    @app.post(
        "/system/remote", tags=["system"], status_code=204, dependencies=[Depends(require_token)],
        responses={502: _IMPLICIT_ERRORS[502]},
        summary="Lock the front panel (remote mode)",
        description="Puts the instrument into remote mode. Rarely needed, because applying a profile does this implicitly.",
    )
    async def system_remote() -> None:
        await guarded(driver.go_remote())

    # ---------------------------------------------------------------- live

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        """Live stream of the instrument state (read-only).

        On connect the client first receives the full state, then every change.
        Messages are JSON objects with a `type`:

        - `state`: `{type, changed, connected, state, age_seconds, updated, last_error}`
        - `applied`: `{type, ok, source, name, commands, errors, mismatches}` after a profile was applied

        The server sends `state` messages at least once per poll interval, so a silent connection
        means the server is gone. Clients may send any text; it is ignored.
        """
        await ws.accept()
        queue = driver.hub.subscribe()
        try:
            await ws.send_json({"type": "state", "changed": True, **driver.snapshot()})

            async def drain_incoming() -> None:
                while True:
                    await ws.receive_text()

            receiver = asyncio.create_task(drain_incoming())
            try:
                while True:
                    getter = asyncio.create_task(queue.get())
                    done, _ = await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
                    if receiver in done:
                        getter.cancel()
                        break
                    await ws.send_text(json.dumps(getter.result()))
            finally:
                receiver.cancel()
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            driver.hub.unsubscribe(queue)

    # WebSocket routes do not appear in OpenAPI, so document the endpoint as a pseudo operation.
    @app.get(
        "/ws-info", tags=["live"], summary="How to use the WebSocket /ws",
        description=(
            "`ws://<host>:<port>/ws` streams the instrument state as JSON text messages.\n\n"
            "```javascript\n"
            "const ws = new WebSocket('ws://localhost:8000/ws');\n"
            "ws.onmessage = (e) => console.log(JSON.parse(e.data));\n"
            "```\n\n"
            "Message types: `state` (`changed`, `connected`, `state`, `age_seconds`, `updated`, `last_error`) "
            "and `applied` (`ok`, `source`, `name`, `commands`, `errors`, `mismatches`). The first message "
            "after connecting is always the full current state. The stream is read-only; use REST or "
            "EPICS to change settings."
        ),
    )
    async def ws_info() -> dict[str, str]:
        return {"url": "/ws", "protocol": "WebSocket, JSON text messages", "direction": "server to client"}

    # ---------------------------------------------------------------- live page

    page = resources.files(__package__).joinpath("static/index.html").read_text(encoding="utf-8")

    @app.get("/", include_in_schema=False, response_class=HTMLResponse)
    async def index() -> str:
        return page

    return app
