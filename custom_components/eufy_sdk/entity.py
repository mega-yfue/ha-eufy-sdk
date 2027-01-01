"""Base entity for eufy_sdk — one HA device per eufy device (keyed by serial)."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.event import async_call_later, async_track_point_in_time
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import ATTRIBUTION, DOMAIN, EVENT_TYPE, SOLIX_READING_EVENT
from .coordinator import EufySdkDataUpdateCoordinator
from .schedule_logic import MODE_SCHEDULE, next_schedule_boundary

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from homeassistant.core import Event, HomeAssistant

    from .api import EufySdkApiClient


@callback
def remove_stale_solix_entities(
    hass: HomeAssistant, platform: str, *unique_ids: str
) -> None:
    """
    Drop retired Solix entities from the registry by unique_id, if present.

    Superseded Solix entities (e.g. a read-only sensor replaced by a writable slider,
    or a select replaced by it) leave a registry row that otherwise lingers as an
    unavailable entity after upgrade; each platform's setup calls this to clear its own.
    """
    registry = er.async_get(hass)
    for uid in unique_ids:
        entity_id = registry.async_get_entity_id(platform, DOMAIN, uid)
        if entity_id:
            registry.async_remove(entity_id)


def solix_devices_with(
    coordinator: EufySdkDataUpdateCoordinator, capability: str
) -> Iterator[tuple[str, dict]]:
    """
    Yield `(sn, record)` for each Solix device advertising `capability`.

    Solix is a separate account/backend, kept off the coordinator's main `data` under
    `solix_devices` (absent unless the bridge has SOLIX_* configured). Every platform's
    setup filters that map to the devices it builds entities for — a Solarbank by
    `"battery"`, the meter by `"energyMeter"` — so this centralises the `getattr` guard
    and the capability test they'd otherwise each repeat.
    """
    solix = getattr(coordinator, "solix_devices", {}) or {}
    for sn, dev in solix.items():
        if capability in dev.get("capabilities", []):
            yield sn, dev


def solix_device_info(coordinator: EufySdkDataUpdateCoordinator, sn: str) -> DeviceInfo:
    """
    Build the HA device for an Anker Solix serial.

    Solix devices get their own `solix:<sn>` identifier so they never merge with a eufy
    device, and every Solix entity must build exactly this so they share one device.
    """
    dev = coordinator.solix_devices.get(sn, {})
    return DeviceInfo(
        identifiers={(DOMAIN, f"solix:{sn}")},
        name=dev.get("name") or sn,
        manufacturer="Anker Solix",
        model=dev.get("productCode"),
        sw_version=dev.get("firmware"),
        serial_number=sn,
    )


class EufySolixEntity(Entity):
    """
    An entity on one Anker Solix device, fed by its telemetry.

    Solix is a separate account/backend, so these are not coordinator (device-list)
    entities: values seed from the bridge's `solix.devices` snapshot and then arrive as
    `solixReading` bus events. The snapshot is also polled by the coordinator, and with
    `_track_snapshot` the entity adopts it too — a backstop for a metric that rides an
    infrequent frame, whose live event may have been missed.

    Each subclass names the telemetry keys it `watch`es; the latest value of each is
    kept in `_solix_values`, and a change re-renders the entity. A subclass whose keys
    need more than "keep the latest value" overrides `_solix_update`.
    """

    _attr_has_entity_name = True
    # Whether to also adopt values from the coordinator's polled Solix snapshot.
    _track_snapshot = True

    def __init__(
        self,
        coordinator: EufySdkDataUpdateCoordinator,
        sn: str,
        unique_key: str,
        watch: Iterable[str] = (),
    ) -> None:
        """Bind to a Solix serial, seeding the watched values from its snapshot."""
        self._coordinator = coordinator
        self._sn = sn
        self._watch = tuple(watch)
        values = self.solix_record.get("values") or {}
        self._solix_values: dict[str, Any] = {k: values.get(k) for k in self._watch}
        self._attr_unique_id = f"solix_{sn}_{unique_key}"
        self._attr_device_info = solix_device_info(coordinator, sn)

    @property
    def solix_record(self) -> dict[str, Any]:
        """The latest `solix.devices` record for this serial ({} once it is gone)."""
        return self._coordinator.solix_devices.get(self._sn, {})

    @property
    def client(self) -> EufySdkApiClient:
        """The bridge client this entity's config entry talks through."""
        return self._coordinator.config_entry.runtime_data.client

    @property
    def available(self) -> bool:
        """Available while the bridge still lists this Solix device."""
        return self._sn in getattr(self._coordinator, "solix_devices", {})

    def solix_value(self, key: str) -> Any:
        """Return the latest value of a watched key (None until it has been seen)."""
        return self._solix_values.get(key)

    async def async_added_to_hass(self) -> None:
        """Subscribe to live readings (and the coordinator snapshot, if tracked)."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.hass.bus.async_listen(EVENT_TYPE, self._handle_solix_event)
        )
        if self._track_snapshot:
            self.async_on_remove(
                self._coordinator.async_add_listener(self._handle_solix_snapshot)
            )
            self._handle_solix_snapshot()

    @callback
    def _handle_solix_event(self, event: Event) -> None:
        """Apply a `solixReading` addressed to this device."""
        data = event.data
        if data.get("event") != SOLIX_READING_EVENT or data.get("deviceSn") != self._sn:
            return
        if self._solix_update(data.get("values") or {}, snapshot=False):
            self.async_write_ha_state()

    @callback
    def _handle_solix_snapshot(self) -> None:
        """Apply the coordinator's polled snapshot of this device."""
        if self._solix_update(self.solix_record.get("values") or {}, snapshot=True):
            self.async_write_ha_state()

    def _solix_update(self, values: dict[str, Any], *, snapshot: bool) -> bool:
        """
        Adopt the watched keys present in `values`; return True if any changed.

        A snapshot holds the bridge's last known value per key, where None means "not
        seen", so a None there never overwrites a value the entity already has.
        """
        changed = False
        for key in self._watch:
            if key not in values or (snapshot and values[key] is None):
                continue
            if values[key] != self._solix_values.get(key):
                self._solix_values[key] = values[key]
                changed = True
        return changed


