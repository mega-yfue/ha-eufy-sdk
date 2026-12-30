# ruff: noqa: D100, D101, D102, D107, INP001, PT009, PT027

import asyncio
import socket
import unittest
import zoneinfo
from collections import OrderedDict
from http import HTTPStatus
from types import SimpleNamespace
from unittest.mock import Mock, patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer, make_mocked_request
from homeassistant.components.media_player import BrowseError
from homeassistant.components.media_source import MediaSourceItem, Unresolvable
from homeassistant.config_entries import ConfigEntryState
from homeassistant.util import dt as dt_util

from custom_components.eufy_sdk import media_source
from custom_components.eufy_sdk.const import DOMAIN

CAM = "T8000P0000000001"
DOORBELL = "T8000P0000000002"
SENSOR = "T8900P0000000003"
OTHER_CAM = "T8000P0000000004"
MP4 = b"\x00\x00\x00\x18ftypmp42" + bytes(range(200))

# The bridge's list for CAM, deliberately not newest first, with a row a newer
# bridge might add that isn't a recording.
RECORDINGS = [
    {
        "name": "20260101010500",
        "cipherId": 0,
        "start": "2026-01-01T17:05:00.000Z",
        "trigger": 2,
    },
    {
        "name": "20260101020041",
        "cipherId": 0,
        "start": "2026-01-01T18:00:41.000Z",
        "trigger": 4,
    },
    {"name": "not-a-stamp", "cipherId": 0, "start": "2026-01-01T19:00:00.000Z"},
    {
        "name": "20260101003000",
        "cipherId": 3,
        "start": "2026-01-01T08:30:00.000Z",
        "trigger": 9,
    },
    {"name": "20260101004000", "cipherId": "x", "start": "2026-01-01T08:40:00.000Z"},
]


class FakeBridge:
    """The bridge's recording routes, answering what each test sets."""

    def __init__(self) -> None:
        self.list_status = HTTPStatus.OK
        self.mp4_status = HTTPStatus.OK
        self.requests: list[str] = []
        # A camera's downloads wait here until the test lets them finish.
        self.gates: dict[str, asyncio.Event] = {}
        self.downloading = asyncio.Event()
        app = web.Application()
        app.router.add_get("/recordings/{sn}", self._list)
        app.router.add_get("/recording/{sn}/{name}", self._mp4)
        self.server = TestServer(app)

    async def _list(self, request: web.Request) -> web.Response:
        self.requests.append(str(request.rel_url))
        if self.list_status != HTTPStatus.OK:
            return web.json_response({"error": "nope"}, status=self.list_status)
        return web.json_response({"recordings": RECORDINGS})

    async def _mp4(self, request: web.Request) -> web.Response:
        self.requests.append(str(request.rel_url))
        self.downloading.set()
        gate = self.gates.get(request.match_info["sn"])
        if gate:
            await gate.wait()
        if self.mp4_status != HTTPStatus.OK:
            return web.json_response(
                {"error": "nope", "reason": "no-data"}, status=self.mp4_status
            )
        return web.Response(body=MP4, content_type="video/mp4")


