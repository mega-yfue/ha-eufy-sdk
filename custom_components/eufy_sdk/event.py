"""Event platform — discrete push events (doorbell, package, sound, …) in real time."""

from __future__ import annotations

from collections import deque
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from homeassistant.components.event import (
    DoorbellEventType,
    EventDeviceClass,
    EventEntity,
)
from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from .api import EufySdkApiClientError
from .const import EVENT_TYPE, LOGGER
from .entity import EufySdkDeviceEntity, has_capability
from .pushmap import (
    DETECTION_CAPABILITIES,
    DETECTION_EVENTS,
    DOORBELL_EVENT,
    LOCK_EVENT,
    LOCK_LOCKED,
    LOCK_UNLOCKED,
    decode_lock_event,
)

# How often a polled entity (only EufySdkRecordedPersonEvent) reads the bridge.
SCAN_INTERVAL = timedelta(seconds=30)
# A name is stored some time after its recording starts; older ones are past visits.
RECORDING_MAX_AGE = timedelta(seconds=90)
# Further ahead of our clock, a recording is skipped rather than reported hours late.
CLOCK_SKEW_MAX = timedelta(minutes=2)

if TYPE_CHECKING:
    from homeassistant.core import Event, HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .coordinator import EufySdkDataUpdateCoordinator
    from .data import EufySdkConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001
    entry: EufySdkConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create Doorbell, Detection and Lock event entities by device capability."""
    coordinator = entry.runtime_data.coordinator
    entities: list[EventEntity] = []
    for sn, dev in coordinator.data.items():
        caps = set(dev.get("capabilities", []))
        if dev.get("personHistory") is True:
            entities.append(EufySdkRecordedPersonEvent(coordinator, sn))
        if "doorbell" in caps:
            entities.append(EufySdkDoorbellEvent(coordinator, sn))
        if caps & DETECTION_CAPABILITIES:
            entities.append(EufySdkDetectionEvent(coordinator, sn))
        if has_capability(dev, "lock"):
            entities.append(EufySdkLockEvent(coordinator, sn))
    async_add_entities(entities)


class EufySdkRecordedPersonEvent(EufySdkDeviceEntity, EventEntity):
    """
    A person the station recognised in a new recording, without needing a push.

    Polled every SCAN_INTERVAL while the user has enabled the entity. A recording is
    reported once, when its name is known, and only if it started after this entity did
    and at most RECORDING_MAX_AGE ago, so past visits are never replayed.
    """

    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "recorded_person"
    _attr_event_types = ("recognized",)

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Ignore every recording that started before now."""
        super().__init__(coordinator, sn)
        self._attr_unique_id = f"{sn}_recorded_person"
        self._since = dt_util.utcnow()
        self._reported: dict[str, datetime] = {}
        self._clock_warned = False

    @property
    def should_poll(self) -> bool:
        """Poll the recordings, which the coordinator does not carry."""
        return True

    async def async_update(self) -> None:
        """Fire for each newly recognised person, oldest recording first."""
        try:
            records = await self.client.person_history(self._sn)
        except (EufySdkApiClientError, OSError, TimeoutError) as err:
            LOGGER.debug("Person history of %s unavailable: %s", self._sn, err)
            return
        now = dt_util.utcnow()
        since = max(self._since, now - RECORDING_MAX_AGE)
        latest = now + CLOCK_SKEW_MAX
        self._reported = {k: at for k, at in self._reported.items() if at >= since}
        named = [
            (at, record["recordId"], record["personName"])
            for record in records
            if record.get("personName") and (at := _recorded_at(record))
        ]
        for at, record_id, name in sorted(named):
            # A station clock slightly ahead: wait until ours has caught up.
            if at < since or record_id in self._reported or now < at <= latest:
                continue
            self._reported[record_id] = at
            if at > latest:
                self._warn_clock(at - now)
                continue
            self._trigger_event(
                "recognized",
                {
                    "record_id": record_id,
                    "person_name": name,
                    "recorded_at": at.isoformat(),
                },
            )
            self.async_write_ha_state()

    def _warn_clock(self, ahead: timedelta) -> None:
        """Say once that recordings are skipped because the station's clock is wrong."""
        if not self._clock_warned:
            LOGGER.warning(
                "Recordings of %s are dated %s ahead, so recognized persons are not "
                "reported. Check the station's clock and time zone",
                self._sn,
                ahead,
            )
        self._clock_warned = True


def _recorded_at(record: dict) -> datetime | None:
    """Return when a recording started (UTC), None without a usable time and zone."""
    try:
        return datetime.strptime(
            f"{record.get('startTime')}{record.get('timeZone')}", "%Y-%m-%d %H:%M:%S%z"
        ).astimezone(UTC)
    except ValueError:
        return None


