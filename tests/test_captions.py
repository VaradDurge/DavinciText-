from fractions import Fraction

import pytest

from davtext.captions import (
    FPS,
    Caption,
    Word,
    apply_timing,
    build,
    clean_words,
    frames_to_timecode,
    group_words,
    seconds_to_frame,
    timecode_to_frames,
    to_frames,
    to_srt,
)


def W(text, start, end):
    return Word(text, start, end)


def texts(caps):
    return [c.text for c in caps]


# ------------------------------------------------------------------ grouping

def evenly(*tokens, step=0.4, dur=0.3):
    return [W(t, i * step, i * step + dur) for i, t in enumerate(tokens)]


def test_strict_count_last_may_be_short():
    caps = group_words(evenly("one", "two", "three", "four", "five"), 2)
    assert texts(caps) == ["one two", "three four", "five"]


@pytest.mark.parametrize("per", range(1, 7))
def test_never_more_than_per(per):
    words = evenly(*[f"w{i}" for i in range(23)])
    caps = group_words(words, per)
    assert all(len(c.text.split()) <= per for c in caps)
    assert " ".join(texts(caps)) == " ".join(w.text for w in words)  # no word lost or reordered


def test_pause_over_600ms_starts_new_caption():
    words = [W("hello", 0.0, 0.4), W("there", 1.01, 1.4), W("friend", 1.5, 1.9)]  # gap 0.61 s
    assert texts(group_words(words, 3)) == ["hello", "there friend"]


def test_pause_of_exactly_600ms_does_not_split():
    words = [W("hello", 0.0, 0.4), W("there", 1.0, 1.4)]
    assert texts(group_words(words, 2)) == ["hello there"]


def test_sentence_end_not_merged_with_lonely_next_word():
    words = evenly("Hello.", "How", "are", "you?")
    assert texts(group_words(words, 2)) == ["Hello.", "How are", "you?"]


def test_sentence_end_allowed_when_both_sides_have_two_words():
    words = evenly("Hi", "there.", "How", "are", "you", "today")
    assert texts(group_words(words, 4)) == ["Hi there. How are", "you today"]


def test_sentence_end_blocked_when_old_side_is_lonely():
    words = evenly("Yes.", "I", "think", "so")
    assert texts(group_words(words, 4)) == ["Yes.", "I think so"]


def test_sentence_end_blocked_when_new_side_would_be_lonely():
    # only 1 slot left -> "Okay" would dangle after the full stop
    words = evenly("That", "is", "fine.", "Okay", "then")
    assert texts(group_words(words, 4)) == ["That is fine.", "Okay then"]


def test_abbreviation_is_not_a_sentence_end():
    words = evenly("Ask", "Dr.", "Smith")
    assert texts(group_words(words, 3)) == ["Ask Dr. Smith"]


def test_question_with_closing_quote_is_sentence_end():
    words = evenly('"Really?"', "Yes")
    assert texts(group_words(words, 2)) == ['"Really?"', "Yes"]


def test_cjk_joins_without_spaces():
    assert texts(group_words(evenly("你", "好"), 2, "zh")) == ["你好"]


# ------------------------------------------------------------------ word cleanup

def test_punctuation_token_sticks_to_previous_word():
    raw = [{"word": "wait", "start": 0.0, "end": 0.3}, {"word": "—"}, {"word": "what", "start": 0.5, "end": 0.8}]
    assert [w.text for w in clean_words(raw)] == ["wait—", "what"]


def test_untimed_words_are_interpolated_between_neighbours():
    raw = [{"word": "in", "start": 0.0, "end": 0.2}, {"word": "1999"}, {"word": "we", "start": 1.0, "end": 1.2}]
    w = clean_words(raw)
    assert (w[1].start, w[1].end) == (0.2, 1.0)


def test_vad_trims_word_edges_into_speech():
    raw = [{"word": "end", "start": 1.0, "end": 2.5}]  # aligner stretched the word into silence
    w = clean_words(raw, speech=[(0.9, 1.6)])
    assert (w[0].start, w[0].end) == (1.0, 1.6)


# ------------------------------------------------------------------ timing rules (seconds)

def test_small_gap_closed_large_gap_kept():
    caps = apply_timing([Caption("a", 0.0, 1.0), Caption("b", 1.2, 2.0), Caption("c", 2.5, 3.0)])
    assert caps[0].end == 1.2       # 0.2 s gap < 0.25 -> extended
    assert caps[1].end == 2.0       # 0.5 s gap -> real gap, screen empty
    assert caps[2].end == 3.0


def test_min_duration_does_not_overlap_next():
    caps = apply_timing([Caption("a", 0.0, 0.1), Caption("b", 0.2, 0.5), Caption("c", 2.0, 2.05)])
    assert caps[0].end == 0.2       # wanted 0.3, capped at next start
    assert caps[2].end == pytest.approx(2.3)


# ------------------------------------------------------------------ frames

