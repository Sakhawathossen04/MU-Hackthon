#!/usr/bin/env python3
"""14B latency measurement: GET /incidents through nginx, at a stated route, concurrency and
duration, reporting p50/p95/p99 and the method used. No external load-test binary is installed
in this environment, so this is a small, dependency-free HTTP/1.1 client over stdlib `http.client`
(one persistent connection per worker thread, closing-connection-reuse per request), run for a
fixed wall-clock duration with a fixed number of concurrent worker threads.

    python3 scripts/drills/latency_report.py --url http://127.0.0.1:8080 --route /incidents \
        --concurrency 20 --duration 15

Also reports the platform's own request rate during the run (from GET /metrics,
chabagan_http_requests_total), to show its polling of itself is not amplifying load.
"""
import argparse
import http.client
import json
import statistics
import threading
import time
import urllib.parse


def worker(url: urllib.parse.ParseResult, route: str, stop_at: float, latencies: list, errors: list, lock: threading.Lock):
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=5)
    headers = {"X-Actor": "latency-probe", "X-Role": "viewer"}
    local = []
    local_err = 0
    while time.monotonic() < stop_at:
        t0 = time.perf_counter()
        try:
            conn.request("GET", route, headers=headers)
            resp = conn.getresponse()
            resp.read()
            if resp.status != 200:
                local_err += 1
        except Exception:
            local_err += 1
            try:
                conn.close()
            except Exception:
                pass
            conn = http.client.HTTPConnection(url.hostname, url.port, timeout=5)
            continue
        local.append((time.perf_counter() - t0) * 1000.0)
    conn.close()
    with lock:
        latencies.extend(local)
        errors.append(local_err)


def pctl(sorted_vals: list, p: float) -> float:
    if not sorted_vals:
        return float("nan")
    k = (len(sorted_vals) - 1) * p
    f, c = int(k), min(int(k) + 1, len(sorted_vals) - 1)
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def own_request_rate(instance_urls: list) -> dict:
    """nginx round-robins, so /metrics on the load-balanced URL only reflects whichever instance
    answers that one call. Query each instance's own port directly and sum, so the platform's
    own request count is not undercounted (Section 14C "bounded amplification")."""
    total = 0.0
    for base in instance_urls:
        conn_url = urllib.parse.urlparse(base)
        conn = http.client.HTTPConnection(conn_url.hostname, conn_url.port, timeout=5)
        try:
            conn.request("GET", "/metrics")
            text = conn.getresponse().read().decode()
            total += sum(float(line.rsplit(" ", 1)[1]) for line in text.splitlines() if line.startswith("chabagan_http_requests_total{"))
        finally:
            conn.close()
    return {"chabagan_http_requests_total_sum": total}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--route", default="/incidents")
    ap.add_argument("--concurrency", type=int, default=20)
    ap.add_argument("--duration", type=float, default=15.0)
    ap.add_argument("--instance-ports", default="8001,8002", help="direct ports of each API instance behind the load balancer, for an accurate own-request count")
    args = ap.parse_args()

    url = urllib.parse.urlparse(args.url)
    instance_urls = [f"http://{url.hostname}:{p}" for p in args.instance_ports.split(",") if p]
    before = own_request_rate(instance_urls)
    latencies: list = []
    errors: list = []
    lock = threading.Lock()
    stop_at = time.monotonic() + args.duration
    t_start = time.time()
    threads = [threading.Thread(target=worker, args=(url, args.route, stop_at, latencies, errors, lock)) for _ in range(args.concurrency)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.time() - t_start
    after = own_request_rate(instance_urls)

    latencies.sort()
    report = {
        "route": args.route,
        "method": "GET",
        "concurrency": args.concurrency,
        "duration_s": round(wall, 2),
        "requests": len(latencies),
        "errors": sum(errors),
        "throughput_rps": round(len(latencies) / wall, 1) if wall else None,
        "p50_ms": round(pctl(latencies, 0.50), 2),
        "p95_ms": round(pctl(latencies, 0.95), 2),
        "p99_ms": round(pctl(latencies, 0.99), 2),
        "max_ms": round(latencies[-1], 2) if latencies else None,
        "platform_requests_served_during_run": round(after["chabagan_http_requests_total_sum"] - before["chabagan_http_requests_total_sum"], 1),
        "tool": "scripts/drills/latency_report.py (stdlib http.client, N worker threads, closed-loop per thread)",
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
