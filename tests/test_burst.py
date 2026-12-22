import pytest

BURST = {"func": "ramp", "ramp_symmetry": 100, "frequency": "10 Hz", "high": "0.25 V", "low": "0 V",
         "burst": True, "burst_cycles": 5, "burst_trigger": "bus"}


@pytest.mark.asyncio
async def test_apply_burst_and_trigger(client, sim):
    r = await client.post("/apply", json=BURST)
    body = r.json()
    assert r.status_code == 200 and body["ok"], body
    st = body["state"]
    assert st["burst"] is True and st["burst_cycles"] == 5 and st["burst_trigger"] == "bus"
    assert body["commands"][-2:] == ["BURS:MODE TRIG", "BURS:STAT ON"]

    r = await client.post("/trigger")
    assert r.status_code == 200 and r.json()["triggered"] is True
    assert sim.triggers == 1


@pytest.mark.asyncio
async def test_trigger_needs_burst_and_bus(client, sim):
    r = await client.post("/trigger")
    assert r.status_code == 422
    assert any("burst mode is off" in p for p in r.json()["detail"])
    await client.post("/apply", json={**BURST, "burst_trigger": "imm", "burst_period": "10 s"})
    r = await client.post("/trigger")
    assert r.status_code == 422 and sim.triggers == 0


@pytest.mark.asyncio
async def test_burst_period_too_short_is_rejected(client):
    r = await client.post("/apply", json={**BURST, "burst_trigger": "imm", "frequency": "1 Hz", "burst_period": "1 s"})
    assert r.status_code == 422
    assert "burst_period" in str(r.json()["detail"])


@pytest.mark.asyncio
async def test_period_before_cycles_avoids_device_conflict(client):
    r = await client.post("/apply", json={**BURST, "burst_trigger": "imm", "frequency": "1 Hz",
                                          "burst_cycles": 5, "burst_period": "10 s"})
    body = r.json()
    assert body["ok"], body
    assert body["commands"].index("BURS:INT:PER 10") < body["commands"].index("BURS:NCYC 5")
    # lowering the frequency afterwards keeps the existing period valid
    r = await client.post("/apply", json={"frequency": "2 Hz"})
    assert r.json()["ok"], r.json()


@pytest.mark.asyncio
async def test_trigger_alias_manual(client):
    r = await client.post("/apply", json={**BURST, "burst_trigger": "manual"})
    assert r.json()["state"]["burst_trigger"] == "bus"
