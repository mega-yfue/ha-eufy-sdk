"""Custom types for eufy_sdk."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.loader import Integration

    from .api import EufySdkApiClient
    from .coordinator import EufySdkDataUpdateCoordinator


type EufySdkConfigEntry = ConfigEntry[EufySdkData]


@dataclass
class EufySdkData:
    """Data for the EufySdk integration."""

    client: EufySdkApiClient
    coordinator: EufySdkDataUpdateCoordinator
    integration: Integration
    # Per-device property manifests ({sn: [spec, …]}), fetched once at setup.
    properties: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # Which preset slot each pan-tilt camera's PTZ buttons act on ({sn: slot}). The
    # select entity owns it and the go-to / save buttons read it, so the two platforms
    # agree on a slot without finding each other through the entity registry.
    selected_preset: dict[str, int] = field(default_factory=dict)
    # How far each dog camera's toss button throws ({sn: "near" | "middle" | "far"}).
    # The select entity owns it and the button reads it on each press.
    toss_distance: dict[str, str] = field(default_factory=dict)
    # Local snapshot policy per camera; absent means the bridge's configured behavior.
    snapshot_policy: dict[str, str] = field(default_factory=dict)
    # Battery cameras whose live view is converted to H.264 ({sn: on}), set by the
    # "Convert live view to H.264" switch.
    h264_live: dict[str, bool] = field(default_factory=dict)
    # Slots as each camera last reported them ({sn: [PresetSlot, …]}), read over P2P so
    # only present once the camera has been awake to answer. Empty means "not asked
    # yet", never "no presets" — see presets.py.
    preset_slots: dict[str, list[Any]] = field(default_factory=dict)
    # Each doorbell's stored quick responses as it last listed them ({sn:
    # [QuickResponse, …]}) — see quick_responses.py — and the voice id its select
    # holds, which the Play button sends ({sn: voice_id}).
    quick_responses: dict[str, list[Any]] = field(default_factory=dict)
    selected_quick_response: dict[str, int] = field(default_factory=dict)
    # Each station's alarm lifecycle from the `alarm` push ({sn: {alarmTriggered,
    # alarmPending, alarmType, alarmUser}}) plus its exit countdown (`alarmArming`)
    # from the mode push. Kept here, outside the polled device state, so a
    # coordinator refresh can't clear an alarm that is still sounding.
    station_alarms: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Who last switched each station's mode, from the mode-switch push ({sn:
    # {changed_by, changed_via}}). Outside the polled state for the same reason.
    arming_changes: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The last recordings fetched for playback, newest use last ({path: mp4}). Emptied
    # each time the bridge connects: an updated bridge can make a different file.
    recordings: OrderedDict[str, bytes] = field(default_factory=OrderedDict)
