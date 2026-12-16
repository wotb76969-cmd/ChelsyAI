import os, sys, time, json, concurrent.futures, platform

sys.path.insert(0, os.getcwd())
from test_resilience094 import HostTests as T

T.setUpClass()
try:

    def one(i):
        start = time.perf_counter()
        status, d, _ = T.req("GET", "/me", T.tokens[i % 10])
        assert status == 200 and d["user"]["id"] == T.users[i % 10]["id"]
        return 1000 * (time.perf_counter() - start)

    start = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(10) as ex:
        timings = sorted(ex.map(one, range(1000)))
    duration = time.perf_counter() - start
    print(
        json.dumps(
            dict(
                profile="10 distinct Host sessions, real SQLite and loopback HTTP GET /api/v3/me, no inference",
                python=platform.python_version(),
                os=platform.platform(),
                cpu_count=os.cpu_count(),
                requests=len(timings),
                seconds=round(duration, 3),
                success=len(timings),
                p50_ms=round(timings[499], 2),
                p95_ms=round(timings[949], 2),
                p99_ms=round(timings[989], 2),
                max_ms=round(timings[-1], 2),
            ),
            indent=2,
        )
    )
finally:
    T.tearDownClass()
