"""Select platform — enum properties, Preset, Quick response, Toss distance."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, ClassVar

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.restore_state import RestoreEntity

from . import presets, quick_responses
from .const import (
    ATTR_RESPONSES,
    ATTR_SLOTS,
    EVENT_TYPE,
    SLOT_REREAD_SECS,
    TOSS_DISTANCE_DEFAULT,
    TOSS_DISTANCES,
)
from .entity import (
    EufySdkDeviceEntity,
    EufySdkPropertyEntity,
    EufySolixEntity,
    can_toss,
    classify,
    has_action,
    has_capability,
    remove_stale_solix_entities,
    solix_devices_with,
)
from .snapshot_policy import (
    SNAPSHOT_POLICY_DEFAULT,
    SNAPSHOT_POLICY_OPTIONS,
    SNAPSHOT_POLICY_SCREEN,
    normalize_snapshot_policy,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .coordinator import EufySdkDataUpdateCoordinator
    from .data import EufySdkConfigEntry


# Solarbank display screen-off timeout — set by an MQTT command (cmd 17, ff09 msgtype
# 0x68, tag a5=[01,index]), live-captured + write-verified on an AE103. The value is a
# 1-based index into the app dropdown. "Never" is a SEPARATE command (an HTTP
# low-brightness mode, not yet reversed), so it's omitted. It's not in telemetry/HTTP
# (get_device_attrs {}, no scene field, no ff09 tag), BUT an app change publishes that
# a5 command on the device /req topic, which the bridge co-subscribes to — so the SDK
# emits `displayTimeoutIndex` and this select reflects an app change.
# 1-based dropdown index → a5=[01,index] MQTT /req command (30s/5m live-captured as
# a5=01 03 / 01 05 — an MQTT write, not HTTP). "Never" = index 0 (from the app's picker
# option list). ONE ASYMMETRY: setting Never IN THE APP uses a separate non-a5 path we
# can't see, so an app→Never change won't reflect in HA (it stays on the last value);
# HA→Never and every timed change both ways do work.
DISPLAY_TIMEOUT_INDEX: dict[str, int] = {
    "10s": 1,
    "20s": 2,
    "30s": 3,
    "1m": 4,
    "5m": 5,
    "30m": 6,
    "Never": 0,
}
DISPLAY_TIMEOUT_LABEL: dict[int, str] = {v: k for k, v in DISPLAY_TIMEOUT_INDEX.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EufySdkConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create a select per writable enum property, plus Solix and preset selects."""
    coordinator = entry.runtime_data.coordinator
    entities: list[SelectEntity] = [
        EufySdkSelect(coordinator, sn, spec)
        for sn in coordinator.data
        for spec in entry.runtime_data.properties.get(sn, [])
        if classify(spec) == "select"
    ]
    # Anker Solix: Solarbank display screen-off timeout. (The minimum-SOC / discharge
    # cutoff is now the Discharge Limit slider on the number platform.)
    for sn, _ in solix_devices_with(coordinator, "battery"):
        entities.append(EufySolixScreenOffSelect(coordinator, sn))
        # Retire the old "Minimum Battery SOC" select (superseded by the Discharge
        # Limit slider) so it doesn't linger as an unavailable entity after upgrade.
        remove_stale_solix_entities(hass, "select", f"solix_{sn}_min_soc")
    entities.extend(
        EufySdkPresetSelect(coordinator, sn)
        for sn, dev in coordinator.data.items()
        if has_capability(dev, "ptz")
    )
    entities.extend(
        EufySdkQuickResponseSelect(coordinator, sn)
        for sn, dev in coordinator.data.items()
        if quick_responses.offered(dev)
    )
    entities.extend(
        EufySdkSnapshotPolicySelect(coordinator, sn)
        for sn, dev in coordinator.data.items()
        if dev.get("stream")
    )
    # The toss distance goes with the Toss treat button, on the same can_toss gate.
    entities.extend(
        EufySdkTossDistanceSelect(coordinator, sn)
        for sn, dev in coordinator.data.items()
        if can_toss(dev)
    )
    async_add_entities(entities)

    # A zoom select for each camera whose `ptz` lists `zoom`, including one that only
    # starts listing it later (a camera that was in its split view at startup).
    zoomable: set[str] = set()

    @callback
    def _add_zoom() -> None:
        new = [
            sn
            for sn, dev in (coordinator.data or {}).items()
            if sn not in zoomable and has_action(dev, "ptz", "zoom")
        ]
        if not new:
            return
        zoomable.update(new)
        async_add_entities(EufySdkZoomSelect(coordinator, sn) for sn in new)

    _add_zoom()
    entry.async_on_unload(coordinator.async_add_listener(_add_zoom))


