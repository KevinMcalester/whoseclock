# whoseclock

**Your logs disagree about the time. This finds out by how much, and tells you what you can still trust.**

You are looking at logs from a firewall, a server and a door system. One of the clocks was wrong. Until you know which one, you cannot say what happened first, and you might blame the wrong person.

`whoseclock` reads the logs, finds moments that several of them wrote down, and works out how far apart the clocks are. It needs no shared request IDs, no sync markers and no setup. When the logs cannot answer, it says so instead of guessing.

## Try it: which came first?

The server log says someone used `temp-admin` at 14:20. The firewall log says remote access was turned on at 14:17. So the login came after, through the new opening?

```console
$ cd examples/who-was-first
$ python -m whoseclock firewall.log server.log backup.log --first server.log:51 firewall.log:62

firewall.log  and  server.log
  server.log is 15 min 1 s ahead of firewall.log.
    39 separate moments agree; the next best explanation has 0.

Whose clock is wrong?
  firewall.log, backup.log agree with each other, so they are probably right.
  That is a vote, not proof: clocks can agree and all be wrong.

Which came first?
  server.log line 51 came first: 722.0 s apart after correction, known to within 3.0 s.
```

(Shortened.) The login happened 12 minutes *before* remote access was turned on, so it got in some other way.

## Use it

Python 3.11 or newer. Nothing else is needed. Install it from this folder with `pip install .`, then:

```console
whoseclock firewall.log server=auth.log door.csv
```

There is also a Rust version that gives the same answers much faster. It has the same options and no dependencies:

```console
cargo build --release --manifest-path rust/Cargo.toml
rust/target/release/whoseclock firewall.log server=auth.log door.csv
```

| Option | What it does |
|---|---|
| `--first NAME:LINE NAME:LINE` | Which of two lines happened first, or "cannot tell" |
| `--timeline out.csv` | Every line on one clock, with its uncertainty |
| `--json out.json` | The findings, for other programs |
| `--trust NAME` | You know this clock was right |
| `--late NAME=SECONDS` | You know this log always writes things down this much late |
| `--delay SECONDS` | How late a log may write something down (default 2) |
| `--tz HOURS`, `--year YEAR` | For logs that leave these out |

It reads JSON lines (Suricata EVE and similar), syslog, Apache and Nginx access logs, CSV with a time column, and most text logs with a date. Your files are only read. Nothing is changed, and nothing is sent anywhere.

## How it works

1. Find lines in two logs that mention the same uncommon thing: an address, a port, a badge number.
2. Most of those pairs are coincidences, and their time differences land anywhere. Real matches all have nearly the same difference, so they pile up.
3. Try to disbelieve the pile. It must cover several separate moments and several different words, and be at least twice as high as any other explanation.
4. Look for clocks that run fast or slow, and for clocks that were changed part way.
5. With three or more logs, check that the answers fit together, and see whether most clocks agree. Clocks that follow the same time server count as one vote. A log that matches no single other log is compared with all of them together.
6. Read what each log says about its own clock: its time service correcting it, or its times suddenly going back.

## How well it works

Made-up offices where the true order is known, 14 per case. Run it yourself with `python tests/measure.py 14`.

| Case | Gave an answer | Orderings given | Wrong |
|---|---|---|---|
| steady offset, easy | 14 of 14 | 13,906 | 0 |
| steady offset, 2 in 10 events shared | 14 of 14 | 13,889 | 0 |
| steady offset, few addresses | 14 of 14 | 13,691 | 0 |
| steady offset, up to 6 s late | 4 of 14 | 3,129 | 0 |
| clock runs 80 ppm fast | 14 of 14 | 13,991 | 0 |
| clock jumps half way | 14 of 14 | 13,828 | 0 |
| small jump of 8 s | 14 of 14 | 13,857 | 0 |
| plus a scheduled line every 60 s | 14 of 14 | 14,077 | 0 |
| nothing shared | 0 of 14 | 0 | 0 |
| only scheduled lines shared | 0 of 14 | 0 | 0 |

Logs where events are written up to 6 seconds late break the default promise of 2 seconds, on purpose. There it often gives no answer, and version 0.1.0 got 1 of 5,413 orderings wrong in a larger run. Use `--delay 6` for logs like that.

**Real network traffic.** It was also tried on 16 minutes of private logs from a computer and a gateway watching the same simulated office. We changed one clock on purpose in 12 ways. It gave the right answer 11 times, within about 0.01 s. The twelfth was a 10 minute jump back in the middle of that short log, where it only placed the second part.

**Speed.** Two logs, on a 16-thread laptop that was also doing other things:

| Lines | Python 0.1.0 | Rust 0.2.0 | |
|---|---|---|---|
| 2,086 | 1.16 s | 0.06 s | 21 times faster |
| 48,100 | 3.35 s | 0.08 s | 40 times faster |
| 480,227 | 10.70 s | 0.22 s | 48 times faster |

`python tests/same.py rust/target/release/whoseclock` checks that both versions say exactly the same, on messy made-up logs in seven formats.

## If someone changed a clock on purpose

In a case from 2014, supercomputers were misused to mine Bitcoin. A user reported that intruders had taken over his computer, and handed in the evidence. Investigators found file records whose times did not fit together. Their best explanation was that someone had changed the system clock while planting false evidence. That was never proven, and nobody was charged. ([Sectra's summary of the investigator's talk](https://communications.sectra.com/resources/false-flag-dealing-with-a-tainted-crime-scene/))

`whoseclock` would not have solved that case: the giveaway was in the file system, which it does not read. But the same trick can be played on a log, so `python tests/planted.py` plays it, on made-up logs:

| What was done to the log | Noticed |
|---|---|
| Clock set back, 1 to 40 false entries added, clock restored | 140 of 140 |
| The same, and the log ends there | 40 of 40 |
| Clock set back and left wrong | 20 of 20 |
| Real entries moved to another time | 0 of 40 |
| False entries typed in at the right place | 0 of 20 |
| Nothing | 0 of 20, as it should be |

So it notices when the *clock* was used, and it points at the line. It does not notice careful editing. To protect logs from that, send them to another machine as they are written.

## What it cannot do

- **Two logs often cannot show whose clock is wrong**, only how far apart they are. It can tell if a log gives itself away, or if you add a third log or `--trust`.
- **A steady delay looks like a clock difference.** If one log always writes everything down 5 seconds late, that is counted as clock error, unless you say so with `--late`. If only some kinds of lines are late, it notices and allows for that.
- **Agreement is not proof.** Clocks can follow the same wrong source without saying so.
- **Someone who can edit logs can fool it.** See above.
- **It needs shared details.** Logs that mention nothing in common cannot be compared.
- It works on saved logs, after the fact. It does not watch or block anything.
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
