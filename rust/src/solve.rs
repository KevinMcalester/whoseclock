//! Puts every log on one clock, and is honest about which orderings that supports. Same rules as whoseclock/solve.py.
use crate::evidence::{Own, own};
use crate::matching::{Compared, Index, LateKind, Segment, compare, kind_of};
use crate::matching::{Kinds, partners};
use crate::parallel;
use crate::witness::{Row, unseen, without_partner};
use crate::read::{Event, Log};
use std::sync::Mutex;
use std::collections::{BTreeMap, BTreeSet, HashMap};

pub const DELAY: f64 = 2.0;

pub struct Odd {
    pub a: (usize, Event),
    pub b: (usize, Event),
    pub words: Vec<String>,
    pub gap: f64,
    pub strong: bool,
}

pub struct Change {
    pub pair: (usize, usize),
    pub size: f64,
    pub why: Vec<(usize, u32, &'static str)>,
}

pub struct Clocks<'a> {
    pub logs: &'a [Log],
    index: Vec<Index>,
    delay: f64,
    pub results: Vec<Compared>,
    links: Vec<Compared>,
    pub conflicts: BTreeSet<(usize, usize)>,
    pub own: Vec<Own>,
    pub agreeing: Vec<usize>,
    pub reference: usize,
    pub paths: BTreeMap<usize, Vec<usize>>,
    pub joined: Vec<Compared>,
    pub odd: Vec<Odd>,
    pub unseen: Vec<Row>,
    partner: Vec<Vec<bool>>,
    late: Mutex<HashMap<usize, HashMap<String, f64>>>,
}

fn pick(segments: &[Segment], t: f64) -> Option<&Segment> {
    segments.iter().find(|s| {
        let slack = (0.05 * (s.end - s.start)).min(600.0);
        s.start - slack <= t && t <= s.end + slack
    })
}

impl<'a> Clocks<'a> {
    pub fn new(logs: &'a [Log], trust: Option<usize>, delay: f64, threads: usize) -> Self {
        let n = logs.len();
        let index: Vec<Index> = parallel(&(0..n).collect::<Vec<_>>(), 4, |&i| Index::new(&logs[i].events, threads));
        let pairs: Vec<(usize, usize)> = (0..n).flat_map(|a| (a + 1..n).map(move |b| (a, b))).collect();
        let inner = (threads / pairs.len().min(threads)).max(1);
        let (results, own): (Vec<Compared>, Vec<Own>) = std::thread::scope(|s| {
            let own = s.spawn(|| parallel(&(0..n).collect::<Vec<_>>(), threads, |&i| own(&logs[i])));
            let r = parallel(&pairs, threads, |&(a, b)| compare(&logs[a].events, &logs[b].events, &index[a], &index[b], (a, b), inner));
            (r, own.join().expect("reading a log's own evidence"))
        });
        let links = results.iter().filter(|r| r.ok()).cloned().collect();
        let mut c = Clocks {
            logs, index, delay, results, links, conflicts: BTreeSet::new(), own, agreeing: Vec::new(), reference: 0,
            paths: BTreeMap::new(), joined: Vec::new(), odd: Vec::new(), unseen: Vec::new(), partner: Vec::new(), late: Mutex::default(),
        };
        c.conflicts = c.find_conflicts();
        let bad = c.conflicts.clone();
        c.links.retain(|l| !bad.contains(&(l.a, l.b)));
        c.agreeing = c.majority();
        c.reference = trust.or(c.agreeing.first().copied()).unwrap_or_else(|| c.most_linked());
        c.paths = c.find_paths();
        c.join(threads);
        (c.unseen, c.partner) = c.find_unseen(threads);
        c.odd = c.find_odd(threads);
        c
    }

    fn link(&self, a: usize, b: usize) -> Option<&Compared> {
        self.links.iter().find(|l| (l.a, l.b) == (a, b))
    }
    fn either(&self, a: usize, b: usize) -> Option<&Compared> {
        self.link(a, b).or_else(|| self.link(b, a))
    }

    fn error(&self, s: &Segment) -> f64 {
        s.spread + self.delay + s.late.iter().filter(|x| x.who.is_empty()).map(|x| x.shift.abs()).fold(0.0, f64::max)
    }

    /// Extra uncertainty for a line of a kind that its log is known to write down late.
    pub fn lateness(&self, log: usize, e: &Event) -> f64 {
        let mut all = self.late.lock().expect("one user at a time");
        let kinds = all.entry(log).or_insert_with(|| {
            let mut kinds: HashMap<String, f64> = HashMap::new();
            for l in &self.links {
                for LateKind { a, b, shift, who, .. } in l.segments.iter().flat_map(|s| &s.late) {
                    let kind = if *who == "a" && l.a == log { a } else if *who == "b" && l.b == log { b } else { continue };
                    let v = kinds.entry(kind.clone()).or_default();
                    *v = v.max(shift.abs());
                }
            }
            kinds
        });
        if kinds.is_empty() {
            return 0.0;
        }
        kinds.get(&kind_of(e, self.logs[log].events.len(), &self.index[log])).copied().unwrap_or(0.0)
    }

