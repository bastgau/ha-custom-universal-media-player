"""Config flow for the custom universal media player component."""

from __future__ import annotations

from collections import Counter
import json
import logging
from typing import TYPE_CHECKING, Any, cast

import probatio
import yaml

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,  # pyright: ignore[reportPrivateImportUsage]
)
from homeassistant.components.media_player.const import (
    SERVICE_CLEAR_PLAYLIST,
    SERVICE_JOIN,
    SERVICE_PLAY_MEDIA,
    SERVICE_SELECT_SOUND_MODE,
    SERVICE_SELECT_SOURCE,
    SERVICE_UNJOIN,
    MediaPlayerDeviceClass,
    MediaPlayerEntityFeature,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_SUPPORTED_FEATURES,
    CONF_DEVICE_CLASS,
    CONF_NAME,
    CONF_STATE_TEMPLATE,
    CONF_UNIQUE_ID,
    SERVICE_MEDIA_NEXT_TRACK,
    SERVICE_MEDIA_PAUSE,
    SERVICE_MEDIA_PLAY,
    SERVICE_MEDIA_PLAY_PAUSE,
    SERVICE_MEDIA_PREVIOUS_TRACK,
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
)
from homeassistant.core import HomeAssistant, async_get_hass
from homeassistant.data_entry_flow import SectionConfig, section
from homeassistant.exceptions import TemplateError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.helpers.selector import (
    BooleanSelector,  # pyright: ignore[reportUnknownVariableType]
    EntitySelector,  # pyright: ignore[reportUnknownVariableType]
    EntitySelectorConfig,
    ObjectSelector,  # pyright: ignore[reportUnknownVariableType]
    SelectSelector,  # pyright: ignore[reportUnknownVariableType]
    SelectSelectorConfig,
    SelectSelectorMode,
    TemplateSelector,  # pyright: ignore[reportUnknownVariableType]
    TextSelector,  # pyright: ignore[reportUnknownVariableType]
    TextSelectorConfig,
)
from homeassistant.helpers.template import Template, is_template_string
from homeassistant.util import slugify
from homeassistant.util.uuid import random_uuid_hex

from .const import (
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
    HIDDEN_FEATURE_OPTIONS,
)
from .media_player import ATTRS_SCHEMA, CMD_SCHEMA

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)

COMMAND_CATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("power", (SERVICE_TURN_ON, SERVICE_TURN_OFF, SERVICE_TOGGLE)),
    (
        "playback",
        (
            SERVICE_MEDIA_PLAY,
            SERVICE_MEDIA_PAUSE,
            SERVICE_MEDIA_PLAY_PAUSE,
            SERVICE_MEDIA_STOP,
            SERVICE_PLAY_MEDIA,
            SERVICE_CLEAR_PLAYLIST,
            SERVICE_SHUFFLE_SET,
            SERVICE_REPEAT_SET,
        ),
    ),
    ("navigation", (SERVICE_MEDIA_NEXT_TRACK, SERVICE_MEDIA_PREVIOUS_TRACK)),
    ("volume", (SERVICE_VOLUME_UP, SERVICE_VOLUME_DOWN, SERVICE_VOLUME_SET, SERVICE_VOLUME_MUTE)),
    ("source", (SERVICE_SELECT_SOURCE, SERVICE_SELECT_SOUND_MODE)),
    ("grouping", (SERVICE_JOIN, SERVICE_UNJOIN)),
)

KNOWN_COMMAND_KEYS: tuple[str, ...] = tuple(key for _category, keys in COMMAND_CATEGORIES for key in keys)

ACTION_REQUIRED_FEATURE: dict[str, MediaPlayerEntityFeature] = {
    SERVICE_TURN_ON: MediaPlayerEntityFeature.TURN_ON,
    SERVICE_TURN_OFF: MediaPlayerEntityFeature.TURN_OFF,
    SERVICE_TOGGLE: MediaPlayerEntityFeature.TURN_ON | MediaPlayerEntityFeature.TURN_OFF,
    SERVICE_MEDIA_PLAY: MediaPlayerEntityFeature.PLAY,
    SERVICE_MEDIA_PAUSE: MediaPlayerEntityFeature.PAUSE,
    SERVICE_MEDIA_PLAY_PAUSE: MediaPlayerEntityFeature.PLAY | MediaPlayerEntityFeature.PAUSE,
    SERVICE_MEDIA_STOP: MediaPlayerEntityFeature.STOP,
    SERVICE_PLAY_MEDIA: MediaPlayerEntityFeature.PLAY_MEDIA,
    SERVICE_CLEAR_PLAYLIST: MediaPlayerEntityFeature.CLEAR_PLAYLIST,
    SERVICE_SHUFFLE_SET: MediaPlayerEntityFeature.SHUFFLE_SET,
    SERVICE_REPEAT_SET: MediaPlayerEntityFeature.REPEAT_SET,
    SERVICE_MEDIA_NEXT_TRACK: MediaPlayerEntityFeature.NEXT_TRACK,
    SERVICE_MEDIA_PREVIOUS_TRACK: MediaPlayerEntityFeature.PREVIOUS_TRACK,
    SERVICE_VOLUME_UP: MediaPlayerEntityFeature.VOLUME_STEP,
    SERVICE_VOLUME_DOWN: MediaPlayerEntityFeature.VOLUME_STEP,
    SERVICE_VOLUME_SET: MediaPlayerEntityFeature.VOLUME_SET,
    SERVICE_VOLUME_MUTE: MediaPlayerEntityFeature.VOLUME_MUTE,
    SERVICE_SELECT_SOURCE: MediaPlayerEntityFeature.SELECT_SOURCE,
    SERVICE_SELECT_SOUND_MODE: MediaPlayerEntityFeature.SELECT_SOUND_MODE,
    SERVICE_JOIN: MediaPlayerEntityFeature.GROUPING,
    SERVICE_UNJOIN: MediaPlayerEntityFeature.GROUPING,
}

DEVICE_CLASS_LABELS: dict[str, str] = {
    CONF_DEVICE_CLASS_NONE: "None",
    "tv": "TV",
    "speaker": "Speaker",
    "receiver": "Receiver",
    "projector": "Projector",
}

DEVICE_CLASS_OPTIONS: tuple[str, ...] = tuple(
    sorted(
        (CONF_DEVICE_CLASS_NONE, *(device_class.value for device_class in MediaPlayerDeviceClass)),
        key=lambda value: DEVICE_CLASS_LABELS[value],
    ),
)

# Translation keys under config.error, raised by the YAML editors' schemas.
ERROR_INVALID_YAML = "invalid_yaml"
ERROR_INVALID_ACTION = "invalid_action"