def _entry(entry_id: str, port: int, devices: dict) -> SimpleNamespace:
    return SimpleNamespace(
        entry_id=entry_id,
        domain=DOMAIN,
        state=ConfigEntryState.LOADED,
        data={"host": "127.0.0.1", "port": port},
        runtime_data=SimpleNamespace(
            coordinator=SimpleNamespace(data=devices), recordings=OrderedDict()
        ),
    )


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class MediaSourceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.bridge = FakeBridge()
        await self.bridge.server.start_server()
        self.session = aiohttp.ClientSession()
        patcher = patch.object(
            media_source, "async_get_clientsession", return_value=self.session
        )
        patcher.start()
        self.addAsyncCleanup(self.session.close)
        self.addAsyncCleanup(self.bridge.server.close)
        self.addCleanup(patcher.stop)

        zone = dt_util.get_default_time_zone()
        dt_util.set_default_time_zone(zoneinfo.ZoneInfo("America/Los_Angeles"))
        self.addCleanup(dt_util.set_default_time_zone, zone)

        port = self.bridge.server.port
        self.entry = _entry(
            "entry_a",
            port,
            {
                CAM: {"sn": CAM, "name": "Garden", "stream": f"/stream/{CAM}"},
                SENSOR: {"sn": SENSOR, "name": "Front door sensor"},
            },
        )
        self.other = _entry(
            "entry_b",
            port,
            {OTHER_CAM: {"sn": OTHER_CAM, "name": "Driveway", "stream": "/s"}},
        )
        entries = {e.entry_id: e for e in (self.entry, self.other)}
        self.hass = Mock()
        tasks = self.hass.async_create_background_task
        tasks.side_effect = lambda coro, _name, **_kw: asyncio.ensure_future(coro)
        self.hass.config_entries.async_get_entry.side_effect = entries.get
        self.hass.config_entries.async_loaded_entries.return_value = list(
            entries.values()
        )
        self.source = await media_source.async_get_media_source(self.hass)
        self.view = self.hass.http.register_view.call_args.args[0]

    def _item(self, identifier: str | None) -> MediaSourceItem:
        return MediaSourceItem(self.hass, DOMAIN, identifier or "", None)

    async def _get(
        self, path: str, headers: dict | None = None, method: str = "GET"
    ) -> web.Response:
        """Route `path` as Home Assistant registers the view, then call it."""
        app = web.Application()
        app.router.add_route(method, self.view.url, lambda _: web.Response())
        request = make_mocked_request(method, path, headers=headers or {}, app=app)
        match = await app.router.resolve(request)
        handler = self.view.get if method == "GET" else self.view.head
        return await handler(request, **match)

    async def test_root_lists_cameras_of_every_bridge_without_asking_one(self) -> None:
        root = await self.source.async_browse_media(self._item(None))
        self.assertEqual(
            [(child.title, child.identifier) for child in root.children],
            [("Driveway", f"entry_b/{OTHER_CAM}"), ("Garden", f"entry_a/{CAM}")],
        )
        self.assertTrue(all(child.can_expand for child in root.children))
        self.assertEqual(self.bridge.requests, [])

    async def test_camera_lists_todays_recordings_newest_first(self) -> None:
        folder = await self.source.async_browse_media(self._item(f"entry_a/{CAM}"))
        self.assertEqual(self.bridge.requests, [f"/recordings/{CAM}"])
        self.assertEqual(folder.title, "Garden")
        self.assertEqual(
            [(child.title, child.identifier) for child in folder.children],
            [
                ("10:00:41 AM · Person", f"entry_a/{CAM}/0/20260101020041"),
                ("9:05:00 AM · Motion", f"entry_a/{CAM}/0/20260101010500"),
                ("12:30:00 AM", f"entry_a/{CAM}/3/20260101003000"),
            ],
        )
        self.assertTrue(all(child.can_play for child in folder.children))
        self.assertEqual(
            {child.media_content_type for child in folder.children}, {"video/mp4"}
        )

    async def test_resolve_answers_the_views_path_without_a_query(self) -> None:
        played = await self.source.async_resolve_media(
            self._item(f"entry_a/{CAM}/3/20260101003000")
        )
        self.assertEqual(
            played.url, f"/api/eufy_sdk/recording/entry_a/{CAM}/3/20260101003000.mp4"
        )
        self.assertEqual(played.mime_type, "video/mp4")
        self.assertTrue(self.view.requires_auth)

    async def test_resolve_refuses_unknown_items(self) -> None:
        for identifier in (
            f"entry_a/{CAM}/0/../../x",
            f"entry_a/{CAM}/0/2026",
            f"entry_a/{SENSOR}/0/20260101003000",
            f"gone/{CAM}/0/20260101003000",
            f"entry_a/{CAM}",
        ):
            with (
                self.subTest(identifier=identifier),
                self.assertRaises(Unresolvable),
            ):
                await self.source.async_resolve_media(self._item(identifier))

    async def test_browse_errors_are_browse_errors(self) -> None:
        cases = [
            (404, "no recordings stored on a HomeBase 3"),
            (502, "couldn't read Garden's recordings (HTTP 502)"),
        ]
        for status, message in cases:
            self.bridge.list_status = status
            with self.subTest(status=status), self.assertRaises(BrowseError) as err:
                await self.source.async_browse_media(self._item(f"entry_a/{CAM}"))
            self.assertIn(message, str(err.exception))

    async def test_unreachable_bridge_or_unknown_camera_is_a_browse_error(
        self,
    ) -> None:
        self.entry.data["port"] = _closed_port()
        for identifier in (f"entry_a/{CAM}", f"entry_a/{SENSOR}", f"gone/{CAM}"):
            with self.subTest(identifier=identifier), self.assertRaises(BrowseError):
                await self.source.async_browse_media(self._item(identifier))

    async def test_view_answers_the_bridges_mp4(self) -> None:
        resp = await self._get(
            f"/api/eufy_sdk/recording/entry_a/{CAM}/3/20260101003000.mp4"
        )
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.content_type, "video/mp4")
        self.assertEqual(resp.body, MP4)
        self.assertEqual(
            self.bridge.requests, [f"/recording/{CAM}/20260101003000.mp4?cipher=3"]
        )

    async def test_view_answers_ranges_from_one_download(self) -> None:
        path = f"/api/eufy_sdk/recording/entry_a/{CAM}/0/20260101003000.mp4"
        first = await self._get(path, {"Range": "bytes=0-1"})
        rest = await self._get(path, {"Range": "bytes=2-"})
        self.assertEqual((first.status, first.body), (206, MP4[:2]))
        self.assertEqual(first.headers["Content-Range"], f"bytes 0-1/{len(MP4)}")
        self.assertEqual((rest.status, rest.body), (206, MP4[2:]))
        self.assertEqual(len(self.bridge.requests), 1)
        past = await self._get(path, {"Range": f"bytes={len(MP4)}-"})
        self.assertEqual(past.status, 416)
        inverted = await self._get(path, {"Range": "bytes=10-5"})
        self.assertEqual(inverted.status, 416)
        self.assertEqual(inverted.headers["Content-Range"], f"bytes */{len(MP4)}")
        several = await self._get(path, {"Range": "bytes=0-1,4-5"})
        self.assertEqual((several.status, several.body), (200, MP4))

    async def test_view_answers_head_with_the_gets_headers(self) -> None:
        path = f"/api/eufy_sdk/recording/entry_a/{CAM}/0/20260101003000.mp4"
        resp = await self._get(path, method="HEAD")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["Accept-Ranges"], "bytes")
        self.assertEqual(resp.content_type, "video/mp4")
        self.assertEqual(resp.content_length, len(MP4))

    async def test_one_slow_camera_doesnt_hold_up_another(self) -> None:
        gate = self.bridge.gates[CAM] = asyncio.Event()
        slow = asyncio.ensure_future(
            self._get(f"/api/eufy_sdk/recording/entry_a/{CAM}/0/20260101003000.mp4")
        )
        same = asyncio.ensure_future(
            self._get(f"/api/eufy_sdk/recording/entry_a/{CAM}/0/20260101003000.mp4")
        )
        await asyncio.wait_for(self.bridge.downloading.wait(), 2)
        other = await asyncio.wait_for(
            self._get(
                f"/api/eufy_sdk/recording/entry_b/{OTHER_CAM}/0/20260101003000.mp4"
            ),
            2,
        )
        self.assertEqual(other.status, 200)
        self.assertFalse(slow.done())
        gate.set()
        self.assertEqual([(await slow).status, (await same).status], [200, 200])
        self.assertEqual(
            self.bridge.requests.count(f"/recording/{CAM}/20260101003000.mp4?cipher=0"),
            1,
        )  # the second player waited on the first download

    async def test_kept_recordings_survive_playing_another(self) -> None:
        garden = f"/api/eufy_sdk/recording/entry_a/{CAM}/0/20260101003000.mp4"
        driveway = f"/api/eufy_sdk/recording/entry_b/{OTHER_CAM}/0/20260101003000.mp4"
        for path in (garden, driveway, garden):
            self.assertEqual((await self._get(path)).status, 200)
        self.assertEqual(len(self.bridge.requests), 2)

    async def test_view_maps_bridge_failures(self) -> None:
        path = f"/api/eufy_sdk/recording/entry_a/{CAM}/0/20260101003000.mp4"
        for bridge_status, status in ((404, 404), (502, 502), (400, 502)):
            self.bridge.mp4_status = bridge_status
            with self.subTest(bridge_status=bridge_status):
                self.assertEqual((await self._get(path)).status, status)
        with self.assertLogs(media_source._LOGGER, "WARNING"):  # noqa: SLF001
            await self._get(path)
        self.entry.data["port"] = _closed_port()
        self.assertEqual((await self._get(path)).status, 502)

    async def test_view_refuses_what_isnt_a_loaded_camera_recording(self) -> None:
        for path in (
            f"/api/eufy_sdk/recording/entry_a/{CAM}/0/2026.mp4",
            f"/api/eufy_sdk/recording/entry_a/{SENSOR}/0/20260101003000.mp4",
            f"/api/eufy_sdk/recording/gone/{CAM}/0/20260101003000.mp4",
        ):
            with self.subTest(path=path):
                self.assertIn((await self._get(path)).status, (400, 404))
        self.assertEqual(self.bridge.requests, [])
