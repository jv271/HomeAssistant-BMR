import logging

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import BmrEntity, BmrCoordinator
from .const import DOMAIN, CONF_DATA_COORDINATOR

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the button platform."""
    coordinator = hass.data[DOMAIN][config_entry.entry_id][CONF_DATA_COORDINATOR]
    async_add_entities([BmrClockSyncButton(coordinator)])


class BmrClockSyncButton(BmrEntity, ButtonEntity):
    """Set the controller clock to Home Assistant's time."""

    def __init__(self, coordinator: BmrCoordinator) -> None:
        super().__init__(coordinator)
        self.entity_description = ButtonEntityDescription(
            name="Synchronize clock",
            key="sync_clock",
            icon="mdi:clock-check-outline",
            entity_category=EntityCategory.CONFIG,
            translation_key="sync_clock",
        )
        self._attr_unique_id = f"{coordinator.unique_id}-sync_clock"

    async def async_press(self) -> None:
        """Synchronize the clock (waits for the next minute start, then checks the result - up to about two minutes)."""
        await self.coordinator.async_check_clock(force_sync=True)
