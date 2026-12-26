"""Exercise five overlapping speech tracks and a sixth rejected call against disposable local services."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import signal
import sys
import time

import httpx
import pytest

from test_business_api import auth, pg
from test_phase6_e2e import free_ports, run, service


ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.environ.get("VR_PHASE7_LOAD") != "1",
                                reason="requires LiveKit, local speech recognition and native TTS")


def test_five_simultaneous_business_calls(pg, tmp_path):
    livekit, voice, _, _, ice_tcp, ice_udp = free_ports()
    voice_url = f"http://127.0.0.1:{voice}"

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
    # Five bounded rooms share one CPU decoder. Timeouts include waiting for the other turns.
    env = {**os.environ, "VOICE_LIVE_FILLER_DELAY_MS": "0", "PYTHONPATH": str(ROOT / "src"),
           "VOICE_BUSINESS_DSN": pg[1], "LIVEKIT_URL": f"ws://127.0.0.1:{livekit}",
           "LIVEKIT_API_KEY": "devkey", "LIVEKIT_API_SECRET": "secret", "VOICE_LIVE_IDLE_TIMEOUT_SECONDS": "120",
           "MAX_CONCURRENT_SESSIONS": "5", "VOICE_LIVE_RESPONSE_TIMEOUT_SECONDS": "120",
           "VOICE_TIMEOUT_SECONDS": "70", "VOICE_MEDIA_BUFFER_FRAMES": "120"}
    with ExitStack() as stack:
        def start(name, command, url):
            return stack.enter_context(service(name, command, url, env=env, directory=tmp_path))

        start("livekit", ["livekit-server", "--dev", "--config", str(config)], f"http://127.0.0.1:{livekit}/")
        gateway = start("voice", [sys.executable, "-m", "voiceresolve", "live-web", "--mobile", "--port", str(voice)],
              voice_url + "/readyz")
        report = json.loads(run([sys.executable, "scripts/voice_load.py", "--live", "--sessions", "5",
                                 "--credentials", str(credentials), "--port", str(voice)], env, timeout=240))
        print(json.dumps(report))
        assert report["completed"] == report["peak_rooms"] == 5
        assert report["overflow_rejected"] and report["rejections"]["capacity"] == 1
        sessions = voice_url + "/v1/tenants/commerce/voice/sessions"
        with httpx.Client(trust_env=False, timeout=10) as client:
            assert len(client.get(sessions, headers=auth(pg)).raise_for_status().json()["items"]) == 5
            assert not client.get(sessions, headers=auth(pg, principal="admin")).raise_for_status().json()["items"]

            if hasattr(signal, "SIGUSR1"):
                # Hold one live call through drain. The gateway must preserve its owner control path.
                headers = auth(pg)
                call = client.post(sessions, headers=headers, json={"mode": "business"}).raise_for_status().json()
                gateway.send_signal(signal.SIGUSR1)
                for _ in range(40):
                    if client.get(voice_url + "/readyz").status_code == 503:
                        break
                    time.sleep(.05)
                else:
                    pytest.fail("Gateway did not leave readiness after SIGUSR1")
                assert client.get(voice_url + "/healthz").is_success
                refused = client.post(sessions, headers=headers, json={"mode": "business"})
                assert refused.status_code == 503 and int(refused.headers["Retry-After"]) > 0
                route = sessions + "/" + call["session_id"]
                assert client.get(route, headers=headers).raise_for_status().json()["state"] == "active"
                assert client.delete(route, headers=headers).raise_for_status().json()["state"] == "ended"
