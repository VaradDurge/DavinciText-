"""Pure caption logic: word cleanup, grouping, timing rules, frame/timecode math, SRT, report.

Single source of truth for timing: integer frames *relative to media start* (end exclusive).
SRT, the Lua script and the test report are all derived from those frames.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from fractions import Fraction

FPS: dict[str, Fraction] = {
    "23.976": Fraction(24000, 1001),
    "24": Fraction(24),
    "25": Fraction(25),
    "29.97": Fraction(30000, 1001),
    "30": Fraction(30),
    "50": Fraction(50),
    "59.94": Fraction(60000, 1001),
    "60": Fraction(60),
}

MAX_PAUSE = 0.6      # never group across a pause longer than this (s)
CLOSE_GAP = 0.25     # gaps shorter than this are closed by extending the previous caption (s)
MIN_DURATION = 0.3   # minimum on-screen time (s), never overlapping the next caption
NO_SPACE_LANGS = {"zh", "ja", "th", "lo", "km", "my", "yue"}  # alignment yields characters, join without spaces

_SENTENCE_END = re.compile(r"[.!?…。！？][\"'”’)\]»」』]*$")
_ABBREV = {"mr.", "mrs.", "ms.", "dr.", "st.", "vs.", "etc.", "e.g.", "i.e.", "jr.", "sr.", "prof."}
_HAS_WORD_CHAR = re.compile(r"\w")


@dataclass(frozen=True)
class Word:
    text: str
    start: float
    end: float
    score: float | None = None


@dataclass(frozen=True)
class Caption:
    text: str
    start: float  # seconds from media start
    end: float


@dataclass(frozen=True)
class FramedCaption:
    text: str
    start: float        # seconds (after timing rules, before frame rounding)
    end: float
    start_frame: int    # relative to media start, inclusive
    end_frame: int      # relative to media start, exclusive
    record_start: int   # absolute timeline frame (start timecode applied)
    record_end: int     # exclusive


# ---------------------------------------------------------------- words

def is_sentence_end(text: str) -> bool:
    return text.lower() not in _ABBREV and bool(_SENTENCE_END.search(text))


def clean_words(raw: list[dict], speech: list[tuple[float, float]] | None = None) -> list[Word]:
    """raw: [{'word','start'?, 'end'?, 'score'?}] in spoken order.

    - punctuation-only tokens are glued onto their neighbour word
    - words the aligner could not time (digits, symbols) get interpolated times
    - word edges are trimmed to VAD speech regions so silence never sits inside a word
    """
    tokens = [(str(w.get("word", "")).strip(), w.get("start"), w.get("end"), w.get("score")) for w in raw]
    tokens = [t for t in tokens if t[0]]
    merged: list[list] = []
    pending_prefix = ""
    for text, start, end, score in tokens:
        if not _HAS_WORD_CHAR.search(text):
            if merged:
                merged[-1][0] += text
            else:
                pending_prefix += text
            continue
        merged.append([pending_prefix + text, start, end, score])
        pending_prefix = ""
    words = _fill_missing_times(merged)
    if speech:
        words = [_trim_to_speech(w, speech) for w in words]
    return words


def _fill_missing_times(items: list[list]) -> list[Word]:
    out: list[Word] = []
    i = 0
    while i < len(items):
        text, start, end, score = items[i]
        if start is not None and end is not None:
            out.append(Word(text, float(start), max(float(end), float(start)), score))
            i += 1
            continue
        j = i  # run of untimed words [i, j)
        while j < len(items) and (items[j][1] is None or items[j][2] is None):
            j += 1
        lo = out[-1].end if out else 0.0
        hi = float(items[j][1]) if j < len(items) else lo + 0.3 * (j - i)
        hi = max(hi, lo)
        lengths = [max(len(items[k][0]), 1) for k in range(i, j)]
        total = sum(lengths)
        t = lo
        for k, n in zip(range(i, j), lengths):
            span = (hi - lo) * n / total
            out.append(Word(items[k][0], t, t + span, None))
            t += span
        i = j
    return out


def _trim_to_speech(w: Word, speech: list[tuple[float, float]]) -> Word:
    hits = [(s, e) for s, e in speech if s < w.end and e > w.start]
    if not hits:
        return w  # ponytail: aligner and VAD disagree; trust the aligner rather than drop a word
    start, end = max(w.start, hits[0][0]), min(w.end, hits[-1][1])
    return replace(w, start=start, end=end) if end > start else w


# ---------------------------------------------------------------- grouping

def _tail_len(group: list[Word]) -> int:
    """Words of the sentence that ends at group[-1] which are inside this group."""
    n = 1
    for w in reversed(group[:-1]):
        if is_sentence_end(w.text):
            break
        n += 1
    return n


def _should_break(group: list[Word], i: int, words: list[Word], per: int) -> bool:
    w = words[i]
    if len(group) >= per:
        return True
    if w.start - group[-1].end > MAX_PAUSE:
        return True
    if is_sentence_end(group[-1].text):
        # Crossing a sentence end is only allowed when neither side is a lonely word:
        # the finished sentence has >=2 words here and the new one can bring >=2 words too.
        nxt = words[i + 1] if i + 1 < len(words) else None
        new_side_ok = (
            per - len(group) >= 2
            and nxt is not None
            and not is_sentence_end(w.text)
            and nxt.start - w.end <= MAX_PAUSE
        )
        return not (_tail_len(group) >= 2 and new_side_ok)
    return False


def group_words(words: list[Word], per: int, language: str | None = None) -> list[Caption]:
    if not 1 <= per <= 6:
        raise ValueError("words per caption must be 1..6")
    joiner = "" if (language or "").lower() in NO_SPACE_LANGS else " "
    groups: list[list[Word]] = []
    for i, w in enumerate(words):
        if groups and not _should_break(groups[-1], i, words, per):
            groups[-1] = [*groups[-1], w]
        else:
            groups.append([w])
    return [Caption(joiner.join(w.text for w in g), g[0].start, g[-1].end) for g in groups]


def apply_timing(caps: list[Caption]) -> list[Caption]:
    """Seconds-domain rules: min on-screen time and closing tiny gaps, never past the next start."""
    out = []
    for i, c in enumerate(caps):
        nxt = caps[i + 1].start if i + 1 < len(caps) else math.inf
        end = max(c.end, min(c.start + MIN_DURATION, nxt))
        if end < nxt and nxt - end < CLOSE_GAP:
            end = nxt
        out.append(replace(c, end=end))
    return out


# ---------------------------------------------------------------- frames & timecode

def _exact(x: float) -> Fraction:
    return Fraction(repr(float(x)))  # the decimal value as printed, not the binary float


def seconds_to_frame(seconds: float, fps: Fraction) -> int:
    """Nearest frame, halves round up (no banker's rounding)."""
    return math.floor(_exact(seconds) * fps + Fraction(1, 2))


def _nominal(fps: Fraction) -> int:
    return round(fps)


def parse_timecode(tc: str) -> tuple[int, int, int, int, bool]:
    m = re.fullmatch(r"\s*(\d{1,2})[:](\d{2})[:](\d{2})([:;.,])(\d{2})\s*", tc or "")
    if not m:
        raise ValueError(f"bad timecode {tc!r}, expected HH:MM:SS:FF (use ; before FF for drop-frame)")
    h, mi, s, f = (int(m.group(k)) for k in (1, 2, 3, 5))
    if mi > 59 or s > 59:
        raise ValueError(f"bad timecode {tc!r}")
    return h, mi, s, f, m.group(4) in ";.,"


def timecode_to_frames(tc: str, fps: Fraction) -> int:
    h, mi, s, f, drop = parse_timecode(tc)
    nom = _nominal(fps)
    if f >= nom:
        raise ValueError(f"frame {f} out of range for {float(fps):g} fps")
    frames = (h * 3600 + mi * 60 + s) * nom + f
    if drop:
        if fps.denominator != 1001:
            raise ValueError("drop-frame timecode only exists for 29.97 / 59.94")
        d = nom // 15  # 2 for 29.97, 4 for 59.94
        minutes = h * 60 + mi
        frames -= d * (minutes - minutes // 10)
    return frames


def frames_to_timecode(frames: int, fps: Fraction, drop: bool = False) -> str:
    nom = _nominal(fps)
    sep = ":"
    if drop and fps.denominator == 1001:
        d = nom // 15
        per10 = nom * 600 - d * 9
        per1 = nom * 60 - d
        tens, rem = divmod(frames, per10)
        frames += d * 9 * tens + (d * ((rem - d) // per1) if rem > d else 0)
        sep = ";"
    f = frames % nom
    s = frames // nom
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}{sep}{f:02d}"


def to_frames(caps: list[Caption], fps_key: str, start_tc: str) -> list[FramedCaption]:
    """Round to nearest frame, enforce >=1 frame, min on-screen time and no overlap."""
    if fps_key not in FPS:
        raise ValueError(f"unsupported frame rate {fps_key!r}")
    fps = FPS[fps_key]
    base = timecode_to_frames(start_tc, fps)
    min_frames = math.ceil(MIN_DURATION * fps)
    raw = [(seconds_to_frame(c.start, fps), seconds_to_frame(c.end, fps)) for c in caps]
    out: list[FramedCaption] = []
    prev_end = 0
    for i, c in enumerate(caps):
        s = max(raw[i][0], prev_end)
        e = max(raw[i][1], s + 1)
        nxt = raw[i + 1][0] if i + 1 < len(raw) else math.inf
        if e - s < min_frames:
            e = max(e, min(s + min_frames, nxt))
        out.append(FramedCaption(c.text, c.start, c.end, s, e, base + s, base + e))
        prev_end = e
    return out


def build(words: list[Word], per: int, fps_key: str, start_tc: str, language: str | None = None) -> list[FramedCaption]:
    return to_frames(apply_timing(group_words(words, per, language)), fps_key, start_tc)


# ---------------------------------------------------------------- outputs

def _srt_time(frames: int, fps: Fraction) -> str:
    ms = math.floor(Fraction(frames) * 1000 / fps + Fraction(1, 2))
    s, ms = divmod(ms, 1000)
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d},{ms:03d}"


def to_srt(caps: list[FramedCaption], fps_key: str) -> str:
    fps = FPS[fps_key]
    blocks = [
        f"{i}\n{_srt_time(c.start_frame, fps)} --> {_srt_time(c.end_frame, fps)}\n{c.text}\n"
        for i, c in enumerate(caps, 1)
    ]
    return "\n".join(blocks)


def report(caps: list[FramedCaption], fps_key: str, start_tc: str) -> str:
    fps = FPS[fps_key]
    drop = parse_timecode(start_tc)[4]
    lines = [
        f"Test mode | {len(caps)} captions | {fps_key} fps | start {start_tc}",
        f"{'#':>5}  {'start s':>9}  {'end s':>9}  {'start f':>8}  {'end f':>8}  {'TC in':>11}  {'TC out':>11}  text",
    ]
    for i, c in enumerate(caps, 1):
        lines.append(
            f"{i:>5}  {c.start:>9.3f}  {c.end:>9.3f}  {c.record_start:>8}  {c.record_end:>8}  "
            f"{frames_to_timecode(c.record_start, fps, drop):>11}  {frames_to_timecode(c.record_end, fps, drop):>11}  {c.text}"
        )
    return "\n".join(lines)
