"""Put every log on one clock, and be honest about which orderings that supports."""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
from itertools import combinations

from .evidence import own
from .match import Result, Segment, compare, _kind
from .witness import partners, unseen, without_partner, words_by_line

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
        self.own = {n: own(ev) for n, ev in logs.items()}
        self._kinds: dict = {}
        self.links = {k: r for k, r in self.results.items() if r.status == "ok"}
        self.conflicts = self._conflicts()
        for pair in self.conflicts:             # links that contradict each other are not used
            self.links.pop(pair, None)
        self.agreeing = self._majority()
        self.trust = trust
        self.reference = trust or (self.agreeing[0] if self.agreeing else self._most_linked())
        self.paths = self._paths()
        self.joined = self._join()
        self.partner: dict[str, list[bool]] = {}
        self.unseen = self._unseen()
        self.odd = self._odd()

    # --- moving a time from one clock to another
    def _step(self, src: str, dst: str, t: float):
        """(time on dst's clock, plus or minus) or None when that moment was not covered."""
        if (dst, src) in self.links:
            s = _pick(self.links[(dst, src)].segments, t)
            return (t - s.at(t), self._error(s)) if s else None
        found = []
        for s in self.links[(src, dst)].segments:
            u = t + s.offset
            u = t + s.at(u)
            if _pick([s], u):
                found.append((u, self._error(s)))
        return found[0] if len(found) == 1 else None    # two answers: the clock was set back over this moment

    def _error(self, s: Segment) -> float:
        """How far off a corrected time may be. If some lines are late and we cannot say whose, any line might be."""
        return s.spread + self.delay + max((abs(x[2]) for x in s.late if not x[4]), default=0.0)

    def lateness(self, e) -> float:
        """Extra uncertainty for a line of a kind that its log is known to write down late."""
        if e.source not in self._kinds:
            kinds = {}
            for (a, b), r in self.links.items():
                for s in r.segments:
                    for ka, kb, shift, _, who in s.late:
                        if (who == "a" and a == e.source) or (who == "b" and b == e.source):
                            k = ka if who == "a" else kb
                            kinds[k] = max(kinds.get(k, 0.0), abs(shift))
            count = Counter(w for x in self.logs[e.source] for w in x.words) if kinds else {}
            self._kinds[e.source] = kinds, count
        kinds, count = self._kinds[e.source]
        return kinds.get(_kind(e, count, len(self.logs[e.source])), 0.0) if kinds else 0.0

    def _linked(self, a, b):
        return (a, b) in self.links or (b, a) in self.links

    def _most_linked(self):
        # a clock whose own time service corrected it is a poor choice to measure the others by
        return max(self.names, key=lambda n: (not self.own[n].corrected and any(self._linked(n, o) for o in self.names if o != n), sum(self._linked(n, o) for o in self.names if o != n), -self.names.index(n)))

    def _paths(self):
        """For every log, the chain of links to the reference that adds the least uncertainty."""
        def cost(a, b):
            r = self.links.get((a, b)) or self.links.get((b, a))
            return max(self._error(s) for s in r.segments) if r else None
        paths, dist, todo = {self.reference: [self.reference]}, {self.reference: 0.0}, set(self.names)
        while near := [n for n in self.names if n in todo and n in dist]:
            at = min(near, key=dist.__getitem__)
            todo.remove(at)
            for n in self.names:
                c = cost(at, n) if n in todo else None
                if c is not None and dist[at] + c < dist.get(n, float("inf")):
                    dist[n], paths[n] = dist[at] + c, [n, *paths[at]]
        return paths

    def _join(self) -> dict:
        """Logs that match no single log well enough may still match all the placed ones together."""
        joined: dict[str, Result] = {}
        while len(self.paths) >= 2:
            events = []
            for n in [x for x in self.names if x in self.paths]:
                for e in self.logs[n]:
                    if p := self.corrected(n, e.t):
                        events.append(replace(e, t=p[0]))
            events.sort(key=lambda e: e.t)
            new = {}
            for n in self.names:
                if n not in self.paths and n not in joined and not any(n in pair for pair in self.conflicts):
                    r = compare(events, self.logs[n], self.reference, n)
                    if r.status == "ok":
                        new[n] = r
            if not new:
                break
            for n, r in new.items():
                joined[n] = self.links[self.reference, n] = r
            self.paths = self._paths()
        return joined

    def _unseen(self) -> list:
        """Rows of lines that another log should have written down as well, but did not."""
        found = []
        self.partner = {n: [False] * len(self.logs[n]) for n in self.names}
        count = {n: Counter(w for e in self.logs[n] for w in e.words) for n in self.names}
        for (a, b), r in self.links.items():
            if b in self.joined:
                continue
            ea, eb = self.logs[a], self.logs[b]
            ta = [e.t if self._step(a, b, e.t) else None for e in ea]
            tb = [p[0] if (p := self._step(b, a, e.t)) else None for e in eb]
            slack = max(self._error(s) + max((abs(x[2]) for x in s.late), default=0.0) for s in r.segments)
            sa, sb = partners(words_by_line(ea, ta), words_by_line(eb, tb), ta, tb, slack)
            for n, o, ev, t, u, seen in ((a, b, ea, ta, tb, sa), (b, a, eb, tb, ta, sb)):
                self.partner[n] = [x or y for x, y in zip(self.partner[n], seen)]
                for row in unseen(ev, t, u, seen, lambda e: _kind(e, count[n], len(ev))):
                    found.append((n, o, *row))
        out = []
        for n, o, kind, lines, total, with_one in found:
            left = [i for i in lines if not self.partner[n][i]]     # another log may have seen what this one did not
            if 2 * len(left) > len(lines):
                out.append((n, o, kind, sorted(self.logs[n][i].line for i in left), total, with_one))
        return sorted(out, key=lambda f: (-len(f[3]), f[0], f[1], f[2], f[3]))

    def _odd(self) -> list:
        """Pairs of lines that share several things found nowhere else, yet lie far apart after correction.

        If both are of kinds that usually have a partner, and neither has one, then one thing found nowhere else and one
        other uncommon thing will do.
        """
        once, rare, alone = {}, {}, {}
        for n in self.names:
            count = Counter(w for e in self.logs[n] for w in e.words)
            many = max(20, len(self.logs[n]) // 50)
            rare[n] = {w for w, k in count.items() if k < many}
            alone[n] = without_partner(self.logs[n], self.partner[n], lambda e: _kind(e, count, len(self.logs[n])))
            once[n] = {w: e for e in self.logs[n] for w in e.words if count[w] == 1}
        found = []
        for a, b in self.links:
            if b in self.joined:
                continue
            pairs: dict[tuple[int, int], list] = {}
            for w in once[a].keys() & once[b].keys():
                x, y = once[a][w], once[b][w]
                pairs.setdefault((x.line, y.line), [x, y, []])[2].append(w)
            for x, y, words in pairs.values():
                strong = len(words) >= 2
                if not strong and x.line in alone[a] and y.line in alone[b]:
                    words = [*words, *sorted(w for w in x.words & y.words if w in rare[a] and w in rare[b] and w not in words)]
                if len(words) < 2:
                    continue
                p, q = self.corrected(a, x.t), self.corrected(b, y.t)
                if p and q and abs(p[0] - q[0]) > max(60.0, 10 * (p[1] + q[1])):
                    found.append((x, y, sorted(words) if strong else words, q[0] - p[0], strong))
        return sorted(found, key=lambda f: (-abs(f[3]), f[0].source, f[0].line, f[1].line))

    def changes(self):
        """Clocks that were changed while logging: (pair, seconds, [(log, line, how we know)]) for every jump."""
        out = []
        for (a, b), r in self.results.items():
            for s, u in zip(r.segments, r.segments[1:]):
                t = (s.end + u.start) / 2
                size = abs(u.at(t) - s.at(t))
                if size <= self.delay:
                    continue
                why = []
                for n in (a, b):
                    near = max(3.0, 0.02 * size)
                    for line, amount, _ in self.own[n].corrected:
                        if abs(amount - size) <= near:
                            why.append((n, line, "service"))
                            break
                    else:
                        for line, amount, *_ in self.own[n].steps:
                            if amount <= size + near and amount >= size - max(near, 600):
                                why.append((n, line, "back"))
                                break
                out.append(((a, b), size, why))
        return out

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
        # clocks that name the same time server are one voice: if that server is wrong, they all are
        voices = {self.own[n].follows or n for n in best}
        return best if len(best) * 2 > len(linked) and len(voices) >= 2 else []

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
        gap, need = abs(a[0] - b[0]), a[1] + b[1] + self.lateness(x) + self.lateness(y)
        if gap <= need:
            return 0, f"they are {gap:.1f} s apart, and the clocks are only known to within {need:.1f} s"
        return (-1 if a[0] < b[0] else 1), f"{gap:.1f} s apart after correction, known to within {need:.1f} s"
