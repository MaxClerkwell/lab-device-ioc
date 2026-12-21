import json

RAMP = """
func: RAMP
ramp_symmetry: 0
frequency: 1 Hz
high: 0 V
low: -500 mV
load: 50
"""


async def test_state_and_device(client):
    r = await client.get("/state")
    assert r.status_code == 200
    body = r.json()
    assert body["connected"] is True and body["state"]["func"] == "SIN"
    assert (await client.get("/device")).json()["idn"].startswith("Agilent Technologies,33250A")
    assert (await client.get("/health")).json()["status"] == "ok"


async def test_apply_yaml_ramp(client, sim):
    r = await client.post("/apply", content=RAMP, headers={"Content-Type": "application/x-yaml"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True, body
    s = body["state"]
    assert s["func"] == "RAMP" and s["ramp_symmetry"] == 0 and s["frequency"] == 1.0
    assert s["high"] == 0.0 and s["low"] == -0.5 and s["load"] == 50.0
    assert not sim.errors
    assert s["output"] is False  # a profile without `output` must never switch the output


async def test_apply_json_same_as_yaml(client):
    r = await client.post("/apply", json={"func": "square", "frequency": "2 kHz", "high": "1 V", "low": 0})
    assert r.status_code == 200 and r.json()["state"]["func"] == "SQU"
    assert r.json()["state"]["frequency"] == 2000.0


async def test_dry_run_sends_nothing(client, sim):
    before = len(sim.log)
    r = await client.post("/apply?dry_run=true", content=RAMP)
    assert r.status_code == 200
    body = r.json()
    assert body["dry_run"] is True and "FUNC RAMP" in body["commands"]
    assert len(sim.log) == before


async def test_invalid_profile_rejected_whole(client, sim):
    r = await client.post("/apply", content="func: RAMP\nhigh: 1 V\namplitude: 1 V\n")
    assert r.status_code == 422
    r = await client.post("/apply", content="frequency: fast\n")
    assert r.status_code == 422
    r = await client.post("/apply", content="bogus: 1\n")
    assert r.status_code == 422


async def test_voltage_limit(client):
    r = await client.post("/apply", content="high: 6 V\nlow: 0 V\n")
    assert r.status_code == 422 and "limit" in json.dumps(r.json())


async def test_level_order_avoids_conflict(client, sim):
    # moving the whole window downwards needs `low` before `high` (would give -221 otherwise)
    await client.post("/apply", content="high: 1 V\nlow: 0.5 V\n")
    r = await client.post("/apply", content="high: -0.5 V\nlow: -1 V\n")
    assert r.json()["ok"] is True and not sim.errors


async def test_load_change_switches_output_off_and_on(client):
    await client.post("/apply", content="load: 50\noutput: true\n")
    r = await client.post("/apply?dry_run=true", content="load: inf\n")
    cmds = r.json()["commands"]
    assert cmds[0] == "OUTP OFF" and cmds[-1] == "OUTP ON" and "OUTP:LOAD INF" in cmds


async def test_output_endpoint(client):
    r = await client.put("/output", json={"enabled": True})
    assert r.status_code == 200 and r.json()["state"]["output"] is True


async def test_profiles_builtin_and_user(client):
    names = {p["name"]: p for p in (await client.get("/profiles")).json()}
    assert "ramp_down_500mV" in names and names["ramp_down_500mV"]["source"] == "builtin"
    assert (await client.get("/profiles/ramp_down_500mV")).text.startswith("# Falling ramp")
    r = await client.put("/profiles/mine", content="func: SIN\nfrequency: 5 kHz\n")
    assert r.status_code == 200 and r.json()["source"] == "user"
    r = await client.post("/profiles/mine/apply")
    assert r.json()["state"]["frequency"] == 5000.0
    assert (await client.delete("/profiles/mine")).status_code == 204
    assert (await client.delete("/profiles/mine")).status_code == 404
    assert (await client.get("/profiles/nope")).status_code == 404
    assert (await client.put("/profiles/..%2Fetc", content="func: SIN\n")).status_code in (404, 422)
    assert (await client.put("/profiles/bad", content="func: nonsense\n")).status_code == 422


async def test_all_builtin_examples_apply(client):
    for p in (await client.get("/profiles")).json():
        r = await client.post(f"/profiles/{p['name']}/apply")
        assert r.status_code == 200, (p["name"], r.text)
        assert r.json()["ok"], (p["name"], r.json())


async def test_openapi_documents_examples(client):
    spec = (await client.get("/openapi.json")).json()
    body = spec["paths"]["/apply"]["post"]["requestBody"]["content"]
    assert "ramp_down_500mV" in body["application/x-yaml"]["examples"]
    assert "ramp_down_500mV" in body["application/json"]["examples"]
    assert "profile" in (await client.get("/schema/profile")).json()["title"].lower()
    assert (await client.get("/docs")).status_code == 200
    assert len(spec["info"]["description"]) > 3000


async def test_token(driver, store):
    from httpx import ASGITransport, AsyncClient

    from lab_device_server.devices.agilent33250a.api import create_app

    app = create_app(driver, store, token="secret")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/state")).status_code == 200
        assert (await c.post("/apply", content="output: false\n")).status_code == 401
        ok = await c.post("/apply", content="output: false\n", headers={"Authorization": "Bearer secret"})
        assert ok.status_code == 200


async def test_state_follows_changes_made_elsewhere(client, driver, sim):
    import asyncio

    sim.s["FREQ"] = 123.0  # as if changed at the front panel
    await asyncio.sleep(0.6)
    assert (await client.get("/state")).json()["state"]["frequency"] == 123.0
