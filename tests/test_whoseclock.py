import json
import os
import random
import sys
import tempfile
import unittest

sys.path[:0] = [os.path.dirname(__file__), os.path.dirname(os.path.dirname(__file__))]
from whoseclock.cli import main
from whoseclock.match import compare
from whoseclock.read import read
from whoseclock.solve import Clocks
from world import T0, world


def mistakes(c, truth, seed=0, n=3000):
    """(said something, was wrong) over random pairs of lines from different logs."""
    r, ev, said, wrong = random.Random(seed), [e for l in c.logs.values() for e in l], 0, 0
    for _ in range(n):
        x, y = r.choice(ev), r.choice(ev)
        if x.source == y.source:
            continue
        v, _ = c.order(x, y)
        if v:
            said += 1
            wrong += (truth[x.source, x.line] < truth[y.source, y.line]) != (v < 0)
    return said, wrong


class Offsets(unittest.TestCase):
    def test_finds_offsets(self):
        for seed, off in enumerate((0, 7, -45, 900, -3600, 19800, 86400 * 3)):
            logs, truth = world(seed, clocks=(0, off))
            r = compare(*logs.values())
            self.assertEqual(r.status, "ok", (off, r.reason))
            self.assertEqual(len(r.segments), 1)
            self.assertAlmostEqual(r.segments[0].offset, off, delta=1.0)
            said, wrong = mistakes(Clocks(logs), truth)
            self.assertGreater(said, 1000)
            self.assertEqual(wrong, 0)

    def test_finds_drift(self):
        for seed, ppm in enumerate((50, -120, 250)):
            logs, truth = world(seed, hours=48, rate=30, noise=40, clocks=(0, lambda t, p=ppm: 100 + p * 1e-6 * (t - T0)))
            r = compare(*logs.values())
            self.assertEqual(r.status, "ok", r.reason)
            self.assertEqual(len(r.segments), 1)
            self.assertAlmostEqual(r.segments[0].drift * 1e6, ppm, delta=15)
            self.assertEqual(mistakes(Clocks(logs), truth)[1], 0)

    def test_finds_jumps(self):
        for seed, (a, b) in enumerate(((0, 300), (600, 0), (-40, 7200))):
            logs, truth = world(seed, clocks=(0, lambda t, a=a, b=b: a if t < T0 + 4 * 3600 else b))
            r = compare(*logs.values())
            self.assertEqual([round(s.offset / 2) for s in r.segments], [round(a / 2), round(b / 2)], r)
            said, wrong = mistakes(Clocks(logs), truth)
            self.assertGreater(said, 500)
            self.assertEqual(wrong, 0)


    def test_jump_in_a_busy_log(self):
        logs, truth = world(11, hours=8, rate=500, noise=50, pool=200, clocks=(0, lambda t: -900 if t < T0 + 3 * 3600 else 40))
        r = compare(*logs.values())
        self.assertEqual([round(s.offset / 2) for s in r.segments], [-450, 20], r.reason)
        self.assertEqual(mistakes(Clocks(logs), truth)[1], 0)


class Refusals(unittest.TestCase):
    def test_unrelated_logs(self):
        for seed in range(12):
            logs, _ = world(seed, rate=0, clocks=(0, 0), pool=10)
            self.assertEqual(compare(*logs.values()).status, "unknown", seed)

    def test_schedule_only(self):
        for beat in (30, 60, 300):
            logs, _ = world(3, rate=0, noise=5, clocks=(0, 90), beat=beat)
            self.assertEqual(compare(*logs.values()).status, "unknown", beat)

    def test_one_burst(self):
        logs, _ = world(4, rate=0, noise=0, clocks=(0, 0), beat=0)
        from whoseclock.read import Event, words_of
        for d, l in logs.items():
            off = 0 if d == "dev0" else 500
            l += [Event(T0 + off + i / 50, words_of(f"scan 10.0.0.9:{2000 + i}"), d, i + 1, "") for i in range(300)]
        self.assertEqual(compare(*logs.values()).status, "unknown")

    def test_few_shared_lines(self):
        logs, _ = world(5, rate=0.3, clocks=(0, 60))
        self.assertEqual(compare(*logs.values()).status, "unknown")


