import {VoiceState} from "./state.js";

const LK = window.LivekitClient;
const view = new VoiceState();
const el = id => document.getElementById(id);
const start = el("start"), end = el("end"), mute = el("mute"), audioButton = el("enable-audio");
const audioSink = el("audio-sink");
let epoch = 0, session = null, room = null, mic = null, pollTimer = null;
let mode = "idle", muted = false, notice = "", polling = null, muteBusy = false;
const attached = new Map();

function phaseLabel() {
  if (mode === "connecting") return ["Connecting", "Requesting microphone and joining the local room."];
  if (mode === "ending") return ["Ending call", "Closing the microphone and session."];
  if (mode === "idle") return ["Ready to connect", notice || "Your microphone is off."];
  if (muted) return ["Microphone muted", "Unmute to continue speaking."];
  if (view.phase === "speaking") return ["Assistant speaking", "You can interrupt by speaking."];
  if (view.phase === "thinking") return ["Thinking", "Processing your latest utterance."];
  return ["Listening", "Speak naturally. Pause when you are finished."];
}

function render() {
  const [label, detail] = phaseLabel();
  el("status").textContent = label;
  el("detail").textContent = detail;
  el("orb").dataset.phase = mode === "active" && !muted ? view.phase : mode;
  el("connection").textContent = mode === "active" ? "Connected · microphone " + (muted ? "muted" : "live") : mode === "connecting" ? "Connecting…" : mode === "ending" ? "Disconnecting…" : "Disconnected";
  start.disabled = mode !== "idle";
  end.disabled = !["active", "connecting"].includes(mode);
  mute.disabled = mode !== "active" || muteBusy;
  mute.textContent = muted ? "Unmute" : "Mute";
  mute.setAttribute("aria-pressed", String(muted));
  el("turn-count").textContent = view.turns.size + (view.turns.size === 1 ? " turn" : " turns");
  const transcript = el("transcript");
  const content = document.createDocumentFragment();
  function message(role, text, className = "") {
    const item = document.createElement("div");
    item.className = `message ${role.toLowerCase()} ${className}`;
    const name = document.createElement("span");
    name.className = "role";
    name.textContent = role;
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.textContent = text;
    item.append(name, bubble);
    content.append(item);
  }
  for (const turn of view.turns.values()) {
    if (turn.text) message("You", turn.text, turn.final ? "" : "partial");
    if (turn.reply) message("Assistant", turn.reply);
    else if (turn.interrupted) message("Assistant", "Response interrupted.", "interrupted");
  }
  if (!content.childNodes.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = mode === "active" ? "Waiting for speech…" : "Your conversation will appear here when you start a call.";
    content.append(empty);
  }
  transcript.replaceChildren(content);
  transcript.scrollTop = transcript.scrollHeight;
  for (const [key, id] of [["endpoint", "endpoint"], ["firstToken", "first-token"], ["firstFrame", "first-frame"]]) {
    el(id).textContent = Number.isFinite(view.metrics[key]) ? Math.round(view.metrics[key]) + " ms" : "—";
  }
}

function detach(sid) {
  const entry = attached.get(sid);
  if (entry) {
    entry.track.detach(entry.node);
    entry.node.pause();
    entry.node.srcObject = null;
    entry.node.remove();
    attached.delete(sid);
  }
}
function detachAll() {
  for (const sid of attached.keys()) detach(sid);
  audioSink.replaceChildren();
}

async function removeSession(target) {
  if (!target) return;
  try {
    await fetch("/api/session/" + target.session_id, {
      method: "DELETE", headers: {Authorization: "Bearer " + target.capability}, keepalive: true,
    });
  } catch { /* Worker timeout and room disconnect provide server-side cleanup. */ }
}

async function finish(message = "Call ended.") {
  const run = ++epoch;
  mode = "ending";
  notice = message;
  clearTimeout(pollTimer);
  const oldRoom = room, oldMic = mic, oldSession = session;
  room = mic = session = null;
  detachAll();
  oldMic?.stop();
  muted = false;
  muteBusy = false;
  audioButton.hidden = true;
  render();
  await Promise.allSettled([oldRoom?.disconnect(), removeSession(oldSession)]);
  if (epoch === run) { mode = "idle"; render(); }
}

