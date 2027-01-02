"""Camera platform — a live camera per streaming device, via the bridge's go2rtc."""

from __future__ import annotations

from dataclasses import replace
from http import HTTPStatus
from typing import TYPE_CHECKING

from homeassistant.components.camera import Camera, CameraEntityFeature, StreamType

try:
    from homeassistant.components.camera import CameraEntityCapabilities
except ImportError:  # Home Assistant before 2026.11 has no two-way audio
    CameraEntityCapabilities = None
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    ATTRIBUTION,
    CONF_BATTERY_TWO_WAY_AUDIO,
    CONF_GO2RTC_RTSP_PORT,
    CONF_HOST,
    CONF_LIVE_OUTPUT_RESOLUTION,
    CONF_PORT,
    DEFAULT_GO2RTC_RTSP_PORT,
    DOMAIN,
)
from .entity import can_talk, device_offline
from .preload import async_check_preload, on_battery_power
from .snapshot_policy import snapshot_url

if TYPE_CHECKING:
    from typing import Any

    from homeassistant.components.camera import CameraCapabilities
    from homeassistant.components.stream import Stream
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .coordinator import EufySdkDataUpdateCoordinator
    from .data import EufySdkConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,  # noqa: ARG001
    entry: EufySdkConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create cameras for the bridge's advertised optical views or legacy stream."""
    coordinator = entry.runtime_data.coordinator
    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]
    rtsp_port = int(entry.data.get(CONF_GO2RTC_RTSP_PORT, DEFAULT_GO2RTC_RTSP_PORT))
    async_add_entities(
        EufySdkCamera(
            coordinator,
            sn,
            host,
            port,
            rtsp_port,
            view=view,
            output_resolution=entry.options.get(CONF_LIVE_OUTPUT_RESOLUTION),
            battery_two_way_audio=entry.options.get(CONF_BATTERY_TWO_WAY_AUDIO, False),
        )
        for sn, dev in coordinator.data.items()
        if dev.get("stream")
        for view in dev.get("views", [None])
    )


H264_DEFAULT_WIDTH = 1280
H264_DEFAULT_MAXRATE_KBPS = 1500


def _h264_source(feed: str, transcode: object) -> str:
    """
    Return ``feed`` converted to H.264, as an ``ffmpeg:`` source for go2rtc.

    ``transcode`` is the summary's ``transcodeH264`` ({width, maxrateKbps}) where the
    bridge lists the camera, so the feed is converted the way the bridge converts its
    restream: scaled to ``width`` (``None`` keeps the camera's size) with
    ``maxrateKbps`` as the bitrate cap and a buffer of two thirds of it. Where the
    bridge lists nothing, the bridge's own defaults apply (1280 wide, 1500 kbit/s).
    """
    settings = transcode if isinstance(transcode, dict) else {}
    source = f"ffmpeg:{feed}#video=h264"
    width = settings.get("width", H264_DEFAULT_WIDTH)
    if isinstance(width, int) and width > 0:
        source += f"#width={width}#height=-2"
    rate = settings.get("maxrateKbps", H264_DEFAULT_MAXRATE_KBPS)
    if isinstance(rate, int) and rate > 0:
        source += f"#raw=-maxrate {rate}k -bufsize {round(rate * 2 / 3)}k"
    return source


def h264_live_default(record: dict | None) -> bool:
    """Whether a camera's live view starts converted: the bridge lists it."""
    return isinstance((record or {}).get("transcodeH264"), dict)


