import pytest

from lab_device_server.core.units import parse_quantity
from lab_device_server.devices.agilent33250a.profiles import ProfileError, parse_profile


@pytest.mark.parametrize("text,unit,expected", [
    ("500 mV", "V", 0.5), ("1 us", "s", 1e-6), ("1µs", "s", 1e-6), ("10 kHz", "Hz", 1e4),
    ("5ns", "s", 5e-9), (2, "V", 2.0), ("0.25", "V", 0.25), ("-0.3 V", "V", -0.3),
])
def test_quantity(text, unit, expected):
    assert parse_quantity(text, unit) == pytest.approx(expected)


@pytest.mark.parametrize("text,unit", [("5 A", "V"), ("abc", "V"), (True, "V")])
def test_quantity_rejects(text, unit):
    with pytest.raises(ValueError):
        parse_quantity(text, unit)


def test_profile_aliases_and_load():
    p = parse_profile("func: pulse\nload: 50 ohm\nfrequency: 1 MHz\npulse_width: 100 ns\n")
    assert p.func == "PULS" and p.load == 50.0 and p.pulse_width == pytest.approx(1e-7)
    assert parse_profile("load: High-Z\n").load == "inf"


def test_profile_errors_are_readable():
    with pytest.raises(ProfileError) as e:
        parse_profile("frequency: 100 MHz\nfunc: SIN\n")
    assert "maximum" in str(e.value)
    with pytest.raises(ProfileError):
        parse_profile("- a\n- list\n")


def test_resolve_host(monkeypatch):
    from lab_device_server.devices.agilent33250a import cli

    assert cli.resolve_host("0.0.0.0") == "0.0.0.0"
    assert cli.resolve_host("127.0.0.1") == "127.0.0.1"
    monkeypatch.setattr(cli, "LAB_HOST", "203.0.113.7")  # an address no machine here owns
    assert cli.resolve_host(None) == "127.0.0.1"
