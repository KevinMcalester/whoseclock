//! Compares two logs and works out how far apart their clocks are, or says that it cannot be known.
//! The ideas are explained in whoseclock/match.py; this does the same sums with faster data structures:
//! words are 64-bit hashes kept sorted in 256 drawers, so two logs are matched by walking both lists once.
use crate::parallel;
use crate::read::{Event, Word};
use std::collections::{HashMap, HashSet};

pub const WINDOW: f64 = 2.0;
const MAX_PAIRS: usize = 60_000;
const MAX_COMMON: u64 = 2_500;
const MIN_MOMENTS: usize = 5;
const BEAT: f64 = 2.0;
const MOMENT: f64 = 10.0;
const PLACES: usize = 200;
const LATE: f64 = 120.0;
const MAX_DRIFT: f64 = 300e-6;
const DRAWERS: usize = 256;

#[derive(Clone, Debug)]
pub struct LateKind {
    pub a: String,
    pub b: String,
    pub shift: f64,
    pub moments: usize,
    pub who: &'static str,
}

#[derive(Clone)]
pub struct Segment {
    pub offset: f64,
    pub drift: f64,
    pub start: f64,
    pub end: f64,
    pub spread: f64,
    pub moments: usize,
    pub rival: usize,
    pub examples: Vec<(Event, Event, String)>,
    pub mid: f64,
    pub late: Vec<LateKind>,
}

impl Segment {
    pub fn at(&self, t: f64) -> f64 {
        self.offset + self.drift * (t - self.mid)
    }
}

#[derive(Clone)]
pub struct Compared {
    pub a: usize,
    pub b: usize,
    pub reason: String,
    pub segments: Vec<Segment>,
}

impl Compared {
    pub fn ok(&self) -> bool {
        !self.segments.is_empty()
    }
}

/// One drawer of a log's index: which lines mention each word.
#[derive(Default)]
struct Drawer {
    words: Vec<(u64, u32, u32)>, // hash, where its lines start, how many
    lines: Vec<u32>,
}

pub struct Index {
    drawers: Vec<Drawer>,
}

fn drawer(h: u64) -> usize {
    (h >> 56) as usize
}

impl Index {
    pub fn new(events: &[Event], threads: usize) -> Self {
        // Deal the words into drawers piece by piece, then sort every drawer on its own.
        let size = (events.len() / (threads * 2)).max(4096);
        let pieces: Vec<(usize, &[Event])> = events.chunks(size).enumerate().map(|(n, c)| (n * size, c)).collect();
        // hash and line number packed in one number, which sorts faster than a pair
        let dealt: Vec<Vec<Vec<u128>>> = parallel(&pieces, threads, |(first, c)| {
            let room = c.iter().map(|e| e.words.len()).sum::<usize>() * 5 / 4 / DRAWERS + 8;
            let mut out: Vec<Vec<u128>> = (0..DRAWERS).map(|_| Vec::with_capacity(room)).collect();
            for (i, e) in c.iter().enumerate() {
                for w in e.words {
                    out[drawer(w.hash)].push((w.hash as u128) << 32 | (first + i) as u128);
                }
            }
            out
        });
        let numbers: Vec<usize> = (0..DRAWERS).collect();
        let drawers = parallel(&numbers, threads, |&d| {
            let mut all: Vec<u128> = Vec::with_capacity(dealt.iter().map(|p| p[d].len()).sum());
            for p in &dealt {
                all.extend_from_slice(&p[d]);
            }
            all.sort_unstable();
            let mut out = Drawer { words: Vec::new(), lines: all.iter().map(|x| *x as u32).collect() };
            for (i, x) in all.iter().enumerate() {
                let h = (*x >> 32) as u64;
                match out.words.last_mut() {
                    Some(w) if w.0 == h => w.2 += 1,
                    _ => out.words.push((h, i as u32, 1)),
                }
            }
            out
        });
        std::mem::forget(dealt); // handing it back takes longer than the program has left to live
        Index { drawers }
    }
    pub fn count(&self, h: u64) -> usize {
        let w = &self.drawers[drawer(h)].words;
        w.binary_search_by_key(&h, |x| x.0).map_or(0, |i| w[i].2 as usize)
    }
    /// Words found on exactly one line of both logs: (hash, line in A, line in B).
    pub fn once(&self, other: &Index) -> Vec<(u64, u32, u32)> {
        let mut out = Vec::new();
        for (a, b) in self.drawers.iter().zip(&other.drawers) {
            walk(a, b, |i, j| {
                let (x, y) = (&a.words[i], &b.words[j]);
                if x.2 == 1 && y.2 == 1 {
                    out.push((x.0, a.lines[x.1 as usize], b.lines[y.1 as usize]));
                }
            });
        }
        out
    }
}

