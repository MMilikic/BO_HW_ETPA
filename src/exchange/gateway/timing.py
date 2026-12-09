"""Where the time goes: eight moments in each command's life, in the gateway.

Each command that reaches the engine gets one record, keyed by its
`engine_sequence_number` so it can be matched with the journal's record of the same
command. A query is never sequenced, so it has no number and gets no record. The
moments are read from a monotonic clock, which never goes backwards:

    received     the read arrived (the stamp the loop took as `poll` handed it
                 over; for a connection's end, when the venue learned of it)
    dequeued     it was taken from its connection's queue      queue wait
    decoded      it was decoded, and the connection's checks    decode and session
                 passed
    journalled   it was made a command, sequenced and written   command, sequence and
                 to the journal                                 journal
    matched      engine.handle returned                         match
    published    publisher.consume returned                     publish
    routed       its messages were handed to their sessions     route
                 and the feed
    written      the cycle's output was handed to the sockets,  the rest of the cycle,
                 as much as they would take                     then the write

The last interval is mostly not the write. What a frame causes is sent only with the
cycle's output, so it waits while the cycle processes every later frame, up to the cap,
and does the time-based work. That is the cost of writing once per cycle, not a slow
socket.

Validation, the risk check and matching are one interval here, match, because the
engine reads no clock and the gateway can only time what it calls.

Records stay in memory while the venue runs: writing them out would be I/O on the
very path being measured. When the venue stops they are written to a CSV file, one
row per command in order, so the shape of the tail survives: a pause shows as a stretch
of adjacent slow rows, which a histogram would smear away.
"""

import csv
from collections.abc import Callable, Sequence
from dataclasses import astuple, dataclass, fields
from pathlib import Path

from protocol.types import Nanos, SequenceNumber

_ONE_MICROSECOND_NS = 1_000
_ONE_SECOND_NS = 1_000_000_000
_INTERVAL_NAME_WIDTH = 30
# As a float, 99.9% of 1,000 is a hair over 999, and its rank would come out one too
# high.
_P50_E1 = 500
_P90_E1 = 900
_P99_E1 = 990
_P99_9_E1 = 999
_P100_E1 = 1_000


@dataclass(frozen=True, kw_only=True)
class TimingRecord:
    engine_sequence_number: SequenceNumber
    received_monotonic_ns: Nanos
    dequeued_monotonic_ns: Nanos
    decoded_monotonic_ns: Nanos
    journalled_monotonic_ns: Nanos
    matched_monotonic_ns: Nanos
    published_monotonic_ns: Nanos
    routed_monotonic_ns: Nanos
    written_monotonic_ns: Nanos


class Stopwatch:
    """The moments of one item's journey, stamped as it passes each one."""

    def __init__(self, monotonic_ns: Callable[[], Nanos]) -> None:
        self._monotonic_ns = monotonic_ns
        self._received_monotonic_ns: Nanos | None = None
        self._dequeued_monotonic_ns: Nanos | None = None
        self._decoded_monotonic_ns: Nanos | None = None
        self._engine_sequence_number: SequenceNumber | None = None
        self._journalled_monotonic_ns: Nanos | None = None
        self._matched_monotonic_ns: Nanos | None = None
        self._published_monotonic_ns: Nanos | None = None
        self._routed_monotonic_ns: Nanos | None = None

    def record_dequeued(self, received_monotonic_ns: Nanos) -> None:
        self._received_monotonic_ns = received_monotonic_ns
        self._dequeued_monotonic_ns = self._monotonic_ns()

    def record_decoded(self) -> None:
        self._decoded_monotonic_ns = self._monotonic_ns()

    def record_sequenced(self, engine_sequence_number: SequenceNumber) -> None:
        self._engine_sequence_number = engine_sequence_number

    def record_journalled(self) -> None:
        self._journalled_monotonic_ns = self._monotonic_ns()

    def record_matched(self) -> None:
        self._matched_monotonic_ns = self._monotonic_ns()

    def record_published(self) -> None:
        self._published_monotonic_ns = self._monotonic_ns()

    def record_routed(self) -> None:
        self._routed_monotonic_ns = self._monotonic_ns()

    def _make_timing_record(self, written_monotonic_ns: Nanos) -> TimingRecord | None:
        """The whole record, or None if the item was never sequenced."""
        if self._routed_monotonic_ns is None:
            return None
        assert self._engine_sequence_number is not None
        assert self._received_monotonic_ns is not None
        assert self._dequeued_monotonic_ns is not None
        assert self._decoded_monotonic_ns is not None
        assert self._journalled_monotonic_ns is not None
        assert self._matched_monotonic_ns is not None
        assert self._published_monotonic_ns is not None
        return TimingRecord(
            engine_sequence_number=self._engine_sequence_number,
            received_monotonic_ns=self._received_monotonic_ns,
            dequeued_monotonic_ns=self._dequeued_monotonic_ns,
            decoded_monotonic_ns=self._decoded_monotonic_ns,
            journalled_monotonic_ns=self._journalled_monotonic_ns,
            matched_monotonic_ns=self._matched_monotonic_ns,
            published_monotonic_ns=self._published_monotonic_ns,
            routed_monotonic_ns=self._routed_monotonic_ns,
            written_monotonic_ns=written_monotonic_ns,
        )


class NullStopwatch:
    def record_dequeued(self, received_monotonic_ns: Nanos) -> None:
        pass

    def record_decoded(self) -> None:
        pass

    def record_sequenced(self, engine_sequence_number: SequenceNumber) -> None:
        pass

    def record_journalled(self) -> None:
        pass

    def record_matched(self) -> None:
        pass

    def record_published(self) -> None:
        pass

    def record_routed(self) -> None:
        pass