# A device→cloud settings change (e.g. camera enable/disable) lags the P2P write
# by a few seconds. So on write we hold the just-written value optimistically and
# reconcile via a delayed cloud re-pull: the hold is released ACTIVELY after that
# pull (not on a timeout), so the entity always re-renders to the true state — if
# the write didn't take, it reverts to the real value then.
POST_WRITE_REFRESH_SECS = 20


class EufySdkDeviceEntity(CoordinatorEntity[EufySdkDataUpdateCoordinator]):
    """An entity attached to one eufy device (`sn`), from the bridge device list."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Bind to a device serial and build its HA device_info."""
        super().__init__(coordinator)
        self._sn = sn
        dev = coordinator.data.get(sn, {})
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, sn)},
            name=dev.get("name") or sn,  # the user's device name (e.g. "Dining room")
            manufacturer="eufy",
            model=dev.get("model") or dev.get("codec"),  # the model code, not the codec
            serial_number=sn,
        )

    @property
    def device(self) -> dict:
        """Return the latest device record (sn/name/codec/capabilities/stream)."""
        return self.coordinator.data.get(self._sn, {})

    @property
    def client(self) -> EufySdkApiClient:
        """The bridge client this entity's config entry talks through."""
        return self.coordinator.config_entry.runtime_data.client

    # Entities that exist to show the offline state itself (the Online sensor) opt out.
    _follows_device_online = True

    @property
    def available(self) -> bool:
        """Available while the bridge still reports this device and it isn't offline."""
        return (
            super().available
            and self._sn in self.coordinator.data
            and not (self._follows_device_online and device_offline(self.device))
        )


# Conservative per-device offline windows for the `lastSeenMs` fallback. `deviceStatus`
# (the cloud's param 1131) is NOT a reliable online signal: it means different things on
# different devices. So the bridge now forwards the SDK's honest liveness facts and we
# judge staleness here. The window differs by device class (the SDK leaves the threshold
# to the host): a mains device reports constantly, a battery one far less often, and a
# battery sensor can be silent for days by design. A battery camera sleeps and only
# reports on an event, so a quiet spot leaves `lastSeenMs` untouched for hours or days,
# and opening the live view is what refreshes it: an unavailable camera cannot be
# opened, so a short window locks a working camera out until it next sees motion. An
# idle HomeBase and the cameras on it are just as quiet, and an unavailable HomeBase
# makes Home Assistant skip its service calls without an error. They all get a long
# backstop, so a device that is really gone still reads offline in the end.
_OFFLINE_WINDOW_MAINS_CAMERA_MS = 30 * 60 * 1000
_OFFLINE_WINDOW_QUIET_MS = 7 * 24 * 60 * 60 * 1000


