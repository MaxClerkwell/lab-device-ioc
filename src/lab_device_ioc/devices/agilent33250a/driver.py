"""Driver for the Agilent/Keysight 33250A (80 MHz function/arbitrary waveform generator).

All frontends (REST, WebSocket, EPICS) share one ``Agilent33250A`` instance, so the
instrument has exactly one state and exactly one access path.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from ...core.hub import Hub
from ...core.scpi import ScpiError, ScpiLink
from .profile import MAX_FREQUENCY, Profile

log = logging.getLogger(__name__)

INF_THRESHOLD = 1e30  # The instrument reports "high impedance" as 9.9E+37.


class ValidationFailed(Exception):
    """Profile is well-formed but violates a limit or does not fit the current state."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass
class Limits:
    """Safety limits enforced by the server (independent of the instrument)."""

    voltage: float = 5.0  # largest allowed magnitude of high/low/offset in V


@dataclass
class ApplyResult:
    ok: bool
    dry_run: bool
    commands: list[str]
    device_errors: list[str] = field(default_factory=list)
    mismatches: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    state: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _isclose(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return math.isclose(float(a), float(b), rel_tol=1e-4, abs_tol=1e-9)
    return a == b


def _fmt(v: float) -> str:
    # 12 significant digits: exact enough for the instrument, free of float noise like 0.00019999999999999998
    return f"{float(v):.12g}"


class Agilent33250A:
    key = "33250A"

    def __init__(
        self,
        link: ScpiLink,
        *,
        hub: Optional[Hub] = None,
        limits: Optional[Limits] = None,
        poll_interval: float = 1.0,
        reconnect: Optional[Callable[[], Awaitable[ScpiLink]]] = None,
        port_description: str = "",
        go_local_on_exit: bool = True,
    ):
        self.link = link
        self.hub = hub or Hub()
        self.limits = limits or Limits()
        self.poll_interval = poll_interval
        self._reconnect = reconnect
        self.port_description = port_description
        self.go_local_on_exit = go_local_on_exit

        self.idn = ""
        self.connected = False
        self.last_error = ""
        self.state: dict[str, Any] = {}
        self.state_time: Optional[float] = None
        self._lock = asyncio.Lock()
        self._poll_task: Optional[asyncio.Task] = None
        self._failures = 0
        self.trace_log: list[str] = []
        self.link.trace = self._trace

    # ------------------------------------------------------------------ Verbindung

    def _trace(self, text: str) -> None:
        self.trace_log.append(text)
        del self.trace_log[:-200]

    async def start(self) -> None:
        async with self._lock:
            self.idn = await self.link.query("*IDN?")
            if "33250A" not in self.idn:
                raise ScpiError(f"Instrument does not identify as a 33250A: {self.idn!r}")
            # Over RS-232 the instrument must be put into remote mode (this locks the front panel).
            await self.link.write("SYST:REM")
            await self.link.write("*CLS")
            await self._read_state()
        self.connected = True
        self._publish_state()
        self._poll_task = asyncio.create_task(self._poll_loop(), name="poll-33250A")

    async def stop(self) -> None:
        if self._poll_task:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        async with self._lock:
            try:
                if self.go_local_on_exit and self.connected:
                    await self.link.write("SYST:LOC", sync=False)
            except ScpiError:
                pass
            await self.link.close()
        self.connected = False

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(self.poll_interval)
            try:
                async with self._lock:
                    before = dict(self.state)
                    await self._read_state()
                if not self.connected:
                    self.connected = True
                    self.last_error = ""
                self._failures = 0
                self._publish_state(changed=before != self.state)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._failures += 1
                self.last_error = str(exc)
                if self.connected and self._failures >= 2:
                    self.connected = False
                    log.warning("Lost connection to the 33250A: %s", exc)
                    self._publish_state()
                if self._failures >= 3 and self._reconnect:
                    await self._try_reconnect()

    async def _try_reconnect(self) -> None:
        try:
            async with self._lock:
                try:
                    await self.link.close()
                except Exception:
                    pass
                self.link = await self._reconnect()  # type: ignore[misc]
                self.link.trace = self._trace
                await self.link.write("SYST:REM")
                await self._read_state()
            self._failures = 0
            self.connected = True
            self.last_error = ""
            log.info("Connection to the 33250A restored")
            self._publish_state()
        except Exception as exc:
            self.last_error = f"Reconnect failed: {exc}"

    # ------------------------------------------------------------------ Zustand

    async def _read_state(self) -> dict[str, Any]:
        q = self.link.query
        s: dict[str, Any] = {}
        s["func"] = (await q("FUNC?")).strip().upper()
        s["frequency"] = float(await q("FREQ?"))
        high = float(await q("VOLT:HIGH?"))
        low = float(await q("VOLT:LOW?"))
        s["high"], s["low"] = high, low
        s["amplitude"] = high - low
        s["offset"] = (high + low) / 2
        load = float(await q("OUTP:LOAD?"))
        s["load"] = "inf" if load > INF_THRESHOLD else load
        s["output"] = (await q("OUTP?")).strip() in ("1", "ON")
        s["phase"] = float(await q("PHAS?"))
        s["ramp_symmetry"] = float(await q("FUNC:RAMP:SYMM?"))
        s["square_duty"] = float(await q("FUNC:SQU:DCYC?"))
        s["pulse_width"] = float(await q("PULS:WIDT?"))
        s["pulse_edge_leading"] = float(await q("PULS:TRAN:LEAD?"))
        s["pulse_edge_trailing"] = float(await q("PULS:TRAN:TRA?"))
        if s["func"] == "DC":
            s["offset"] = float(await q("VOLT:OFFS?"))
        s["burst"] = (await q("BURS:STAT?")).strip() in ("1", "ON")
        ncyc = float(await q("BURS:NCYC?"))
        s["burst_cycles"] = int(round(ncyc)) if ncyc < INF_THRESHOLD else "inf"
        s["burst_trigger"] = (await q("TRIG:SOUR?")).strip().lower()[:3]
        s["burst_period"] = float(await q("BURS:INT:PER?"))
        self.state = s
        self.state_time = time.time()
        return s

    async def refresh(self) -> dict[str, Any]:
        async with self._lock:
            before = dict(self.state)
            s = await self._read_state()
        self.connected = True
        self._publish_state(changed=before != s)
        return s

    def snapshot(self) -> dict[str, Any]:
        """Cached state with metadata (no access to the instrument)."""
        return {
            "connected": self.connected,
            "state": dict(self.state),
            "age_seconds": None if self.state_time is None else round(time.time() - self.state_time, 3),
            "updated": None
            if self.state_time is None
            else datetime.fromtimestamp(self.state_time, timezone.utc).isoformat(),
            "last_error": self.last_error,
        }

    def info(self) -> dict[str, Any]:
        return {
            "device": "Agilent 33250A",
            "idn": self.idn,
            "port": self.port_description,
            "connected": self.connected,
            "poll_interval": self.poll_interval,
            "voltage_limit": self.limits.voltage,
        }

    def _publish_state(self, changed: bool = True) -> None:
        self.hub.publish({"type": "state", "changed": changed, **self.snapshot()})

    # ------------------------------------------------------------------ Planung

    def plan(self, profile: Profile, current: Optional[dict[str, Any]] = None) -> list[str]:
        """Compute the command sequence for ``profile``. Does not touch the instrument.

        The ordering avoids instrument conflicts (error -221) and wrong levels
        during the changeover; see the comments in the code.
        """
        cur = current if current is not None else self.state
        if not cur:
            raise ValidationFailed(["instrument state unknown (not read yet)"])
        p = profile.settings()
        problems: list[str] = []
        cmds: list[str] = []

        func = p.get("func", cur["func"])
        freq = p.get("frequency")
        if freq is not None and freq > MAX_FREQUENCY[func]:
            problems.append(f"frequency {freq:g} Hz is too high for {func} (max. {MAX_FREQUENCY[func]:g} Hz)")

        # --- determine target levels ------------------------------------------
        new_high: Optional[float] = None
        new_low: Optional[float] = None
        dc_level: Optional[float] = None
        if func == "DC":
            if "offset" in p:
                dc_level = p["offset"]
        elif any(k in p for k in ("high", "low", "amplitude", "offset")):
            if "high" in p or "low" in p:
                new_high = p.get("high", cur["high"])
                new_low = p.get("low", cur["low"])
            else:
                amp = p.get("amplitude", cur["amplitude"])
                off = p.get("offset", cur["offset"])
                new_high, new_low = off + amp / 2, off - amp / 2
            if new_high <= new_low:
                problems.append(
                    f"invalid levels: high ({new_high:g} V) must be above low ({new_low:g} V)"
                )
        limit = self.limits.voltage
        for label, v in (("high", new_high), ("low", new_low), ("offset", dc_level)):
            if v is not None and abs(v) > limit + 1e-12:
                problems.append(
                    f"{label} = {v:g} V exceeds the server limit of ±{limit:g} V "
                    "(start option --voltage-limit)"
                )
        if problems:
            raise ValidationFailed(problems)

        # --- burst settings: validate against the resulting state ---------------
        burst_keys = ("burst", "burst_cycles", "burst_trigger", "burst_period")
        burst_cmds_pre: list[str] = []
        burst_cmds_post: list[str] = []
        if any(k in p for k in burst_keys) or ("frequency" in p and cur.get("burst")):
            eff_freq = p.get("frequency", cur["frequency"])
            eff_n = p.get("burst_cycles", cur.get("burst_cycles"))
            eff_trig = p.get("burst_trigger", cur.get("burst_trigger"))
            eff_on = p.get("burst", cur.get("burst"))
            cur_per = cur.get("burst_period", 0.0)
            eff_per = p.get("burst_period", cur_per)
            if eff_on and eff_trig == "imm" and isinstance(eff_n, int) and eff_freq:
                need = eff_n / eff_freq
                if eff_per < need - 1e-12:
                    problems.append(
                        f"burst_period {eff_per:g} s is shorter than {eff_n} cycles at {eff_freq:g} Hz "
                        f"({need:g} s); set `burst_period` to at least {need:g} s"
                    )
            if problems:
                raise ValidationFailed(problems)
            if "burst_period" in p:
                # A longer period must be in place before cycles/frequency grow, a shorter one only afterwards.
                (burst_cmds_pre if p["burst_period"] > cur_per else burst_cmds_post).append(
                    f"BURS:INT:PER {_fmt(p['burst_period'])}"
                )
            if "burst_trigger" in p:
                burst_cmds_post.append(f"TRIG:SOUR {p['burst_trigger'].upper()}")
            if "burst_cycles" in p:
                burst_cmds_post.insert(0, f"BURS:NCYC {p['burst_cycles']}")
            if p.get("burst"):
                burst_cmds_post.append("BURS:MODE TRIG")
            if "burst" in p:
                burst_cmds_post.append("BURS:STAT ON" if p["burst"] else "BURS:STAT OFF")
        cmds += burst_cmds_pre

        # --- load changes: switch the output off meanwhile ---------------------
        # (otherwise the level at the output would be wrong during the changeover)
        load_changes = "load" in p and not _isclose(p["load"], cur.get("load"))
        reenable = False
        if load_changes and cur.get("output") and p.get("output") is not False:
            cmds.append("OUTP OFF")
            reenable = True

        # --- waveform and load -------------------------------------------------
        if "func" in p and p["func"] != cur["func"]:
            cmds.append(f"FUNC {p['func']}")
        if "load" in p:
            cmds.append("OUTP:LOAD INF" if p["load"] == "inf" else f"OUTP:LOAD {_fmt(p['load'])}")

        # --- timing: frequency and pulse width in a conflict-free order
        width = p.get("pulse_width")
        freq_first = freq is not None and (
            width is None or freq <= cur["frequency"]  # period gets longer -> frequency first
        )
        if freq_first:
            cmds.append(f"FREQ {_fmt(freq)}")
        if width is not None:
            cmds.append(f"PULS:WIDT {_fmt(width)}")
        if freq is not None and not freq_first:
            cmds.append(f"FREQ {_fmt(freq)}")

        if "pulse_edge" in p:
            cmds.append(f"PULS:TRAN:LEAD {_fmt(p['pulse_edge'])}")
            cmds.append(f"PULS:TRAN:TRA {_fmt(p['pulse_edge'])}")
        if "pulse_edge_leading" in p:
            cmds.append(f"PULS:TRAN:LEAD {_fmt(p['pulse_edge_leading'])}")
        if "pulse_edge_trailing" in p:
            cmds.append(f"PULS:TRAN:TRA {_fmt(p['pulse_edge_trailing'])}")
        if "ramp_symmetry" in p:
            cmds.append(f"FUNC:RAMP:SYMM {_fmt(p['ramp_symmetry'])}")
        if "square_duty" in p:
            cmds.append(f"FUNC:SQU:DCYC {_fmt(p['square_duty'])}")
        if "phase" in p:
            cmds.append(f"PHAS {_fmt(p['phase'])}")

        # --- levels: first set the value that does not violate the old opposite level
        if new_high is not None and new_low is not None:
            high_cmd, low_cmd = f"VOLT:HIGH {_fmt(new_high)}", f"VOLT:LOW {_fmt(new_low)}"
            if new_high <= cur["low"]:
                cmds += [low_cmd, high_cmd]
            else:
                cmds += [high_cmd, low_cmd]
        if dc_level is not None:
            cmds.append(f"VOLT:OFFS {_fmt(dc_level)}")

        cmds += burst_cmds_post

        # --- output last --------------------------------------------------------
        if "output" in p:
            cmds.append("OUTP ON" if p["output"] else "OUTP OFF")
        elif reenable:
            cmds.append("OUTP ON")
        return cmds

    # ------------------------------------------------------------------ Anwenden

    async def apply(self, profile: Profile, dry_run: bool = False, source: str = "") -> ApplyResult:
        async with self._lock:
            if not self.state:
                await self._read_state()
            commands = self.plan(profile)
            if dry_run:
                return ApplyResult(True, True, commands, state=dict(self.state))
            if not commands:
                return ApplyResult(True, False, [], warnings=["profile contains no changes"], state=dict(self.state))

            await self.link.write("*CLS")
            for cmd in commands:
                await self.link.write(cmd)
            device_errors = await self._drain_errors()
            before = dict(self.state)
            state = await self._read_state()

        mismatches = self._verify(profile, state)
        ok = not device_errors and not mismatches
        result = ApplyResult(ok, False, commands, device_errors, mismatches, state=dict(state))
        self.connected = True
        self._publish_state(changed=before != state)
        self.hub.publish(
            {"type": "applied", "ok": ok, "source": source, "name": profile.name,
             "commands": commands, "errors": device_errors, "mismatches": mismatches}
        )
        return result

    def _verify(self, profile: Profile, state: dict[str, Any]) -> list[dict[str, Any]]:
        out = []
        p = profile.settings()
        want: dict[str, Any] = dict(p)
        if state.get("func") == "DC":
            want.pop("frequency", None)
        for key, wanted in want.items():
            if key == "pulse_edge":
                pairs = [("pulse_edge_leading", wanted), ("pulse_edge_trailing", wanted)]
            else:
                pairs = [(key, wanted)]
            for k, w in pairs:
                got = state.get(k)
                if not _isclose(got, w):
                    out.append({"field": k, "requested": w, "actual": got})
        return out

    async def _drain_errors(self, limit: int = 20) -> list[str]:
        errors = []
        for _ in range(limit):
            reply = await self.link.query("SYST:ERR?")
            if reply.startswith("+0") or reply.startswith("0,"):
                break
            errors.append(reply)
        return errors

    async def read_errors(self) -> list[str]:
        async with self._lock:
            return await self._drain_errors()

    async def trigger(self) -> dict[str, Any]:
        """Send a software trigger (``*TRG``). Starts one burst; needs ``burst`` on and ``burst_trigger: bus``."""
        async with self._lock:
            if not self.state:
                await self._read_state()
            problems = []
            if not self.state.get("burst"):
                problems.append("burst mode is off; apply a profile with `burst: true` first")
            if self.state.get("burst_trigger") != "bus":
                problems.append(
                    f"trigger source is {self.state.get('burst_trigger')!r}, not 'bus'; "
                    "apply a profile with `burst_trigger: bus`"
                )
            if problems:
                raise ValidationFailed(problems)
            await self.link.write("*CLS")
            # No *OPC? afterwards: it would only answer when the whole burst has finished.
            await self.link.write("*TRG", sync=False)
            errors = await self._drain_errors()
        self.hub.publish({"type": "triggered", "errors": errors})
        return {"ok": not errors, "triggered": not errors, "device_errors": errors}

    async def go_local(self) -> None:
        """Release the front panel. The next write access locks it again."""
        async with self._lock:
            await self.link.write("SYST:LOC", sync=False)

    async def go_remote(self) -> None:
        async with self._lock:
            await self.link.write("SYST:REM")
