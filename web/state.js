/** Session projection. Terminal events from interrupted turns cannot overwrite the new turn. */
export class VoiceState {
  constructor() { this.reset(); }
  reset() {
    this.turns = new Map();
    this.active = null;
    this.phase = "idle";
    this.metrics = {endpoint: null, firstToken: null, firstFrame: null};
    this.sequence = 0;
  }
  apply(event) {
    if (event.sequence <= this.sequence) return;
    this.sequence = event.sequence;
    const id = event.turn?.turn_id;
    if (!id) return;
    if (event.name === "vad.speech_started") {
      this.active = id;
      this.metrics = {endpoint: null, firstToken: null, firstFrame: null};
      this.phase = "listening";
      this.turns.set(id, {text: "", final: false, interrupted: false, reply: ""});
      if (this.turns.size > 20) this.turns.delete(this.turns.keys().next().value);
      return;
    }
    const turn = this.turns.get(id);
    if (!turn) return;
    if (event.name === "turn.interrupted" || event.name === "turn.cancelled") {
      turn.interrupted = true;
      return;
    }
    if (event.name === "stt.partial" && !turn.final && !turn.interrupted) {
      turn.text = event.transcript?.text ?? "";
    }
    if (event.name === "stt.final" && !turn.interrupted) {
      turn.text = event.transcript?.text ?? "";
      turn.final = true;
    }
    if (event.name === "reply.completed" && !turn.interrupted) turn.reply = event.text ?? "";
    if (id !== this.active || turn.interrupted) return;
    switch (event.name) {
      case "vad.endpoint":
        this.metrics.endpoint = event.elapsed_ms;
        this.phase = "thinking";
        break;
      case "llm.first_token":
        this.metrics.firstToken = event.elapsed_ms;
        break;
      case "playback.first_frame":
        this.metrics.firstFrame = event.elapsed_ms;
        this.phase = "speaking";
        break;
      case "reply.completed":
        this.phase = "listening";
        break;
    }
  }
}