def _attached_to_station(record: dict) -> bool:
    """Whether the bridge names a station other than the device itself."""
    station_sn = record.get("stationSn")
    return bool(station_sn) and station_sn != record.get("sn")


def _staleness_window_ms(record: dict) -> int | None:
    """
    How long a device of this class may be silent before staleness implies offline.

    `None` means this class is silent by design (sensors, locks, lights) and never
    goes offline from `lastSeenMs` alone, also on a HomeBase. A HomeBase and the
    cameras on it are covered by `p2pReachable` while the station's session is live
    (bridge #180), which decides first; their window only catches a HomeBase that is
    really down.
    """
    codec = record.get("codec")
    if codec == "station":
        return _OFFLINE_WINDOW_QUIET_MS
    if codec == "camera":
        # The bridge tags a camera's supply; a battery camera reports far less
        # often than a wired one.
        if record.get("power") == "battery" or _attached_to_station(record):
            return _OFFLINE_WINDOW_QUIET_MS
        return _OFFLINE_WINDOW_MAINS_CAMERA_MS
    return None


def device_offline(record: dict | None, now_ms: float | None = None) -> bool:
    """
    Whether this device should be treated as offline.

    Prefers the SDK's honest liveness facts (forwarded by the bridge) over the
    ambiguous cloud `deviceStatus` param:

    1. an explicit vendor availability observation, when seen, is authoritative;
    2. an active live feed proves the device is reachable right now;
    3. otherwise staleness — `lastSeenMs` older than this device class's window
       (and classes that are silent by design never go offline this way);
    4. only when none of those facts are present (an older bridge) does the legacy
       `deviceStatus` flag still decide, so behaviour is unchanged until the bridge
       forwards the facts.
    """
    rec = record or {}

    availability = rec.get("availability")
    if availability in ("unavailable", "available"):
        return availability == "unavailable"

    # A live feed or standalone live P2P transport proves reachability now, even
    # while the device sends only keepalives and `lastSeenMs` stays put (#121). A
    # camera switched off via its Enabled toggle (`enabled: false`) is silent by
    # design too: `lastSeenMs` freezes, and staleness would then mark every entity
    # unavailable -- including the Enabled switch that re-enables it, a dead end
    # (#231). Both stay available; an explicit `availability` still wins above.
    if (
        rec.get("streaming")
        or rec.get("p2pReachable")
        or rec.get("state", {}).get("enabled") is False
    ):
        return False

    last_seen = rec.get("lastSeenMs")
    if isinstance(last_seen, (int, float)) and not isinstance(last_seen, bool):
        window = _staleness_window_ms(rec)
        if window is None:
            return False
        now = time.time() * 1000 if now_ms is None else now_ms
        return (now - last_seen) > window

    # No liveness facts at all: an older bridge — fall back to the legacy flag.
    if availability is None:
        return rec.get("state", {}).get("deviceStatus") is False
    return False


def device_online(record: dict | None, now_ms: float | None = None) -> bool | None:
    """
    Tri-state liveness for the Connectivity sensor.

    `True` online, `False` offline, `None` when the bridge has forwarded no
    liveness fact of any kind yet. This mirrors `device_offline()`'s precedence
    (explicit availability → live transport → staleness → legacy flag) rather
    than reading the ambiguous cloud `deviceStatus` (param 1131) directly: a
    device can stream / be `p2pReachable` while `deviceStatus` is False, so the
    raw flag disagreed with the device's own entities (ha-eufy-sdk #213).
    """
    rec = record or {}
    state = rec.get("state") or {}
    if (
        rec.get("availability") is None
        and not rec.get("streaming")
        and not rec.get("p2pReachable")
        and rec.get("lastSeenMs") is None
        and state.get("deviceStatus") is None
    ):
        return None
    return not device_offline(rec, now_ms)


