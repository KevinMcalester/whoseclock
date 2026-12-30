//! Reads ordinary log files into events, in parallel. The rules are the same as in whoseclock/read.py.
use std::fs;
use std::io;
use std::path::Path;
use std::time::UNIX_EPOCH;

const TIME_KEYS: [&str; 8] = ["timestamp", "@timestamp", "time", "ts", "datetime", "date", "timecreated", "eventtime"];
const MAX_WORDS: usize = 60;
const MONTHS: [&[u8]; 12] = [b"Jan", b"Feb", b"Mar", b"Apr", b"May", b"Jun", b"Jul", b"Aug", b"Sep", b"Oct", b"Nov", b"Dec"];

/// Something a line mentions: where it stands in the line's text, and a hash of it. Kept small on purpose,
/// since a big log has millions. Numbers and ports count as "#123", so they never mix with names.
#[derive(Clone, Copy)]
pub struct Word {
    pub hash: u64,
    at: u32,
    len: u32, // the top two bits say "this is a number" and "it has a digit"
}

const NUMBER: u32 = 1 << 31;
const DIGIT: u32 = 1 << 30;

impl Word {
    fn bytes<'a>(&self, body: &'a [u8]) -> &'a [u8] {
        &body[self.at as usize..][..(self.len & (DIGIT - 1)) as usize]
    }
    pub fn text(&self, e: &Event) -> String {
        let t = String::from_utf8_lossy(self.bytes(e.body)).to_ascii_lowercase();
        if self.len & NUMBER != 0 { format!("#{t}") } else { t }
    }
    pub fn has_digit(&self) -> bool {
        self.len & DIGIT != 0
    }
    /// The first sixteen characters as a number, so most comparisons need no text.
    pub fn prefix(&self, e: &Event) -> u128 {
        let mut b = [0u8; 16];
        let mut n = 0;
        if self.len & NUMBER != 0 {
            b[0] = b'#';
            n = 1;
        }
        for (slot, c) in b[n..].iter_mut().zip(self.bytes(e.body)) {
            *slot = c.to_ascii_lowercase();
        }
        u128::from_be_bytes(b)
    }
    /// Alphabetical order of two words that start with the same sixteen characters.
    pub fn after_prefix(&self, e: &Event, other: &Word, o: &Event) -> std::cmp::Ordering {
        let low = |c: &u8| c.to_ascii_lowercase();
        self.bytes(e.body).iter().map(low).cmp(other.bytes(o.body).iter().map(low))
    }
    fn new(body: &[u8], from: usize, to: usize, number: bool) -> Self {
        const K: u64 = 0x9E37_79B9_7F4A_7C15;
        let mix = |h: u64, v: u64| {
            let m = ((h ^ v) as u128).wrapping_mul(0xA076_1D64_78BD_642F_E703_7ED1_A0B4_28DB);
            (m as u64) ^ ((m >> 64) as u64)
        };
        let text = &body[from..to];
        let mut h = K ^ text.len() as u64 ^ if number { 1 << 40 } else { 0 };
        for part in text.chunks(8) {
            let mut b = [0u8; 8];
            for (slot, c) in b.iter_mut().zip(part) {
                *slot = c.to_ascii_lowercase();
            }
            h = mix(h, u64::from_le_bytes(b)).wrapping_add(K);
        }
        let digit = number || text.iter().any(u8::is_ascii_digit);
        Word { hash: mix(h, K), at: from as u32, len: (to - from) as u32 | if number { NUMBER } else { 0 } | if digit { DIGIT } else { 0 } }
    }
}

#[derive(Clone, Copy)]
pub struct Event {
    pub t: f64,
    pub line: u32,
    pub words: &'static [Word],
    pub raw: &'static [u8],
    /// the text that the words point into
    pub body: &'static [u8],
}

/// Where a log talks about its own clock (see evidence.rs).
#[derive(Default)]
pub struct Notes {
    pub corrected: Vec<(u32, f64, f64)>,
    pub servers: Vec<String>,
}

pub struct Log {
    pub name: String,
    pub events: Vec<Event>,
    pub skipped: usize,
    pub notes: Notes,
}

pub struct Options {
    pub tz_seconds: i64,
    pub year: Option<i64>,
}