/// For both logs: which lines have a line in the other one that mentions the same thing at the same moment.
pub fn partners(a: &Index, b: &Index, ta: &[Option<f64>], tb: &[Option<f64>], slack: f64, threads: usize) -> (Vec<bool>, Vec<bool>) {
    let numbers: Vec<usize> = (0..DRAWERS).collect();
    let found = parallel(&numbers, threads, |&d| {
        let (da, db) = (&a.drawers[d], &b.drawers[d]);
        let (mut pa, mut pb) = (Vec::new(), Vec::new());
        let (mut la, mut lb): (Vec<(f64, u32)>, Vec<(f64, u32)>) = (Vec::new(), Vec::new());
        let place = |out: &mut Vec<(f64, u32)>, lines: &[u32], times: &[Option<f64>]| {
            out.clear();
            out.extend(lines.iter().filter_map(|&i| times[i as usize].map(|t| (t, i))));
            out.sort_unstable_by(|x, y| x.0.total_cmp(&y.0).then(x.1.cmp(&y.1)));
        };
        walk(da, db, |i, j| {
            let (x, y) = (&da.words[i], &db.words[j]);
            // lines that cannot be placed do not count, so first see whether the rest are few enough
            let placed = |w: &(u64, u32, u32), d: &Drawer, t: &[Option<f64>]| {
                let l = &d.lines[w.1 as usize..(w.1 + w.2) as usize];
                if x.2 as u64 * y.2 as u64 <= MAX_COMMON { 0 } else { l.iter().filter(|&&i| t[i as usize].is_some()).count() as u64 }
            };
            if placed(x, da, ta) * placed(y, db, tb) > MAX_COMMON {
                return;
            }
            place(&mut la, &da.lines[x.1 as usize..(x.1 + x.2) as usize], ta);
            place(&mut lb, &db.lines[y.1 as usize..(y.1 + y.2) as usize], tb);
            let mut lo = 0;
            for &(t, i) in &la {
                while lo < lb.len() && lb[lo].0 < t - slack {
                    lo += 1;
                }
                for &(_, j) in lb[lo..].iter().take_while(|p| p.0 <= t + slack) {
                    pa.push(i);
                    pb.push(j);
                }
            }
        });
        (pa, pb)
    });
    let (mut sa, mut sb) = (vec![false; ta.len()], vec![false; tb.len()]);
    for (pa, pb) in &found {
        pa.iter().for_each(|&i| sa[i as usize] = true);
        pb.iter().for_each(|&j| sb[j as usize] = true);
    }
    (sa, sb)
}

/// Every word two drawers have in common, found by walking both sorted lists once.
fn walk(a: &Drawer, b: &Drawer, mut each: impl FnMut(usize, usize)) {
    let (mut i, mut j) = (0, 0);
    while i < a.words.len() && j < b.words.len() {
        match a.words[i].0.cmp(&b.words[j].0) {
            std::cmp::Ordering::Less => i += 1,
            std::cmp::Ordering::Greater => j += 1,
            std::cmp::Ordering::Equal => {
                each(i, j);
                i += 1;
                j += 1;
            }
        }
    }
}

fn word_in(e: &Event, h: u64) -> Word {
    *e.words.iter().find(|w| w.hash == h).expect("the index only holds words of its own lines")
}

#[derive(Clone, Copy)]
struct Pair {
    diff: f64, // after taking out an assumed drift
    ta: f64,
    tb: f64,
    i: u32,
    j: u32,
    word: u64,
    real: f64,
}

struct Shared<'a> {
    prefix: u128,
    word: Word,
    lines_a: &'a [u32],
    lines_b: &'a [u32],
}