class EufySdkSelect(EufySdkPropertyEntity, SelectEntity, RestoreEntity):
    """
    A writable enum property as a select — options are the enum labels.

    A write-only setting (the device never reports it, e.g. a recording quality kept
    off the params) shows the option Home Assistant last chose, flagged as assumed and
    kept across restarts.
    """

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: EufySdkDataUpdateCoordinator,
        sn: str,
        spec: dict[str, Any],
    ) -> None:
        """Build the raw<->label maps from the spec's enumValues."""
        super().__init__(coordinator, sn, spec)
        # enumValues is {raw: label}; JSON object keys arrive as strings.
        self._label_by_raw = {str(k): str(v) for k, v in spec["enumValues"].items()}
        self._raw_by_label = {v: k for k, v in self._label_by_raw.items()}
        self._attr_options = list(self._label_by_raw.values())
        if self.write_only:
            self._attr_assumed_state = True

    async def async_added_to_hass(self) -> None:
        """Restore a write-only setting's last chosen option: nothing reads it back."""
        await super().async_added_to_hass()
        if not self.write_only or self._assumed_value is not None:
            return
        last = await self.async_get_last_state()
        raw = self._raw_by_label.get(last.state) if last is not None else None
        if raw is not None:
            self._assumed_value = int(raw) if raw.lstrip("-").isdigit() else raw

    @property
    def current_option(self) -> str | None:
        """The label for the property's current raw value."""
        v = self.prop_value
        return None if v is None else self._label_by_raw.get(str(v))

    async def async_select_option(self, option: str) -> None:
        """Write the raw value behind the chosen label."""
        raw = self._raw_by_label.get(option)
        if raw is None:
            return
        # Send an int when the raw code is numeric, else the raw string.
        value: int | str = int(raw) if raw.lstrip("-").isdigit() else raw
        await self.write(value)


class EufySdkSnapshotPolicySelect(EufySdkDeviceEntity, SelectEntity, RestoreEntity):
    """Choose this camera's local snapshot acquisition policy."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:camera-retake"
    _attr_options: ClassVar[list[str]] = list(SNAPSHOT_POLICY_OPTIONS)
    _attr_translation_key = "snapshot_policy"

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Bind a local policy to one camera's stable device identity."""
        super().__init__(coordinator, sn)
        self._attr_unique_id = f"{sn}_snapshot_policy"
        self._attr_current_option = SNAPSHOT_POLICY_DEFAULT
        # An older bridge answers mode=screen with 400, so it is not offered there.
        if not coordinator.data[sn].get("lastScreen"):
            self._attr_options = [
                option
                for option in SNAPSHOT_POLICY_OPTIONS
                if option != SNAPSHOT_POLICY_SCREEN
            ]

    async def async_added_to_hass(self) -> None:
        """Restore the local choice without querying or writing the camera."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        restored = normalize_snapshot_policy(last.state if last else None)
        self._attr_current_option = (
            restored if restored in self.options else SNAPSHOT_POLICY_DEFAULT
        )
        self._publish()

    async def async_select_option(self, option: str) -> None:
        """Store the local choice and never send it through the device API."""
        self._attr_current_option = normalize_snapshot_policy(option)
        self._publish()
        self.async_write_ha_state()

    def _publish(self) -> None:
        """Make the local choice available to this entry's camera entities."""
        self.coordinator.config_entry.runtime_data.snapshot_policy[self._sn] = (
            self._attr_current_option
        )


