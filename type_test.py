#!/usr/bin/env python3
"""
Gutenberg Type Test - a terminal typing speed test using passages from
Project Gutenberg books (via the Gutendex API, https://gutendex.com).

Usage:
    python typetest.py            # 2 minute cap, live quotes
    python typetest.py --time 60  # custom time cap (seconds)
    python typetest.py --offline  # skip the network, use built-in quotes

Windows: pip install windows-curses
Keys:    type to play - Backspace corrects - Esc ends the test early.
"""
import argparse
import curses
import json
import os
import random
import re
import threading
import time
import unicodedata
import urllib.request
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

TIME_LIMIT = 120
API = "https://gutendex.com/books/"
HISTORY_FILE = Path.home() / ".gutenberg_typetest.json"
MIN_LEN, MAX_LEN = 150, 380
HEADERS = {"User-Agent": "gutenberg-typetest/1.0"}


# --------------------------------------------------------------------------
# Quotes
# --------------------------------------------------------------------------
@dataclass
class Quote:
    text: str
    title: str
    author: str
    offline: bool = False


FALLBACK = [
    Quote(
        "It is a truth universally acknowledged, that a single man in possession "
        "of a good fortune, must be in want of a wife. However little known the "
        "feelings or views of such a man may be on his first entering a "
        "neighbourhood, this truth is so well fixed in the minds of the "
        "surrounding families, that he is considered the rightful property of "
        "some one or other of their daughters.",
        "Pride and Prejudice", "Jane Austen", True),
    Quote(
        "It was the best of times, it was the worst of times, it was the age of "
        "wisdom, it was the age of foolishness, it was the epoch of belief, it "
        "was the epoch of incredulity, it was the season of Light, it was the "
        "season of Darkness, it was the spring of hope, it was the winter of "
        "despair.",
        "A Tale of Two Cities", "Charles Dickens", True),
    Quote(
        "Call me Ishmael. Some years ago - never mind how long precisely - "
        "having little or no money in my purse, and nothing particular to "
        "interest me on shore, I thought I would sail about a little and see "
        "the watery part of the world.",
        "Moby Dick; Or, The Whale", "Herman Melville", True),
]

TRANS = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2014": "-", "\u2013": "-", "\u2026": "...", "\u00a0": " ", "_": "",
})


def clean(s):
    """Normalise to plain typeable ASCII, or None if that isn't possible."""
    s = s.translate(TRANS)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = " ".join(s.split())
    if s and all(32 <= ord(c) < 127 for c in s):
        return s
    return None


def strip_boilerplate(raw):
    raw = raw.replace("\r\n", "\n")
    m = re.search(r"\*\*\* ?START OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*?\*\*\*",
                  raw, re.I | re.S)
    if m:
        raw = raw[m.end():]
    m = re.search(r"\*\*\* ?END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK", raw, re.I)
    if m:
        raw = raw[:m.start()]
    return raw


def trim_to_range(t):
    if len(t) < MIN_LEN:
        return None
    if len(t) <= MAX_LEN:
        return t
    chunk = ""
    for s in re.split(r"(?<=[.!?])\s+", t):
        if len(chunk) + len(s) + 1 > MAX_LEN:
            break
        chunk = (chunk + " " + s).strip()
    return chunk if len(chunk) >= MIN_LEN else None


def looks_ok(t):
    if not (t[0].isupper() or t[0] in "\"'"):
        return False
    if t[-1] not in ".!?\"'" or t.isupper():
        return False
    if any(c in t for c in "[]*|{}<>=#") or "Gutenberg" in t:
        return False
    return sum(c.isdigit() for c in t) < 3


def candidates(raw_bytes):
    text = raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff")
    paras = re.split(r"\n\s*\n", strip_boilerplate(text))
    if len(paras) > 40:  # skip front matter / appendices
        paras = paras[int(len(paras) * 0.1): int(len(paras) * 0.9)]
    out = []
    for p in paras:
        t = clean(p)
        t = trim_to_range(t) if t else None
        if t and looks_ok(t):
            out.append(t)
    return out


def http_get(url, limit=8_000_000):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read(limit)


def format_author(authors):
    names = []
    for a in authors or []:
        n = a.get("name", "")
        if "," in n:
            last, first = n.split(",", 1)
            n = f"{first.strip()} {last.strip()}"
        names.append(n.strip())
    return " & ".join(n for n in names if n) or "Unknown author"


