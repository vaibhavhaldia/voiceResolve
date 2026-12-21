import asyncio

import pytest

from voiceresolve.config import Settings
from voiceresolve.context import Conversation
from voiceresolve.contracts import Audio, Message, Session
from voiceresolve.providers.platform import PlatformTTS, TTSError
from voiceresolve.runtime import synthesize_reply


@pytest.mark.parametrize("text,language,voice", [
    ("Hello", "auto", "Rishi"),
    ("नमस्ते", "auto", "Lekha"),
    ("Payment हो गया", "auto", "Lekha"),
    ("Namaste", "hi", "Lekha"),
    ("नमस्ते", "en", "Rishi"),
])
def test_platform_voice_and_audio(monkeypatch, text, language, voice):
    from voiceresolve.audio import write_wav
    from pathlib import Path

    calls = []
    audio = Audio(b"\x01\x00" * 160, 16000)

    async def run(*command):
        calls.append(command)
        if command[0] == "/usr/bin/say":
            assert Path(command[-1]).read_text() == text
        else:
            write_wav(Path(command[-1]), audio)

    provider = PlatformTTS(Settings(language=language))
    monkeypatch.setattr(provider, "_run", run)
    events = []
    turn = Session().new_turn()
    assert asyncio.run(synthesize_reply(provider, text, turn, events.append)) == audio
    assert calls[0][2] == voice
    assert [event.name for event in events] == ["tts.started", "tts.completed"]
    assert all(event.turn == turn for event in events)
    assert events[-1].elapsed_ms >= 0


def test_tts_failure_events(monkeypatch):
    async def fail(*command):
        raise TTSError("failed")

    provider = PlatformTTS(Settings())
    monkeypatch.setattr(provider, "_run", fail)
    events = []
    with pytest.raises(TTSError):
        asyncio.run(synthesize_reply(provider, "Hello", Session().new_turn(), events.append))
    assert [event.name for event in events] == ["tts.started", "tts.failed"]
    assert events[-1].error_type == "TTSError"


def test_fake_tts_contract():
    class FakeTTS:
        async def synthesize(self, text, turn):
            return Audio(b"\x00\x00", 16000)

    events = []
    assert asyncio.run(synthesize_reply(FakeTTS(), "Hello", Session().new_turn(), events.append)).pcm
    assert events[-1].name == "tts.completed"


class RecordingLLM:
    def __init__(self):
        self.calls = []

    async def generate(self, messages, turn):
        self.calls.append((messages, turn))
        if messages[-1].content == "fail":
            raise RuntimeError("provider failed")
        return "reply: " + messages[-1].content


def test_conversation_recall_bounds_and_isolation():
    async def check():
        provider = RecordingLLM()
        events = []
        first = Conversation(Session("tenant-a", "same-id"), "system", max_turns=2)
        second = Conversation(Session("tenant-b", "same-id"), "system", max_turns=2)
        third = Conversation(Session("tenant-a", "another-id"), "system", max_turns=2)
        await first.reply(provider, "reference 4812", events.append)
        await first.reply(provider, "recall", events.append)
        assert provider.calls[-1][0] == (
            Message("system", "system"), Message("user", "reference 4812"),
            Message("assistant", "reply: reference 4812"), Message("user", "recall"),
        )
        await first.reply(provider, "next", events.append)
        assert [m.content for m in first.messages] == [
            "system", "recall", "reply: recall", "next", "reply: next",
        ]
        for conversation in (second, third):
            await conversation.reply(provider, "recall", events.append)
            assert provider.calls[-1][0] == (Message("system", "system"), Message("user", "recall"))
        turns = [turn for _, turn in provider.calls]
        assert len({turn.turn_id for turn in turns}) == 5
        assert turns[0].session_id == turns[2].session_id
        assert turns[0].tenant_id != turns[3].tenant_id

    asyncio.run(check())


def test_failed_turn_does_not_change_history():
    async def check():
        provider = RecordingLLM()
        conversation = Conversation(Session(), "system", max_turns=1)
        events = []
        await conversation.reply(provider, "first", events.append)
        before = conversation.messages
        with pytest.raises(RuntimeError):
            await conversation.reply(provider, "fail", events.append)
        assert conversation.messages == before
        await conversation.reply(provider, "second", events.append)
        assert len(conversation.messages) == 3
        assert provider.calls[-1][0] == (Message("system", "system"), Message("user", "second"))

    asyncio.run(check())


def test_concurrent_turns_are_serialized():
    async def check():
        provider = RecordingLLM()
        conversation = Conversation(Session(), "system")
        await asyncio.gather(
            conversation.reply(provider, "first", lambda event: None),
            conversation.reply(provider, "second", lambda event: None),
        )
        assert provider.calls[1][0][1:3] == (
            Message("user", "first"), Message("assistant", "reply: first"),
        )

    asyncio.run(check())