class TimingRecorder:
    """Every record of a run, in the order each command's messages were written out."""

    def __init__(self, monotonic_ns: Callable[[], Nanos]) -> None:
        self._monotonic_ns = monotonic_ns
        self._records: list[TimingRecord] = []
        self._stopwatches_this_cycle: list[Stopwatch] = []

    def start(self) -> Stopwatch:
        """A stopwatch for the next item to be taken from its queue. It stamps nothing
        until its `record_dequeued`."""
        stopwatch = Stopwatch(self._monotonic_ns)
        self._stopwatches_this_cycle.append(stopwatch)
        return stopwatch

    def record_written(self) -> None:
        """This cycle's output has been written: finish every record the cycle
        opened."""
        written_monotonic_ns = self._monotonic_ns()
        for stopwatch in self._stopwatches_this_cycle:
            record = stopwatch._make_timing_record(written_monotonic_ns)
            if record is not None:
                self._records.append(record)
        self._stopwatches_this_cycle.clear()

    def get_records(self) -> Sequence[TimingRecord]:
        return self._records


def write_timing_records(records: Sequence[TimingRecord], path: Path) -> None:
    """Write `records` to `path` as CSV, one row per record under a header of field
    names, overwriting any file there."""
    with path.open("w", newline="") as timings_file:
        writer = csv.writer(timings_file, lineterminator="\n")
        writer.writerow([field.name for field in fields(TimingRecord)])
        for record in records:
            writer.writerow(astuple(record))


def percentile(durations_ns: Sequence[Nanos], percent_e1: int) -> Nanos:
    """The duration that `percent_e1` tenths of a percent of `durations_ns` are at or
    below, by nearest rank: 990 gives the 99th percentile. It is always a duration that
    was measured, never one made up between two. `durations_ns` must not be empty, and
    `percent_e1` is from 0, the shortest, to 1,000, the longest."""
    ordered_durations_ns = sorted(durations_ns)
    rank = _nearest_rank(len(ordered_durations_ns), percent_e1)
    return ordered_durations_ns[rank - 1]


def timing_summary(records: Sequence[TimingRecord]) -> str:
    """A line giving the command count, the throughput from the first command received
    to the last written, and how many commands the tail percentiles rest on; under it,
    a table of each interval's percentiles and maximum, in microseconds. If there are
    no records, a line saying so instead."""
    if not records:
        return "No commands were timed."
    command_count = len(records)
    first_received_monotonic_ns = min(
        record.received_monotonic_ns for record in records
    )
    last_written_monotonic_ns = max(record.written_monotonic_ns for record in records)
    elapsed_ns = last_written_monotonic_ns - first_received_monotonic_ns
    if elapsed_ns > 0:
        commands_per_second = command_count / (elapsed_ns / _ONE_SECOND_NS)
        throughput_text = f"{commands_per_second:,.0f} a second"
    else:
        throughput_text = "no time measured between them"
    command_count_at_or_above_p99 = (
        command_count - _nearest_rank(command_count, _P99_E1) + 1
    )
    command_count_at_or_above_p99_9 = (
        command_count - _nearest_rank(command_count, _P99_9_E1) + 1
    )
    lines = [
        f"{command_count:,} commands, {throughput_text}. p99 rests on the slowest "
        f"{command_count_at_or_above_p99:,} of them, p99.9 on the slowest "
        f"{command_count_at_or_above_p99_9:,}.",
        "",
        f"{'microseconds':<{_INTERVAL_NAME_WIDTH}}{'p50':>10}{'p90':>10}{'p99':>10}"
        f"{'p99.9':>10}{'max':>10}",
    ]
    for interval_name, durations_ns in _interval_names_and_durations_ns(records):
        columns = [
            percentile(durations_ns, percent_e1)
            for percent_e1 in (_P50_E1, _P90_E1, _P99_E1, _P99_9_E1, _P100_E1)
        ]
        rendered_columns = "".join(
            f"{duration_ns / _ONE_MICROSECOND_NS:>10.1f}" for duration_ns in columns
        )
        lines.append(f"{interval_name:<{_INTERVAL_NAME_WIDTH}}{rendered_columns}")
    return "\n".join(lines)


def _nearest_rank(duration_count: int, percent_e1: int) -> int:
    """The 1-based position, in ascending order, of the `percent_e1` percentile among
    `duration_count` durations; at least 1."""
    rank = _quotient_rounded_up(percent_e1 * duration_count, _P100_E1)
    return max(rank, 1)


def _quotient_rounded_up(numerator: int, denominator: int) -> int:
    return (numerator + denominator - 1) // denominator


def _interval_names_and_durations_ns(
    records: Sequence[TimingRecord],
) -> list[tuple[str, list[Nanos]]]:
    """Each interval's name, beside its duration in every record."""
    return [
        (
            "queue wait",
            [r.dequeued_monotonic_ns - r.received_monotonic_ns for r in records],
        ),
        (
            "decode and session",
            [r.decoded_monotonic_ns - r.dequeued_monotonic_ns for r in records],
        ),
        (
            "command, sequence and journal",
            [r.journalled_monotonic_ns - r.decoded_monotonic_ns for r in records],
        ),
        (
            "match",
            [r.matched_monotonic_ns - r.journalled_monotonic_ns for r in records],
        ),
        (
            "publish",
            [r.published_monotonic_ns - r.matched_monotonic_ns for r in records],
        ),
        ("route", [r.routed_monotonic_ns - r.published_monotonic_ns for r in records]),
        (
            "rest of cycle, then write",
            [r.written_monotonic_ns - r.routed_monotonic_ns for r in records],
        ),
        (
            "received to written",
            [r.written_monotonic_ns - r.received_monotonic_ns for r in records],
        ),
    ]