def test_fps_values_are_exact_ntsc_rationals():
    assert FPS["23.976"] == Fraction(24000, 1001)
    assert FPS["29.97"] == Fraction(30000, 1001)
    assert FPS["59.94"] == Fraction(60000, 1001)


def test_seconds_to_frame_2997():
    fps = FPS["29.97"]
    assert seconds_to_frame(1.0, fps) == 30          # 29.97 -> 30
    assert seconds_to_frame(60.0, fps) == 1798       # 1798.2 -> 1798
    assert seconds_to_frame(600.0, fps) == 17982     # exactly 17982 frames in 10 min
    assert seconds_to_frame(3600.0, fps) == 107892   # 107892.107... -> 107892


def test_seconds_to_frame_rounds_half_up_not_bankers():
    assert seconds_to_frame(0.0625, FPS["24"]) == 2   # 1.5 -> 2
    assert seconds_to_frame(0.1041666, FPS["24"]) == 2  # 2.4999984 -> 2
    assert seconds_to_frame(0.0208333, FPS["24"]) == 0  # 0.4999992 -> 0


def test_2398_long_file_does_not_drift():
    # 30 min at 23.976: frame = round(1800 * 24000/1001) = round(43156.84) = 43157 (24 fps would give 43200)
    assert seconds_to_frame(1800.0, FPS["23.976"]) == 43157


def test_timecode_ndf():
    assert timecode_to_frames("01:00:00:00", FPS["24"]) == 86400
    assert timecode_to_frames("01:00:00:00", FPS["23.976"]) == 86400   # NDF counts 24 per second
    assert timecode_to_frames("01:00:00:00", FPS["29.97"]) == 108000
    assert timecode_to_frames("00:00:01:05", FPS["25"]) == 30


def test_timecode_drop_frame_2997():
    fps = FPS["29.97"]
    assert timecode_to_frames("01:00:00;00", fps) == 107892
    assert timecode_to_frames("00:01:00;02", fps) == 1800
    assert timecode_to_frames("00:10:00;00", fps) == 17982
    for n in (0, 1799, 1800, 17981, 17982, 107892, 123456):
        assert timecode_to_frames(frames_to_timecode(n, fps, drop=True), fps) == n


def test_timecode_validation():
    with pytest.raises(ValueError):
        timecode_to_frames("01:00:00:24", FPS["24"])
    with pytest.raises(ValueError):
        timecode_to_frames("01:00:00;00", FPS["25"])
    with pytest.raises(ValueError):
        timecode_to_frames("1:00", FPS["24"])


def test_to_frames_adds_start_timecode_and_end_is_exclusive():
    [c] = to_frames([Caption("hi", 1.0, 2.0)], "24", "01:00:00:00")
    assert (c.start_frame, c.end_frame) == (24, 48)
    assert (c.record_start, c.record_end) == (86424, 86448)


def test_to_frames_2997_with_pause():
    caps = [Caption("a b", 0.5, 1.2), Caption("c d", 2.0, 2.6)]  # 0.8 s pause stays empty
    out = to_frames(caps, "29.97", "01:00:00:00")
    assert [(c.start_frame, c.end_frame) for c in out] == [(15, 36), (60, 78)]
    assert out[1].record_start - out[0].record_end == 24  # real gap on screen


def test_min_duration_in_frames_rounding_cannot_shrink_below_03s():
    # 0.3 s at 24 fps is 7.2 frames; 0.01->0.31 s rounds to 0..7 = 7 frames < 0.3 s -> 8 frames
    [c] = to_frames([Caption("x", 0.01, 0.31)], "24", "00:00:00:00")
    assert c.end_frame - c.start_frame == 8


def test_never_overlap_after_rounding():
    caps = [Caption("a", 0.0, 0.52), Caption("b", 0.51, 0.9), Caption("c", 0.9, 0.95)]
    out = to_frames(caps, "24", "00:00:00:00")
    for x, y in zip(out, out[1:]):
        assert x.end_frame <= y.start_frame
    assert all(c.end_frame > c.start_frame for c in out)


@pytest.mark.parametrize("fps_key", list(FPS))
def test_build_end_to_end_invariants(fps_key):
    words = evenly(*[f"w{i}" for i in range(40)], step=0.21, dur=0.15)
    words += [W("after", 20.0, 20.3), W("pause.", 20.35, 20.7)]
    out = build(words, 2, fps_key, "01:00:00:00")
    base = timecode_to_frames("01:00:00:00", FPS[fps_key])
    for x, y in zip(out, out[1:]):
        assert x.record_end <= y.record_start
    for c in out:
        assert c.record_start == base + c.start_frame
        assert c.end_frame > c.start_frame
    assert out[-2].end_frame < out[-1].start_frame  # long pause -> empty screen


def test_srt_uses_real_time_from_frames_2997():
    [c] = to_frames([Caption("hi", 1.0, 2.0)], "29.97", "01:00:00:00")
    srt = to_srt([c], "29.97")
    # frame 30 at 29.97 = 1.001 s, frame 60 = 2.002 s
    assert srt == "1\n00:00:01,001 --> 00:00:02,002\nhi\n"