fn digits(b: &[u8], at: usize, n: usize) -> Option<i64> {
    let s = b.get(at..at + n)?;
    s.iter().try_fold(0i64, |v, c| c.is_ascii_digit().then(|| v * 10 + (c - b'0') as i64))
}

/// Days since 1970 for a real calendar date.
pub fn days(y: i64, m: i64, d: i64) -> Option<i64> {
    let leap = y % 4 == 0 && (y % 100 != 0 || y % 400 == 0);
    let most = [31, if leap { 29 } else { 28 }, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
    if !(1..=9999).contains(&y) || !(1..=12).contains(&m) || d < 1 || d > most[m as usize - 1] {
        return None;
    }
    let y2 = if m <= 2 { y - 1 } else { y };
    let era = y2.div_euclid(400);
    let yoe = y2 - era * 400;
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d - 1;
    Some(era * 146_097 + yoe * 365 + yoe / 4 - yoe / 100 + doy - 719_468)
}

fn seconds(y: i64, mo: i64, d: i64, h: i64, mi: i64, s: i64) -> Option<i64> {
    if h > 23 || mi > 59 || s > 59 {
        return None;
    }
    Some(days(y, mo, d)? * 86_400 + h * 3600 + mi * 60 + s)
}

fn is_word(c: u8) -> bool {
    c.is_ascii_alphanumeric() || c == b'_'
}

fn is_space(c: u8) -> bool {
    matches!(c, 9..=13 | 32)
}

/// Finds "2026-07-02T12:00:00.5+02:00" and its relatives: (start, end, seconds since 1970 if it is a real date).
fn find_iso(b: &[u8], tz: i64) -> Option<(usize, usize, Option<f64>)> {
    let mut i = 0;
    while i + 19 <= b.len() {
        // the fifth character has to be a dash
        let Some(k) = b[i + 4..].iter().position(|&c| c == b'-') else { return None };
        i += k;
        if i + 19 > b.len() {
            return None;
        }
        let ok = b[i + 7] == b'-' && matches!(b[i + 10], b'T' | b' ') && b[i + 13] == b':' && b[i + 16] == b':';
        let parts = if ok {
            (|| Some((digits(b, i, 4)?, digits(b, i + 5, 2)?, digits(b, i + 8, 2)?, digits(b, i + 11, 2)?, digits(b, i + 14, 2)?, digits(b, i + 17, 2)?)))()
        } else {
            None
        };
        let Some((y, mo, d, h, mi, s)) = parts else {
            i += 1;
            continue;
        };
        let mut e = i + 19;
        let mut micro = 0i64;
        if matches!(b.get(e), Some(b'.' | b',')) && b.get(e + 1).is_some_and(u8::is_ascii_digit) {
            e += 1;
            let mut n = 0;
            while let Some(c) = b.get(e).filter(|c| c.is_ascii_digit()) {
                if n < 6 {
                    micro = micro * 10 + (c - b'0') as i64;
                    n += 1;
                }
                e += 1;
            }
            micro *= 10i64.pow(6 - n);
        }
        let z = e + usize::from(b.get(e).is_some_and(|&c| is_space(c)));
        let (mut off, mut good) = (tz, true);
        if b.get(z) == Some(&b'Z') {
            off = 0;
            e = z + 1;
        } else if let Some(sign @ (b'+' | b'-')) = b.get(z) {
            let colon = usize::from(b.get(z + 3) == Some(&b':'));
            if let (Some(hh), Some(mm)) = (digits(b, z + 1, 2), digits(b, z + 3 + colon, 2)) {
                good = hh < 24 && mm < 60;
                off = (hh * 3600 + mm * 60) * if *sign == b'-' { -1 } else { 1 };
                e = z + 5 + colon;
            }
        }
        let t = if good { seconds(y, mo, d, h, mi, s).map(|v| ((v - off) * 1_000_000 + micro) as f64 / 1e6) } else { None };
        return Some((i, e, t));
    }
    None
}

/// Finds "[02/Jul/2026:12:00:00 +0000]".
fn find_apache(b: &[u8]) -> Option<(usize, usize, Option<f64>)> {
    let mut i = 0;
    while let Some(k) = b[i..].iter().position(|&c| c == b'[') {
        i += k;
        let p = &b[i..];
        if p.len() >= 28 && p[3] == b'/' && p[7] == b'/' && p[12] == b':' && p[15] == b':' && p[18] == b':' && p[21] == b' '
            && matches!(p[22], b'+' | b'-') && p[27] == b']' && p[4].is_ascii_uppercase() && p[5].is_ascii_lowercase() && p[6].is_ascii_lowercase()
        {
            let f = |a, n| digits(p, a, n);
            if let (Some(d), Some(y), Some(h), Some(mi), Some(s), Some(zh), Some(zm)) = (f(1, 2), f(8, 4), f(13, 2), f(16, 2), f(19, 2), f(23, 2), f(25, 2)) {
                let off = (zh * 3600 + zm * 60) * if p[22] == b'-' { -1 } else { 1 };
                let t = MONTHS.iter().position(|m| *m == &p[4..7]).filter(|_| zm < 60)
                    .and_then(|m| seconds(y, m as i64 + 1, d, h, mi, s)).map(|v| (v - off) as f64);
                return Some((i, i + 28, t));
            }
        }
        i += 1;
    }
    None
}

/// "Jul  2 12:00:00", with no year: (end, month, day, hour, minute, second).
fn find_bsd(b: &[u8]) -> Option<(usize, [i64; 5])> {
    let mut i = 0;
    if b.first() == Some(&b'<') {
        let n = b[1..].iter().take_while(|c| c.is_ascii_digit()).count();
        if (1..=3).contains(&n) && b.get(n + 1) == Some(&b'>') {
            i = n + 2;
        }
    }
    let m = MONTHS.iter().position(|m| b.get(i..i + 3) == Some(*m))? as i64 + 1;
    i += 3;
    let gap = b[i..].iter().take_while(|&&c| c == b' ').count();
    i += gap;
    let n = b[i..].iter().take(2).take_while(|c| c.is_ascii_digit()).count();
    if gap == 0 || n == 0 {
        return None;
    }
    let d = digits(b, i, n)?;
    i += n;
    if b.get(i) != Some(&b' ') || b.get(i + 3) != Some(&b':') || b.get(i + 6) != Some(&b':') {
        return None;
    }
    Some((i + 9, [m, d, digits(b, i + 1, 2)?, digits(b, i + 4, 2)?, digits(b, i + 7, 2)?]))
}

/// A line that starts with seconds (or milliseconds) since 1970.
fn find_epoch(b: &[u8]) -> Option<(usize, f64)> {
    let i = b.iter().take_while(|&&c| is_space(c)).count();
    let n = b[i..].iter().take_while(|c| c.is_ascii_digit()).count();
    if b.get(i) != Some(&b'1') || (n != 10 && n != 13) {
        return None;
    }
    let mut e = i + n;
    if n == 10 && b.get(e) == Some(&b'.') {
        let f = b[e + 1..].iter().take_while(|c| c.is_ascii_digit()).count();
        if f > 0 && !b.get(e + 1 + f).is_some_and(|&c| is_word(c)) {
            e += 1 + f;
        }
    }
    if b.get(e).is_some_and(|&c| is_word(c)) {
        return None;
    }
    Some((e, std::str::from_utf8(&b[i..e]).ok()?.parse().ok()?))
}

fn sane(n: f64) -> Option<f64> {
    let n = if n > 1e11 { n / 1000.0 } else { n };
    (n > 1e8 && n < 1e10).then_some(n)
}

fn value_time(v: &[u8], tz: i64) -> Option<f64> {
    match std::str::from_utf8(v).ok().and_then(|s| s.trim().parse::<f64>().ok()) {
        Some(n) => sane(n),
        None => find_iso(v, tz).and_then(|x| x.2),
    }
}

// --- words

fn add(out: &mut Vec<Word>, from: usize, w: Word) {
    if !out[from..].iter().any(|o| o.hash == w.hash) {
        out.push(w);
    }
}

/// An address with an optional port at `i`: (end of address, end of everything).
fn ipv4(b: &[u8], i: usize) -> Option<(usize, usize)> {
    let mut e = i;
    for part in 0..4 {
        let n = b[e..].iter().take(4).take_while(|c| c.is_ascii_digit()).count();
        if n == 0 || n > 3 {
            return None;
        }
        e += n;
        if part < 3 {
            if b.get(e) != Some(&b'.') {
                return None;
            }
            e += 1;
        }
    }
    let open = |at: usize| !b.get(at).is_some_and(|c| c.is_ascii_digit() || *c == b'.');
    if b.get(e) == Some(&b':') {
        let n = b[e + 1..].iter().take(6).take_while(|c| c.is_ascii_digit()).count();
        if (1..=5).contains(&n) && open(e + 1 + n) {
            return Some((e, e + 1 + n));
        }
    }
    open(e).then_some((e, e))
}

fn is_token(c: u8) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, b'_' | b'@' | b'\\' | b'.' | b'/' | b':' | b'-')
}

