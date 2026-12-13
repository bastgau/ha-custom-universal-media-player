"""Tests for the custom universal media player config flow.

The pure helpers of the config flow module, which need no Home Assistant
instance, are tested in test_config_flow_helpers.py.
"""

# These tests exercise the private helpers of the config flow module directly.
# pylint: disable=protected-access

from typing import Any, cast

from custom_components.custom_universal_media_player.config_flow import (
    CustomUniversalMediaPlayerConfigFlow,
    _action_field,
    _category_section,
    _entity_field,
    _find_unknown_command_actions,
    _find_unknown_command_entities,
)
from custom_components.custom_universal_media_player.const import (
    CONF_ACTIVE_CHILD_TEMPLATE,
    CONF_ATTRS,
    CONF_BROWSE_MEDIA_ENTITY,
    CONF_CHILDREN,
    CONF_COMMANDS,
    CONF_DEVICE_CLASS_NONE,
    CONF_EXPORT,
    CONF_HIDDEN_FEATURES,
    CONF_IGNORE_SEASON_EPISODE_UNKNOWN,
    CONF_REFRESH_ACTIVE_CHILD,
    DOMAIN,
)
from custom_components.custom_universal_media_player.media_player import PLATFORM_SCHEMA
import probatio
import pytest
import yaml

from homeassistant.components.media_player.const import (
    ATTR_INPUT_SOURCE_LIST,
    ATTR_MEDIA_VOLUME_MUTED,
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerDeviceClass,
    MediaPlayerEntityFeature,
)
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_SUPPORTED_FEATURES,
    CONF_DEVICE_CLASS,
    CONF_NAME,
    CONF_STATE_TEMPLATE,
    CONF_UNIQUE_ID,
    SERVICE_TURN_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import config_validation as cv, issue_registry as ir

from .conftest import CHILD_SPEAKER, CHILD_TV, build_config_entry

ALL_FEATURES = (
    MediaPlayerEntityFeature.TURN_ON
    | MediaPlayerEntityFeature.TURN_OFF
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.SELECT_SOURCE
)

# The guided picker's power section, filled in to turn the TV on.
POWER_TURN_ON = {
    _entity_field(SERVICE_TURN_ON): CHILD_TV,
    _action_field(SERVICE_TURN_ON): f"{MEDIA_PLAYER_DOMAIN}.{SERVICE_TURN_ON}",
}

SOURCE_LIST_OVERRIDE = {ATTR_INPUT_SOURCE_LIST: f"{CHILD_TV}|{ATTR_INPUT_SOURCE_LIST}"}


def media_player_command(action: str = SERVICE_TURN_ON, entity: Any = CHILD_TV, **extra: Any) -> dict[str, Any]:
    """Build a command targeting an entity; an action without a domain is a media_player one."""
    return {
        "action": action if "." in action else f"{MEDIA_PLAYER_DOMAIN}.{action}",
        "target": {"entity_id": entity},
        **extra,
    }


# Commands both the editor's schema and the step itself reject, as
# (submitted, error, problem): problem is None when the error says it all.
INVALID_COMMANDS = [
    pytest.param(["turn_on"], "invalid_yaml", None, id="not_a_mapping"),
    pytest.param({SERVICE_TURN_ON: "not-a-command"}, "invalid_action", None, id="not_a_command"),
    pytest.param(
        {"turn_onn": media_player_command()}, "invalid_commands", "unknown command(s): turn_onn", id="unknown_key"
    ),
    pytest.param(
        {SERVICE_TURN_ON: media_player_command(entity="media_player.nope")},
        "invalid_commands",
        "unknown entity/entities: media_player.nope",
        id="unknown_entity",
    ),
]


@pytest.fixture(autouse=True)
async def setup_environment(
    hass: HomeAssistant,
    enable_custom_integrations: None,  # pylint: disable=unused-argument
    media_player_component: None,  # pylint: disable=unused-argument
) -> None:
    """Make the integration loadable and register the media_player actions."""
    hass.states.async_set(
        CHILD_TV,
        "off",
        {
            ATTR_SUPPORTED_FEATURES: ALL_FEATURES,
            ATTR_DEVICE_CLASS: MediaPlayerDeviceClass.TV,
        },
    )
    hass.states.async_set(
        CHILD_SPEAKER,
        "off",
        {
            ATTR_SUPPORTED_FEATURES: ALL_FEATURES,
            ATTR_DEVICE_CLASS: MediaPlayerDeviceClass.SPEAKER,
        },
    )


