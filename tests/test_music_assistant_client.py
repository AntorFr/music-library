from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from app.services.music_assistant import MusicAssistantClient


class _FakeWebSocket:
    def __init__(self, messages: list[dict[str, Any]]) -> None:
        self._messages = messages

    def __aiter__(self) -> _FakeWebSocket:
        return self

    async def __anext__(self) -> str:
        if not self._messages:
            raise StopAsyncIteration
        return json.dumps(self._messages.pop(0))


@pytest.mark.asyncio
async def test_reader_accumulates_partial_results() -> None:
    ma = MusicAssistantClient(url="http://music-assistant.local:8095")
    fut = asyncio.get_running_loop().create_future()
    ma._pending["msg-1"] = fut
    ma._ws = _FakeWebSocket(  # type: ignore[assignment]
        [
            {"event": "players/updated", "object_id": "speaker"},
            {
                "message_id": "msg-1",
                "result": [{"name": "Episode 1"}],
                "partial": True,
            },
            {
                "message_id": "msg-1",
                "result": [{"name": "Episode 2"}],
                "partial": True,
            },
            {"message_id": "msg-1", "result": [{"name": "Episode 3"}]},
        ]
    )

    await ma._reader_loop()

    assert fut.result()["result"] == [
        {"name": "Episode 1"},
        {"name": "Episode 2"},
        {"name": "Episode 3"},
    ]
    assert ma._pending == {}
    assert ma._partial_results == {}


@pytest.mark.asyncio
async def test_podcast_episodes_newest_first(monkeypatch) -> None:
    """MA numbers episodes oldest→newest; consumers page through them latest first."""
    ma = MusicAssistantClient(url="http://music-assistant.local:8095")

    async def fake_send(command: str, **kwargs: Any) -> list[dict[str, Any]]:
        return [
            {"name": "Ep 2", "position": 2},
            {"name": "Ep 3", "position": 3},
            {"name": "Ep 1", "position": 1},
        ]

    monkeypatch.setattr(ma, "_send_command", fake_send)

    episodes = await ma.get_podcast_episodes("p1", "podcastfeed")

    assert [e.name for e in episodes] == ["Ep 3", "Ep 2", "Ep 1"]


# --- previous: a podcast episode plays again from 0:00 ------------------------

EPISODE_URI = "spotify--abc://podcast_episode/e1"


def _queue_playing(media_type: str, uri: str | None = None) -> dict[str, Any]:
    """A raw ``player_queues/all`` entry, playing one item 28 minutes in."""
    return {
        "queue_id": "spk",
        "elapsed_time": 1680,
        "current_index": 0,
        "current_item": {
            "queue_item_id": "qi1",
            "name": "Item",
            "duration": 1800,
            "media_item": {"media_type": media_type, "uri": uri or f"library://{media_type}/1"},
        },
    }


def _recording(monkeypatch, ma: MusicAssistantClient, queues=(), episode=None, fail_item=False):
    """Stub MA: answers the queue list and the episode lookup, records every command."""
    sent: list[tuple[str, dict[str, Any]]] = []

    async def fake_send(command: str, **kwargs: Any) -> Any:
        sent.append((command, kwargs))
        if command == "player_queues/all":
            return list(queues)
        if command == "music/item_by_uri":
            if fail_item:
                raise RuntimeError("provider down")
            return episode
        return None

    monkeypatch.setattr(ma, "_send_command", fake_send)
    return sent


def _commands(sent, *names: str) -> list[tuple[str, dict[str, Any]]]:
    return [s for s in sent if s[0] in names]


def _play(uri: str, **extra: Any) -> tuple[str, dict[str, Any]]:
    return (
        "player_queues/play_media",
        {"queue_id": "spk", "media": uri, "option": None, "radio_mode": False, **extra},
    )


@pytest.mark.asyncio
async def test_previous_on_a_podcast_episode_plays_it_again_from_its_start(monkeypatch) -> None:
    """MA would restart the episode at the resume point it was started from, and a seek to 0
    is no way out on Sonos: the episode is played again, from 0:00, as from its list."""
    ma = MusicAssistantClient(url="http://music-assistant.local:8095")
    sent = _recording(monkeypatch, ma, [_queue_playing("podcast_episode", EPISODE_URI)])

    await ma.previous_track("spk")

    assert _commands(sent, "player_queues/play_media", "player_queues/previous",
                     "player_queues/seek") == [_play(EPISODE_URI, start_from_beginning=True)]
    # forced from the start: no need to look its resume point up
    assert _commands(sent, "music/item_by_uri") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type", ["track", "audiobook", "radio"])
