"""
Media source — a HomeBase 3 camera's stored recordings in the Media panel.

The bridge lists a camera's recordings for the station's current day at
`/recordings/<sn>` and downloads one by name as an mp4 at
`/recording/<sn>/<name>.mp4`. The bridge listens on an address the browser can't
reach, so playback goes through an authenticated view here that fetches the mp4
from the bridge; the media source answers that view's path and Home Assistant
signs it for the player.
"""

from __future__ import annotations

import asyncio
import logging
import re
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import web
from homeassistant.components.media_player import BrowseError, MediaClass, MediaType
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.http import HomeAssistantView
from homeassistant.util import dt as dt_util

from .const import CONF_HOST, CONF_PORT, DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .data import EufySdkConfigEntry

_LOGGER = logging.getLogger(__name__)

MIME_TYPE = "video/mp4"
# The cipher id is part of the path, not a query: Home Assistant doesn't sign a
# media URL that carries a query string, and an unsigned URL can't play.
RECORDING_URL = "/api/eufy_sdk/recording/{entry_id}/{sn}/{cipher}/{name}.mp4"
# A recording's name is the station-local `yyyyMMddHHmmss` stamp it is stored under.
STAMP = re.compile(r"\d{14}")
# HomeBase 3 `trigger_type` values.
TRIGGERS = {2: "Motion", 4: "Person"}

LIST_TIMEOUT = aiohttp.ClientTimeout(total=30)
# A download runs over P2P and is muxed by the bridge before it answers.
DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=90)
# Recordings kept per bridge for answering ranges; each is a few MB.
KEPT_RECORDINGS = 4
# A single byte range whose first byte is after its last.
INVERTED_RANGE = re.compile(r"bytes=(\d+)-(\d+)")


async def async_get_media_source(hass: HomeAssistant) -> EufySdkMediaSource:
    """Set up the recordings media source and the view that plays them."""
    hass.http.register_view(EufySdkRecordingView(hass))
    return EufySdkMediaSource(hass)


def _loaded_entry(hass: HomeAssistant, entry_id: str) -> EufySdkConfigEntry | None:
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        return None
    if entry.state is not ConfigEntryState.LOADED:
        return None
    return entry


def _cameras(entry: EufySdkConfigEntry) -> dict[str, dict[str, Any]]:
    """Every device of the entry with live video; recordings are per camera."""
    data = entry.runtime_data.coordinator.data or {}
    return {sn: dev for sn, dev in data.items() if dev.get("stream")}


def _bridge_url(entry: EufySdkConfigEntry, path: str) -> str:
    return f"http://{entry.data[CONF_HOST]}:{entry.data[CONF_PORT]}{path}"


def _title(recording: dict[str, Any]) -> str:
    """Name a recording by its local start time and trigger ("3:04:41 PM · Person")."""
    start = dt_util.parse_datetime(recording.get("start") or "")
    label = (
        dt_util.as_local(start).strftime("%I:%M:%S %p").lstrip("0")
        if start
        else recording["name"]
    )
    trigger = TRIGGERS.get(recording.get("trigger"))
    return f"{label} · {trigger}" if trigger else label


