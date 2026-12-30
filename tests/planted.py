"""Fake entries planted in a log, the way it was suspected in a 2014 case: someone changes the machine's clock,
adds entries that blame somebody else, and puts the clock back. What does whoseclock notice?

    python tests/planted.py [tries]

Everything here is made up. Not every way can be noticed: a single false line looks just like one that the other log missed."""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from whoseclock.read import Event, words_of
from whoseclock.solve import Clocks

T0 = 1_780_000_000


def logs(seed, way, fakes, seen=0.8):
    r = random.Random(seed)
    own, gate = [], []                       # (time written, text, planted?) in the order written
    t = T0
    while t < T0 + 2 * 86400:
        t += r.expovariate(1 / 240)
        ip, port = f"198.51.100.{r.randint(2, 60)}", r.randint(20000, 60000)
        if r.random() < seen:
            own.append((t + r.uniform(0, 1), f"sshd accepted login from {ip} port {port}", False))
        if r.random() < seen:
            gate.append((t + r.uniform(0, 1), f"gateway passed {ip}:{port} to workstation", False))
        if r.random() < 0.5:
            own.append((t + r.uniform(1, 2), f"job {r.randint(100000, 999999)} started", False))
    own.sort(key=lambda x: x[0])
    back = T0 + r.uniform(0.2, 0.6) * 86400  # the time the fake entries claim
    bad, x = [], back
    for _ in range(fakes):
        x += r.uniform(1, 60)
        bad.append((x, f"sshd accepted login from 203.0.113.{r.randint(2, 60)} port {r.randint(20000, 60000)}", True))
    at = int(len(own) * r.uniform(0.75, 0.95))
    if way == "clock set back, entries added, clock restored":
        own[at:at] = bad
    elif way == "same, and the log ends there":
        own[at:] = bad
    elif way == "clock set back and left wrong":
        size = own[at][0] - back
        own[at:] = [(t - size, s, b) for t, s, b in own[at:]]
    elif way == "real entries copied to another time":
        share = [e for e in own[:at] if e[1].startswith("sshd") and any(e[1].split()[-1] in g[1] for g in gate)]
        for e in r.sample(share, fakes):
            i = own.index(e)
            own[i] = (e[0] + 7200, e[1], True)
        own.sort(key=lambda x: x[0])
    elif way == "entries typed in at the right place":
        own = sorted(own + bad, key=lambda x: x[0])
    make = lambda rows, name: sorted((Event(int(t), words_of(s), name, n, s) for n, (t, s, _) in enumerate(rows, 1)), key=lambda e: e.t)
    return {"workstation": make(own, "workstation"), "gateway": make(gate, "gateway")}, {n for n, x in enumerate(own, 1) if x[2]} or ({at + 1} if "left" in way else set())


def noticed(c, bad):
    o = c.own["workstation"]
    lines = {s[0] for s in o.steps} | {n for n, _ in o.strays}
    lines |= {(x if x.source == "workstation" else y).line for x, y, *_ in c.odd}
    lines |= {x for n, _, _, row, _, _ in c.unseen if n == "workstation" for x in row}
    return bool(lines & bad), len(lines - bad)


def one(job):
    """One try: (seed, way, fake entries, how much each log writes down)."""
    a, bad = logs(*job)
    return noticed(Clocks(a), bad)


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    from concurrent.futures import ProcessPoolExecutor
    print("| What was done to the log | Each log catches | Fake entries | Noticed | Wrongly pointed at |\n|---|---|---|---|---|")
    clock, typed, moved = "clock set back, entries added, clock restored", "entries typed in at the right place", "real entries copied to another time"
    plan = [("nothing", 0.8, 0), ("nothing", 0.99, 0), *((clock, 0.8, k) for k in (1, 3, 7, 40)), ("same, and the log ends there", 0.8, 3), ("clock set back and left wrong", 0.8, 0),
            *((typed, p, k) for p in (0.8, 0.99) for k in (1, 3, 5, 12)), *((moved, p, k) for p in (0.8, 0.99) for k in (1, 3))]
    with ProcessPoolExecutor(max(1, min(8, (os.cpu_count() or 2) - 2))) as ex:
        for way, seen, k in plan:
            got = list(ex.map(one, [(s, way, k, seen) for s in range(n)]))
            print(f"| {way} | {seen:.0%} | {k or '-'} | {sum(g[0] for g in got)} of {n} | {sum(g[1] for g in got)} lines |", flush=True)