async def submit_user_step(hass: HomeAssistant, children: list[str] | None = None) -> dict[str, Any]:
    """Start a flow and submit its first step, which leads to the device class step."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_NAME: "Test player", CONF_CHILDREN: [CHILD_TV, CHILD_SPEAKER] if children is None else children},
    )
    assert result["step_id"] == "device_class"

    return cast("dict[str, Any]", result)


async def start_flow(
    hass: HomeAssistant,
    children: list[str] | None = None,
    device_class: str = CONF_DEVICE_CLASS_NONE,
) -> str:
    """Walk the first two steps and stop on the configuration menu."""
    result = await submit_user_step(hass, children)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_DEVICE_CLASS: device_class})
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "config_menu"

    return result["flow_id"]


async def choose(hass: HomeAssistant, flow_id: str, step: str) -> dict[str, Any]:
    """Pick an option in a menu."""
    return cast("dict[str, Any]", await hass.config_entries.flow.async_configure(flow_id, {"next_step_id": step}))


async def store_commands(hass: HomeAssistant, flow_id: str, commands: dict[str, Any]) -> dict[str, Any]:
    """Submit commands through the YAML editor, from the configuration menu."""
    await choose(hass, flow_id, "config_custom")
    return cast("dict[str, Any]", await hass.config_entries.flow.async_configure(flow_id, {CONF_COMMANDS: commands}))


async def schema_errors(hass: HomeAssistant, flow_id: str, user_input: dict[str, Any]) -> dict[str, Any]:
    """Submit a form the data schema rejects, and return the per-field errors."""
    with pytest.raises(InvalidData) as exc_info:
        await hass.config_entries.flow.async_configure(flow_id, user_input)
    return cast("dict[str, Any]", exc_info.value.schema_errors)


def direct_flow(hass: HomeAssistant) -> CustomUniversalMediaPlayerConfigFlow:
    """Build a flow whose steps are called directly, bypassing the data schema."""
    flow = CustomUniversalMediaPlayerConfigFlow()
    flow.hass = hass
    flow._data = {CONF_CHILDREN: [CHILD_TV, CHILD_SPEAKER]}
    return flow


def editor_suggestion(result: dict[str, Any], field: str) -> Any:
    """Read back the value suggested for a YAML editor field."""
    suggestions = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description and "suggested_value" in key.description
    }
    return suggestions[field]


def section_suggestions(result: dict[str, Any], category: str) -> dict[str, Any]:
    """Read back the values suggested for a category of the guided picker."""
    for key, value in result["data_schema"].schema.items():
        if str(key) != _category_section(category):
            continue
        return {
            str(field): field.description["suggested_value"]
            for field in value.schema.schema
            if field.description and "suggested_value" in field.description
        }
    pytest.fail(f"No section for category {category}")


@pytest.mark.parametrize(
    ("device_class", "stored"),
    [
        pytest.param(CONF_DEVICE_CLASS_NONE, None, id="no_device_class"),
        pytest.param(MediaPlayerDeviceClass.TV, MediaPlayerDeviceClass.TV, id="tv"),
    ],
)
async def test_user_flow_creates_an_entry(hass: HomeAssistant, device_class: str, stored: str | None) -> None:
    """The shortest path through the flow creates a usable entry, with the picked device class."""
    flow_id = await start_flow(hass, device_class=device_class)

    result = await choose(hass, flow_id, "config_save")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Test player"
    unique_id = result["data"][CONF_UNIQUE_ID]
    assert len(unique_id) == 32
    assert result["data"] == {
        CONF_NAME: "Test player",
        CONF_CHILDREN: [CHILD_TV, CHILD_SPEAKER],
        CONF_UNIQUE_ID: unique_id,
        CONF_DEVICE_CLASS: stored,
        CONF_ATTRS: {},
        CONF_COMMANDS: {},
    }

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].unique_id == unique_id


@pytest.mark.parametrize(
    ("children", "suggested"),
    [
        pytest.param([CHILD_TV, "media_player.second_tv", CHILD_SPEAKER], "TV", id="most_common"),
        pytest.param([], "None", id="no_children"),
    ],
)
async def test_device_class_is_suggested_from_the_children(
    hass: HomeAssistant,
    children: list[str],
    suggested: str,
) -> None:
    """The most common device class among the children is suggested, and none with nothing to go on."""
    hass.states.async_set("media_player.second_tv", "off", {ATTR_DEVICE_CLASS: MediaPlayerDeviceClass.TV})

    result = await submit_user_step(hass, children)

    assert result["description_placeholders"] == {"suggested_device_class": suggested}


async def test_children_and_device_class_can_be_edited_from_the_menu(hass: HomeAssistant) -> None:
    """Editing the children goes back through the device class step, which the menu also offers on its own."""
    flow_id = await start_flow(hass)

    result = await choose(hass, flow_id, "config_children")
    assert result["step_id"] == "children"
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_CHILDREN: [CHILD_SPEAKER]})
    assert result["step_id"] == "device_class"
    await hass.config_entries.flow.async_configure(flow_id, {CONF_DEVICE_CLASS: CONF_DEVICE_CLASS_NONE})

    result = await choose(hass, flow_id, "config_device_class")
    assert result["step_id"] == "device_class"
    await hass.config_entries.flow.async_configure(flow_id, {CONF_DEVICE_CLASS: MediaPlayerDeviceClass.SPEAKER})

    result = await choose(hass, flow_id, "config_save")
    assert result["data"][CONF_CHILDREN] == [CHILD_SPEAKER]
    assert result["data"][CONF_DEVICE_CLASS] == MediaPlayerDeviceClass.SPEAKER


async def test_guided_configuration_stores_the_picked_commands(hass: HomeAssistant) -> None:
    """The entity/action picker turns picks into commands."""
    flow_id = await start_flow(hass)

    result = await choose(hass, flow_id, "config_guided")
    assert result["step_id"] == "config_commands"

    result = await hass.config_entries.flow.async_configure(flow_id, {_category_section("power"): POWER_TURN_ON})
    assert result["type"] is FlowResultType.MENU

    result = await choose(hass, flow_id, "config_save")

    assert result["data"][CONF_COMMANDS] == {SERVICE_TURN_ON: media_player_command()}


async def test_guided_configuration_rejects_a_half_filled_command(hass: HomeAssistant) -> None:
    """Picking an entity without an action is reported as incomplete."""
    flow_id = await start_flow(hass)
    await choose(hass, flow_id, "config_guided")

    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {_category_section("power"): {_entity_field(SERVICE_TURN_ON): CHILD_TV}},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {_category_section("power"): "incomplete_command"}

    # The picked entity is kept, under the field name whose label asks for an action.
    suggestions = section_suggestions(result, "power")
    assert suggestions[_entity_field(SERVICE_TURN_ON, error=True)] == CHILD_TV
    assert _entity_field(SERVICE_TURN_ON) not in suggestions


@pytest.mark.parametrize(
    "children",
    [pytest.param([], id="no_child"), pytest.param(["media_player.dumb"], id="child_without_features")],
)
async def test_guided_configuration_needs_a_capable_child(hass: HomeAssistant, children: list[str]) -> None:
    """Without a child supporting anything, the picker is replaced by a warning menu leading back to the main one."""
    hass.states.async_set("media_player.dumb", "off", {ATTR_SUPPORTED_FEATURES: 0})
    flow_id = await start_flow(hass, children=children)

    result = await choose(hass, flow_id, "config_guided")

    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "config_guided_no_children"

    result = await choose(hass, flow_id, "config_menu")
    assert result["step_id"] == "config_menu"


@pytest.mark.parametrize(
    "custom_command",
    [
        pytest.param(media_player_command(entity=[CHILD_TV, CHILD_SPEAKER]), id="two_targets"),
        # A template is stored as its source string, and is only resolved
        # when the command is called.
        pytest.param(media_player_command(entity=f"{{{{ '{CHILD_TV}' }}}}"), id="entity_id"),
        pytest.param(media_player_command(f"{{{{ '{MEDIA_PLAYER_DOMAIN}.turn_on' }}}}"), id="action"),
    ],
)
async def test_guided_configuration_warns_before_losing_custom_commands(
    hass: HomeAssistant,
    custom_command: dict[str, Any],
) -> None:
    """A command the picker cannot express asks for confirmation first."""
    flow_id = await start_flow(hass)

    result = await store_commands(hass, flow_id, {SERVICE_TURN_ON: custom_command})
    assert result["type"] is FlowResultType.MENU

    result = await choose(hass, flow_id, "config_guided")
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "config_guided_confirm"

    result = await choose(hass, flow_id, "config_guided_proceed")
    assert result["step_id"] == "config_commands"


@pytest.mark.parametrize(
    ("step", "field", "submitted", "expected"),
    [
        # cv.SERVICE_SCHEMA normalises a single target to a list.
        pytest.param(
            "config_custom",
            CONF_COMMANDS,
            {SERVICE_TURN_ON: media_player_command()},
            {SERVICE_TURN_ON: media_player_command(entity=[CHILD_TV])},
            id="commands_normalised",
        ),
        # Templates are stored as their source, since a Template is not JSON.
        pytest.param(
            "config_custom",
            CONF_COMMANDS,
            {"volume_set": media_player_command("volume_set", data={"volume_level": "{{ volume_level }}"})},
            {
                "volume_set": media_player_command(
                    "volume_set", entity=[CHILD_TV], data={"volume_level": "{{ volume_level }}"}
                )
            },
            id="commands_template_data_kept_as_string",
        ),
        # A templated entity, action or target is skipped by the checks and stored as its source.
        pytest.param(
            "config_custom",
            CONF_COMMANDS,
            {SERVICE_TURN_ON: media_player_command(entity="{{ 'media_player.nope' }}")},
            {SERVICE_TURN_ON: media_player_command(entity="{{ 'media_player.nope' }}")},
            id="templated_entity",
        ),
        pytest.param(
            "config_custom",
            CONF_COMMANDS,
            {SERVICE_TURN_ON: media_player_command("{{ 'script.not_registered' }}", entity=[CHILD_TV])},
            {SERVICE_TURN_ON: media_player_command("{{ 'script.not_registered' }}", entity=[CHILD_TV])},
            id="templated_action",
        ),
        pytest.param(
            "config_custom",
            CONF_COMMANDS,
            {SERVICE_TURN_ON: media_player_command(target="{{ {'entity_id': 'media_player.nope'} }}")},
            {SERVICE_TURN_ON: media_player_command(target="{{ {'entity_id': 'media_player.nope'} }}")},
            id="templated_target",
        ),
        pytest.param(
            "config_attributes",
            CONF_ATTRS,
            SOURCE_LIST_OVERRIDE,
            SOURCE_LIST_OVERRIDE,
            id="attributes",
        ),
    ],
)
async def test_yaml_editor_submission_is_stored(
    hass: HomeAssistant,
    step: str,
    field: str,
    submitted: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """A valid YAML editor submission is validated and stored."""
    flow_id = await start_flow(hass)
    await choose(hass, flow_id, step)

    result = await hass.config_entries.flow.async_configure(flow_id, {field: submitted})
    assert result["type"] is FlowResultType.MENU

    result = await choose(hass, flow_id, "config_save")
    assert result["data"][field] == expected


@pytest.mark.parametrize(
    ("step", "field", "stored"),
    [
        ("config_custom", CONF_COMMANDS, {SERVICE_TURN_ON: media_player_command()}),
        ("config_attributes", CONF_ATTRS, SOURCE_LIST_OVERRIDE),
    ],
    ids=["commands", "attributes"],
)
@pytest.mark.parametrize("sent_empty", [True, False], ids=["sent_empty", "left_out"])
async def test_emptying_a_yaml_editor_clears_what_was_stored(
    hass: HomeAssistant,
    step: str,
    field: str,
    stored: dict[str, Any],
    sent_empty: bool,
) -> None:
    """An editor that comes back empty removes the stored value, with no static default refilling it."""
    flow_id = await start_flow(hass)
    await choose(hass, flow_id, step)
    await hass.config_entries.flow.async_configure(flow_id, {field: stored})

    await choose(hass, flow_id, step)
    result = await hass.config_entries.flow.async_configure(flow_id, {field: {}} if sent_empty else {})
    assert result["type"] is FlowResultType.MENU

    result = await choose(hass, flow_id, "config_save")
    assert result["data"][field] == {}


@pytest.mark.parametrize(
    ("submitted", "error", "problem"),
    [
        *INVALID_COMMANDS,
        pytest.param(
            {SERVICE_TURN_ON: media_player_command("script.not_registered")},
            "invalid_commands",
            "unknown action(s): script.not_registered",
            id="unknown_action",
        ),
    ],
)
async def test_custom_yaml_commands_are_rejected(
    hass: HomeAssistant,
    submitted: Any,
    error: str,
    problem: str | None,
) -> None:
    """A value that is not a mapping, unknown keys, entities and actions are all caught by the editor's schema."""
    flow_id = await start_flow(hass)
    await choose(hass, flow_id, "config_custom")

    errors = await schema_errors(hass, flow_id, {CONF_COMMANDS: submitted})

    assert list(errors) == [CONF_COMMANDS]
    if problem is None:
        assert errors[CONF_COMMANDS] == error
    else:
        assert errors[CONF_COMMANDS].startswith("Invalid configuration: ")
        assert problem in errors[CONF_COMMANDS]


