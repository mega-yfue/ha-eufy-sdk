"""HomeBase alarm-control-panel entity."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .alarm_logic import (
    MODE_AWAY,
    MODE_CUSTOM_1,
    MODE_CUSTOM_2,
    MODE_CUSTOM_3,
    MODE_DISARMED,
    MODE_HOME,
    panel_state_for,
)
from .const import DOMAIN
from .entity import EufySdkDeviceEntity, ScheduleBoundaryMixin, has_capability
from .schedule_logic import current_mode_attributes, current_mode_for

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .coordinator import EufySdkDataUpdateCoordinator
    from .data import EufySdkConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EufySdkConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create one alarm panel for each device whose arming mode can be written."""
    coordinator = entry.runtime_data.coordinator
    properties = entry.runtime_data.properties
    registry = er.async_get(hass)
    entities = []
    for serial, device in coordinator.data.items():
        if not has_capability(device, "arming"):
            continue
        if arming_mode_writable(properties.get(serial)):
            entities.append(EufySdkAlarmControlPanel(coordinator, serial))
        elif entity_id := registry.async_get_entity_id(
            "alarm_control_panel", DOMAIN, f"{serial}_alarm_control_panel"
        ):
            registry.async_remove(entity_id)
    async_add_entities(entities)


def arming_mode_writable(specs: list[dict[str, Any]] | None) -> bool:
    """
    Return False when the device's `armingMode` spec says it can't be written.

    Every panel button writes `armingMode`. A device whose properties couldn't be
    fetched, or that lists no `armingMode`, keeps its panel.
    """
    spec = next((s for s in specs or () if s.get("name") == "armingMode"), None)
    return spec is None or bool(spec.get("writable"))


class EufySdkAlarmControlPanel(
    ScheduleBoundaryMixin, EufySdkDeviceEntity, AlarmControlPanelEntity
):
    """
    Expose verified HomeBase modes through HA's alarm API.

    On Schedule the panel shows the mode the timetable enforces right now (the same
    resolution as the Current mode sensor), re-evaluated at each slot boundary; on
    Geo, which only the hub can resolve, it stays unknown.
    """

    _attr_code_arm_required = False
    _attr_supported_features = (
        AlarmControlPanelEntityFeature.ARM_HOME
        | AlarmControlPanelEntityFeature.ARM_AWAY
        | AlarmControlPanelEntityFeature.ARM_CUSTOM_BYPASS
        | AlarmControlPanelEntityFeature.ARM_NIGHT
        | AlarmControlPanelEntityFeature.ARM_VACATION
    )

    def __init__(self, coordinator: EufySdkDataUpdateCoordinator, serial: str) -> None:
        """Bind the entity to one capability-advertising device."""
        super().__init__(coordinator, serial)
        self._attr_unique_id = f"{serial}_alarm_control_panel"
        self._attr_name = "Security mode"
        self._boundary_unsub = None

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        """
        The explicit Eufy-to-HA mapping, with the alarm lifecycle layered on top.

        `triggered` while the hub reports its alarm sounding and `pending` during an
        entry delay come from the `alarm` push (see alarm_sync) and clear on the hub's
        own stop push or the auto-clear fallback; `arming` during an exit delay comes
        from the mode push and ends when the delay runs out or the mode changes.
        """
        alarms = self.coordinator.config_entry.runtime_data.station_alarms
        mode, _source = current_mode_for(self.device.get("state", {}), dt_util.now())
        state = panel_state_for({"armingMode": mode}, alarms.get(self._sn))
        return AlarmControlPanelState(state) if state is not None else None

    @property
    def changed_by(self) -> str | None:
        """The account that last switched the mode, as the mode-switch push names it."""
        return self._arming_change.get("changed_by")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """
        The set mode, the enforced mode id and its source, as on Current mode.

        Plus `changed_via` (keypad / app, or eufy's raw code) once a mode-switch
        push has said how the last change was made.
        """
        attributes = current_mode_attributes(
            self.device.get("state", {}), dt_util.now()
        )
        if (via := self._arming_change.get("changed_via")) is not None:
            attributes["changed_via"] = via
        return attributes

    @property
    def _arming_change(self) -> dict[str, Any]:
        changes = self.coordinator.config_entry.runtime_data.arming_changes
        return changes.get(self._sn, {})

    async def _set_mode(self, raw: int) -> None:
        """Send a raw mode; the bridge event is the canonical state update."""
        client = self.client
        await client.set_property(self._sn, "armingMode", raw)

    async def async_alarm_arm_home(
        self,
        code: str | None = None,  # noqa: ARG002
    ) -> None:
        """Arm home; this SDK path has no PIN/code parameter."""
        await self._set_mode(MODE_HOME)

    async def async_alarm_arm_away(
        self,
        code: str | None = None,  # noqa: ARG002
    ) -> None:
        """Arm away; this SDK path has no PIN/code parameter."""
        await self._set_mode(MODE_AWAY)

    async def async_alarm_disarm(
        self,
        code: str | None = None,  # noqa: ARG002
    ) -> None:
        """Disarm; this SDK path has no PIN/code parameter."""
        await self._set_mode(MODE_DISARMED)

    async def async_alarm_arm_custom_bypass(
        self,
        code: str | None = None,  # noqa: ARG002
    ) -> None:
        """Arm custom 1; this SDK path has no PIN/code parameter."""
        await self._set_mode(MODE_CUSTOM_1)

    async def async_alarm_arm_night(
        self,
        code: str | None = None,  # noqa: ARG002
    ) -> None:
        """Arm custom 2; this SDK path has no PIN/code parameter."""
        await self._set_mode(MODE_CUSTOM_2)

    async def async_alarm_arm_vacation(
        self,
        code: str | None = None,  # noqa: ARG002
    ) -> None:
        """Arm custom 3; this SDK path has no PIN/code parameter."""
        await self._set_mode(MODE_CUSTOM_3)
