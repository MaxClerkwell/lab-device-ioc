import json

import pytest

from lab_device_server.devices.agilent33250a import cli
from lab_device_server.devices.agilent33250a.config import ConfigError, ServerConfig, load_config


def settings(tmp_path, file_content=None, *argv):
    args = list(argv)
    if file_content is not None:
        path = tmp_path / "c.json"
        path.write_text(json.dumps(file_content))
        args = ["--config", str(path), *args]
    return cli.settings_from(cli.build_parser().parse_args(args))


def test_defaults(tmp_path):
    cfg = settings(tmp_path)
    assert cfg.rest.active and cfg.epics.active and cfg.rest.port == 8000
    assert cfg.epics.prefix == "PND:LMD:FG:" and cfg.rest.token is None and cfg.instrument.voltage_limit == 5.0


def test_file_overrides_defaults(tmp_path):
    cfg = settings(tmp_path, {"rest": {"port": 9000, "token": "abc"}, "epics": {"active": False}})
    assert cfg.rest.port == 9000 and cfg.rest.token == "abc" and cfg.epics.active is False
    assert cfg.rest.active is True  # untouched keys keep their default


def test_cli_overrides_file(tmp_path):
    cfg = settings(tmp_path, {"rest": {"port": 9000}, "epics": {"prefix": "X:"}}, "--http-port", "9100", "--no-rest")
    assert cfg.rest.port == 9100 and cfg.rest.active is False and cfg.epics.prefix == "X:"


def test_cli_flag_not_given_does_not_reset_file_value(tmp_path):
    cfg = settings(tmp_path, {"instrument": {"simulate": True, "keep_remote": True}})
    assert cfg.instrument.simulate is True and cfg.instrument.keep_remote is True


def test_epics_interfaces_repeatable(tmp_path):
    cfg = settings(tmp_path, None, "--epics-interface", "192.168.10.1", "--epics-interface", "127.0.0.1")
    assert cfg.epics.interfaces == ["192.168.10.1", "127.0.0.1"]


def test_unknown_key_rejected(tmp_path):
    with pytest.raises(ConfigError) as e:
        settings(tmp_path, {"rest": {"prot": 8000}})
    assert "prot" in str(e.value)


def test_bad_values_rejected(tmp_path):
    for bad in ({"rest": {"port": 70000}}, {"instrument": {"baud": 1234}}, {"instrument": {"voltage_limit": 50}},
                {"logging": {"level": "loud"}}):
        with pytest.raises(ConfigError):
            settings(tmp_path, bad)


def test_not_json_and_missing_file(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{rest: {active: true}}")
    with pytest.raises(ConfigError) as e:
        load_config(p)
    assert "not valid JSON" in str(e.value)
    with pytest.raises(ConfigError):
        load_config(tmp_path / "missing.json")


EXAMPLES = sorted((__import__("pathlib").Path(__file__).resolve().parents[1] / "examples" / "config").glob("*.json"))


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_example_files_are_valid(path):
    assert isinstance(load_config(path), ServerConfig)


def test_full_example_equals_defaults():
    full = next(p for p in EXAMPLES if p.name == "full.json")
    assert load_config(full) == ServerConfig()


def test_examples_exist():
    assert {p.name for p in EXAMPLES} >= {"full.json", "lab5.json", "simulate.json", "rest-only.json", "epics-only.json"}


def test_comment_keys_are_ignored(tmp_path):
    cfg = settings(tmp_path, {"_about": "x", "rest": {"_note": "y", "port": 9001}})
    assert cfg.rest.port == 9001


def test_token_from_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("LAB_DEVICE_TOKEN", "fromenv")
    assert settings(tmp_path).effective_token() == "fromenv"
    assert settings(tmp_path, {"rest": {"token": "fromfile"}}).effective_token() == "fromfile"
