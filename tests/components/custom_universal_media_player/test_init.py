"""Tests for the custom universal media player setup, migration and teardown."""

from custom_components.custom_universal_media_player import async_migrate_entry
from custom_components.custom_universal_media_player.const import DOMAIN
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.media_player.const import MediaPlayerDeviceClass
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    CONF_DEVICE_CLASS,
    CONF_NAME,
    CONF_STATE_TEMPLATE,
    STATE_OFF,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import PLAYER, UNIQUE_ID, SetupPlayer

# What versions 1.6 and 1.7 stored instead of the template's own source.
TEMPLATE_REPR = "Template<template=({{ 'on' }}) renders=0>"


async def test_setup_entry_adds_the_player(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    setup_player: SetupPlayer,
) -> None:
    """The entry loads, and its player is registered under the entry's unique id, with its device class, and off."""
    entry = await setup_player(**{CONF_DEVICE_CLASS: MediaPlayerDeviceClass.TV})

    assert entry.state is ConfigEntryState.LOADED

    # With no children and no overrides the player reports off.
    state = hass.states.get(PLAYER)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes[ATTR_DEVICE_CLASS] == MediaPlayerDeviceClass.TV

    registry_entry = entity_registry.async_get(PLAYER)
    assert registry_entry is not None
    assert registry_entry.unique_id == UNIQUE_ID


async def test_unload_entry_removes_the_player(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
) -> None:
    """Unloading the config entry leaves its entity behind as unavailable."""
    entry = await setup_player()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED

    # The entity has a unique id, so the registry keeps it around as a
    # restored, unavailable entity rather than dropping it entirely.
    state = hass.states.get(PLAYER)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("version", "minor_version", "migrated", "expected_minor_version", "expected_template"),
    [
        pytest.param(1, 1, True, 2, "{{ 'on' }}", id="repr_is_unwrapped"),
        pytest.param(1, 2, True, 2, TEMPLATE_REPR, id="current_is_untouched"),
        # Home Assistant itself refuses a newer major version before asking the
        # integration, hence the direct call.
        pytest.param(2, 1, False, 1, TEMPLATE_REPR, id="newer_version_is_refused"),
    ],
)
async def test_migrate_entry(
    hass: HomeAssistant,
    version: int,
    minor_version: int,
    migrated: bool,
    expected_minor_version: int,
    expected_template: str,
) -> None:
    """An entry older than 1.2 gets its template repr() unwrapped, an entry from a newer version is refused."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=version,
        minor_version=minor_version,
        data={CONF_NAME: "Test player", CONF_STATE_TEMPLATE: TEMPLATE_REPR},
    )
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry) is migrated

    assert entry.minor_version == expected_minor_version
    assert entry.data[CONF_STATE_TEMPLATE] == expected_template
