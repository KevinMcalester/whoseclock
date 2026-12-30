//! What one log says about its own clock, without looking at any other log. Same rules as whoseclock/evidence.py.
use crate::read::{Event, Log};

const BACK: f64 = 5.0;
const AHEAD: usize = 8;

#[derive(Default)]
pub struct Own {
    pub steps: Vec<(u32, f64)>,
    pub corrected: Vec<(u32, f64, f64)>,
    pub strays: Vec<(u32, f64)>,
    pub follows: String,
}

fn starts(b: &[u8], at: usize, what: &str) -> Option<usize> {
    b.get(at..at + what.len())?.eq_ignore_ascii_case(what.as_bytes()).then_some(at + what.len())
}

fn spaces(b: &[u8], at: usize) -> usize {
    b[at..].iter().take_while(|c| matches!(c, 9..=13 | 32)).count()
}

/// "... by -300.01 seconds": the number, if seconds follow.
fn amount(b: &[u8], at: usize) -> Option<f64> {
    let n = spaces(b, at);
    if n == 0 {
        return None;
    }
    let s = at + n;
    let run = |i: usize| b[i.min(b.len())..].iter().take_while(|c| c.is_ascii_digit()).count();
    let mut e = s + usize::from(matches!(b.get(s), Some(b'+' | b'-')));
    if run(e) == 0 {
        return None;
    }
    e += run(e);
    if b.get(e) == Some(&b'.') && run(e + 1) > 0 {
        e += 1 + run(e + 1);
    }
    if !matches!(b.get(e + spaces(b, e)), Some(b's' | b'S')) {
        return None;
    }
    std::str::from_utf8(&b[s..e]).ok()?.parse().ok()
}

fn step(b: &[u8], i: usize) -> Option<f64> {
    for say in ["clock wrong by", "clock was stepped by", "time reset", "time stepped by"] {
        if let Some(v) = starts(b, i, say).and_then(|e| amount(b, e)) {
            return Some(v);
        }
    }
    let e = starts(b, i, "step time server")?;
    let n = spaces(b, e);
    let host = e + n;
    let len = b[host..].iter().take_while(|c| !matches!(c, 9..=13 | 32)).count();
    if n == 0 || len == 0 || spaces(b, host + len) == 0 {
        return None;
    }
    amount(b, starts(b, host + len + spaces(b, host + len), "offset")?)
}

fn follows(b: &[u8], i: usize) -> Option<String> {
    let mut e = None;
    for say in ["selected source", "synchronized to", "synchronised to", "synchronization to", "synchronisation to"] {
        e = e.or(starts(b, i, say));
    }
    let name = |at: usize| {
        let n = spaces(b, at);
        let s = at + n;
        let len = b[s..].iter().take_while(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'.' | b':' | b'-')).count();
        (n > 0 && len > 0).then(|| String::from_utf8_lossy(&b[s..s + len]).to_lowercase())
    };
    let e = e?;
    let host = starts(b, e, " time server").and_then(name).or_else(|| name(e))?;
    let host = host.strip_suffix(":123").unwrap_or(&host);
    Some(host.trim_end_matches(['.', ':']).to_string())
}

/// Looks for remarks of the time service in one line: Ok(seconds corrected) or Err(name of its server).
pub fn notes_in(line: &[u8], mut found: impl FnMut(Result<f64, String>)) {
    let (mut size, mut server) = (None, None);
    for (i, w) in line.windows(2).enumerate() {
        match (w[0] | 32, w[1] | 32) {
            (b'c', b'l') | (b't', b'i') | (b's', b't') if size.is_none() => size = step(line, i),
            (b's', b'e') | (b's', b'y') if server.is_none() => server = follows(line, i),
            _ => {}
        }
    }
    if let Some(v) = size.map(f64::abs).filter(|v| *v >= 1.0) {
        found(Ok(v));
    }
    if let Some(s) = server {
        found(Err(s));
    }
}

pub fn own(log: &Log) -> Own {
    let mut servers = log.notes.servers.clone();
    servers.sort();
    servers.dedup();
    let mut found = Own { corrected: log.notes.corrected.clone(), ..Own::default() };
    if servers.len() == 1 {
        found.follows = servers.remove(0);
    }
    let mut seq: Vec<Event> = log.events.clone();
    seq.sort_by_key(|e| e.line);
    if seq.len() < 2 * AHEAD {
        return found;
    }
    let down = seq.windows(2).filter(|w| w[1].t < w[0].t).count();
    if down as f64 > seq.len() as f64 * 0.5 {
        seq.reverse();
    }
    let (mut steps, mut strays) = (Vec::new(), Vec::new());
    let (mut top, mut before, mut top_at) = (seq[0].t, seq[0].t, 0);
    for i in 1..seq.len() {
        let t = seq[i].t;
        if t < top - BACK {
            if top_at == i - 1 && i > 1 && t >= before - BACK {
                strays.push((seq[i - 1].line, top - before));
                top = before.max(t);
                top_at = i;
                continue;
            }
            let later = &seq[i..seq.len().min(i + AHEAD)];
            if later.len() >= 3 && later.iter().all(|e| e.t < top - BACK / 2.0) {
                steps.push((seq[i].line, top - t));
                top = t;
                before = t;
                top_at = i;
            } else {
                strays.push((seq[i].line, t - top));
            }
        } else if t > top {
            before = top;
            top = t;
            top_at = i;
        }
    }
    // a few lines in a row that are out of place are one happening, not several
    let groups = strays.iter().enumerate().filter(|(k, s)| *k == 0 || s.0.abs_diff(strays[k - 1].0) > 1).count();
    if steps.len() + groups <= 3.max(seq.len() / 200) {
        found.steps = steps;
        found.strays = strays;
    }
    found
}