class _EufySdkBusEvent(EufySdkDeviceEntity, EventEntity):
    """Base: fire this event entity from matching `<DOMAIN>_event` bus messages."""

    async def async_added_to_hass(self) -> None:
        """Subscribe to bridge device events while registered."""
        await super().async_added_to_hass()
        self.async_on_remove(self.hass.bus.async_listen(EVENT_TYPE, self._handle_event))

    @callback
    def _handle_event(self, event: Event) -> None:
        """Translate a bus event for this device into an entity fire."""
        data = event.data
        if data.get("deviceSn") != self._sn:
            return
        event_type = self._match(data.get("event"))
        if event_type is None:
            return
        attrs = {k: v for k, v in data.items() if k == "thumbnailUrl" and v}
        self._trigger_event(event_type, attrs)
        self.async_write_ha_state()

    def _match(self, bus_event: str | None) -> str | None:
        """Return the HA event_type for a bridge event name, or None to ignore it."""
        raise NotImplementedError


class EufySdkDoorbellEvent(_EufySdkBusEvent):
    """A doorbell press as an event entity."""

    _attr_translation_key = "doorbell"
    _attr_device_class = EventDeviceClass.DOORBELL

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Bind to a doorbell device."""
        super().__init__(coordinator, sn)
        self._attr_unique_id = f"{sn}_doorbell_event"
        # Home Assistant requires a doorbell event entity to support `ring` (enforced
        # from 2027.4). It replaces the earlier custom `pressed` type.
        self._attr_event_types = [DoorbellEventType.RING]

    def _match(self, bus_event: str | None) -> str | None:
        """Fire `ring` on a doorbell press."""
        return DoorbellEventType.RING if bus_event == DOORBELL_EVENT else None


class EufySdkDetectionEvent(_EufySdkBusEvent):
    """The device's discrete detection events (pet / vehicle / package / sound / …)."""

    _attr_translation_key = "detection"

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Bind to a camera-class device."""
        super().__init__(coordinator, sn)
        self._attr_unique_id = f"{sn}_detection_event"
        self._attr_event_types = sorted(set(DETECTION_EVENTS.values()))

    def _match(self, bus_event: str | None) -> str | None:
        """Map a detection push event to its event_type."""
        return DETECTION_EVENTS.get(bus_event) if bus_event else None


_EPOCH_MILLISECONDS_THRESHOLD = 1_000_000_000_000


def _lock_event_second(data: dict) -> int | None:
    """Return the device's event time at the precision shared by both feeds."""
    value = data.get("event_time", data.get("eventTime"))
    if type(value) is int and value > 0:
        return value // 1000 if value >= _EPOCH_MILLISECONDS_THRESHOLD else value

    timestamp = data.get("occurredAt")
    if isinstance(timestamp, str):
        try:
            occurred_at = dt_util.parse_datetime(timestamp)
        except ValueError:
            return None
        if occurred_at and occurred_at.tzinfo is not None:
            return int(occurred_at.timestamp())
    return None


class EufySdkLockEvent(_EufySdkBusEvent):
    """Each lock/unlock as an event, with how (`method`) and who (`user`) did it."""

    _attr_translation_key = "lock_event"
    _attr_icon = "mdi:lock-clock"

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Bind to a lock-capable device."""
        super().__init__(coordinator, sn)
        self._attr_unique_id = f"{sn}_lock_event"
        self._attr_event_types = [LOCK_LOCKED, LOCK_UNLOCKED]
        self._unmatched: deque[tuple[int, int, bool]] = deque(maxlen=64)

    @callback
    def _handle_event(self, event: Event) -> None:
        """Record discrete MQTT notifications alongside existing lock pushes."""
        data = event.data
        if data.get("deviceSn") != self._sn:
            return
        mqtt = data.get("event") == "lockActivity" and data.get("source") == "mqtt"
        decoded = decode_lock_event({**data, "event": LOCK_EVENT} if mqtt else data)
        if decoded is None:
            return
        event_type, method, user = decoded
        code = data.get("eventType", data.get("event_type"))
        second = _lock_event_second(data)
        if type(code) is int and second is not None:
            # Pair matching reports one to one. Actions from the same feed may
            # share a timestamp and must still produce separate events.
            counterpart = (code, second, not mqtt)
            if counterpart in self._unmatched:
                self._unmatched.remove(counterpart)
                return
            self._unmatched.append((code, second, mqtt))

        self._trigger_event(event_type, {"method": method, "user": user, "code": code})
        self.async_write_ha_state()

    def _match(self, bus_event: str | None) -> str | None:  # noqa: ARG002
        """Unused: the lock event decodes the whole payload in `_handle_event`."""
        return None
