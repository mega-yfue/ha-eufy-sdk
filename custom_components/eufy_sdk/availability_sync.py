"""Realtime synchronization for a device coming online or going offline."""

from __future__ import annotations

from typing import Any


def apply_availability_event(coordinator: Any, event: dict[str, Any]) -> bool:
    """
    Apply a bridge availabilityChanged event to the coordinator.

    The bridge sends it right before the event that brought a silent device back, so
    a doorbell press finds its entities available instead of waiting for the next poll.
    It always carries `p2pReachable`. An `availability` or `lastSeenMs` it leaves out is
    one the bridge has no newer value for, so the known one stays.
    """
    serial = event.get("deviceSn")
    if (
        event.get("event") != "availabilityChanged"
        or not serial
        or serial not in (coordinator.data or {})
    ):
        return False

    device = coordinator.data[serial]
    for fact in ("p2pReachable", "availability", "lastSeenMs"):
        if fact in event:
            device[fact] = event[fact]
    coordinator.async_update_listeners()
    return True
