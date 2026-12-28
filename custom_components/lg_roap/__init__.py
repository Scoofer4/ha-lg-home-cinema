"""The LG Blu-ray Home Cinema integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import CONF_EXTERNAL_SOURCE, DOMAIN
from .roap.device import RoapDevice

PLATFORMS: list[Platform] = [Platform.MEDIA_PLAYER]

type LgRoapConfigEntry = ConfigEntry[RoapDevice]


async def async_setup_entry(hass: HomeAssistant, entry: LgRoapConfigEntry) -> bool:
    """Set up the device from a config entry."""
    device = RoapDevice(entry.data[CONF_HOST], external_source=entry.options.get(CONF_EXTERNAL_SOURCE))
    try:
        await device.start()
    except OSError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_open_udp",
            translation_placeholders={"error": str(err)},
        ) from err
    entry.runtime_data = device
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await device.stop()  # else UDP port 9741 stays taken, and the next try gets a random port
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LgRoapConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.stop()
    return unloaded
