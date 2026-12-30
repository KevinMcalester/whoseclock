"""Compare two logs and work out how far apart their clocks are, or say that it cannot be known.

Lines in both logs that mention the same uncommon things (an address, a port, a name) might describe the
same happening. Most such pairs are coincidences, and their time differences land anywhere. The pairs that
really are the same happening all have nearly the same time difference, so they pile up in one place. We
look for that pile, and then try hard to disbelieve it.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import median

WINDOW = 2.0          # seconds: how closely true matches must agree
MAX_PAIRS = 60_000    # rarest words first, so memory stays bounded
MAX_COMMON = 2_500    # a word seen this many times (in A times in B) says too little
MIN_MOMENTS = 5       # separate moments that must agree
BEAT = 2.0            # the pile must be this many times higher than the next best explanation
MOMENT = 10.0         # lines this close together count as one moment, so one burst cannot win a vote
PLACES = 200          # how many separate piles get a close look
MAX_DRIFT = 300e-6    # 300 parts per million, about 26 seconds a day


@dataclass
class Segment:
    """One stretch of B's clock: B showed `offset` seconds more than A, growing by `drift` per second."""
    offset: float
    drift: float
    start: float        # on B's clock
    end: float
    spread: float       # how far true matches stray from the line
    moments: int
    rival: int          # moments supporting the next best explanation
    examples: list = field(default_factory=list)
    mid: float = 0.0

    def at(self, t: float) -> float:
        return self.offset + self.drift * (t - self.mid)


@dataclass
class Result:
    a: str
    b: str
    status: str         # "ok" or "unknown"
    reason: str
    segments: list[Segment] = field(default_factory=list)


def candidate_pairs(A, B):
    ia, ib = defaultdict(list), defaultdict(list)
    for i, e in enumerate(A):
        for w in e.words:
            ia[w].append(i)
    for j, e in enumerate(B):
        for w in e.words:
            ib[w].append(j)
    shared = sorted((len(ia[w]) * len(ib[w]), w) for w in ia.keys() & ib.keys())
    pairs: dict[tuple[int, int], str] = {}
    for n, w in shared:
        if n > MAX_COMMON or len(pairs) + n > MAX_PAIRS:
            break
        for i in ia[w]:
            for j in ib[w]:
                pairs.setdefault((i, j), w)
    return pairs


