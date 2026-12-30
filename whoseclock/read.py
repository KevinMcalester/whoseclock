"""Read ordinary log files into events: a time, the identifying words in the line, and where it came from."""
from __future__ import annotations

import csv
import io
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

ISO = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:\s?(?:Z|[+-]\d\d:?\d\d))?", re.A)
APACHE = re.compile(r"\[(\d\d/[A-Z][a-z]{2}/\d{4}:\d\d:\d\d:\d\d [+-]\d{4})\]", re.A)
BSD = re.compile(r"^(?:<\d{1,3}>)?([A-Z][a-z]{2}) +(\d{1,2}) (\d\d):(\d\d):(\d\d)", re.A)
EPOCH = re.compile(r"^\s*(1\d{9}(?:\.\d+)?|1\d{12})\b", re.A)
MONTHS = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}
TIME_KEYS = ("timestamp", "@timestamp", "time", "ts", "datetime", "date", "timecreated", "eventtime")
WORD = re.compile(r"[A-Za-z0-9_@\\./:-]+")
IPV4 = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(?::(\d{1,5}))?(?![\d.])", re.A)
MAX_WORDS = 60


@dataclass(slots=True)
class Event:
    t: float            # seconds since 1970, as this device's own clock wrote it
    words: frozenset    # what the line mentions, used to find the same happening in another log
    source: str
    line: int
    raw: str


def parse_iso(text: str, default_tz: timezone) -> float | None:
    s = text.strip().replace(",", ".").replace("Z", "+00:00")
    s = re.sub(r"\s([+-]\d\d)", r"\1", s)
    s = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", s)
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=default_tz)).timestamp()


def _value_time(v, tz) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        n = float(v)
        n = n / 1000 if n > 1e11 else n
        return n if 1e8 < n < 1e10 else None
    except (TypeError, ValueError):
        m = ISO.search(str(v))
        return parse_iso(m.group(), tz) if m else None


def words_of(text: str) -> frozenset:
    """Addresses, ports, names and numbers. Short or purely decorative words are skipped."""
    out = set()
    for ip, port in IPV4.findall(text):
        out.add(ip)
        if port:
            out.add("#" + port)
    for w in WORD.findall(IPV4.sub(" ", text)):
        w = w.strip(".:/-\\").lower()
        if w.isdigit():
            if 3 <= len(w) <= 12:
                out.add("#" + w)
        elif len(w) >= 3:
            out.add(w)
        if len(out) >= MAX_WORDS:
            break
    return frozenset(out)


def _flat(o, out):
    if isinstance(o, dict):
        for k, v in o.items():
            if str(k).lower() not in TIME_KEYS:
                _flat(v, out)
    elif isinstance(o, list):
        for v in o:
            _flat(v, out)
    elif isinstance(o, (str, int)) and not isinstance(o, bool):
        out.append(str(o))


def read(path: str, name: str | None = None, tz: timezone = timezone.utc, year: int | None = None):
    """Return (events sorted by time, number of lines that had no readable time)."""
    source = name or os.path.basename(path)
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        text = f.read()
    lines = text.replace("\r\n", "\n").split("\n")
    events, skipped = [], 0
    if path.lower().endswith(".csv"):
        reader = csv.reader(io.StringIO(text))
        header = [h.strip().lower() for h in next(reader, [])]
        col = next((i for i, h in enumerate(header) if h in TIME_KEYS), None)
        if col is not None:
            for row in reader:
                if not row:
                    continue
                t = _value_time(row[col], tz) if col < len(row) else None
                if t is None:
                    skipped += 1
                    continue
                rest = " ".join(v for i, v in enumerate(row) if i != col and v)
                events.append(Event(t, words_of(rest), source, reader.line_num, rest))
            return sorted(events, key=lambda e: e.t), skipped

    base = year or datetime.fromtimestamp(os.path.getmtime(path), timezone.utc).year
    last = None
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        t, body = None, line
        if line.lstrip().startswith("{"):
            try:
                o = json.loads(line)
                key = next((k for k in o if k.lower() in TIME_KEYS), None)
                t = _value_time(o.get(key), tz) if key else None
                parts: list[str] = []
                _flat(o, parts)
                body = " ".join(parts)
            except (ValueError, RecursionError):
                pass
        if t is None:
            if m := APACHE.search(line):
                t = datetime.strptime(m.group(1), "%d/%b/%Y:%H:%M:%S %z").timestamp()
                body = line.replace(m.group(), " ", 1)
            elif m := ISO.search(line):
                t = parse_iso(m.group(), tz)
                body = line.replace(m.group(), " ", 1)
            elif (m := BSD.match(line)) and m.group(1) in MONTHS:
                try:
                    d = datetime(base, MONTHS[m.group(1)], int(m.group(2)), *map(int, m.groups()[2:]), tzinfo=tz)
                    # this format has no year: December followed by January means the year turned
                    if last and d < last - timedelta(days=200):
                        base += 1
                        d = d.replace(year=base)
                    last = d
                    t = d.timestamp()
                    body = line[m.end():]
                except ValueError:
                    pass
            elif m := EPOCH.match(line):
                t = _value_time(m.group(1), tz)
                body = line[m.end():]
        if t is None:
            skipped += 1
            continue
        events.append(Event(t, words_of(body), source, i, line))
    return sorted(events, key=lambda e: e.t), skipped
