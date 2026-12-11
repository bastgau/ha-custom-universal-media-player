# Custom universal media player

@.claude/ha-integration.md

The line above imports the context shared by every integration of the `ha-dev-environment` template, kept in step by `copier update`. This file belongs to the repository: the template generates it once and never touches it again. Fill in the sections below; what they state overrides the shared defaults.

## What it does

A fork of Home Assistant's core `universal` media player. It combines several child `media_player` entities into one `media_player` entity that mirrors the active child and routes each command to the child or action configured for it.

On top of upstream:

- more child attributes passed through (`app_id`, `app_name`, `group_members`, `media_*` ...), listed in the README;
- set up through a config flow (guided and YAML command editors, attribute overrides, advanced options, export as YAML, reconfigure);
- options `hidden_features`, `ignore_season_episode_unknown`, `refresh_active_child`;
- `group_members` mapped between real and virtual players.

One config entry = one player entity. The legacy YAML `platform: custom_universal_media_player` is still imported into a config entry, with a repair issue.

## Data source

No external service (`iot_class: calculated`). The source is the Home Assistant state machine: the states and attributes of the child entities, tracked through state change events and template results (`should_poll = False`), plus the actions the commands call.

The reference is upstream `homeassistant/components/universal/media_player.py` at the `homeassistant` pin: compare with it when a behaviour is in doubt.

## Pitfalls of the data source

- Children publish odd values: Kodi sends `-1` for season and episode; some children change the programme without a new state (hence the opt-in options).
- Home Assistant refuses an action whose feature is not advertised: hiding a feature disables its action too.
- Only a command that calls `media_player.<same command>` gets the value forwarded; any other action reads it from template variables (`volume_level`, `source`, ...).
- Children report real entity ids in `group_members`: map them back to virtual players through `active_child`, and resolve a virtual player to its active child before a join.
- Only `state_template`, `active_child_template` and a command's `action`/`target`/`data` are templates; `attributes` and `browse_media_entity` are entity ids.
- While a YAML block exists it is the source of truth: UI edits to its entry are overwritten at restart.

## Fixed decisions

- Push-driven entity, no coordinator, no polling: it reacts to its children's state changes.
- Nothing persisted with `Store`: after a restart the state is rebuilt from the children.
- Configuration lives in `entry.data` (not options); a random hex unique id for a UI entry, the YAML `unique_id` or slugified name for an import. Reconfigure reuses the flow.
- Stay compatible with the upstream YAML schema: the export must paste back as a working `media_player:` block.
- Config entry `VERSION` 1; bump `MINOR_VERSION` and migrate in `async_migrate_entry` whenever the stored shape changes.
- `state_attributes` is overridden on purpose (final in core) to publish the extra attributes.

## What does not apply from the shared defaults

- "The client is a boundary" and "No blocking I/O": there is no client and no external I/O.
- `DataUpdateCoordinator`, `Store` and "Designed for restarts": see Fixed decisions.
- `ConfigEntryNotReady`, `UpdateFailed`, `ConfigEntryAuthFailed`: nothing can fail to connect.
- Diagnostics with redacted secrets: there are no secrets; diagnostics are not required.
- `entry.runtime_data`: nothing to share between platforms.

## README

In English, for users. It lists the attributes added over upstream, walks through every config flow screen and option, explains the YAML import, which fields accept a template, and how values reach commands. Any new option, screen or change of behaviour updates it in the same pull request.

The minimum Home Assistant version it states must match `hacs.json`.

## Brand

`brand/` holds `icon.png` and `icon@2x.png` only: no logo, no dark variant, and no SVG source in `docs/brand/source/`. A redesign goes through the `ha-webdesigner` agent.

## Review points

- A behaviour that differs from upstream `universal` is deliberate and documented, never accidental.
- A new option reaches every layer: `const.py`, the config flow step, `strings.json` and `translations/en.json`, the YAML platform schema and import, the YAML export, the README and the tests.
- Properties only read `hass.states`; no I/O in a property.
- A change of the stored data shape comes with a migration.
- Both the UI path and the YAML import path are tested.
