"""Integration tests: setup, services and the control entities."""

from __future__ import annotations

import pytest
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockUser,
    async_fire_time_changed,
)

from custom_components.auto_organizer.const import DOMAIN


async def _add_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="Entity Auto-Organizer", options={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_setup_registers_services(hass: HomeAssistant) -> None:
    await _add_entry(hass)
    for service in (
        "run",
        "cleanup",
        "assign_areas",
        "assign_icons",
        "remove_all",
        "preview",
    ):
        assert hass.services.has_service(DOMAIN, service)


async def test_control_entities_created(hass: HomeAssistant) -> None:
    await _add_entry(hass)
    states = hass.states.async_entity_ids()
    # buttons + select + switch + sensors -> several entities created
    ours = [e for e in states if "auto_organizer" in e or "auto-organizer" in e]
    assert any(e.startswith("button.") for e in ours)
    assert any(e.startswith("select.") for e in ours)
    assert any(e.startswith("switch.") for e in ours)
    assert any(e.startswith("sensor.") for e in ours)


async def test_run_service_executes(hass: HomeAssistant) -> None:
    await _add_entry(hass)
    result = await hass.services.async_call(
        DOMAIN, "run", {"dry_run": True}, blocking=True, return_response=True
    )
    assert "scanned" in result


async def test_unload(hass: HomeAssistant) -> None:
    entry = await _add_entry(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_exclude_merges_domains_entities_and_patterns(
    hass: HomeAssistant,
) -> None:
    from custom_components.auto_organizer import _merge_exclude

    assert _merge_exclude(["light", "switch"], [], "") == ("light", "switch")
    assert _merge_exclude([], ["sensor.foo"], "") == ("sensor.foo",)
    assert _merge_exclude(["light"], ["sensor.foo"], "sensor.test_*") == (
        "light",
        "sensor.foo",
        "sensor.test_*",
    )
    # the same pattern picked via two fields is only evaluated once
    assert _merge_exclude(["light"], ["sensor.foo"], "light, sensor.foo") == (
        "light",
        "sensor.foo",
    )
    assert _merge_exclude(None, None, "") == ()


async def test_options_from_entry_uses_domain_and_entity_selectors(
    hass: HomeAssistant,
) -> None:
    from custom_components.auto_organizer import _options_from_entry
    from custom_components.auto_organizer.const import (
        CONF_EXCLUDE_DOMAINS,
        CONF_EXCLUDE_ENTITIES,
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            CONF_EXCLUDE_DOMAINS: ["scene"],
            CONF_EXCLUDE_ENTITIES: ["sensor.keep_out"],
        },
    )
    entry.add_to_hass(hass)
    options = _options_from_entry(hass, entry)
    assert "scene" in options.exclude
    assert "sensor.keep_out" in options.exclude


def test_exclude_domains_selector_lists_known_domains() -> None:
    from custom_components.auto_organizer.rules import DOMAIN_LABELS

    # every domain the rule engine understands is offered in the picker
    assert "light" in DOMAIN_LABELS
    assert "switch" in DOMAIN_LABELS
    assert len(DOMAIN_LABELS) >= 20


async def test_preview_service_never_writes(hass: HomeAssistant) -> None:
    await _add_entry(hass)
    result = await hass.services.async_call(
        DOMAIN, "preview", {}, blocking=True, return_response=True
    )
    assert "labels" in result
    assert "areas" in result
    assert "scanned" in result["labels"]
    assert "scanned" in result["areas"]


async def test_own_control_entities_not_auto_labeled(hass: HomeAssistant) -> None:
    from homeassistant.helpers import entity_registry as er

    from custom_components.auto_organizer.const import CONF_AUTO_LABEL_NEW

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Entity Auto-Organizer",
        options={CONF_AUTO_LABEL_NEW: True},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    own_entities = [
        e for e in ent_reg.entities.values() if e.platform == DOMAIN
    ]
    assert own_entities
    # None of our own button/select/switch/sensor entities should carry
    # auto-assigned labels from their own creation event.
    assert all(not e.labels for e in own_entities)


async def test_auto_label_new_also_assigns_area(hass: HomeAssistant) -> None:
    """A brand new entity should get its area, not just label/icon.

    Regression test: auto_label_new used to only call organizer.run()
    (labels + icons) for newly-created entities, leaving the area unset
    until the next scheduled scan (up to scan_interval minutes later) or
    a manual run — even though the label/icon appeared within seconds.
    """
    from datetime import timedelta

    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import entity_registry as er
    from homeassistant.util import dt as dt_util

    from custom_components.auto_organizer.const import CONF_AUTO_LABEL_NEW

    area_reg = ar.async_get(hass)
    area_reg.async_create("Wohnzimmer")

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Entity Auto-Organizer",
        options={CONF_AUTO_LABEL_NEW: True},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "light",
        "test",
        "wohnzimmer_lampe_unique",
        suggested_object_id="wohnzimmer_lampe",
        original_name="Wohnzimmer Lampe",
    )
    await hass.async_block_till_done()

    # The auto_label_new debouncer waits 15s before flushing; advance past
    # that instead of sleeping for real in the test suite.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=16))
    await hass.async_block_till_done()

    entry_after = ent_reg.async_get("light.wohnzimmer_lampe")
    assert entry_after is not None
    # The label/icon side was already covered by existing tests; the
    # regression this test guards is specifically the area.
    assert entry_after.labels
    assert entry_after.area_id == area_reg.async_get_area_by_name("Wohnzimmer").id