class EufySdkTossDistanceSelect(EufySdkDeviceEntity, SelectEntity, RestoreEntity):
    """
    How far this dog camera's toss button throws.

    The distance is an argument of each toss, as in the eufy app: the camera stores no
    distance setting, so the choice is local and restored across restarts. Choosing
    one sends nothing to the camera and never tosses a treat.
    """

    _attr_icon = "mdi:arrow-expand-horizontal"
    _attr_options: ClassVar[list[str]] = list(TOSS_DISTANCES)
    _attr_translation_key = "toss_distance"

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Bind a local distance choice to one dog camera."""
        super().__init__(coordinator, sn)
        self._attr_unique_id = f"{sn}_toss_distance"
        self._attr_current_option = TOSS_DISTANCE_DEFAULT

    async def async_added_to_hass(self) -> None:
        """Restore the last choice without querying or writing the camera."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in TOSS_DISTANCES:
            self._attr_current_option = last.state
        self._publish()

    async def async_select_option(self, option: str) -> None:
        """Store the choice for the next toss; nothing is sent to the camera."""
        if option not in TOSS_DISTANCES:
            msg = f"unknown toss distance: {option}"
            raise HomeAssistantError(msg)
        self._attr_current_option = option
        self._publish()
        self.async_write_ha_state()

    def _publish(self) -> None:
        """Share the distance with the button platform through the runtime data."""
        runtime = self.coordinator.config_entry.runtime_data
        runtime.toss_distance[self._sn] = self._attr_current_option


