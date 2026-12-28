"""Media player entity of an LG Blu-ray home cinema."""

from __future__ import annotations

from collections.abc import Coroutine
from datetime import datetime
from typing import Any

import voluptuous as vol

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity
from homeassistant.util import dt as dt_util

from . import LgRoapConfigEntry
from .const import (
    ATTR_KEY,
    ATTR_SOURCE,
    DEFAULT_MODEL,
    DOMAIN,
    SERVICE_SELECT_SOURCE,
    SERVICE_SEND_KEY,
)
from .labels import decimal_separator, source_id, source_labels
from .roap.keys import KEYS
from .roap.selector import SelectorError
from .roap.state import (
    SOURCES,
    VIEW_APP,
    VIEW_EXTERNAL,
    VIEW_HOME,
    VIEW_RADIO,
    parse_time,
    player_state,
    radio_station,
    radio_title,
    safe_cover_url,
)

SUPPORTED_FEATURES = (
    MediaPlayerEntityFeature.TURN_OFF
    | MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.SELECT_SOURCE
)

STATES = {
    "off": MediaPlayerState.OFF,
    "on": MediaPlayerState.ON,
    "playing": MediaPlayerState.PLAYING,
    "paused": MediaPlayerState.PAUSED,
}

# As text, the way they are stored
ON_STATES = frozenset({"on", "playing", "paused"})

KNOWN_VIEWS = frozenset({VIEW_APP, VIEW_EXTERNAL, VIEW_HOME, VIEW_RADIO})


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LgRoapConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the media player and its actions."""
    async_add_entities([LgRoapMediaPlayer(entry)])
    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_SEND_KEY, {vol.Required(ATTR_KEY): vol.All(cv.string, vol.In(sorted(KEYS)))}, "async_send_key"
    )
    platform.async_register_entity_service(
        SERVICE_SELECT_SOURCE, {vol.Required(ATTR_SOURCE): cv.string}, "async_select_source"
    )


class LgRoapMediaPlayer(MediaPlayerEntity, RestoreEntity):
    """A home cinema controlled over ROAP."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_assumed_state = True  # the device does not report mute
    _attr_supported_features = SUPPORTED_FEATURES

    def __init__(self, entry: LgRoapConfigEntry) -> None:
        self._device = entry.runtime_data
        unique_id = entry.unique_id or entry.entry_id
        self._attr_unique_id = unique_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, unique_id)},
            manufacturer="LG Electronics",
            model=DEFAULT_MODEL,
            name=entry.title,
        )
        self._labels = source_labels("en")
        self._decimal = "."
        self._last_position: int | None = None
        self._position_updated_at: datetime | None = None

    async def async_added_to_hass(self) -> None:
        """Listen to the device, and pick the names of the sources."""
        language = self.hass.config.language
        self._labels = source_labels(language)
        self._decimal = decimal_separator(language)
        self._attr_source_list = [self._labels[source] for source in SOURCES]
        last_state = await self.async_get_last_state()
        last_extra = await self.async_get_last_extra_data()
        if last_extra is not None and last_state is not None and last_state.state in ON_STATES:
            self._device.restore_source(last_extra.as_dict().get(ATTR_SOURCE))
        self.async_on_remove(self._device.add_listener(self._handle_update))

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Keep the source over a restart, because the device does not name an external input."""
        return RestoredExtraData({ATTR_SOURCE: self._device.state.source})

    @callback
    def _handle_update(self) -> None:
        position = self.media_position
        if position != self._last_position:
            self._last_position = position
            self._position_updated_at = dt_util.utcnow() if position is not None else None
        self.async_write_ha_state()

    # --- state --------------------------------------------------------------

    @property
    def state(self) -> MediaPlayerState:
        return STATES[player_state(self._device.state)]

    @property
    def source(self) -> str | None:
        state = self._device.state
        if not state.available or state.source is None:
            return None
        return self._labels[state.source]

    @property
    def is_volume_muted(self) -> bool | None:
        state = self._device.state
        return state.muted_assumed if state.available else None

    @property
    def media_content_type(self) -> MediaType | None:
        state = self._device.state
        if state.view == VIEW_RADIO:
            return MediaType.CHANNEL
        if state.media.get("title"):
            return MediaType.MUSIC
        return None

    @property
    def media_title(self) -> str | None:
        state = self._device.state
        if state.view == VIEW_RADIO:
            return radio_title(state.radio, self._decimal)
        return state.media.get("title")

    @property
    def media_artist(self) -> str | None:
        state = self._device.state
        if state.view == VIEW_RADIO:
            return radio_station(state.radio)
        return state.media.get("artist")

    @property
    def media_album_name(self) -> str | None:
        return self._device.state.media.get("album")

    @property
    def media_channel(self) -> str | None:
        state = self._device.state
        return state.radio.get("preset") if state.view == VIEW_RADIO else None

    @property
    def media_duration(self) -> int | None:
        return parse_time(self._device.state.media.get("totalTime"))

    @property
    def media_position(self) -> int | None:
        return parse_time(self._device.state.media.get("initTime"))

    @property
    def media_position_updated_at(self) -> datetime | None:
        return self._position_updated_at

    @property
    def media_image_url(self) -> str | None:
        return safe_cover_url(self._device.state.media.get("coverArt"), self._device.host)

    @property
    def extra_state_attributes(self) -> dict[str, str | int | bool | None]:
        state = self._device.state
        view = None
        if state.available and state.view is not None:
            view = state.view if state.view in KNOWN_VIEWS else "playback"
        return {
            "view": view,
            "source_certain": state.source_certain,
            "sample_rate": state.sample_rate,
        }

    # --- control ------------------------------------------------------------

    async def async_turn_off(self) -> None:
        await self._call(self._device.power_off())

    async def async_volume_up(self) -> None:
        await self.async_send_key("VOLUME_UP")

    async def async_volume_down(self) -> None:
        await self.async_send_key("VOLUME_DOWN")

    async def async_mute_volume(self, mute: bool) -> None:
        if mute != self._device.state.muted_assumed:
            await self._call(self._device.toggle_mute())

    async def async_media_play(self) -> None:
        await self.async_send_key("PLAY")

    async def async_media_pause(self) -> None:
        await self.async_send_key("PAUSE")

    async def async_media_stop(self) -> None:
        await self.async_send_key("STOP")

    async def async_media_next_track(self) -> None:
        await self.async_send_key("NEXT")

    async def async_media_previous_track(self) -> None:
        await self.async_send_key("PREVIOUS")

    async def async_select_source(self, source: str) -> None:
        """Select a source by its id, or by its name in any language."""
        target = source_id(source)
        if target is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_source",
                translation_placeholders={"source": source},
            )
        try:
            await self._device.select_source(target)
        except SelectorError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="source_not_selected",
                translation_placeholders={"source": self._labels[target], "error": str(err)},
            ) from err
        except ConnectionError as err:
            raise self._control_error(err) from err

    async def async_send_key(self, key: str) -> None:
        """Send a key; the action only accepts allowed keys."""
        if key == "POWER":  # POWER is a toggle, so it goes through the guarded switch off
            await self._call(self._device.power_off())
        else:
            await self._call(self._device.press(key))

    async def _call(self, coro: Coroutine[Any, Any, None]) -> None:
        try:
            await coro
        except ConnectionError as err:
            raise self._control_error(err) from err

    @staticmethod
    def _control_error(err: ConnectionError) -> HomeAssistantError:
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="cannot_control",
            translation_placeholders={"error": str(err)},
        )
