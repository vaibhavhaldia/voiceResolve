"""Check local deployment and delivery of a real, credential-free HTTP trace."""

import argparse
import os
from pathlib import Path
from time import monotonic, sleep

import httpx


def origin(name, default):
    port = int(os.getenv("VR_" + name + "_PORT", default))
    if not 0 < port <= 65535:
        raise ValueError("Invalid loopback port")
    return f"http://127.0.0.1:{port}"


def check_grafana(client):
    grafana = origin("GRAFANA", 13001)
    key = Path(__file__).resolve().parents[1] / "output/compose/secrets/grafana"
    auth = ("admin", key.read_text().strip())
    for uid, panels in (("vr-operations", 8), ("vr-calls", 4)):
        report = client.get(grafana + "/api/dashboards/uid/" + uid, auth=auth).raise_for_status().json()
        if len(report["dashboard"]["panels"]) != panels:
            raise RuntimeError(f"Missing panels on {uid}")
    for uid in ("vr-prometheus", "vr-jaeger"):
        health = client.get(grafana + "/api/datasources/uid/" + uid + "/health", auth=auth)
        if health.raise_for_status().json()["status"] != "OK":
            raise RuntimeError(f"Grafana data source {uid} failed its health check")
    print("OK Grafana dashboard and both data sources")


def check(*, grafana_checks=False):
    business = origin("BUSINESS", 18000)
    dashboard = origin("DASHBOARD", 13000)
    prometheus = origin("PROMETHEUS", 9090)
    jaeger = origin("JAEGER", 16686)
    with httpx.Client(trust_env=False, timeout=7) as client:
        for service, path in [(business, "/livez"), (business, "/readyz"), (dashboard, "/healthz"),
                              (dashboard, "/readyz"), (origin("COLLECTOR_HEALTH", 13133), "/"),
                              (prometheus, "/-/ready"), (origin("GRAFANA", 13001), "/api/health"),
                              (jaeger, "/api/v3/services")]:
            client.get(service + path).raise_for_status()
            print("OK", service + path)
        if grafana_checks:
            check_grafana(client)
        before = monotonic()
        result = client.get(business + "/v1/tenants/commerce/me")
        if result.status_code != 401:
            raise RuntimeError("Expected an unauthenticated request to be denied")
        trace = result.headers["x-trace-id"]
        while monotonic() - before < 60:
            metric = client.get(prometheus + "/api/v1/query", params={
                "query": 'vr_http_requests_total{service="business",status="401",route="/v1/tenants/{tenant_id}/me"}',
            }).raise_for_status().json()["data"]["result"]
            response = client.get(jaeger + "/api/v3/traces/" + trace)
            if response.status_code == 200 and trace in response.text and metric:
                print("PASS: Prometheus recorded HTTP 401. Jaeger trace", jaeger + "/trace/" + trace)
                return
            sleep(2)
        raise RuntimeError("Missing metric or trace. Check collector, Prometheus targets and application logs.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grafana", action="store_true", help="Check provisioning with the private local Grafana password")
    check(grafana_checks=parser.parse_args().grafana)
