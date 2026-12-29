"""Tests for the custom universal media player entity."""

from contextlib import AbstractContextManager, nullcontext
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock, call, patch

from custom_components.custom_universal_media_player.const import (
    ATTR_ACTIVE_CHILD,
    ATTR_ENTITY_PICTURE_LOCAL,
    CONF_ACTIVE_CHILD_TEMPLATE,
    CONF_ATTRS,
    CONF_BROWSE_MEDIA_ENTITY,
    CONF_CHILDREN,
    CONF_COMMANDS,
    CONF_HIDDEN_FEATURES,
    CONF_IGNORE_SEASON_EPISODE_UNKNOWN,
    CONF_REFRESH_ACTIVE_CHILD,
    DOMAIN,
    REFRESH_ACTIVE_CHILD_INTERVAL,
)
from custom_components.custom_universal_media_player.media_player import async_setup_platform
import pytest
from pytest_homeassistant.common import async_fire_time_changed, async_mock_service

from homeassistant.components.media_player.browse_media import BrowseMedia
from homeassistant.components.media_player.const import (
    ATTR_APP_ID,
    ATTR_APP_NAME,
    ATTR_GROUP_MEMBERS,
    ATTR_INPUT_SOURCE,
    ATTR_INPUT_SOURCE_LIST,
    ATTR_MEDIA_ALBUM_ARTIST,
    ATTR_MEDIA_ALBUM_NAME,
    ATTR_MEDIA_ARTIST,
    ATTR_MEDIA_CHANNEL,
    ATTR_MEDIA_CONTENT_ID,
    ATTR_MEDIA_CONTENT_TYPE,
    ATTR_MEDIA_DURATION,
    ATTR_MEDIA_EPISODE,
    ATTR_MEDIA_PLAYLIST,
    ATTR_MEDIA_POSITION,
    ATTR_MEDIA_POSITION_UPDATED_AT,
    ATTR_MEDIA_REPEAT,
    ATTR_MEDIA_SEASON,
    ATTR_MEDIA_SERIES_TITLE,
    ATTR_MEDIA_SHUFFLE,
    ATTR_MEDIA_TITLE,
    ATTR_MEDIA_TRACK,
    ATTR_MEDIA_VOLUME_LEVEL,
    ATTR_MEDIA_VOLUME_MUTED,
    ATTR_SOUND_MODE,
    ATTR_SOUND_MODE_LIST,
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaClass,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    RepeatMode,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import (
    ATTR_ASSUMED_STATE,
    ATTR_ENTITY_ID,
    ATTR_ENTITY_PICTURE,
    ATTR_SUPPORTED_FEATURES,
    CONF_NAME,
    CONF_STATE,
    CONF_STATE_TEMPLATE,
    EVENT_HOMEASSISTANT_START,
    SERVICE_MEDIA_NEXT_TRACK,
    SERVICE_MEDIA_PAUSE,
    SERVICE_MEDIA_PLAY,
    SERVICE_MEDIA_PLAY_PAUSE,
    SERVICE_MEDIA_PREVIOUS_TRACK,
    SERVICE_MEDIA_SEEK,
    SERVICE_MEDIA_STOP,
    SERVICE_REPEAT_SET,
    SERVICE_SHUFFLE_SET,
    SERVICE_TOGGLE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    SERVICE_VOLUME_DOWN,
    SERVICE_VOLUME_MUTE,
    SERVICE_VOLUME_SET,
    SERVICE_VOLUME_UP,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import ServiceNotSupported
from homeassistant.util import dt as dt_util

from .conftest import CHILD_SPEAKER, CHILD_TV, PLAYER, SetupPlayer, SetupPlayingPlayer, get_player, set_child_state

# Marks an attribute the player is expected not to publish at all.
ABSENT = object()

CHILD_ATTRIBUTES: dict[str, Any] = {
    ATTR_MEDIA_VOLUME_LEVEL: 0.5,
    ATTR_MEDIA_VOLUME_MUTED: False,
    ATTR_MEDIA_CONTENT_ID: "content-id",
    ATTR_MEDIA_CONTENT_TYPE: MediaType.MUSIC,
    ATTR_MEDIA_DURATION: 300,
    ATTR_MEDIA_POSITION: 42,
    ATTR_MEDIA_TITLE: "A title",
    ATTR_MEDIA_ARTIST: "An artist",
    ATTR_MEDIA_ALBUM_NAME: "An album",
    ATTR_MEDIA_ALBUM_ARTIST: "An album artist",
    ATTR_MEDIA_TRACK: 3,
    ATTR_MEDIA_SERIES_TITLE: "A series",
    ATTR_MEDIA_SEASON: "1",
    ATTR_MEDIA_EPISODE: "2",
    ATTR_MEDIA_CHANNEL: "A channel",
    ATTR_MEDIA_PLAYLIST: "A playlist",
    ATTR_APP_ID: "app-id",
    ATTR_APP_NAME: "An app",
    ATTR_INPUT_SOURCE: "HDMI 1",
    ATTR_INPUT_SOURCE_LIST: ["HDMI 1", "HDMI 2"],
    ATTR_SOUND_MODE: "Movie",
    ATTR_SOUND_MODE_LIST: ["Movie", "Music"],
    ATTR_MEDIA_SHUFFLE: True,
    ATTR_MEDIA_REPEAT: RepeatMode.ALL,
    ATTR_ASSUMED_STATE: True,
    ATTR_ENTITY_PICTURE: "https://example.com/cover.png",
}

# The child attributes that are not media state attributes of the player: they
# are read through entity properties instead (checked separately).
CHILD_ONLY_ATTRIBUTES = {
    ATTR_INPUT_SOURCE_LIST,
    ATTR_SOUND_MODE_LIST,
    ATTR_ASSUMED_STATE,
    ATTR_ENTITY_PICTURE,
}


async def call_player(hass: HomeAssistant, method: str, *args: Any) -> Any:
    """Call a method of the player entity and let the actions it triggers run."""
    result = await getattr(get_player(hass), method)(*args)
    await hass.async_block_till_done()
    return result


def override_command(action: str, entity_id: str = CHILD_SPEAKER) -> dict[str, Any]:
    """Build a plain command override."""
    return {"action": action, "target": {ATTR_ENTITY_ID: entity_id}}


@pytest.mark.parametrize(
    ("tv_state", "speaker_state", "expected_child"),
    [
        (MediaPlayerState.PLAYING, MediaPlayerState.PAUSED, CHILD_TV),
        (MediaPlayerState.PAUSED, MediaPlayerState.PLAYING, CHILD_SPEAKER),
        (MediaPlayerState.IDLE, MediaPlayerState.IDLE, CHILD_TV),
        (MediaPlayerState.OFF, MediaPlayerState.IDLE, CHILD_SPEAKER),
        (MediaPlayerState.BUFFERING, MediaPlayerState.ON, CHILD_TV),
    ],
)
async def test_active_child_is_the_most_active_one(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
    tv_state: str,
    speaker_state: str,
    expected_child: str,
) -> None:
    """The child whose state ranks highest becomes the active one."""
    await setup_player(**{CONF_CHILDREN: [CHILD_TV, CHILD_SPEAKER]})

    await set_child_state(hass, CHILD_TV, tv_state)
    await set_child_state(hass, CHILD_SPEAKER, speaker_state)

    state = hass.states.get(PLAYER)
    assert state is not None
    assert state.attributes[ATTR_ACTIVE_CHILD] == expected_child


@pytest.mark.parametrize("child_state", [MediaPlayerState.OFF, STATE_UNAVAILABLE, STATE_UNKNOWN])
async def test_children_below_idle_are_never_active(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
    child_state: str,
) -> None:
    """A child that is off, unavailable or unknown is not picked as active."""
    await setup_player(**{CONF_CHILDREN: [CHILD_TV]})

    await set_child_state(hass, CHILD_TV, child_state)

    state = hass.states.get(PLAYER)
    assert state is not None
    assert ATTR_ACTIVE_CHILD not in state.attributes
    assert state.state == STATE_OFF


async def test_unknown_child_entity_is_ignored(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """A child that has no state at all is skipped."""
    await setup_playing_player(**{CONF_CHILDREN: ["media_player.does_not_exist", CHILD_TV]})

    assert hass.states.get(PLAYER).attributes[ATTR_ACTIVE_CHILD] == CHILD_TV


async def test_state_follows_the_active_child(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """The player mirrors the active child's state, and updates with it."""
    await setup_playing_player()
    assert hass.states.get(PLAYER).state == MediaPlayerState.PLAYING

    await set_child_state(hass, CHILD_TV, MediaPlayerState.PAUSED)
    assert hass.states.get(PLAYER).state == MediaPlayerState.PAUSED


async def test_state_attribute_override_wins_over_children(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """An off master state shuts the player off and drops its media attributes, until an on one hands control back."""
    await setup_playing_player(tv_attributes=CHILD_ATTRIBUTES, **{CONF_ATTRS: {CONF_STATE: "switch.amplifier"}})

    await set_child_state(hass, "switch.amplifier", STATE_OFF)

    state = hass.states.get(PLAYER)
    assert state.state == STATE_OFF
    assert ATTR_MEDIA_TITLE not in state.attributes
    assert ATTR_MEDIA_VOLUME_LEVEL not in state.attributes

    # A master state that isn't off hands control back to the active child.
    await set_child_state(hass, "switch.amplifier", STATE_ON)

    state = hass.states.get(PLAYER)
    assert state.state == MediaPlayerState.PLAYING
    assert state.attributes[ATTR_MEDIA_TITLE] == "A title"


@pytest.mark.parametrize(
    ("master_state", "expected"),
    [
        pytest.param(STATE_ON, STATE_ON, id="reported_as_is"),
        pytest.param(None, STATE_OFF, id="missing_entity_is_off"),
    ],
)
async def test_state_attribute_override_without_children(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
    master_state: str | None,
    expected: str,
) -> None:
    """Without an active child the master state is reported as-is, and a missing master entity reads as off."""
    await setup_player(**{CONF_ATTRS: {CONF_STATE: "switch.amplifier"}})

    if master_state is not None:
        await set_child_state(hass, "switch.amplifier", master_state)

    assert hass.states.get(PLAYER).state == expected


async def test_state_template_overrides_everything(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """A state template is used verbatim, ignoring the active child."""
    await setup_playing_player(**{CONF_STATE_TEMPLATE: "{{ states('input_select.player_state') }}"})

    await set_child_state(hass, "input_select.player_state", "paused")

    assert hass.states.get(PLAYER).state == MediaPlayerState.PAUSED

    await set_child_state(hass, "input_select.player_state", "playing")

    assert hass.states.get(PLAYER).state == MediaPlayerState.PLAYING


async def test_templates_are_refreshed_when_home_assistant_starts(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
) -> None:
    """Templates rendered before startup are refreshed on the start event."""
    hass.set_state(CoreState.not_running)
    hass.states.async_set("input_select.player_state", "playing")

    await setup_player(
        **{CONF_STATE_TEMPLATE: "{{ states('input_select.player_state') }}"},
    )

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()

    assert hass.states.get(PLAYER).state == MediaPlayerState.PLAYING


async def test_templates_are_rendered_when_set_up_after_startup(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
) -> None:
    """A player set up while Home Assistant runs (e.g. a reload) renders its templates at once."""
    hass.states.async_set("input_select.player_state", "playing")

    await setup_player(
        **{CONF_STATE_TEMPLATE: "{{ states('input_select.player_state') }}"},
    )

    assert hass.states.get(PLAYER).state == MediaPlayerState.PLAYING


async def test_active_child_template_selects_the_child(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """The active child template picks the child, bypassing the state ranking."""
    await setup_playing_player(
        **{
            CONF_CHILDREN: [CHILD_TV, CHILD_SPEAKER],
            CONF_ACTIVE_CHILD_TEMPLATE: "{{ states('input_text.active_child') }}",
        },
    )

    await set_child_state(hass, CHILD_SPEAKER, MediaPlayerState.OFF)
    await set_child_state(hass, "input_text.active_child", CHILD_SPEAKER)

    state = hass.states.get(PLAYER)
    assert state.attributes[ATTR_ACTIVE_CHILD] == CHILD_SPEAKER
    assert state.state == MediaPlayerState.OFF


IGNORE_UNKNOWN = {CONF_IGNORE_SEASON_EPISODE_UNKNOWN: True}


@pytest.mark.parametrize(
    ("options", "attribute", "value", "expected"),
    [
        # The option is left out, not set to False: this pins its default.
        pytest.param({}, ATTR_MEDIA_SEASON, -1, -1, id="default_keeps_season"),
        pytest.param(IGNORE_UNKNOWN, ATTR_MEDIA_SEASON, -1, ABSENT, id="enabled_hides_season_int"),
        pytest.param(IGNORE_UNKNOWN, ATTR_MEDIA_EPISODE, "-1", ABSENT, id="enabled_hides_episode_str"),
        pytest.param(IGNORE_UNKNOWN, ATTR_MEDIA_EPISODE, "2", "2", id="enabled_keeps_known"),
    ],
)
async def test_unknown_season_and_episode(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
    options: dict[str, Any],
    attribute: str,
    value: Any,
    expected: Any,
) -> None:
    """A -1 season or episode is only hidden with the option, and the option leaves real values alone."""
    await setup_playing_player(tv_attributes={attribute: value}, **options)

    assert hass.states.get(PLAYER).attributes.get(attribute, ABSENT) == expected


async def test_unknown_season_from_an_override_is_hidden_when_enabled(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """The option also applies to a season read through an attribute override."""
    await setup_playing_player(
        **{
            CONF_ATTRS: {ATTR_MEDIA_SEASON: f"{CHILD_SPEAKER}|{ATTR_MEDIA_SEASON}"},
            CONF_IGNORE_SEASON_EPISODE_UNKNOWN: True,
        },
    )

    await set_child_state(hass, CHILD_SPEAKER, MediaPlayerState.PLAYING, **{ATTR_MEDIA_SEASON: -1})

    assert ATTR_MEDIA_SEASON not in hass.states.get(PLAYER).attributes


def refreshable_child(side_effect: Any = None) -> Mock:
    """Build a stand-in child entity whose forced refreshes are recorded."""
    target = Mock()
    target.async_update_ha_state = AsyncMock(side_effect=side_effect)
    return target


async def fire_refresh(hass: HomeAssistant, target: Mock | None, times: int = 1) -> Mock:
    """Move the clock past the active child refresh interval, once or several times.

    The media_player component's entity lookup returns `target` meanwhile; the
    patched lookup is returned so the test can check which entity was asked for.
    """
    component = hass.data[MEDIA_PLAYER_DOMAIN]
    start = dt_util.utcnow()
    with patch.object(component, "get_entity", return_value=target) as get_entity:
        for interval in range(1, times + 1):
            async_fire_time_changed(hass, start + interval * (REFRESH_ACTIVE_CHILD_INTERVAL + timedelta(seconds=1)))
            await hass.async_block_till_done()
    return get_entity


@pytest.mark.parametrize(
    ("options", "child_state"),
    [
        # The option is left out, not set to False: this pins its default.
        pytest.param({}, MediaPlayerState.PLAYING, id="off_by_default"),
        pytest.param({CONF_REFRESH_ACTIVE_CHILD: True}, MediaPlayerState.PAUSED, id="paused"),
        pytest.param({CONF_REFRESH_ACTIVE_CHILD: True}, MediaPlayerState.IDLE, id="idle"),
        pytest.param({CONF_REFRESH_ACTIVE_CHILD: True}, MediaPlayerState.OFF, id="off"),
    ],
)
async def test_active_child_is_not_refreshed(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
    options: dict[str, Any],
    child_state: MediaPlayerState,
) -> None:
    """Without the option, or while the child is not playing, the player never asks it to refresh."""
    await setup_player(**{CONF_CHILDREN: [CHILD_TV]}, **options)
    await set_child_state(hass, CHILD_TV, child_state)

    target = refreshable_child()
    await fire_refresh(hass, target)

    target.async_update_ha_state.assert_not_awaited()


async def test_playing_active_child_is_refreshed_and_the_title_follows(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
) -> None:
    """Only the playing active child is forced to refresh, and its new title reaches the player."""
    await setup_player(**{CONF_CHILDREN: [CHILD_SPEAKER, CHILD_TV], CONF_REFRESH_ACTIVE_CHILD: True})
    await set_child_state(hass, CHILD_SPEAKER, MediaPlayerState.PAUSED)
    await set_child_state(hass, CHILD_TV, MediaPlayerState.PLAYING, **{ATTR_MEDIA_TITLE: "Old programme"})
    assert hass.states.get(PLAYER).attributes[ATTR_MEDIA_TITLE] == "Old programme"

    async def _publish_new_title(**_kwargs: Any) -> None:
        # A forced refresh makes the child publish what it now plays
        hass.states.async_set(CHILD_TV, MediaPlayerState.PLAYING, {ATTR_MEDIA_TITLE: "New programme"})

    target = refreshable_child(_publish_new_title)
    get_entity = await fire_refresh(hass, target)

    assert get_entity.call_args_list == [call(CHILD_TV)]
    target.async_update_ha_state.assert_awaited_once_with(force_refresh=True)
    assert hass.states.get(PLAYER).attributes[ATTR_MEDIA_TITLE] == "New programme"


async def test_active_child_without_an_entity_is_skipped(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """A child that is only a state (no entity object behind it) cannot be refreshed."""
    await setup_playing_player(**{CONF_REFRESH_ACTIVE_CHILD: True})

    get_entity = await fire_refresh(hass, None)

    assert get_entity.call_count == 1


async def test_a_failing_refresh_does_not_stop_the_next_ones(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A child raising on refresh is logged and the next interval still refreshes it."""
    await setup_playing_player(**{CONF_REFRESH_ACTIVE_CHILD: True})

    target = refreshable_child(RuntimeError("boom"))
    with caplog.at_level("DEBUG"):
        await fire_refresh(hass, target, times=2)

    assert target.async_update_ha_state.await_count == 2
    assert f"refreshing {CHILD_TV} failed" in caplog.text


async def test_refresh_stops_when_the_player_is_removed(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """Unloading the entry removes the interval."""
    entry = await setup_playing_player(**{CONF_REFRESH_ACTIVE_CHILD: True})

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    target = refreshable_child()
    await fire_refresh(hass, target)

    target.async_update_ha_state.assert_not_awaited()


async def test_active_child_attributes_are_published(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """The player republishes the attributes of its active child, and exposes the rest as properties."""
    await setup_playing_player(tv_attributes=CHILD_ATTRIBUTES)

    attributes = hass.states.get(PLAYER).attributes
    published = {key: value for key, value in CHILD_ATTRIBUTES.items() if key not in CHILD_ONLY_ATTRIBUTES}
    assert {key: attributes.get(key, ABSENT) for key in published} == published

    player = get_player(hass)
    assert player.assumed_state is True
    assert player.source_list == ["HDMI 1", "HDMI 2"]
    assert player.sound_mode_list == ["Movie", "Music"]
    # The entity picture is the child's picture, not a re-proxied one.
    assert player.entity_picture == player.media_image_url == "https://example.com/cover.png"


async def test_attributes_are_empty_without_an_active_child(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
) -> None:
    """Every child-backed attribute reads as None when no child is active."""
    await setup_player(**{CONF_CHILDREN: [CHILD_TV]})

    player = get_player(hass)
    assert player.assumed_state is None
    assert player.volume_level is None
    assert player.media_title is None
    assert player.source_list is None
    assert player.extra_state_attributes == {}


@pytest.mark.parametrize(
    ("override", "other_states", "attribute", "expected"),
    [
        pytest.param(
            {ATTR_MEDIA_VOLUME_LEVEL: "number.amplifier_volume"},
            {"number.amplifier_volume": ("0.8", {})},
            ATTR_MEDIA_VOLUME_LEVEL,
            0.8,
            id="state",
        ),
        pytest.param(
            {ATTR_MEDIA_TITLE: f"{CHILD_SPEAKER}|{ATTR_MEDIA_TITLE}"},
            {CHILD_SPEAKER: (MediaPlayerState.PLAYING, {ATTR_MEDIA_TITLE: "Another title"})},
            ATTR_MEDIA_TITLE,
            "Another title",
            id="entity_attribute",
        ),
        # The first entity has no state and the second one no title, so the
        # title comes from the third one.
        pytest.param(
            {ATTR_MEDIA_TITLE: f"media_player.missing-{CHILD_SPEAKER}-{CHILD_TV}|{ATTR_MEDIA_TITLE}"},
            {CHILD_SPEAKER: (MediaPlayerState.OFF, {})},
            ATTR_MEDIA_TITLE,
            "A title",
            id="fall_through",
        ),
        pytest.param(
            {ATTR_MEDIA_TITLE: f"media_player.missing|{ATTR_MEDIA_TITLE}"},
            {},
            ATTR_MEDIA_TITLE,
            ABSENT,
            id="no_match",
        ),
        # An override with no entity_id (an entry edited by hand) is ignored:
        # the attribute still comes from the active child.
        pytest.param(
            {ATTR_MEDIA_TITLE: f"|{ATTR_MEDIA_TITLE}"},
            {},
            ATTR_MEDIA_TITLE,
            "A title",
            id="not_an_entity_id",
        ),
    ],
)
async def test_attribute_override(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
    override: dict[str, str],
    other_states: dict[str, tuple[str, dict[str, Any]]],
    attribute: str,
    expected: Any,
) -> None:
    """An attribute override reads another entity's state or attribute, trying the entities in order."""
    await setup_playing_player(tv_attributes=CHILD_ATTRIBUTES, **{CONF_ATTRS: override})

    for entity_id, (state, attributes) in other_states.items():
        await set_child_state(hass, entity_id, state, **attributes)

    assert hass.states.get(PLAYER).attributes.get(attribute, ABSENT) == expected


@pytest.mark.parametrize("volume", ["not-a-number", None])
async def test_unparseable_volume_level_reads_as_none(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
    volume: Any,
) -> None:
    """A volume level that isn't a number is dropped rather than crashing."""
    await setup_playing_player(tv_attributes={ATTR_MEDIA_VOLUME_LEVEL: volume})

    assert get_player(hass).volume_level is None


@pytest.mark.parametrize(
    ("muted", "expected"),
    [(True, True), (STATE_ON, True), (False, False), ("anything else", False), (None, False)],
)
async def test_is_volume_muted(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
    muted: Any,
    expected: bool,
) -> None:
    """Only True and "on" count as muted."""
    await setup_playing_player(tv_attributes={ATTR_MEDIA_VOLUME_MUTED: muted})

    assert get_player(hass).is_volume_muted is expected


async def test_media_position_updated_at_is_forwarded(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """The position timestamp of the active child is forwarded as-is."""
    updated_at = dt_util.utcnow()

    await setup_playing_player(tv_attributes={ATTR_MEDIA_POSITION_UPDATED_AT: updated_at})

    assert get_player(hass).media_position_updated_at == updated_at


@pytest.mark.parametrize(
    ("picture", "proxied"),
    [
        ("http://example.com/cover.png", True),
        ("https://example.com/cover.png", False),
        ("/api/media_player_proxy/media_player.living_room_tv", False),
    ],
)
async def test_only_plain_http_pictures_are_proxied_locally(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
    picture: str,
    proxied: bool,
) -> None:
    """Only a remote http picture is republished through the local proxy."""
    await setup_playing_player(tv_attributes={ATTR_ENTITY_PICTURE: picture})

    attributes = hass.states.get(PLAYER).attributes
    assert attributes.get(ATTR_ENTITY_PICTURE_LOCAL, "").startswith("/api/media_player_proxy/") is proxied


async def test_supported_features_come_from_the_active_child(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """The child's own features are forwarded, minus the ones we re-derive and the hidden ones."""
    await setup_playing_player(
        tv_attributes={
            ATTR_SUPPORTED_FEATURES: MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.GROUPING
            | MediaPlayerEntityFeature.BROWSE_MEDIA
            | MediaPlayerEntityFeature.NEXT_TRACK
            | MediaPlayerEntityFeature.VOLUME_SET,
        },
        # Hidden feature names are matched case-insensitively.
        **{CONF_HIDDEN_FEATURES: ["next_track", "VOLUME_SET"]},
    )

    # Grouping and browsing are only offered when this integration can back them.
    assert get_player(hass).supported_features == MediaPlayerEntityFeature.PLAY


# Commands that advertise their feature on their own.
PLAIN_COMMAND_FEATURES = [
    (SERVICE_TURN_ON, MediaPlayerEntityFeature.TURN_ON),
    (SERVICE_TURN_OFF, MediaPlayerEntityFeature.TURN_OFF),
    (SERVICE_MEDIA_PLAY_PAUSE, MediaPlayerEntityFeature.PLAY | MediaPlayerEntityFeature.PAUSE),
    (SERVICE_MEDIA_PLAY, MediaPlayerEntityFeature.PLAY),
    (SERVICE_MEDIA_PAUSE, MediaPlayerEntityFeature.PAUSE),
    (SERVICE_MEDIA_STOP, MediaPlayerEntityFeature.STOP),
    (SERVICE_MEDIA_NEXT_TRACK, MediaPlayerEntityFeature.NEXT_TRACK),
    (SERVICE_MEDIA_PREVIOUS_TRACK, MediaPlayerEntityFeature.PREVIOUS_TRACK),
    (SERVICE_VOLUME_UP, MediaPlayerEntityFeature.VOLUME_STEP),
    (SERVICE_VOLUME_DOWN, MediaPlayerEntityFeature.VOLUME_STEP),
    (SERVICE_VOLUME_SET, MediaPlayerEntityFeature.VOLUME_SET),
    ("join", MediaPlayerEntityFeature.GROUPING),
    ("play_media", MediaPlayerEntityFeature.PLAY_MEDIA),
    ("clear_playlist", MediaPlayerEntityFeature.CLEAR_PLAYLIST),
]

# Commands whose current value is read from an attribute override: they only
# advertise their feature when that override is configured too.
ATTRIBUTE_COMMAND_FEATURES = [
    (SERVICE_VOLUME_MUTE, ATTR_MEDIA_VOLUME_MUTED, MediaPlayerEntityFeature.VOLUME_MUTE),
    ("select_source", ATTR_INPUT_SOURCE_LIST, MediaPlayerEntityFeature.SELECT_SOURCE),
    ("select_sound_mode", ATTR_SOUND_MODE_LIST, MediaPlayerEntityFeature.SELECT_SOUND_MODE),
    (SERVICE_SHUFFLE_SET, ATTR_MEDIA_SHUFFLE, MediaPlayerEntityFeature.SHUFFLE_SET),
    (SERVICE_REPEAT_SET, ATTR_MEDIA_REPEAT, MediaPlayerEntityFeature.REPEAT_SET),
]


@pytest.mark.parametrize(
    ("command", "attributes", "feature", "advertised"),
    [pytest.param(command, {}, feature, True, id=command) for command, feature in PLAIN_COMMAND_FEATURES]
    + [
        pytest.param(
            command,
            {attribute: CHILD_TV} if with_override else {},
            feature,
            with_override,
            id=f"{command}-{'with' if with_override else 'without'}_override",
        )
        for command, attribute, feature in ATTRIBUTE_COMMAND_FEATURES
        for with_override in (True, False)
    ],
)
async def test_commands_add_supported_features(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
    command: str,
    attributes: dict[str, str],
    feature: MediaPlayerEntityFeature,
    advertised: bool,
) -> None:
    """A configured command advertises the feature it implements, once its attribute override is there if it needs one."""
    await setup_player(
        **{
            CONF_COMMANDS: {command: override_command(f"{MEDIA_PLAYER_DOMAIN}.{command}")},
            CONF_ATTRS: attributes,
        },
    )

    assert (feature in get_player(hass).supported_features) is advertised


async def test_hidden_features_win_over_the_derived_features(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
) -> None:
    """Features added by commands or the browse entity are hidden too, an unknown name hides nothing."""
    await setup_player(
        **{
            CONF_BROWSE_MEDIA_ENTITY: CHILD_SPEAKER,
            CONF_COMMANDS: {
                SERVICE_VOLUME_SET: override_command(f"{MEDIA_PLAYER_DOMAIN}.{SERVICE_VOLUME_SET}"),
                SERVICE_TURN_ON: override_command(f"{MEDIA_PLAYER_DOMAIN}.{SERVICE_TURN_ON}"),
                "join": override_command(f"{MEDIA_PLAYER_DOMAIN}.join"),
            },
            # "not_a_feature" stands for an entry edited by hand: it must not break the setup.
            CONF_HIDDEN_FEATURES: ["volume_set", "browse_media", "grouping", "not_a_feature"],
        },
    )

    assert get_player(hass).supported_features == MediaPlayerEntityFeature.TURN_ON


@pytest.mark.parametrize(
    ("hidden_features", "expectation", "expected_calls"),
    [
        pytest.param(["next_track"], pytest.raises(ServiceNotSupported), 0, id="hidden"),
        pytest.param([], nullcontext(), 1, id="visible"),
    ],
)
async def test_hidden_feature_makes_home_assistant_refuse_the_matching_action(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
    hidden_features: list[str],
    expectation: AbstractContextManager[Any],
    expected_calls: int,
) -> None:
    """The action of a hidden feature is refused even if a command is configured for it, and runs otherwise."""
    await setup_player(
        **{
            CONF_COMMANDS: {SERVICE_MEDIA_NEXT_TRACK: override_command("script.turn_on", "script.next")},
            CONF_HIDDEN_FEATURES: hidden_features,
        },
    )
    calls = async_mock_service(hass, "script", SERVICE_TURN_ON)

    with expectation:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            SERVICE_MEDIA_NEXT_TRACK,
            {ATTR_ENTITY_ID: PLAYER},
            blocking=True,
        )

    assert len(calls) == expected_calls


async def test_browse_media_entity_advertises_browsing(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
) -> None:
    """Configuring a browse media entity turns the browse feature back on."""
    await setup_player(**{CONF_BROWSE_MEDIA_ENTITY: CHILD_SPEAKER})

    assert MediaPlayerEntityFeature.BROWSE_MEDIA in get_player(hass).supported_features


@pytest.mark.parametrize(
    ("method", "arguments", "service", "expected_data"),
    [
        ("async_turn_on", (), SERVICE_TURN_ON, {}),
        ("async_turn_off", (), SERVICE_TURN_OFF, {}),
        ("async_media_play", (), SERVICE_MEDIA_PLAY, {}),
        ("async_media_pause", (), SERVICE_MEDIA_PAUSE, {}),
        ("async_media_stop", (), SERVICE_MEDIA_STOP, {}),
        ("async_media_play_pause", (), SERVICE_MEDIA_PLAY_PAUSE, {}),
        ("async_media_next_track", (), SERVICE_MEDIA_NEXT_TRACK, {}),
        ("async_media_previous_track", (), SERVICE_MEDIA_PREVIOUS_TRACK, {}),
        ("async_volume_up", (), SERVICE_VOLUME_UP, {}),
        ("async_volume_down", (), SERVICE_VOLUME_DOWN, {}),
        ("async_clear_playlist", (), "clear_playlist", {}),
        ("async_unjoin_player", (), "unjoin", {}),
        ("async_mute_volume", (True,), SERVICE_VOLUME_MUTE, {ATTR_MEDIA_VOLUME_MUTED: True}),
        ("async_set_volume_level", (0.4,), SERVICE_VOLUME_SET, {ATTR_MEDIA_VOLUME_LEVEL: 0.4}),
        ("async_media_seek", (12,), SERVICE_MEDIA_SEEK, {"seek_position": 12}),
        ("async_set_shuffle", (True,), SERVICE_SHUFFLE_SET, {ATTR_MEDIA_SHUFFLE: True}),
        ("async_set_repeat", (RepeatMode.ONE,), SERVICE_REPEAT_SET, {ATTR_MEDIA_REPEAT: RepeatMode.ONE}),
        ("async_select_source", ("HDMI 2",), "select_source", {ATTR_INPUT_SOURCE: "HDMI 2"}),
        ("async_select_sound_mode", ("Music",), "select_sound_mode", {ATTR_SOUND_MODE: "Music"}),
        (
            "async_play_media",
            (MediaType.MUSIC, "content-id"),
            "play_media",
            {ATTR_MEDIA_CONTENT_TYPE: MediaType.MUSIC, ATTR_MEDIA_CONTENT_ID: "content-id"},
        ),
    ],
)
async def test_commands_are_forwarded_to_the_active_child(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
    method: str,
    arguments: tuple[Any, ...],
    service: str,
    expected_data: dict[str, Any],
) -> None:
    """Without an override, a command is sent to the active child."""
    await setup_playing_player()
    calls = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, service)

    await call_player(hass, method, *arguments)

    assert len(calls) == 1
    assert calls[0].data == {ATTR_ENTITY_ID: CHILD_TV, **expected_data}


async def test_commands_are_dropped_without_an_active_child(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
) -> None:
    """With no active child and no override there is nothing to call."""
    await setup_player(**{CONF_CHILDREN: [CHILD_TV]})
    calls = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, SERVICE_TURN_ON)

    await call_player(hass, "async_turn_on")

    assert not calls


async def test_override_replaces_the_child_call(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """A command override is called instead of the active child."""
    await setup_playing_player(**{CONF_COMMANDS: {SERVICE_TURN_ON: override_command("script.turn_on", "script.start")}})
    media_player_calls = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, SERVICE_TURN_ON)
    script_calls = async_mock_service(hass, "script", SERVICE_TURN_ON)

    await call_player(hass, "async_turn_on")

    assert not media_player_calls
    assert len(script_calls) == 1
    assert script_calls[0].data[ATTR_ENTITY_ID] == ["script.start"]


@pytest.mark.parametrize(
    ("command", "called_action", "expected_data"),
    [
        # An override onto the same media_player action keeps the call's data.
        pytest.param(
            override_command(f"{MEDIA_PLAYER_DOMAIN}.{SERVICE_VOLUME_SET}"),
            f"{MEDIA_PLAYER_DOMAIN}.{SERVICE_VOLUME_SET}",
            {ATTR_ENTITY_ID: [CHILD_SPEAKER], ATTR_MEDIA_VOLUME_LEVEL: 0.5},
            id="pass_through",
        ),
        pytest.param(
            {**override_command(f"{MEDIA_PLAYER_DOMAIN}.{SERVICE_VOLUME_SET}"), "data": {ATTR_MEDIA_VOLUME_LEVEL: 0.1}},
            f"{MEDIA_PLAYER_DOMAIN}.{SERVICE_VOLUME_SET}",
            {ATTR_ENTITY_ID: [CHILD_SPEAKER], ATTR_MEDIA_VOLUME_LEVEL: 0.1},
            id="explicit_data_wins",
        ),
        pytest.param(
            {"service": f"{MEDIA_PLAYER_DOMAIN}.{SERVICE_VOLUME_SET}", "target": {ATTR_ENTITY_ID: CHILD_SPEAKER}},
            f"{MEDIA_PLAYER_DOMAIN}.{SERVICE_VOLUME_SET}",
            {ATTR_ENTITY_ID: [CHILD_SPEAKER], ATTR_MEDIA_VOLUME_LEVEL: 0.5},
            id="legacy_service_key",
        ),
        pytest.param(
            override_command("{{ 'media_player.volume_set' }}"),
            f"{MEDIA_PLAYER_DOMAIN}.{SERVICE_VOLUME_SET}",
            {ATTR_ENTITY_ID: [CHILD_SPEAKER]},
            id="templated_action",
        ),
        # The call's own data would be rejected as extra keys by number.set_value.
        pytest.param(
            {
                **override_command("number.set_value", "number.amplifier_volume"),
                "data": {"value": "{{ volume_level * 100 }}"},
            },
            "number.set_value",
            {ATTR_ENTITY_ID: ["number.amplifier_volume"], "value": 50.0},
            id="other_domain",
        ),
    ],
)
async def test_volume_set_override_data(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
    command: dict[str, Any],
    called_action: str,
    expected_data: dict[str, Any],
) -> None:
    """Only a plain override onto the same action gets the call's data, under the override's own data."""
    await setup_playing_player(**{CONF_COMMANDS: {SERVICE_VOLUME_SET: command}})
    calls = async_mock_service(hass, *called_action.split("."))

    await call_player(hass, "async_set_volume_level", 0.5)

    assert len(calls) == 1
    assert calls[0].data == expected_data


async def test_override_without_a_target_uses_the_active_child(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """An override that names no target falls back to the active child."""
    await setup_playing_player(
        **{CONF_COMMANDS: {SERVICE_TURN_ON: {"action": f"{MEDIA_PLAYER_DOMAIN}.{SERVICE_TURN_ON}"}}},
    )
    calls = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, SERVICE_TURN_ON)

    await call_player(hass, "async_turn_on")

    assert calls[0].data[ATTR_ENTITY_ID] == [CHILD_TV]


async def test_seek_ignores_command_overrides(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """media_seek always goes to the active child."""
    await setup_playing_player(
        **{CONF_COMMANDS: {SERVICE_MEDIA_SEEK: override_command("script.turn_on", "script.seek")}}
    )
    calls = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, SERVICE_MEDIA_SEEK)
    script_calls = async_mock_service(hass, "script", SERVICE_TURN_ON)

    await call_player(hass, "async_media_seek", 30)

    assert not script_calls
    assert calls[0].data[ATTR_ENTITY_ID] == CHILD_TV


async def test_toggle_uses_its_override(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """A toggle command is used instead of turning on or off."""
    await setup_playing_player(
        **{CONF_COMMANDS: {SERVICE_TOGGLE: override_command("script.turn_on", "script.toggle_everything")}},
    )
    script_calls = async_mock_service(hass, "script", SERVICE_TURN_ON)

    await call_player(hass, "async_toggle")

    assert len(script_calls) == 1
    assert script_calls[0].data[ATTR_ENTITY_ID] == ["script.toggle_everything"]


async def test_toggle_without_an_override_turns_on_or_off(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """Without a toggle command, toggling delegates to turn_on/turn_off."""
    await setup_playing_player()
    turn_off_calls = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, SERVICE_TURN_OFF)

    await call_player(hass, "async_toggle")

    assert len(turn_off_calls) == 1
    assert turn_off_calls[0].data[ATTR_ENTITY_ID] == CHILD_TV


async def test_join_resolves_virtual_group_members(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """Joining maps other universal players onto their own active child."""
    await setup_playing_player(**{CONF_COMMANDS: {"join": override_command(f"{MEDIA_PLAYER_DOMAIN}.join", CHILD_TV)}})
    await set_child_state(
        hass,
        "media_player.kitchen_universal",
        MediaPlayerState.PLAYING,
        **{ATTR_ACTIVE_CHILD: CHILD_SPEAKER},
    )
    calls = async_mock_service(hass, MEDIA_PLAYER_DOMAIN, "join")

    await call_player(hass, "async_join_players", ["media_player.kitchen_universal", "media_player.a_real_speaker"])

    assert len(calls) == 1
    assert calls[0].data[ATTR_GROUP_MEMBERS] == [CHILD_SPEAKER, "media_player.a_real_speaker"]


async def test_group_members_are_mapped_back_to_virtual_players(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """The group the child reports is expressed with the virtual players."""
    await setup_playing_player(
        tv_attributes={ATTR_GROUP_MEMBERS: [CHILD_TV, CHILD_SPEAKER, "media_player.a_real_speaker"]}
    )
    await set_child_state(
        hass,
        "media_player.kitchen_universal",
        MediaPlayerState.PLAYING,
        **{ATTR_ACTIVE_CHILD: CHILD_SPEAKER},
    )

    assert get_player(hass).group_members == [
        PLAYER,
        "media_player.kitchen_universal",
        "media_player.a_real_speaker",
    ]


@pytest.mark.parametrize("members", [None, []])
async def test_group_members_without_a_group(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
    members: list[str] | None,
) -> None:
    """A child that reports no group is passed straight through."""
    await setup_playing_player(tv_attributes={ATTR_GROUP_MEMBERS: members})

    assert get_player(hass).group_members == members


def build_browse_media_entity(browsed: BrowseMedia | None = None) -> Mock:
    """Build a stand-in media player entity that can browse media."""
    entity = Mock()
    entity.async_browse_media = AsyncMock(return_value=browsed)
    return entity


async def test_browse_media_uses_the_configured_entity(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """Browsing is delegated to the configured browse media entity."""
    await setup_playing_player(**{CONF_BROWSE_MEDIA_ENTITY: CHILD_SPEAKER})

    browsed = BrowseMedia(
        media_class=MediaClass.DIRECTORY,
        media_content_id="library",
        media_content_type=MediaType.MUSIC,
        title="Library",
        can_play=False,
        can_expand=True,
    )
    target = build_browse_media_entity(browsed)

    player = get_player(hass)
    component = hass.data[MEDIA_PLAYER_DOMAIN]
    with patch.object(component, "get_entity", return_value=target) as get_entity:
        result = await player.async_browse_media(MediaType.MUSIC, "library")

    assert result is browsed
    assert get_entity.call_args.args == (CHILD_SPEAKER,)
    assert target.async_browse_media.await_args.args == (MediaType.MUSIC, "library")


async def test_browse_media_falls_back_to_the_active_child(
    hass: HomeAssistant,
    setup_playing_player: SetupPlayingPlayer,
) -> None:
    """Without a configured entity, browsing goes to the active child."""
    await setup_playing_player()

    target = build_browse_media_entity()

    player = get_player(hass)
    component = hass.data[MEDIA_PLAYER_DOMAIN]
    with patch.object(component, "get_entity", return_value=target) as get_entity:
        await player.async_browse_media()

    assert get_entity.call_args.args == (CHILD_TV,)


@pytest.mark.parametrize(
    "browse_media_entity",
    [
        pytest.param(None, id="nothing_configured"),
        pytest.param("media_player.not_loaded", id="not_loaded"),
        # An entry imported before the schema checked it: ignored, not advertised.
        pytest.param("not an entity id", id="not_an_entity_id"),
    ],
)
async def test_browse_media_without_a_target(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
    browse_media_entity: str | None,
) -> None:
    """Browsing with nothing (valid) to browse and no active child raises rather than crashing."""
    await setup_player(**{CONF_CHILDREN: [CHILD_TV], CONF_BROWSE_MEDIA_ENTITY: browse_media_entity})

    with pytest.raises(NotImplementedError):
        await get_player(hass).async_browse_media()


async def test_async_update_refreshes_the_active_child(
    hass: HomeAssistant,
    setup_player: SetupPlayer,
) -> None:
    """The manual update entry point re-resolves the active child."""
    await setup_player(**{CONF_CHILDREN: [CHILD_TV]})

    # Set the state without letting the player see the event.
    hass.states.async_set(CHILD_TV, MediaPlayerState.PLAYING, {})

    player = get_player(hass)
    await player.async_update()

    assert player.extra_state_attributes == {ATTR_ACTIVE_CHILD: CHILD_TV}


async def test_yaml_platform_setup_starts_an_import_flow(hass: HomeAssistant) -> None:
    """The deprecated YAML platform only hands its config to the import flow."""
    config = {CONF_NAME: "Imported player", CONF_CHILDREN: [CHILD_TV]}

    with patch.object(hass.config_entries.flow, "async_init") as async_init:
        await async_setup_platform(hass, config, None)
        await hass.async_block_till_done()

    assert async_init.call_args.args == (DOMAIN,)
    assert async_init.call_args.kwargs["context"] == {"source": SOURCE_IMPORT}
    assert async_init.call_args.kwargs["data"] == config