/// Addresses, ports, names and numbers in a line, leaving out the piece from `cut.0` to `cut.1` (its time).
fn words_of(body: &[u8], cut: (usize, usize), out: &mut Vec<Word>, ips: &mut Vec<(usize, usize)>) {
    let from = out.len();
    let mut spans = [(0, 0); 2];
    let parts = [(0, cut.0), (cut.1, body.len())];
    ips.clear();
    for (n, &(lo, hi)) in parts.iter().enumerate() {
        let b = &body[..hi];
        let start = ips.len();
        let mut i = lo;
        while i < hi {
            if !b[i].is_ascii_digit() {
                i += 1;
                continue;
            }
            if i > lo && b[i - 1] == b'.' {
                while i < hi && (b[i].is_ascii_digit() || b[i] == b'.') {
                    i += 1;
                }
                continue;
            }
            if let Some((a, e)) = ipv4(b, i) {
                add(out, from, Word::new(b, i, a, false));
                if e > a {
                    add(out, from, Word::new(b, a + 1, e, true));
                }
                ips.push((i, e));
                i = e;
            } else {
                while i < hi && (b[i].is_ascii_digit() || b[i] == b'.') {
                    i += 1;
                }
            }
        }
        spans[n] = (start, ips.len());
    }
    for (n, &(lo, hi)) in parts.iter().enumerate() {
        let b = &body[..hi];
        let mut skip = ips[spans[n].0..spans[n].1].iter().peekable();
        let mut i = lo;
        while i < hi {
            if skip.peek().is_some_and(|s| s.0 == i) {
                i = skip.next().unwrap().1;
                continue;
            }
            if !is_token(b[i]) {
                i += 1;
                continue;
            }
            let mut s = i;
            let stop = skip.peek().map_or(hi, |s| s.0);
            while i < stop && is_token(b[i]) {
                i += 1;
            }
            let mut e = i;
            let trim = |c: u8| matches!(c, b'.' | b':' | b'/' | b'-' | b'\\');
            while s < e && trim(b[s]) {
                s += 1;
            }
            while s < e && trim(b[e - 1]) {
                e -= 1;
            }
            if s < e && b[s..e].iter().all(u8::is_ascii_digit) {
                if (3..=12).contains(&(e - s)) {
                    add(out, from, Word::new(b, s, e, true));
                }
            } else if e - s >= 3 {
                add(out, from, Word::new(b, s, e, false));
            }
            if out.len() - from >= MAX_WORDS {
                return;
            }
        }
    }
}

