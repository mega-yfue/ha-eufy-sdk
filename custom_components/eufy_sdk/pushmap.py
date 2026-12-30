"""
How SDK push-event names map onto HA entities (real-time, not the slow poll).

The bridge forwards semantic events (motion / personDetected / doorbellPress / …) from
the SDK's always-on push channel onto the HA bus as `<DOMAIN>_event`. These maps decide
which become auto-off binary_sensors vs. event-entity fires, and gate each on the
device's capabilities so a device only gets entities for events it can emit.
"""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass

# Push events surfaced as auto-off binary_sensors.
# bus event name -> (key, friendly name, device_class, required capability)
PUSH_BINARY_SENSORS: dict[str, tuple[str, str, BinarySensorDeviceClass | None, str]] = {
    "motion": ("motion", "Motion", BinarySensorDeviceClass.MOTION, "motion"),
    "personDetected": (
        "person",
        "Person",
        BinarySensorDeviceClass.OCCUPANCY,
        "person_detection",
    ),
    # HA has no doorbell binary_sensor class; a press also fires the Doorbell event.
    "doorbellPress": ("ringing", "Ringing", None, "doorbell"),
}

# Push events surfaced on a per-device "Detection" event entity. This is a CATCH-ALL: it
# fires on whatever eufy reported — person, pet, vehicle, dog, … — so the Detection
# entity's timeline matches what advanced "Last event". `motion` and `personDetected`
# are ALSO auto-off binary_sensors above (PUSH_BINARY_SENSORS); listing them here too is
# intentional — the binary_sensor is the current on/off state, the event entity is the
# discrete "something was detected" occurrence.
# bus event name -> HA event_type
DETECTION_EVENTS: dict[str, str] = {
    "motion": "motion",
    "personDetected": "person",
    "petDetection": "pet",
    "dogDetected": "dog",
    "vehicleDetected": "vehicle",
    "strangerDetected": "stranger",
    "soundDetected": "sound",
    "cryingDetected": "crying",
    "packageDelivered": "package_delivered",
    "packageTaken": "package_taken",
    "packageStranded": "package_stranded",
}

# The Motion binary_sensor is an UMBRELLA: AI cameras/doorbells classify their motion
# as person/vehicle/pet/… and may never emit a bare "motion", so any of these VISUAL
# detections flips Motion on (and HA's motion.detected trigger with it). Excludes
# sound/crying (audio) and package (a state), which aren't movement.
MOTION_EVENTS: frozenset[str] = frozenset(
    {
        "motion",
        "personDetected",
        "vehicleDetected",
        "petDetection",
        "dogDetected",
        "strangerDetected",
    }
)

# A doorbell press is its own event entity (device_class DOORBELL, firing Home
# Assistant's standard `ring` event type), and also the auto-off "Ringing"
# binary_sensor above for state-based automations.
DOORBELL_EVENT = "doorbellPress"

# A delivered package is a STATE, not a detection: the "Package" binary_sensor latches
# on at delivery (and stays on if eufy reports it stranded) and clears only when the
# package is taken. No auto-off: nothing but a pickup means it is gone.
PACKAGE_PRESENT_EVENTS: frozenset[str] = frozenset(
    {"packageDelivered", "packageStranded"}
)
PACKAGE_CLEARED_EVENT = "packageTaken"

# Capabilities that make a device eligible for a Detection event entity.
DETECTION_CAPABILITIES = frozenset({"motion", "person_detection", "doorbell"})

# Push events that carry a fresh detection thumbnail — the ONLY ones that should
# re-pull the "Last event" image. Everything else the bridge forwards (ptzNotify,
# batteryLevel, armingModeChanged, smartLightState, contactState, streamState, …)
# is telemetry/state with no new thumbnail, so it must never trigger a refetch.
THUMBNAIL_EVENTS: frozenset[str] = frozenset(
    set(PUSH_BINARY_SENSORS) | set(DETECTION_EVENTS) | {DOORBELL_EVENT}
)

# A bridge-side nudge (not a device push): the bridge emits it after it has pulled a
# fresh event cover from local HomeBase storage and the bytes changed, so the image
# entity re-fetches now instead of waiting for the next poll. Local-storage accounts
# have no push thumbnail, so this is what actually advances "Last event" for them.
EVENT_IMAGE_REFRESH = "eventImageUpdated"

# A bridge-side nudge after it kept a new "last screen" (the last picture someone
# watched live, GET /last-screen/<sn>) — refreshes the Last screen image entity.
LAST_SCREEN_REFRESH = "lastScreenUpdated"

# Push carries no "cleared" signal, so a push binary_sensor auto-offs after this delay.
PUSH_AUTO_OFF_SECONDS = 30

# A smart lock reports every lock/unlock on ONE push event (`lockState`, which the
# bridge decodes to a `locked` bool). Its `eventType` says how it happened and
# `nick_name` who — eufy-security-client's LockPushEvent codes. The Lock event entity
# fires these so automations can tell a fingerprint unlock from the app, keypad, ….
LOCK_EVENT = "lockState"
LOCK_LOCKED = "locked"
LOCK_UNLOCKED = "unlocked"
# eventType code -> (HA event_type, method)
LOCK_EVENT_CODES: dict[int, tuple[str, str]] = {
    257: (LOCK_UNLOCKED, "manual"),
    258: (LOCK_UNLOCKED, "automatic"),
    259: (LOCK_UNLOCKED, "password"),
    260: (LOCK_UNLOCKED, "fingerprint"),
    261: (LOCK_UNLOCKED, "app"),
    262: (LOCK_LOCKED, "manual"),
    263: (LOCK_LOCKED, "keypad"),
    264: (LOCK_LOCKED, "app"),
    265: (LOCK_LOCKED, "automatic"),
    266: (LOCK_LOCKED, "password"),
    267: (LOCK_LOCKED, "fingerprint"),
    268: (LOCK_LOCKED, "temporary_password"),
    269: (LOCK_UNLOCKED, "temporary_password"),
}
LOCK_METHODS: tuple[str, ...] = tuple(
    sorted({method for _, method in LOCK_EVENT_CODES.values()})
)


# A smart lock's alarm push (eufy-sdk 0.9.0+; older ones sent it as a bare `lockState`).
# `alarm` names it. This one means the bolt could not extend fully.
LOCK_ALARM_EVENT = "lockAlarm"
LOCK_ALARM_JAMMED = "LOCK_MECHANICAL_ANOMALY"


def decode_lock_event(data: dict) -> tuple[str, str | None, str | None] | None:
    """
    Decode a `lockState` push into (event_type, method, user), or None.

    The method comes from `eventType`; an unknown code falls back to the decoded
    `locked` bool with no method. Anything without either is not a lock report.
    """
    if data.get("event") != LOCK_EVENT:
        return None
    code = data.get("eventType", data.get("event_type"))
    event_type, method = LOCK_EVENT_CODES.get(code, (None, None))
    if event_type is None:
        locked = data.get("locked")
        if not isinstance(locked, bool):
            return None
        event_type = LOCK_LOCKED if locked else LOCK_UNLOCKED
    return event_type, method, data.get("nick_name") or None
