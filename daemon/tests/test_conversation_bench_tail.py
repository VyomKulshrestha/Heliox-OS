"""The slow end beside the median: p90 and its minimum count, the output line's latency in every first sound, and the
lines a quiet run prints for the documents. Pure, except for one stand-in output line."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from benchmarks.conversation_bench import report, scoring, stages, tail, text_replay, voice_latency
from benchmarks.conversation_bench import timeline as tl
from pilot.system import voice


def test_p90_is_a_time_that_was_measured_with_two_turns_beyond_it():
    turns = [float(n) for n in range(1, 21)]
    assert tail.p90(turns) == 18.0 and tail.p90(list(reversed(turns))) == 18.0
    assert tail.p90([1.0] * 19 + [60.0]) == 1.0  # one odd turn does not set it
    assert tail.p90([float(n) for n in range(1, 25)]) == 22.0


def test_p90_is_not_given_for_too_few_turns_and_the_table_says_why():
    assert tail.p90([1.0] * (tail.P90_MIN_TURNS - 1)) is None and tail.p90([]) is None
    assert tail.p90_text(None, 12) == "- (12 of 20 turns)"
    assert tail.p90_text(2.014, 24) == "2.01 s" and tail.p90_text(float("inf"), 24) == "never"


def outcomes(seconds: list[float]) -> list[scoring.Outcome]:
    scenario = SimpleNamespace(voice="synthetic")
    return [
        scoring.Outcome(scenario, "as-recorded", "cloud", tl.Measures(), True, contributions=[("1.1b", s), ("1.1c", s)])
        for s in seconds
    ]


def test_the_scorecard_shows_p90_beside_the_median_and_only_there():
    median, worst = scoring.scorecard(outcomes([1.0 + n / 10 for n in range(20)]))
    assert (median.line, median.value, median.p90, median.n) == ("1.1b", pytest.approx(1.95), pytest.approx(2.7), 20)
    assert worst.line == "1.1c" and worst.p90 is None
    first, second = report.table([median, worst]).splitlines()[2:]
    assert "2.70 s" in first and "turns)" not in second
    few = scoring.scorecard(outcomes([1.0, 2.0]))[0]
    assert few.p90 is None and "- (2 of 20 turns)" in report.table([few])


def ev(t, kind, detail="", **data):
    return tl.Event(t, kind, detail, data)


def turn(delay: float) -> list[tl.Event]:
    data = {"output_delay_s": delay} if delay else {}
    return [
        ev(10.0, tl.LAST_WORD, audio_t=5.0), ev(10.5, tl.DISPATCH, audio_t=5.5),
        ev(11.0, tl.SPEAKS, "It is Canberra.", audio_t=6.0), ev(11.4, tl.AUDIO_STARTS, audio_t=6.4, **data),
    ]  # fmt: skip


@pytest.mark.parametrize("delay", [0.0, 0.025])
def test_the_first_sound_is_the_one_at_the_speaker_in_every_bench(delay):
    events = turn(delay)
    assert tl.measure(events).reply_start == pytest.approx(1.4 + delay)
    found = voice_latency.stages(events)
    assert (
        found["first sound"] == found["answer sound"] == {"audio": round(1.4 + delay, 3), "wall": round(1.4 + delay, 3)}
    )
    assert found["first sentence"]["audio"] == 1.0  # not a sound: unchanged
    synthesis = stages.breakdown(events)["synthesis"]
    assert synthesis["wall"] == synthesis["audio"] == pytest.approx(0.4 + delay)


def test_the_voice_stops_when_the_device_has_played_what_it_held():
    events = [ev(1.0, tl.AUDIO_STARTS, output_delay_s=0.09), ev(3.0, tl.FIRST_WORD), ev(3.4, tl.BARGE_IN),
              ev(3.41, tl.CUT_OFF)]  # fmt: skip
    assert tl.measure(events).stop_time == pytest.approx(0.50)


def rows(count: int, cpu: float = 10.0) -> list[dict]:
    return [{"route": "model answer", "voice": "synthetic", "cpu_percent": cpu, "seconds": 0.6,
             "answer sound": {"audio": 1.0 + n / 100, "wall": 0.0}} for n in range(count)]  # fmt: skip


def test_a_quiet_run_prints_the_lines_for_the_documents_from_the_answers_not_the_hums():
    found = voice_latency.summary(rows(24), 50.0)
    lines = voice_latency.lines_to_publish(found, "kokoro_tts on cpu", "the output device is included")
    assert lines[0] == "Table row: | kokoro_tts on cpu | 1.11 s | 1.21 s | 1.23 s | 24 |"
    assert "1.11 s (median) and 1.21 s (p90) over 24 turns" in lines[1]


def test_too_few_or_loaded_turns_publish_nothing():
    few = voice_latency.lines_to_publish(voice_latency.summary(rows(12), 50.0), "v", "o")
    assert few == ["Nothing to publish: 12 quiet model answers, and p90 needs 20."]
    loaded = voice_latency.summary(rows(24) + rows(1, cpu=90.0), 50.0)
    assert voice_latency.lines_to_publish(loaded, "v", "o") == [
        "Nothing to publish: 1 model answers were taken under load."
    ]
    assert voice_latency.lines_to_publish({}, "v", "o")[0].startswith("Nothing to publish: 0 quiet")


def test_the_text_replay_reports_it_too():
    found = text_replay.summary([{"route decided": n / 10, "failed": ""} for n in range(20)])
    assert found["route decided"]["p90"] == 1.7 and found["route decided"]["n"] == 20


def test_the_output_lines_latency_is_read_from_a_line_opened_with_silence_and_closed(monkeypatch):
    opened = []

    class Stream:
        latency = 0.042
        active = True

        def __init__(self, **options):
            opened.append(self)

        def start(self):
            pass

        def abort(self):
            self.active = False

        close = abort

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(OutputStream=Stream))
    monkeypatch.setattr("pilot.system.audio_health.default_speaker_name", lambda: "Speakers")
    assert voice.measure_output_latency() == (0.042, "default")
    assert len(opened) == 1 and opened[0].active is False
