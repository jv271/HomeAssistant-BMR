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
    """Controller clock = HA time + offset, reported in whole minutes; a request takes 20 ms.

    Like the real controller, a write sets the date, hours and minutes only: the controller keeps its own seconds and
    shows the written minute from its next minute change on (keeps_seconds=True); with keeps_seconds=False the write
    sets the clock exactly (an ideal controller).
    """

    def __init__(self, vtime: VirtualTime, offset: float, takes_time: bool = True, keeps_seconds: bool = True) -> None:
        self.vtime, self.offset, self.takes_time, self.keeps_seconds = vtime, offset, takes_time, keeps_seconds
        self.reads, self.writes, self.pending = 0, [], None

    def _apply_pending(self) -> None:
        if self.pending is not None and self.vtime.now >= self.pending[0]:
            self.offset, self.pending = self.pending[1], None

    async def getDateTime(self):
        self.reads += 1
        self.vtime.now += timedelta(milliseconds=10)
        self._apply_pending()
        value = (self.vtime.now + timedelta(seconds=self.offset)).replace(second=0, microsecond=0)
        self.vtime.now += timedelta(milliseconds=10)
        return value, False

    async def setDateTime(self, value: datetime) -> None:
        self.writes.append(value)
        self._apply_pending()
        if not self.takes_time:
            return
        if not self.keeps_seconds:
            self.offset = (value - self.vtime.now).total_seconds()
            return
        controller = self.vtime.now + timedelta(seconds=self.offset)
        seconds = controller.second + controller.microsecond / 1e6
        tick = self.vtime.now + timedelta(seconds=(60 - seconds) % 60)  # the controller's next minute change
        self.pending = (tick, (value - tick).total_seconds())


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


@pytest.mark.parametrize("offset", [-29.0, -14.0, 0.0, 10.0, 29.4])
async def test_routine_check_within_threshold(hass: HomeAssistant, vtime: VirtualTime, offset) -> None:
    client = FakeClient(vtime, offset)
    coordinator = make_coordinator(hass, client, known=0.0)
    await coordinator.async_check_clock(force_sync=False)
    assert (client.reads, client.writes) == (2, [])


@pytest.mark.parametrize("offset", [31.0, -31.0, -133.7, 3600.0])
async def test_routine_check_syncs_drifted_clock_ideal(hass: HomeAssistant, vtime: VirtualTime, offset) -> None:
    client = FakeClient(vtime, offset, keeps_seconds=False)
    coordinator = make_coordinator(hass, client, known=0.0)
    await coordinator.async_check_clock(force_sync=False)
    assert len(client.writes) == 1 and client.writes[0].second == 0
    assert abs(client.offset) < 1.0
    assert abs(coordinator.clock_offset) <= bmr.CLOCK_SYNC_TOLERANCE


@pytest.mark.parametrize(("offset", "writes"), [
    (-138.0, 1),  # measured on the real controller on 2026-12-27: -2 min 18 s became -18 s
    (-133.7, 1), (-31.0, 2), (31.0, 1), (5400.0, 2),
    (-100.0, 2),  # 40 s into its minute: the first write leaves -40 s, the second one +20 s
    (-45.0, 2), (95.0, 1), (-86400.3, 1),
])
async def test_sync_keeps_controller_seconds(hass: HomeAssistant, vtime: VirtualTime, offset, writes) -> None:
    client = FakeClient(vtime, offset)
    coordinator = make_coordinator(hass, client, known=0.0)
    await coordinator.async_check_clock(force_sync=False)
    assert len(client.writes) == writes
    assert abs(client.offset) <= 30.0
    assert coordinator.clock_offset == pytest.approx(client.offset, abs=1.5)
    # the controller keeps its own seconds: only whole minutes change
    assert (client.offset - offset) % 60 == pytest.approx(0, abs=1e-6) or \
        (client.offset - offset) % 60 == pytest.approx(60, abs=1e-6)


async def test_first_check_under_threshold(hass: HomeAssistant, vtime: VirtualTime) -> None:
    client = FakeClient(vtime, 25.0)
    coordinator = make_coordinator(hass, client)
    await coordinator.async_check_clock(force_sync=False)
    assert client.writes == []
    assert coordinator.clock_offset == pytest.approx(25.0, abs=1.0)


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
    client = FakeClient(vtime, 5.0, keeps_seconds=False)
    await make_coordinator(hass, client, known=5.0).async_check_clock(force_sync=True)
    assert len(client.writes) == 1 and abs(client.offset) < 1.0


async def test_low_threshold_option_is_raised(hass: HomeAssistant, vtime: VirtualTime) -> None:
    """An older option below 30 s must not make every check set the clock again."""
    client = FakeClient(vtime, -18.0)
    await make_coordinator(hass, client, known=-18.0, clock_max_drift=15).async_check_clock(force_sync=False)
    assert client.writes == []


async def test_no_sync_around_midnight(hass: HomeAssistant, vtime: VirtualTime) -> None:
    vtime.now = datetime(2026, 12, 26, 23, 57, 10)
    client = FakeClient(vtime, -133.7)
    with pytest.raises(HomeAssistantError):
        await make_coordinator(hass, client).async_check_clock(force_sync=True)
    assert client.writes == []
