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
LATE = 120.0          # seconds: how late a kind of line may be and still be recognised as late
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
    late: list = field(default_factory=list)    # (kind of line in A, in B, seconds from the rest, moments, who is late: a, b or "")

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
    return pairs, {w: len(v) for w, v in ia.items()}, {w: len(v) for w, v in ib.items()}


def _kind(e, used, n):
    """The plain words that many lines of this log share, such as "connection closed": what kind of line this is."""
    many = max(20, n // 50)
    return " ".join(sorted(w for w in e.words if used[w] >= many and not any(c.isdigit() for c in w)))


def _rival(other, items, known_a, known_b, trusted):
    """Moments that really speak for another explanation.

    Many logs write one happening twice, such as a connection opening and then closing. Paired up, those give a second
    pile in which one side's lines are already explained and the other side's are new. That is no rival. On a schedule
    both sides are already explained, so that still counts, and so does anything earlier than the main pile: nothing is
    written down before it happens. Only `trusted` piles, which explain most of a log, may wave rivals away like this.
    """
    if trusted:
        later = other[0][0] > items[0][0]
        other = [p for p in other if not ((p[3] in known_a and p[4] not in known_b and later)
                                          or (p[4] in known_b and p[3] not in known_a and not later))]
    return _moments(other) if other else 0


def _late(points, level_at, kinds, known_a, known_b, main_kinds):
    """Kinds of line that keep landing the same distance away from the rest: one log writes those down late."""
    groups = defaultdict(list)
    for p in points:
        gap = p[6] - level_at(p[2])
        if abs(gap) <= LATE + WINDOW:
            groups[kinds(p)].append((gap, p))
    found = []
    for k, g in groups.items():
        if len(g) < MIN_MOMENTS:
            continue
        g.sort(key=lambda x: x[0])
        gaps, best, lo = [x[0] for x in g], (0, 0, 0), 0
        for hi in range(len(gaps)):
            while gaps[hi] - gaps[lo] > WINDOW:
                lo += 1
            best = max(best, (hi - lo + 1, -lo, -hi))
        inside = g[-best[1]:-best[2] + 1]
        shift = median(x[0] for x in inside)
        m = _moments([x[1] for x in inside])
        usual = _moments([x[1] for x in g if abs(x[0]) <= WINDOW]) if any(abs(x[0]) <= WINDOW for x in g) else 0
        if abs(shift) <= WINDOW or m < MIN_MOMENTS or m < BEAT * usual or len({x[1][5] for x in inside}) < 3:
            continue
        rest = [x for x in g if abs(x[0] - shift) > 2 * WINDOW and abs(x[0]) > WINDOW]
        lo, tall = 0, (0, 0, 0)
        for hi in range(len(rest)):
            while rest[hi][0] - rest[lo][0] > WINDOW:
                lo += 1
            tall = max(tall, (hi - lo + 1, -lo, -hi))
        if rest and m < BEAT * _moments([x[1] for x in rest[-tall[1]:-tall[2] + 1]]):
            continue                    # nothing special about this distance
        # Whose lines are late? The side whose kind of line is otherwise never matched, if the shift says "later".
        n, new_a = len(inside), sum(x[1][3] not in known_a for x in inside)
        new_b = sum(x[1][4] not in known_b for x in inside)
        if min(new_a, new_b) < 0.25 * n:
            continue                    # the same happenings written twice, not late
        used_a, used_b = main_kinds[0].get(k[0], 0) >= m, main_kinds[1].get(k[1], 0) >= m
        who = "b" if shift > 0 and used_a and not used_b else "a" if shift < 0 and used_b and not used_a else ""
        found.append((*k, shift, m, who))
    return sorted(found, key=lambda f: (-f[3], f[0], f[1]))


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
    pairs, ia, ib = candidate_pairs(A, B)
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

        def tallest(d):
            d.sort()
            top = lo = 0
            for hi, x in enumerate(d):
                while x - d[lo] > WINDOW:
                    lo += 1
                top = max(top, hi - lo)
            return top

        # No pile can be higher than two neighbouring boxes together, so most rates are ruled out without sorting.
        bounds = []
        for k in [s * m for m in range(1, n + 1) for s in (1, -1)]:
            box = Counter([(x - k * step * t) // WINDOW for x, t in flat])
            bounds.append((max(c + box.get(b + 1, 0) for b, c in box.items()), k))
        rough = []
        for bound, k in sorted(bounds, reverse=True):
            if len(rough) >= 6 and bound - 1 < rough[5][0]:
                break
            rough.append((tallest([x - k * step * t for x, t in flat]), k))
            rough.sort(reverse=True)
        best = piles[0][0] if piles else 0
        for _, k in rough[:6]:
            pts = tilt(k * step)
            pl = _piles(pts)
            if pl and pl[0][0] > max(best * 1.25, best + 3):
                points, piles, best = pts, pl, pl[0][0]
    if not piles or piles[0][0] < MIN_MOMENTS:
        return Result(name_a, name_b, "unknown", "too few moments agree on any one difference")

    segments, doubt, runs = [], "", _stretches(piles, points)
    found = [[p for p in points[piles[q][1]:piles[q][2]] if lo <= p[2] < hi] for q, lo, hi in runs]
    paired_a, paired_b = len({p[3] for p in points}), len({p[4] for p in points})
    for n, (q, lo, hi) in enumerate(runs):
        inside = [[p for p in points[k:e] if lo <= p[2] < hi] for _, k, e in piles]
        first = 0
        # The tallest pile may itself be the second writing, so if it does not stand out, try the nearly as tall ones.
        for pick in sorted(range(len(piles)), key=lambda o: o != q):
            items = inside[pick]
            m = _moments(items) if items else 0
            if m < MIN_MOMENTS or 2 * m < first:
                continue
            known_a = {p[3] for o, f in enumerate(found) for p in (items if o == n else f)}
            known_b = {p[4] for o, f in enumerate(found) for p in (items if o == n else f)}
            trusted = max(len(known_a) / paired_a, len(known_b) / paired_b) >= 0.5
            rival = max((_rival(o, items, known_a, known_b, trusted) for x, o in enumerate(inside) if x != pick and o), default=0)
            if m >= BEAT * rival:
                break
            if not first:
                first = m
                doubt = doubt or (f"two answers fit almost equally well ({m} moments against {rival}), as happens with "
                                  "things that repeat on a schedule")
        else:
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
        seg = Segment(level, slope, lo, hi, spread, m, rival, ex, seg_mid)
        kinds = lambda p: (_kind(A[p[3]], ia, len(A)), _kind(B[p[4]], ib, len(B)))
        usual = [Counter(k for k, _ in {(kinds(p)[side], int(p[2] // MOMENT)) for p in items}) for side in (0, 1)]
        seg.late = _late([p for p in points if lo <= p[2] < hi], seg.at, kinds, known_a, known_b, usual)
        segments.append(seg)
    if not segments:
        return Result(name_a, name_b, "unknown", doubt or "the agreement rests on only one or two repeated words")
    return Result(name_a, name_b, "ok", "", segments)