def pick_text_url(formats):
    for key, url in formats.items():
        if key.startswith("text/plain") and not url.endswith(".zip"):
            return url
    return None


def fetch_quote():
    """Pull a random passage from a random popular English Gutenberg book."""
    for _ in range(4):
        page = random.randint(1, 25)
        data = json.loads(http_get(f"{API}?languages=en&copyright=false&page={page}"))
        books = data.get("results", [])
        random.shuffle(books)
        for b in books[:5]:
            url = pick_text_url(b.get("formats", {}))
            if not url:
                continue
            try:
                cands = candidates(http_get(url))
            except Exception:
                continue
            if cands:
                return Quote(random.choice(cands), b["title"],
                             format_author(b.get("authors")))
    raise RuntimeError("no usable quote found")


class QuoteSource:
    """Fetches quotes, prefetching the next one while you type."""

    def __init__(self, offline=False):
        self.offline = offline
        self._next = None
        self._thread = None

    def _fetch_or_fallback(self):
        if self.offline:
            return random.choice(FALLBACK)
        try:
            return fetch_quote()
        except Exception:
            return random.choice(FALLBACK)

    def _work(self):
        self._next = self._fetch_or_fallback()

    def prefetch(self):
        if not self.offline and not (self._thread and self._thread.is_alive()):
            self._thread = threading.Thread(target=self._work, daemon=True)
            self._thread.start()

    def get(self):
        if self._thread:
            self._thread.join()
            self._thread = None
        q, self._next = self._next, None
        return q or self._fetch_or_fallback()


# --------------------------------------------------------------------------
# Typing session (no curses in here, so it's easy to test)
# --------------------------------------------------------------------------
class Session:
    def __init__(self, text, limit=TIME_LIMIT):
        self.text = text
        self.limit = limit
        self.typed = []
        self.errors = []       # (index, expected, got) for every wrong keystroke
        self.keystrokes = 0
        self.start = None
        self.end = None
        self.aborted = False
        self.timed_out = False

    def type_char(self, ch, now):
        if self.end is not None or len(self.typed) >= len(self.text):
            return
        if self.start is None:
            self.start = now
        i = len(self.typed)
        self.typed.append(ch)
        self.keystrokes += 1
        if ch != self.text[i]:
            self.errors.append((i, self.text[i], ch))
        if len(self.typed) == len(self.text):
            self.end = now

    def backspace(self):
        if self.end is None and self.typed:
            self.typed.pop()

    def abort(self, now):
        self.aborted = True
        self.end = now

    def finished(self, now):
        if self.end is not None:
            return True
        if self.start is not None and now - self.start >= self.limit:
            self.end = self.start + self.limit
            self.timed_out = True
            return True
        return False

    def elapsed(self, now):
        if self.start is None:
            return 0.0
        return min((self.end if self.end is not None else now) - self.start, self.limit)

    def correct(self):
        return sum(1 for i, c in enumerate(self.typed) if c == self.text[i])

    def uncorrected(self):
        return len(self.typed) - self.correct()

    def wpm(self, now):
        mins = max(self.elapsed(now), 1.0) / 60
        return (self.correct() / 5) / mins

    def raw_wpm(self, now):
        mins = max(self.elapsed(now), 1.0) / 60
        return (len(self.typed) / 5) / mins

    def accuracy(self):
        if not self.keystrokes:
            return 100.0
        return 100.0 * (self.keystrokes - len(self.errors)) / self.keystrokes


# --------------------------------------------------------------------------
# History / overall stats
# --------------------------------------------------------------------------
def load_history():
    try:
        return json.loads(HISTORY_FILE.read_text())
    except Exception:
        return []


def save_history(h):
    try:
        HISTORY_FILE.write_text(json.dumps(h[-500:], indent=1))
    except Exception:
        pass


def overall_wpm(entries):
    secs = sum(e["seconds"] for e in entries)
    if secs <= 0:
        return 0.0
    return (sum(e["correct"] for e in entries) / 5) / (secs / 60)


# --------------------------------------------------------------------------
# Curses UI
# --------------------------------------------------------------------------
GREEN = RED = CYAN = 0