    /// Moves a time from one clock to another: (time, plus or minus), or nothing if that moment was not covered.
    fn step(&self, src: usize, dst: usize, t: f64) -> Option<(f64, f64)> {
        if let Some(l) = self.link(dst, src) {
            return pick(&l.segments, t).map(|s| (t - s.at(t), self.error(s)));
        }
        let mut found = None;
        for s in &self.link(src, dst)?.segments {
            let u = t + s.at(t + s.offset);
            if pick(std::slice::from_ref(s), u).is_some() {
                if found.is_some() {
                    return None; // two answers: the clock was set back over this moment
                }
                found = Some((u, self.error(s)));
            }
        }
        found
    }

    fn degree(&self, n: usize) -> usize {
        (0..self.logs.len()).filter(|&o| o != n && self.either(n, o).is_some()).count()
    }

    fn most_linked(&self) -> usize {
        // a clock whose own time service corrected it is a poor choice to measure the others by
        (0..self.logs.len()).max_by_key(|&n| {
            let d = self.degree(n);
            (self.own[n].corrected.is_empty() && d > 0, d, std::cmp::Reverse(n))
        }).unwrap_or(0)
    }

    /// For every log, the chain of links to the reference that adds the least uncertainty.
    fn find_paths(&self) -> BTreeMap<usize, Vec<usize>> {
        let n = self.logs.len();
        let mut paths = BTreeMap::from([(self.reference, vec![self.reference])]);
        let mut dist = vec![f64::INFINITY; n];
        let mut todo = vec![true; n];
        dist[self.reference] = 0.0;
        loop {
            let near = (0..n).filter(|&x| todo[x] && dist[x].is_finite());
            let Some(at) = near.min_by(|&x, &y| dist[x].total_cmp(&dist[y])) else { return paths };
            todo[at] = false;
            for x in 0..n {
                let Some(l) = self.either(at, x).filter(|_| todo[x]) else { continue };
                let d = dist[at] + l.segments.iter().map(|s| self.error(s)).fold(0.0, f64::max);
                if d < dist[x] {
                    dist[x] = d;
                    let mut p = vec![x];
                    p.extend(&paths[&at]);
                    paths.insert(x, p);
                }
            }
        }
    }

    /// Time on the reference clock, plus or minus, or nothing if it cannot be placed.
    pub fn corrected(&self, log: usize, mut t: f64) -> Option<(f64, f64)> {
        let mut err = 0.0;
        for w in self.paths.get(&log)?.windows(2) {
            let (u, e) = self.step(w[0], w[1], t)?;
            t = u;
            err += e;
        }
        Some((t, err))
    }

    /// Logs that match no single log well enough may still match all the placed ones together.
    fn join(&mut self, threads: usize) {
        while self.paths.len() >= 2 {
            let lonely: Vec<usize> = (0..self.logs.len()).filter(|n| !self.paths.contains_key(n) && !self.conflicts.iter().any(|p| p.0 == *n || p.1 == *n)).collect();
            if lonely.is_empty() {
                return;
            }
            let me = &*self;
            let mut events: Vec<Event> = me.paths.keys()
                .flat_map(|&n| me.logs[n].events.iter().filter_map(move |e| me.corrected(n, e.t).map(|p| Event { t: p.0, ..*e }))).collect();
            events.sort_by(|a, b| a.t.total_cmp(&b.t));
            let all = Index::new(&events, threads);
            let new: Vec<Compared> = lonely.iter().map(|&n| compare(&events, &self.logs[n].events, &all, &self.index[n], (self.reference, n), threads))
                .filter(Compared::ok).collect();
            if new.is_empty() {
                return;
            }
            self.links.extend(new.iter().cloned());
            self.joined.extend(new);
            self.paths = self.find_paths();
        }
    }