async def test_custom_yaml_commands_problems_are_reported_together(hass: HomeAssistant) -> None:
    """Every kind of problem is listed in the field's error message."""
    flow_id = await start_flow(hass)
    await choose(hass, flow_id, "config_custom")

    errors = await schema_errors(
        hass,
        flow_id,
        {CONF_COMMANDS: {"turn_onn": media_player_command("script.not_registered", entity="media_player.nope")}},
    )

    assert errors == {
        CONF_COMMANDS: (
            "Invalid configuration: unknown command(s): turn_onn; "
            "unknown entity/entities: media_player.nope; unknown action(s): script.not_registered"
        ),
    }


@pytest.mark.parametrize(("submitted", "error", "problem"), INVALID_COMMANDS)
async def test_custom_yaml_commands_step_still_validates(
    hass: HomeAssistant,
    submitted: Any,
    error: str,
    problem: str | None,
) -> None:
    """Called without its data schema, the step reports the same errors and shows the submitted commands again."""
    flow = direct_flow(hass)

    result = cast("dict[str, Any]", await flow.async_step_config_commands_custom({CONF_COMMANDS: submitted}))

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    if problem is not None:
        assert problem in result["description_placeholders"]["problems"]
    assert editor_suggestion(result, CONF_COMMANDS) == submitted