def put(win, y, x, s, attr=0):
    h, w = win.getmaxyx()
    if y < 0 or y >= h or x >= w - 1:
        return
    try:
        win.addstr(y, x, s[: w - x - 1], attr)
    except curses.error:
        pass


def layout(text, width):
    """Word-wrap text; return a (row, col) for each character and the row count."""
    pos, row, col, i, n = [], 0, 0, 0, len(text)
    wrap_w = max(width - 1, 1)
    while i < n:
        j = text.find(" ", i)
        j = n if j == -1 else j + 1
        word = text[i:j]
        if col > 0 and col + len(word.rstrip()) > wrap_w:
            row, col = row + 1, 0
        for ch in word:
            if col >= width:
                row, col = row + 1, 0
            pos.append((row, col))
            col += 1
        i = j
    return pos, row + 1


def fmt_time(sec):
    sec = max(0, int(sec + 0.999))
    return f"{sec // 60}:{sec % 60:02d}"


def draw_test(stdscr, sess, now):
    h, w = stdscr.getmaxyx()
    stdscr.erase()
    if w < 30 or h < 12:
        put(stdscr, 0, 0, "Terminal too small - please enlarge it.")
        stdscr.refresh()
        return
    text_w = min(w - 4, 78)
    x0 = 2
    n, typed = len(sess.text), len(sess.typed)

    left = sess.limit - sess.elapsed(now)
    clock = fmt_time(left) if sess.start else f"{fmt_time(sess.limit)}  (starts when you type)"
    put(stdscr, 0, x0, "Gutenberg Type Test", curses.A_BOLD)
    put(stdscr, 0, max(x0 + 22, w - len(clock) - 12), f"Time left {clock}", curses.A_BOLD | CYAN)

    stats = (f"WPM {sess.wpm(now):5.1f}   Raw {sess.raw_wpm(now):5.1f}   "
             f"Acc {sess.accuracy():5.1f}%   Char {typed}/{n}   Errors {len(sess.errors)}")
    put(stdscr, 2, x0, stats)

    filled = int(text_w * typed / n)
    put(stdscr, 3, x0, "[" + "=" * min(filled, text_w - 2) +
        "-" * max(0, text_w - 2 - filled) + "]", CYAN)

    pos, nrows = layout(sess.text, text_w)
    y0 = 5
    for i, ch in enumerate(sess.text):
        r, c = pos[i]
        if i < typed:
            attr = GREEN if sess.typed[i] == ch else (RED | curses.A_BOLD)
        elif i == typed:
            attr = curses.A_REVERSE | curses.A_UNDERLINE
        else:
            attr = 0
        put(stdscr, y0 + r, x0 + c, ch, attr)

    y = y0 + nrows + 1
    unc = sess.uncorrected()
    put(stdscr, y, x0, f"Mistakes: {len(sess.errors)} total, {unc} uncorrected right now",
        curses.A_BOLD)
    recent = sess.errors[-5:]
    line = "  ".join(f"#{i + 1} '{e}'->'{g}'" for i, e, g in recent) or "(none yet)"
    put(stdscr, y + 1, x0, "Recent: " + line)
    put(stdscr, h - 1, x0, "Backspace corrects  -  Esc ends the test", curses.A_DIM)
    stdscr.refresh()


def run_test(stdscr, quote, limit):
    sess = Session(quote.text, limit)
    stdscr.timeout(100)
    while True:
        now = time.time()
        if sess.finished(now):
            break
        draw_test(stdscr, sess, now)
        key = stdscr.getch()
        if key == -1:
            continue
        if key == 27:
            sess.abort(time.time())
            break
        if key in (curses.KEY_BACKSPACE, 127, 8):
            sess.backspace()
        elif 32 <= key <= 126:
            sess.type_char(chr(key), time.time())
    stdscr.timeout(-1)
    curses.flushinp()
    return sess