async def test_previous_on_anything_else_is_ma_previous(monkeypatch, media_type) -> None:
    """A track keeps MA's previous; an audiobook too, where 0:00 is the start of the book."""
    ma = MusicAssistantClient(url="http://music-assistant.local:8095")
    sent = _recording(monkeypatch, ma, [_queue_playing(media_type)])

    await ma.previous_track("spk")

    assert _commands(sent, "player_queues/play_media", "player_queues/previous") == [
        ("player_queues/previous", {"queue_id": "spk"})
    ]


@pytest.mark.asyncio
async def test_previous_on_an_unknown_or_empty_queue_is_ma_previous(monkeypatch) -> None:
    """Nothing to inspect: MA answers the previous itself (and its own error, if any)."""
    ma = MusicAssistantClient(url="http://music-assistant.local:8095")
    sent = _recording(monkeypatch, ma, [{"queue_id": "other"}, {"queue_id": "spk"}])

    await ma.previous_track("spk")
    await ma.previous_track("missing")

    assert _commands(sent, "player_queues/play_media", "player_queues/previous") == [
        ("player_queues/previous", {"queue_id": "spk"}),
        ("player_queues/previous", {"queue_id": "missing"}),
    ]


# --- launch: an episode marked played, or with less than 2 minutes left, plays from 0:00

def _episode(resume_s: float | None, duration: int | None = 1800, fully: bool | None = None):
    return {
        "uri": EPISODE_URI,
        "media_type": "podcast_episode",
        "name": "Ep",
        "duration": duration,
        "resume_position_ms": int(resume_s * 1000) if resume_s is not None else None,
        "fully_played": fully,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("resume_s", [1681, 1795])
async def test_an_episode_with_less_than_two_minutes_left_plays_from_0(monkeypatch, resume_s):
    ma = MusicAssistantClient(url="http://music-assistant.local:8095")
    sent = _recording(monkeypatch, ma, episode=_episode(resume_s))

    await ma.play_media("spk", EPISODE_URI)

    assert _commands(sent, "music/item_by_uri") == [("music/item_by_uri", {"uri": EPISODE_URI})]
    assert _commands(sent, "player_queues/play_media") == [
        _play(EPISODE_URI, start_from_beginning=True)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "episode",
    [
        _episode(586, duration=587, fully=True),  # the Spotify episode of 2026-12-19
        _episode(None, fully=True),               # played, no resume point given
        _episode(600, fully=True),                # played, an older resume point
        _episode(586, duration=None, fully=True),  # played, unknown duration
    ],
    ids=["near-end", "no-resume", "mid-way", "no-duration"],
)
async def test_an_episode_marked_played_plays_from_0(monkeypatch, episode):
    """``item_by_uri`` gives the provider's view (Spotify: played) while the launch merges it
    with MA's own playlog, which can still hold the end of the episode as a resume point:
    a played episode is sent from 0:00 rather than trusting MA to start it over."""
    ma = MusicAssistantClient(url="http://music-assistant.local:8095")
    sent = _recording(monkeypatch, ma, episode=episode)

    await ma.play_media("spk", EPISODE_URI)

    assert _commands(sent, "player_queues/play_media") == [
        _play(EPISODE_URI, start_from_beginning=True)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "episode",
    [
        _episode(1680),               # exactly 2 minutes left: resumes
        _episode(600),                # mid-way: resumes
        _episode(None),               # never started: MA starts it at 0:00 anyway
        _episode(None, fully=False),  # never started, provider says so
        _episode(1790, duration=None),  # unknown duration: nothing to measure against
    ],
    ids=["2min-left", "mid-way", "not-started", "not-played", "no-duration"],
)
async def test_an_episode_otherwise_plays_as_ma_decides(monkeypatch, episode):
    ma = MusicAssistantClient(url="http://music-assistant.local:8095")
    sent = _recording(monkeypatch, ma, episode=episode)

    await ma.play_media("spk", EPISODE_URI)

    assert _commands(sent, "player_queues/play_media") == [_play(EPISODE_URI)]


@pytest.mark.asyncio
async def test_an_episode_ma_can_not_describe_still_plays(monkeypatch):
    """The lookup is best-effort: the launch goes on, at the resume point MA picks."""
    ma = MusicAssistantClient(url="http://music-assistant.local:8095")
    sent = _recording(monkeypatch, ma, fail_item=True)

    await ma.play_media("spk", EPISODE_URI)

    assert _commands(sent, "player_queues/play_media") == [_play(EPISODE_URI)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "media",
    ["spotify://playlist/p1", "library://audiobook/3", "spotify--abc://podcast/p1",
     [EPISODE_URI, "spotify://track/t1"]],
)
async def test_anything_but_one_episode_is_not_looked_up(monkeypatch, media):
    ma = MusicAssistantClient(url="http://music-assistant.local:8095")
    sent = _recording(monkeypatch, ma, episode=_episode(1790))

    await ma.play_media("spk", media)

    assert _commands(sent, "music/item_by_uri") == []
    assert _commands(sent, "player_queues/play_media") == [_play(media)]
