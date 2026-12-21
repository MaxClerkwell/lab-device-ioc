"""Command line entry point: ``uv run 33250A``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from ...core.hub import Hub
from ...core.runner import serve
from ...core.scpi import ScpiError, ScpiLink, SerialTransport, candidate_ports, find_device, probe_port
from .api import create_app
from .config import APP, BAUDS, KEY, ConfigError, ServerConfig, apply_overrides, config_json, load_config
from .driver import Agilent33250A, Limits
from .profiles import ProfileStore

LAB_HOST = "192.168.10.1"  # lab5 address in the lab network (the second network of lab5 is not served by default)


def _is_33250a(idn: str) -> bool:
    return "33250A" in idn


def resolve_host(requested: str | None) -> str:
    """The HTTP listen address: as requested, else the lab network address if this machine has it."""
    if requested:
        return requested
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((LAB_HOST, 0))
            return LAB_HOST
        except OSError:
            logging.getLogger("33250A").warning(
                "This machine has no address %s; listening on 127.0.0.1 only (use --host to choose)", LAB_HOST
            )
            return "127.0.0.1"


# Command line option -> config key. Only options that are given on the command line override the file.
OPTION_TO_KEY = {
    "port": "instrument.port", "baud": "instrument.baud", "simulate": "instrument.simulate",
    "poll_interval": "instrument.poll_interval", "voltage_limit": "instrument.voltage_limit",
    "keep_remote": "instrument.keep_remote",
    "host": "rest.host", "http_port": "rest.port", "token": "rest.token", "profiles_dir": "rest.profiles_dir",
    "prefix": "epics.prefix", "epics_interface": "epics.interfaces", "epics_port": "epics.port",
    "log_level": "logging.level",
}


def build_parser() -> argparse.ArgumentParser:
    S = argparse.SUPPRESS  # an option that is not given stays out of the namespace, so the config file wins
    p = argparse.ArgumentParser(
        prog="33250A",
        description=(
            "Server for an Agilent/Keysight 33250A function generator on a serial port. "
            "Offers REST (docs at /docs), a WebSocket (/ws) and EPICS Channel Access. "
            "Settings come from built-in defaults, then the JSON file given with --config, "
            "then the options below (highest priority)."
        ),
    )
    p.add_argument("--config", type=Path, metavar="FILE", help="JSON configuration file (examples in examples/config/)")
    p.add_argument("--print-config", action="store_true", help="print the effective configuration as JSON and exit")
    p.add_argument("--list-ports", action="store_true", help="list candidate serial ports and exit")

    s = p.add_argument_group("instrument (config section \"instrument\")")
    s.add_argument("--port", metavar="DEVICE", default=S, help="serial port, e.g. /dev/ttyS0 or /dev/ttyUSB0. "
                   "Default: search all serial ports for a 33250A")
    s.add_argument("--baud", type=int, choices=BAUDS, default=S, help="baud rate. Default: try all (8N1)")
    s.add_argument("--simulate", action="store_true", default=S, help="use a built-in simulated instrument")
    s.add_argument("--poll-interval", type=float, metavar="SEC", default=S,
                   help="how often the instrument state is re-read (default: 1.0)")
    s.add_argument("--voltage-limit", type=float, metavar="VOLT", default=S,
                   help="refuse high/low/offset above this magnitude (default: 5.0)")
    s.add_argument("--keep-remote", action="store_true", default=S,
                   help="do not release the front panel (SYST:LOC) when the server exits")

    h = p.add_argument_group("REST + WebSocket (config section \"rest\")")
    h.add_argument("--no-rest", action="store_true", default=S, help="do not serve REST/WebSocket (rest.active = false)")
    h.add_argument("--host", default=S,
                   help=f"address to listen on (default: {LAB_HOST}, the lab network address of lab5; falls back "
                        "to 127.0.0.1 on machines without it). 0.0.0.0 = all networks, 127.0.0.1 = this machine only")
    h.add_argument("--http-port", type=int, default=S, help="TCP port (default: 8000)")
    h.add_argument("--token", default=S,
                   help="require this bearer token for changing requests (default: none, then env LAB_DEVICE_TOKEN)")
    h.add_argument("--profiles-dir", type=Path, default=S,
                   help="where user profiles are stored (default: ~/.local/share/lab-device-server/33250A/profiles)")

    e = p.add_argument_group("EPICS (config section \"epics\")")
    e.add_argument("--no-epics", action="store_true", default=S, help="do not start the Channel Access server (epics.active = false)")
    e.add_argument("--prefix", default=S, help="PV name prefix (default: PND:LMD:FG:)")
    e.add_argument("--epics-interface", action="append", metavar="ADDR", default=S,
                   help="local address the Channel Access server binds to; repeatable (default: all interfaces)")
    e.add_argument("--epics-port", type=int, default=S, help="Channel Access port (default: 5064)")

    p.add_argument("--log-level", default=S, choices=["debug", "info", "warning", "error"],
                   help="log verbosity (default: info)")
    return p


def settings_from(args: argparse.Namespace) -> ServerConfig:
    """Config file first, then the command line options on top."""
    cfg = load_config(args.config)
    given = vars(args)
    overrides = {OPTION_TO_KEY[k]: v for k, v in given.items() if k in OPTION_TO_KEY}
    if given.get("no_rest"):
        overrides["rest.active"] = False
    if given.get("no_epics"):
        overrides["epics.active"] = False
    return apply_overrides(cfg, overrides) if overrides else cfg


async def open_instrument(cfg: ServerConfig) -> tuple[ScpiLink, str]:
    """Open the serial link, either as configured or by searching."""
    bauds = [cfg.instrument.baud] if cfg.instrument.baud else list(BAUDS)
    wake = ("SYST:REM",)
    if cfg.instrument.port:
        hit = await probe_port(cfg.instrument.port, bauds, _is_33250a, wake_commands=wake)
        if not hit:
            raise ScpiError(f"No 33250A answered on {cfg.instrument.port} (tried {', '.join(map(str, bauds))} baud, 8N1). "
                            "Check cable (null modem), RS-232 setting and baud rate at the instrument.")
    else:
        hit = await find_device(APP, KEY, bauds, _is_33250a, wake_commands=wake)
        if not hit:
            ports = ", ".join(candidate_ports()) or "none found"
            raise ScpiError(f"No 33250A found. Serial ports checked: {ports}. "
                            "Use --port to name one explicitly, or --simulate to try the server without hardware.")
    transport = SerialTransport(hit.port, hit.baud, timeout=1.0)
    return ScpiLink(transport, timeout=2.0), transport.description


async def amain(cfg: ServerConfig) -> int:
    log = logging.getLogger("33250A")
    hub = Hub()
    reconnect = None
    if cfg.instrument.simulate:
        from .simulator import SimulatedTransport

        transport = SimulatedTransport()
        link, description = ScpiLink(transport, timeout=1.0), transport.description
    else:
        try:
            link, description = await open_instrument(cfg)
        except ScpiError as exc:
            log.error("%s", exc)
            return 2

        async def reconnect() -> ScpiLink:  # noqa: F811
            new_link, _ = await open_instrument(cfg)
            return new_link

    driver = Agilent33250A(
        link, hub=hub, limits=Limits(cfg.instrument.voltage_limit), poll_interval=cfg.instrument.poll_interval,
        reconnect=reconnect, port_description=description, go_local_on_exit=not cfg.instrument.keep_remote,
    )
    try:
        await driver.start()
    except ScpiError as exc:
        log.error("Instrument at %s did not respond as expected: %s", description, exc)
        return 2
    log.info("Connected: %s (%s)", driver.idn, description)

    store = ProfileStore(cfg.effective_profiles_dir())
    pvdb, background, ioc = None, [], None
    if cfg.epics.active:
        from .ioc import build_ioc

        if cfg.epics.port:
            os.environ["EPICS_CA_SERVER_PORT"] = str(cfg.epics.port)
        ioc = build_ioc(driver, store, cfg.epics.prefix)
        pvdb = ioc.pvdb
        background.append(ioc.sync_loop())
        where = ", ".join(cfg.epics.interfaces) if cfg.epics.interfaces else "all interfaces"
        log.info("EPICS PVs: %s*  (Channel Access on %s)", cfg.epics.prefix, where)
    else:
        log.info("EPICS is switched off")

    app, host = None, ""
    if cfg.rest.active:
        host, token = resolve_host(cfg.rest.host), cfg.effective_token()
        app = create_app(
            driver, store, token=token,
            on_profile_list_changed=(lambda: asyncio.ensure_future(ioc.refresh_profile_list())) if ioc else None,
        )
        shown = "localhost" if host in ("0.0.0.0", "::") else host
        log.info("REST docs: http://%s:%d/docs   live page: http://%s:%d/", shown, cfg.rest.port, shown, cfg.rest.port)
        if token:
            log.info("Changing requests require the API token")
        elif host not in ("127.0.0.1", "localhost", "::1"):
            log.info("No token set: anyone who can reach %s:%d may change the generator (set a token to restrict)",
                     host, cfg.rest.port)
    else:
        log.info("REST/WebSocket is switched off")

    if app is None and pvdb is None:
        log.error("Both rest and epics are switched off; nothing to serve")
        await driver.stop()
        return 2
    try:
        await serve(app, host, cfg.rest.port, epics_pvdb=pvdb, epics_interfaces=cfg.epics.interfaces,
                    background=background, log_level=cfg.logging.level)
    finally:
        await driver.stop()
    return 0


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        cfg = settings_from(args)
    except ConfigError as exc:
        print(f"33250A: {exc}", file=sys.stderr)
        sys.exit(2)
    if args.print_config:
        print(config_json(cfg), end="")
        return
    logging.basicConfig(level=cfg.logging.level.upper(), format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    if args.list_ports:
        for port in candidate_ports():
            print(port)
        return
    try:
        code = asyncio.run(amain(cfg))
    except KeyboardInterrupt:
        code = 0
    sys.exit(code)


if __name__ == "__main__":
    main()