def show_results(stdscr, sess, quote, session_log, history):
    now = sess.end or time.time()
    secs = sess.elapsed(now)
    counted = (not sess.aborted) and len(sess.typed) >= 10 and secs > 0
    if counted:
        entry = {"ts": int(time.time()), "correct": sess.correct(), "seconds": secs,
                 "wpm": round(sess.wpm(now), 1), "acc": round(sess.accuracy(), 1),
                 "title": quote.title}
        session_log.append(entry)
        history.append(entry)
        save_history(history)

    lines = []  # (text, attr)
    if sess.aborted:
        lines.append(("Test ended early (not counted in your averages)", curses.A_BOLD))
    elif sess.timed_out:
        pct = 100 * len(sess.typed) // len(sess.text)
        lines.append((f"Time's up! You got through {pct}% of the passage.", curses.A_BOLD))
    else:
        lines.append(("Passage complete!", curses.A_BOLD | GREEN))
    lines.append(("", 0))
    lines.append((f"Source:  {quote.title}", curses.A_BOLD))
    lines.append((f"Author:  {quote.author}" +
                  ("   (offline quote)" if quote.offline else ""), curses.A_BOLD))
    lines.append(("", 0))
    lines.append((f"This test:  {sess.wpm(now):.1f} WPM   (raw {sess.raw_wpm(now):.1f})   "
                  f"accuracy {sess.accuracy():.1f}%   time {secs:.1f}s", 0))
    lines.append((f"Chars: {len(sess.typed)}/{len(sess.text)} typed, {sess.correct()} correct   "
                  f"Mistakes: {len(sess.errors)} ({sess.uncorrected()} left uncorrected)", 0))
    if counted or session_log:
        best = max([e["wpm"] for e in history] + [0])
        lines.append((f"Session:    {overall_wpm(session_log):.1f} WPM over {len(session_log)} test(s)", CYAN))
        lines.append((f"All-time:   {overall_wpm(history):.1f} WPM over {len(history)} test(s)   "
                      f"best {best:.1f}", CYAN))
    lines.append(("", 0))

    if sess.errors:
        missed = Counter(e for _, e, _ in sess.errors).most_common(4)
        lines.append(("Most-missed keys: " + ", ".join(f"'{c}' x{n}" for c, n in missed), curses.A_BOLD))
        lines.append(("Mistake log:", curses.A_BOLD))
        h, _ = stdscr.getmaxyx()
        room = max(3, h - len(lines) - 3)
        for i, exp, got in sess.errors[:room]:
            fixed = i < len(sess.typed) and sess.typed[i] == sess.text[i]
            lines.append((f"  char {i + 1:>3}: wanted {exp!r}, typed {got!r}  "
                          f"{'fixed' if fixed else 'NOT fixed'}", RED if not fixed else 0))
        if len(sess.errors) > room:
            lines.append((f"  ... and {len(sess.errors) - room} more", curses.A_DIM))
    else:
        lines.append(("Flawless - no mistakes!", GREEN | curses.A_BOLD))

    stdscr.erase()
    for r, (s, a) in enumerate(lines):
        put(stdscr, r + 1, 2, s, a)
    h, _ = stdscr.getmaxyx()
    put(stdscr, h - 1, 2, "Enter = next quote    q = quit", curses.A_DIM)
    stdscr.refresh()
    while True:
        k = stdscr.getch()
        if k in (10, 13, curses.KEY_ENTER):
            return True
        if k in (ord("q"), ord("Q"), 27):
            return False


def app(stdscr, args):
    global GREEN, RED, CYAN
    curses.curs_set(0)
    stdscr.keypad(True)
    if curses.has_colors():
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_GREEN, -1)
        curses.init_pair(2, curses.COLOR_WHITE, curses.COLOR_RED)
        curses.init_pair(3, curses.COLOR_CYAN, -1)
        GREEN, RED, CYAN = (curses.color_pair(i) for i in (1, 2, 3))
    else:
        RED = curses.A_STANDOUT

    source = QuoteSource(offline=args.offline)
    history, session_log = load_history(), []
    while True:
        stdscr.erase()
        put(stdscr, 1, 2, "Fetching a passage from Project Gutenberg..." if not args.offline
            else "Picking a built-in passage...")
        stdscr.refresh()
        quote = source.get()
        source.prefetch()
        sess = run_test(stdscr, quote, args.time)
        if not show_results(stdscr, sess, quote, session_log, history):
            break


def main():
    ap = argparse.ArgumentParser(description="Gutenberg typing speed test")
    ap.add_argument("--time", type=int, default=TIME_LIMIT, help="time cap in seconds (default 120)")
    ap.add_argument("--offline", action="store_true", help="use built-in quotes, no network")
    args = ap.parse_args()
    os.environ.setdefault("ESCDELAY", "25")
    try:
        curses.wrapper(app, args)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