// --- JSON: just enough to check a line and pull its values out

struct Json<'a> {
    b: &'a [u8],
    i: usize,
    body: &'a mut Vec<u8>,
    time: Option<Option<f64>>,
    tz: i64,
    text: Vec<u8>,
}

impl Json<'_> {
    fn space(&mut self) {
        while matches!(self.b.get(self.i), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.i += 1;
        }
    }
    fn string(&mut self) -> Option<()> {
        self.text.clear();
        self.i += 1;
        loop {
            let c = *self.b.get(self.i)?;
            self.i += 1;
            match c {
                b'"' => return Some(()),
                b'\\' => {
                    let e = *self.b.get(self.i)?;
                    self.i += 1;
                    self.text.push(match e {
                        b'"' | b'\\' | b'/' => e,
                        b'b' => 8,
                        b'f' => 12,
                        b'n' => b'\n',
                        b'r' => b'\r',
                        b't' => b'\t',
                        b'u' => {
                            let h = self.b.get(self.i..self.i + 4).filter(|h| h.iter().all(u8::is_ascii_hexdigit))?;
                            self.i += 4;
                            let v = u32::from_str_radix(std::str::from_utf8(h).ok()?, 16).ok()?;
                            if v < 128 { v as u8 } else { 0xFF }
                        }
                        _ => return None,
                    });
                }
                0..=31 => return None,
                _ => self.text.push(c),
            }
        }
    }
    /// Reads one value. `keep`: its text belongs to the line's body. `time`: it is the line's time.
    fn value(&mut self, keep: bool, time: bool, depth: usize) -> Option<()> {
        self.space();
        match *self.b.get(self.i)? {
            b'"' => {
                self.string()?;
                if time {
                    self.time = Some(value_time(&self.text, self.tz));
                }
                if keep {
                    self.body.extend_from_slice(&self.text);
                    self.body.push(b' ');
                }
            }
            b'{' => self.object(keep, depth)?,
            b'[' => {
                self.i += 1;
                self.space();
                if self.b.get(self.i) == Some(&b']') {
                    self.i += 1;
                    return Some(());
                }
                loop {
                    if depth > 900 {
                        return None;
                    }
                    self.value(keep, false, depth + 1)?;
                    self.space();
                    self.i += 1;
                    match self.b.get(self.i - 1)? {
                        b',' => {}
                        b']' => break,
                        _ => return None,
                    }
                }
            }
            _ => {
                let rest = &self.b[self.i..];
                for name in [&b"true"[..], b"false", b"null", b"NaN", b"Infinity", b"-Infinity"] {
                    if rest.starts_with(name) {
                        self.i += name.len();
                        if time {
                            self.time = Some(None);
                        }
                        return Some(());
                    }
                }
                let mut n = usize::from(rest[0] == b'-');
                let run = |at: usize| rest[at.min(rest.len())..].iter().take_while(|c| c.is_ascii_digit()).count();
                let whole = run(n);
                if whole == 0 {
                    return None;
                }
                n += if rest[n] == b'0' { 1 } else { whole };
                let mut int = true;
                if rest.get(n) == Some(&b'.') && run(n + 1) > 0 {
                    n += 1 + run(n + 1);
                    int = false;
                }
                if matches!(rest.get(n), Some(b'e' | b'E')) {
                    let s = usize::from(matches!(rest.get(n + 1), Some(b'+' | b'-')));
                    if run(n + 1 + s) > 0 {
                        n += 1 + s + run(n + 1 + s);
                        int = false;
                    }
                }
                if time {
                    self.time = Some(value_time(&rest[..n], self.tz));
                }
                if keep && int {
                    self.body.extend_from_slice(&rest[..n]);
                    self.body.push(b' ');
                }
                self.i += n;
            }
        }
        Some(())
    }
    fn object(&mut self, keep: bool, depth: usize) -> Option<()> {
        if depth > 900 {
            return None;
        }
        self.i += 1;
        self.space();
        if self.b.get(self.i) == Some(&b'}') {
            self.i += 1;
            return Some(());
        }
        loop {
            self.space();
            if self.b.get(self.i) != Some(&b'"') {
                return None;
            }
            self.string()?;
            let is_time = TIME_KEYS.iter().any(|k| self.text.eq_ignore_ascii_case(k.as_bytes()));
            self.space();
            if self.b.get(self.i) != Some(&b':') {
                return None;
            }
            self.i += 1;
            let first = is_time && depth == 0 && self.time.is_none();
            if first {
                self.time = Some(None);
            }
            self.value(keep && !is_time, first, depth + 1)?;
            self.space();
            self.i += 1;
            match self.b.get(self.i - 1)? {
                b',' => {}
                b'}' => return Some(()),
                _ => return None,
            }
        }
    }
}

