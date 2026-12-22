import { test } from "node:test";
import assert from "node:assert/strict";
import { VoiceState } from "../state.js";

const turn = id => ({turn_id: id});
test("tentative transcripts revise until final, duplicate events are ignored", () => {
  const state = new VoiceState();
  state.apply({sequence: 1, name: "vad.speech_started", turn: turn("one")});
  state.apply({sequence: 2, name: "stt.partial", turn: turn("one"), transcript: {text: "my re"}});
  state.apply({sequence: 3, name: "stt.final", turn: turn("one"), transcript: {text: "my refund"}});
  state.apply({sequence: 2, name: "stt.partial", turn: turn("one"), transcript: {text: "stale"}});
  state.apply({sequence: 4, name: "stt.partial", turn: turn("one"), transcript: {text: "late"}});
  assert.equal(state.turns.get("one").text, "my refund");
});

test("old interrupted reply cannot overwrite the current phase or enter transcript", () => {
  const state = new VoiceState();
  state.apply({sequence: 1, name: "vad.speech_started", turn: turn("one")});
  state.apply({sequence: 2, name: "playback.first_frame", turn: turn("one"), elapsed_ms: 123});
  state.apply({sequence: 3, name: "vad.speech_started", turn: turn("two")});
  state.apply({sequence: 4, name: "turn.interrupted", turn: turn("one")});
  state.apply({sequence: 5, name: "reply.completed", turn: turn("one"), text: "stale reply"});
  assert.equal(state.active, "two");
  assert.equal(state.phase, "listening");
  assert.equal(state.turns.get("one").reply, "");
  state.apply({sequence: 6, name: "vad.endpoint", turn: turn("two"), elapsed_ms: 512});
  assert.equal(state.metrics.endpoint, 512);
  state.apply({sequence: 7, name: "reply.completed", turn: turn("two"), text: "replacement"});
  assert.equal(state.turns.get("two").reply, "replacement");
  assert.equal(state.phase, "listening");
});

test("new session resets private transcript and metrics", () => {
  const state = new VoiceState();
  state.apply({sequence: 1, name: "vad.speech_started", turn: turn("one")});
  state.apply({sequence: 2, name: "llm.first_token", turn: turn("one"), elapsed_ms: 10});
  state.reset();
  assert.equal(state.turns.size, 0);
  assert.equal(state.metrics.firstToken, null);
  assert.equal(state.sequence, 0);
});
