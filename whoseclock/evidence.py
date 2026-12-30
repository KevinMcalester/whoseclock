"""What one log says about its own clock, without looking at any other log.

A log is written from top to bottom. If its times suddenly go back while the lines go on, that clock was set
back. And many machines write down when their time service corrects them, which is the clock itself saying that
it was wrong.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

BACK = 5.0          # seconds: smaller steps back are ordinary, because programs do not write in perfect order
AHEAD = 8           # lines looked at to see whether a step back lasts
STEP = re.compile(r"(?:clock wrong by|clock was stepped by|time reset|time stepped by|step time server \S+ offset)"
                  r"\s+([+-]?\d+(?:\.\d+)?)\s*s", re.I)
FOLLOWS = re.compile(r"(?:selected source|synchroni[sz](?:ed|ation) to(?: time server)?)\s+([\w.:-]+)", re.I)


@dataclass
class Own:
    steps: list = field(default_factory=list)       # (line, seconds the clock went back, time before, time after)
    corrected: list = field(default_factory=list)   # (line, seconds, time): the time service said so
    strays: list = field(default_factory=list)      # (line, seconds away from its neighbours)
    follows: str = ""                               # the time server it names, if it only names one


def own(events) -> Own:
    found, servers = Own(), set()
    for e in events:
        if m := STEP.search(e.raw):
            if abs(float(m.group(1))) >= 1:
                found.corrected.append((e.line, abs(float(m.group(1))), e.t))
        if m := FOLLOWS.search(e.raw):
            servers.add(re.sub(r":123$", "", m.group(1)).rstrip(".:").lower())
    found.corrected.sort()
    found.follows = servers.pop() if len(servers) == 1 else ""
    seq = sorted(events, key=lambda e: e.line)
    if len(seq) < 2 * AHEAD:
        return found
    down = sum(b.t < a.t for a, b in zip(seq, seq[1:]))
    if down > len(seq) * 0.5:           # newest first
        seq.reverse()
    steps, strays = [], []
    top, before, top_at = seq[0].t, seq[0].t, 0     # latest time so far, the one before it, and where it was
    for i in range(1, len(seq)):
        t = seq[i].t
        if t < top - BACK:
            if top_at == i - 1 and i > 1 and t >= before - BACK:    # the line above was the odd one
                strays.append((seq[i - 1].line, top - before))
                top, top_at = max(before, t), i
                continue
            later = seq[i:i + AHEAD]
            if len(later) >= 3 and all(e.t < top - BACK / 2 for e in later):
                steps.append((seq[i].line, top - t, top, t))
                top = before = t
                top_at = i
            else:
                strays.append((seq[i].line, t - top))
        elif t > top:
            top, before, top_at = t, top, i
    # a few lines in a row that are out of place are one happening, not several
    groups = sum(k == 0 or abs(s[0] - strays[k - 1][0]) > 1 for k, s in enumerate(strays))
    if len(steps) + groups <= max(3, len(seq) // 200):     # otherwise this log simply is not in order
        found.steps, found.strays = steps, strays
    return found
