"""A made-up office with a known truth: things happen, several devices write them down, each on its own clock."""
import random
from whoseclock.read import Event, words_of

T0 = 1_780_000_000.0


def world(seed=1, hours=8, clocks=(0.0, 0.0), rate=60, seen=0.5, late=0.8, noise=100, beat=0, pool=40):
    """clocks: per device a number, or a function true time -> error. Returns ({name: events}, {(name, line): true time}).

    rate: shared happenings an hour. seen: chance that a device writes one down. noise: unrelated lines an hour.
    beat: seconds between scheduled lines every device writes (0 = none). pool: how many different addresses exist.
    """
    r = random.Random(seed)
    ips = [f"10.0.{r.randrange(9)}.{i + 1}" for i in range(pool)]
    raw = {i: [] for i in range(len(clocks))}
    span = hours * 3600
    for _ in range(int(rate * hours)):
        t = T0 + r.random() * span
        text = f"{r.choice(ips)}:{r.randrange(1024, 65535)} user{r.randrange(12)}"
        for d in raw:
            if r.random() < seen:
                raw[d].append((t, t + r.random() * late, f"dev{d} saw {text}"))
    for d in raw:
        for _ in range(int(noise * hours)):
            t = T0 + r.random() * span
            raw[d].append((t, t, f"dev{d} note {r.choice(ips)}:{r.randrange(1024, 65535)} job{r.randrange(500)}"))
        for k in range(int(span / beat) if beat else 0):
            raw[d].append((T0 + k * beat, T0 + k * beat, "scheduled check-in nightly host-a"))
    logs, truth = {}, {}
    for d, items in raw.items():
        name, clock = f"dev{d}", clocks[d]
        err = clock if callable(clock) else (lambda t, c=clock: c)
        events = []
        for n, (true, wrote, text) in enumerate(sorted(items, key=lambda x: x[1]), 1):
            events.append(Event(round(wrote + err(wrote)), words_of(text), name, n, text))
            truth[name, n] = true
        logs[name] = sorted(events, key=lambda e: e.t)
    return logs, truth