@pytest.mark.parametrize(
    ("step", "editor_step", "field", "submitted", "stored"),
    [
        pytest.param(
            "config_custom",
            "config_commands_custom",
            CONF_COMMANDS,
            {SERVICE_TURN_ON: media_player_command()},
            {SERVICE_TURN_ON: media_player_command(entity=[CHILD_TV])},
            id="commands",
        ),
        pytest.param(
            "config_attributes",
            "config_attributes_custom",
            CONF_ATTRS,
            SOURCE_LIST_OVERRIDE,
            SOURCE_LIST_OVERRIDE,
            id="attributes",
        ),
    ],
)
async def test_yaml_editor_is_prefilled_with_the_stored_value(
    hass: HomeAssistant,
    step: str,
    editor_step: str,
    field: str,
    submitted: dict[str, Any],
    stored: dict[str, Any],
) -> None:
    """A YAML editor starts empty, then gets the stored value as an object, not as text."""
    flow_id = await start_flow(hass)
    result = await choose(hass, flow_id, step)
    assert result["step_id"] == editor_step
    assert editor_suggestion(result, field) == {}

    await hass.config_entries.flow.async_configure(flow_id, {field: submitted})
    result = await choose(hass, flow_id, step)
    assert result["step_id"] == editor_step
    assert editor_suggestion(result, field) == stored


