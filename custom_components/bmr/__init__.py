from __future__ import annotations
import asyncio
from datetime import time as dt_time, timedelta
import logging
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform, CONF_PASSWORD, CONF_USERNAME, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN, CONF_DATA_COORDINATOR, CONF_CAN_COOL, CONF_SCAN_INTERVAL, CONF_CLOCK_SYNC, CONF_CLOCK_MAX_DRIFT,
    CONF_CLOCK_CHECK_INTERVAL, DEFAULT_SCAN_INTERVAL, DEFAULT_CLOCK_SYNC, DEFAULT_CLOCK_MAX_DRIFT,
    DEFAULT_CLOCK_CHECK_INTERVAL, MIN_CLOCK_MAX_DRIFT,
)
from .client import Bmr, BmrAllData

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.FAN,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # load overrides from storage:
    store = Store(hass, 1, f"bmr_overrides_{entry.entry_id}")
    overrides = await store.async_load()
    client = Bmr(entry.data[CONF_URL], entry.data[CONF_USERNAME],
                 entry.data[CONF_PASSWORD], entry.data.get(CONF_CAN_COOL, False),
                 async_get_clientsession(hass), overrides, store)

    coordinator = BmrCoordinator(hass, entry, client)
    try:
        coordinator.unique_id = await client.getUniqueId()
    except Exception as err:
        # e.g. HA started before the controller is reachable - let HA retry the setup later
        raise ConfigEntryNotReady(f"Cannot reach the BMR controller: {err}") from err
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = {CONF_DATA_COORDINATOR: coordinator}

    await coordinator.async_config_entry_first_refresh()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    return True


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply changed options."""
    await hass.config_entries.async_reload(entry.entry_id)


# do not move the controller clock close to midnight - the login hash depends on the date
CLOCK_SYNC_BLACKOUT_START = dt_time(23, 55)
CLOCK_SYNC_BLACKOUT_END = dt_time(0, 5)
CLOCK_SYNC_DELAY = 0.3  # seconds after a minute starts when the new time is written
# The controller keeps its own seconds when it is set (it takes the date, hours and minutes only), so a sync can move
# its clock by whole minutes only: the best result is an offset within +-30 s, never zero.
CLOCK_SYNC_TOLERANCE = 30  # seconds - a larger offset right after the sync means it did not take
CLOCK_SYNC_SETTLE = 60  # seconds to wait after a write before the result is measured
CLOCK_SYNC_MAX_WRITES = 2  # a second write corrects the minute if the first one left the clock over 30 s off
CLOCK_PRECISION = 1.0  # seconds - a full measurement narrows the offset down to this
CLOCK_EPSILON = 0.5  # seconds - allowance for request latency and timer jitter
CLOCK_MAX_READS = 12  # reads of one measurement (a full one needs about 7)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


class BmrCoordinator(DataUpdateCoordinator[BmrAllData]):
    """My custom coordinator."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: Bmr) -> None:
        """Initialize my coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            # Name of the data. For logging purposes.
            name=DOMAIN,
            # Polling interval. Will only be polled if there are subscribers.
            update_interval=timedelta(seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
        )
        self.client = client
        self.unique_id = "unk"
        self.clock_offset: float | None = None  # seconds, controller clock minus HA time
        self._clock_checked: float | None = None  # time.monotonic() of the last clock check
        self._clock_lock = asyncio.Lock()

    async def _async_update_data(self) -> BmrAllData:
        """Fetch data from API endpoint.

        This is the place to pre-process the data to lookup tables
        so entities can quickly look up their data.
        """
        try:
            data = await self.client.getAllData()
        except Exception as err:
            raise UpdateFailed(f"Error communicating with the BMR controller: {err!r}") from err
        self._async_schedule_clock_check()
        data["clock_offset"] = self.clock_offset
        return data

    def _async_schedule_clock_check(self) -> None:
        """Start a clock check in the background now and then - it takes up to a minute."""
        interval = self.config_entry.options.get(CONF_CLOCK_CHECK_INTERVAL, DEFAULT_CLOCK_CHECK_INTERVAL) * 60
        if self._clock_lock.locked() or (
                self._clock_checked is not None and time.monotonic() - self._clock_checked < interval):
            return
        self._clock_checked = time.monotonic()
        self.config_entry.async_create_background_task(self.hass, self._async_clock_task(), "bmr_clock_check")

    async def _async_clock_task(self) -> None:
        try:
            await self.async_check_clock(force_sync=False)
        except Exception as err:
            _LOGGER.warning("Checking the BMR controller clock failed: %r", err)

    async def _async_read_clock_at(self, offset: float | None) -> tuple[float, float]:
        """Read the controller clock at the moment a clock with the given offset turns to a new minute.

        Every read bounds the offset: if the controller shows minute M while HA's time is t, then
        M <= t + offset < M + 1 min. Reading when a clock with offset X would turn to a new minute tells
        whether the real offset is above or below X. With offset None the clock is read at once.

        Returns:
            The lower and upper bound of the offset in seconds (controller minus HA time).
        """
        if offset is not None:
            now = dt_util.now()
            wait = (60 - (now.second + now.microsecond / 1e6 + offset) % 60) % 60
            await asyncio.sleep(wait if wait > 0.2 else wait + 60)
        before = dt_util.now().replace(tzinfo=None)
        value, exact = await self.client.getDateTime()
        after = dt_util.now().replace(tzinfo=None)
        moment = before + (after - before) / 2  # when the controller most likely read its clock
        low = (value - moment).total_seconds()
        if exact:
            return low - CLOCK_EPSILON, low + 1 + CLOCK_EPSILON
        return low, low + 60

    async def _async_measure_clock_offset(self, window: float | None) -> tuple[float, bool]:
        """Measure the controller clock offset (controller minus HA time, seconds).

        The controller reports whole minutes, so the offset is found from when its minute changes:
        with a window, two reads check that the offset is within +-window (cheap routine check); if not,
        or without a window, the offset is bisected to CLOCK_PRECISION (about 7 reads, up to 7 minutes).

        Returns:
            The offset (middle of the found interval) and True if it is within +-window.
        """
        low, high, reads = float("-inf"), float("inf"), 0

        async def read(offset: float | None) -> None:
            nonlocal low, high, reads
            if reads >= CLOCK_MAX_READS:
                raise HomeAssistantError("Measuring the BMR controller clock took too many reads")
            reads += 1
            read_low, read_high = await self._async_read_clock_at(offset)
            low, high = max(low, read_low), min(high, read_high)
            if low > high + CLOCK_EPSILON:
                raise HomeAssistantError("The BMR controller clock changed during the measurement")

        if window is not None:
            await read(window)  # a clock ahead by `window` turns over first
            await read(-window)
            if low >= -window - CLOCK_EPSILON and high <= window + CLOCK_EPSILON:
                return round((low + high) / 2, 1), True
        if low == float("-inf"):
            await read(None)
        while high - low > CLOCK_PRECISION:
            await read((low + high) / 2)
        offset = round((low + high) / 2, 1)
        _LOGGER.debug("BMR controller clock offset %.1f s (%d reads)", offset, reads)
        return offset, window is not None and abs(offset) < window

    async def async_check_clock(self, force_sync: bool) -> None:
        """Check the controller clock, set it to HA's time if it is off by the threshold (or if forced)."""
        options = self.config_entry.options
        threshold = options.get(CONF_CLOCK_MAX_DRIFT, DEFAULT_CLOCK_MAX_DRIFT)
        async with self._clock_lock:
            if not force_sync:
                # the first check after a start measures the offset exactly, the next ones only check it
                offset, within = await self._async_measure_clock_offset(
                    threshold if self.clock_offset is not None else None)
                if self.clock_offset is None or not within:
                    self.clock_offset = offset
                    self._async_publish_clock_offset()
                threshold = max(threshold, MIN_CLOCK_MAX_DRIFT)
                if within or abs(offset) < threshold:
                    return
                _LOGGER.warning("BMR controller clock is off by %.1f s", offset)
                if not options.get(CONF_CLOCK_SYNC, DEFAULT_CLOCK_SYNC):
                    return
            correction = 0  # minutes added to HA's time when it is written
            for _ in range(CLOCK_SYNC_MAX_WRITES):
                await self._async_set_clock(correction)
                # measured exactly (not only checked), the offset left by the controller's own seconds is shown
                offset, _ = await self._async_measure_clock_offset(None)
                self.clock_offset = offset
                self._async_publish_clock_offset()
                if abs(offset) <= CLOCK_SYNC_TOLERANCE + CLOCK_EPSILON:
                    _LOGGER.info("BMR controller clock synchronized, now off by %.1f s", offset)
                    return
                correction -= round(offset / 60)
            raise HomeAssistantError(f"The BMR controller did not take the new time, it is off by {offset} s")

    async def _async_set_clock(self, correction: int = 0) -> None:
        """Set the controller clock to HA's local time plus `correction` minutes, as an HA minute starts.

        The controller takes whole minutes and keeps its own seconds, so the result is checked by the caller.
        """
        now = dt_util.now()
        await asyncio.sleep(60 - now.second - now.microsecond / 1e6 + CLOCK_SYNC_DELAY)
        current = dt_util.now().replace(tzinfo=None, second=0, microsecond=0)
        target = current + timedelta(minutes=correction)
        if current.time() >= CLOCK_SYNC_BLACKOUT_START or current.time() < CLOCK_SYNC_BLACKOUT_END:
            raise HomeAssistantError("The BMR clock is not set between 23:55 and 00:05, try again later")
        await self.client.setDateTime(target)
        _LOGGER.info("BMR controller clock set to %s", target)
        await asyncio.sleep(CLOCK_SYNC_SETTLE)  # the controller may take the new time only at its next minute

    def _async_publish_clock_offset(self) -> None:
        if self.data is not None:
            self.async_set_updated_data({**self.data, "clock_offset": self.clock_offset})


class BmrEntity(CoordinatorEntity[BmrCoordinator]):
    """Defines a base BMR entity."""

    def __init__(self, coordinator: BmrCoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.coordinator = coordinator
        self._attr_device_info = {
            "identifiers": {(DOMAIN, self.coordinator.unique_id)},
            "name": "BMR H64",
            "manufacturer": "BMR",
        }
