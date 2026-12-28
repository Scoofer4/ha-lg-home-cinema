"""The entity and the source names, with small stand-ins for the homeassistant package."""

import enum
import importlib
import sys
import types
import unittest
from unittest import mock

from _util import PKG


class _Error(Exception):
    def __init__(self, *, translation_domain, translation_key, translation_placeholders):
        super().__init__(translation_key)
        self.translation_key = translation_key
        self.translation_placeholders = translation_placeholders


class _ServiceError(_Error):
    pass


class _Features(enum.IntFlag):
    TURN_OFF = 1
    VOLUME_STEP = 2
    VOLUME_MUTE = 4
    PLAY = 8
    PAUSE = 16
    STOP = 32
    NEXT_TRACK = 64
    PREVIOUS_TRACK = 128
    SELECT_SOURCE = 256


class _Entity:
    def async_on_remove(self, func):
        pass

    def async_write_ha_state(self):
        self.written = getattr(self, "written", 0) + 1


class _RestoreEntity:
    """With what was stored before the restart: `stored` = (state, extra data)."""

    stored = None

    async def async_get_last_state(self):
        return types.SimpleNamespace(state=self.stored[0]) if self.stored else None

    async def async_get_last_extra_data(self):
        return self.stored[1] if self.stored else None


class _RestoredExtraData:
    def __init__(self, json_dict):
        self.json_dict = json_dict

    def as_dict(self):
        return self.json_dict


def _module(name, **values):
    module = types.ModuleType(name)
    module.__dict__.update(values)
    return module


def _stand_ins():
    package = _module("lg_roap", LgRoapConfigEntry=object)
    package.__path__ = [str(PKG)]
    return {
        "voluptuous": mock.MagicMock(),
        "homeassistant": _module("homeassistant"),
        "homeassistant.components": _module("homeassistant.components"),
        "homeassistant.components.media_player": _module(
            "homeassistant.components.media_player",
            MediaPlayerEntity=_Entity,
            MediaPlayerEntityFeature=_Features,
            MediaPlayerState=enum.Enum("MediaPlayerState", "OFF ON PLAYING PAUSED"),
            MediaType=enum.Enum("MediaType", "CHANNEL MUSIC"),
        ),
        "homeassistant.core": _module("homeassistant.core", HomeAssistant=object, callback=lambda func: func),
        "homeassistant.exceptions": _module(
            "homeassistant.exceptions", HomeAssistantError=_Error, ServiceValidationError=_ServiceError
        ),
        "homeassistant.helpers": _module(
            "homeassistant.helpers", config_validation=mock.MagicMock(), entity_platform=mock.MagicMock()
        ),
        "homeassistant.helpers.device_registry": _module("homeassistant.helpers.device_registry", DeviceInfo=dict),
        "homeassistant.helpers.entity_platform": _module(
            "homeassistant.helpers.entity_platform", AddConfigEntryEntitiesCallback=object
        ),
        "homeassistant.helpers.restore_state": _module(
            "homeassistant.helpers.restore_state", RestoreEntity=_RestoreEntity, RestoredExtraData=_RestoredExtraData
        ),
        "homeassistant.util": _module("homeassistant.util", dt=mock.MagicMock()),
        "lg_roap": package,
    }


class EntityTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        patcher = mock.patch.dict(sys.modules, _stand_ins())
        patcher.start()
        cls.addClassCleanup(patcher.stop)
        cls.module = importlib.import_module("lg_roap.media_player")
        cls.labels = importlib.import_module("lg_roap.labels")
        cls.st = importlib.import_module("lg_roap.roap.state")
        cls.selector = importlib.import_module("lg_roap.roap.selector")

    async def make(self, language="en", *, stored=None, **state):
        device = mock.AsyncMock()
        device.host = "192.0.2.169"
        device.add_listener = mock.Mock()
        device.restore_source = mock.Mock()
        device.state = self.st.DeviceState(available=True, **state)
        entry = types.SimpleNamespace(runtime_data=device, unique_id=None, entry_id="entry", title="Cinema")
        entity = self.module.LgRoapMediaPlayer(entry)
        entity.hass = types.SimpleNamespace(config=types.SimpleNamespace(language=language))
        entity.stored = stored
        await entity.async_added_to_hass()
        return device, entity

    async def test_source_names_follow_the_language(self):
        expected = {"en": "FM radio", "cs": "R\u00e1dio FM", "de": "FM radio"}
        for language, name in expected.items():
            with self.subTest(language):
                _, entity = await self.make(language, view="radio", source=self.st.SOURCE_FM)
                self.assertEqual(entity.source, name)
                self.assertIn(entity.source, entity._attr_source_list)
                self.assertEqual(len(entity._attr_source_list), len(self.st.SOURCES))

    async def test_every_source_has_a_name(self):
        every = set(self.st.SOURCES) | {self.st.SOURCE_EXTERNAL, self.st.SOURCE_UNKNOWN}
        for language, names in self.labels.SOURCE_LABELS.items():
            self.assertEqual(set(names), every, language)
            self.assertEqual(len(set(names.values())), len(every), language)

    async def test_radio_title_uses_the_decimal_separator(self):
        for language, title in {"en": "FM 88.20 MHz", "cs": "FM 88,20 MHz"}.items():
            _, entity = await self.make(language, view="radio", radio={"freq": "88.20", "band": "FM"})
            self.assertEqual(entity.media_title, title)

    async def test_select_source_accepts_ids_and_names(self):
        for value in ("optical", "Optical", "Optika"):
            with self.subTest(value):
                device, entity = await self.make("en")
                await entity.async_select_source(value)
                device.select_source.assert_awaited_once_with(self.st.SOURCE_OPTICAL)

    async def test_select_source_rejects_everything_else(self):
        for value in ("", "ARC", "external", "External input", "unknown"):
            with self.subTest(value):
                device, entity = await self.make("en")
                with self.assertRaises(_ServiceError) as ctx:
                    await entity.async_select_source(value)
                self.assertEqual(ctx.exception.translation_key, "unknown_source")
                device.select_source.assert_not_awaited()

    async def test_errors_are_translated(self):
        device, entity = await self.make("en")
        device.select_source.side_effect = self.selector.SelectorError("lost")
        with self.assertRaises(_Error) as ctx:
            await entity.async_select_source("aux")
        self.assertEqual(ctx.exception.translation_placeholders, {"source": "AUX", "error": "lost"})
        device.press.side_effect = ConnectionError("closed")
        with self.assertRaises(_Error) as ctx:
            await entity.async_volume_up()
        self.assertEqual(ctx.exception.translation_key, "cannot_control")

    async def test_power_key_goes_through_the_guarded_switch_off(self):
        device, entity = await self.make("en")
        await entity.async_send_key("POWER")
        device.power_off.assert_awaited_once_with()
        device.press.assert_not_awaited()

    async def test_attributes(self):
        _, entity = await self.make("en", view="radio", source_certain=True, sample_rate=44100)
        self.assertEqual(
            entity.extra_state_attributes, {"view": "radio", "source_certain": True, "sample_rate": 44100}
        )
        _, entity = await self.make("en", view="smartShare")
        self.assertEqual(entity.extra_state_attributes["view"], "playback")

    async def test_source_is_stored_and_restored(self):
        _, entity = await self.make(view="external", source=self.st.SOURCE_BT)
        extra = entity.extra_restore_state_data
        self.assertEqual(extra.as_dict(), {"source": self.st.SOURCE_BT})
        for state in ("on", "playing", "paused"):
            with self.subTest(state):
                device, _ = await self.make(stored=(state, extra))
                device.restore_source.assert_called_once_with(self.st.SOURCE_BT)

    async def test_source_is_not_restored_when_it_was_off(self):
        extra = _RestoredExtraData({"source": self.st.SOURCE_BT})
        for stored in (None, ("off", extra), ("unavailable", extra), ("unknown", extra), ("on", None)):
            with self.subTest(stored):
                device, _ = await self.make(stored=stored)
                device.restore_source.assert_not_called()

    async def test_off(self):
        device, entity = await self.make("en")
        device.state.reset()
        self.assertEqual(entity.state.name, "OFF")
        self.assertIsNone(entity.source)
        self.assertIsNone(entity.extra_state_attributes["view"])


if __name__ == "__main__":
    unittest.main()