# Properties whose own name is unclear: the doorbell's indoor chime, some vacuum parts.
_LABELS = {
    "dingdongVolume": "Chime volume",
    "dingdongRingtone": "Chime ringtone",
    "scraperHours": "Brush Guard Hours",
    "staFilterTrayHours": "Filter Tray Hours",
    "staFilterTrayMaintenanceHours": "Filter Tray Maintenance Hours",
    "staCleanTrayMaintenanceHours": "Cleaning Tray Maintenance Hours",
    "robDirtyWaterBasinHours": "Dirty Water Reservoir Hours",
    "robDirtyWaterBasinMaintenanceHours": "Dirty Water Reservoir Maintenance Hours",
    "dirtyWaterFilterHours": "Robot Sewage Tank Small Filter Hours",
    "dirtyWaterReservoirMaintenanceHours": "Robot Sewage Tank Maintenance Hours",
    "dirtyWaterReservoirFilterMaintenanceHours": (
        "Robot Sewage Tank Small Filter Maintenance Hours"
    ),
}


def label_for(prop: str) -> str:
    """Turn a camelCase name into a human label ('statusLed' -> 'Status Led')."""
    if label := _LABELS.get(prop):
        return label
    spaced = re.sub(r"(?<!^)(?=[A-Z])", " ", prop)
    return spaced[:1].upper() + spaced[1:]


def has_capability(record: dict | None, capability: str) -> bool:
    """Whether a device record (from the bridge device list) declares a capability."""
    return capability in (record or {}).get("capabilities", [])


def has_action(record: dict | None, accessor: str, action: str) -> bool:
    """
    Whether the bridge lists `action` among `accessor`'s actions on the device now.

    The device summary's `actions` maps each capability accessor (`ptz`, `camera`, …)
    to the `device.action` names the SDK offers on that device at the moment; it
    follows the device (a camera with a split view drops `zoom` there). A bridge
    without the field offers nothing through this check.
    """
    actions = (record or {}).get("actions")
    return isinstance(actions, dict) and action in (actions.get(accessor) or [])


def _has_action_or_flag(
    record: dict | None, accessor: str, action: str, flag: str
) -> bool:
    """
    `has_action`, or the legacy boolean `flag` when the record has no `actions`.

    A bridge that predates the `actions` field reports these abilities as flags only.
    """
    rec = record or {}
    if isinstance(rec.get("actions"), dict):
        return has_action(rec, accessor, action)
    return bool(rec.get(flag))


def can_calibrate(record: dict | None) -> bool:
    """Whether the device takes a pan/tilt calibration (`ptz` lists `calibrate`)."""
    return _has_action_or_flag(record, "ptz", "calibrate", "canCalibrate")


def can_talk(record: dict | None) -> bool:
    """Whether the device takes two-way audio (`camera` lists `talkback`)."""
    return _has_action_or_flag(record, "camera", "talkback", "canTalk")


def can_toss(record: dict | None) -> bool:
    """
    Whether the device tosses treats (`treat` lists `toss`).

    The SDK offers the toss only where it confirmed it, so a `treat` camera that
    only reports its last toss does not list it.
    """
    return has_action(record, "treat", "toss")


# Properties that stay a PRIMARY control (no entity_category), so they sit in the
# device's main Controls area rather than under Configuration. Everything else writable
# is a setting — the old eufy integration kept only enable/disable up top.
PRIMARY_CONTROL_PROPS = frozenset({"enabled"})


def is_setting(prop: str) -> bool:
    """Return True when a writable property is a setting, not a primary control."""
    return prop not in PRIMARY_CONTROL_PROPS


def classify(spec: dict[str, Any]) -> str | None:
    """
    Route one property spec to exactly one platform, so no two platforms claim it.

    A `kind: "bitfield"` (e.g. `aiDetectType`) is never a scalar you'd nudge — it's a
    pack of bits — so it routes to "bitfield" for bespoke handling (see bespoke.py):
    known ones become per-bit switches, unknown ones a read-only sensor.

    A writable number is only a `number` when it has a real scale (`kind` other than
    bitfield, or a `unit`) — a bounded quantity you'd adjust (brightness %, a timer).
    Otherwise it's an opaque code and becomes a read-only sensor, as does a writable
    enum with no options to choose from.
    """
    t, writable, kind = spec.get("type"), spec.get("writable"), spec.get("kind")
    if kind == "bitfield":
        return "bitfield"
    # A fixed set of choices (enumValues) is a select when writable, a labelled sensor
    # otherwise — regardless of the wire `type`, since some enums ride a numeric param
    # (e.g. hubAlarmTone is type "number", kind "enum").
    if spec.get("enumValues"):
        return "select" if writable else "sensor"
    has_scale = bool(kind or spec.get("unit"))
    if t == "bool":
        return "switch" if writable else "binary_sensor"
    if t == "number":
        return "number" if (writable and has_scale) else "sensor"
    if t in ("string", "enum"):
        return "sensor"
    return None


