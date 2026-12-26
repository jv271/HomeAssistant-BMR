from homeassistant.exceptions import HomeAssistantError
import aiohttp

DOMAIN = "bmr"
CONF_DATA_COORDINATOR = "coordinator"
CONF_CAN_COOL = "can_cool"
CONF_VENTILATION_PROGRAM = "ventilation_program"
CONF_SCAN_INTERVAL = "scan_interval"  # seconds between data refreshes
CONF_CLOCK_SYNC = "clock_sync"  # set the controller clock to HA's time when it drifts
CONF_CLOCK_MAX_DRIFT = "clock_max_drift"  # seconds of drift that trigger the sync
CONF_CLOCK_CHECK_INTERVAL = "clock_check_interval"  # minutes between clock checks
DEFAULT_SCAN_INTERVAL = 60
MIN_SCAN_INTERVAL = 30
MAX_SCAN_INTERVAL = 3600
DEFAULT_CLOCK_SYNC = True
DEFAULT_CLOCK_MAX_DRIFT = 15
DEFAULT_CLOCK_CHECK_INTERVAL = 60
TIMEOUT = aiohttp.ClientTimeout(total=20)


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""
