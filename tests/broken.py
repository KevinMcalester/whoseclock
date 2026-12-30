"""Damaged and hostile files must never crash the Rust version. `python tests/broken.py path/to/whoseclock [seconds]`"""
import os
import random
import subprocess
import sys
import tempfile
import time

GOOD = [b'{"timestamp":"2026-06-01T09:00:00.1+0000","src":"192.0.2.1","p":443,"x":[{"a":"b\\u00e9"}]}', b"Jun  1 09:00:00 host sshd[1]: login 192.0.2.1:443 abc123",
        b'192.0.2.1 - - [01/Jun/2026:09:00:00 +0000] "GET /x HTTP/1.1" 200 5123', b"1780304400.25 took 4512 192.0.2.1", b"2026-06-01 09:00:00,5 -0500 clock wrong by -300.5 seconds",
        b"time,what", b'2026-06-01 09:00:00,"a ""b"" 4512"', b"step time server 192.0.2.7 offset -9.5 sec", b"synchronized to time server 192.0.2.7:123"]
ODD = [b"\x00", b"\xff\xfe", b"\xe2\x82", b"\n", b"\r", b'"', b"{" * 3000, b"[" * 3000, b"9" * 400, b"-", b":", b".", b"[", b"\\u", b"\\", b"99:99:99", b"0000-00-00", b"1e999", b"NaN", b"A" * 70000]


def broken(r):
    lines = [bytearray(r.choice(GOOD)) for _ in range(r.randrange(60))]
    for x in lines:
        for _ in range(r.choice((0, 0, 1, 3))):
            at = r.randrange(len(x) + 1)
            x[at:at + r.randrange(6)] = r.choice(ODD) if r.random() < 0.6 else bytes(r.randrange(256) for _ in range(r.randrange(8)))
    text = r.choice((b"\n", b"\r\n")).join(lines)
    return text[:r.randrange(len(text) + 1)] if r.random() < 0.3 else text


if __name__ == "__main__":
    tool, stop, n = os.path.abspath(sys.argv[1]), time.time() + float(sys.argv[2] if len(sys.argv) > 2 else 20), 0
    with tempfile.TemporaryDirectory() as d:
        while time.time() < stop:
            r = random.Random(n)
            files = [os.path.join(d, f"{k}{r.choice(('.log', '.csv'))}") for k in "ab"]
            for f in files:
                with open(f, "wb") as g:
                    g.write(broken(r))
            p = subprocess.run([tool, *files, "--json", os.path.join(d, "o.json"), "--timeline", os.path.join(d, "o.csv")], capture_output=True, timeout=30)
            if p.returncode:
                sys.exit(f"file pair {n} stopped it: {p.returncode} {p.stderr[-400:]}")
            n += 1
    print(f"{n} pairs of damaged files, no crash")