ACTION_OPTIONS: tuple[str, ...] = tuple(sorted(f"{MEDIA_PLAYER_DOMAIN}.{key}" for key in KNOWN_COMMAND_KEYS))


def _entity_field(key: str, *, error: bool = False) -> str:
    """Build the schema field name for a command's target entity.

    Args:
        key (str): The command key (e.g. "turn_on").
        error (bool): Whether to use the field name whose label carries a warning marker, shown when the command is incomplete.

    Returns:
        str: The corresponding form field name.

    """
    return f"{key}__entity_error" if error else f"{key}__entity"


def _action_field(key: str) -> str:
    """Build the schema field name for a command's action.

    Args:
        key (str): The command key (e.g. "turn_on").

    Returns:
        str: The corresponding form field name.

    """
    return f"{key}__action"


def _category_section(category: str) -> str:
    """Build the section name for a command category.

    Args:
        category (str): The category name (e.g. "power").

    Returns:
        str: The corresponding form section name.

    """
    return f"category_{category}"


def _represent_str(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    """Represent a string, using a block scalar when it spans several lines.

    Left to itself, PyYAML renders a string holding newlines as a
    double-quoted scalar, with escaped newlines and line continuations: valid,
    but unreadable in an export meant to be pasted and edited by hand.

    Args:
        dumper (yaml.SafeDumper): The dumper doing the serialization.
        data (str): The string to represent.

    Returns:
        yaml.ScalarNode: The scalar node for that string.

    """
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|" if "\n" in data else None)  # pyright: ignore[reportUnknownMemberType]


class _IndentedBlockStringDumper(yaml.SafeDumper):
    """A SafeDumper, writing multi-line strings as block scalars, that indents the items of a list under their key.

    PyYAML writes a list at the same indentation as the key owning it, which
    is valid but not how a configuration.yaml is usually laid out. This one
    follows the README's layout, so the export can be pasted as it is.

    """

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        """Indent the items of a block sequence instead of leaving them flush with their key.

        Args:
            flow (bool): Whether the collection is in flow style.
            indentless (bool): Ignored: a sequence is never written indentless.

        """
        super().increase_indent(flow, indentless=False)


_IndentedBlockStringDumper.add_representer(str, _represent_str)


def _to_platform_yaml(data: dict[str, Any]) -> str:
    """Build the YAML platform block equivalent to a config entry's data.

    Options left at their default (empty, unset or disabled) are left out, as
    they would be in a hand-written configuration. The result is what the
    legacy "media_player: - platform: ..." setup accepts, and what the import
    step reads back into an entry.

    Args:
        data (dict[str, Any]): The configuration collected so far (the config entry's data).

    Returns:
        str: The YAML text of the whole platform block.

    """
    platform: dict[str, Any] = {
        "platform": DOMAIN,
        CONF_NAME: data.get(CONF_NAME),
        CONF_UNIQUE_ID: data.get(CONF_UNIQUE_ID),
        CONF_DEVICE_CLASS: data.get(CONF_DEVICE_CLASS),
        CONF_CHILDREN: data.get(CONF_CHILDREN),
        CONF_COMMANDS: data.get(CONF_COMMANDS),
        CONF_ATTRS: data.get(CONF_ATTRS),
        CONF_BROWSE_MEDIA_ENTITY: data.get(CONF_BROWSE_MEDIA_ENTITY),
        CONF_ACTIVE_CHILD_TEMPLATE: data.get(CONF_ACTIVE_CHILD_TEMPLATE),
        CONF_STATE_TEMPLATE: data.get(CONF_STATE_TEMPLATE),
        CONF_HIDDEN_FEATURES: data.get(CONF_HIDDEN_FEATURES),
        CONF_IGNORE_SEASON_EPISODE_UNKNOWN: data.get(CONF_IGNORE_SEASON_EPISODE_UNKNOWN),
        CONF_REFRESH_ACTIVE_CHILD: data.get(CONF_REFRESH_ACTIVE_CHILD),
    }
    kept = {key: value for key, value in platform.items() if value}

    return yaml.dump(
        json.loads(json.dumps({MEDIA_PLAYER_DOMAIN: [kept]})),
        Dumper=_IndentedBlockStringDumper,
        sort_keys=False,
        allow_unicode=True,
    )


def _static_target(command: dict[str, Any]) -> dict[str, Any]:
    """Return a command's target when it is a plain mapping.

    cv.SERVICE_SCHEMA compiles every "{{ ... }}" into a Template, and it
    accepts one for the whole target as well as for a single entity_id. What
    such a value resolves to is only known when the command is called, so
    there is nothing to check it against here - and a Template raises on the
    dict and string operations these checks rely on.

    Args:
        command (dict[str, Any]): The command dict (action/target/data).

    Returns:
        dict[str, Any]: The target mapping, or an empty one when the target is templated or
        absent.

    """
    target = command.get("target")
    return cast("dict[str, Any]", target) if isinstance(target, dict) else {}


def _extract_entity_id(command: dict[str, Any]) -> str | None:
    """Extract a single target entity_id from a command, if there is exactly one.

    A templated entity_id has no single value until the command runs, so it
    counts as "no static entity_id" rather than as one.

    Args:
        command (dict[str, Any]): The command dict (action/target/data).

    Returns:
        str | None: The single target entity_id, or None if there is none, more than one,
        or it is templated.

    """
    entity_id: Any = _static_target(command).get("entity_id")

    if isinstance(entity_id, list):
        members = cast("list[Any]", entity_id)
        entity_id = members[0] if len(members) == 1 else None

    return entity_id if isinstance(entity_id, str) and entity_id else None


def _format_problems(problems: list[str]) -> str:
    """Format a list of validation problems as a bullet list for a step description.

    Args:
        problems (list[str]): The problem descriptions to list, if any.

    Returns:
        str: A markdown bullet list prefixed with a blank line, ready to be
        appended after a step's base description text, or an empty string
        if there are no problems.

    """
    if not problems:
        return ""

    bullet_list = "\n".join(f"- {problem}" for problem in problems)
    return f"\n\nInvalid configuration:\n{bullet_list}"


def _detemplatize(value: Any) -> Any:
    """Turn the Template objects in a validated command back into raw strings.

    cv.SERVICE_SCHEMA compiles every "{{ ... }}" string into a Template, and a
    Template cannot be serialized to JSON. Left as-is in a config entry it
    makes the whole .storage/core.config_entries write fail, so nothing is
    ever persisted. Commands are stored as raw strings instead and validated
    again when they are called.

    Args:
        value (Any): A validated command, or any part of one.

    Returns:
        Any: The same structure with every Template replaced by its source string.

    """
    if isinstance(value, Template):
        return value.template

    if isinstance(value, dict):
        return {key: _detemplatize(item) for key, item in cast("dict[str, Any]", value).items()}

    if isinstance(value, list):
        return [_detemplatize(item) for item in cast("list[Any]", value)]

    return value


def _is_simple_command(command: dict[str, Any] | None) -> bool:
    """Check whether a command reduces to a plain entity + action pick.

    A templated action or target is only resolved at call time, so it can
    never be reduced to the entity + action pair the guided picker shows. A
    template is recognised both as a compiled Template (a freshly validated
    command) and as its "{{ ... }}" source string (a stored command, see
    _detemplatize).

    Args:
        command (dict[str, Any] | None): The command dict (action/target/data), or None.

    Returns:
        bool: True if the command only has an action and a single target entity_id,
        neither of them templated, with no extra data.

    """
    if not command:
        return True

    if set(command) - {"action", "target"}:
        return False

    action = command.get("action")
    if not isinstance(action, str) or is_template_string(action):
        return False

    if set(_static_target(command)) - {"entity_id"}:
        return False

    entity_id = _extract_entity_id(command)
    return entity_id is not None and not is_template_string(entity_id)


def _find_unknown_command_keys(commands: dict[str, Any]) -> set[str]:
    """Find command keys that don't match a known command.

    Args:
        commands (dict[str, Any]): The command key to command dict mapping.

    Returns:
        set[str]: The set of keys that are not one of the known commands (e.g. a
        typo like "media_next_trackk"), which would otherwise silently
        have no effect.

    """
    return set(commands) - set(KNOWN_COMMAND_KEYS)


def _find_unknown_command_entities(hass: HomeAssistant, commands: dict[str, Any]) -> set[str]:
    """Find target entity_ids referenced in commands that don't exist.

    Args:
        hass (HomeAssistant): The Home Assistant instance to look the entities up in.
        commands (dict[str, Any]): The command key to command dict mapping.

    Returns:
        set[str]: The set of entity_ids referenced in a target that have no
        matching state in Home Assistant.

    """
    unknown: set[str] = set()

    for command in commands.values():
        entity_id: Any = _static_target(command).get("entity_id")
        entity_ids: list[Any] = (
            cast("list[Any]", entity_id) if isinstance(entity_id, list) else [entity_id] if entity_id else []
        )

        for candidate in entity_ids:
            if isinstance(candidate, Template):
                # Which entity it points at is only known at call time.
                continue
            if not candidate or hass.states.get(candidate) is None:
                unknown.add(candidate or "(empty)")

    return unknown


def _find_unknown_command_actions(hass: HomeAssistant, commands: dict[str, Any]) -> set[str]:
    """Find actions referenced in commands that don't match a registered service.

    Args:
        hass (HomeAssistant): The Home Assistant instance to look the services up in.
        commands (dict[str, Any]): The command key to command dict mapping.

    Returns:
        set[str]: The set of "domain.service" actions that have no matching
        registered Home Assistant service.

    """
    unknown: set[str] = set()

    for command in commands.values():
        action = command.get("action")
        if not isinstance(action, str) or "." not in action:
            # A templated action names its service only at call time.
            continue

        domain, _, service = action.partition(".")
        if not hass.services.has_service(domain, service):
            unknown.add(action)

    return unknown


def _command_problems(hass: HomeAssistant, commands: dict[str, Any]) -> list[str]:
    """List what is wrong with commands that already passed CMD_SCHEMA.

    Args:
        hass (HomeAssistant): The Home Assistant instance to check entities and actions against.
        commands (dict[str, Any]): The validated command key to command dict mapping.

    Returns:
        list[str]: One readable line per kind of problem (unknown command keys,
        entities, actions), empty when the commands are valid.

    """
    problems: list[str] = []

    unknown_keys = _find_unknown_command_keys(commands)
    if unknown_keys:
        problems.append(f"unknown command(s): {', '.join(sorted(unknown_keys))}")

    unknown_entities = _find_unknown_command_entities(hass, commands)
    if unknown_entities:
        problems.append(f"unknown entity/entities: {', '.join(sorted(unknown_entities))}")

    unknown_actions = _find_unknown_command_actions(hass, commands)
    if unknown_actions:
        problems.append(f"unknown action(s): {', '.join(sorted(unknown_actions))}")

    return problems


def _parse_attribute_value(value: str) -> tuple[list[str], str | None]:
    """Split an attribute override value into its entity_ids and attribute name.

    Args:
        value (str): The raw value, e.g. "media_player.a-media_player.b|volume_level" or just "media_player.a" (state lookup, no attribute).

    Returns:
        tuple[list[str], str | None]: A tuple of the list of referenced entity_ids and the optional
        attribute name.

    """
    entity_part, _, attr_part = value.partition("|")
    entity_ids = [entity_id.strip() for entity_id in entity_part.split("-") if entity_id.strip()]
    return entity_ids, attr_part.strip() or None


def _find_unknown_attribute_entities(hass: HomeAssistant, attrs: dict[str, Any]) -> set[str]:
    """Find entity_ids referenced in attribute overrides that don't exist.

    Args:
        hass (HomeAssistant): The Home Assistant instance to look the entities up in.
        attrs (dict[str, Any]): The attribute name to "entity_id|attribute" mapping.

    Returns:
        set[str]: The set of entity_ids that have no matching state in Home
        Assistant.

    """
    unknown: set[str] = set()

    for value in attrs.values():
        entity_ids, _attr_name = _parse_attribute_value(value)
        for entity_id in entity_ids:
            if hass.states.get(entity_id) is None:
                unknown.add(entity_id)

    return unknown


def _attribute_problems(hass: HomeAssistant, attrs: dict[str, Any]) -> list[str]:
    """List what is wrong with attribute overrides that already passed ATTRS_SCHEMA.

    Args:
        hass (HomeAssistant): The Home Assistant instance to check entities against.
        attrs (dict[str, Any]): The validated attribute name to "entity_id|attribute" mapping.

    Returns:
        list[str]: One readable line per kind of problem (unknown entities),
        empty when the overrides are valid.

    """
    unknown_entities = _find_unknown_attribute_entities(hass, attrs)
    if unknown_entities:
        return [f"unknown entity/entities: {', '.join(sorted(unknown_entities))}"]
    return []


def _problems_message(problems: list[str]) -> str:
    """Build the error message shown under a YAML editor for a list of problems.

    The frontend shows a schema error that is not a translation key as it is,
    so this is the readable text itself.

    Args:
        problems (list[str]): The problem descriptions, at least one.

    Returns:
        str: A one-line message listing every problem.

    """
    return f"Invalid configuration: {'; '.join(problems)}"


class _CommandsEditor(ObjectSelector):  # pyright: ignore[reportMissingTypeArgument]
    """The commands YAML editor, validating what it receives.

    Validating in the data schema rather than in the step means an error is
    reported against the field without the step being shown again, so the
    frontend keeps the text the user typed in the editor instead of
    re-rendering it from the suggested value. It still serializes as a plain
    object selector, i.e. the YAML editor.

    """

    def __call__(self, data: Any) -> Any:
        """Validate the commands sent by the YAML editor.

        Args:
            data (Any): The object the browser parsed from the editor's text.

        Returns:
            Any: The submitted object unchanged (the step compiles it itself), or an empty
            mapping for an emptied editor.

        Raises:
            probatio.Invalid: If the value is not a mapping of valid commands naming known command keys, entities and actions.

        """
        if not data:
            return {}

        if not isinstance(data, dict):
            raise probatio.Invalid(ERROR_INVALID_YAML)

        try:
            validated = CMD_SCHEMA(data)
        except probatio.Invalid as err:
            raise probatio.Invalid(ERROR_INVALID_ACTION) from err

        if problems := _command_problems(async_get_hass(), validated):
            raise probatio.Invalid(_problems_message(problems))

        return cast("dict[str, Any]", data)


class _AttributesEditor(ObjectSelector):  # pyright: ignore[reportMissingTypeArgument]
    """The attribute overrides YAML editor, validating what it receives.

    See _CommandsEditor for why the validation lives in the data schema.

    """

    def __call__(self, data: Any) -> Any:
        """Validate the attribute overrides sent by the YAML editor.

        Args:
            data (Any): The object the browser parsed from the editor's text.

        Returns:
            Any: The submitted object unchanged, or an empty mapping for an emptied editor.

        Raises:
            probatio.Invalid: If the value is not a mapping of overrides naming known entities.

        """
        if not data:
            return {}

        if not isinstance(data, dict):
            raise probatio.Invalid(ERROR_INVALID_YAML)

        try:
            validated = ATTRS_SCHEMA(data)
        except probatio.Invalid as err:
            raise probatio.Invalid(ERROR_INVALID_YAML) from err

        if problems := _attribute_problems(async_get_hass(), validated):
            raise probatio.Invalid(_problems_message(problems))

        return cast("dict[str, Any]", data)


class CustomUniversalMediaPlayerConfigFlow(ConfigFlow, domain=DOMAIN):  # pylint: disable=too-many-public-methods
    """Handle a config flow for the custom universal media player.

    Attributes:
        _data (dict[str, Any]): The configuration collected by the flow steps.
        _title (str): The title of the config entry being created or edited.
        _reconfigure_entry (ConfigEntry | None): The config entry being reconfigured, or None when adding a new one.

    """

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        """Initialize the config flow state."""
        self._data: dict[str, Any] = {}
        self._title: str = ""
        self._reconfigure_entry: ConfigEntry | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle the first step: name and children selection.

        Args:
            user_input (dict[str, Any] | None): The submitted form data, or None on first display.

        Returns:
            ConfigFlowResult: The next step's flow result.

        """
        errors: dict[str, str] = {}

        if user_input is not None:
            unique_id = random_uuid_hex()
            await self.async_set_unique_id(unique_id)
            self._abort_if_unique_id_configured()

            self._title = user_input[CONF_NAME]
            self._data[CONF_NAME] = user_input[CONF_NAME]
            self._data[CONF_CHILDREN] = user_input[CONF_CHILDREN]
            self._data[CONF_UNIQUE_ID] = unique_id

            return await self.async_step_device_class()

        schema = probatio.Schema(
            {
                probatio.Required(CONF_CHILDREN, default=[]): EntitySelector(
                    EntitySelectorConfig(domain=MEDIA_PLAYER_DOMAIN, multiple=True, reorder=True),
                ),
                probatio.Required(CONF_NAME): TextSelector(),
            },
        )

        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_device_class(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle the device class confirmation step.

        Args:
            user_input (dict[str, Any] | None): The submitted form data, or None on first display.

        Returns:
            ConfigFlowResult: The next step's flow result.

        """
        if user_input is not None:
            device_class = user_input[CONF_DEVICE_CLASS]
            self._data[CONF_DEVICE_CLASS] = None if device_class == CONF_DEVICE_CLASS_NONE else device_class
            return await self.async_step_config_menu()

        suggested = self._suggest_device_class()
        current = self._data.get(CONF_DEVICE_CLASS) or CONF_DEVICE_CLASS_NONE

        schema = probatio.Schema(
            {
                probatio.Optional(CONF_DEVICE_CLASS, default=current): SelectSelector(
                    SelectSelectorConfig(
                        options=list(DEVICE_CLASS_OPTIONS),
                        translation_key="device_class",
                        mode=SelectSelectorMode.DROPDOWN,
                    ),
                ),
            },
        )

        return self.async_show_form(
            step_id="device_class",
            data_schema=schema,
            description_placeholders={"suggested_device_class": DEVICE_CLASS_LABELS[suggested]},
        )

    def _suggest_device_class(self) -> str:
        """Suggest a device class based on the selected children's current state.

        Returns:
            str: The most common device class among the children, or the "none"
            sentinel if none is found.

        """
        child_classes = [
            device_class
            for entity_id in self._data.get(CONF_CHILDREN, [])
            if (state := self.hass.states.get(entity_id)) is not None
            and (device_class := state.attributes.get(ATTR_DEVICE_CLASS))
        ]

        if not child_classes:
            return CONF_DEVICE_CLASS_NONE

        return Counter(child_classes).most_common(1)[0][0]

    async def async_step_config_menu(self, _user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Offer to configure commands via pickers, raw YAML, or skip to attributes.

        Args:
            _user_input (dict[str, Any] | None): Unused; menu selection is handled via dedicated steps.

        Returns:
            ConfigFlowResult: A menu flow result with the children, device class, commands,
            attributes, advanced, export and finalize options.

        """
        guided_label = "Configure commands - Guided"
        if not self._data.get(CONF_CHILDREN) or not self._children_have_any_capability() or self._has_custom_commands():
            guided_label += " (⚠️)"

        return self.async_show_menu(
            step_id="config_menu",
            menu_options={
                "config_children": "Edit children",
                "config_device_class": "Edit device class",
                "config_guided": guided_label,
                "config_custom": "Configure commands - Custom (YAML)",
                "config_attributes": "Configure attributes - Custom (YAML)",
                "config_advanced": "Advanced configuration",
                "config_export": "Export full configuration (YAML)",
                "config_save": "Finalize configuration",
            },
        )

    async def async_step_config_device_class(self, _user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the device class step, reachable from the config menu.

        Args:
            _user_input (dict[str, Any] | None): Unused.

        Returns:
            ConfigFlowResult: The device class step's flow result.

        """
        return await self.async_step_device_class()

    def _has_custom_commands(self) -> bool:
        """Check whether any current command is not a plain entity+action pick.

        Returns:
            bool: True if at least one command would be lost by the guided picker.

        """
        existing_commands: dict[str, Any] = self._data.get(CONF_COMMANDS, {})
        return any(not _is_simple_command(command) for command in existing_commands.values())

    async def async_step_config_guided(self, _user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the entity/action picker step.

        Guided configuration requires at least one child to be selected, and
        that at least one of them supports a known command; if not, an
        explicit warning screen is shown instead of an empty picker. If
        custom commands would be lost, asks for confirmation first.

        Args:
            _user_input (dict[str, Any] | None): Unused.

        Returns:
            ConfigFlowResult: A warning screen, the confirmation menu, or the entity/action
            picker step's flow result.

        """
        if not self._data.get(CONF_CHILDREN) or not self._children_have_any_capability():
            return await self.async_step_config_guided_no_children()

        if self._has_custom_commands():
            return await self.async_step_config_guided_confirm()

        return await self.async_step_config_commands()

    def _available_features(self) -> MediaPlayerEntityFeature:
        """Compute the union of supported_features across the selected children.

        Returns:
            MediaPlayerEntityFeature: The bitwise OR of all children's supported_features, 0 if none
            are currently available.

        """
        available_features = MediaPlayerEntityFeature(0)

        for entity_id in self._data.get(CONF_CHILDREN, []):
            state = self.hass.states.get(entity_id)
            if state is not None:
                available_features |= MediaPlayerEntityFeature(state.attributes.get(ATTR_SUPPORTED_FEATURES, 0))

        return available_features

    def _children_have_any_capability(self) -> bool:
        """Check whether any selected child supports at least one known command.

        Returns:
            bool: True if at least one child's supported_features overlaps with
            at least one of the known commands' required feature.

        """
        available_features = self._available_features()

        return any(bool(available_features & required) for required in ACTION_REQUIRED_FEATURE.values())

    async def async_step_config_guided_no_children(
        self,
        _user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Warn that guided configuration requires at least one capable child.

        Args:
            _user_input (dict[str, Any] | None): Unused; menu selection is handled via dedicated steps.

        Returns:
            ConfigFlowResult: A menu flow result with "edit children" and "back" options.

        """
        return self.async_show_menu(
            step_id="config_guided_no_children",
            menu_options={
                "config_children": "Edit children",
                "config_menu": "Go back",
            },
        )

    async def async_step_config_children(self, _user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the children step, reachable from the config menu.

        Args:
            _user_input (dict[str, Any] | None): Unused.

        Returns:
            ConfigFlowResult: The children step's flow result.

        """
        return await self.async_step_children()

    async def async_step_children(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Edit the selected children.

        Args:
            user_input (dict[str, Any] | None): The submitted form data, or None on first display.

        Returns:
            ConfigFlowResult: The device class step's flow result.

        """
        if user_input is not None:
            self._data[CONF_CHILDREN] = user_input[CONF_CHILDREN]
            return await self.async_step_config_device_class()

        schema = probatio.Schema(
            {
                probatio.Required(CONF_CHILDREN, default=self._data.get(CONF_CHILDREN, [])): EntitySelector(
                    EntitySelectorConfig(domain=MEDIA_PLAYER_DOMAIN, multiple=True, reorder=True),
                ),
            },
        )

        return self.async_show_form(step_id="children", data_schema=schema)

    async def async_step_config_advanced(self, _user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the advanced settings step, reachable from the config menu.

        Args:
            _user_input (dict[str, Any] | None): Unused.

        Returns:
            ConfigFlowResult: The advanced settings step's flow result.

        """
        return await self.async_step_advanced()

    async def async_step_advanced(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Edit advanced settings.

        Args:
            user_input (dict[str, Any] | None): The submitted form data, or None on first display.

        Returns:
            ConfigFlowResult: The config menu's flow result.

        """
        errors: dict[str, str] = {}

        if user_input is not None:
            active_child_template = user_input.get(CONF_ACTIVE_CHILD_TEMPLATE) or None
            state_template = user_input.get(CONF_STATE_TEMPLATE) or None

            if active_child_template and not self._active_child_template_result_is_valid(active_child_template):
                errors[CONF_ACTIVE_CHILD_TEMPLATE] = "invalid_active_child_template_result"
            if state_template and not self._template_result_is_valid(state_template):
                errors[CONF_STATE_TEMPLATE] = "invalid_template_result"

            if not errors:
                self._data[CONF_BROWSE_MEDIA_ENTITY] = user_input.get(CONF_BROWSE_MEDIA_ENTITY) or None
                self._data[CONF_ACTIVE_CHILD_TEMPLATE] = active_child_template
                self._data[CONF_STATE_TEMPLATE] = state_template
                self._data[CONF_HIDDEN_FEATURES] = list(user_input.get(CONF_HIDDEN_FEATURES) or [])
                self._data[CONF_IGNORE_SEASON_EPISODE_UNKNOWN] = bool(
                    user_input.get(CONF_IGNORE_SEASON_EPISODE_UNKNOWN, False),
                )
                self._data[CONF_REFRESH_ACTIVE_CHILD] = bool(user_input.get(CONF_REFRESH_ACTIVE_CHILD, False))
                return await self.async_step_config_menu()

        schema = probatio.Schema(
            {
                probatio.Optional(CONF_BROWSE_MEDIA_ENTITY): EntitySelector(
                    EntitySelectorConfig(
                        domain=MEDIA_PLAYER_DOMAIN,
                        filter=[{"supported_features": ["media_player.MediaPlayerEntityFeature.BROWSE_MEDIA"]}],
                    ),
                ),
                probatio.Optional(CONF_ACTIVE_CHILD_TEMPLATE): TemplateSelector(),
                probatio.Optional(CONF_STATE_TEMPLATE): TemplateSelector(),
                probatio.Optional(CONF_HIDDEN_FEATURES, default=[]): SelectSelector(
                    SelectSelectorConfig(
                        options=list(HIDDEN_FEATURE_OPTIONS),
                        multiple=True,
                        translation_key="hidden_features",
                        mode=SelectSelectorMode.DROPDOWN,
                    ),
                ),
                probatio.Optional(CONF_IGNORE_SEASON_EPISODE_UNKNOWN, default=False): BooleanSelector(),
                probatio.Optional(CONF_REFRESH_ACTIVE_CHILD, default=False): BooleanSelector(),
            },
        )
        suggested_values = (
            user_input
            if errors
            else {
                CONF_BROWSE_MEDIA_ENTITY: self._data.get(CONF_BROWSE_MEDIA_ENTITY),
                CONF_ACTIVE_CHILD_TEMPLATE: self._data.get(CONF_ACTIVE_CHILD_TEMPLATE),
                CONF_STATE_TEMPLATE: self._data.get(CONF_STATE_TEMPLATE),
                CONF_HIDDEN_FEATURES: self._data.get(CONF_HIDDEN_FEATURES, []),
                CONF_IGNORE_SEASON_EPISODE_UNKNOWN: self._data.get(CONF_IGNORE_SEASON_EPISODE_UNKNOWN, False),
                CONF_REFRESH_ACTIVE_CHILD: self._data.get(CONF_REFRESH_ACTIVE_CHILD, False),
            }
        )

        return self.async_show_form(
            step_id="advanced",
            data_schema=self.add_suggested_values_to_schema(schema, suggested_values),
            errors=errors,
        )

    def _template_result_is_valid(self, raw_template: str) -> bool:
        """Check that a template renders to a plain string, as required at runtime.

        Both active_child_template and state_template are rendered and used
        directly (as an entity_id lookup or a state value, respectively) -
        a template that renders to a non-string (e.g. a bare boolean
        expression like "{{ is_state(...) }}") would crash or produce a
        nonsensical state at runtime instead of failing here. A template
        that fails to render at all (e.g. a typo referencing an undefined
        Jinja2 variable) is also invalid - referencing an entity that isn't
        loaded yet is not an error case here, since the correct way to do
        so (`states('media_player.x')`) always renders to a string.

        Args:
            raw_template (str): The template source to render and check.

        Returns:
            bool: True if the template renders to a string, False if it fails to
            render or renders to a non-string value.

        """
        try:
            result = cv.template(raw_template).async_render(parse_result=True)
        except TemplateError:
            return False

        return isinstance(result, str)

    def _active_child_template_result_is_valid(self, raw_template: str) -> bool:
        """Check that active_child_template renders to a child entity_id, or to None.

        Unlike state_template, None is a meaningful result here: the field's
        own description - and the upstream universal media player it comes
        from - document it as "the entity_id of the child selected as active,
        or None to use the default behavior". Rendering nothing at all says
        the same thing, since the entity only tests the result for
        truthiness. Anything else that is not a string (a bare boolean such
        as "{{ is_state(...) }}", a number) is still rejected.

        Args:
            raw_template (str): The template source to render and check.

        Returns:
            bool: True if the template renders to None, to an empty string, or to
            the entity_id of an existing media_player entity, False otherwise
            (including if the template fails to render).

        """
        try:
            result = cv.template(raw_template).async_render(parse_result=True)
        except TemplateError:
            return False

        if result is None:
            return True

        if not isinstance(result, str):
            return False

        if not result:
            return True

        state = self.hass.states.get(result)
        return state is not None and state.domain == MEDIA_PLAYER_DOMAIN

    async def async_step_config_guided_confirm(self, _user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Warn that guided configuration may lose custom command rules.

        Args:
            _user_input (dict[str, Any] | None): Unused; menu selection is handled via dedicated steps.

        Returns:
            ConfigFlowResult: A menu flow result with "continue" and "back" options.

        """
        return self.async_show_menu(
            step_id="config_guided_confirm",
            menu_options={
                "config_guided_proceed": "I understand, continue and lose some data",
                "config_menu": "Go back",
            },
        )

    async def async_step_config_guided_proceed(self, _user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Proceed to the entity/action picker step after confirmation.

        Args:
            _user_input (dict[str, Any] | None): Unused.

        Returns:
            ConfigFlowResult: The entity/action picker step's flow result.

        """
        return await self.async_step_config_commands()

    async def async_step_config_custom(self, _user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the raw YAML commands step.

        Args:
            _user_input (dict[str, Any] | None): Unused.

        Returns:
            ConfigFlowResult: The YAML commands step's flow result.

        """
        return await self.async_step_config_commands_custom()

    async def async_step_config_attributes(self, _user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Skip straight to the attributes step, keeping commands as-is.

        Args:
            _user_input (dict[str, Any] | None): Unused.

        Returns:
            ConfigFlowResult: The attributes step's flow result.

        """
        return await self.async_step_config_attributes_custom()

    async def async_step_config_export(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the whole configuration as the equivalent YAML, to copy from.

        The text reflects what has been entered so far, saved or not, so it can
        be checked before finalizing. Nothing is read back from the form:
        submitting it only returns to the menu.

        Args:
            user_input (dict[str, Any] | None): The submitted form data, or None on first display.

        Returns:
            ConfigFlowResult: The export form, then the config menu's flow result.

        """
        if user_input is not None:
            return await self.async_step_config_menu()

        schema = probatio.Schema({probatio.Optional(CONF_EXPORT): TextSelector(TextSelectorConfig(multiline=True))})

        return self.async_show_form(
            step_id="config_export",
            data_schema=self.add_suggested_values_to_schema(schema, {CONF_EXPORT: _to_platform_yaml(self._data)}),
        )

    async def async_step_config_save(self, _user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Save the entry directly from the menu, keeping attributes as-is.

        Args:
            _user_input (dict[str, Any] | None): Unused.

        Returns:
            ConfigFlowResult: The final flow result, creating or updating the config entry.

        """
        self._data.setdefault(CONF_ATTRS, {})
        self._data.setdefault(CONF_COMMANDS, {})
        return self._finalize()

    async def async_step_config_commands(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:  # pylint: disable=too-many-locals
        """Handle the entity/action picker step.

        Submitting this screen replaces all commands with what is picked
        here. Any existing command that cannot be represented as a plain
        entity+action pick (e.g. it has extra data or multiple targets) and
        is not re-entered here is discarded.

        Args:
            user_input (dict[str, Any] | None): The submitted form data, or None on first display.

        Returns:
            ConfigFlowResult: The next step's flow result.

        """
        errors: dict[str, str] = {}
        incomplete_keys: set[str] = set()

        if user_input is not None:
            picked: dict[str, Any] = {}
            incomplete_by_section: dict[str, list[str]] = {}

            for category, keys in COMMAND_CATEGORIES:
                section_data = user_input.get(_category_section(category), {})

                for key in keys:
                    entity_id = section_data.get(_entity_field(key)) or section_data.get(
                        _entity_field(key, error=True),
                    )
                    action = section_data.get(_action_field(key))

                    if not entity_id and not action:
                        continue

                    if not entity_id or not action:
                        incomplete_by_section.setdefault(_category_section(category), []).append(key)
                        continue

                    picked[key] = {"action": action, "target": {"entity_id": entity_id}}

            if incomplete_by_section:
                for section_name, section_keys in incomplete_by_section.items():
                    errors[section_name] = "incomplete_command"
                    incomplete_keys.update(section_keys)
            else:
                self._data[CONF_COMMANDS] = picked
                return await self.async_step_config_menu()

        schema, suggested_values = self._commands_schema(user_input if errors else None, incomplete_keys)

        return self.async_show_form(
            step_id="config_commands",
            data_schema=self.add_suggested_values_to_schema(schema, suggested_values),
            errors=errors,
        )

    def _commands_schema(  # pylint: disable=too-many-locals
        self,
        user_input: dict[str, Any] | None = None,
        incomplete_keys: set[str] | None = None,
    ) -> tuple[probatio.Schema, dict[str, Any]]:
        """Build the entity/action picker schema, grouped by category.

        Each category is a collapsible section (collapsed by default), and
        all commands are always shown so a command can be redirected to any
        action regardless of what the children natively support. Existing
        commands are pre-filled where possible, but submitting this screen
        replaces all commands with what is picked here - a command left
        blank has no suggestion and is not carried over.

        The entity field has no schema default: it's pre-filled via a
        suggested_value instead, so clearing it in the UI is respected on
        submission instead of silently falling back to the old value.

        Args:
            user_input (dict[str, Any] | None): The previously submitted (invalid) form data, if any, so the form can be redisplayed with what the user typed instead of reverting to the previously saved commands.
            incomplete_keys (set[str] | None): Command keys whose entity field should carry a warning marker in its label, because only one of entity/action was filled in on the last submission.

        Returns:
            tuple[probatio.Schema, dict[str, Any]]: A tuple of the probatio schema for the actions form, and the
            suggested values to overlay on it (keyed by section name).

        """
        children = self._data.get(CONF_CHILDREN, [])
        existing_commands: dict[str, Any] = self._data.get(CONF_COMMANDS, {})
        incomplete_keys = incomplete_keys or set()
        schema_dict: dict[Any, Any] = {}
        suggested_values: dict[str, Any] = {}

        entity_selector_config: EntitySelectorConfig = {"domain": MEDIA_PLAYER_DOMAIN}
        if children:
            entity_selector_config["include_entities"] = children

        available_features = self._available_features()

        for category, keys in COMMAND_CATEGORIES:
            category_schema: dict[Any, Any] = {}
            category_suggested: dict[str, Any] = {}
            resubmitted = user_input.get(_category_section(category), {}) if user_input else None

            for key in keys:
                has_error = key in incomplete_keys
                entity_field = _entity_field(key, error=has_error)

                if resubmitted is not None:
                    suggested_entity = resubmitted.get(_entity_field(key)) or resubmitted.get(
                        _entity_field(key, error=True),
                    )
                    suggested_action = resubmitted.get(_action_field(key))
                else:
                    existing = existing_commands.get(key)
                    suggested_entity = _extract_entity_id(existing) if existing else None
                    if suggested_entity not in children:
                        suggested_entity = None

                    suggested_action = None
                    if suggested_entity:
                        suggested_action = (existing.get("action") if existing else None) or (
                            f"{MEDIA_PLAYER_DOMAIN}.{key}"
                        )

                if suggested_entity:
                    category_suggested[entity_field] = suggested_entity
                if suggested_action:
                    category_suggested[_action_field(key)] = suggested_action

                action_options = {
                    action
                    for action in ACTION_OPTIONS
                    if bool(available_features & ACTION_REQUIRED_FEATURE.get(action.split(".", 1)[1], 0))
                }
                if suggested_action:
                    action_options.add(suggested_action)

                category_schema[probatio.Optional(entity_field)] = EntitySelector(entity_selector_config)
                category_schema[probatio.Optional(_action_field(key))] = SelectSelector(
                    SelectSelectorConfig(options=sorted(action_options), mode=SelectSelectorMode.DROPDOWN),
                )

            if category_schema:
                section_name = _category_section(category)
                schema_dict[probatio.Optional(section_name)] = section(
                    probatio.Schema(category_schema),
                    SectionConfig({"collapsed": True}),
                )
                if category_suggested:
                    suggested_values[section_name] = category_suggested

        return probatio.Schema(schema_dict), suggested_values

    async def async_step_config_commands_custom(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle the YAML review step, the source of truth for commands.

        Args:
            user_input (dict[str, Any] | None): The submitted form data, or None on first display.

        Returns:
            ConfigFlowResult: The next step's flow result (the config menu, to continue to
            attributes or revise the commands further).

        """
        errors: dict[str, str] = {}
        problems: list[str] = []

        if user_input is not None:
            # The YAML editor parses the text in the browser and sends the
            # resulting object, never text that does not parse.
            parsed = user_input.get(CONF_COMMANDS)

            if not parsed:
                self._data[CONF_COMMANDS] = {}
                return await self.async_step_config_menu()

            if not isinstance(parsed, dict):
                errors["base"] = "invalid_yaml"
            else:
                try:
                    validated = CMD_SCHEMA(parsed)
                except probatio.Invalid:
                    errors["base"] = "invalid_action"
                else:
                    problems = _command_problems(self.hass, validated)
                    if problems:
                        errors["base"] = "invalid_commands"
                    else:
                        self._data[CONF_COMMANDS] = _detemplatize(validated)

            if not errors:
                return await self.async_step_config_menu()

        description_placeholders = {"problems": _format_problems(problems)}
        schema, preview = self._commands_review_schema(user_input if errors else None)

        return self.async_show_form(
            step_id="config_commands_custom",
            data_schema=self.add_suggested_values_to_schema(schema, {CONF_COMMANDS: preview}),
            errors=errors,
            description_placeholders=description_placeholders,
        )

    def _find_unknown_entities(self, commands: dict[str, Any]) -> set[str]:
        """Find target entity_ids referenced in commands that don't exist.

        Args:
            commands (dict[str, Any]): The command key to command dict mapping.

        Returns:
            set[str]: The set of entity_ids referenced in a target that have no
            matching state in Home Assistant.

        """
        return _find_unknown_command_entities(self.hass, commands)

    def _find_unknown_actions(self, commands: dict[str, Any]) -> set[str]:
        """Find actions referenced in commands that don't match a registered service.

        Args:
            commands (dict[str, Any]): The command key to command dict mapping.

        Returns:
            set[str]: The set of "domain.service" actions that have no matching
            registered Home Assistant service.

        """
        return _find_unknown_command_actions(self.hass, commands)

    def _commands_review_schema(self, user_input: dict[str, Any] | None = None) -> tuple[probatio.Schema, Any]:
        """Build the review step schema, a single YAML editor for all commands.

        An ObjectSelector with no fields is rendered as Home Assistant's YAML
        editor, which highlights YAML and Jinja, flags syntax errors and
        completes entity ids; it hands the parsed object to the flow.

        The field has no schema default: it's pre-filled via a suggested_value
        instead, so clearing the editor and submitting it empty is respected
        instead of the frontend silently reverting to the previous value.

        Args:
            user_input (dict[str, Any] | None): The previously submitted (invalid) form data, if any, so the form can be redisplayed with what the user typed instead of reverting to the previously saved commands.

        Returns:
            tuple[probatio.Schema, Any]: A tuple of the probatio schema for the review form, and the
            suggested value to overlay on it.

        """
        preview: Any = user_input.get(CONF_COMMANDS) if user_input is not None else self._data.get(CONF_COMMANDS)

        schema = probatio.Schema({probatio.Optional(CONF_COMMANDS): _CommandsEditor()})
        return schema, preview or {}

    async def async_step_config_attributes_custom(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle the raw YAML attribute overrides step.

        Args:
            user_input (dict[str, Any] | None): The submitted form data, or None on first display.

        Returns:
            ConfigFlowResult: The config menu's flow result.

        """
        errors: dict[str, str] = {}
        problems: list[str] = []

        if user_input is not None:
            # Parsed in the browser by the YAML editor, as for the commands.
            raw = user_input.get(CONF_ATTRS)
            parsed_attrs: dict[str, Any] = {}

            if raw:
                try:
                    parsed_attrs = ATTRS_SCHEMA(raw)
                except probatio.Invalid:
                    errors["base"] = "invalid_yaml"
                else:
                    problems = _attribute_problems(self.hass, parsed_attrs)
                    if problems:
                        errors["base"] = "invalid_commands"
                    else:
                        unknown_attrs = self._find_unknown_attribute_names(parsed_attrs)
                        if unknown_attrs:
                            # Informational, not a problem: a media_player only
                            # exposes its media_* and entity_picture attributes
                            # while it is playing, so an override naming one
                            # reads as missing whenever the child is idle.
                            _LOGGER.info(
                                "Attributes not currently present on their referenced entity "
                                "(may be normal depending on state): %s",
                                ", ".join(sorted(unknown_attrs)),
                            )

            if not errors:
                self._data[CONF_ATTRS] = parsed_attrs
                return await self.async_step_config_menu()

        preview: Any = (user_input.get(CONF_ATTRS) if user_input else None) if errors else self._data.get(CONF_ATTRS)

        description_placeholders = {"problems": _format_problems(problems)}

        schema = probatio.Schema({probatio.Optional(CONF_ATTRS): _AttributesEditor()})

        return self.async_show_form(
            step_id="config_attributes_custom",
            data_schema=self.add_suggested_values_to_schema(schema, {CONF_ATTRS: preview or {}}),
            errors=errors,
            description_placeholders=description_placeholders,
        )

    def _find_unknown_attribute_names(self, attrs: dict[str, Any]) -> set[str]:
        """Find attribute names not currently present on their referenced entity.

        This is informational only: an entity may legitimately not expose an
        attribute in its current state (e.g. volume_level while off), so this
        does not block saving - it only helps catch obvious typos.

        Args:
            attrs (dict[str, Any]): The attribute name to "entity_id|attribute" mapping.

        Returns:
            set[str]: A set of "entity_id|attribute" strings for attributes not found
            on any of their referenced entities' current state.

        """
        missing: set[str] = set()

        for value in attrs.values():
            entity_ids, attr_name = _parse_attribute_value(value)
            if attr_name is None:
                continue

            found = any(
                (state := self.hass.states.get(entity_id)) is not None and attr_name in state.attributes
                for entity_id in entity_ids
            )
            if not found:
                missing.add(value)

        return missing

    def _finalize(self) -> ConfigFlowResult:
        """Create or update the config entry with the accumulated data.

        Returns:
            ConfigFlowResult: The final flow result.

        """
        if self._reconfigure_entry is not None:
            return self.async_update_reload_and_abort(self._reconfigure_entry, data=self._data)

        return self.async_create_entry(title=self._title, data=self._data)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:  # pylint: disable=unused-argument
        """Handle a reconfigure request, going straight to the config menu.

        Args:
            user_input (dict[str, Any] | None): Unused; reconfigure always re-enters at the config menu.

        Returns:
            ConfigFlowResult: The config menu's flow result.

        """
        entry = self._get_reconfigure_entry()
        self._reconfigure_entry = entry
        self._data = dict(entry.data)
        self._title = entry.title

        return await self.async_step_config_menu()

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import an existing YAML platform configuration.

        Args:
            import_data (dict[str, Any]): The PLATFORM_SCHEMA-validated YAML configuration.

        Returns:
            ConfigFlowResult: The resulting flow result, creating a config entry or aborting
            if one is already configured for this unique ID.

        """
        unique_id = import_data.get(CONF_UNIQUE_ID) or slugify(import_data[CONF_NAME])

        active_child_template = import_data.get(CONF_ACTIVE_CHILD_TEMPLATE)
        state_template = import_data.get(CONF_STATE_TEMPLATE)

        data: dict[str, Any] = {
            CONF_NAME: import_data[CONF_NAME],
            CONF_CHILDREN: import_data.get(CONF_CHILDREN, []),
            CONF_COMMANDS: _detemplatize(import_data.get(CONF_COMMANDS, {})),
            CONF_ATTRS: import_data.get(CONF_ATTRS, {}),
            CONF_BROWSE_MEDIA_ENTITY: import_data.get(CONF_BROWSE_MEDIA_ENTITY),
            CONF_UNIQUE_ID: unique_id,
            CONF_DEVICE_CLASS: import_data.get(CONF_DEVICE_CLASS),
            CONF_ACTIVE_CHILD_TEMPLATE: active_child_template.template if active_child_template else None,
            CONF_STATE_TEMPLATE: state_template.template if state_template else None,
            CONF_HIDDEN_FEATURES: import_data.get(CONF_HIDDEN_FEATURES, []),
            CONF_IGNORE_SEASON_EPISODE_UNKNOWN: import_data.get(CONF_IGNORE_SEASON_EPISODE_UNKNOWN, False),
            CONF_REFRESH_ACTIVE_CHILD: import_data.get(CONF_REFRESH_ACTIVE_CHILD, False),
        }

        async_create_issue(
            self.hass,
            DOMAIN,
            f"deprecated_yaml_{import_data[CONF_NAME]}",
            breaks_in_ha_version=None,
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=IssueSeverity.WARNING,
            translation_key="deprecated_yaml",
            translation_placeholders={"integration_title": "Custom universal media player"},
        )

        await self.async_set_unique_id(unique_id)

        # The YAML stays the source of truth for as long as it is there: pass
        # the freshly read configuration as updates so an edit to the YAML is
        # picked up on the next restart, and so an entry written by a version
        # that mangled it is rewritten rather than kept forever. Without this
        # the very first import wins and nothing can ever correct it.
        self._abort_if_unique_id_configured(updates=data)

        return self.async_create_entry(title=data[CONF_NAME], data=data)
