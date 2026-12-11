"""Provides the constants needed for component."""

from datetime import timedelta

from homeassistant.components.media_player import MediaPlayerEntityFeature

ATTR_ACTIVE_CHILD: str = "active_child"
ATTR_ENTITY_PICTURE_LOCAL: str = "entity_picture_local"
CONF_ACTIVE_CHILD_TEMPLATE: str = "active_child_template"
CONF_ATTRS: str = "attributes"
CONF_BROWSE_MEDIA_ENTITY: str = "browse_media_entity"
CONF_CHILDREN: str = "children"
CONF_COMMANDS: str = "commands"
CONF_DEVICE_CLASS_NONE: str = "none"
CONF_EXPORT: str = "export"
CONF_HIDDEN_FEATURES: str = "hidden_features"
CONF_IGNORE_SEASON_EPISODE_UNKNOWN: str = "ignore_season_episode_unknown"
CONF_REFRESH_ACTIVE_CHILD: str = "refresh_active_child"
DOMAIN: str = "custom_universal_media_player"
REFRESH_ACTIVE_CHILD_INTERVAL: timedelta = timedelta(seconds=30)

# Names (lowercase) of every MediaPlayerEntityFeature, offered by the "hidden features" option
HIDDEN_FEATURE_OPTIONS: tuple[str, ...] = tuple(
    str(feature.name).lower() for feature in MediaPlayerEntityFeature if feature.name
)
