"""Opt-in Chromium and native-gateway acceptance against isolated local services."""

import base64
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("VR_PHASE6_E2E") != "1", reason="requires local models and Chromium")

import httpx

from test_business_api import auth, pg
from test_telephony_call_services import reserve_call
from voiceresolve.contracts import Audio

ROOT = Path(__file__).resolve().parents[1]
CLIPS = ROOT / "datasets/voice-en/1.0.0/audio"


def free_ports():
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(5)]
        sockets.append(stack.enter_context(socket.socket(type=socket.SOCK_DGRAM)))
        for listener in sockets:
            listener.bind(("127.0.0.1", 0))
        return [listener.getsockname()[1] for listener in sockets]


@contextmanager
def service(name, command, url, *, env, directory):
    log = directory / f"{name}.log"
    with log.open("w") as output:
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    if httpx.get(url, timeout=1, trust_env=False).is_success:
                        break
                except httpx.RequestError:
                    pass
                time.sleep(0.2)
            else:
                pytest.fail(f"{name} did not start: {log.read_text()[-4000:]}")
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def run(command, env, *, timeout=210):
    result = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True, timeout=timeout)
    assert result.returncode == 0, result.stdout + result.stderr
    print(result.stdout, end="")
    return result.stdout


def test_phase6_browser_and_native_gateway(pg, tmp_path):
    assert shutil.which("livekit-server"), "Install the local LiveKit server"
    assert shutil.which("npm"), "Select Node.js 22 and install workspace dependencies"
    assert (ROOT / "dashboard/.next/BUILD_ID").exists(), "Run npm run build --prefix dashboard"
    livekit, voice, business, dashboard, ice_tcp, ice_udp = free_ports()
    voice_url = f"http://127.0.0.1:{voice}"
    business_url = f"http://127.0.0.1:{business}"
    dashboard_url = f"http://127.0.0.1:{dashboard}"

    record_store, recorded, _ = reserve_call(pg, "phase6-e2e-recording", retention=1)
    record_store.advance(recorded, "answered", "answered")
    record_store.advance(recorded, "completed", "completed")
    record_store.save_recording(recorded, Audio(bytes(8000 * 4), 8000, 2))
    credentials = tmp_path / "access.json"
    with os.fdopen(os.open(credentials, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump({"credentials": [{"tenant_id": tenant, "principal_id": principal, "token": token}
                                   for (tenant, principal), token in pg[2].items()]}, file)
    config = tmp_path / "livekit.yaml"
    config.write_text(f"""port: {livekit}
bind_addresses: [127.0.0.1]
rtc:
  tcp_port: {ice_tcp}
  udp_port: {ice_udp}
  node_ip: 127.0.0.1
  use_external_ip: false
  enable_loopback_candidate: true
logging:
  level: warn
""")
    # Exercise interruption of the substantive reply after final STT, with filler disabled.
    env = {**os.environ, "VOICE_LIVE_FILLER_DELAY_MS": "0", "PYTHONPATH": str(ROOT / "src"), "VOICE_BUSINESS_DSN": pg[1],
           "LIVEKIT_URL": f"ws://127.0.0.1:{livekit}", "LIVEKIT_API_KEY": "devkey", "LIVEKIT_API_SECRET": "secret",
           "VOICE_LIVE_IDLE_TIMEOUT_SECONDS": "120", "VOICE_ADMIN_BUSINESS_URL": business_url,
           "VOICE_ADMIN_VOICE_URL": voice_url, "NEXT_TELEMETRY_DISABLED": "1",
           "VOICE_BYOK_VAULT_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode()}
    with ExitStack() as stack:
        def start(name, command, url):
            stack.enter_context(service(name, command, url, env=env, directory=tmp_path))

        start("livekit", ["livekit-server", "--dev", "--config", str(config)], f"http://127.0.0.1:{livekit}/")
        start("business", [sys.executable, "-m", "voiceresolve.business", "serve", "--port", str(business)],
              business_url + "/readyz")
        start("voice", [sys.executable, "-m", "voiceresolve", "live-web", "--mobile", "--port", str(voice)],
              voice_url + "/readyz")
        start("dashboard", [str(ROOT / "dashboard/node_modules/.bin/next"), "start", str(ROOT / "dashboard"),
                            "--hostname", "127.0.0.1", "--port", str(dashboard)],
              dashboard_url + "/readyz")

        run(["npm", "run", "test:browser", "--prefix", "web"], {
            **env, "VOICERESOLVE_BROWSER_URL": voice_url,
            "VOICERESOLVE_FIRST_WAV": str(CLIPS / "refund-status.wav"),
            "VOICERESOLVE_SECOND_WAV": str(CLIPS / "change-address.wav"),
            "VOICERESOLVE_EXPECT_BARGE": "1", "VOICERESOLVE_SCREENSHOT": str(tmp_path / "voice.png"),
        })
        probe = [sys.executable, "scripts/mobile_voice_smoke.py", "--port", str(voice),
                 "--credentials", str(credentials)]
        verified = json.loads(run([*probe, "--mode", "business", "--wav", str(CLIPS / "order-reference.wav")], env))
        assert "shipped" in json.dumps(verified["summary"]).lower()
        interrupted = json.loads(run([*probe, "--interrupt", str(CLIPS / "change-address.wav")], env))
        assert interrupted["summary"]["interrupted_turns"] == 1

        with httpx.Client(base_url=voice_url, timeout=45, trust_env=False) as client:
            sessions = "/v1/tenants/commerce/voice/sessions"
            owner = auth(pg)
            for item in (verified, interrupted):
                path = sessions + "/" + item["session_id"]
                assert client.get(path, headers=owner).raise_for_status().json()["history_saved"]
                assert client.get(path, headers=auth(pg, principal="admin")).status_code == 404
            active = client.post(sessions, headers=owner, json={"mode": "business"}).raise_for_status().json()
            try:
                run(["npm", "run", "test:browser", "--prefix", "dashboard"], {
                    **env, "VOICE_ADMIN_SMOKE_BASE_URL": dashboard_url,
                    "VOICE_ADMIN_SMOKE_CREDENTIALS": str(credentials), "VOICE_ADMIN_SMOKE_ACTIVE_ID": active["session_id"],
                    "VOICE_ADMIN_SMOKE_RECORDING_ID": str(recorded), "VOICE_ADMIN_SMOKE_END_ACTIVE": "1",
                    "VOICE_ADMIN_SMOKE_WRITE": "1", "VOICE_PHASE6_SMOKE_WRITE": "1",
                    "VOICE_ADMIN_SMOKE_SCREENSHOT": str(tmp_path / "dashboard.png"),
                })
            finally:
                client.delete(sessions + "/" + active["session_id"], headers=owner)
