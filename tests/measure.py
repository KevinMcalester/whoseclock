"""Measure the tool on many made-up offices with a known truth. `python tests/measure.py [offices per case]`"""
import os
import sys
from concurrent.futures import ProcessPoolExecutor

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
from test_whoseclock import mistakes
from whoseclock.solve import Clocks
from world import T0, world

HALF = T0 + 4 * 3600
CASES = {
    "steady offset, easy": dict(clocks=(0, 437)),
    "steady offset, 2 in 10 events shared": dict(clocks=(0, -437), seen=0.3, noise=200),
    "steady offset, few addresses": dict(clocks=(0, 61), pool=4),
    "steady offset, up to 6 s late": dict(clocks=(0, 90), late=6.0),
    "clock runs 80 ppm fast": dict(clocks=(0, lambda t: 80e-6 * (t - T0)), hours=36, rate=30, noise=40),
    "clock jumps half way": dict(clocks=(0, lambda t: 5 if t < HALF else 305)),
    "small jump of 8 s": dict(clocks=(0, lambda t: 0 if t < HALF else 8)),
    "plus a scheduled line every 60 s": dict(clocks=(0, 130), beat=60),
    "nothing shared": dict(clocks=(0, 0), rate=0, pool=8),
    "only scheduled lines shared": dict(clocks=(0, 45), rate=0, noise=10, beat=60),
}


def one(job):
    name, seed = job
    spec = CASES[name]
    logs, truth = world(1000 + seed, **spec)
    c = Clocks(logs)
    r = c.results["dev0", "dev1"]
    said, wrong = mistakes(c, truth, seed, 2000)
    return name, r.status == "ok", said, wrong


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    rows = {k: [0, 0, 0] for k in CASES}
    with ProcessPoolExecutor(max_workers=max(1, min(4, (os.cpu_count() or 2) - 2))) as ex:
        for name, ok, said, wrong in ex.map(one, [(k, s) for k in CASES for s in range(n)]):
            r = rows[name]
            r[0] += ok
            r[1] += said
            r[2] += wrong
    print(f"{n} offices per case\n\n| Case | Gave an answer | Orderings given | Wrong |\n|---|---|---|---|")
    for k, (ok, said, wrong) in rows.items():
        print(f"| {k} | {ok} of {n} | {said:,} | {wrong} |")
