"""Tests for the pure helpers of the config flow module, which need no Home Assistant instance."""

# These tests exercise the private helpers of the config flow module directly.
# pylint: disable=protected-access

from typing import Any

from custom_components.custom_universal_media_player.config_flow import (
    _action_field,
    _AttributesEditor,
    _category_section,
    _CommandsEditor,
    _detemplatize,
    _entity_field,
    _extract_entity_id,
    _find_unknown_command_keys,
    _format_problems,
    _is_simple_command,
    _parse_attribute_value,
    _to_platform_yaml,
)
from custom_components.custom_universal_media_player.const import (
    CONF_CHILDREN,
    CONF_HIDDEN_FEATURES,
    DOMAIN,
)
from custom_components.custom_universal_media_player.media_player import PLATFORM_SCHEMA
import probatio
import pytest
import yaml

from homeassistant.const import CONF_DEVICE_CLASS, CONF_NAME, CONF_STATE_TEMPLATE, SERVICE_TURN_ON
from homeassistant.helpers import config_validation as cv

from .conftest import CHILD_SPEAKER, CHILD_TV


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ({"target": {"entity_id": CHILD_TV}}, CHILD_TV),
        ({"target": {"entity_id": [CHILD_TV]}}, CHILD_TV),
        ({"target": {"entity_id": [CHILD_TV, CHILD_SPEAKER]}}, None),
        ({"target": {"entity_id": []}}, None),
        ({"target": {}}, None),
        ({}, None),
    ],
)
def test_extract_entity_id(command: dict[str, Any], expected: str | None) -> None:
    """A command only yields a target entity when it has exactly one."""
    assert _extract_entity_id(command) == expected


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (None, True),
        ({}, True),
        ({"action": "media_player.turn_on", "target": {"entity_id": CHILD_TV}}, True),
        ({"action": "media_player.turn_on", "target": {"entity_id": [CHILD_TV]}}, True),
        ({"action": "media_player.turn_on"}, False),
        ({"action": "media_player.turn_on", "target": {"entity_id": [CHILD_TV, CHILD_SPEAKER]}}, False),
        ({"action": "x.y", "target": {"entity_id": CHILD_TV}, "data": {"a": 1}}, False),
        ({"action": "x.y", "target": {"entity_id": CHILD_TV, "area_id": "kitchen"}}, False),
    ],
)
def test_is_simple_command(command: dict[str, Any] | None, expected: bool) -> None:
    """Only a plain action plus single entity target is a simple command."""
    assert _is_simple_command(command) is expected


def test_detemplatize_walks_the_whole_command() -> None:
    """Every Template in a command is replaced by its source string."""
    command = {
        "action": cv.template("{{ 'media_player.turn_on' }}"),
        "data": {"values": [cv.template("{{ 1 }}"), "plain", 2]},
    }

    assert _detemplatize(command) == {
        "action": "{{ 'media_player.turn_on' }}",
        "data": {"values": ["{{ 1 }}", "plain", 2]},
    }


def test_format_problems() -> None:
    """Problems are rendered as a bullet list, and nothing when there are none."""
    assert _format_problems([]) == ""
    assert _format_problems(["first", "second"]) == "\n\nInvalid configuration:\n- first\n- second"


def test_field_name_helpers() -> None:
    """The form field names are derived from the command key."""
    assert _entity_field(SERVICE_TURN_ON) == "turn_on__entity"
    assert _entity_field(SERVICE_TURN_ON, error=True) == "turn_on__entity_error"
    assert _action_field(SERVICE_TURN_ON) == "turn_on__action"
    assert _category_section("power") == "category_power"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (CHILD_TV, ([CHILD_TV], None)),
        (f"{CHILD_TV}|volume_level", ([CHILD_TV], "volume_level")),
        (f" {CHILD_TV} - {CHILD_SPEAKER} | volume_level ", ([CHILD_TV, CHILD_SPEAKER], "volume_level")),
        (f"{CHILD_TV}|", ([CHILD_TV], None)),
        ("", ([], None)),
    ],
)
def test_parse_attribute_value(value: str, expected: tuple[list[str], str | None]) -> None:
    """An attribute override splits into its entities and attribute name."""
    assert _parse_attribute_value(value) == expected


def test_find_unknown_command_keys() -> None:
    """Keys that are not known commands are reported."""
    assert _find_unknown_command_keys({SERVICE_TURN_ON: {}, "turn_onn": {}}) == {"turn_onn"}


# The {} value of an emptied editor is covered end to end by
# test_emptying_a_yaml_editor_clears_what_was_stored[sent_empty].
@pytest.mark.parametrize("editor", [_CommandsEditor(), _AttributesEditor()])
@pytest.mark.parametrize("value", [None, []])
def test_yaml_editors_turn_an_empty_value_into_an_empty_mapping(editor: Any, value: Any) -> None:
    """An emptied editor stores nothing rather than failing."""
    assert editor(value) == {}


def test_platform_schema_normalises_the_hidden_features() -> None:
    """Hidden features are lower-cased, a single name is a list of one, and a name that is no feature is refused."""
    assert PLATFORM_SCHEMA(
        {"platform": DOMAIN, CONF_NAME: "Player", CONF_HIDDEN_FEATURES: ["NEXT_TRACK", "volume_set"]}
    )[CONF_HIDDEN_FEATURES] == ["next_track", "volume_set"]
    assert PLATFORM_SCHEMA({"platform": DOMAIN, CONF_NAME: "Player", CONF_HIDDEN_FEATURES: "stop"})[
        CONF_HIDDEN_FEATURES
    ] == ["stop"]
    assert PLATFORM_SCHEMA({"platform": DOMAIN, CONF_NAME: "Player"})[CONF_HIDDEN_FEATURES] == []

    with pytest.raises(probatio.Invalid):
        PLATFORM_SCHEMA({"platform": DOMAIN, CONF_NAME: "Player", CONF_HIDDEN_FEATURES: ["not_a_feature"]})


def test_to_platform_yaml_keeps_a_multiline_template_readable() -> None:
    """A multi-line template is a block scalar and lists are indented under their key."""
    exported = _to_platform_yaml(
        {
            CONF_NAME: "Player",
            CONF_CHILDREN: [CHILD_TV],
            CONF_STATE_TEMPLATE: "{% if true %}\nplaying\n{% endif %}",
            CONF_DEVICE_CLASS: "tv",
        },
    )

    assert f"    children:\n      - {CHILD_TV}\n" in exported
    assert "    state_template: |-\n" in exported
    assert yaml.safe_load(exported)["media_player"][0][CONF_STATE_TEMPLATE] == "{% if true %}\nplaying\n{% endif %}"