# The platforms a property moves between when its `writable` flag flips: a setting
# the device's connection can't write becomes a sensor, and becomes a control again
# once it can. Each property entity's unique_id is `{sn}_{name}` on every platform.
_PROPERTY_PLATFORM_SWAPS: dict[str, tuple[str, ...]] = {
    "sensor": ("select", "number"),
    "binary_sensor": ("switch",),
    "select": ("sensor",),
    "number": ("sensor",),
    "switch": ("binary_sensor",),
}


@callback
def remove_moved_property_entities(
    hass: HomeAssistant, sn: str, specs: Iterable[dict[str, Any]]
) -> None:
    """
    Drop the registry row a property left on the platform it no longer uses.

    A property's platform follows its spec (see `classify`). When that changes, the
    new entity is created under the same unique_id on the new platform, and the old
    platform's row lingers as an unavailable entity with nothing behind it.
    """
    registry = er.async_get(hass)
    for spec in specs:
        uid = f"{sn}_{spec['name']}"
        for platform in _PROPERTY_PLATFORM_SWAPS.get(classify(spec) or "", ()):
            entity_id = registry.async_get_entity_id(platform, DOMAIN, uid)
            if entity_id:
                registry.async_remove(entity_id)


class EufySdkPropertyEntity(EufySdkDeviceEntity):
    """An entity bound to one property, reading its live value from the `state` map."""

    # Subclasses that name themselves through a translation key set this. Home
    # Assistant lets `_attr_name` win over a translation key, so a subclass that
    # sets both would silently show the property's own label instead of its name —
    # every per-bit switch reading "Ai Detect Type", say.
    _named_by_translation = False

    # The live value a held write replaced, see `prop_value`.
    _assumed_over: Any = None

    def __init__(
        self,
        coordinator: EufySdkDataUpdateCoordinator,
        sn: str,
        spec: dict[str, Any],
    ) -> None:
        """Bind to a property spec ({name, type, unit, kind, writable, enumValues})."""
        super().__init__(coordinator, sn)
        self._spec = spec
        self._prop: str = spec["name"]
        self._attr_unique_id = f"{sn}_{self._prop}"
        # A read-only property the device has never reported would only ever show
        # unknown, so it starts disabled. It can be enabled, and fills in once reported.
        if not spec.get("writable") and spec.get("reported") is False:
            self._attr_entity_registry_enabled_default = False
        if not self._named_by_translation:
            self._attr_name = label_for(self._prop)
        self._post_write_unsub: Callable[[], None] | None = None
        self._post_write_owner: int | None = None
        self._assumed_value: Any = None
        self._optimistic_owner: int | None = None
        self._write_generation = 0
        self._report_generation = 0
        self._removed = False

    async def async_added_to_hass(self) -> None:
        """Subscribe to authoritative realtime updates for this property."""
        self._removed = False
        await super().async_added_to_hass()
        self.async_on_remove(
            self.hass.bus.async_listen(
                EVENT_TYPE,
                self._handle_property_changed,
                event_filter=self._property_event_filter,
            )
        )

    @callback
    def _property_event_filter(self, data: dict[str, Any]) -> bool:
        """Accept only valued realtime reports for this property entity."""
        # Home Assistant passes an event_filter the event's data dict, not the Event.
        return (
            data.get("event") == "propertyChanged"
            and (data.get("deviceSn") or data.get("sn")) == self._sn
            and data.get("property") == self._prop
            and "value" in data
        )

    @callback
    def _handle_property_changed(self, event: Event) -> None:
        """Release an optimistic write as soon as real device state arrives."""
        data = event.data
        if data.get("event") != "propertyChanged":
            return
        if (data.get("deviceSn") or data.get("sn")) != self._sn:
            return
        if data.get("property") != self._prop:
            return
        if "value" not in data:
            return

        # This report is authoritative for the state the device observed. If it
        # arrived while a write RPC was pending, its ordering relative to that
        # write is unknown, so that write must not later restore an optimistic value.
        self._report_generation += 1
        if self._post_write_unsub is not None:
            self._post_write_unsub()
            self._post_write_unsub = None
        self._post_write_owner = None
        self._optimistic_owner = None
        self._assumed_value = None
        self.async_write_ha_state()

    @property
    def prop_value(self) -> Any:
        """The held optimistic value if set, else the device's live state."""
        live = self.device.get("state", {}).get(self._prop)
        # A write-only setting's live state is empty, or a default that stands in for a
        # report, so the written value is held while that stays as it was. Should the
        # device start reporting one, its report wins.
        if self._assumed_value is not None and (
            not self.write_only or live == self._assumed_over
        ):
            return self._assumed_value
        return live

    @property
    def write_only(self) -> bool:
        """
        Whether the device accepts this setting but does not report it back.

        Either a declared write-only setting, or a settable one the device has never
        reported (`reported: false`), which would otherwise drop back to unknown
        after every write.
        """
        return bool(self._spec.get("writeOnly")) or (
            bool(self._spec.get("writable")) and self._spec.get("reported") is False
        )

    async def write(self, value: Any) -> None:
        """Write while keeping optimistic state owned by the latest operation."""
        self._write_generation += 1
        owner = self._write_generation
        report_generation = self._report_generation

        await self.client.set_property(self._sn, self._prop, value)

        if self._removed:
            return

        latest_write = owner == self._write_generation
        report_arrived = report_generation != self._report_generation

        if latest_write and not report_arrived:
            self._assumed_value = value
            self._assumed_over = self.device.get("state", {}).get(self._prop)
            self._optimistic_owner = owner
            self.async_write_ha_state()

        if self.write_only:
            return

        self._schedule_post_write_refresh(owner)

    def _schedule_post_write_refresh(self, owner: int) -> None:
        """Schedule reconciliation without replacing a newer write's refresh."""
        if self._removed:
            return
        if self._post_write_owner is not None and self._post_write_owner > owner:
            return
        if self._post_write_unsub is not None:
            self._post_write_unsub()
        self._post_write_owner = owner
        self._post_write_unsub = async_call_later(
            self.hass, POST_WRITE_REFRESH_SECS, self._post_write_refresh
        )

    @callback
    def _post_write_refresh(self, _now: Any) -> None:
        """Fire the delayed post-write reconcile."""
        owner = self._post_write_owner
        self._post_write_unsub = None
        self._post_write_owner = None
        if owner is not None:
            self.hass.async_create_task(self._reconcile(owner))

    async def _reconcile(self, owner: int) -> None:
        """Pull fresh state and release only the optimistic value this pull owns."""
        await self.coordinator.async_request_refresh()
        if self._optimistic_owner == owner:
            self._optimistic_owner = None
            self._assumed_value = None
            self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        """Invalidate pending writes and reconciliation when the entity goes away."""
        self._removed = True
        self._write_generation += 1
        self._report_generation += 1
        if self._post_write_unsub is not None:
            self._post_write_unsub()
            self._post_write_unsub = None
        self._post_write_owner = None
        self._optimistic_owner = None
        self._assumed_value = None
        await super().async_will_remove_from_hass()