    /// Rows of lines that another log should have written down as well, but did not.
    fn find_unseen(&self, threads: usize) -> (Vec<Row>, Vec<Vec<bool>>) {
        let mut partner: Vec<Vec<bool>> = self.logs.iter().map(|l| vec![false; l.events.len()]).collect();
        let mut found = Vec::new();
        let mut kinds: Vec<Option<Kinds>> = self.logs.iter().map(|_| None).collect();
        for l in self.links.iter().filter(|l| !self.joined.iter().any(|j| j.b == l.b)) {
            let times = |n: usize, to: usize, moved: bool| -> Vec<Option<f64>> {
                let pieces: Vec<&[Event]> = self.logs[n].events.chunks(8192).collect();
                parallel(&pieces, threads, |p| p.iter().map(|e| self.step(n, to, e.t).map(|u| if moved { u.0 } else { e.t })).collect::<Vec<_>>()).concat()
            };
            let (ta, tb) = (times(l.a, l.b, false), times(l.b, l.a, true));
            let slack = l.segments.iter().map(|s| self.error(s) + s.late.iter().map(|x| x.shift.abs()).fold(0.0, f64::max)).fold(0.0, f64::max);
            let (sa, sb) = partners(&self.index[l.a], &self.index[l.b], &ta, &tb, slack, threads);
            for (n, o, t, u, seen) in [(l.a, l.b, &ta, &tb, &sa), (l.b, l.a, &tb, &ta, &sb)] {
                partner[n].iter_mut().zip(seen).for_each(|(x, y)| *x |= y);
                let k = kinds[n].get_or_insert_with(|| self.kinds(n, threads));
                found.extend(unseen(t, u, seen, k).into_iter().map(|r| (n, o, r)));
            }
        }
        let mut out: Vec<Row> = found.into_iter().filter_map(|(n, o, (kind, lines, total, seen))| {
            // another log may have seen what this one did not
            let mut left: Vec<u32> = lines.iter().filter(|&&i| !partner[n][i as usize]).map(|&i| self.logs[n].events[i as usize].line).collect();
            left.sort_unstable();
            (2 * left.len() > lines.len()).then_some(Row { log: n, by: o, kind, lines: left, total, seen })
        }).collect();
        let name = |n: usize| &self.logs[n].name;
        out.sort_by(|x, y| y.lines.len().cmp(&x.lines.len()).then_with(|| name(x.log).cmp(name(y.log))).then_with(|| name(x.by).cmp(name(y.by)))
            .then_with(|| x.kind.cmp(&y.kind)).then_with(|| x.lines.cmp(&y.lines)));
        (out, partner)
    }