class EufySdkMediaSource(MediaSource):
    """Each camera's recordings for today, from the station through the bridge."""

    name = "eufy-sdk"

    def __init__(self, hass: HomeAssistant) -> None:
        """Bind to Home Assistant."""
        super().__init__(DOMAIN)
        self.hass = hass

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        """Answer a recording's path on the view; Home Assistant signs it."""
        parts = (item.identifier or "").split("/")
        if len(parts) != 4:  # noqa: PLR2004 - entry, camera, cipher, name
            msg = f"Unknown recording: {item.identifier}"
            raise Unresolvable(msg)
        entry_id, sn, cipher, name = parts
        if not (STAMP.fullmatch(name) and cipher.isdigit()):
            msg = f"Unknown recording: {item.identifier}"
            raise Unresolvable(msg)
        entry = _loaded_entry(self.hass, entry_id)
        if entry is None or sn not in _cameras(entry):
            msg = "The camera's bridge isn't loaded"
            raise Unresolvable(msg)
        url = RECORDING_URL.format(entry_id=entry_id, sn=sn, cipher=cipher, name=name)
        return PlayMedia(url, MIME_TYPE)

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        """Browse the cameras, or one camera's recordings."""
        if not item.identifier:
            return self._browse_root()
        parts = item.identifier.split("/")
        if len(parts) != 2:  # noqa: PLR2004 - entry, camera
            msg = f"Unknown item: {item.identifier}"
            raise BrowseError(msg)
        return await self._browse_camera(*parts)

    def _browse_root(self) -> BrowseMediaSource:
        """
        List every camera of every loaded bridge, without asking the bridge.

        Only the station knows whether it holds a camera's recordings, so a camera
        on another station is listed too and says so when opened.
        """
        cameras = [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"{entry.entry_id}/{sn}",
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.VIDEO,
                title=dev.get("name") or sn,
                can_play=False,
                can_expand=True,
                children_media_class=MediaClass.VIDEO,
            )
            for entry in self.hass.config_entries.async_loaded_entries(DOMAIN)
            for sn, dev in _cameras(entry).items()
        ]
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=None,
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.VIDEO,
            title=self.name,
            can_play=False,
            can_expand=True,
            children=sorted(cameras, key=lambda camera: camera.title),
            children_media_class=MediaClass.DIRECTORY,
        )

    async def _browse_camera(self, entry_id: str, sn: str) -> BrowseMediaSource:
        """List a camera's recordings for the station's current day, newest first."""
        entry = _loaded_entry(self.hass, entry_id)
        camera = _cameras(entry).get(sn) if entry else None
        if entry is None or camera is None:
            msg = "The camera's bridge isn't loaded"
            raise BrowseError(msg)
        title = camera.get("name") or sn
        recordings = [
            rec
            for rec in await self._list_recordings(entry, sn, title)
            if isinstance(rec, dict)
            and STAMP.fullmatch(str(rec.get("name")))
            and str(rec.get("cipherId") or 0).isdigit()
        ]
        recordings.sort(key=lambda rec: rec["name"], reverse=True)
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"{entry_id}/{sn}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.VIDEO,
            title=title,
            can_play=False,
            can_expand=True,
            children=[
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=(
                        f"{entry_id}/{sn}/{int(rec.get('cipherId') or 0)}/{rec['name']}"
                    ),
                    media_class=MediaClass.VIDEO,
                    media_content_type=MIME_TYPE,
                    title=_title(rec),
                    can_play=True,
                    can_expand=False,
                )
                for rec in recordings
            ],
            children_media_class=MediaClass.VIDEO,
        )

    async def _list_recordings(
        self, entry: EufySdkConfigEntry, sn: str, title: str
    ) -> list[Any]:
        """GET the bridge's list for one camera; any failure is a BrowseError."""
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                _bridge_url(entry, f"/recordings/{sn}"), timeout=LIST_TIMEOUT
            ) as resp:
                if resp.status == HTTPStatus.NOT_FOUND:
                    msg = f"{title} has no recordings stored on a HomeBase 3"
                    raise BrowseError(msg)
                if resp.status != HTTPStatus.OK:
                    msg = (
                        f"The bridge couldn't read {title}'s recordings "
                        f"(HTTP {resp.status})"
                    )
                    raise BrowseError(msg)
                body = await resp.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            msg = f"Couldn't reach the eufy-sdk bridge: {err}"
            raise BrowseError(msg) from err
        recordings = body.get("recordings") if isinstance(body, dict) else None
        if not isinstance(recordings, list):
            msg = f"The bridge answered {title}'s recordings without a list"
            raise BrowseError(msg)
        return recordings