class ScheduleBoundaryMixin:
    """
    Re-write an entity's state at each slot boundary of its station's timetable.

    While the station is on Schedule the enforced mode depends on the clock, and a
    slot can turn over with no push and no poll for up to a full poll interval, so
    the entity wakes at the next slot start or end and writes again there. For a
    device entity bound to an arming-capable station.
    """

    _boundary_unsub: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        """Start following the timetable's slot boundaries."""
        await super().async_added_to_hass()
        self._arm_boundary()

    async def async_will_remove_from_hass(self) -> None:
        """Stop the pending boundary timer."""
        self._cancel_boundary()
        await super().async_will_remove_from_hass()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Re-arm the boundary timer against the fresh state, then write."""
        self._arm_boundary()
        super()._handle_coordinator_update()

    def _cancel_boundary(self) -> None:
        if self._boundary_unsub is not None:
            self._boundary_unsub()
            self._boundary_unsub = None

    @callback
    def _arm_boundary(self) -> None:
        """Wake at the next slot start or end while the station is on Schedule."""
        self._cancel_boundary()
        state = self.device.get("state", {})
        if state.get("armingMode") not in (MODE_SCHEDULE, str(MODE_SCHEDULE)):
            return
        at = next_schedule_boundary(state.get("jsonSchedule"), dt_util.now())
        if at is not None:
            self._boundary_unsub = async_track_point_in_time(
                self.hass, self._on_boundary, at
            )

    @callback
    def _on_boundary(self, _now: Any) -> None:
        """Write the state the new slot brings, then wait for the next boundary."""
        self._boundary_unsub = None
        self.async_write_ha_state()
        self._arm_boundary()