@pytest.mark.parametrize(
    ("submitted", "error"),
    [
        (["source_list"], "invalid_yaml"),
        ({"source_list": {"nested": "mapping"}}, "invalid_yaml"),
        ({"Not a slug": f"{CHILD_TV}|source_list"}, "invalid_yaml"),
        (
            {"source_list": "media_player.nope|source_list"},
            "Invalid configuration: unknown entity/entities: media_player.nope",
        ),
    ],
    ids=["not_a_mapping", "not_a_string", "not_a_slug", "unknown_entity"],
)
async def test_attributes_yaml_is_rejected(hass: HomeAssistant, submitted: Any, error: str) -> None:
    """Attributes that are not a mapping of slugs to strings naming known entities are reported against the field."""
    flow_id = await start_flow(hass)
    await choose(hass, flow_id, "config_attributes")

    assert await schema_errors(hass, flow_id, {CONF_ATTRS: submitted}) == {CONF_ATTRS: error}


@pytest.mark.parametrize(
    ("submitted", "error", "problem"),
    [
        pytest.param(["source_list"], "invalid_yaml", None, id="not_a_mapping"),
        pytest.param(
            {"source_list": "media_player.nope|source_list"},
            "invalid_commands",
            "media_player.nope",
            id="unknown_entity",
        ),
    ],
)
async def test_attributes_step_still_validates(
    hass: HomeAssistant,
    submitted: Any,
    error: str,
    problem: str | None,
) -> None:
    """Called without its data schema, the step reports the same errors and shows the submitted overrides again."""
    flow = direct_flow(hass)

    result = cast("dict[str, Any]", await flow.async_step_config_attributes_custom({CONF_ATTRS: submitted}))

    assert result["errors"] == {"base": error}
    if problem is not None:
        assert problem in result["description_placeholders"]["problems"]
    assert editor_suggestion(result, CONF_ATTRS) == submitted


@pytest.mark.parametrize(("step", "field"), [("config_custom", CONF_COMMANDS), ("config_attributes", CONF_ATTRS)])
async def test_yaml_editors_serialize_as_object_selectors(hass: HomeAssistant, step: str, field: str) -> None:
    """The validating editors are still sent to the frontend as plain object selectors."""
    flow_id = await start_flow(hass)
    result = await choose(hass, flow_id, step)

    fields = probatio.to_field_list(result["data_schema"], custom_serializer=cv.custom_serializer)

    assert [(item["name"], item["selector"]) for item in fields] == [(field, {"object": {"multiple": False}})]