// --- whole files

/// A line whose time still needs a year, which depends on the lines above it.
struct Yearless(usize, [i64; 5]);

#[derive(Default)]
struct Part {
    events: Vec<(f64, u32, u32, u32, &'static [u8], &'static [u8])>, // time, line, first word, last word, raw, body
    words: Vec<Word>,
    yearless: Vec<Yearless>,
    notes: Vec<(usize, Result<f64, String>)>,
    lines: u32,
    skipped: usize,
}

fn leak(v: Vec<u8>) -> &'static [u8] {
    Box::leak(v.into_boxed_slice())
}

fn parse_part(text: &'static [u8], opt: &Options) -> Part {
    let mut p = Part::default();
    p.events.reserve(text.len() / 90);
    p.words.reserve(text.len() / 14);
    let (mut ips, mut body) = (Vec::new(), Vec::new());
    for line in text.split(|&c| c == b'\n') {
        p.lines += 1;
        let line = line.strip_suffix(b"\r").unwrap_or(line);
        let blank = |c: &u8| is_space(*c) || (28..32).contains(c);
        let Some(first) = line.iter().position(|c| !blank(c)) else { continue };
        let from = p.words.len();
        let mut t = None;
        let mut kept = line;
        if line[first] == b'{' {
            body.clear();
            let mut j = Json { b: line, i: first, body: &mut body, time: None, tz: opt.tz_seconds, text: Vec::new() };
            if j.object(true, 0).is_some() && { j.space(); j.i == line.len() } {
                t = j.time.flatten();
                if t.is_some() {
                    // the words have to outlive this buffer
                    kept = leak(body.clone());
                    words_of(kept, (kept.len(), kept.len()), &mut p.words, &mut ips);
                }
            }
        }
        let mut yearless = None;
        if t.is_none() {
            let mut cut = (0, 0);
            if let Some((s, e, v)) = find_apache(line) {
                t = v;
                cut = (s, e);
            } else if let Some((s, e, v)) = find_iso(line, opt.tz_seconds) {
                t = v;
                cut = (s, e);
            } else if let Some((e, when)) = find_bsd(line) {
                yearless = Some(when);
                t = Some(0.0);
                cut = (0, e);
            } else if let Some((e, v)) = find_epoch(line) {
                t = sane(v);
                cut = (0, e);
            }
            if t.is_some() {
                words_of(line, cut, &mut p.words, &mut ips);
            }
        }
        let Some(t) = t else {
            p.skipped += 1;
            continue;
        };
        if let Some(y) = yearless {
            p.yearless.push(Yearless(p.events.len(), y));
        }
        crate::evidence::notes_in(line, |n| p.notes.push((p.events.len(), n)));
        p.events.push((t, p.lines, from as u32, p.words.len() as u32, line, kept));
    }
    p
}

