//! Lines that another log should have seen, but did not. Same rules as whoseclock/witness.py.
use crate::matching::Kinds;
use crate::read::Event;
use std::collections::HashSet;

const USUAL: f64 = 0.5;
const LEAST: usize = 40;
const CHANCE: f64 = 0.01;
const QUIET: f64 = 20.0;

pub struct Row {
    pub log: usize,
    pub by: usize,
    pub kind: String,
    pub lines: Vec<u32>,
    pub total: usize,
    pub seen: usize,
}

/// Positions of the lines that can be placed, in order of time.
fn in_order(times: &[Option<f64>]) -> Vec<(f64, u32)> {
    let mut v: Vec<(f64, u32)> = times.iter().enumerate().filter_map(|(i, t)| t.map(|t| (t, i as u32))).collect();
    if !v.is_sorted_by(|x, y| x.0 <= y.0) {
        v.sort_by(|x, y| x.0.total_cmp(&y.0).then(x.1.cmp(&y.1)));
    }
    v
}

/// Rows of lines without a partner that are too long to be chance (explained in witness.py).
fn rows(lines: &[u32], seen: &[bool]) -> Vec<Vec<u32>> {
    let n = lines.len();
    let missing = lines.iter().filter(|&&i| !seen[i as usize]).count();
    let q = (missing + 1) as f64 / (n + 2) as f64;
    if n < LEAST || q > 1.0 - USUAL {
        return Vec::new();
    }
    let up = (1000.0 * (0.95 / q).ln()).round_ties_even() as i64;
    let down = (1000.0 * (0.05 / (1.0 - q)).ln()).round_ties_even() as i64;
    let need = (1000.0 * (n as f64 / CHANCE).ln()).ceil() as i64;
    let (mut found, mut total, mut start, mut best, mut end) = (Vec::new(), 0i64, 0, 0i64, 0);
    for k in 0..=n {
        if k < n {
            if total == 0 {
                start = k;
            }
            total += if seen[lines[k] as usize] { down } else { up };
            if total > best {
                (best, end) = (total, k);
            }
        }
        if k == n || total <= 0 || total < best - need {
            if best >= need {
                found.push(lines[start..=end].iter().copied().filter(|&i| !seen[i as usize]).collect());
            }
            (total, best) = (0, 0);
        }
    }
    found
}

/// Rows of lines in one log that the other should have seen: (kind, positions, lines of that kind, how many have a partner).
pub fn unseen(ta: &[Option<f64>], tb: &[Option<f64>], seen: &[bool], kinds: &mut Kinds) -> Vec<(String, Vec<u32>, usize, usize)> {
    let when = in_order(tb);
    if when.len() < 2 {
        return Vec::new();
    }
    let quiet = (QUIET * (when[when.len() - 1].0 - when[0].0) / when.len() as f64).max(60.0);
    let mut groups: Vec<Vec<u32>> = Vec::new();
    let mut k = 0;
    for (t, i) in in_order(ta) {
        while k < when.len() && when[k].0 < t {
            k += 1;
        }
        if k > 0 && k < when.len() && when[k].0 - when[k - 1].0 <= quiet {
            let g = kinds.of(i);
            if g >= groups.len() {
                groups.resize_with(g + 1, Vec::new);
            }
            groups[g].push(i);
        }
    }
    let mut names: Vec<(&str, usize)> = (0..groups.len()).filter(|&g| !groups[g].is_empty()).map(|g| (kinds.name(g), g)).collect();
    names.sort_unstable();
    let mut out = Vec::new();
    for (name, g) in names {
        let with = groups[g].iter().filter(|&&i| seen[i as usize]).count();
        out.extend(rows(&groups[g], seen).into_iter().map(|r| (name.to_string(), r, groups[g].len(), with)));
    }
    out
}

/// Line numbers of lines without a partner, of kinds that usually have one.
pub fn without_partner(events: &[Event], seen: &[bool], kinds: &mut Kinds) -> HashSet<u32, crate::Quick> {
    if !seen.contains(&true) {
        return HashSet::default();
    }
    let mut tally: Vec<(usize, usize)> = Vec::new();
    for (i, s) in seen.iter().enumerate() {
        let g = kinds.of(i as u32);
        if g >= tally.len() {
            tally.resize(g + 1, (0, 0));
        }
        tally[g].0 += 1;
        tally[g].1 += usize::from(*s);
    }
    let usual = |g: usize| tally[g].0 >= LEAST && tally[g].1 as f64 >= USUAL * tally[g].0 as f64;
    (0..events.len()).filter(|&i| !seen[i] && usual(kinds.of(i as u32))).map(|i| events[i].line).collect()
}