/// Pairs of lines that mention the same thing, rarest things first.
fn candidate_pairs(a: &[Event], b: &[Event], ia: &Index, ib: &Index, threads: usize) -> Vec<Pair> {
    let numbers: Vec<usize> = (0..DRAWERS).collect();
    let found: Vec<Vec<(u32, u32, u32)>> = parallel(&numbers, threads, |&d| {
        let mut out = Vec::new();
        walk(&ia.drawers[d], &ib.drawers[d], |i, j| {
            let n = ia.drawers[d].words[i].2 as u64 * ib.drawers[d].words[j].2 as u64;
            if n <= MAX_COMMON {
                out.push((n as u32, i as u32, j as u32));
            }
        });
        out
    });
    // Words in order of rarity. Usually the rarest ones fill the quota, so fetch those first and the rest only if needed.
    let mut tally = vec![0usize; MAX_COMMON as usize + 1];
    found.iter().flatten().for_each(|x| tally[x.0 as usize] += 1);
    let mut sum = 0;
    let enough = tally.iter().enumerate().position(|(n, c)| { sum += n * c; sum > 4 * MAX_PAIRS }).unwrap_or(MAX_COMMON as usize);
    let fetch = |from: usize, to: usize| {
        let mut by_n: Vec<Vec<(u64, &[u32], &[u32])>> = (from..=to).map(|_| Vec::new()).collect();
        for (d, v) in found.iter().enumerate() {
            let (da, db) = (&ia.drawers[d], &ib.drawers[d]);
            for &(n, i, j) in v.iter().filter(|x| (from..=to).contains(&(x.0 as usize))) {
                let (x, y) = (&da.words[i as usize], &db.words[j as usize]);
                by_n[n as usize - from].push((x.0, &da.lines[x.1 as usize..(x.1 + x.2) as usize], &db.lines[y.1 as usize..(y.1 + y.2) as usize]));
            }
        }
        by_n
    };
    let groups = fetch(1, enough).into_iter().chain((enough < MAX_COMMON as usize).then(|| ()).into_iter().flat_map(|_| fetch(enough + 1, MAX_COMMON as usize)));
    let mut seen: HashSet<u64, crate::Quick> = HashSet::with_capacity_and_hasher(MAX_PAIRS * 2, crate::Quick::default());
    let mut pairs = Vec::with_capacity(MAX_PAIRS);
    'all: for (n, group) in groups.enumerate() {
        let n = n + 1;
        let pieces: Vec<_> = group.chunks(4096).collect();
        let mut group: Vec<Shared> = parallel(&pieces, threads, |p| p.iter().map(|&(h, la, lb)| {
            let e = &a[la[0] as usize];
            let word = word_in(e, h);
            Shared { prefix: word.prefix(e), word, lines_a: la, lines_b: lb }
        }).collect::<Vec<_>>()).into_iter().flatten().collect();
        // Alphabetical order decides who goes first among equally rare words. Sort only as far as needed.
        let order = |x: &Shared, y: &Shared| x.prefix.cmp(&y.prefix).then_with(|| x.word.after_prefix(&a[x.lines_a[0] as usize], &y.word, &a[y.lines_a[0] as usize]));
        let mut done = 0;
        while done < group.len() {
            let want = ((MAX_PAIRS - pairs.len()) / n.max(1) + 1).max(1024);
            let rest = &mut group[done..];
            let take = want.min(rest.len());
            if take < rest.len() {
                rest.select_nth_unstable_by(take, order);
            }
            rest[..take].sort_unstable_by(order);
            for s in &rest[..take] {
                if pairs.len() + n > MAX_PAIRS {
                    break 'all;
                }
                for &i in s.lines_a {
                    for &j in s.lines_b {
                        if seen.insert((i as u64) << 32 | j as u64) {
                            let (ta, tb) = (a[i as usize].t, b[j as usize].t);
                            pairs.push(Pair { diff: tb - ta, ta, tb, i, j, word: s.word.hash, real: tb - ta });
                        }
                    }
                }
            }
            done += take;
        }
    }
    pairs
}

fn moment(t: f64) -> i64 {
    (t / MOMENT).floor() as i64
}

fn distinct<T: Ord>(mut v: Vec<T>) -> usize {
    v.sort_unstable();
    v.dedup();
    v.len()
}

/// Counts different small numbers by ticking boxes. A new count starts with a new tick, so nothing needs wiping.
#[derive(Default)]
struct Boxes {
    ticks: Vec<u32>,
    now: u32,
}

impl Boxes {
    fn count(&mut self, numbers: impl Iterator<Item = usize>) -> usize {
        self.now += 1;
        let mut n = 0;
        for x in numbers {
            if x >= self.ticks.len() {
                self.ticks.resize(x + x / 2 + 64, 0);
            }
            if self.ticks[x] != self.now {
                self.ticks[x] = self.now;
                n += 1;
            }
        }
        n
    }
}

