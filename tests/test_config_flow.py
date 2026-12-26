"""Options flow and entry setup with a mocked controller."""
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bmr.const import (
    CONF_CAN_COOL, CONF_CLOCK_CHECK_INTERVAL, CONF_CLOCK_MAX_DRIFT, CONF_CLOCK_SYNC, CONF_SCAN_INTERVAL, DOMAIN,
)

ALL_DATA = {
    "circuits": [], "hdo": True, "ventilation": None, "ventilation_settings": None, "ventilation_programs": [],
    "summer_mode": False, "low_mode": None, "outdoor_temperature": None, "shutters": [], "clock_offset": None,
}


@pytest.fixture(autouse=True)
def mock_bmr():
    """A mocked controller client; the background clock check is not started."""
    with patch("custom_components.bmr.Bmr") as bmr_class, \
            patch("custom_components.bmr.BmrCoordinator._async_schedule_clock_check"):
        client = bmr_class.return_value
        client.getUniqueId = AsyncMock(return_value="abcd1234")
        client.getAllData = AsyncMock(side_effect=lambda: dict(ALL_DATA))
        client.getNumCircuits = AsyncMock(return_value=0)
        client.getCircuitNames = AsyncMock(return_value=[])
        client.getNumOfRollerShutters = AsyncMock(return_value=0)
        yield client


async def setup_entry(hass: HomeAssistant, options=None) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, options=options or {}, data={
        CONF_URL: "http://bmr", CONF_USERNAME: "user", CONF_PASSWORD: "pass", CONF_CAN_COOL: False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_setup_creates_clock_entities_and_uses_interval(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass, {CONF_SCAN_INTERVAL: 120})
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    assert coordinator.update_interval.total_seconds() == 120
    states = {state.entity_id for state in hass.states.async_all()}
    assert any(e.startswith("button.") and "synchronize_clock" in e for e in states)
    assert any(e.startswith("sensor.") and "clock_offset" in e for e in states)


async def test_options_flow_without_ventilation(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    fields = {str(key) for key in result["data_schema"].schema}
    assert fields == {CONF_SCAN_INTERVAL, CONF_CLOCK_SYNC, CONF_CLOCK_MAX_DRIFT, CONF_CLOCK_CHECK_INTERVAL}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        CONF_SCAN_INTERVAL: 90, CONF_CLOCK_SYNC: False, CONF_CLOCK_MAX_DRIFT: 30, CONF_CLOCK_CHECK_INTERVAL: 120})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()  # the entry reloads with the new options
    assert entry.options[CONF_CLOCK_MAX_DRIFT] == 30
    assert hass.data[DOMAIN][entry.entry_id]["coordinator"].update_interval.total_seconds() == 90
