# ha-eufy-sdk

[![HACS](https://img.shields.io/badge/HACS-Custom-41BDF5?logo=home-assistant&logoColor=white)](https://hacs.xyz)
[![Validate](https://github.com/mega-yfue/ha-eufy-sdk/actions/workflows/validate.yml/badge.svg)](https://github.com/mega-yfue/ha-eufy-sdk/actions/workflows/validate.yml)
[![Lint](https://github.com/mega-yfue/ha-eufy-sdk/actions/workflows/lint.yml/badge.svg)](https://github.com/mega-yfue/ha-eufy-sdk/actions/workflows/lint.yml)
[![release](https://img.shields.io/github/v/release/mega-yfue/ha-eufy-sdk?sort=semver)](https://github.com/mega-yfue/ha-eufy-sdk/releases)
[![license](https://img.shields.io/github/license/mega-yfue/ha-eufy-sdk)](./LICENSE)

The Home Assistant integration for eufy — installed via **HACS**. This is the front door: it talks to
the [`ha-eufy-sdk-bridge`](https://github.com/mega-yfue/ha-eufy-sdk-bridge) over WebSocket and turns
every device the bridge reports into HA entities, with live video via the bridge's bundled go2rtc.

- **Config flow**: point it at a bridge URL, or let it auto-discover the add-on via the Supervisor.
- **Entities** are derived from each device's `capabilities` — no per-device Python.
- **Video** uses `stream_source()` → go2rtc → WebRTC, so a camera streams with nothing extra installed.

## Requirements

This integration is a **client**. It does nothing on its own — it needs the
[`ha-eufy-sdk-bridge`](https://github.com/mega-yfue/ha-eufy-sdk-bridge) running and logged into your
eufy account (the bridge is where the eufy login, device list, and video actually live). Set that up
**first**: run it as a Docker container next to Home Assistant, or install the
[add-on](https://github.com/mega-yfue/ha-eufy-sdk-addon). Home Assistant **2026.6.4+**.

## Install

**1. Add the repository to HACS** — one click:

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=mega-yfue&repository=ha-eufy-sdk&category=integration)

Or manually: HACS → **Custom repositories** → add this repo as an *Integration* → **Install**.
Restart Home Assistant when HACS asks.

**2. Add the integration** — **Settings → Devices & Services → Add Integration → eufy-sdk**.
The config flow asks for your bridge's host and port (or auto-discovers the add-on via the
Supervisor). If eufy needs **2FA or a captcha** on first login, the flow walks you through it in the
UI. Once it connects, your devices show up as entities automatically.

## What you get

Entities are built from what each device reports, so you only get what your hardware supports:

- **Cameras & doorbells** — live WebRTC/HLS video (via go2rtc), snapshots, and a "Last event" image.
- **Events** — motion / person / pet / package / doorbell-ring, as HA events + triggers.
- **Doorbell sensors** — a *Ringing* binary sensor (on at a press, clears after 30 s) and a
  *Package* binary sensor (on at delivery, stays on if stranded, off when taken; survives restarts).
- **Lights** — eufy smart lights (on/off, brightness, RGB colour, and colour temperature where the light has separate white LEDs).
- **Sensors** — battery %, signal, and per-device state.
- **Switches, selects & numbers** — e.g. privacy/enabled, night vision, video/recording quality.
- **Camera presets** — on pan/tilt cameras with stored positions, a *Preset* select and a *Go to preset*
  button. Choosing a preset only picks the position; pressing **Go to preset** moves the camera. Save
  positions in the eufy app.
- **Locks** — where the account exposes a supported lock.
- **Dog cameras** — a *Last toss at* time where the camera reports it, and a *Toss treat* button with a
  *Toss distance* select where the bridge lists the `toss` action (the eufy Pet Camera D605). Choosing a
  distance sends nothing; each press of **Toss treat** submits one toss request, never repeated. The
  *Last toss at* time moving afterwards is the camera reporting the toss.
- **Robot vacuums & lawn mowers** — recognised and surfaced as sensors, switches, and buttons.
  There's no dedicated HA vacuum/mower card yet (start/dock live as controls, not a robot entity).

**Anker Solix** (power stations / smart meter) is a **separate account** and is **not** in the public
bridge — it ships only in the bridge's `dev`/beta image. With that build, Solix devices appear as
sensors. The eufyMake 3D printer isn't supported yet.

After a dropped WebSocket, Home Assistant tries to reconnect immediately. If the bridge
refuses the connection, the integration waits up to ten seconds between attempts for
about two minutes, then one minute at a time. Connection attempts can take additional
time. Events sent while disconnected are not replayed.

## Motion needs notifications in the eufy app

Most detections reach Home Assistant through the notification eufy sends to its app. If
notifications are off for a device in the current security mode, its motion never arrives,
even though the eufy app records it. Motion sensors such as the T8910 and T90M0 depend on
this completely.

In the eufy app, edit **each** security mode you use and turn on the push notification for
the device. Turning on the reaction to motion alone isn't enough. You can still silence the
eufy app in your phone's own settings.

For a T8910 on a HomeBase 3 there is an alternative that works with notifications off: the
bridge can read motion from the station's history with `EUFY_MOTION_HISTORY_POLL_MS` (in the
dev add-on, the `motion_history_poll_ms` option). Motion then arrives up to about a minute
late.

## Live view works in the app, but not in a browser

Battery cameras play only over WebRTC, and a browser extension can block that. If live view
works in the Home Assistant app but not in your browser, turn off VPN, ad blocking and privacy
extensions, then open the camera again. With the Proton VPN extension connected, for example,
the video [did not start](https://github.com/mega-yfue/ha-eufy-sdk-bridge/issues/189).

## Detection switches on NVR cameras

On T8E00 and T8P10 cameras connected to a T8N00, the five detection switches keep their
entity IDs and report the current selections. Human detection and face recognition are
separate settings. Incomplete selections or an uncertain recorder binding show as unknown.

The switches are read-only until the SDK can [write the complete rule](https://github.com/mega-yfue/eufy-sdk/issues/828).
On, off and toggle actions raise an error before any command is sent.
Change these settings in the eufy app so the recorder keeps its notification rules.

## Optical views

With a bridge that advertises optical `views`, each view has its own Camera entity,
live source and snapshot selection under the same physical device. The primary
camera keeps its existing identity and name; additional cameras are named **View N**.
This follows the bridge inventory rather than assuming that a particular model has
two lenses. Bridges without this inventory continue to create one camera per device.

This requires the optical-view API in
[bridge PR #164](https://github.com/mega-yfue/ha-eufy-sdk-bridge/pull/164).
The snapshot policy remains shared by the physical camera, and a secondary view
never substitutes the primary view's event image. Its **Stored** snapshot may be
unavailable until the bridge has retained a picture for that view.

## Snapshot policy

The Camera entities expose a per-camera **Snapshot policy** select that controls how
still images are requested from the bridge:

- **Default**: use the bridge's configured snapshot behaviour.
- **Auto**: use the bridge's automatic battery-capability policy.
- **Stored**: use retained or persisted imagery without starting live acquisition.
- **Live**: try live acquisition first, with retained or persisted imagery available
  as fallback.

Default works with the bare snapshot endpoint. Auto, Stored, and Live require a bridge version
containing [request-mode support](https://github.com/mega-yfue/ha-eufy-sdk-bridge/pull/79). Older
bridge versions ignore the `mode` query and therefore use Default behaviour.

## Recordings

**Media → eufy-sdk** has a folder per camera listing the recordings its HomeBase 3 holds for the
current day, newest first, each named by its start time and trigger (Motion or Person). Every camera
is listed; opening one that isn't on a HomeBase 3 says it has no stored recordings. Playing a
recording downloads it from the station through the bridge, which takes a few seconds.

This requires the recordings API in
[bridge PR #231](https://github.com/mega-yfue/ha-eufy-sdk-bridge/pull/231).

## Migrating from `fuatakgun/eufy_security`

Two things that cost real time when moving an existing setup across. Neither is a bug — they are
just not guessable from either side.

**Entity IDs are renamed.** The suffix changes are consistent, so a search-and-replace does most
of the work once you know them:

| Old (`eufy_security`) | New (`eufy_sdk`) |
| --- | --- |
| `binary_sensor.X_person_detected` | `binary_sensor.X_person` |
| `binary_sensor.X_motion_detected` | `binary_sensor.X_motion` |
| `image.X_event_image` | `image.X_last_event` |
| `select.X_guard_mode` | `select.X_arming_mode` |

On a 31-device setup that came to 263 substitutions across 10 files — automations, scripts,
templates, packages and dashboards. Worth knowing: YAML-mode dashboards under `config/lovelace/`
are not in `.storage`, so a sweep that only reads the entity registry will miss them.

**Set mode vs current mode.** `select.X_arming_mode` is the mode the station is *set* to, so
on Schedule it reads `schedule`. The mode it is enforcing right now is `sensor.X_current_mode`,
resolved from the station's timetable in Home Assistant's configured time zone. That has to match
the station's local time: with HA left on UTC, every slot resolves shifted by the offset. On Geo it
reads unknown, because the hub doesn't report which mode presence chose.

**The two integrations keep separate device registries.** The same physical camera gets its own
device entry under each integration, so a migration script that maps old entities to new ones by
`device_id` finds nothing at all. Match devices by **name** instead, then translate the entity
suffixes above.

## Where it fits

| Repo | Role |
| --- | --- |
| [`eufy-sdk`](https://github.com/mega-yfue/eufy-sdk) | the HA-agnostic library |
| [`ha-eufy-sdk-bridge`](https://github.com/mega-yfue/ha-eufy-sdk-bridge) | WS + HTTP + go2rtc daemon (Docker) |
| [`ha-eufy-sdk-addon`](https://github.com/mega-yfue/ha-eufy-sdk-addon) | Home Assistant add-on wrapper |
| **`ha-eufy-sdk`** | **this** — the HACS integration (front door) |

## Contributing

Contributions are welcome — please branch from **`dev`** and open your PR against **`dev`** (not
`main`). See [CONTRIBUTING.md](./CONTRIBUTING.md) for the branch model, CI checks, and how releases
are cut.

### Decoded property readings

With a bridge implementing [decoded readings](https://github.com/mega-yfue/ha-eufy-sdk-bridge/pull/85),
the client uses the SDK's namespaced getter values for mapped properties. For example,
recording quality can arrive as a structured raw configuration while the SDK getter
returns the active tier; the select then shows the tier's label instead of `unknown`.
Entity property identities and the `device.set` write route stay the same. This
addresses one source of unknown settings, not every device or connectivity issue.

Durations declared as decoded kind `seconds` are interpreted as numbers, even
when the stored type is a string. Writable durations appear as Number controls;
read-only durations appear as numeric Sensors. Missing or invalid decoded
durations remain unknown.

The client fetches `device.properties` metadata once per device and reuses it for
setup and later polls. It refetches after a connection change or `ready` event, or
when a device's model, capabilities, or decoded accessor keys change. Metadata
requests are serialized and concurrent callers share cached results. Failed metadata
requests and stale-session responses still fail that coordinator refresh. If a model
change adds or removes entities, reload the integration to rebuild those entities.

During decoded snapshot refreshes, each metadata capability must identify its
accessor and provide a read list; each read must identify both its getter accessor
and flat property name. Malformed or missing decoded metadata discards only that
device's cached metadata and preserves its unchanged raw snapshot; other devices
continue using their decoded readings. A warning is logged once per affected
device until its metadata is repaired or the device is removed. The next ordinary
refresh requests that device's metadata again, without resetting the connection
or scheduling a special retry. Empty read lists and valid unmatched reads are
allowed: metadata and values arrive separately, and getter names can differ from
flat property names. The client does not guess a missing alias or clear unrelated
raw properties. Metadata matching an absent snapshot reading produces unknown.

With valid metadata, decoded readings are authoritative: missing, null, invalid,
or ambiguous mapped readings become unknown even when the raw property contains
a scalar. Raw and decoded scalars need not have the same polarity, units, or
validation. Valid decoded values such as `false` and `0` are preserved. Unrelated raw
properties and write-only settings retain their existing behavior. Older bridges
without `decodedState` continue through the legacy raw-state path. This does not
add a decoded event stream, increase the configured polling frequency, or guarantee
that a snapshot is a fresh physical device confirmation.

## Recognized person in recording

For cameras on an NVR S4 with face recognition: an event entity that fires when the
station has recognized someone in a new recording, also with push notifications off.

1. Set `EUFY_NVR_PERSON_HISTORY=1` on the bridge (the add-on needs an option for it,
   [add-on #102](https://github.com/mega-yfue/ha-eufy-sdk-addon/pull/102)). Every client
   of the bridge can then read the names, so use it on a trusted network.
2. Enable **Recognized person in recording** on each camera you want it for.

The event carries `person_name`, `record_id` and `recorded_at` (UTC), and Home Assistant
keeps them in its history. It is checked every 30 seconds and reports recordings up to
90 seconds old, so it comes after the visit. Recordings from before Home Assistant
started, and faces the station can't match to one named person, are not reported. A push
can report the same visit, so use one of the two per automation. Never use it to unlock
a door.

## Two-way audio

Home Assistant 2026.11 and later can talk through a camera from its live view, over
WebRTC, with the **two-way audio** preview feature turned on in **Settings → System →
Labs**. A camera offers it when the bridge reports that it takes talkback and its live view
reads the bridge's RTSP restream, which carries the talk channel:

- **Mains cameras** that can talk get it without any setting.
- **Battery cameras and doorbells** read the bridge's direct video feed by default, which
  has no talk channel. Turn on **Two-way audio on battery cameras** in the integration
  options to move the ones that can talk to the restream. Their first live view after the
  camera sleeps can then take longer to start.

A camera added after the bridge started gets the talk channel after the bridge's next
restart.

### With the WebRTC Camera card

The [WebRTC Camera](https://github.com/AlexxIT/WebRTC) card can use the bridge's restream too. Ask
for Opus in its address, or the picture plays without the camera's sound: the plain address offers
AAC, which WebRTC cannot play.

```yaml
type: custom:webrtc-camera
url: rtsp://<bridge host>:8554/<camera serial>?video&audio=opus&backchannel=1
media: video,audio,microphone
```

Use port 8564 with the dev add-on. `backchannel=1` adds the talk channel, so leave it and
`microphone` out for a camera that cannot talk. Browsers allow the microphone only over HTTPS.

## Live output resolution

In the integration options, **Live video output resolution** selects **Default output**
or **Full HD (1080p)**. Default preserves the current behavior. Full HD uses only a
matching alternate source explicitly advertised by the bridge; cameras without that
source retain their default output. The options flow reloads the integration.

This selection changes neither camera entity IDs nor the eufy app/recording-quality
settings. It requires bridge and SDK versions that advertise Full-HD output support.
Stored preview images may retain their original dimensions; fresh live output uses
the selected source.
