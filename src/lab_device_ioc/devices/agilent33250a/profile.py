"""Profile model of the 33250A: a (partial) description of the instrument state.

Every field is optional. Whatever is missing stays unchanged on the instrument, so a
profile can describe a complete state or change a single setting. Numbers are in base
units (V, s, Hz) or text with a unit ("500 mV", "1 us").
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from ...core.units import parse_quantity

FUNCS = ("SIN", "SQU", "RAMP", "PULS", "NOIS", "DC", "USER")
Func = Literal["SIN", "SQU", "RAMP", "PULS", "NOIS", "DC", "USER"]

_FUNC_ALIASES = {
    "SIN": "SIN", "SINE": "SIN", "SINUS": "SIN",
    "SQU": "SQU", "SQUARE": "SQU", "RECHTECK": "SQU",
    "RAMP": "RAMP", "RAMPE": "RAMP", "TRIANGLE": "RAMP", "DREIECK": "RAMP",
    "PULS": "PULS", "PULSE": "PULS",
    "NOIS": "NOIS", "NOISE": "NOIS", "RAUSCHEN": "NOIS",
    "DC": "DC",
    "USER": "USER", "ARB": "USER", "ARBITRARY": "USER",
}

#: Maximum frequency per waveform according to the data sheet (Hz).
MAX_FREQUENCY = {"SIN": 80e6, "SQU": 80e6, "RAMP": 1e6, "PULS": 50e6, "USER": 25e6, "NOIS": 80e6, "DC": 80e6}
MIN_FREQUENCY = 1e-6


def _q(unit: str, field: str):
    return BeforeValidator(lambda v: None if v is None else parse_quantity(v, unit, field))


Volt = Annotated[Optional[float], _q("V", "voltage")]
Second = Annotated[Optional[float], _q("s", "time")]
Hertz = Annotated[Optional[float], _q("Hz", "frequency")]


def _norm_func(v: Any) -> Any:
    if v is None:
        return None
    key = str(v).strip().upper()
    if key not in _FUNC_ALIASES:
        raise ValueError(
            f"unknown waveform {v!r}; allowed: SIN, SQU, RAMP, PULS, NOIS, DC, USER "
            "(or sine, square, ramp, pulse, noise, dc, arb)"
        )
    return _FUNC_ALIASES[key]


_TRIG_ALIASES = {
    "IMM": "imm", "IMMEDIATE": "imm", "INTERNAL": "imm", "INT": "imm",
    "BUS": "bus", "MANUAL": "bus", "SOFTWARE": "bus", "KEY": "bus",
    "EXT": "ext", "EXTERNAL": "ext",
}


def _norm_trigger(v: Any) -> Any:
    if v is None:
        return None
    key = str(v).strip().upper()
    if key not in _TRIG_ALIASES:
        raise ValueError(f"unknown trigger source {v!r}; allowed: imm, bus, ext (or internal, manual, external)")
    return _TRIG_ALIASES[key]


def _norm_load(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, bool):
        raise ValueError("load must be a number in ohms or 'inf'")
    if isinstance(v, str):
        s = v.strip().lower().replace(" ", "")
        if s in ("inf", "infinity", "highz", "high-z", "hiz"):
            return "inf"
        for suffix in ("ohm", "Ω".lower()):
            if s.endswith(suffix):
                s = s[: -len(suffix)]
        try:
            return float(s)
        except ValueError:
            raise ValueError(f"cannot read load {v!r}; expected e.g. 50, '50 ohm' or 'inf'")
    return float(v)


class Profile(BaseModel):
    """Desired state of the function generator (all fields optional)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: Optional[str] = Field(
        None, max_length=64,
        description="Free-form profile name (display only, never sent to the instrument).",
    )
    description: Optional[str] = Field(
        None, max_length=2000,
        description="Free text: what the profile is for and under which conditions it is meant to be used.",
    )

    func: Annotated[Optional[Func], BeforeValidator(_norm_func)] = Field(
        None,
        description=(
            "Waveform: `SIN` sine, `SQU` square, `RAMP` ramp/triangle, `PULS` pulse, `NOIS` noise, "
            "`DC` constant voltage, `USER` arbitrary waveform. The long names `sine`, `square`, "
            "`ramp`, `pulse`, `noise`, `dc`, `arb` are accepted as well."
        ),
    )
    frequency: Hertz = Field(
        None,
        description=(
            "Frequency. A number in Hz or text like `10 kHz`. Limits per waveform: sine/square up "
            "to 80 MHz, pulse up to 50 MHz, arbitrary up to 25 MHz, ramp up to 1 MHz; lower limit 1 µHz."
        ),
    )

    high: Volt = Field(None, description="Upper level in V. Not to be combined with `amplitude`/`offset`.")
    low: Volt = Field(None, description="Lower level in V. Not to be combined with `amplitude`/`offset`.")
    amplitude: Volt = Field(
        None, description="Peak-to-peak voltage in V (Vpp). Not to be combined with `high`/`low`.",
    )
    offset: Volt = Field(
        None,
        description=(
            "DC component in V (the midpoint between `high` and `low`). With `func: DC` this is the "
            "output voltage itself. Not to be combined with `high`/`low`."
        ),
    )
    load: Annotated[Optional[Union[float, Literal["inf"]]], BeforeValidator(_norm_load)] = Field(
        None,
        description=(
            "Assumed load impedance in ohms (1 to 10000) or `inf` for high impedance. **The generator "
            "scales its displayed levels to this load.** With `load: 50` and a high-impedance input "
            "connected, twice the programmed voltage appears at the output."
        ),
    )
    output: Optional[bool] = Field(
        None,
        description=(
            "Switch the output on or off. **If the field is missing, the output is left as it is.** "
            "A profile can therefore never switch a signal onto the setup by accident."
        ),
    )
    phase: Optional[float] = Field(None, ge=-360, le=360, description="Start phase in degrees (not for noise/DC).")

    ramp_symmetry: Optional[float] = Field(
        None, ge=0, le=100,
        description=(
            "Ramp: share of the period in which the voltage **rises**, in percent. `100` rising "
            "sawtooth, `50` triangle, `0` falling sawtooth (jump back at the end of the period)."
        ),
    )
    square_duty: Optional[float] = Field(
        None, ge=20, le=80, description="Square: duty cycle (share of the period at `high`) in percent, 20 to 80."
    )
    pulse_width: Second = Field(None, description="Pulse: width (between 50 % points) in s or text like `100 ns`.")
    pulse_edge_leading: Second = Field(None, description="Pulse: rise time (10 % to 90 %), at least 5 ns.")
    pulse_edge_trailing: Second = Field(None, description="Pulse: fall time (90 % to 10 %), at least 5 ns.")
    pulse_edge: Second = Field(
        None,
        description="Pulse: shorthand that sets rise and fall time to the same value (not with the individual values).",
    )

    burst: Optional[bool] = Field(
        None,
        description=(
            "Burst mode on or off. In burst mode the generator outputs `burst_cycles` periods of the "
            "waveform per trigger and then stays at the start level."
        ),
    )
    burst_cycles: Optional[int] = Field(None, ge=1, le=50000, description="Burst: number of periods per trigger (1 to 50000).")
    burst_trigger: Annotated[Optional[Literal["imm", "bus", "ext"]], BeforeValidator(_norm_trigger)] = Field(
        None,
        description=(
            "Burst: trigger source. `imm` triggers by itself every `burst_period`, `bus` waits for a "
            "software trigger (`POST /trigger`, EPICS `TRIGGER`, or the front panel *Trigger* key), `ext` "
            "waits for a pulse on the rear external trigger input."
        ),
    )
    burst_period: Second = Field(
        None,
        description="Burst: time between burst starts with `burst_trigger: imm`. Must be at least `burst_cycles / frequency`.",
    )

    @model_validator(mode="after")
    def _consistency(self) -> "Profile":
        if (self.high is not None or self.low is not None) and (
            self.amplitude is not None or self.offset is not None
        ):
            raise ValueError("give levels either as `high`/`low` or as `amplitude`/`offset`, not both")
        if self.pulse_edge is not None and (
            self.pulse_edge_leading is not None or self.pulse_edge_trailing is not None
        ):
            raise ValueError("do not combine `pulse_edge` with `pulse_edge_leading`/`pulse_edge_trailing`")
        if self.amplitude is not None and self.amplitude < 0:
            raise ValueError("`amplitude` must be >= 0")
        if self.high is not None and self.low is not None and self.high <= self.low:
            raise ValueError("`high` must be greater than `low`")
        if self.func == "DC" and (self.high is not None or self.low is not None or self.amplitude is not None):
            raise ValueError("with `func: DC` give only `offset` (the constant voltage)")
        if self.load is not None and self.load != "inf" and not (1 <= self.load <= 10000):
            raise ValueError("`load` must be between 1 and 10000 ohms, or `inf`")
        if self.frequency is not None:
            if self.frequency < MIN_FREQUENCY:
                raise ValueError("`frequency` must be at least 1 µHz")
            if self.func is not None and self.frequency > MAX_FREQUENCY[self.func]:
                raise ValueError(
                    f"`frequency` {self.frequency:g} Hz exceeds the maximum for {self.func} "
                    f"({MAX_FREQUENCY[self.func]:g} Hz)"
                )
        for fld in ("pulse_width", "pulse_edge_leading", "pulse_edge_trailing", "pulse_edge", "burst_period"):
            v = getattr(self, fld)
            if v is not None and v <= 0:
                raise ValueError(f"`{fld}` must be > 0")
        return self

    def settings(self) -> dict[str, Any]:
        """Only the settings that are set (without name and description)."""
        return self.model_dump(exclude_none=True, exclude={"name", "description"})