/// Separate moments, counted on both clocks, and never more than there are distinct lines.
fn moments<'a>(items: impl Iterator<Item = &'a Pair> + Clone) -> usize {
    thread_local!(static BOXES: std::cell::RefCell<Boxes> = std::cell::RefCell::default());
    let (mut a, mut b, mut any) = (i64::MAX, i64::MAX, false);
    for p in items.clone() {
        a = a.min(moment(p.ta));
        b = b.min(moment(p.tb));
        any = true;
    }
    if !any {
        return 0;
    }
    BOXES.with_borrow_mut(|x| {
        let one = x.count(items.clone().map(|p| (moment(p.ta) - a) as usize));
        let two = x.count(items.clone().map(|p| (moment(p.tb) - b) as usize));
        one.min(two).min(x.count(items.clone().map(|p| p.i as usize))).min(x.count(items.clone().map(|p| p.j as usize)))
    })
}

type Pile = (usize, usize, usize); // moments, first, last

fn piles(points: &[Pair]) -> Vec<Pile> {
    let mut rough = Vec::new();
    let mut end = 0;
    for k in 0..points.len() {
        while end < points.len() && points[end].diff < points[k].diff + WINDOW {
            end += 1;
        }
        if end - k >= 3 {
            rough.push((end - k, k, end));
        }
    }
    rough.sort_by(|x, y| y.0.cmp(&x.0));
    let mut taken: HashSet<i64> = HashSet::new();
    let mut out: Vec<(usize, usize, usize, usize)> = Vec::new();
    for (n, k, e) in rough {
        if out.len() == 8 && n < out[7].0 {
            break; // a pile has at most as many moments as pairs, so no later one can get in
        }
        let spot = (points[k].diff / WINDOW).floor() as i64;
        if !(-1..=1).any(|d| taken.contains(&(spot + d))) {
            taken.insert(spot);
            out.push((moments(points[k..e].iter()), n, k, e));
            out.sort_by(|x, y| y.cmp(x));
            out.truncate(8);
            if taken.len() >= PLACES {
                break;
            }
        }
    }
    out.into_iter().map(|(m, _, k, e)| (m, k, e)).collect()
}

fn first_max(v: &[f64]) -> usize {
    (0..v.len()).fold(0, |b, i| if v[i] > v[b] { i } else { b })
}

/// Which pile explains which stretch of time: (pile, from, to) in time order.
fn stretches(piles: &[Pile], points: &[Pair]) -> Vec<(usize, f64, f64)> {
    let votes: Vec<HashSet<i64>> = piles.iter().map(|p| points[p.1..p.2].iter().map(|x| moment(x.tb)).collect()).collect();
    let mut all: Vec<i64> = votes.iter().flatten().copied().collect();
    all.sort_unstable();
    all.dedup();
    let jump = MIN_MOMENTS as f64;
    let (mut score, mut back) = (vec![0.0; piles.len()], Vec::with_capacity(all.len()));
    for m in &all {
        let top = first_max(&score);
        let came: Vec<usize> = (0..piles.len()).map(|q| if score[q] >= score[top] - jump { q } else { top }).collect();
        score = (0..piles.len()).map(|q| {
            (if came[q] == q { score[q] } else { score[top] - jump }) + if votes[q].contains(m) { 1.0 } else { 0.0 }
        }).collect();
        back.push(came);
    }
    let mut q = first_max(&score);
    let mut runs: Vec<(usize, i64, i64)> = Vec::new();
    for n in (0..all.len()).rev() {
        if votes[q].contains(&all[n]) {
            match runs.last_mut() {
                Some(r) if r.0 == q => r.1 = all[n],
                _ => runs.push((q, all[n], all[n])),
            }
        }
        q = back[n][q];
    }
    runs.into_iter().rev().map(|(q, lo, hi)| (q, lo as f64 * MOMENT, (hi + 1) as f64 * MOMENT)).collect()
}

fn median(mut v: Vec<f64>) -> f64 {
    let n = v.len();
    let (_, hi, _) = v.select_nth_unstable_by(n / 2, f64::total_cmp);
    let hi = *hi;
    if n % 2 == 1 {
        return hi;
    }
    let lo = v[..n / 2].iter().copied().fold(f64::MIN, f64::max);
    (lo + hi) / 2.0
}

