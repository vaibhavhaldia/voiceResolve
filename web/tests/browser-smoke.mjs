import assert from "node:assert/strict";
import { chromium } from "playwright";
import { resolve } from "node:path";
import { readFile } from "node:fs/promises";

const url = process.env.VOICERESOLVE_BROWSER_URL ?? "http://127.0.0.1:8765";
const audio = process.env.VOICERESOLVE_FAKE_AUDIO;
const firstWav = process.env.VOICERESOLVE_FIRST_WAV;
const secondWav = process.env.VOICERESOLVE_SECOND_WAV;
if (!audio && !(firstWav && secondWav)) {
  throw new Error("Set VOICERESOLVE_FAKE_AUDIO or VOICERESOLVE_FIRST_WAV and VOICERESOLVE_SECOND_WAV");
}
const expectBarge = process.env.VOICERESOLVE_EXPECT_BARGE === "1";
const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.VOICERESOLVE_CHROMIUM_EXECUTABLE || undefined,
  args: [
    "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
    ...(audio ? [`--use-file-for-fake-audio-capture=${resolve(audio)}%noloop`] : []),
    "--autoplay-policy=no-user-gesture-required",
  ],
});
const context = await browser.newContext({permissions: ["microphone"]});
const page = await context.newPage();
if (firstWav && secondWav) {
  // Simulate one persistent microphone track with deterministic speech injection.
  // Audio travels over the actual browser WebRTC transport, including server resampling/VAD.
  await page.addInitScript(() => {
    let audioContext;
    let destination;
    navigator.mediaDevices.getUserMedia = async () => {
      audioContext = new AudioContext();
      await audioContext.resume();
      destination = audioContext.createMediaStreamDestination();
      return destination.stream;
    };
    window.feedTestSpeech = async base64 => {
      const bytes = Uint8Array.from(atob(base64), char => char.charCodeAt(0));
      const source = audioContext.createBufferSource();
      source.buffer = await audioContext.decodeAudioData(bytes.buffer);
      source.connect(destination);
      source.start();
    };
  });
}
async function feed(path) {
  if (path) {
    const base64 = (await readFile(path)).toString("base64");
    await page.evaluate(data => window.feedTestSpeech(data), base64);
  }
}
const errors = [];
page.on("pageerror", error => errors.push(error.message));
let sessionInfo;
page.on("response", async response => {
  if (response.url().endsWith("/api/session") && response.request().method() === "POST" && response.ok()) {
    sessionInfo = await response.json();
  }
});

try {
  await page.goto(url);
  assert.equal(await page.title(), "VoiceResolve · Voice session");
  await page.getByRole("button", {name: "Start call"}).click();
  await page.waitForFunction(() => document.querySelector("#connection")?.textContent.includes("Connected"), null, {timeout: 30000});
  await feed(firstWav);
  await page.waitForFunction(() => document.querySelector("#audio-sink audio")?.srcObject !== null
    && document.querySelector("#audio-sink audio")?.srcObject !== undefined, null, {timeout: 45000});
  assert.ok(sessionInfo?.token && sessionInfo?.session_id);
  assert.equal(sessionInfo.api_secret, undefined);
  if (expectBarge && secondWav) {
    // Wait for actual attached, playing reply audio before injecting interruption.
    await page.waitForFunction(() => {
      const element = document.querySelector("#audio-sink audio");
      return element?.currentTime > 0.15 && !element.paused;
    }, null, {timeout: 45000});
    await feed(secondWav);
  }
  await page.waitForFunction(() => document.querySelectorAll(".message.assistant:not(.interrupted)").length >= 1, null, {timeout: 55000});
  if (!expectBarge) await feed(secondWav);
  if (expectBarge) {
    await page.waitForFunction(() => document.querySelector(".message.assistant.interrupted"), null, {timeout: 45000});
  } else {
    await page.waitForFunction(() => document.querySelectorAll(".message.assistant:not(.interrupted)").length >= 2, null, {timeout: 65000});
  }
  assert.match(await page.locator("#transcript").innerText(), /refund status/i);
  assert.match(await page.locator("#transcript").innerText(), /delivery address/i);
  const status = await page.request.get(`${url}/api/session/${sessionInfo.session_id}`, {
    headers: {Authorization: `Bearer ${sessionInfo.capability}`},
  });
  const events = (await status.json()).events;
  const finals = events.filter(e => e.name === "stt.final");
  const replies = events.filter(e => e.name === "reply.completed");
  assert.equal(finals.length, 2);
  assert.equal(replies.length, expectBarge ? 1 : 2);
  if (expectBarge) {
    assert.ok(events.some(e => e.name === "barge_in.detected"));
    assert.ok(events.some(e => e.name === "playback.track_unpublished"));
  }
  assert.notEqual(finals[0].turn.turn_id, finals[1].turn.turn_id);
  assert.equal(finals[0].turn.session_id, finals[1].turn.session_id);
  await page.screenshot({path: process.env.VOICERESOLVE_SCREENSHOT ?? "/tmp/voiceresolve-browser.png"});
  await page.getByRole("button", {name: "Mute", exact: true}).click();
  await page.getByRole("button", {name: "Unmute", exact: true}).waitFor();
  await page.getByRole("button", {name: "Unmute", exact: true}).click();
  await page.getByRole("button", {name: "Mute", exact: true}).waitFor();
  await page.getByRole("button", {name: "End call"}).click();
  await page.getByRole("button", {name: "Start call"}).waitFor();
  await page.waitForFunction(() => document.querySelector("#connection").textContent === "Disconnected" && !document.querySelector("#start").disabled);
  assert.equal(await page.locator("#audio-sink audio").count(), 0);
  const stopped = await page.request.get(`${url}/api/session/${sessionInfo.session_id}`, {
    headers: {Authorization: `Bearer ${sessionInfo.capability}`},
  });
  assert.equal((await stopped.json()).state, "ended");
  assert.equal((await page.request.get(`${url}/api/session/${sessionInfo.session_id}`)).status(), 404);
  // Simulate a denied permission on a fresh page; no room should be provisioned.
  const denied = await context.newPage();
  await denied.addInitScript(() => {
    navigator.mediaDevices.getUserMedia = async () => {
      throw new DOMException("Microphone denied", "NotAllowedError");
    };
  });
  await denied.goto(url);
  let provisioned = 0;
  denied.on("request", request => {
    if (request.method() === "POST" && request.url().endsWith("/api/session")) provisioned++;
  });
  await denied.getByRole("button", {name: "Start call"}).click();
  await denied.waitForFunction(() => document.querySelector("#detail")?.textContent.includes("Microphone permission was denied."));
  assert.equal(provisioned, 0);
  await denied.close();
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({result: "passed", finals: finals.map(e => e.transcript.text), replies: replies.map(e => e.text), lifecycle: "connected, replies, mute/unmute, ended, denied-permission cleanup"}));
} catch (error) {
  await page.screenshot({path: "/tmp/voiceresolve-browser-failure.png"}).catch(() => {});
  console.error("Browser status:", await page.locator("#status").innerText().catch(() => ""));
  console.error("Transcript:", await page.locator("#transcript").innerText().catch(() => ""));
  console.error("Page errors:", errors);
  throw error;
} finally {
  await context.close();
  await browser.close();
}