async function poll(run) {
  if (run !== epoch || !session || polling === run) return;
  polling = run;
  clearTimeout(pollTimer);
  const target = session;
  try {
    const response = await fetch(`/api/session/${target.session_id}?since=${view.sequence}`, {
      headers: {Authorization: "Bearer " + target.capability},
      cache: "no-store",
    });
    if (!response.ok) throw new Error("Session is unavailable");
    const status = await response.json();
    if (run !== epoch) return;
    for (const event of status.events) view.apply(event);
    render();
    if (status.state === "ended" || status.state === "error") {
      await finish(status.reason || "Call ended.");
      return;
    }
    pollTimer = setTimeout(() => poll(run), 300);
  } catch {
    if (run === epoch) await finish("The local session connection was lost.");
  } finally {
    if (polling === run) polling = null;
  }
}

function bindRoom(current, run) {
  current.on(LK.RoomEvent.TrackSubscribed, (track, publication, participant) => {
    if (run !== epoch || participant.identity !== "worker" || track.kind !== LK.Track.Kind.Audio) return;
    const sid = publication.trackSid;
    // A new reply can only supersede the previous worker track.
    detachAll();
    const node = track.attach();
    attached.set(sid, {track, node});
    node.autoplay = true;
    audioSink.append(node);
    node.play().catch(() => { if (run === epoch) audioButton.hidden = false; });
  });
  current.on(LK.RoomEvent.TrackUnsubscribed, (_track, publication) => detach(publication.trackSid));
  current.on(LK.RoomEvent.DataReceived, (payload, participant, kind, topic) => {
    if (run !== epoch || participant?.identity !== "worker" || topic !== "voiceresolve.reply.interrupted") return;
    // The trusted worker signals the precise obsolete track for immediate client-side detach.
    detach(new TextDecoder().decode(payload));
  });
  current.on(LK.RoomEvent.AudioPlaybackStatusChanged, () => {
    if (run === epoch) audioButton.hidden = current.canPlaybackAudio;
  });
  current.on(LK.RoomEvent.ParticipantDisconnected, participant => {
    if (run === epoch && participant.identity === "worker") {
      detachAll();
      // Fetch final gateway status before closing so the last event remains visible.
      poll(run);
    }
  });
  current.on(LK.RoomEvent.Disconnected, () => {
    if (run === epoch) finish("Disconnected from the voice room.");
  });
}

start.addEventListener("click", async () => {
  const run = ++epoch;
  view.reset();
  mode = "connecting";
  notice = "";
  render();
  const current = new LK.Room({adaptiveStream: true, dynacast: true});
  room = current;
  bindRoom(current, run);
  current.startAudio().catch(() => {});
  try {
    const local = await LK.createLocalAudioTrack({echoCancellation: true, noiseSuppression: true, autoGainControl: true});
    if (run !== epoch) { local.stop(); return; }
    mic = local;
    const response = await fetch("/api/session", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: "{}",
    });
    if (!response.ok) throw new Error(await response.text());
    const provisioned = await response.json();
    if (run !== epoch) { await removeSession(provisioned); return; }
    session = provisioned;
    await current.connect(provisioned.url, provisioned.token);
    if (run !== epoch) { await current.disconnect(); return; }
    await current.localParticipant.publishTrack(local, {name: "utterance-stream", source: LK.Track.Source.Microphone, dtx: false});
    if (run !== epoch) { await current.disconnect(); local.stop(); return; }
    mode = "active";
    view.phase = "listening";
    audioButton.hidden = current.canPlaybackAudio;
    render();
    poll(run);
  } catch (error) {
    if (run === epoch) await finish(error?.name === "NotAllowedError" ? "Microphone permission was denied." : "Unable to start call. " + (error?.message ?? ""));
  }
});
end.addEventListener("click", () => finish());
mute.addEventListener("click", async () => {
  const local = mic, run = epoch;
  if (!local) return;
  muteBusy = true;
  render();
  try {
    if (muted) await local.unmute();
    else await local.mute();
    if (run === epoch) muted = !muted;
  } catch {
    if (run === epoch) await finish("Microphone control failed.");
  } finally { if (run === epoch) { muteBusy = false; render(); } }
});
audioButton.addEventListener("click", async () => {
  try { await room?.startAudio(); audioButton.hidden = true; }
  catch { audioButton.hidden = false; }
});
window.addEventListener("pagehide", () => {
  mic?.stop();
  room?.disconnect();
  removeSession(session);
});
render();