/// Straight line through a pile: (level, slope, how far true matches stray).
fn fit(items: &[Pair], mid: f64) -> (f64, f64, f64) {
    let mut s = items.to_vec();
    s.sort_by(|x, y| x.tb.total_cmp(&y.tb));
    let third = (s.len() / 3).max(1);
    let (lo, hi) = (&s[..third], &s[s.len() - third..]);
    let tb = |v: &[Pair]| median(v.iter().map(|p| p.tb).collect());
    let real = |v: &[Pair]| median(v.iter().map(|p| p.real).collect());
    let run = tb(hi) - tb(lo);
    let mut slope = if run > 3600.0 { (real(hi) - real(lo)) / run } else { 0.0 };
    if slope.abs() * run < 1.5 {
        slope = 0.0;
    }
    let level = median(s.iter().map(|p| p.real - slope * (p.tb - mid)).collect());
    let mut off: Vec<f64> = s.iter().map(|p| (p.real - level - slope * (p.tb - mid)).abs()).collect();
    off.sort_unstable_by(f64::total_cmp);
    (level, slope, off[(0.95 * (off.len() - 1) as f64) as usize])
}

type Lines = HashSet<u32, crate::Quick>;

fn rival(other: &[Pair], items: &[Pair], known: (&Lines, &Lines), trusted: bool) -> usize {
    if !trusted {
        return moments(other.iter());
    }
    let later = other[0].diff > items[0].diff;
    moments(other.iter().filter(|p| {
        let (a, b) = (known.0.contains(&p.i), known.1.contains(&p.j));
        !((a && !b && later) || (b && !a && !later))
    }))
}

/// The tallest window in a list sorted by gap: (first, last + 1).
fn tallest(g: &[(f64, Pair)]) -> (usize, usize) {
    let (mut best, mut lo) = ((0, 0, 0), 0);
    for hi in 0..g.len() {
        while g[hi].0 - g[lo].0 > WINDOW {
            lo += 1;
        }
        best = best.max((hi - lo + 1, -(lo as i64), -(hi as i64)));
    }
    (-best.1 as usize, -best.2 as usize + 1)
}

/// Names kinds of lines by the plain words that many lines of a log share.
pub struct Kinds<'a> {
    events: &'a [Event],
    common: HashSet<u64, crate::Quick>,
    keys: Vec<u64>,
    of_line: Vec<u32>,
    by_key: HashMap<u64, u32, crate::Quick>,
    names: Vec<String>,
}

const NEW: u32 = u32::MAX;

impl<'a> Kinds<'a> {
    pub fn new(events: &'a [Event], index: &'a Index) -> Self {
        let many = 20.max(events.len() / 50) as u32;
        let common = index.drawers.iter().flat_map(|d| &d.words).filter(|w| w.2 >= many).map(|w| w.0).collect();
        Kinds { events, common, keys: vec![0; events.len()], of_line: vec![NEW; events.len()], by_key: HashMap::default(), names: Vec::new() }
    }
    pub fn name(&self, kind: usize) -> &str {
        &self.names[kind]
    }
    pub fn of(&mut self, line: u32) -> usize {
        let known = self.of_line[line as usize];
        if known != NEW {
            return known as usize;
        }
        let e = &self.events[line as usize];
        let key = match self.keys[line as usize] {
            0 => self.key(e),
            k => k,
        };
        let k = *self.by_key.entry(key).or_insert_with(|| {
            let plain: Vec<Word> = e.words.iter().copied().filter(|w| !w.has_digit() && self.common.contains(&w.hash)).collect();
            self.names.push(name_of(e, &plain));
            self.names.len() as u32 - 1
        });
        self.of_line[line as usize] = k;
        k as usize
    }
    /// The same number for lines with the same plain words, in any order. Never zero.
    fn key(&self, e: &Event) -> u64 {
        let plain = e.words.iter().filter(|w| !w.has_digit() && self.common.contains(&w.hash));
        plain.fold(0u64, |k, w| k.wrapping_add((w.hash ^ (w.hash >> 29)).wrapping_mul(0xBF58_476D_1CE4_E5B9))) | 1
    }
    /// Works out the keys of many lines at once, on all threads.
    pub fn prepare(&mut self, mut lines: Vec<u32>, threads: usize) {
        lines.sort_unstable();
        lines.dedup();
        let pieces: Vec<&[u32]> = lines.chunks(2048).collect();
        let keys = parallel(&pieces, threads, |p| p.iter().map(|&l| self.key(&self.events[l as usize])).collect::<Vec<_>>());
        for (l, k) in lines.iter().zip(keys.into_iter().flatten()) {
            self.keys[*l as usize] = k;
        }
    }
}

