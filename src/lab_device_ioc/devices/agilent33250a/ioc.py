"""EPICS Channel Access server for the 33250A (caproto).

Every setting has a setpoint PV (`FREQ`) and a read-back PV (`FREQ_RBV`). Writing a setpoint
applies a one-field profile through the same driver the REST API uses, and the setpoint is
updated again from the instrument, so values changed through REST or the front panel show up
here as well.

PV list (prefix omitted, default prefix ``PND:LMD:FG:``):

==============  ======================================================================
``FUNC``        waveform (enum SIN, SQU, RAMP, PULS, NOIS, DC, USER)
``FREQ``        frequency in Hz
``HIGH, LOW``   upper / lower level in V
``AMPL, OFFS``  amplitude (Vpp) / offset in V
``LOAD``        load (enum ``50 Ohm`` / ``High-Z``); ``LOAD_OHM_RBV`` shows other values (0 = High-Z)
``OUTP``        output (enum Off / On)
``PHAS``        start phase in degrees
``RAMP_SYMM``   ramp symmetry in percent
``SQU_DCYC``    square duty cycle in percent
``PULS_WIDT``   pulse width in s; ``PULS_LEAD`` / ``PULS_TRAIL``: rise / fall time in s
``PROFILE``     name of a stored profile (string); ``PROFILE_SEL`` selects from the first 16
``APPLY``       write 1 to apply the profile named in ``PROFILE``
``STATUS``      result of the last operation (text)
``CONNECTED``   1 while the instrument answers
``IDN``         identification string
``TRIGGER``     write 1 to trigger one burst (needs burst on and trigger source bus)
``LOCAL``       write 1 to release the front panel
==============  ======================================================================
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from caproto import ChannelType, SkipWrite
from caproto.server import PVGroup, pvproperty

from .driver import Agilent33250A
from .profile import FUNCS, Profile
from .profiles import ProfileStore

log = logging.getLogger(__name__)

LOADS = ["50 Ohm", "High-Z"]
ENUM_MAX = 16  # EPICS enums hold at most 16 strings of at most 25 characters


def _text(name: str, size: int = 256, read_only: bool = True, value: str = ""):
    return pvproperty(
        value=value, name=name, dtype=ChannelType.CHAR, max_length=size,
        report_as_string=True, read_only=read_only,
    )


def _number(name: str, field: str, units: str, precision: int = 6):
    setpoint = pvproperty(value=0.0, name=name, dtype=float, units=units, precision=precision)

    @setpoint.putter
    async def setpoint(self, instance, value):  # noqa: F811
        return await self._apply(field, float(value))

    readback = pvproperty(
        value=0.0, name=f"{name}_RBV", dtype=float, units=units, precision=precision, read_only=True
    )
    return setpoint, readback


def _enum(name: str, strings: list[str], convert):
    setpoint = pvproperty(value=0, name=name, dtype=ChannelType.ENUM, enum_strings=strings)

    @setpoint.putter
    async def setpoint(self, instance, value):  # noqa: F811
        if self._syncing:
            return value
        label = value if isinstance(value, str) else strings[int(value)]
        return await self._apply(*convert(label))

    readback = pvproperty(
        value=0, name=f"{name}_RBV", dtype=ChannelType.ENUM, enum_strings=strings, read_only=True
    )
    return setpoint, readback


class Fg33250AIOC(PVGroup):
    """The PV database. ``bind`` must be called before the server starts."""

    FREQ, FREQ_RBV = _number("FREQ", "frequency", "Hz")
    HIGH, HIGH_RBV = _number("HIGH", "high", "V", 4)
    LOW, LOW_RBV = _number("LOW", "low", "V", 4)
    AMPL, AMPL_RBV = _number("AMPL", "amplitude", "V", 4)
    OFFS, OFFS_RBV = _number("OFFS", "offset", "V", 4)
    PHAS, PHAS_RBV = _number("PHAS", "phase", "deg", 2)
    RAMP_SYMM, RAMP_SYMM_RBV = _number("RAMP_SYMM", "ramp_symmetry", "%", 2)
    SQU_DCYC, SQU_DCYC_RBV = _number("SQU_DCYC", "square_duty", "%", 2)
    PULS_WIDT, PULS_WIDT_RBV = _number("PULS_WIDT", "pulse_width", "s", 9)
    PULS_LEAD, PULS_LEAD_RBV = _number("PULS_LEAD", "pulse_edge_leading", "s", 9)
    PULS_TRAIL, PULS_TRAIL_RBV = _number("PULS_TRAIL", "pulse_edge_trailing", "s", 9)

    FUNC, FUNC_RBV = _enum("FUNC", list(FUNCS), lambda label: ("func", label))
    LOAD, LOAD_RBV = _enum("LOAD", LOADS, lambda label: ("load", 50.0 if label == "50 Ohm" else "inf"))
    OUTP, OUTP_RBV = _enum("OUTP", ["Off", "On"], lambda label: ("output", label == "On"))
    LOAD_OHM_RBV = pvproperty(value=0.0, name="LOAD_OHM_RBV", dtype=float, units="Ohm", read_only=True)

    PROFILE = _text("PROFILE", 64, read_only=False)
    PROFILE_SEL = pvproperty(value=0, name="PROFILE_SEL", dtype=ChannelType.ENUM, enum_strings=["-"])
    APPLY = pvproperty(value=0, name="APPLY", dtype=ChannelType.ENUM, enum_strings=["Idle", "Apply"])
    LOCAL = pvproperty(value=0, name="LOCAL", dtype=ChannelType.ENUM, enum_strings=["Idle", "Release"])
    TRIGGER = pvproperty(value=0, name="TRIGGER", dtype=ChannelType.ENUM, enum_strings=["Idle", "Trigger"])
    STATUS = _text("STATUS")
    IDN = _text("IDN", 128)
    CONNECTED = pvproperty(
        value=0, name="CONNECTED", dtype=ChannelType.ENUM, enum_strings=["Disconnected", "Connected"], read_only=True
    )

    def bind(self, driver: Agilent33250A, store: ProfileStore) -> "Fg33250AIOC":
        self.driver = driver
        self.store = store
        self._selectable: list[str] = []
        self._syncing = False  # True while sync_loop mirrors instrument state into the PVs
        return self

    # ------------------------------------------------------------------ writes

    async def _set_status(self, text: str) -> None:
        await self.STATUS.write(text[:255])

    async def _apply(self, field: str, value: Any):
        if self._syncing:  # server-side update from sync_loop: do not echo it back to the instrument
            return value
        try:
            result = await self.driver.apply(Profile(**{field: value}), source="epics")
        except Exception as exc:
            await self._set_status(f"ERROR {field}: {exc}")
            raise SkipWrite from exc
        if result.ok:
            await self._set_status(f"OK {field}")
        else:
            problems = result.device_errors + [f"{m['field']}: wanted {m['requested']}, got {m['actual']}" for m in result.mismatches]
            await self._set_status(f"PROBLEM {field}: " + "; ".join(problems))
        # The setpoint is refreshed from the instrument by sync_loop(); keep the written value meanwhile.
        raise SkipWrite

    @PROFILE.putter
    async def PROFILE(self, instance, value):  # noqa: F811
        return value

    @PROFILE_SEL.putter
    async def PROFILE_SEL(self, instance, value):  # noqa: F811
        idx = value if isinstance(value, int) else instance.enum_strings.index(value)
        if 0 <= idx < len(self._selectable):
            await self.PROFILE.write(self._selectable[idx])
        return idx

    @APPLY.putter
    async def APPLY(self, instance, value):  # noqa: F811
        if value not in (1, "Apply"):
            return 0
        name = str(self.PROFILE.value).strip("\x00 ")
        try:
            item = self.store.get(name)
            if item is None:
                await self._set_status(f"ERROR no profile named {name!r}")
                return 0
            result = await self.driver.apply(item.profile(), source=f"epics:{name}")
            if result.ok:
                await self._set_status(f"OK applied {name}")
            else:
                problems = result.device_errors + [m["field"] for m in result.mismatches]
                await self._set_status(f"PROBLEM {name}: " + "; ".join(problems))
        except Exception as exc:
            await self._set_status(f"ERROR {name}: {exc}")
        return 0

    @TRIGGER.putter
    async def TRIGGER(self, instance, value):  # noqa: F811
        if value in (1, "Trigger"):
            try:
                result = await self.driver.trigger()
                await self._set_status("OK burst triggered" if result["ok"] else f"ERROR {result['device_errors']}")
            except Exception as exc:
                await self._set_status(f"ERROR {exc}")
        return 0

    @LOCAL.putter
    async def LOCAL(self, instance, value):  # noqa: F811
        if value in (1, "Release"):
            try:
                await self.driver.go_local()
                await self._set_status("OK front panel released")
            except Exception as exc:
                await self._set_status(f"ERROR {exc}")
        return 0

    # ------------------------------------------------------------------ sync from instrument

    async def refresh_profile_list(self) -> None:
        names = [p.name for p in self.store.list() if len(p.name) <= 25][:ENUM_MAX]
        self._selectable = names
        await self.PROFILE_SEL.write_metadata(enum_strings=names or ["-"])

    async def _push_state(self, snap: dict[str, Any]) -> None:
        self._syncing = True
        try:
            await self._push_state_inner(snap)
        finally:
            self._syncing = False

    async def _push_state_inner(self, snap: dict[str, Any]) -> None:
        s = snap.get("state") or {}
        await self.CONNECTED.write(1 if snap.get("connected") else 0)
        if not s:
            return
        pairs = {
            "FREQ": "frequency", "HIGH": "high", "LOW": "low", "AMPL": "amplitude", "OFFS": "offset",
            "PHAS": "phase", "RAMP_SYMM": "ramp_symmetry", "SQU_DCYC": "square_duty",
            "PULS_WIDT": "pulse_width", "PULS_LEAD": "pulse_edge_leading", "PULS_TRAIL": "pulse_edge_trailing",
        }
        for pv, key in pairs.items():
            value = float(s[key])
            await getattr(self, pv).write(value)
            await getattr(self, f"{pv}_RBV").write(value)
        func = FUNCS.index(s["func"]) if s["func"] in FUNCS else 0
        await self.FUNC.write(func)
        await self.FUNC_RBV.write(func)
        load = 1 if s["load"] == "inf" else 0
        await self.LOAD.write(load)
        await self.LOAD_RBV.write(load)
        await self.LOAD_OHM_RBV.write(0.0 if s["load"] == "inf" else float(s["load"]))
        out = 1 if s["output"] else 0
        await self.OUTP.write(out)
        await self.OUTP_RBV.write(out)

    async def sync_loop(self) -> None:
        """Mirror every state event of the driver into the PVs."""
        await self.IDN.write(self.driver.idn[:127])
        await self.refresh_profile_list()
        await self._push_state(self.driver.snapshot())
        queue = self.driver.hub.subscribe()
        try:
            while True:
                event = await queue.get()
                if event.get("type") == "state":
                    try:
                        await self._push_state(event)
                    except Exception:
                        log.exception("EPICS state update failed")
        finally:
            self.driver.hub.unsubscribe(queue)


def build_ioc(driver: Agilent33250A, store: ProfileStore, prefix: str) -> Fg33250AIOC:
    return Fg33250AIOC(prefix=prefix).bind(driver, store)