fn finish(name: &str, parts: Vec<Part>, mut base: i64, tz: i64) -> Log {
    let mut log = Log { name: name.into(), events: Vec::new(), skipped: 0, notes: Notes::default() };
    log.events.reserve_exact(parts.iter().map(|p| p.events.len()).sum());
    let (mut above, mut last) = (0u32, None::<i64>);
    for mut p in parts {
        for Yearless(at, [m, d, h, mi, s]) in std::mem::take(&mut p.yearless) {
            // this format has no year: December followed by January means the year turned
            let mut v = seconds(base, m, d, h, mi, s);
            if let (Some(x), Some(l)) = (v, last) {
                if x < l - 200 * 86_400 {
                    base += 1;
                    v = seconds(base, m, d, h, mi, s);
                }
            }
            last = v.or(last);
            p.events[at].0 = v.map_or(f64::NAN, |v| (v - tz) as f64);
        }
        for (at, n) in p.notes {
            let e = &p.events[at];
            match n {
                Ok(size) if !e.0.is_nan() => log.notes.corrected.push((above + e.1, size, e.0)),
                Err(server) if !e.0.is_nan() => log.notes.servers.push(server),
                _ => {}
            }
        }
        let words: &'static [Word] = Box::leak(p.words.into_boxed_slice());
        // handing back this much memory takes longer than the program has left to live
        for &(t, line, a, b, raw, body) in Vec::leak(p.events).iter() {
            if t.is_nan() {
                log.skipped += 1;
            } else {
                log.events.push(Event { t, line: above + line, words: &words[a as usize..b as usize], raw, body });
            }
        }
        above += p.lines;
        log.skipped += p.skipped;
    }
    log.events.sort_by(|a, b| a.t.total_cmp(&b.t));
    log.notes.corrected.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.total_cmp(&b.1)));
    log
}