fn name_of(e: &Event, words: &[Word]) -> String {
    let mut w: Vec<String> = words.iter().map(|w| w.text(e)).collect();
    w.sort();
    w.join(" ")
}

pub fn kind_of(e: &Event, lines: usize, index: &Index) -> String {
    let many = 20.max(lines / 50);
    name_of(e, &e.words.iter().copied().filter(|w| !w.has_digit() && index.count(w.hash) >= many).collect::<Vec<_>>())
}

fn late(points: &[Pair], seg: &Segment, ka: &mut Kinds, kb: &mut Kinds, known: (&Lines, &Lines), usual: [&HashMap<usize, usize>; 2]) -> Vec<LateKind> {
    let mut groups: HashMap<u64, Vec<(f64, Pair)>, crate::Quick> = HashMap::default();
    for p in points {
        let gap = p.real - seg.at(p.tb);
        if gap.abs() <= LATE + WINDOW {
            groups.entry((ka.of(p.i) as u64) << 32 | kb.of(p.j) as u64).or_default().push((gap, *p));
        }
    }
    let mut found = Vec::new();
    for (key, mut g) in groups {
        let (a, b) = ((key >> 32) as usize, key as u32 as usize);
        if g.len() < MIN_MOMENTS {
            continue;
        }
        g.sort_by(|x, y| x.0.total_cmp(&y.0));
        let (lo, hi) = tallest(&g);
        let inside = &g[lo..hi];
        let shift = median(inside.iter().map(|x| x.0).collect());
        let m = moments(inside.iter().map(|x| &x.1));
        let common = moments(g.iter().filter(|x| x.0.abs() <= WINDOW).map(|x| &x.1));
        if shift.abs() <= WINDOW || m < MIN_MOMENTS || (m as f64) < BEAT * common as f64 || distinct(inside.iter().map(|x| x.1.word).collect()) < 3 {
            continue;
        }
        let new_a = inside.iter().filter(|x| !known.0.contains(&x.1.i)).count();
        let new_b = inside.iter().filter(|x| !known.1.contains(&x.1.j)).count();
        if (new_a.min(new_b) as f64) < 0.25 * inside.len() as f64 {
            continue;
        }
        let rest: Vec<(f64, Pair)> = g.iter().filter(|x| (x.0 - shift).abs() > 2.0 * WINDOW && x.0.abs() > WINDOW).copied().collect();
        if !rest.is_empty() {
            let (lo, hi) = tallest(&rest);
            if (m as f64) < BEAT * moments(rest[lo..hi].iter().map(|x| &x.1)) as f64 {
                continue;
            }
        }
        let used_a = usual[0].get(&a).is_some_and(|&n| n >= m);
        let used_b = usual[1].get(&b).is_some_and(|&n| n >= m);
        let who = if shift > 0.0 && used_a && !used_b { "b" } else if shift < 0.0 && used_b && !used_a { "a" } else { "" };
        found.push(LateKind { a: ka.names[a].clone(), b: kb.names[b].clone(), shift, moments: m, who });
    }
    found.sort_by(|x, y| y.moments.cmp(&x.moments).then_with(|| x.a.cmp(&y.a)).then_with(|| x.b.cmp(&y.b)));
    found
}

/// The pairs in order of their difference, after taking out a drift. `base` must be in order of its other fields.
fn tilt(base: &[Pair], rate: f64, mid: f64) -> Vec<Pair> {
    let mut keys: Vec<(u64, u32)> = base.iter().enumerate().map(|(n, p)| {
        let bits = (p.diff - rate * (p.tb - mid) + 0.0).to_bits();
        (if bits >> 63 == 1 { !bits } else { bits | 1 << 63 }, n as u32)
    }).collect();
    keys.sort_unstable();
    keys.iter().map(|k| {
        let p = base[k.1 as usize];
        Pair { diff: p.diff - rate * (p.tb - mid), ..p }
    }).collect()
}