class EufySdkCamera(CoordinatorEntity["EufySdkDataUpdateCoordinator"], Camera):
    """A camera via the bridge: live via go2rtc RTSP, stills via snapshot."""

    _attr_has_entity_name = True
    _attr_name = None  # the device name is the camera name
    _attr_attribution = ATTRIBUTION
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(  # noqa: PLR0913 - retain the existing address arguments and add view selection
        self,
        coordinator: EufySdkDataUpdateCoordinator,
        sn: str,
        host: str,
        port: int,
        rtsp_port: int,
        *,
        view: dict[str, Any] | None = None,
        output_resolution: str | None = None,
        battery_two_way_audio: bool = False,
    ) -> None:
        """Bind to a device serial + the bridge address."""
        CoordinatorEntity.__init__(self, coordinator)
        Camera.__init__(self)
        self._sn = sn
        self._host = host
        self._port = port
        self._rtsp_port = rtsp_port
        self._view = view["view"] if view else 0
        self._battery_two_way_audio = battery_two_way_audio
        source = (
            next(
                (
                    output
                    for output in view.get("outputs", [])
                    if output.get("outputResolution") == output_resolution
                ),
                view,
            )
            if view
            else None
        )
        self._stream_id = source["id"] if source else sn
        # A view with no stream path must keep its own index. The device path
        # has no view query, so it is only the fallback for the primary view.
        viewed = f"/stream/{sn}?view={self._view}"
        self._stream_path = (
            (source or {}).get("stream")
            or (viewed if self._view else coordinator.data.get(sn, {}).get("stream"))
            or f"/stream/{sn}"
        )
        self._snapshot_path = source["snapshot"] if source else None
        self._attr_unique_id = (
            f"{sn}_camera" if self._view == 0 else f"{sn}_camera_view_{self._view}"
        )
        if self._view != 0:
            self._attr_name = f"View {self._view}"
        dev = coordinator.data.get(sn, {})
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, sn)},
            name=dev.get("name") or sn,  # the user's device name (e.g. "Dining room")
            manufacturer="eufy",
            model=dev.get("model") or dev.get("codec"),  # the model code, not the codec
            serial_number=sn,
        )

    async def async_added_to_hass(self) -> None:
        """Flag stream preloading on a battery camera once the entity is registered."""
        await super().async_added_to_hass()
        await async_check_preload(
            self.hass, self.entity_id, self._sn, self.coordinator.data.get(self._sn)
        )

    @property
    def available(self) -> bool:
        """Available while the bridge still reports this camera and it isn't offline."""
        return (
            super().available
            and self._sn in self.coordinator.data
            and not device_offline(self.coordinator.data.get(self._sn))
            and (
                self._view == 0
                or any(
                    view["view"] == self._view
                    for view in self.coordinator.data[self._sn].get("views", [])
                )
            )
        )

    def _restream_audio(self) -> bool:
        """
        Return whether this optic's RTSP restream carries audio and answers at once.

        A view that carries ``restreamAudio`` decides for itself, so a secondary
        optic is not stuck with the primary's answer. View 0, and a camera with
        no view list, uses the device field. A missing field keeps the direct feed.
        """
        device = self.coordinator.data.get(self._sn) or {}
        views = device.get("views") or []
        match = next(
            (item for item in views if item.get("view") == self._view),
            None,
        )
        if match is not None and "restreamAudio" in match:
            return match["restreamAudio"] is True
        if self._view == 0:
            return device.get("restreamAudio") is True
        return False

    def _talk_backchannel(self) -> bool:
        """
        Return whether this camera's RTSP restream carries the talk backchannel.

        The bridge adds it to the primary view's own stream (named by the serial) of a
        camera that takes talkback (``can_talk``); another view or output has none.
        """
        device = self.coordinator.data.get(self._sn) or {}
        return can_talk(device) and self._stream_id == self._sn

    def _reads_restream(self) -> bool:
        """
        Return whether live view reads the bridge's RTSP restream (see stream_source).

        A battery camera reads it when its restream carries live audio, or, with the
        two-way audio option on, when it carries the talk backchannel.
        """
        if not on_battery_power(self.coordinator.data.get(self._sn)):
            return True
        return self._restream_audio() or (
            self._battery_two_way_audio and self._talk_backchannel()
        )

    def _two_way_audio(self) -> bool:
        """Return whether the camera can take audio back: a backchannel it reads."""
        return self._talk_backchannel() and self._reads_restream()

    if CameraEntityCapabilities is not None:

        @property
        def camera_entity_capabilities(self) -> CameraEntityCapabilities:
            """Declare two-way audio where the restream carries the talk backchannel."""
            return CameraEntityCapabilities(two_way_audio=self._two_way_audio())

    @property
    def camera_capabilities(self) -> CameraCapabilities:
        """
        Offer a battery camera's live view over WebRTC only, where that is available.

        HLS needs the stream worker, which async_create_stream refuses for a battery
        camera. A browser whose WebRTC failed then showed that refusal as the error.
        """
        capabilities = super().camera_capabilities
        types = capabilities.frontend_stream_types
        if StreamType.WEB_RTC not in types or not on_battery_power(
            self.coordinator.data.get(self._sn)
        ):
            return capabilities
        return replace(capabilities, frontend_stream_types=types - {StreamType.HLS})

    async def stream_source(self) -> str:
        """
        Return the source Home Assistant reads live video from.

        A mains camera uses the bridge's go2rtc RTSP restream, which Home Assistant's
        stream worker (HLS, camera.record) can open as well as its go2rtc.

        A battery camera skips the stream worker (see async_create_stream), so only
        Home Assistant's go2rtc reads its source. It uses the same RTSP restream when
        the bridge says this optic's restream carries live audio and will answer
        DESCRIBE immediately (``restreamAudio``). Otherwise it reads the bridge's
        ``/stream`` feed directly. go2rtc reads raw H.264 and H.265 natively and
        waits for that response as long as the bridge takes, so there is no RTSP
        DESCRIBE deadline to miss while the camera wakes (ha-eufy-sdk#153). A bridge
        that does not send the field keeps that direct feed.

        That feed carries the camera's own codec. With the camera's "Convert live view
        to H.264" switch on (on by default where the bridge lists it in TRANSCODE_H264),
        go2rtc converts it to H.264, so browsers that cannot decode H.265 play it too
        (ha-eufy-sdk#170). The restream is converted by the bridge already.

        With the two-way audio option on, a battery camera that can talk reads the
        restream too, since only the restream carries the talk backchannel; its first
        live view then waits on the restream like a mains camera's. A camera that offers
        two-way audio asks for the restream with ``?backchannel=1``: the bridge's go2rtc
        adds the talk track only to a request that names it.
        """
        record = self.coordinator.data.get(self._sn)
        if not self._reads_restream():
            feed = f"http://{self._host}:{self._port}{self._stream_path}"
            if not self._h264_live(record):
                return feed
            return _h264_source(feed, (record or {}).get("transcodeH264"))
        url = f"rtsp://{self._host}:{self._rtsp_port}/{self._stream_id}"
        return f"{url}?backchannel=1" if self._two_way_audio() else url

    def _h264_live(self, record: dict | None) -> bool:
        """Return the switch's choice for this camera, else the bridge's listing."""
        chosen = getattr(
            self.coordinator.config_entry.runtime_data, "h264_live", {}
        ).get(self._sn)
        return chosen if isinstance(chosen, bool) else h264_live_default(record)

    async def async_create_stream(self) -> Stream | None:
        """
        Skip Home Assistant's stream worker for a battery camera.

        That worker retries a failed or closed source forever, and every retry makes
        the bridge wake the camera over P2P. A battery camera was drained flat that way
        after one live view (ha-eufy-sdk#83). Live view then runs through Home
        Assistant's go2rtc (WebRTC) on the source from stream_source, so there is no
        HLS fallback and no camera.record for battery cameras.
        """
        if on_battery_power(self.coordinator.data.get(self._sn)):
            return None
        return await super().async_create_stream()

    async def async_camera_image(
        self,
        width: int | None = None,  # noqa: ARG002
        height: int | None = None,  # noqa: ARG002
    ) -> bytes | None:
        """Return a still from the bridge's /snapshot endpoint."""
        session = async_get_clientsession(self.hass)
        url = snapshot_url(
            self._host,
            self._port,
            self._sn,
            self.coordinator.config_entry.runtime_data.snapshot_policy.get(self._sn),
            snapshot_path=self._snapshot_path,
        )
        try:
            async with session.get(url, timeout=20) as resp:
                if resp.status == HTTPStatus.OK:
                    return await resp.read()
        except (TimeoutError, OSError):
            return None
        return None