def _moments(items) -> int:
    """Separate moments, counted on both clocks, and never more than there are distinct events."""
    return min(len({int(p[1] // MOMENT) for p in items}), len({int(p[2] // MOMENT) for p in items}),
               len({p[3] for p in items}), len({p[4] for p in items}))


def _piles(points, limit=8):
    """Highest non-overlapping piles. points: (difference, tA, tB, i, j, word), sorted by difference."""
    diffs = [p[0] for p in points]
    rough = []
    for k, d in enumerate(diffs):
        end = bisect_left(diffs, d + WINDOW)
        if end - k >= 3:
            rough.append((end - k, k, end))
    rough.sort(key=lambda r: -r[0])
    # Take the tallest window of each separate place, so one huge pile cannot crowd out the others. Then count
    # moments: a burst makes a pile tall without making it believable.
    places, taken = [], set()
    for n, k, e in rough:
        spot = int(diffs[k] // WINDOW)
        if not taken & {spot - 1, spot, spot + 1}:
            taken.add(spot)
            places.append((_moments(points[k:e]), n, k, e))
            if len(places) >= PLACES:
                break
    places.sort(reverse=True)
    return [(m, k, e) for m, _, k, e in places[:limit]]


def _stretches(piles, points):
    """Which pile explains which stretch of time. A clock that jumped makes one pile stop and another begin.

    Every moment votes for the piles it appears in; changing piles costs MIN_MOMENTS votes, so a few
    coincidences cannot invent a jump. Returns [(pile number, first time, last time)] in time order.
    """
    votes = [{int(p[2] // MOMENT) for p in points[k:e]} for _, k, e in piles]
    moments = sorted(set().union(*votes))
    score, back = [0.0] * len(piles), []
    for m in moments:
        top = max(range(len(piles)), key=score.__getitem__)
        came = [q if score[q] >= score[top] - MIN_MOMENTS else top for q in range(len(piles))]
        score = [(score[q] if came[q] == q else score[top] - MIN_MOMENTS) + (m in votes[q]) for q in range(len(piles))]
        back.append(came)
    q, runs = max(range(len(piles)), key=score.__getitem__), []
    for n in range(len(moments) - 1, -1, -1):
        if moments[n] in votes[q]:
            if runs and runs[-1][0] == q:
                runs[-1][1] = moments[n]
            else:
                runs.append([q, moments[n], moments[n]])
        q = back[n][q]
    return [(q, lo * MOMENT, (hi + 1) * MOMENT) for q, lo, hi in reversed(runs)]


def _fit(items, mid):
    """Straight line through the pile: median of slopes, then median level."""
    s = sorted(items, key=lambda p: p[2])
    third = max(1, len(s) // 3)
    lo, hi = s[:third], s[-third:]
    run = median(p[2] for p in hi) - median(p[2] for p in lo)
    slope = (median(p[6] for p in hi) - median(p[6] for p in lo)) / run if run > 3600 else 0.0
    if abs(slope) * run < 1.5:      # whole-second clocks wobble this much on their own, so it is not drift
        slope = 0.0
    level = median(p[6] - slope * (p[2] - mid) for p in s)
    off = sorted(abs(p[6] - level - slope * (p[2] - mid)) for p in s)
    return level, slope, off[int(0.95 * (len(off) - 1))]


def compare(A, B, name_a="A", name_b="B") -> Result:
    if not A or not B:
        return Result(name_a, name_b, "unknown", "one of the logs has no readable times")
    pairs = candidate_pairs(A, B)
    if len(pairs) < MIN_MOMENTS:
        return Result(name_a, name_b, "unknown", "the logs hardly mention any of the same things")
    mid = (B[0].t + B[-1].t) / 2
    base = [(B[j].t - A[i].t, A[i].t, B[j].t, i, j, w, B[j].t - A[i].t) for (i, j), w in pairs.items()]

    def tilt(rate):
        return sorted((p[0] - rate * (p[2] - mid), *p[1:]) for p in base)

    points = tilt(0.0)
    piles = _piles(points)
    length = B[-1].t - B[0].t
    if length * MAX_DRIFT > WINDOW / 2:
        # try clocks that run fast or slow; count roughly first, then look closely at the best few
        step = max(WINDOW / 2 / length, MAX_DRIFT / 60)
        n = int(MAX_DRIFT / step)
        flat = [(p[0], p[2] - mid) for p in base]
        rough = []
        for k in [s * m for m in range(1, n + 1) for s in (1, -1)]:
            d = sorted(x - k * step * t for x, t in flat)
            top = lo = 0
            for hi, x in enumerate(d):
                while x - d[lo] > WINDOW:
                    lo += 1
                top = max(top, hi - lo)
            rough.append((top, k))
        best = piles[0][0] if piles else 0
        for _, k in sorted(rough, reverse=True)[:6]:
            pts = tilt(k * step)
            pl = _piles(pts)
            if pl and pl[0][0] > max(best * 1.25, best + 3):
                points, piles, best = pts, pl, pl[0][0]
    if not piles or piles[0][0] < MIN_MOMENTS:
        return Result(name_a, name_b, "unknown", "too few moments agree on any one difference")

    segments, doubt = [], ""
    for q, lo, hi in _stretches(piles, points):
        inside = [[p for p in points[k:e] if lo <= p[2] < hi] for _, k, e in piles]
        items = inside[q]
        m = _moments(items)
        if m < MIN_MOMENTS:
            continue
        rival = max((_moments(o) for n, o in enumerate(inside) if n != q and o), default=0)
        if m < BEAT * rival:
            doubt = doubt or (f"two answers fit almost equally well ({m} moments against {rival}), as happens with "
                              "things that repeat on a schedule")
            continue
        words = Counter(p[5] for p in items)
        if len(words) < 3:
            continue
        seg_mid = (lo + hi) / 2
        level, slope, spread = _fit(items, seg_mid)
        rare = sorted(items, key=lambda p: (words[p[5]], abs(p[6] - level)))
        ex, seen = [], set()
        for p in rare:
            if int(p[2] // MOMENT) not in seen:
                seen.add(int(p[2] // MOMENT))
                ex.append((A[p[3]], B[p[4]], p[5]))
            if len(ex) == 3:
                break
        segments.append(Segment(level, slope, lo, hi, spread, m, rival, ex, seg_mid))
    if not segments:
        return Result(name_a, name_b, "unknown", doubt or "the agreement rests on only one or two repeated words")
    return Result(name_a, name_b, "ok", "", segments)