/// Tries clocks that run fast or slow. Rates that cannot win are ruled out by counting boxes, without sorting.
fn drifting(base: &[Pair], mid: f64, length: f64, mut points: Vec<Pair>, mut found: Vec<Pile>, threads: usize) -> (Vec<Pair>, Vec<Pile>) {
    let step = (WINDOW / 2.0 / length).max(MAX_DRIFT / 60.0);
    let n = (MAX_DRIFT / step) as i64;
    let flat: Vec<(f64, f64)> = base.iter().map(|p| (p.diff, p.tb - mid)).collect();
    let rates: Vec<i64> = (1..=n).flat_map(|m| [m, -m]).collect();
    let (low, high) = flat.iter().fold((f64::MAX, f64::MIN), |(l, h), x| (l.min(x.0), h.max(x.0)));
    let slack = MAX_DRIFT * flat.iter().map(|x| x.1.abs()).fold(0.0, f64::max) + 2.0 * WINDOW;
    let first = ((low - slack) / WINDOW).floor() as i64;
    let boxes = ((high + slack) / WINDOW).floor() as i64 - first + 2;
    let mut bounds: Vec<(usize, i64)> = parallel(&rates, threads, |&k| {
        let at = |x: f64, t: f64| ((x - k as f64 * step * t) / WINDOW).floor() as i64;
        let top = if boxes < 4_000_000 {
            let mut c = vec![0u32; boxes as usize];
            flat.iter().for_each(|&(x, t)| c[(at(x, t) - first) as usize] += 1);
            c.windows(2).map(|w| w[0] + w[1]).max().unwrap_or(0) as usize
        } else {
            let mut v: Vec<i64> = flat.iter().map(|&(x, t)| at(x, t)).collect();
            v.sort_unstable();
            let mut lo = 0;
            (0..v.len()).map(|hi| { while v[hi] - v[lo] > 1 { lo += 1; } hi - lo + 1 }).max().unwrap_or(0)
        };
        (top, k)
    });
    bounds.sort_unstable_by(|x, y| y.cmp(x));
    let mut rough: Vec<(usize, i64)> = Vec::new();
    // Exact counts for the most promising rates, a handful at a time, until no other rate can reach the best six.
    for some in bounds.chunks(threads.clamp(6, 8)) {
        if rough.len() >= 6 && some[0].0 - 1 < rough[5].0 {
            break;
        }
        rough.extend(parallel(some, threads, |&(_, k)| {
            let mut d: Vec<f64> = flat.iter().map(|&(x, t)| x - k as f64 * step * t).collect();
            d.sort_unstable_by(f64::total_cmp);
            let (mut lo, mut top) = (0, 0);
            for hi in 0..d.len() {
                while d[hi] - d[lo] > WINDOW {
                    lo += 1;
                }
                top = top.max(hi - lo);
            }
            (top, k)
        }));
        rough.sort_unstable_by(|x, y| y.cmp(x));
    }
    rough.truncate(6);
    let mut best = found.first().map_or(0, |p| p.0);
    let enough = |best: usize| (best as f64 * 1.25).max(best as f64 + 3.0);
    // a pile has at most as many moments as pairs
    rough.retain(|r| (r.0 + 1) as f64 > enough(best));
    let tried = parallel(&rough, threads, |(_, k)| {
        let v = tilt(base, *k as f64 * step, mid);
        let p = piles(&v);
        (v, p)
    });
    for (v, p) in tried {
        if p.first().is_some_and(|x| x.0 as f64 > enough(best)) {
            best = p[0].0;
            (points, found) = (v, p);
        }
    }
    (points, found)
}