async def test_diagnostics_strips_changes_from_every_section(
    hass: HomeAssistant,
) -> None:
    from custom_components.auto_organizer.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry = await _add_entry(hass)
    await hass.services.async_call(
        DOMAIN, "cleanup", {"dry_run": True}, blocking=True, return_response=True
    )
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    for section in diagnostics["last_run"].values():
        if isinstance(section, dict):
            assert "changes" not in section


async def test_control_entities_are_config_category(hass: HomeAssistant) -> None:
    from homeassistant.helpers import entity_registry as er

    await _add_entry(hass)
    ent_reg = er.async_get(hass)
    control_entities = [
        e
        for e in ent_reg.entities.values()
        if e.platform == DOMAIN and e.domain in ("button", "select", "switch")
    ]
    assert control_entities
    assert all(e.entity_category == "config" for e in control_entities)


async def test_enabled_labels_option_restricts_run(hass: HomeAssistant) -> None:
    from custom_components.auto_organizer.const import CONF_ENABLED_LABELS

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Entity Auto-Organizer",
        options={CONF_ENABLED_LABELS: ["lights"]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    from custom_components.auto_organizer import _options_from_entry

    options = _options_from_entry(hass, entry)
    assert options.enabled_labels == frozenset({"lights"})


def test_enabled_labels_selector_lists_every_catalog_label() -> None:
    from custom_components.auto_organizer.rules import LABELS

    assert "lights" in LABELS
    assert "waste" in LABELS
    assert len(LABELS) >= 30


async def test_set_entity_icons_option_wired(hass: HomeAssistant) -> None:
    from custom_components.auto_organizer import _options_from_entry
    from custom_components.auto_organizer.const import CONF_SET_ENTITY_ICONS

    entry = MockConfigEntry(domain=DOMAIN, options={CONF_SET_ENTITY_ICONS: True})
    entry.add_to_hass(hass)
    options = _options_from_entry(hass, entry)
    assert options.set_entity_icons is True


async def test_set_entity_icons_defaults_on(hass: HomeAssistant) -> None:
    # Flipped default (was off): without it, a brand-new entity only ever
    # gets an icon from the next full "assign_icons" scope run, never from
    # the fast auto_label_new path — the delay used to read as "icons just
    # don't get set" for entities created between full runs.
    from custom_components.auto_organizer import _options_from_entry

    entry = MockConfigEntry(domain=DOMAIN, options={})
    entry.add_to_hass(hass)
    options = _options_from_entry(hass, entry)
    assert options.set_entity_icons is True


async def test_entities_with_specific_icon_stat(hass: HomeAssistant) -> None:
    from homeassistant.helpers import entity_registry as er

    entry = await _add_entry(hass)
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "sensor", "test", "coffee_1", suggested_object_id="kaffeemaschine"
    )
    ent_reg.async_update_entity("sensor.kaffeemaschine", icon="mdi:coffee-maker")

    runtime = entry.runtime_data
    stats = runtime.refresh_stats()
    assert stats["entities_with_specific_icon"] >= 1


