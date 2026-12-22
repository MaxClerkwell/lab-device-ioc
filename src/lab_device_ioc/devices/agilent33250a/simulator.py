"""In-memory simulation of the 33250A for tests and demos (``33250A --simulate``).

It implements exactly the SCPI subset used by the driver, including the instrument's
"settings conflict" error (-221) when ``high`` would not be above ``low``.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from ...core.scpi import Transport


class SimulatedTransport(Transport):
    description = "simulated 33250A (no hardware)"

    def __init__(self) -> None:
        self._out: asyncio.Queue[str] = asyncio.Queue()
        self.remote = False
        self.errors: list[str] = []
        self.log: list[str] = []
        self.s = {
            "FUNC": "SIN", "FREQ": 1000.0, "VOLT:HIGH": 0.05, "VOLT:LOW": -0.05, "OUTP": 0,
            "OUTP:LOAD": 50.0, "PHAS": 0.0, "FUNC:RAMP:SYMM": 100.0, "FUNC:SQU:DCYC": 50.0,
            "PULS:WIDT": 1e-4, "PULS:TRAN:LEAD": 5e-9, "PULS:TRAN:TRA": 5e-9,
            "BURS:STAT": 0, "BURS:NCYC": 1.0, "TRIG:SOUR": "IMM", "BURS:INT:PER": 0.01, "BURS:MODE": "TRIG",
        }
        self.triggers = 0

    async def send(self, line: str) -> None:
        self.log.append(line)
        for cmd in (c.strip() for c in line.split(";")):
            self._handle(cmd)

    async def readline(self, timeout: float) -> Optional[str]:
        try:
            return await asyncio.wait_for(self._out.get(), timeout)
        except asyncio.TimeoutError:
            return None

    async def flush_input(self) -> None:
        while not self._out.empty():
            self._out.get_nowait()

    # ------------------------------------------------------------------ SCPI

    def _reply(self, text: str) -> None:
        self._out.put_nowait(text)

    def _err(self, code: int, msg: str) -> None:
        self.errors.append(f'{code},"{msg}"')

    def _handle(self, cmd: str) -> None:
        up = cmd.upper()
        if up == "*IDN?":
            return self._reply("Agilent Technologies,33250A,SIM0001,1.03-1.01-1.00-03-1")
        if up == "*OPC?":
            return self._reply("1")
        if up == "*CLS":
            self.errors.clear()
            return
        if up == "*TRG":
            if self.s["BURS:STAT"] and self.s["TRIG:SOUR"] == "BUS":
                self.triggers += 1
            else:
                self._err(-211, "Trigger ignored")
            return
        if up == "SYST:REM":
            self.remote = True
            return
        if up == "SYST:LOC":
            self.remote = False
            return
        if up == "SYST:ERR?":
            return self._reply(self.errors.pop(0) if self.errors else '+0,"No error"')
        if up.endswith("?"):
            return self._query(up[:-1])
        self._set(up)

    def _query(self, key: str) -> None:
        if key == "VOLT:OFFS":
            return self._reply(f"{(self.s['VOLT:HIGH'] + self.s['VOLT:LOW']) / 2:+.13E}")
        if key not in self.s:
            self._err(-113, "Undefined header")
            return
        v = self.s[key]
        if key in ("FUNC", "TRIG:SOUR", "BURS:MODE"):
            return self._reply(v)
        if key in ("OUTP", "BURS:STAT"):
            return self._reply(str(v))
        if key == "OUTP:LOAD" and v == float("inf"):
            return self._reply("+9.9E+37")
        self._reply(f"{v:+.13E}")

    def _set(self, up: str) -> None:
        key, _, arg = up.partition(" ")
        if key not in self.s and key != "VOLT:OFFS":
            self._err(-113, "Undefined header")
            return
        if key == "FUNC":
            if arg not in ("SIN", "SQU", "RAMP", "PULS", "NOIS", "DC", "USER"):
                return self._err(-224, "Illegal parameter value")
            self.s[key] = arg
            return
        if key in ("OUTP", "BURS:STAT"):
            self.s[key] = 1 if arg == "ON" else 0
            return
        if key == "TRIG:SOUR":
            if arg not in ("IMM", "EXT", "BUS"):
                return self._err(-224, "Illegal parameter value")
            self.s[key] = arg
            return
        if key == "BURS:MODE":
            self.s[key] = arg
            return
        if key == "OUTP:LOAD":
            self.s[key] = float("inf") if arg == "INF" else float(arg)
            return
        value = float(arg)
        if key == "VOLT:OFFS":
            span = self.s["VOLT:HIGH"] - self.s["VOLT:LOW"]
            self.s["VOLT:HIGH"], self.s["VOLT:LOW"] = value + span / 2, value - span / 2
            return
        if key == "VOLT:HIGH" and value <= self.s["VOLT:LOW"]:
            return self._err(-221, "Settings conflict; high level must exceed low level")
        if key == "VOLT:LOW" and value >= self.s["VOLT:HIGH"]:
            return self._err(-221, "Settings conflict; low level must be below high level")
        if key in ("BURS:NCYC", "BURS:INT:PER", "FREQ") and self.s["BURS:STAT"] and self.s["TRIG:SOUR"] == "IMM":
            n = value if key == "BURS:NCYC" else self.s["BURS:NCYC"]
            f = value if key == "FREQ" else self.s["FREQ"]
            per = value if key == "BURS:INT:PER" else self.s["BURS:INT:PER"]
            if n / f > per:
                self.s["BURS:INT:PER"] = n / f
                if key != "BURS:INT:PER":
                    self._err(-221, "Settings conflict; burst period increased to fit entire burst")
                    self.s[key] = value
                    return
                return self._err(-221, "Settings conflict; burst period increased to fit entire burst")
        if key == "PULS:WIDT" and value > 1.0 / self.s["FREQ"]:
            return self._err(-221, "Settings conflict; pulse width exceeds period")
        self.s[key] = value
