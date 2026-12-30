"""Do the Python and Rust versions say exactly the same? `python tests/same.py path/to/whoseclock [cases] [first case]`"""
import contextlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
from whoseclock.cli import main
import planted
from world import T0, world


def line(r, style, t, text):
    d = datetime.fromtimestamp(t, timezone.utc)
    if style == "iso":
        return f"{d:%Y-%m-%dT%H:%M:%S}Z {text}"
    if style == "offset":
        return f"[x] {(d - timedelta(hours=5)):%Y-%m-%d %H:%M:%S},{r.randrange(1000):03} -0500 {text}"
    if style == "syslog":
        return f"{d:%b} {d.day:2} {d:%H:%M:%S} host app[{r.randrange(9999)}]: {text}"
    if style == "apache":
        return f'10.0.0.7 - - [{d:%d/%b/%Y:%H:%M:%S} +0000] "GET /{text.replace(" ", "/")} HTTP/1.1" 200 {r.randrange(9999)}'
    if style == "epoch":
        return f"{t:.3f} {text}" if r.random() < 0.5 else f"{int(t * 1000)} {text}"
    if style == "json":
        a, _, b = text.partition(" ")
        return json.dumps({"n": r.randrange(9), "timestamp": d.isoformat(), "who": a, "x": {"what": [b, None, True, 1.5]}, "ts": "no"})
    return f'{d:%Y-%m-%d %H:%M:%S},"{text}, ""quoted""",{r.randrange(99)}'     # csv


JUNK = ["", "   ", "no time here", "{broken", '{"timestamp": 5}', "2026-13-45T99:00:00Z x", "Feb 30 10:00:00 h x", "\ufeff", "1234567890123456 x",
        '{"timestamp":"2026-06-01T00:00:00Z","a":"\\u00e9 10.0.0.1.5 \\n tab\\t 1.2.3.4:999999 5.6.7.8:80. ::-x-::"}', "caf\u00e9 \u0661\u0662\u0663",
        "chronyd[1]: Selected source 192.0.2.7 (x)", "x\x0by\x1cz", "[02/Jul/2026:12:00:00 +0000", "1782993600.5abc 10.0.0.1:5"]


def case(job):
    tool, seed = job
    r = random.Random(seed)
    n = r.choice((2, 2, 3, 4))
    jump = r.choice((0, 0, 300, -700))
    offs = [r.choice((0, 0, 40, -437, 3600)) for _ in range(n)]
    ppm = r.choice((0, 0, 90))
    clocks = [(lambda t, o=o, k=k: o + (jump if k == 1 and t > T0 + 7200 else 0) + (ppm * 1e-6 * (t - T0) if k == 0 else 0)) for k, o in enumerate(offs)]
    logs, _ = world(seed, hours=r.choice((3, 5, 12)), clocks=clocks, rate=r.choice((0, 5, 30, 60)), seen=r.choice((0.4, 0.8)),
                    late=r.choice((0.5, 3)), noise=r.choice((5, 40)), beat=r.choice((0, 0, 60, 300)), pool=r.choice((4, 40)))
    if r.random() < 0.4:
        way = r.choice(("entries typed in at the right place", "real entries copied to another time", "clock set back, entries added, clock restored"))
        made, _ = planted.logs(seed, way, r.choice((1, 3, 8, 15)), r.choice((0.8, 0.95, 0.99)))
        n, logs = 2, {"dev0": made["workstation"], "dev1": made["gateway"]}
    with tempfile.TemporaryDirectory() as d:
        args = []
        for name, events in logs.items():
            style = r.choice(("iso", "offset", "syslog", "apache", "epoch", "json", "csv"))
            rows = [line(r, style, e.t, e.raw) for e in sorted(events, key=lambda e: e.line)]
            if style != "csv":
                for _ in range(r.randrange(12)):
                    rows.insert(r.randrange(len(rows) + 1), r.choice(JUNK))
                if r.random() < 0.3:
                    rows.insert(len(rows) // 2, line(r, style, events[len(events) // 2].t, "chronyd[7]: System clock wrong by -300.5 seconds"))
                if r.random() < 0.2:
                    rows.insert(len(rows) // 3, rows[-1])
            else:
                rows.insert(0, "Time,what,n")
            p = os.path.join(d, name + (".csv" if style == "csv" else ".log"))
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.write(r.choice(("\n", "\r\n")).join(rows) + r.choice(("", "\n")))
            args.append(f"{name}={p}")
        args += ["--year", "2026"] + r.choice(([], [], ["--trust", "dev1"], ["--late", "dev0=3.5"], ["--delay", "5"], ["--tz", "-6"]))
        first = [f"dev{r.randrange(n)}:{logs['dev0'][r.randrange(len(logs['dev0']))].line}" for _ in range(2)]
        out = {}
        for who in ("py", "rs"):
            js, csv_, text = os.path.join(d, who + ".json"), os.path.join(d, who + ".csv"), io.StringIO()
            for extra in (["--first", *first], []):         # the two lines may not exist: then run without the question
                full = [*args, "--json", js, "--timeline", csv_, *extra]
                if who == "py":
                    try:
                        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(io.StringIO()):
                            code = main(full)
                    except SystemExit:
                        code = 1
                else:
                    p = subprocess.run([tool, *full], capture_output=True, text=True, encoding="utf-8")
                    code = p.returncode
                    text = io.StringIO(p.stdout)
                if code == 0:
                    break
                text = io.StringIO()
            if code:
                return seed, f"{who} stopped"
            with open(js, encoding="utf-8") as f, open(csv_, encoding="utf-8", newline="") as g:
                out[who] = (json.load(f), g.read(), text.getvalue().replace(who + ".json", "").replace(who + ".csv", "").replace("\r", ""))
    for part, a, b in zip(("findings", "timeline", "text"), out["py"], out["rs"]):
        if a != b:
            if part != "findings":
                a, b = a.splitlines(), b.splitlines()
                return seed, next((f"{part}: {x!r} / {y!r}" for x, y in zip(a, b) if x != y), f"{part}: {len(a)} or {len(b)} lines")
            return seed, "; ".join(f"{k}: {str(a[k])[:300]} / {str(b[k])[:300]}" for k in a if a[k] != b.get(k))
    return seed, ""


if __name__ == "__main__":
    tool, n = os.path.abspath(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 100
    start = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    with ProcessPoolExecutor(max(1, min(8, (os.cpu_count() or 2) - 2))) as ex:
        bad = 0
        for s, w in ex.map(case, [(tool, s) for s in range(start, start + n)]):
            if w:
                bad += 1
                print(f"case {s}: {w[:600]}", flush=True)
    print(f"{n - bad} of {n} cases are exactly the same")
    sys.exit(bool(bad))