class Whose(unittest.TestCase):
    def test_majority_and_trust(self):
        logs, truth = world(6, clocks=(0, 0, 240))
        c = Clocks(logs)
        self.assertEqual(c.agreeing, ["dev0", "dev1"])
        self.assertEqual(mistakes(c, truth)[1], 0)
        c = Clocks(logs, trust="dev2")
        self.assertEqual(c.reference, "dev2")
        self.assertEqual(mistakes(c, truth)[1], 0)

    def test_two_logs_never_blame(self):
        logs, _ = world(7, clocks=(0, 240))
        self.assertEqual(Clocks(logs).agreeing, [])

    def test_an_unplaced_log_is_not_a_voter(self):
        logs, _ = world(7, clocks=(0, 0))
        stranger, _ = world(99, rate=0, clocks=(0,))
        logs["odd"] = stranger["dev0"]
        self.assertEqual(Clocks(logs).agreeing, [])

    def test_all_different(self):
        logs, _ = world(8, clocks=(0, 240, -500))
        self.assertEqual(Clocks(logs).agreeing, [])

    def test_close_lines_are_not_ordered(self):
        logs, _ = world(9, clocks=(0, 30))
        c = Clocks(logs)
        x = logs["dev0"][50]
        t = x.t + 30
        y = min(logs["dev1"], key=lambda e: abs(e.t - t))
        self.assertLess(abs(y.t - t), 60)
        if abs(y.t - t) < 1:
            self.assertEqual(c.order(x, y)[0], 0)


class Reading(unittest.TestCase):
    def write(self, name, text):
        p = os.path.join(self.dir.name, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def load(self, p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)

    def lines(self, p):
        with open(p, encoding="utf-8") as f:
            return sum(1 for _ in f)

    def test_formats(self):
        want = 1782993600.0   # 2026-07-02 12:00:00 UTC
        for name, line in {
            "a.log": "2026-07-02T12:00:00Z hello 10.0.0.1",
            "b.log": "2026-07-02 07:00:00,000 -0500 hello",
            "c.log": "Jul  2 12:00:00 host sshd[5]: hello",
            "d.log": '10.0.0.1 - - [02/Jul/2026:12:00:00 +0000] "GET / HTTP/1.1" 200 5',
            "e.json": '{"timestamp":"2026-07-02T07:00:00.000000-0500","src_ip":"10.0.0.1"}',
            "f.json": '{"ts":1782993600000,"x":"y"}',
            "g.log": "1782993600.000 hello",
            "h.log": "<34>1 2026-07-02T12:00:00Z host app - - hello",
            "i.csv": "time,what\n2026-07-02T12:00:00Z,hello",
        }.items():
            ev, skipped = read(self.write(name, line + "\n"), year=2026)
            self.assertEqual((len(ev), skipped), (1, 0), name)
            self.assertEqual(ev[0].t, want, name)

    def test_new_year(self):
        ev, _ = read(self.write("s.log", "Dec 31 23:59:58 h a\nJan  1 00:00:02 h b\n"), year=2026)
        self.assertEqual(ev[1].t - ev[0].t, 4)

    def test_junk(self):
        ev, skipped = read(self.write("j.log", "\ufeffhello\n{bad json\n\x00\x01\n2026-13-45T99:00:00Z x\n"))
        self.assertEqual((ev, skipped), ([], 4))

    def test_whole_program(self):
        logs, _ = world(10, clocks=(0, 0, 900))
        from whoseclock.cli import when
        args = [self.write(n + ".log", "".join(f"{when(e.t)} {e.raw}\n" for e in l)) for n, l in logs.items()]
        csv_, js = os.path.join(self.dir.name, "t.csv"), os.path.join(self.dir.name, "o.json")
        with open(os.devnull, "w") as null:
            old, sys.stdout = sys.stdout, null
            try:
                self.assertEqual(main([*args, "--timeline", csv_, "--json", js, "--first", "dev0.log:1", "dev2.log:200"]), 0)
            finally:
                sys.stdout = old
        self.assertEqual(self.load(js)["agreeing"], ["dev0.log", "dev1.log"])
        self.assertEqual(self.lines(csv_), 1 + sum(map(len, logs.values())))


if __name__ == "__main__":
    unittest.main()
