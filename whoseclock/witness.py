"""Lines that another log should have seen, but did not.

Once two clocks are lined up, most kinds of lines have a partner: the server writes down a login, and the firewall
writes down the same address and port at the same moment. A false line can carry a perfect time, but nobody else saw
it happen. One line without a partner means little, since logs miss things. A row of them, where nearly every other
line of that kind has one, is hard to explain by chance.
"""
from __future__ import annotations

from bisect import bisect_left
from math import ceil, log

USUAL = 0.5         # only kinds of lines that mostly have a partner can be missed
LEAST = 40          # lines of a kind needed to know what is usual
CHANCE = 0.01       # a row this unlikely to be chance, given how often partners are missing here, is reported
QUIET = 20          # if the other log was silent for this many times its usual gap, it says nothing about lines in between
MUCH = 2_500        # a word on so many pairs of lines tells nobody apart


def words_by_line(events, times):
    """Which lines (as numbers) mention each word, in order of corrected time. Lines that cannot be placed are left out."""
    index = {}
    for i in sorted((i for i, t in enumerate(times) if t is not None), key=lambda i: (times[i], i)):
        for w in events[i].words:
            index.setdefault(w, []).append(i)
    return index


def partners(ia, ib, ta, tb, slack):
    """For both logs: which lines have a line in the other one that mentions the same thing at the same moment."""
    seen_a, seen_b = [False] * len(ta), [False] * len(tb)
    for w in ia.keys() & ib.keys():
        la, lb = ia[w], ib[w]
        if len(la) * len(lb) > MUCH:
            continue
        lo = 0
        for i in la:
            while lo < len(lb) and tb[lb[lo]] < ta[i] - slack:
                lo += 1
            k = lo
            while k < len(lb) and tb[lb[k]] <= ta[i] + slack:
                seen_a[i] = seen_b[lb[k]] = True
                k += 1
    return seen_a, seen_b


def rows(lines, seen):
    """Rows of lines without a partner that are too long to be chance: lists of positions in `lines`.

    `lines` are all lines of one kind in order of time. Every line without a partner adds to a sum and every line with
    one takes away from it, by how much better "somebody added these" explains it than "this one was missed as usual".
    """
    n, missing = len(lines), sum(not seen[i] for i in lines)
    q = (missing + 1) / (n + 2)
    if n < LEAST or q > 1 - USUAL:
        return []
    # in whole thousandths, so that every computer gets the same sum
    up, down = round(1000 * log(0.95 / q)), round(1000 * log(0.05 / (1 - q)))
    need = ceil(1000 * log(n / CHANCE))
    found, total, start, best, end = [], 0, 0, 0, 0
    for k in [*range(n), None]:
        if k is not None:
            if total == 0:
                start = k
            total += down if seen[lines[k]] else up
            if total > best:
                best, end = total, k
        if k is None or total <= 0 or total < best - need:
            if best >= need:
                found.append([lines[x] for x in range(start, end + 1) if not seen[lines[x]]])
            total = best = 0
    return found


def unseen(ea, ta, tb, seen, kind):
    """Rows of lines in log A that B should have seen: (kind, positions, lines of that kind, how many have a partner)."""
    when = sorted(t for t in tb if t is not None)
    if len(when) < 2:
        return []
    quiet = max(60.0, QUIET * (when[-1] - when[0]) / len(when))
    kinds = {}
    for i in sorted((i for i, t in enumerate(ta) if t is not None), key=lambda i: (ta[i], i)):
        k = bisect_left(when, ta[i])
        if 0 < k < len(when) and when[k] - when[k - 1] <= quiet:    # B was there, and writing
            kinds.setdefault(kind(ea[i]), []).append(i)
    return [(name, r, len(kinds[name]), sum(seen[i] for i in kinds[name])) for name in sorted(kinds) for r in rows(kinds[name], seen)]


def without_partner(events, seen, kind):
    """Line numbers of lines without a partner, of kinds that usually have one."""
    if not any(seen):
        return set()
    kinds = {}
    for e, s in zip(events, seen):
        k = kinds.setdefault(kind(e), [0, 0, []])
        k[0] += 1
        k[1] += s
        if not s:
            k[2].append(e.line)
    return {n for total, with_one, lines in kinds.values() if total >= LEAST and with_one >= USUAL * total for n in lines}
