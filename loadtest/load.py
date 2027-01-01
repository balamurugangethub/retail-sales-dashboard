"""Load test: many simulated people using the Overview page at the same time.

Each simulated person loops over the six API calls the Overview page makes and the script reports
requests per second, response times (p50/p95/p99) and any errors. People share a pool of 5 demo
accounts, because the app hands out at most 5 demo accounts per address per hour.

    pip install aiohttp
    python loadtest/load.py http://127.0.0.1:5000 200 30          # 200 people for 30 seconds

Only point it at a copy of the app you own. Against the free Vercel site keep it small (for example
20 people for 20 seconds): every request counts toward the free plan's monthly allowance.
"""
import asyncio
import sys
import time

import aiohttp  # pylint: disable=import-error

CALLS = ["/api/meta", "/api/kpis", "/api/by-store", "/api/trend", "/api/categories", "/api/top-products"]


async def demo_cookie(base):
    jar = aiohttp.CookieJar(unsafe=True)
    async with aiohttp.ClientSession(cookie_jar=jar) as one:
        await one.post(base + "/api/consent", json={"accept": True})
        async with one.post(base + "/api/auth/demo") as r:
            if r.status != 200:
                return None
    return "; ".join(f"{c.key}={c.value}" for c in jar)


async def person(session, base, cookie, stop, results):
    while time.time() < stop:
        for path in CALLS:
            started = time.perf_counter()
            try:
                async with session.get(base + path, headers={"Cookie": cookie}) as r:
                    await r.read()
                    outcome = r.status
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                outcome = type(e).__name__
            results.append((time.perf_counter() - started, outcome))


async def main(base, people, seconds, accounts=5):
    cookies = [c for c in [await demo_cookie(base) for _ in range(accounts)] if c]
    if not cookies:
        sys.exit("Could not start a demo account; is the app running with sign-in switched on?")
    results = []
    connector = aiohttp.TCPConnector(limit=0)
    async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=30)) as session:
        stop = time.time() + seconds
        await asyncio.gather(*(person(session, base, cookies[i % len(cookies)], stop, results) for i in range(people)))
    times = sorted(t for t, _ in results)
    outcomes = {}
    for _, o in results:
        outcomes[o] = outcomes.get(o, 0) + 1

    def pct(q):
        return times[min(len(times) - 1, int(q * len(times)))] * 1000
    print(f"people={people} requests={len(times)} per_second={len(times) / seconds:.0f} "
          f"p50={pct(.5):.0f}ms p95={pct(.95):.0f}ms p99={pct(.99):.0f}ms outcomes={outcomes}")


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1].rstrip("/"), int(sys.argv[2]), int(sys.argv[3])))