@pytest.mark.parametrize(
    ("override", "warned"),
    [
        pytest.param(f"{CHILD_TV}|{ATTR_MEDIA_VOLUME_MUTED}", True, id="missing_attribute"),
        # An override reading a plain state has no attribute name to look for.
        pytest.param(CHILD_TV, False, id="plain_state"),
    ],
)
async def test_attributes_yaml_only_warns_about_unknown_attributes(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    override: str,
    warned: bool,
) -> None:
    """An attribute missing from the current state is a warning, not an error."""
    flow_id = await start_flow(hass)
    await choose(hass, flow_id, "config_attributes")

    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_ATTRS: {ATTR_MEDIA_VOLUME_MUTED: override}})

    assert result["type"] is FlowResultType.MENU
    assert ("Attributes not currently present" in caplog.text) is warned


async def test_advanced_settings_are_stored(hass: HomeAssistant) -> None:
    """Templates and the browse media entity survive to the entry data."""
    flow_id = await start_flow(hass)

    result = await choose(hass, flow_id, "config_advanced")
    assert result["step_id"] == "advanced"

    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {
            CONF_BROWSE_MEDIA_ENTITY: CHILD_SPEAKER,
            CONF_ACTIVE_CHILD_TEMPLATE: f"{{{{ '{CHILD_TV}' }}}}",
            CONF_STATE_TEMPLATE: "{{ 'playing' }}",
            CONF_IGNORE_SEASON_EPISODE_UNKNOWN: True,
            CONF_REFRESH_ACTIVE_CHILD: True,
            CONF_HIDDEN_FEATURES: ["next_track", "volume_set"],
        },
    )
    assert result["type"] is FlowResultType.MENU

    result = await choose(hass, flow_id, "config_save")

    assert result["data"][CONF_IGNORE_SEASON_EPISODE_UNKNOWN] is True
    assert result["data"][CONF_REFRESH_ACTIVE_CHILD] is True
    assert result["data"][CONF_HIDDEN_FEATURES] == ["next_track", "volume_set"]
    assert result["data"][CONF_BROWSE_MEDIA_ENTITY] == CHILD_SPEAKER
    assert result["data"][CONF_ACTIVE_CHILD_TEMPLATE] == f"{{{{ '{CHILD_TV}' }}}}"
    assert result["data"][CONF_STATE_TEMPLATE] == "{{ 'playing' }}"


async def test_advanced_settings_can_be_left_empty(hass: HomeAssistant) -> None:
    """Submitting the advanced step untouched stores nothing."""
    flow_id = await start_flow(hass)
    await choose(hass, flow_id, "config_advanced")

    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] is FlowResultType.MENU

    result = await choose(hass, flow_id, "config_save")

    assert result["data"][CONF_BROWSE_MEDIA_ENTITY] is None
    assert result["data"][CONF_ACTIVE_CHILD_TEMPLATE] is None
    assert result["data"][CONF_STATE_TEMPLATE] is None
    assert result["data"][CONF_IGNORE_SEASON_EPISODE_UNKNOWN] is False
    assert result["data"][CONF_REFRESH_ACTIVE_CHILD] is False
    assert result["data"][CONF_HIDDEN_FEATURES] == []


@pytest.mark.parametrize(
    "raw_template",
    [
        "{{ 1 == 1 }}",  # renders to a boolean
        "{{ undefined_variable.attribute }}",  # fails to render
    ],
)
async def test_state_template_must_render_to_a_string(
    hass: HomeAssistant,
    raw_template: str,
) -> None:
    """A state template that isn't a string would break at runtime."""
    flow_id = await start_flow(hass)
    await choose(hass, flow_id, "config_advanced")

    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {CONF_STATE_TEMPLATE: raw_template},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_STATE_TEMPLATE: "invalid_template_result"}


@pytest.mark.parametrize(
    "raw_template",
    [
        "{{ 'media_player.nope' }}",  # no such entity
        "{{ 'switch.amplifier' }}",  # not a media player
        "{{ 1 == 1 }}",  # not even a string
        "null",  # not a Python literal, so it stays the string "null", which names no entity
        "{{ undefined_variable.attribute }}",  # fails to render
    ],
)
async def test_active_child_template_must_name_a_media_player(
    hass: HomeAssistant,
    raw_template: str,
) -> None:
    """The active child template has to resolve to a real media player."""
    hass.states.async_set("switch.amplifier", "on")

    flow_id = await start_flow(hass)
    await choose(hass, flow_id, "config_advanced")

    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {CONF_ACTIVE_CHILD_TEMPLATE: raw_template},
    )

    assert result["errors"] == {CONF_ACTIVE_CHILD_TEMPLATE: "invalid_active_child_template_result"}