class EufySolixScreenOffSelect(EufySolixEntity, SelectEntity):
    """
    A Solarbank's display screen-off timeout (10s/20s/30s/1m/5m/30m/Never).

    Solix is a separate account/backend, so this is a standalone entity. The timeout is
    set by an MQTT `…/req` command carrying a 1-based dropdown index (Never = 0) — not
    an HTTP write (live-captured: 30s=a5:03, 5m=a5:05). It isn't in any HTTP read or
    passive telemetry frame, but an app change publishes that command on the `/req`
    topic, which the bridge co-subscribes to — the SDK surfaces it as
    `displayTimeoutIndex`, so this select reflects an app change live (snapshot +
    `solixReading` events). A value we set is shown optimistically.

    Two honest limitations (no code can fix without more reversing): (1) there is NO
    readable seed for the current value, so on restart it is unknown until the next
    change rather than showing a possibly-stale guess. (2) Setting "Never" IN THE APP
    uses a separate non-a5 path we can't see, so an app→Never change won't reflect here
    (it holds the last value); HA→Never (the a5=0 write) and every timed change both
    ways do work.
    """

    _attr_name = "Display Timeout"
    _attr_icon = "mdi:monitor-off"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False
    _attr_options: ClassVar[list[str]] = list(DISPLAY_TIMEOUT_INDEX)

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Bind to a Solix Solarbank; seed the current index from telemetry."""
        super().__init__(coordinator, sn, "screen_off_time")
        self._current = self._label_from(self.solix_record.get("values") or {})

    @staticmethod
    def _label_from(values: dict[str, Any]) -> str | None:
        """Map a `displayTimeoutIndex` to its dropdown label, if present and known."""
        idx = values.get("displayTimeoutIndex")
        return None if idx is None else DISPLAY_TIMEOUT_LABEL.get(int(idx))

    @property
    def current_option(self) -> str | None:
        """The selected timeout (from the app's command or the last value we set)."""
        return self._current

    def _solix_update(self, values: dict[str, Any], *, snapshot: bool) -> bool:  # noqa: ARG002 - same rule for both sources
        """Adopt a known timeout label; an unknown index keeps the last one."""
        label = self._label_from(values)
        if label is None or label == self._current:
            return False
        self._current = label
        return True

    async def async_select_option(self, option: str) -> None:
        """Send the chosen timeout as its 1-based index via the bridge MQTT command."""
        index = DISPLAY_TIMEOUT_INDEX.get(option)
        if index is None:
            msg = f"unknown display timeout: {option}"
            raise HomeAssistantError(msg)
        await self.client.set_solix_display_timeout(self._sn, index)
        self._current = option
        self.async_write_ha_state()


class EufySdkPresetSelect(EufySdkDeviceEntity, SelectEntity, RestoreEntity):
    """
    Which stored preset slot this camera's go-to / save buttons act on.

    Which slot is chosen is not a device reading: nothing on the wire reports where
    a camera is parked or which preset it last used, so the CHOICE is local and gets
    restored across restarts. The slots themselves are the camera's, though, and are
    read from it — the count and the numbering differ by model, and only the camera
    knows which ones hold a position.
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:map-marker-multiple"
    _attr_translation_key = "preset"

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Start from the fallback slots; the real ones arrive on the first read."""
        super().__init__(coordinator, sn)
        self._attr_unique_id = f"{sn}_preset_slot"
        # Monotonic time of the last slot read; None until the first one.
        self._last_read: float | None = None
        self._apply(presets.slots_for(coordinator.config_entry, sn))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Carry the slots in the state, so the next start can restore them."""
        return {ATTR_SLOTS: presets.as_dicts(self._slots)}

    async def async_added_to_hass(self) -> None:
        """Restore last run's slots and choice, then ask the camera for the truth."""
        await super().async_added_to_hass()
        entry = self.coordinator.config_entry
        last = await self.async_get_last_state()
        if last is not None:
            # Last run's slots beat the fallback numbering: they came from this very
            # camera, so a restart with the camera asleep still offers the real ones.
            if restored := presets.from_dicts(last.attributes.get(ATTR_SLOTS)):
                presets.remember(entry, self._sn, restored)
                self._apply(restored)
            # The stored state is a LABEL, and labels move — an empty slot is named
            # differently once saved. Match on the slot number inside it.
            self._select_slot(_slot_in(last.state))
        self._publish()
        # Best-effort: the camera may be asleep, and a battery camera must not be
        # woken just to refresh a list. Whatever we already have stands until then.
        # In the background: the P2P read can take up to 45 s on a sleeping camera,
        # and awaiting it here holds up the whole integration's setup.
        task = entry.async_create_background_task(
            self.hass, self._reread(), f"{self._sn} preset slots"
        )
        self.async_on_remove(task.cancel)

    @callback
    def _handle_coordinator_update(self) -> None:
        """Re-read the slots whenever the camera happens to be awake already."""
        # Presets can be created in the eufy app, and nothing tells us when. Rather
        # than poll — the read is P2P and would wake a battery camera — piggyback on
        # a camera that something else is already streaming, no more often than
        # SLOT_REREAD_SECS. A camera that never streams simply keeps its last list.
        if self.device.get("streaming") and self._read_is_due():
            self.coordinator.config_entry.async_create_background_task(
                self.hass, self._reread(), f"{self._sn} preset slots"
            )
        super()._handle_coordinator_update()

    def _read_is_due(self) -> bool:
        """Return whether enough time has passed to ask the camera again."""
        if self._last_read is None:
            return True
        return time.monotonic() - self._last_read >= SLOT_REREAD_SECS

    async def _reread(self) -> None:
        """Ask the camera for its slots, keeping the old ones if it cannot answer."""
        self._last_read = time.monotonic()
        entry = self.coordinator.config_entry
        self._apply(await presets.async_refresh_slots(entry, self._sn))
        self._publish()
        self.async_write_ha_state()

    async def async_select_option(self, option: str) -> None:
        """Point this camera's preset buttons at another slot."""
        self._attr_current_option = option
        self._publish()
        self.async_write_ha_state()

    def _apply(self, slots: list[presets.PresetSlot]) -> None:
        """Rebuild the options from the slots, keeping the chosen one if it survives."""
        self._slots = slots
        chosen = _slot_in(self._attr_current_option)
        self._attr_options = [s.label for s in slots]
        self._select_slot(chosen)

    def _select_slot(self, slot: int | None) -> None:
        """Select the option for a slot number, falling back to the first one."""
        match = next((s for s in self._slots if s.index == slot), None)
        self._attr_current_option = (
            match.label if match else (self._slots[0].label if self._slots else None)
        )

    def _publish(self) -> None:
        """Share the slot with the button platform through the entry's runtime data."""
        slot = _slot_in(self._attr_current_option)
        if slot is not None:
            self.coordinator.config_entry.runtime_data.selected_preset[self._sn] = slot


def _slot_in(label: str | None) -> int | None:
    """Read the slot number out of a label ('0 · HOME' -> 0)."""
    if not label:
        return None
    head = label.split(" ", 1)[0]
    return int(head) if head.isdigit() else None


class EufySdkQuickResponseSelect(EufySdkDeviceEntity, SelectEntity, RestoreEntity):
    """
    Which of the doorbell's quick responses its Play button plays.

    The options are the responses the doorbell lists (`quickResponses`), by name.
    The choice is local and restored across restarts, and so is the list, so a
    restart with the doorbell asleep still offers the responses it last listed.
    """

    _attr_icon = "mdi:message-reply-text"
    _attr_translation_key = "quick_response"

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Start with no options; they arrive with the first read or the restore."""
        super().__init__(coordinator, sn)
        self._attr_unique_id = f"{sn}_quick_response"
        # Monotonic time of the last read; None until the first one.
        self._last_read: float | None = None
        self._responses: list[quick_responses.QuickResponse] = []
        self._by_label: dict[str, int] = {}
        self._attr_options = []
        self._attr_current_option = None
        known = coordinator.config_entry.runtime_data.quick_responses.get(sn)
        if known:
            self._apply(known)

    @property
    def available(self) -> bool:
        """Offered once the doorbell's responses are known."""
        return super().available and bool(self._attr_options)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Carry the responses in the state, so the next start can restore them."""
        return {ATTR_RESPONSES: quick_responses.as_dicts(self._responses)}

    async def async_added_to_hass(self) -> None:
        """Restore last run's responses and choice; read the doorbell if none."""
        await super().async_added_to_hass()
        entry = self.coordinator.config_entry
        last = await self.async_get_last_state()
        chosen: int | None = None
        if last is not None:
            restored = quick_responses.from_dicts(last.attributes.get(ATTR_RESPONSES))
            if restored and not self._responses:
                entry.runtime_data.quick_responses[self._sn] = restored
                self._apply(restored)
            chosen = self._by_label.get(last.state)
        self._select_voice(chosen)
        self._publish()
        # A restored list stands until the doorbell is streaming anyway (below): the
        # read is P2P and would wake a battery doorbell on every restart. Without one,
        # read it now, in the background — a doorbell that does not answer would hold
        # up the whole integration's setup for the 45 s reply time-out.
        if not self._responses:
            task = entry.async_create_background_task(
                self.hass, self._reread(), f"{self._sn} quick responses"
            )
            self.async_on_remove(task.cancel)

    @callback
    def _handle_coordinator_update(self) -> None:
        """Re-read the responses whenever the doorbell is streaming already."""
        # Responses can be recorded in the eufy app, and nothing tells us when. Like
        # the preset slots, re-read while something else keeps the doorbell awake, no
        # more often than SLOT_REREAD_SECS.
        if self.device.get("streaming") and self._read_is_due():
            # Counted from now, so refreshes arriving before the read runs skip it.
            self._last_read = time.monotonic()
            self.coordinator.config_entry.async_create_background_task(
                self.hass, self._reread(), f"{self._sn} quick responses"
            )
        super()._handle_coordinator_update()

    def _read_is_due(self) -> bool:
        """Return whether enough time has passed to ask the doorbell again."""
        if self._last_read is None:
            return True
        return time.monotonic() - self._last_read >= SLOT_REREAD_SECS

    async def _reread(self) -> None:
        """Ask the doorbell for its responses; keep the old ones if it cannot answer."""
        self._last_read = time.monotonic()
        entry = self.coordinator.config_entry
        self._apply(await quick_responses.async_refresh(entry, self._sn))
        self._publish()
        self.async_write_ha_state()

    async def async_select_option(self, option: str) -> None:
        """Point the Play button at another response."""
        if option not in self._by_label:
            msg = f"unknown quick response: {option}"
            raise HomeAssistantError(msg)
        self._attr_current_option = option
        self._publish()
        self.async_write_ha_state()

    def _apply(self, responses: list[quick_responses.QuickResponse]) -> None:
        """Rebuild the options, keeping the chosen response if it is still listed."""
        chosen = self._by_label.get(self._attr_current_option or "")
        self._responses = responses
        self._by_label = quick_responses.labels(responses)
        self._attr_options = list(self._by_label)
        self._select_voice(chosen)

    def _select_voice(self, voice_id: int | None) -> None:
        """Select the option for a voice id, falling back to the first one."""
        label = next((k for k, v in self._by_label.items() if v == voice_id), None)
        self._attr_current_option = label or next(iter(self._by_label), None)

    def _publish(self) -> None:
        """Share the chosen voice id with the Play button through the runtime data."""
        selected = self.coordinator.config_entry.runtime_data.selected_quick_response
        voice_id = self._by_label.get(self._attr_current_option or "")
        if voice_id is None:
            selected.pop(self._sn, None)
        else:
            selected[self._sn] = voice_id


ZOOM_LEVELS: dict[str, int] = {"1x": 1, "2x": 2, "3x": 3}


class EufySdkZoomSelect(EufySdkDeviceEntity, SelectEntity):
    """
    A pan/tilt camera's digital zoom, 1x (the wide view) to 3x.

    Usable while the bridge lists `zoom` among the camera's `ptz` actions: a camera
    with a single and a split view offers it in single view only, as the app does.
    The level shown is the one the camera last reported (`ptzNotify` of kind `zoom`).
    """

    _attr_icon = "mdi:magnify-plus-outline"
    _attr_translation_key = "zoom"
    _attr_options: ClassVar[list[str]] = list(ZOOM_LEVELS)

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Bind to a camera whose ptz actions include zoom."""
        super().__init__(coordinator, sn)
        self._attr_unique_id = f"{sn}_zoom"
        self._attr_current_option = None

    @property
    def available(self) -> bool:
        """Offered while the camera lists zoom (not in its split view)."""
        return super().available and has_action(self.device, "ptz", "zoom")

    async def async_added_to_hass(self) -> None:
        """Follow the level the camera reports."""
        await super().async_added_to_hass()
        self.async_on_remove(self.hass.bus.async_listen(EVENT_TYPE, self._on_event))

    @callback
    def _on_event(self, event: Any) -> None:
        data = event.data
        if data.get("deviceSn") != self._sn or data.get("event") != "ptzNotify":
            return
        if data.get("kind") != "zoom":
            return
        level = (data.get("payload") or {}).get("dstZoom")
        option = next((o for o, v in ZOOM_LEVELS.items() if v == level), None)
        if option is not None:
            self._attr_current_option = option
            self.async_write_ha_state()

    async def async_select_option(self, option: str) -> None:
        """Zoom to `option`; the camera's report confirms it."""
        await self.client.action(self._sn, "zoom", ZOOM_LEVELS[option])
        self._attr_current_option = option
        self.async_write_ha_state()
