# whoseclock

**Your logs disagree about the time. This finds out by how much, and tells you what you can still trust.**

You are looking at logs from a firewall, a server and a door system. One of the clocks was wrong. Until you know which one, you cannot say what happened first, and you might blame the wrong person.

`whoseclock` reads the logs, finds moments that several of them wrote down, and works out how far apart the clocks are. It needs no shared request IDs, no sync markers and no setup. When the logs cannot answer, it says so instead of guessing.

## Try it: who took the last donut?

The donut box says the donut was lifted at 2:20. Ben was in the kitchen from 2:17 to 2:23. Case closed?

```console
$ python -m whoseclock door=examples/last-donut/door.log box=examples/last-donut/donut-box.log coffee=examples/last-donut/coffee.log --first box:40 door:54

door  and  box
  box is 15 min 1 s ahead of door.
    49 separate moments agree; the next best explanation has 0.

Whose clock is wrong?
  door, coffee agree with each other, so they are probably right.
  That is a vote, not proof: clocks can agree and all be wrong.

Which came first?
  box line 40 came first: 721.0 s apart after correction, known to within 3.0 s.
```

(Shortened.) The donut was gone 12 minutes before Ben walked in.

## Use it

Python 3.11 or newer. Nothing else to install.

```console
python -m whoseclock firewall.log server=auth.log door.csv
```

| Option | What it does |
|---|---|
| `--first NAME:LINE NAME:LINE` | Which of two lines happened first, or "cannot tell" |
| `--timeline out.csv` | Every line on one clock, with its uncertainty |
| `--json out.json` | The findings, for other programs |
| `--trust NAME` | You know this clock was right |
| `--delay SECONDS` | How late a log may write something down (default 2) |
| `--tz HOURS`, `--year YEAR` | For logs that leave these out |

It reads JSON lines (Suricata EVE and similar), syslog, Apache and Nginx access logs, CSV with a time column, and most text logs with a date. Your files are only read. Nothing is changed, and nothing is sent anywhere.

## How it works

1. Find lines in two logs that mention the same uncommon thing: an address, a port, a badge number.
2. Most of those pairs are coincidences, and their time differences land anywhere. Real matches all have nearly the same difference, so they pile up.
3. Try to disbelieve the pile. It must cover several separate moments and several different words, and be at least twice as high as any other explanation.
4. Look for clocks that run fast or slow, and for clocks that were changed part way.
5. With three or more logs, check that the answers fit together, and see whether most clocks agree.

## How well it works

Made-up offices where the true order is known, 14 per case. Run it yourself with `python tests/measure.py 14`.

| Case | Gave an answer | Orderings given | Wrong |
|---|---|---|---|
| steady offset, easy | 14 of 14 | 13,906 | 0 |
| steady offset, 2 in 10 events shared | 14 of 14 | 13,889 | 0 |
| steady offset, few addresses | 14 of 14 | 13,691 | 0 |
| steady offset, up to 6 s late | 4 of 14 | 3,129 | 0 |
| clock runs 80 ppm fast | 14 of 14 | 13,991 | 0 |
| clock jumps half way | 14 of 14 | 13,833 | 0 |
| small jump of 8 s | 14 of 14 | 13,862 | 0 |
| plus a scheduled line every 60 s | 14 of 14 | 14,077 | 0 |
| nothing shared | 0 of 14 | 0 | 0 |
| only scheduled lines shared | 0 of 14 | 0 | 0 |

Logs where events are written up to 6 seconds late break the default promise of 2 seconds, on purpose. There it often gives no answer, and in a larger run (20 offices) 1 of 5,413 orderings was wrong. Use `--delay 6` for logs like that.

It was also tried on private logs from two real devices with synchronised clocks. It found a difference of under 0.1 s, and it found every offset, jump and drift we then added.

## What it cannot do

- **Two logs can never show whose clock is wrong**, only how far apart they are.
- **A steady delay looks like a clock difference.** If one log always writes things down 5 seconds late, that is counted as clock error.
- **Agreement is not proof.** Two clocks can follow the same wrong source.
- **Someone who can edit logs can fool it.** It checks clocks, not honesty.
- **It needs shared details.** Logs that mention nothing in common cannot be compared.
- Made-up tests are easier than real life. Check the example lines it prints before you rely on an answer.

## Related work

- [Plaso](https://github.com/log2timeline/plaso) and [Timesketch](https://github.com/google/timesketch) build and explore timelines.
- [Chronica](https://github.com/UtkarshNarwade/chronica) and [ChronoTrace](https://github.com/Adaezeclaret/Chronotrace) correct clocks using IDs that logs share. [TwinTrace](https://github.com/arinazhou/TwinTrace) uses sync markers. If your logs have those, they are good choices.
- Buchholz and Tjaden, [A brief study of time](https://www.sciencedirect.com/science/article/pii/S1742287607000394) (2007): of more than 8,000 web servers, about 74% were within 10 seconds of the right time.
- [RFC 3227](https://www.rfc-editor.org/rfc/rfc3227) tells investigators to record how far each system clock is off.

## Tests

```console
python tests/test_whoseclock.py
```

MIT licence.