@pytest.mark.parametrize(
    "raw_template",
    ["{{ '' }}", "{{ none }}"],
    ids=["empty_string", "none"],
)
async def test_active_child_template_may_render_to_nothing(hass: HomeAssistant, raw_template: str) -> None:
    """A template resolving to an empty string or None is allowed: no child is active right now."""
    flow_id = await start_flow(hass)
    await choose(hass, flow_id, "config_advanced")

    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {CONF_ACTIVE_CHILD_TEMPLATE: raw_template},
    )

    assert result["type"] is FlowResultType.MENU


async def test_reconfigure_updates_the_entry(hass: HomeAssistant) -> None:
    """Reconfiguring starts on the menu and updates the existing entry."""
    entry = build_config_entry(**{CONF_CHILDREN: [CHILD_TV]})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "config_menu"

    result = await choose(hass, result["flow_id"], "config_children")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_CHILDREN: [CHILD_TV, CHILD_SPEAKER]},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_DEVICE_CLASS: MediaPlayerDeviceClass.SPEAKER},
    )
    result = await choose(hass, result["flow_id"], "config_save")
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_CHILDREN] == [CHILD_TV, CHILD_SPEAKER]
    assert entry.data[CONF_DEVICE_CLASS] == MediaPlayerDeviceClass.SPEAKER
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_import_creates_an_entry_and_a_repair_issue(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Importing a YAML config creates the entry and warns about deprecation."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_NAME: "Imported player",
            CONF_CHILDREN: [CHILD_TV],
            CONF_COMMANDS: {
                SERVICE_TURN_ON: {
                    "action": f"{MEDIA_PLAYER_DOMAIN}.turn_on",
                    "data": {"volume_level": cv.template("{{ 0.5 }}")},
                },
            },
            CONF_ATTRS: SOURCE_LIST_OVERRIDE,
            CONF_ACTIVE_CHILD_TEMPLATE: cv.template(f"{{{{ '{CHILD_TV}' }}}}"),
            CONF_STATE_TEMPLATE: cv.template("{{ 'playing' }}"),
            CONF_HIDDEN_FEATURES: ["next_track", "volume_set"],
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Imported player"
    assert result["data"][CONF_UNIQUE_ID] == "imported_player"
    assert result["data"][CONF_ACTIVE_CHILD_TEMPLATE] == f"{{{{ '{CHILD_TV}' }}}}"
    assert result["data"][CONF_STATE_TEMPLATE] == "{{ 'playing' }}"
    assert result["data"][CONF_IGNORE_SEASON_EPISODE_UNKNOWN] is False
    assert result["data"][CONF_REFRESH_ACTIVE_CHILD] is False
    assert result["data"][CONF_HIDDEN_FEATURES] == ["next_track", "volume_set"]
    # Templates cannot be serialized into the entry, they are stored raw.
    assert result["data"][CONF_COMMANDS][SERVICE_TURN_ON]["data"] == {"volume_level": "{{ 0.5 }}"}

    assert issue_registry.async_get_issue(DOMAIN, "deprecated_yaml_Imported player") is not None


async def test_import_keeps_the_configured_unique_id(hass: HomeAssistant) -> None:
    """An explicit unique id in the YAML config is honoured, and what is left out gets its default."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={CONF_NAME: "Imported player", CONF_UNIQUE_ID: "my-own-id"},
    )

    assert result["data"][CONF_UNIQUE_ID] == "my-own-id"
    assert result["data"][CONF_CHILDREN] == []
    assert result["data"][CONF_HIDDEN_FEATURES] == []


async def test_import_is_only_done_once(hass: HomeAssistant) -> None:
    """Importing the same YAML config twice aborts the second time."""
    data = {CONF_NAME: "Imported player"}

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data=dict(data),
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data=dict(data),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_find_unknown_command_entities_reports_an_empty_target(hass: HomeAssistant) -> None:
    """A null entity id in a target (YAML "entity_id:" with an empty item) is reported as "(empty)"."""
    unknown = _find_unknown_command_entities(hass, {SERVICE_TURN_ON: {"target": {"entity_id": [None, CHILD_TV]}}})

    assert unknown == {"(empty)"}


async def test_find_unknown_command_actions_ignores_a_bare_action(hass: HomeAssistant) -> None:
    """An action without a domain is left to the schema validation."""
    assert _find_unknown_command_actions(hass, {SERVICE_TURN_ON: {"action": "turn_on"}}) == set()
    assert _find_unknown_command_actions(hass, {SERVICE_TURN_ON: {}}) == set()


async def test_guided_picker_is_prefilled_from_the_existing_commands(hass: HomeAssistant) -> None:
    """Re-entering the picker shows what is already configured."""
    flow_id = await start_flow(hass)
    await choose(hass, flow_id, "config_guided")
    await hass.config_entries.flow.async_configure(flow_id, {_category_section("power"): POWER_TURN_ON})

    result = await choose(hass, flow_id, "config_guided")

    assert section_suggestions(result, "power") == POWER_TURN_ON


async def test_guided_picker_keeps_an_action_the_children_do_not_support(hass: HomeAssistant) -> None:
    """A configured action stays selectable even outside the offered ones."""
    flow_id = await start_flow(hass)

    # None of the children advertises GROUPING, so join is not offered.
    await store_commands(hass, flow_id, {"join": media_player_command("join")})

    result = await choose(hass, flow_id, "config_guided")

    assert section_suggestions(result, "grouping") == {
        _entity_field("join"): CHILD_TV,
        _action_field("join"): f"{MEDIA_PLAYER_DOMAIN}.join",
    }


async def test_guided_picker_does_not_suggest_a_cleared_command_again(hass: HomeAssistant) -> None:
    """A command emptied in the picker is gone, even when a single child could be suggested."""
    flow_id = await start_flow(hass, children=[CHILD_TV])
    await choose(hass, flow_id, "config_guided")
    await hass.config_entries.flow.async_configure(flow_id, {_category_section("power"): POWER_TURN_ON})

    await choose(hass, flow_id, "config_guided")
    await hass.config_entries.flow.async_configure(flow_id, {_category_section("power"): {}})
    result = await choose(hass, flow_id, "config_guided")

    assert section_suggestions(result, "power") == {}


async def test_guided_picker_drops_a_command_targeting_a_dropped_child(hass: HomeAssistant) -> None:
    """A command aimed at an entity that is no longer a child is not suggested."""
    flow_id = await start_flow(hass, children=[CHILD_TV])
    await store_commands(hass, flow_id, {SERVICE_TURN_ON: media_player_command(entity=CHILD_SPEAKER)})

    result = await choose(hass, flow_id, "config_guided")

    assert section_suggestions(result, "power") == {}


async def test_export_shows_the_equivalent_yaml(hass: HomeAssistant) -> None:
    """The export step shows the configuration so far as a platform block that the YAML schema accepts."""
    flow_id = await start_flow(hass)
    await store_commands(
        hass,
        flow_id,
        {
            SERVICE_TURN_ON: media_player_command(),
            "play_media": media_player_command("play_media", data={"media_content_id": "{{ media_id }}"}),
        },
    )
    await choose(hass, flow_id, "config_advanced")
    await hass.config_entries.flow.async_configure(
        flow_id,
        {
            CONF_STATE_TEMPLATE: "{{ 'playing' }}",
            CONF_REFRESH_ACTIVE_CHILD: True,
            CONF_HIDDEN_FEATURES: ["next_track", "previous_track"],
        },
    )

    result = await choose(hass, flow_id, "config_export")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "config_export"

    schema_key = next(iter(result["data_schema"].schema))
    exported: str = schema_key.description["suggested_value"]
    assert exported.startswith("media_player:\n  - platform: custom_universal_media_player\n")

    platform = yaml.safe_load(exported)["media_player"][0]
    assert platform["name"] == "Test player"
    assert platform["children"] == [CHILD_TV, CHILD_SPEAKER]
    assert platform["commands"]["turn_on"]["target"] == {"entity_id": [CHILD_TV]}
    assert platform["state_template"] == "{{ 'playing' }}"
    assert platform["refresh_active_child"] is True
    assert platform["hidden_features"] == ["next_track", "previous_track"]
    assert "attributes" not in platform
    assert "device_class" not in platform
    assert "ignore_season_episode_unknown" not in platform

    validated = PLATFORM_SCHEMA(platform)
    assert validated[CONF_NAME] == "Test player"
    assert validated[CONF_HIDDEN_FEATURES] == ["next_track", "previous_track"]
    assert validated[CONF_COMMANDS]["turn_on"]["action"] == f"{MEDIA_PLAYER_DOMAIN}.turn_on"


async def test_export_changes_nothing_and_returns_to_the_menu(hass: HomeAssistant) -> None:
    """Submitting the export form, even edited, goes back to the menu without touching the configuration."""
    flow_id = await start_flow(hass)
    await choose(hass, flow_id, "config_export")

    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_EXPORT: "something else"})
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "config_menu"

    result = await choose(hass, flow_id, "config_save")
    assert result["data"][CONF_NAME] == "Test player"
    assert result["data"][CONF_COMMANDS] == {}
    assert CONF_EXPORT not in result["data"]
