"""Clock check and synchronization of the coordinator, on a virtual clock."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.bmr as bmr
from custom_components.bmr.const import DOMAIN


class VirtualTime:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def ha_now(self) -> datetime:
        return self.now.replace(tzinfo=timezone.utc)

    async def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class FakeClient:
    """Controller clock = HA time + offset, reported in whole minutes; a request takes 20 ms."""

    def __init__(self, vtime: VirtualTime, offset: float, takes_time: bool = True) -> None:
        self.vtime, self.offset, self.takes_time = vtime, offset, takes_time
        self.reads, self.writes = 0, []

    async def getDateTime(self):
        self.reads += 1
        self.vtime.now += timedelta(milliseconds=10)
        value = (self.vtime.now + timedelta(seconds=self.offset)).replace(second=0, microsecond=0)
        self.vtime.now += timedelta(milliseconds=10)
        return value, False

    async def setDateTime(self, value: datetime) -> None:
        self.writes.append(value)
        if self.takes_time:
            self.offset = (value - self.vtime.now).total_seconds()


@pytest.fixture
def vtime(monkeypatch) -> VirtualTime:
    vt = VirtualTime(datetime(2026, 12, 26, 19, 0, 7, 250000))
    monkeypatch.setattr(bmr, "dt_util", SimpleNamespace(now=vt.ha_now))
    monkeypatch.setattr(bmr, "asyncio", SimpleNamespace(sleep=vt.sleep, Lock=asyncio.Lock))
    monkeypatch.setattr(bmr, "time", SimpleNamespace(monotonic=lambda: vt.now.timestamp()))
    return vt


def make_coordinator(hass: HomeAssistant, client: FakeClient, known=None, **options) -> bmr.BmrCoordinator:
    entry = MockConfigEntry(domain=DOMAIN, data={}, options=options)
    entry.add_to_hass(hass)
    coordinator = bmr.BmrCoordinator(hass, entry, client)
    coordinator.clock_offset = known
    return coordinator


@pytest.mark.parametrize("offset", [-86400.3, -133.7, -59.9, -0.4, 0.0, 14.2, 29.99, 5400.0])
@pytest.mark.parametrize("start_second", [0.0, 7.25, 31.5, 59.9])
async def test_exact_measurement(hass: HomeAssistant, vtime: VirtualTime, offset, start_second) -> None:
    vtime.now = datetime(2026, 12, 26, 19, 0, 0) + timedelta(seconds=start_second)
    client = FakeClient(vtime, offset)
    measured, _ = await make_coordinator(hass, client)._async_measure_clock_offset(None)
    assert measured == pytest.approx(offset, abs=1.0)
    assert client.reads <= 9


@pytest.mark.parametrize("offset", [-14.0, 0.0, 10.0, 14.4])
async def test_routine_check_within_threshold(hass: HomeAssistant, vtime: VirtualTime, offset) -> None:
    client = FakeClient(vtime, offset)
    coordinator = make_coordinator(hass, client, known=0.0)
    await coordinator.async_check_clock(force_sync=False)
    assert (client.reads, client.writes) == (2, [])


@pytest.mark.parametrize("offset", [16.0, -16.0, -133.7, 3600.0])
async def test_routine_check_syncs_drifted_clock(hass: HomeAssistant, vtime: VirtualTime, offset) -> None:
    client = FakeClient(vtime, offset)
    coordinator = make_coordinator(hass, client, known=0.0)
    await coordinator.async_check_clock(force_sync=False)
    assert len(client.writes) == 1 and client.writes[0].second == 0
    assert abs(client.offset) < 1.0
    assert abs(coordinator.clock_offset) < bmr.CLOCK_SYNC_TOLERANCE
    assert client.reads <= 12


async def test_first_check_under_threshold(hass: HomeAssistant, vtime: VirtualTime) -> None:
    client = FakeClient(vtime, 10.0)
    coordinator = make_coordinator(hass, client)
    await coordinator.async_check_clock(force_sync=False)
    assert client.writes == []
    assert coordinator.clock_offset == pytest.approx(10.0, abs=1.0)


async def test_sync_disabled(hass: HomeAssistant, vtime: VirtualTime) -> None:
    client = FakeClient(vtime, -133.7)
    coordinator = make_coordinator(hass, client, clock_sync=False)
    await coordinator.async_check_clock(force_sync=False)
    assert client.writes == []
    assert coordinator.clock_offset == pytest.approx(-133.7, abs=1.0)


async def test_sync_not_taken(hass: HomeAssistant, vtime: VirtualTime) -> None:
    client = FakeClient(vtime, -133.7, takes_time=False)
    with pytest.raises(HomeAssistantError):
        await make_coordinator(hass, client).async_check_clock(force_sync=False)


async def test_forced_sync(hass: HomeAssistant, vtime: VirtualTime) -> None:
    client = FakeClient(vtime, 5.0)
    await make_coordinator(hass, client, known=5.0).async_check_clock(force_sync=True)
    assert len(client.writes) == 1 and client.reads == 2


async def test_no_sync_around_midnight(hass: HomeAssistant, vtime: VirtualTime) -> None:
    vtime.now = datetime(2026, 12, 26, 23, 57, 10)
    client = FakeClient(vtime, -133.7)
    with pytest.raises(HomeAssistantError):
        await make_coordinator(hass, client).async_check_clock(force_sync=True)
    assert client.writes == []