class EufySdkRecordingView(HomeAssistantView):
    """
    Play one recording: fetch its mp4 from the bridge and answer it here.

    The bridge answers the whole file at once and doesn't take a Range header,
    while Safari won't play a video it can't request in ranges. So the last few
    recordings fetched are kept until the bridge reconnects, and ranges are answered
    from them. Requests for a recording still downloading wait on that download, and
    each bridge runs one download at a time, since every download wakes the station's
    P2P session.
    """

    url = RECORDING_URL
    name = "api:eufy_sdk:recording"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        """Bind to Home Assistant."""
        self.hass = hass
        self._pending: dict[str, asyncio.Task[bytes | web.Response]] = {}
        self._bridges: dict[str, asyncio.Semaphore] = {}

    async def get(
        self,
        request: web.Request,
        entry_id: str,
        sn: str,
        cipher: str,
        name: str,
    ) -> web.Response:
        """Answer the recording, or the part of it the player asked for."""
        if not (STAMP.fullmatch(name) and cipher.isdigit()):
            return web.Response(status=HTTPStatus.BAD_REQUEST)
        entry = _loaded_entry(self.hass, entry_id)
        if entry is None or sn not in _cameras(entry):
            return web.Response(status=HTTPStatus.NOT_FOUND)
        body = await self._recording(entry, sn, cipher, name)
        if isinstance(body, web.Response):
            return body
        return _answer(request, body)

    # HEAD answers the same headers; aiohttp leaves the body out.
    head = get

    async def _recording(
        self, entry: EufySdkConfigEntry, sn: str, cipher: str, name: str
    ) -> bytes | web.Response:
        """Answer a kept recording, or wait on its download, starting one if needed."""
        key = f"{entry.entry_id}/{sn}/{cipher}/{name}"
        kept = entry.runtime_data.recordings
        if key in kept:
            kept.move_to_end(key)
            return kept[key]
        task = self._pending.get(key)
        if task is None:
            # Its own task, so a player that leaves doesn't cancel it for the others.
            task = self.hass.async_create_background_task(
                self._fetch(entry, sn, cipher, name, key), f"eufy_sdk recording {key}"
            )
            self._pending[key] = task
            task.add_done_callback(lambda _: self._pending.pop(key, None))
        return await asyncio.shield(task)

    async def _fetch(
        self, entry: EufySdkConfigEntry, sn: str, cipher: str, name: str, key: str
    ) -> bytes | web.Response:
        """Download one recording, one at a time per bridge, and keep it."""
        bridge = self._bridges.setdefault(entry.entry_id, asyncio.Semaphore())
        async with bridge:
            body = await self._download(entry, sn, cipher, name)
        if isinstance(body, bytes):
            kept = entry.runtime_data.recordings
            kept[key] = body
            while len(kept) > KEPT_RECORDINGS:
                kept.popitem(last=False)
        return body

    async def _download(
        self, entry: EufySdkConfigEntry, sn: str, cipher: str, name: str
    ) -> bytes | web.Response:
        """Download the mp4, or answer the error: 404 if gone, else 502."""
        session = async_get_clientsession(self.hass)
        url = _bridge_url(entry, f"/recording/{sn}/{name}.mp4?cipher={cipher}")
        try:
            async with session.get(url, timeout=DOWNLOAD_TIMEOUT) as resp:
                if resp.status == HTTPStatus.NOT_FOUND:
                    return web.Response(status=HTTPStatus.NOT_FOUND)
                if resp.status != HTTPStatus.OK:
                    _LOGGER.warning(
                        "The bridge couldn't download recording %s of %s (HTTP %s)",
                        name,
                        sn,
                        resp.status,
                    )
                    return web.Response(status=HTTPStatus.BAD_GATEWAY)
                return await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            _LOGGER.warning(
                "Couldn't download recording %s of %s from the bridge: %s",
                name,
                sn,
                err,
            )
            return web.Response(status=HTTPStatus.BAD_GATEWAY)


def _answer(request: web.Request, body: bytes) -> web.Response:
    """Answer the whole mp4, or the byte range the request names."""
    headers = {"Accept-Ranges": "bytes"}
    try:
        wanted = request.http_range
    except ValueError:
        inverted = INVERTED_RANGE.fullmatch(request.headers.get("Range", ""))
        if inverted and int(inverted[1]) > int(inverted[2]):
            return web.Response(
                status=HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
                headers={"Content-Range": f"bytes */{len(body)}"},
            )
        wanted = slice(None)  # any other malformed Range may be ignored (RFC 9110 14.2)
    if wanted.start is None and wanted.stop is None:
        return web.Response(body=body, content_type=MIME_TYPE, headers=headers)
    start, stop, _ = wanted.indices(len(body))
    if start >= stop:
        return web.Response(
            status=HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
            headers={"Content-Range": f"bytes */{len(body)}"},
        )
    headers["Content-Range"] = f"bytes {start}-{stop - 1}/{len(body)}"
    return web.Response(
        status=HTTPStatus.PARTIAL_CONTENT,
        body=body[start:stop],
        content_type=MIME_TYPE,
        headers=headers,
    )