/// Splits a CSV file into rows: (last physical line, fields).
fn csv_rows(b: &[u8]) -> Vec<(u32, Vec<Vec<u8>>)> {
    let (mut rows, mut row, mut field) = (Vec::new(), Vec::new(), Vec::new());
    let (mut line, mut quoted, mut any, mut i) = (1u32, false, false, 0);
    while i < b.len() {
        let c = b[i];
        i += 1;
        if quoted {
            match c {
                b'"' if b.get(i) == Some(&b'"') => {
                    field.push(b'"');
                    i += 1;
                }
                b'"' => quoted = false,
                _ => {
                    line += u32::from(c == b'\n');
                    field.push(c);
                }
            }
            continue;
        }
        match c {
            b'"' if field.is_empty() => (quoted, any) = (true, true),
            b',' => {
                row.push(std::mem::take(&mut field));
                any = true;
            }
            b'\r' | b'\n' => {
                if c == b'\r' && b.get(i) == Some(&b'\n') {
                    i += 1;
                }
                if any || !field.is_empty() {
                    row.push(std::mem::take(&mut field));
                }
                rows.push((line, std::mem::take(&mut row)));
                line += 1;
                any = false;
            }
            _ => {
                field.push(c);
                any = true;
            }
        }
    }
    if any || !field.is_empty() {
        row.push(field);
        rows.push((line, row));
    }
    rows
}

fn read_csv(text: &[u8], opt: &Options) -> Option<Part> {
    let first = &text[..text.iter().position(|&c| c == b'\n').unwrap_or(text.len())];
    if !TIME_KEYS.iter().any(|k| first.to_ascii_lowercase().windows(k.len()).any(|w| w == k.as_bytes())) {
        return None;
    }
    let mut rows = csv_rows(text).into_iter();
    let head = rows.next()?.1;
    let col = head.iter().position(|h| TIME_KEYS.contains(&String::from_utf8_lossy(h).trim().to_lowercase().as_str()))?;
    let (mut p, mut ips) = (Part::default(), Vec::new());
    for (line, row) in rows.filter(|r| !r.1.is_empty()) {
        let Some(t) = row.get(col).and_then(|v| value_time(v, opt.tz_seconds)) else {
            p.skipped += 1;
            continue;
        };
        let rest: Vec<&[u8]> = row.iter().enumerate().filter(|(i, v)| *i != col && !v.is_empty()).map(|x| &x.1[..]).collect();
        let raw = leak(rest.join(&b' '));
        let from = p.words.len();
        words_of(raw, (raw.len(), raw.len()), &mut p.words, &mut ips);
        crate::evidence::notes_in(raw, |n| p.notes.push((p.events.len(), n)));
        p.events.push((t, line, from as u32, p.words.len() as u32, raw, raw));
    }
    Some(p)
}

pub fn read(path: &str, name: &str, opt: &Options, threads: usize) -> io::Result<Log> {
    let text = leak(fs::read(path)?);
    let text = text.strip_prefix(b"\xEF\xBB\xBF").unwrap_or(text);
    let base = opt.year.unwrap_or_else(|| {
        let s = fs::metadata(path).and_then(|m| m.modified()).ok().and_then(|t| t.duration_since(UNIX_EPOCH).ok()).map_or(0, |d| d.as_secs() as i64);
        crate::civil(s.div_euclid(86_400)).0
    });
    if Path::new(path).extension().is_some_and(|e| e.eq_ignore_ascii_case("csv")) {
        if let Some(p) = read_csv(text, opt) {
            return Ok(finish(name, vec![p], base, opt.tz_seconds));
        }
    }
    // Cut the file into pieces that end at line ends, a few per thread so nobody waits long for the last one.
    let size = (text.len() / (threads * 3)).max(1 << 16);
    let (mut pieces, mut rest) = (Vec::new(), text);
    while rest.len() > size {
        let Some(n) = rest[size..].iter().position(|&c| c == b'\n') else { break };
        pieces.push(&rest[..size + n]);
        rest = &rest[size + n + 1..];
    }
    pieces.push(rest);
    let parts = crate::parallel(&pieces, threads, |p| parse_part(p, opt));
    Ok(finish(name, parts, base, opt.tz_seconds))
}
