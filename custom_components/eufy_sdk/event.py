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
from homeassistant.helpers.event import async_track_time_interval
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
        station = coordinator.data.get(dev.get("stationSn"), {})
        if dev.get("model") in {"T8E00", "T8P00"} and station.get("model") == "T8N00":
            entities.append(EufySdkRecordedPersonEvent(coordinator, sn))
        if "doorbell" in caps:
            entities.append(EufySdkDoorbellEvent(coordinator, sn))
        if caps & DETECTION_CAPABILITIES:
            entities.append(EufySdkDetectionEvent(coordinator, sn))
        if has_capability(dev, "lock"):
            entities.append(EufySdkLockEvent(coordinator, sn))
    async_add_entities(entities)


class EufySdkRecordedPersonEvent(EufySdkDeviceEntity, EventEntity):
    """Report new named NVR recordings independently of real-time push events."""

    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "recorded_person"
    _attr_event_types = ("recognized",)

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, sn: str) -> None:
        """Start with no history baseline."""
        super().__init__(coordinator, sn)
        self._attr_unique_id = f"{sn}_recorded_person"
        self._session: tuple[int, str] | None = None
        self._seen: set[tuple[datetime, str]] = set()
        self._busy = False
        self._removed = False
        self._read_failed = False

    async def async_added_to_hass(self) -> None:
        """Read only while the user has enabled this entity."""
        await super().async_added_to_hass()
        self._removed = False
        self.async_on_remove(
            async_track_time_interval(self.hass, self._poll, timedelta(seconds=30))
        )
        await self._poll(dt_util.utcnow())

    async def async_will_remove_from_hass(self) -> None:
        """Discard any outstanding reply."""
        self._removed = True
        self._session = None
        await super().async_will_remove_from_hass()

    async def _poll(self, _now: datetime) -> None:
        """Baseline on connection changes or errors and never replay old records."""
        if self._busy or self._removed:
            return
        self._busy = True
        station = self.device.get("stationSn")
        try:
            generation, rows = await self.client.person_history(self._sn)
        except (EufySdkApiClientError, OSError, TimeoutError):
            if not self._read_failed:
                LOGGER.debug(
                    "Person history unavailable; check bridge support "
                    "and EUFY_NVR_PERSON_HISTORY"
                )
            self._read_failed = True
            self._session = None
            return
        finally:
            self._busy = False
        if self._removed or not station or self.device.get("stationSn") != station:
            self._session = None
            return
        self._read_failed = False
        baseline = self._session != (generation, station)
        self._session = (generation, station)
        now = dt_util.utcnow()
        cutoff = now - timedelta(seconds=90)
        self._seen = {key for key in self._seen if key[0] >= cutoff}
        pending = {}
        for row in rows:
            try:
                stamp = datetime.strptime(
                    f"{row.get('startTime')}{row.get('timeZone')}",
                    "%Y-%m-%d %H:%M:%S%z",
                ).astimezone(UTC)
            except ValueError:
                continue
            rid = row.get("recordId")
            if not isinstance(rid, str) or not rid.isdecimal() or stamp < cutoff:
                continue
            key = (stamp, rid)
            if baseline:
                self._seen.add(key)
                continue
            if stamp > now:
                continue
            name = row.get("personName")
            if key not in self._seen and isinstance(name, str) and name.strip():
                pending[key] = name
        for key, name in sorted(pending.items()):
            self._seen.add(key)
            self._trigger_event(
                "recognized",
                {
                    "record_id": key[1],
                    "person_name": name,
                    "recorded_at": key[0].isoformat(),
                },
            )
            self.async_write_ha_state()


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
