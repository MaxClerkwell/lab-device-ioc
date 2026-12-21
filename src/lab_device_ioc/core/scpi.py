"""SCPI communication over serial ports, plus port discovery.

Nothing in here knows a specific instrument. A device driver is handed a
``ScpiLink`` and sends commands through it. For tests and demos there is a
transport that needs no hardware (see ``devices/.../simulator.py``).
"""

from __future__ import annotations

import asyncio
import glob
import json
import logging
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

log = logging.getLogger(__name__)


class ScpiError(Exception):
    """Communication error (timeout, port gone) or an error reported by the instrument."""


class Transport(ABC):
    """Line-oriented transport. ``send`` appends the terminator itself."""

    description = "transport"

    @abstractmethod
    async def send(self, line: str) -> None: ...

    @abstractmethod
    async def readline(self, timeout: float) -> Optional[str]:
        """One reply line without terminator, or ``None`` on timeout."""

    async def flush_input(self) -> None:
        return None

    async def close(self) -> None:
        return None


class SerialTransport(Transport):
    def __init__(self, port: str, baud: int, timeout: float = 1.0):
        import serial  # imported here so tests without hardware do not depend on it

        self.port = port
        self.baud = baud
        self.description = f"{port} @ {baud} Baud 8N1"
        # No flow control: the 33250A answers reliably this way (verified on the instrument).
        self._ser = serial.Serial(
            port=port,
            baudrate=baud,
            bytesize=8,
            parity="N",
            stopbits=1,
            timeout=timeout,
            write_timeout=timeout,
            xonxoff=False,
            rtscts=False,
            dsrdtr=False,
        )

    async def send(self, line: str) -> None:
        def _w() -> None:
            self._ser.write((line + "\n").encode("ascii"))
            self._ser.flush()

        try:
            await asyncio.to_thread(_w)
        except Exception as exc:  # serial.SerialException, OSError
            raise ScpiError(f"Writing to {self.port} failed: {exc}") from exc

    async def readline(self, timeout: float) -> Optional[str]:
        def _r() -> Optional[str]:
            self._ser.timeout = timeout
            raw = self._ser.readline()
            if not raw:
                return None
            return raw.decode("ascii", "replace").strip()

        try:
            return await asyncio.to_thread(_r)
        except Exception as exc:
            raise ScpiError(f"Reading from {self.port} failed: {exc}") from exc

    async def flush_input(self) -> None:
        await asyncio.to_thread(self._ser.reset_input_buffer)

    async def close(self) -> None:
        await asyncio.to_thread(self._ser.close)


class ScpiLink:
    """Simple write/query API on top of a ``Transport``.

    The link is deliberately *not* thread- or task-safe. The device driver
    serialises all access with its own lock so that related command sequences
    cannot be interleaved with others.
    """

    def __init__(self, transport: Transport, timeout: float = 2.0):
        self.transport = transport
        self.timeout = timeout
        self.trace: Optional[Callable[[str], None]] = None

    def _trace(self, text: str) -> None:
        if self.trace:
            self.trace(text)
        log.debug(text)

    async def write(self, cmd: str, sync: bool = True) -> None:
        """Send a command. With ``sync``, ``*OPC?`` waits until execution has finished."""
        self._trace(f">> {cmd}")
        await self.transport.send(cmd)
        if sync:
            reply = await self.query("*OPC?")
            if reply != "1":
                raise ScpiError(f"Unexpected reply to *OPC? after {cmd!r}: {reply!r}")

    async def query(self, cmd: str) -> str:
        self._trace(f">> {cmd}")
        await self.transport.send(cmd)
        reply = await self.transport.readline(self.timeout)
        if reply is None:
            raise ScpiError(f"No reply to {cmd!r} (timeout {self.timeout} s)")
        self._trace(f"<< {reply}")
        return reply

    async def query_float(self, cmd: str) -> float:
        return float(await self.query(cmd))

    async def close(self) -> None:
        await self.transport.close()


# --------------------------------------------------------------------------- #
# Port discovery
# --------------------------------------------------------------------------- #


@dataclass
class ProbeResult:
    port: str
    baud: int
    idn: str


def candidate_ports() -> list[str]:
    """All serial interfaces that might have an instrument attached (USB first)."""
    found: list[str] = []
    for pattern in ("/dev/serial/by-id/*", "/dev/ttyUSB*", "/dev/ttyACM*", "/dev/ttyS*"):
        for path in sorted(glob.glob(pattern)):
            real = os.path.realpath(path)
            if real not in found:
                found.append(real)
    return found


def _cache_file(app: str, key: str) -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / app / f"{key}.json"


def load_cached_port(app: str, key: str) -> Optional[ProbeResult]:
    try:
        data = json.loads(_cache_file(app, key).read_text())
        return ProbeResult(data["port"], int(data["baud"]), data.get("idn", ""))
    except Exception:
        return None


def save_cached_port(app: str, key: str, result: ProbeResult) -> None:
    try:
        path = _cache_file(app, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result.__dict__))
    except OSError as exc:
        log.warning("Port cache not writable: %s", exc)


async def probe_port(
    port: str,
    bauds: Iterable[int],
    idn_matches: Callable[[str], bool],
    timeout: float = 1.0,
    wake_commands: tuple[str, ...] = (),
) -> Optional[ProbeResult]:
    """Ask ``*IDN?`` on one port at several baud rates.

    ``wake_commands`` are only sent if the first query gets no answer (for example
    ``SYST:REM``, which some instruments require over RS-232). This avoids locking
    the front panel needlessly.
    """
    for baud in bauds:
        try:
            transport = SerialTransport(port, baud, timeout=timeout)
        except Exception as exc:
            log.debug("Cannot open port %s: %s", port, exc)
            return None
        try:
            for attempt in range(2):
                await transport.flush_input()
                if attempt == 1:
                    if not wake_commands:
                        break
                    for cmd in wake_commands:
                        await transport.send(cmd)
                        await asyncio.sleep(0.2)
                await transport.send("*IDN?")
                reply = await transport.readline(timeout)
                if reply and idn_matches(reply):
                    return ProbeResult(port, baud, reply)
        except ScpiError:
            pass
        finally:
            await transport.close()
    return None


async def find_device(
    app: str,
    key: str,
    bauds: Iterable[int],
    idn_matches: Callable[[str], bool],
    timeout: float = 1.0,
    wake_commands: tuple[str, ...] = (),
    ports: Optional[list[str]] = None,
) -> Optional[ProbeResult]:
    """Find the instrument: the last successful port first, then all others."""
    bauds = list(bauds)
    cached = load_cached_port(app, key)
    if cached and os.path.exists(cached.port):
        hit = await probe_port(
            cached.port, [cached.baud] + [b for b in bauds if b != cached.baud],
            idn_matches, timeout, wake_commands,
        )
        if hit:
            return hit
    for port in ports if ports is not None else candidate_ports():
        if cached and port == cached.port:
            continue
        log.info("Probing %s ...", port)
        hit = await probe_port(port, bauds, idn_matches, timeout, wake_commands)
        if hit:
            save_cached_port(app, key, hit)
            return hit
    return None
