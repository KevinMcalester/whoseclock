from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from . import __version__
from .match import WINDOW
from .read import read
from .solve import DELAY, Clocks


def when(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def amount(s: float) -> str:
    s = abs(s)
    if s < 60:
        return f"{s:.1f} s"
    d, rest = divmod(int(round(s)), 86400)
    h, rest = divmod(rest, 3600)
    m, sec = divmod(rest, 60)
    return " ".join(f"{v} {u}" for v, u in ((d, "d"), (h, "h"), (m, "min"), (sec, "s")) if v)


def timezone_like(s: float) -> bool:
    return abs(s) > 1700 and abs(s - round(s / 900) * 900) < 5


def describe(result, out):
    print(f"\n{result.a}  and  {result.b}", file=out)
    if result.status != "ok":
        print(f"  Cannot tell: {result.reason}.", file=out)
        return
    for n, s in enumerate(result.segments):
        word = "ahead of" if s.offset > 0 else "behind"
        rel = f"about the same as {result.a}" if abs(s.offset) <= max(0.5, s.spread) else f"{amount(s.offset)} {word} {result.a}"
        span = f" from {when(s.start)} to {when(s.end)}" if len(result.segments) > 1 else ""
        print(f"  {result.b} is {rel}{span}.", file=out)
        if s.drift:
            print(f"    It {'gains' if s.drift > 0 else 'loses'} {abs(s.drift) * 86400:.1f} s a day.", file=out)
        if timezone_like(s.offset):
            print("    That is close to a whole time zone step, so check the time zone settings first.", file=out)
        print(f"    {s.moments} separate moments agree; the next best explanation has {s.rival}.", file=out)
        for ea, eb, w in s.examples[:2]:
            print(f"    e.g. {ea.source} line {ea.line} {when(ea.t)[11:]}  =  {eb.source} line {eb.line} {when(eb.t)[11:]}  ({w})", file=out)
        for ka, kb, shift, m, late in s.late:
            if late:
                who, kind = (result.a, ka) if late == "a" else (result.b, kb)
                print(f"    {who} writes its \"{kind}\" lines about {amount(shift)} late ({m} moments). Allowed for.", file=out)
            else:
                print(f"    \"{ka}\" and \"{kb}\" lines sit {amount(shift)} away from the rest every time ({m} moments): one log "
                      "writes late, and it is not clear which. Added to the uncertainty.", file=out)
    if any(abs(b.at((a.end + b.start) / 2) - a.at((a.end + b.start) / 2)) > WINDOW
           for a, b in zip(result.segments, result.segments[1:])):
        print("  The difference changed part way: one of these two clocks was changed while logging.", file=out)


def summary(c: Clocks, out):
    print("\nWhose clock is wrong?", file=out)
    if c.conflicts:
        print("  Some pairs contradict each other, so they were not used: "
              + ", ".join(f"{a}/{b}" for a, b in sorted(c.conflicts)) + ".", file=out)
    if c.trust:
        print(f"  You told me to trust {c.trust}. Everything below is measured against it.", file=out)
    elif c.agreeing:
        print(f"  {', '.join(c.agreeing)} agree with each other, so they are probably right.", file=out)
        print("  That is a vote, not proof: clocks can agree and all be wrong.", file=out)
    elif not any(c.own[n].corrected for n in c.names):
        print("  The logs cannot say. They only show how far apart the clocks are.", file=out)
        print("  If you know one clock was right, name it with --trust.", file=out)
    for n in c.names:
        for line, size, t in c.own[n].corrected[:3]:
            print(f"  {n} was wrong: at line {line} ({when(t)}) its own time service corrected it by {amount(size)}.", file=out)
    for (a, b), size, why in c.changes():
        names = {n for n, _, _ in why}
        if len(names) == 1:
            n, line, how = why[0]
            if how == "back":
                print(f"  {n} is the one that changed by {amount(size)} (not {b if n == a else a}): its own times go back at line {line}.", file=out)
        elif not names:
            print(f"  {a} or {b} changed by {amount(size)}, and neither log shows which.", file=out)
    follow = {}
    for n in c.names:
        if c.own[n].follows:
            follow.setdefault(c.own[n].follows, []).append(n)
    for server, names in follow.items():
        if len(names) > 1:
            print(f"  {', '.join(names)} all follow the time server {server}, so together they count as one vote.", file=out)
    for n, r in c.joined.items():
        s = r.segments[0]
        print(f"  {n} matched no single log well enough, but it does match the others together: "
              f"{s.offset:+.1f} s against {c.reference} ({s.moments} moments).", file=out)
    for n in c.names:
        if n not in c.paths:
            print(f"  {n}: could not be placed. Do not compare its times with the others.", file=out)


def signs(c: Clocks, out):
    """Lines that do not fit. That can be a late write, a merged file or an edit: worth a look, not proof."""
    rows = []
    for n in c.names:
        for line, away in c.own[n].strays[:5]:
            rows.append(f"{n} line {line} is dated {amount(away)} {'later' if away > 0 else 'earlier'} than the lines around it.")
    for x, y, words, gap, strong in c.odd[:5]:
        rows.append(f"{x.source} line {x.line} and {y.source} line {y.line} share {', '.join(words[:3])}, "
                    f"{'found nowhere else, ' if strong else 'and have no partner at their own time, '}"
                    f"but are {amount(gap)} apart after correction.")
    for n, other, kind, lines, total, with_one in c.unseen[:5]:
        rows.append(f"{n} has {len(lines)} \"{kind}\" lines close together (line {lines[0]} to {lines[-1]}) that {other} never saw, "
                    f"while it saw {with_one} of all {total}.")
    if rows:
        print("\nLines worth a look (late, merged from elsewhere, or changed by someone; this is not proof):", file=out)
        for r in rows:
            print("  " + r, file=out)


def parse_place(text, logs):
    name, _, line = text.rpartition(":")
    if name not in logs or not line.isdigit():
        raise SystemExit(f"Use NAME:LINE with one of these names: {', '.join(logs)}")
    for e in logs[name]:
        if e.line == int(line):
            return e
    raise SystemExit(f"{name} line {line} has no readable time")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="whoseclock", description="Find out whose clock is wrong, from the logs alone. "
                                 "Your log files are only read, never changed or sent anywhere.")
    ap.add_argument("logs", nargs="+", metavar="LOG", help="a log file, or NAME=FILE")
    ap.add_argument("--trust", metavar="NAME", help="a log whose clock you know was right")
    ap.add_argument("--first", nargs=2, metavar=("NAME:LINE", "NAME:LINE"), help="which of two lines happened first?")
    ap.add_argument("--timeline", metavar="FILE.csv", help="write every line on one clock, with its uncertainty")
    ap.add_argument("--json", metavar="FILE.json", help="write the findings for other programs")
    ap.add_argument("--delay", type=float, default=DELAY, metavar="SECONDS",
                    help="how late a log may write something down (default %(default)s)")
    ap.add_argument("--late", action="append", default=[], metavar="NAME=SECONDS",
                    help="you know this log always writes things down this much late")
    ap.add_argument("--tz", type=float, default=0.0, metavar="HOURS", help="time zone of lines that do not say one (default UTC)")
    ap.add_argument("--year", type=int, help="year for logs that do not say one (default: from the file date)")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)
    if len(a.logs) < 2:
        ap.error("give at least two logs")
    if a.delay < 0:
        ap.error("--delay cannot be negative")
    tz, out, logs = timezone(timedelta(hours=a.tz)), sys.stdout, {}
    for item in a.logs:
        name, eq, path = item.partition("=")
        if not eq or os.path.exists(item):
            name, path = os.path.basename(item), item
        if name in logs:
            ap.error(f"two logs are called {name}; use NAME=FILE")
        try:
            logs[name], skipped = read(path, name, tz, a.year)
        except OSError as e:
            ap.error(f"cannot read {path}: {e.strerror}")
        ev = logs[name]
        span = f", {when(ev[0].t)} to {when(ev[-1].t)}" if ev else ""
        print(f"{name}: {len(ev)} lines{span}" + (f" ({skipped} lines without a readable time)" if skipped else ""), file=out)
    for item in a.late:
        name, _, sec = item.rpartition("=")
        try:
            sec = float(sec)
        except ValueError:
            name = ""
        if name not in logs:
            ap.error("--late needs NAME=SECONDS with the name of one of the logs")
        for e in logs[name]:
            e.t -= sec
    try:
        c = Clocks(logs, a.trust, a.delay)
    except ValueError as e:
        ap.error(str(e))
    for r in c.results.values():
        describe(r, out)
    summary(c, out)
    signs(c, out)

    if a.first:
        x, y = (parse_place(p, logs) for p in a.first)
        verdict, why = c.order(x, y)
        print("\nWhich came first?", file=out)
        first = {-1: f"{x.source} line {x.line}", 1: f"{y.source} line {y.line}"}.get(verdict)
        print(f"  {first} came first: {why}." if first else f"  Cannot tell: {why}.", file=out)
    if a.timeline:
        rows = []
        for n, ev in logs.items():
            for e in ev:
                p = c.corrected(n, e.t)
                rows.append((p[0] if p else e.t, p, e))
        rows.sort(key=lambda r: r[0])
        with open(a.timeline, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["corrected_utc", "plus_minus_s", "placed", "log", "line", "time_as_written_utc", "text"])
            for _, p, e in rows:
                # a leading = + - @ would run as a formula when the file is opened in a spreadsheet
                raw = "'" + e.raw if e.raw[:1] in "=+-@\t\r" else e.raw
                w.writerow([when(p[0]) if p else "", f"{p[1]:.1f}" if p else "", "yes" if p else "no", e.source, e.line, when(e.t), raw])
        print(f"\nWrote {a.timeline}. Rows marked placed=no sit at their own, unchecked time.", file=out)
    if a.json:
        doc = {"reference": c.reference, "trusted_by_user": bool(c.trust), "agreeing": c.agreeing,
               "unseen": [{"log": n, "by": o, "kind": k, "lines": l, "of": t, "seen": s} for n, o, k, l, t, s in c.unseen],
               "contradictions": sorted(map(list, c.conflicts)), "unplaced": [n for n in c.names if n not in c.paths],
               "own_evidence": {n: {"corrected_by_time_service": [[l, round(x, 3)] for l, x, _ in o.corrected],
                                    "set_back": [[l, round(x, 3)] for l, x, *_ in o.steps],
                                    "out_of_place": [[l, round(x, 3)] for l, x in o.strays], "time_server": o.follows}
                                for n, o in c.own.items()},
               "changes": [{"a": p[0], "b": p[1], "seconds": round(x, 3), "seen_in": [list(w) for w in why]} for p, x, why in c.changes()],
               "odd_pairs": [{"a": x.source, "a_line": x.line, "b": y.source, "b_line": y.line, "seconds": round(g, 3)}
                             for x, y, _, g, _ in c.odd],
               "pairs": [{"a": r.a, "b": r.b, "status": r.status, "reason": r.reason, "segments": [
                   {"b_minus_a_s": round(s.offset, 3), "drift_s_per_day": round(s.drift * 86400, 3), "from_utc": when(s.start),
                    "to_utc": when(s.end), "spread_s": round(s.spread, 3), "moments": s.moments, "next_best": s.rival,
                    "late_kinds": [[ka, kb, round(x, 3), m, w] for ka, kb, x, m, w in s.late]}
                   for s in r.segments]} for r in [*c.results.values(), *c.joined.values()]]}
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=2)
        print(f"\nWrote {a.json}.", file=out)
    return 0