    fn kinds(&self, n: usize, threads: usize) -> Kinds<'_> {
        let mut k = Kinds::new(&self.logs[n].events, &self.index[n]);
        k.prepare((0..self.logs[n].events.len() as u32).collect(), threads);
        k
    }

    fn find_odd(&self, threads: usize) -> Vec<Odd> {
        let mut found = Vec::new();
        let alone = parallel(&(0..self.logs.len()).collect::<Vec<_>>(), threads, |&n| without_partner(&self.logs[n].events, &self.partner[n], &mut self.kinds(n, 1)));
        let rare = |n: usize, h: u64| self.index[n].count(h) < 20.max(self.logs[n].events.len() / 50);
        for l in &self.links {
            if self.joined.iter().any(|j| j.b == l.b) {
                continue;
            }
            let mut same: Vec<(u32, u32, u64)> = self.index[l.a].once(&self.index[l.b]).into_iter().map(|(h, i, j)| (i, j, h)).collect();
            same.sort_unstable();
            for g in same.chunk_by(|x, y| (x.0, x.1) == (y.0, y.1)) {
                let (x, y) = (self.logs[l.a].events[g[0].0 as usize], self.logs[l.b].events[g[0].1 as usize]);
                let strong = g.len() >= 2;
                let mut more = Vec::new();
                if !strong {
                    if !alone[l.a].contains(&x.line) || !alone[l.b].contains(&y.line) {
                        continue;
                    }
                    more = x.words.iter().filter(|w| w.hash != g[0].2 && y.words.iter().any(|v| v.hash == w.hash) && rare(l.a, w.hash) && rare(l.b, w.hash))
                        .map(|w| w.text(&x)).collect();
                    if more.is_empty() {
                        continue;
                    }
                    more.sort();
                }
                let (Some(p), Some(q)) = (self.corrected(l.a, x.t), self.corrected(l.b, y.t)) else { continue };
                if (p.0 - q.0).abs() > (10.0 * (p.1 + q.1)).max(60.0) {
                    let mut words: Vec<String> = x.words.iter().filter(|w| g.iter().any(|s| s.2 == w.hash)).map(|w| w.text(&x)).collect();
                    words.sort();
                    words.extend(more);
                    found.push(Odd { a: (l.a, x), b: (l.b, y), words, gap: q.0 - p.0, strong });
                }
            }
        }
        found.sort_by(|x, y| y.gap.abs().total_cmp(&x.gap.abs()).then_with(|| self.logs[x.a.0].name.cmp(&self.logs[y.a.0].name))
            .then(x.a.1.line.cmp(&y.a.1.line)).then(x.b.1.line.cmp(&y.b.1.line)));
        found
    }

    /// Clocks that were changed while logging, and which log gives itself away.
    pub fn changes(&self) -> Vec<Change> {
        let mut out = Vec::new();
        for r in &self.results {
            for w in r.segments.windows(2) {
                let t = (w[0].end + w[1].start) / 2.0;
                let size = (w[1].at(t) - w[0].at(t)).abs();
                if size <= self.delay {
                    continue;
                }
                let near = (0.02 * size).max(3.0);
                let mut why = Vec::new();
                for n in [r.a, r.b] {
                    if let Some(c) = self.own[n].corrected.iter().find(|c| (c.1 - size).abs() <= near) {
                        why.push((n, c.0, "service"));
                    } else if let Some(s) = self.own[n].steps.iter().find(|s| s.1 <= size + near && s.1 >= size - near.max(600.0)) {
                        why.push((n, s.0, "back"));
                    }
                }
                out.push(Change { pair: (r.a, r.b), size, why });
            }
        }
        out
    }

    fn find_conflicts(&self) -> BTreeSet<(usize, usize)> {
        let (n, mut bad) = (self.logs.len(), BTreeSet::new());
        for a in 0..n {
            for b in a + 1..n {
                let Some(ab) = self.link(a, b) else { continue };
                for c in b + 1..n {
                    let (Some(bc), Some(ac)) = (self.link(b, c), self.link(a, c)) else { continue };
                    for s in &bc.segments {
                        let t = s.mid;
                        let via = t - s.at(t);
                        if let (Some(x), Some(y)) = (pick(&ab.segments, via), pick(&ac.segments, t)) {
                            let gap = ((via - x.at(via)) - (t - y.at(t))).abs();
                            if gap > s.spread + x.spread + y.spread + 3.0 * self.delay {
                                bad.extend([(a, b), (b, c), (a, c)]);
                            }
                        }
                    }
                }
            }
        }
        bad
    }

    /// Logs whose clocks agree, if they are more than half of at least three that could be compared.
    fn majority(&self) -> Vec<usize> {
        let linked: Vec<usize> = (0..self.logs.len()).filter(|&n| self.degree(n) > 0).collect();
        if linked.len() < 3 {
            return Vec::new();
        }
        let same = |a, b| self.either(a, b).is_some_and(|r| {
            r.segments.iter().all(|s| s.offset.abs() <= s.spread + self.delay && s.drift.abs() * (s.end - s.start) <= self.delay)
        });
        let mut best: Vec<usize> = Vec::new();
        for &n in &linked {
            let mut group = vec![n];
            for &o in &linked {
                if o != n && group.iter().all(|&g| same(o, g)) {
                    group.push(o);
                }
            }
            if group.len() > best.len() {
                best = group;
            }
        }
        // clocks that name the same time server are one voice: if that server is wrong, they all are
        let voices: BTreeSet<&str> = best.iter().map(|&n| if self.own[n].follows.is_empty() { self.logs[n].name.as_str() } else { self.own[n].follows.as_str() }).collect();
        if best.len() * 2 > linked.len() && voices.len() >= 2 { best } else { Vec::new() }
    }

    /// Which came first: -1 the first line, 1 the second, 0 cannot tell, and why.
    pub fn order(&self, x: (usize, &Event), y: (usize, &Event)) -> (i32, String) {
        let ahead = |a: f64, b: f64| if a < b { -1 } else { 1 };
        let (a, b) = (self.corrected(x.0, x.1.t), self.corrected(y.0, y.1.t));
        if x.0 == y.0 {
            if x.1.line == y.1.line {
                return (0, "that is the same line".into());
            }
            if self.links.iter().any(|l| (l.a == x.0 || l.b == x.0) && l.segments.len() > 1) {
                let (Some(a), Some(b)) = (a, b) else { return (0, "this clock may have jumped around these moments".into()) };
                if (a.0 - b.0).abs() <= a.1 + b.1 {
                    return (0, "too close together to be sure, since a clock here jumped".into());
                }
                return (ahead(a.0, b.0), "same log, after correcting the jump".into());
            }
            if x.1.t == y.1.t {
                return (0, "same log and same time".into());
            }
            return (ahead(x.1.t, y.1.t), "both are from the same clock".into());
        }
        for (e, c) in [(x, a), (y, b)] {
            if c.is_none() {
                return (0, format!("{} line {} is at a moment where its clock could not be checked", self.logs[e.0].name, e.1.line));
            }
        }
        let (a, b) = (a.unwrap(), b.unwrap());
        let (gap, need) = ((a.0 - b.0).abs(), a.1 + b.1 + self.lateness(x.0, x.1) + self.lateness(y.0, y.1));
        if gap <= need {
            return (0, format!("they are {gap:.1} s apart, and the clocks are only known to within {need:.1} s"));
        }
        (ahead(a.0, b.0), format!("{gap:.1} s apart after correction, known to within {need:.1} s"))
    }
}
