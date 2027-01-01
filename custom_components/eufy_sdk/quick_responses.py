"""
Quick responses — the voice replies a doorbell stores and plays at a visitor.

The responses belong to the doorbell: eufy ships a few and the owner can record
more in the app, so the select's options are READ from the doorbell rather than
listed here. The bridge's `quickResponses` action answers them as
`{voiceId, name, path, custom}`; `playQuickResponse(voiceId)` plays one. The
reading and labelling live here — the select builds the options, the button
plays the one it holds.

Reading is a P2P request/reply, so it answers only while the doorbell can be
reached; a sleeping battery doorbell times out instead of returning an empty
list. Every read is best-effort and keeps what was known before.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .const import LOGGER
from .entity import has_action

if TYPE_CHECKING:
    from .api import EufySdkApiClient
    from .data import EufySdkConfigEntry

ACTION_LIST = "quickResponses"
ACTION_PLAY = "playQuickResponse"
ACCESSOR = "doorbell"


def offered(record: dict | None) -> bool:
    """
    Whether the doorbell both lists its quick responses and plays them.

    The bridge's SDK offers the list on every doorbell but leaves the play off the
    models that do not take it; a list that cannot be played is no control.
    """
    return has_action(record, ACCESSOR, ACTION_LIST) and has_action(
        record, ACCESSOR, ACTION_PLAY
    )


@dataclass(frozen=True)
class QuickResponse:
    """One stored quick response, as the doorbell reports it."""

    voice_id: int
    name: str
    custom: bool


def parse_responses(result: Any) -> list[QuickResponse]:
    """Turn a `quickResponses` reply into responses, skipping entries without an id."""
    responses: list[QuickResponse] = []
    for entry in result or []:
        if not isinstance(entry, dict):
            continue
        try:
            voice_id = int(entry["voiceId"])
        except (KeyError, TypeError, ValueError):
            continue
        responses.append(
            QuickResponse(
                voice_id=voice_id,
                name=str(entry.get("name") or "").strip(),
                custom=bool(entry.get("custom", False)),
            )
        )
    return responses


def labels(responses: list[QuickResponse]) -> dict[str, int]:
    """
    Map each response's select label to its voice id, in the doorbell's order.

    A response is shown by its name. A name the doorbell lists twice, or a
    response without a name, carries its voice id so every option stays distinct.
    """
    names = [r.name for r in responses]
    out: dict[str, int] = {}
    for r in responses:
        if r.name and names.count(r.name) == 1:
            out[r.name] = r.voice_id
        else:
            out[f"{r.name} ({r.voice_id})" if r.name else f"#{r.voice_id}"] = r.voice_id
    return out


async def async_read(client: EufySdkApiClient, sn: str) -> list[QuickResponse] | None:
    """Ask the doorbell for its responses. None when it could not answer."""
    try:
        return parse_responses(await client.action(sn, ACTION_LIST))
    except Exception as err:  # noqa: BLE001 — any failure means "ask again later"
        LOGGER.debug("%s: could not read quick responses (%s)", sn, err)
        return None


async def async_refresh(entry: EufySdkConfigEntry, sn: str) -> list[QuickResponse]:
    """Re-read the responses into runtime data, keeping what we had on failure."""
    runtime = entry.runtime_data
    responses = await async_read(runtime.client, sn)
    if responses is not None:
        runtime.quick_responses[sn] = responses
    return runtime.quick_responses.get(sn, [])


def as_dicts(responses: list[QuickResponse]) -> list[dict[str, Any]]:
    """Render responses for the entity state, so a restart can restore them."""
    return [
        {"voice_id": r.voice_id, "name": r.name, "custom": r.custom} for r in responses
    ]


def from_dicts(raw: Any) -> list[QuickResponse]:
    """Rebuild responses from a restored state. Empty when the state carried none."""
    if not isinstance(raw, list):
        return []
    return parse_responses(
        [
            {
                "voiceId": item.get("voice_id"),
                "name": item.get("name"),
                "custom": item.get("custom"),
            }
            for item in raw
            if isinstance(item, dict)
        ]
    )
