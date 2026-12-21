import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from lab_device_server.core.hub import Hub
from lab_device_server.core.scpi import ScpiLink
from lab_device_server.devices.agilent33250a.api import create_app
from lab_device_server.devices.agilent33250a.driver import Agilent33250A, Limits
from lab_device_server.devices.agilent33250a.profiles import ProfileStore
from lab_device_server.devices.agilent33250a.simulator import SimulatedTransport


@pytest_asyncio.fixture
async def sim():
    return SimulatedTransport()


@pytest_asyncio.fixture
async def driver(sim):
    drv = Agilent33250A(ScpiLink(sim, timeout=1.0), hub=Hub(), limits=Limits(5.0), poll_interval=0.2)
    await drv.start()
    yield drv
    await drv.stop()


@pytest.fixture
def store(tmp_path):
    return ProfileStore(tmp_path / "profiles")


@pytest_asyncio.fixture
async def client(driver, store):
    app = create_app(driver, store)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
