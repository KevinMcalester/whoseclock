"""Put every log on one clock, and be honest about which orderings that supports."""
from __future__ import annotations

from collections import deque
from itertools import combinations

from .match import Result, Segment, compare

DELAY = 2.0     # seconds: the same happening may be written down this much later in one log than in another


def _pick(segments: list[Segment], t: float) -> Segment | None:
    """The stretch of clock that covers t. Between or outside stretches the clock was not checked."""
    for s in segments:
        slack = min(600.0, 0.05 * (s.end - s.start))
        if s.start - slack <= t <= s.end + slack:
            return s
    return None


class Clocks:
    def __init__(self, logs: dict[str, list], trust: str | None = None, delay: float = DELAY):
        self.logs, self.delay = logs, delay
        self.names = list(logs)
        if trust and trust not in logs:
            raise ValueError(f"no log called {trust!r}")
        self.results: dict[tuple[str, str], Result] = {
            (a, b): compare(logs[a], logs[b], a, b) for a, b in combinations(self.names, 2)}
        self.links = {k: r for k, r in self.results.items() if r.status == "ok"}
        self.conflicts = self._conflicts()
        for pair in self.conflicts:             # links that contradict each other are not used
            self.links.pop(pair, None)
        self.agreeing = self._majority()
        self.trust = trust
        self.reference = trust or (self.agreeing[0] if self.agreeing else self._most_linked())
        self.paths = self._paths()

    # --- moving a time from one clock to another
    def _step(self, src: str, dst: str, t: float):
        """(time on dst's clock, plus or minus) or None when that moment was not covered."""
        if (dst, src) in self.links:
            s = _pick(self.links[(dst, src)].segments, t)
            return (t - s.at(t), s.spread + self.delay) if s else None
        found = []
        for s in self.links[(src, dst)].segments:
            u = t + s.offset
            u = t + s.at(u)
            if _pick([s], u):
                found.append((u, s.spread + self.delay))
        return found[0] if len(found) == 1 else None    # two answers: the clock was set back over this moment

    def _linked(self, a, b):
        return (a, b) in self.links or (b, a) in self.links

    def _most_linked(self):
        return max(self.names, key=lambda n: (sum(self._linked(n, o) for o in self.names if o != n), -self.names.index(n)))

    def _paths(self):
        paths, queue = {self.reference: [self.reference]}, deque([self.reference])
        while queue:
            at = queue.popleft()
            for n in self.names:
                if n not in paths and self._linked(at, n):
                    paths[n] = [n, *paths[at]]
                    queue.append(n)
        return paths

    def corrected(self, source: str, t: float):
        """(time on the reference clock, plus or minus) or None if it cannot be placed."""
        path, err = self.paths.get(source), 0.0
        if not path:
            return None
        for src, dst in zip(path, path[1:]):
            step = self._step(src, dst, t)
            if step is None:
                return None
            t, err = step[0], err + step[1]
        return t, err

    # --- checks across three or more logs
    def _conflicts(self) -> set:
        bad = set()
        for a, b, c in combinations(self.names, 3):
            legs = [self.links.get((a, b)), self.links.get((b, c)), self.links.get((a, c))]
            if not all(legs):
                continue
            for s in legs[1].segments:
                t = s.mid                       # on c's clock
                via_b = t - s.at(t)
                ab, ac = _pick(legs[0].segments, via_b), _pick(legs[2].segments, t)
                if ab and ac:
                    gap = abs((via_b - ab.at(via_b)) - (t - ac.at(t)))
                    if gap > s.spread + ab.spread + ac.spread + 3 * self.delay:
                        bad |= {(a, b), (b, c), (a, c)}
        return bad

    def _majority(self) -> list[str]:
        """Logs whose clocks agree, if they are more than half of at least three that could be compared."""
        linked = [n for n in self.names if any(self._linked(n, o) for o in self.names if o != n)]
        if len(linked) < 3:
            return []

        def same(a, b):
            r = self.links.get((a, b)) or self.links.get((b, a))
            return bool(r) and all(abs(s.offset) <= s.spread + self.delay and abs(s.drift) * (s.end - s.start) <= self.delay
                                   for s in r.segments)
        best: list[str] = []
        for n in linked:
            group = [n]
            for o in linked:
                if o != n and all(same(o, g) for g in group):
                    group.append(o)
            if len(group) > len(best):
                best = group
        return best if len(best) * 2 > len(linked) else []

    # --- which came first
    def order(self, x, y):
        """(-1 x first, 1 y first, 0 cannot tell, explanation)"""
        if x.source == y.source:
            jumps = [r for k, r in self.links.items() if x.source in k and len(r.segments) > 1]
            if x.line == y.line:
                return 0, "that is the same line"
            if jumps:
                a, b = self.corrected(x.source, x.t), self.corrected(y.source, y.t)
                if not a or not b:
                    return 0, "this clock may have jumped around these moments"
                if abs(a[0] - b[0]) <= a[1] + b[1]:
                    return 0, "too close together to be sure, since a clock here jumped"
                return (-1 if a[0] < b[0] else 1), "same log, after correcting the jump"
            if x.t == y.t:
                return 0, "same log and same time"
            return (-1 if x.t < y.t else 1), "both are from the same clock"
        a, b = self.corrected(x.source, x.t), self.corrected(y.source, y.t)
        for e, c in ((x, a), (y, b)):
            if c is None:
                return 0, f"{e.source} line {e.line} is at a moment where its clock could not be checked"
        gap, need = abs(a[0] - b[0]), a[1] + b[1]
        if gap <= need:
            return 0, f"they are {gap:.1f} s apart, and the clocks are only known to within {need:.1f} s"
        return (-1 if a[0] < b[0] else 1), f"{gap:.1f} s apart after correction, known to within {need:.1f} s"