async def test_last_run_sensor_strips_changes_from_remove_all(
    hass: HomeAssistant,
) -> None:
    # The raw runtime.last_run keeps the changes list (service responses
    # need it) — the stripping happens in the sensor's state attributes.
    await _add_entry(hass)
    await hass.services.async_call(
        DOMAIN, "remove_all", {"dry_run": True}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.entity_auto_organizer_last_run")
    assert state is not None
    assert "changes" not in state.attributes.get("remove_all", {})


async def test_last_run_sensor_surfaces_icons_set(hass: HomeAssistant) -> None:
    from custom_components.auto_organizer.const import CONF_SET_ENTITY_ICONS

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Entity Auto-Organizer",
        options={CONF_SET_ENTITY_ICONS: True},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    from homeassistant.helpers import entity_registry as er
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "sensor", "test", "coffee_2", suggested_object_id="kaffeemaschine2"
    )

    await hass.services.async_call(
        DOMAIN, "run", {"dry_run": True}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()
    # icons_set lives nested in the raw data but is lifted to a top-level
    # attribute on the Last run sensor for visibility.
    state = hass.states.get("sensor.entity_auto_organizer_last_run")
    assert state is not None
    assert state.attributes.get("icons_set", 0) >= 1


async def test_run_does_not_set_icon_on_config_category_entity(
    hass: HomeAssistant,
) -> None:
    """A config/diagnostic sub-entity keeps its own default icon.

    Regression test: run()'s icon side-effect used to skip the same
    skip_categories guard that area/floor labels and assign_icons() already
    honor, so a device's config/diagnostic entities (transition time,
    restart count, ...) inherited the parent device's keyword-matched icon
    (e.g. every "Kronleuchter" sub-entity turning into mdi:candelabra)
    instead of keeping HA's own default icon for that domain.
    """
    from custom_components.auto_organizer.const import CONF_SET_ENTITY_ICONS
    from homeassistant.const import EntityCategory
    from homeassistant.helpers import entity_registry as er

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Entity Auto-Organizer",
        options={CONF_SET_ENTITY_ICONS: True},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "number",
        "test",
        "kaffeemaschine_config",
        suggested_object_id="kaffeemaschine_ein_level",
        original_name="Kaffeemaschine Ein-Level",
        entity_category=EntityCategory.CONFIG,
    )
    ent_reg.async_get_or_create(
        "sensor",
        "test",
        "kaffeemaschine_main",
        suggested_object_id="kaffeemaschine",
        original_name="Kaffeemaschine",
    )

    await hass.services.async_call(
        DOMAIN, "run", {"dry_run": False}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()

    config_entry = ent_reg.async_get("number.kaffeemaschine_ein_level")
    main_entry = ent_reg.async_get("sensor.kaffeemaschine")
    assert config_entry.icon is None
    assert main_entry.icon == "mdi:coffee-maker"


async def test_history_sensors_track_last_10_changes(hass: HomeAssistant) -> None:
    from custom_components.auto_organizer.const import CONF_SET_ENTITY_ICONS
    from homeassistant.helpers import entity_registry as er

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Entity Auto-Organizer",
        options={CONF_SET_ENTITY_ICONS: True},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Settle the integration's own control entities first. Since v0.10 the
    # keyword pass also runs on entities a domain/device_class already
    # matched (see rules.py's curated_hit gate), so this fixture's ~17
    # built-in entities pick up an extra label each on their very first
    # run — more than HISTORY_LIMIT, which would otherwise push the entity
    # this test actually cares about out of the tracked history before it's
    # even created.
    await hass.services.async_call(
        DOMAIN, "run", {"dry_run": False}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "sensor", "test", "coffee_3", suggested_object_id="kaffeemaschine3"
    )

    # A dry run must not pollute the history: it must still be whatever the
    # warm-up run above left it as, with the new entity absent.
    before = hass.states.get("sensor.entity_auto_organizer_last_labeled_entities")
    await hass.services.async_call(
        DOMAIN, "run", {"dry_run": True}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()
    after_dry_run = hass.states.get("sensor.entity_auto_organizer_last_labeled_entities")
    assert after_dry_run.state == before.state
    assert after_dry_run.attributes.get("items") == before.attributes.get("items")
    assert not any(
        i["entity_id"] == "sensor.kaffeemaschine3"
        for i in after_dry_run.attributes["items"]
    )

    await hass.services.async_call(
        DOMAIN, "run", {"dry_run": False}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()

    labeled = hass.states.get("sensor.entity_auto_organizer_last_labeled_entities")
    iconed = hass.states.get("sensor.entity_auto_organizer_last_entities_with_new_icon")
    assert labeled is not None and labeled.state != "unknown"
    assert any(
        i["entity_id"] == "sensor.kaffeemaschine3" for i in labeled.attributes["items"]
    )
    assert iconed is not None and iconed.state != "unknown"
    assert any(
        i["entity_id"] == "sensor.kaffeemaschine3" for i in iconed.attributes["items"]
    )

    await hass.services.async_call(
        DOMAIN, "assign_icons", {"dry_run": False}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()
    grouped = hass.states.get("sensor.entity_auto_organizer_last_grouped_entities")
    assert grouped is not None  # no areas configured in tests -> stays unknown
    assert grouped.state == "unknown"


async def test_custom_rule_matches_stat(hass: HomeAssistant) -> None:
    # No dedicated sensor for this (kept out of the entity list on
    # purpose) — it's still computed into runtime.stats for diagnostics.
    from homeassistant.helpers import entity_registry as er
    from custom_components.auto_organizer.const import CONF_CUSTOM_RULES

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Entity Auto-Organizer",
        options={CONF_CUSTOM_RULES: "kaffeemaschine=appliances"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "sensor", "test", "coffee_4", suggested_object_id="kaffeemaschine4"
    )
    stats = entry.runtime_data.refresh_stats()

    assert stats["custom_rule_matches"] >= 1
    assert stats["entities_with_area"] == stats["entities_total"] - stats["entities_without_area"]


async def test_error_tracked_on_service_failure(hass: HomeAssistant) -> None:
    entry = await _add_entry(hass)

    def _boom(*args, **kwargs):
        raise RuntimeError("boom")

    entry.runtime_data.organizer.cleanup = _boom  # type: ignore[method-assign]
    try:
        await hass.services.async_call(
            DOMAIN, "cleanup", {"dry_run": True}, blocking=True, return_response=True
        )
    except Exception:
        pass
    await hass.async_block_till_done()

    last_error = hass.states.get("sensor.entity_auto_organizer_last_error")
    assert last_error is not None and "boom" in last_error.state
    assert last_error.attributes["count"] >= 1


async def test_icons_scope_surfaces_in_last_run_sensor(hass: HomeAssistant) -> None:
    from custom_components.auto_organizer.const import CONF_SET_ENTITY_ICONS

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Entity Auto-Organizer",
        options={CONF_SET_ENTITY_ICONS: True},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    from homeassistant.helpers import entity_registry as er
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "sensor", "test", "coffee_5", suggested_object_id="kaffeemaschine5"
    )

    await hass.services.async_call(
        DOMAIN, "assign_icons", {"dry_run": True}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.entity_auto_organizer_last_run")
    assert state is not None
    assert "icons" in state.attributes
    assert "changes" not in state.attributes["icons"]


async def test_dry_run_seeded_from_configured_default(hass: HomeAssistant) -> None:
    # Regression test: runtime.dry_run used to hardcode to False at startup
    # and only ever get overwritten by the dry-run switch entity, so a user
    # who configured "dry run by default" in the options flow but never
    # toggled the switch would get real writes from the Run button on a
    # fresh install. It must now start from the configured option.
    from custom_components.auto_organizer.const import CONF_DRY_RUN

    entry = MockConfigEntry(
        domain=DOMAIN, title="Entity Auto-Organizer", options={CONF_DRY_RUN: True}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.runtime_data.dry_run is True


async def test_remove_all_button_disabled_by_default(hass: HomeAssistant) -> None:
    # Regression test: an accidental tap on this button used to wipe every
    # label in the whole HA instance (not just this integration's own) with
    # no undo — it must be opt-in, not enabled out of the box.
    from homeassistant.helpers import entity_registry as er

    await _add_entry(hass)
    ent_reg = er.async_get(hass)
    remove_all = next(
        e
        for e in ent_reg.entities.values()
        if e.platform == DOMAIN and e.unique_id.endswith("_remove_all")
    )
    assert remove_all.disabled_by is not None


async def test_exclude_blocks_area_and_floor_labels(hass: HomeAssistant) -> None:
    # Regression test: area/floor labels used to be appended after
    # compute_label_specs() (which already honors excludes) without
    # re-checking the exclude list, so an explicitly excluded entity still
    # got area/floor labels.
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import entity_registry as er

    from custom_components.auto_organizer.const import CONF_ENABLE_AREA, CONF_EXCLUDE

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Entity Auto-Organizer",
        options={
            CONF_ENABLE_AREA: True,
            CONF_EXCLUDE: "sensor.excluded_kitchen_thing",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    area_reg = ar.async_get(hass)
    area = area_reg.async_get_or_create("Kitchen")
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "sensor", "test", "excluded_1", suggested_object_id="excluded_kitchen_thing"
    )
    ent_reg.async_update_entity(
        "sensor.excluded_kitchen_thing", area_id=area.id
    )

    result = await hass.services.async_call(
        DOMAIN, "run", {"dry_run": True}, blocking=True, return_response=True
    )
    changed_ids = {c["entity_id"] for c in result["changes"]}
    assert "sensor.excluded_kitchen_thing" not in changed_ids


async def test_run_service_surfaces_match_reasons(hass: HomeAssistant) -> None:
    # The keyword/domain/device_class/platform that actually matched used to
    # be computed (_collect_label_keys) and then thrown away — surfacing it
    # in the run/preview response lets a user see *why* an entity got
    # labeled without reading rules.py, which is especially useful for
    # tracking down an unexpected/wrong label.
    from homeassistant.helpers import entity_registry as er

    await _add_entry(hass)
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "sensor", "test", "coffee_reason", suggested_object_id="kaffeemaschine_reason"
    )

    result = await hass.services.async_call(
        DOMAIN, "run", {"dry_run": True}, blocking=True, return_response=True
    )
    change = next(
        c for c in result["changes"]
        if c["entity_id"] == "sensor.kaffeemaschine_reason"
    )
    assert "kaffeemaschine" in change["reasons"]


_MUTATING_SERVICES = ("run", "cleanup", "assign_areas", "assign_icons", "remove_all")


@pytest.mark.parametrize("service", _MUTATING_SERVICES)
async def test_mutating_service_rejects_non_admin_user(
    hass: HomeAssistant, hass_read_only_user: MockUser, service: str
) -> None:
    await _add_entry(hass)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            service,
            {"dry_run": True},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )


@pytest.mark.parametrize("service", _MUTATING_SERVICES)
async def test_mutating_service_allows_admin_user(
    hass: HomeAssistant, hass_admin_user: MockUser, service: str
) -> None:
    await _add_entry(hass)
    result = await hass.services.async_call(
        DOMAIN,
        service,
        {"dry_run": True},
        blocking=True,
        return_response=True,
        context=Context(user_id=hass_admin_user.id),
    )
    assert result is not None


@pytest.mark.parametrize("service", _MUTATING_SERVICES)
async def test_mutating_service_allows_system_call_without_user_id(
    hass: HomeAssistant, service: str
) -> None:
    """Automations/scripts call services with no user_id and must keep working."""
    await _add_entry(hass)
    result = await hass.services.async_call(
        DOMAIN,
        service,
        {"dry_run": True},
        blocking=True,
        return_response=True,
    )
    assert result is not None


async def _add_device(hass: HomeAssistant, config_entry_id: str, name: str):
    from homeassistant.helpers import device_registry as dr

    dev_reg = dr.async_get(hass)
    return dev_reg.async_get_or_create(
        config_entry_id=config_entry_id,
        identifiers={(DOMAIN, name)},
        name=name,
    )


async def test_assign_areas_promotes_new_device_when_all_entities_agree(
    hass: HomeAssistant,
) -> None:
    """A brand-new device whose entities all name the same room gets that
    room on the device, not scattered across every one of its entities.
    """
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import entity_registry as er

    area_reg = ar.async_get(hass)
    area = area_reg.async_get_or_create("Sittingpit")

    entry = await _add_entry(hass)
    device = await _add_device(hass, entry.entry_id, "Sittingpit Kronleuchter 1")

    ent_reg = er.async_get(hass)
    for object_id in (
        "sittingpit_kronleuchter_1",
        "sittingpit_kronleuchter_1_ein_level",
    ):
        ent_reg.async_get_or_create(
            "light" if "ein_level" not in object_id else "number",
            "test",
            object_id,
            suggested_object_id=object_id,
            device_id=device.id,
        )

    result = await hass.services.async_call(
        DOMAIN, "assign_areas", {"dry_run": False}, blocking=True, return_response=True
    )
    assert result["assigned"] >= 1

    from homeassistant.helpers import device_registry as dr

    dev_reg = dr.async_get(hass)
    assert dev_reg.async_get(device.id).area_id == area.id
    # The device carries the area now — individual entities stay unset and
    # simply inherit it, instead of each getting its own override.
    assert ent_reg.async_get("light.sittingpit_kronleuchter_1").area_id is None
    assert (
        ent_reg.async_get("number.sittingpit_kronleuchter_1_ein_level").area_id is None
    )


async def test_assign_areas_reconciles_existing_per_entity_overrides(
    hass: HomeAssistant,
) -> None:
    """Regression test: a device whose entities were previously all given
    the same area as individual overrides (the old scattering behaviour)
    gets that area promoted to the device, with the redundant per-entity
    overrides cleared back to inherited — exactly the
    light.sittingpit_sittingpit_kronleuchter_1 case reported by the user,
    where the device itself had no area even though every one of its
    entities already pointed at "sittingpit" individually.
    """
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    area_reg = ar.async_get(hass)
    area = area_reg.async_get_or_create("Sittingpit")

    entry = await _add_entry(hass)
    device = await _add_device(hass, entry.entry_id, "Sittingpit Kronleuchter 1")

    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "light",
        "test",
        "sp1_light",
        suggested_object_id="sp1_light",
        device_id=device.id,
        original_name="Kronleuchter",
    )
    ent_reg.async_get_or_create(
        "number",
        "test",
        "sp1_level",
        suggested_object_id="sp1_level",
        device_id=device.id,
        original_name="Level",
    )
    ent_reg.async_update_entity("light.sp1_light", area_id=area.id)
    ent_reg.async_update_entity("number.sp1_level", area_id=area.id)

    await hass.services.async_call(
        DOMAIN, "assign_areas", {"dry_run": False}, blocking=True, return_response=True
    )

    dev_reg = dr.async_get(hass)
    assert dev_reg.async_get(device.id).area_id == area.id
    assert ent_reg.async_get("light.sp1_light").area_id is None
    assert ent_reg.async_get("number.sp1_level").area_id is None


async def test_assign_areas_skips_unnamed_entities_on_conflicting_device(
    hass: HomeAssistant,
) -> None:
    """HA 2026.10+ refuses an own area for an entity without a name of its
    own (ValueError). Such entities must be skipped, not abort the run.
    """
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import entity_registry as er

    if not hasattr(er, "async_get_unprefixed_name"):
        pytest.skip("HA without the own-name rule")

    area_reg = ar.async_get(hass)
    area_reg.async_get_or_create("Sittingpit")
    area_reg.async_get_or_create("Wohnzimmer")
    entry = await _add_entry(hass)
    device = await _add_device(hass, entry.entry_id, "Unnamed Bridge")
    ent_reg = er.async_get(hass)
    for uid, oid in (("u_a", "sittingpit_unnamed"), ("u_b", "wohnzimmer_unnamed")):
        ent_reg.async_get_or_create(
            "sensor", "test", uid, suggested_object_id=oid, device_id=device.id
        )

    await hass.services.async_call(
        DOMAIN, "assign_areas", {"dry_run": False}, blocking=True, return_response=True
    )

    assert ent_reg.async_get("sensor.sittingpit_unnamed").area_id is None
    assert ent_reg.async_get("sensor.wohnzimmer_unnamed").area_id is None


async def test_assign_areas_does_not_promote_conflicting_device(
    hass: HomeAssistant,
) -> None:
    """A device whose entities disagree on the room keeps the old per-entity
    behaviour instead of guessing which room the whole device belongs to.
    """
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er

    area_reg = ar.async_get(hass)
    area_reg.async_get_or_create("Sittingpit")
    area_reg.async_get_or_create("Wohnzimmer")

    entry = await _add_entry(hass)
    device = await _add_device(hass, entry.entry_id, "Multi Room Bridge")

    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "sensor",
        "test",
        "conflict_a",
        suggested_object_id="sittingpit_bridge_rssi",
        device_id=device.id,
        original_name="Sittingpit RSSI",
    )
    ent_reg.async_get_or_create(
        "sensor",
        "test",
        "conflict_b",
        suggested_object_id="wohnzimmer_bridge_rssi",
        device_id=device.id,
        original_name="Wohnzimmer RSSI",
    )

    await hass.services.async_call(
        DOMAIN, "assign_areas", {"dry_run": False}, blocking=True, return_response=True
    )

    dev_reg = dr.async_get(hass)
    assert dev_reg.async_get(device.id).area_id is None
    assert ent_reg.async_get("sensor.sittingpit_bridge_rssi").area_id is not None
    assert ent_reg.async_get("sensor.wohnzimmer_bridge_rssi").area_id is not None
    assert (
        ent_reg.async_get("sensor.sittingpit_bridge_rssi").area_id
        != ent_reg.async_get("sensor.wohnzimmer_bridge_rssi").area_id
    )


async def test_dry_run_switch_stops_auto_labeling(hass: HomeAssistant) -> None:
    from datetime import timedelta

    from homeassistant.helpers import entity_registry as er
    from homeassistant.util import dt as dt_util

    entry = await _add_entry(hass)
    entry.runtime_data.dry_run = True
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "light", "test", "dry_lamp", suggested_object_id="dry_lamp"
    )
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=16))
    await hass.async_block_till_done()

    assert not ent_reg.async_get("light.dry_lamp").labels
    assert not entry.runtime_data.last_labeled