pub fn compare(a: &[Event], b: &[Event], ia: &Index, ib: &Index, names: (usize, usize), threads: usize) -> Compared {
    let unknown = |why: &str| Compared { a: names.0, b: names.1, reason: why.into(), segments: Vec::new() };
    if a.is_empty() || b.is_empty() {
        return unknown("one of the logs has no readable times");
    }
    let mut base = candidate_pairs(a, b, ia, ib, threads);
    if base.len() < MIN_MOMENTS {
        return unknown("the logs hardly mention any of the same things");
    }
    let mid = (b[0].t + b[b.len() - 1].t) / 2.0;
    let length = b[b.len() - 1].t - b[0].t;
    // both logs are in order of time, so order of line numbers is order of time as well
    base.sort_unstable_by_key(|p| (p.i, p.j));
    let mut points = tilt(&base, 0.0, mid);
    let mut found = piles(&points);
    if length * MAX_DRIFT > WINDOW / 2.0 {
        (points, found) = drifting(&base, mid, length, points, found, threads);
    }
    if found.first().is_none_or(|p| p.0 < MIN_MOMENTS) {
        return unknown("too few moments agree on any one difference");
    }
    let (mut segments, mut doubt) = (Vec::new(), String::new());
    let runs = stretches(&found, &points);
    let cut = |q: usize, lo: f64, hi: f64| -> Vec<Pair> { points[found[q].1..found[q].2].iter().filter(|p| lo <= p.tb && p.tb < hi).copied().collect() };
    let mains: Vec<Vec<Pair>> = runs.iter().map(|&(q, lo, hi)| cut(q, lo, hi)).collect();
    let paired = (distinct(points.iter().map(|p| p.i).collect()) as f64, distinct(points.iter().map(|p| p.j).collect()) as f64);
    let (mut ka, mut kb) = (Kinds::new(a, ia), Kinds::new(b, ib));
    ka.prepare(points.iter().map(|p| p.i).collect(), threads);
    kb.prepare(points.iter().map(|p| p.j).collect(), threads);
    for (n, &(q, lo, hi)) in runs.iter().enumerate() {
        let inside: Vec<Vec<Pair>> = (0..found.len()).map(|o| cut(o, lo, hi)).collect();
        let (mut first, mut chosen) = (0, None);
        for pick in std::iter::once(q).chain((0..found.len()).filter(|&o| o != q)) {
            let items = &inside[pick];
            let m = moments(items.iter());
            if m < MIN_MOMENTS || 2 * m < first {
                continue;
            }
            let known = || mains.iter().enumerate().flat_map(|(o, f)| if o == n { items.iter() } else { f.iter() });
            let known_a: Lines = known().map(|p| p.i).collect();
            let known_b: Lines = known().map(|p| p.j).collect();
            let trusted = (known_a.len() as f64 / paired.0).max(known_b.len() as f64 / paired.1) >= 0.5;
            let r = inside.iter().enumerate().filter(|(x, o)| *x != pick && !o.is_empty())
                .map(|(_, o)| rival(o, items, (&known_a, &known_b), trusted)).max().unwrap_or(0);
            if m as f64 >= BEAT * r as f64 {
                chosen = Some((pick, m, r, known_a, known_b));
                break;
            }
            if first == 0 {
                first = m;
                if doubt.is_empty() {
                    doubt = format!("two answers fit almost equally well ({m} moments against {r}), as happens with things that repeat on a schedule");
                }
            }
        }
        let Some((pick, m, r, known_a, known_b)) = chosen else { continue };
        let items = &inside[pick];
        let mut words: HashMap<u64, usize, crate::Quick> = HashMap::default();
        for p in items {
            *words.entry(p.word).or_default() += 1;
        }
        if words.len() < 3 {
            continue;
        }
        let seg_mid = (lo + hi) / 2.0;
        let (level, slope, spread) = fit(items, seg_mid);
        let mut rare: Vec<&Pair> = items.iter().collect();
        rare.sort_by(|x, y| words[&x.word].cmp(&words[&y.word]).then((x.real - level).abs().total_cmp(&(y.real - level).abs())));
        let (mut examples, mut seen) = (Vec::new(), HashSet::new());
        for p in rare {
            if seen.insert(moment(p.tb)) {
                let e = a[p.i as usize];
                examples.push((e, b[p.j as usize], word_in(&e, p.word).text(&e)));
                if examples.len() == 3 {
                    break;
                }
            }
        }
        let mut usual = [HashMap::new(), HashMap::new()];
        let mut times = HashSet::new();
        for p in items {
            for (side, k) in [ka.of(p.i), kb.of(p.j)].into_iter().enumerate() {
                if times.insert((side, k, moment(p.tb))) {
                    *usual[side].entry(k).or_insert(0) += 1;
                }
            }
        }
        let mut seg = Segment { offset: level, drift: slope, start: lo, end: hi, spread, moments: m, rival: r, examples, mid: seg_mid, late: Vec::new() };
        let here: Vec<Pair> = points.iter().filter(|p| lo <= p.tb && p.tb < hi).copied().collect();
        seg.late = late(&here, &seg, &mut ka, &mut kb, (&known_a, &known_b), [&usual[0], &usual[1]]);
        segments.push(seg);
    }
    if segments.is_empty() {
        return unknown(if doubt.is_empty() { "the agreement rests on only one or two repeated words" } else { &doubt });
    }
    Compared { a: names.0, b: names.1, reason: String::new(), segments }
}