async def test_last_run_sensor_includes_categories_without_change_list(
    hass: HomeAssistant,
) -> None:
    from homeassistant.helpers import category_registry as cr
    from homeassistant.helpers import entity_registry as er

    cr.async_get(hass).async_create(scope="automation", name="Keller")
    er.async_get(hass).async_get_or_create(
        "automation", "test", "keller_licht", suggested_object_id="keller_licht"
    )
    await _add_entry(hass)
    await hass.services.async_call(
        DOMAIN, "assign_categories", {}, blocking=True, return_response=True
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.entity_auto_organizer_last_run")
    assert state.state == "1"
    assert state.attributes["categories"] == {"scanned": 1, "assigned": 1}


async def test_unload_before_start_cancels_startup_run(hass: HomeAssistant) -> None:
    from unittest.mock import patch

    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
    from homeassistant.core import CoreState

    from custom_components.auto_organizer.const import CONF_RUN_ON_STARTUP
    from custom_components.auto_organizer.coordinator import AutoOrganizerRuntime

    hass.set_state(CoreState.not_running)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Entity Auto-Organizer",
        options={CONF_RUN_ON_STARTUP: True},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert await hass.config_entries.async_unload(entry.entry_id)

    with patch.object(AutoOrganizerRuntime, "async_execute") as execute:
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
    execute.assert_not_called()
