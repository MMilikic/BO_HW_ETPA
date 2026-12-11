"""A feed listener: each channel's numbering, the book rebuilt from the feed, and the
resync from a snapshot.

The feed is UDP multicast, so a datagram can be lost, heard twice or heard out of order,
and nothing tells the listener but the sequence numbers. The book is rebuilt from the
incremental channel's deltas, and drawn only while the listener can vouch for it: heard
from message 1 with no gap since, or resynced from a snapshot. Otherwise it is unknown,
and says why. A silently wrong book is worse than none.

A model: datagrams and the monotonic time in, a list of feed events out, which the
program prints or draws.

Simplified: one instrument, so `instrument_id` is carried in the messages and never
read. A real listener resyncs from a snapshot like this one, or asks a recovery
service for what it missed; this venue has no recovery service.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum

from protocol.codec import ProtocolError, ProtocolProblem, decode_feed_datagram
from protocol.messages import (
    Delta,
    FeedHeartbeat,
    FeedMessage,
    PublicTrade,
    SnapshotBegin,
    SnapshotEnd,
    SnapshotLevel,
)
from protocol.types import Nanos, Price, Quantity, SequenceNumber, Side

IncrementalMessage = Delta | PublicTrade | FeedHeartbeat
SnapshotMessage = SnapshotBegin | SnapshotLevel | SnapshotEnd


class Channel(IntEnum):
    """The feed's two channels, each a multicast group with its own numbering."""

    INCREMENTAL = 1
    SNAPSHOT = 2


class UnknownReason(IntEnum):
    JOINED_LATE = 1
    GAP = 2


class IncompleteReason(IntEnum):
    """Why a snapshot heard in part cannot be taken."""

    MISSED_ITS_BEGIN = 1
    LOST_A_MESSAGE = 2
    # Heard without a gap, yet not the levels its SnapshotBegin announced: only a
    # venue with a bug sends that.
    NOT_AS_ANNOUNCED = 3


class NotTakenReason(IntEnum):
    """Why a complete snapshot does not replace an unknown book."""

    NO_ANCHOR_YET = 1
    OLDER_THAN_THE_ANCHOR = 2


@dataclass(frozen=True, kw_only=True)
class PriceLevel:
    """One price level of the book the listener rebuilds."""

    price_e2: Price
    total_quantity_e1: Quantity


@dataclass(frozen=True, kw_only=True)
class Heard:
    """A datagram that decoded, on either channel, whatever happens to it next."""

    channel: Channel
    sequence_number: SequenceNumber
    message: FeedMessage


@dataclass(frozen=True, kw_only=True)
class Undecodable:
    """A datagram that did not decode, or carried the other channel's message."""

    channel: Channel
    undecoded_bytes: bytes
    protocol_error: ProtocolError


@dataclass(frozen=True, kw_only=True)
class Gap:
    """Numbers lost on a channel: `expected` up to, not including, `heard`."""

    channel: Channel
    expected: SequenceNumber
    heard: SequenceNumber


@dataclass(frozen=True, kw_only=True)
class OvertakenOrDuplicate:
    """A number below the one expected next: overtaken by a higher one, as UDP allows,
    or heard twice. Not applied; the expected number does not move back."""

    channel: Channel
    sequence_number: SequenceNumber


@dataclass(frozen=True, kw_only=True)
class SnapshotComplete:
    """A whole snapshot heard, from its SnapshotBegin to its SnapshotEnd, numbered on
    the snapshot channel. Each side is best price first."""

    begin_sequence_number: SequenceNumber
    end_sequence_number: SequenceNumber
    valid_as_of: SequenceNumber
    bids: tuple[PriceLevel, ...]
    asks: tuple[PriceLevel, ...]


@dataclass(frozen=True, kw_only=True)
class SnapshotIncomplete:
    """A snapshot heard in part, never taken. `valid_as_of` is None when its
    SnapshotBegin was not heard."""

    valid_as_of: SequenceNumber | None
    reason: IncompleteReason


@dataclass(frozen=True, kw_only=True)
class SnapshotNotTaken:
    """A complete snapshot the unknown book could not be resynced from. `anchor` is
    None when nothing was heard on the incremental channel yet."""

    valid_as_of: SequenceNumber
    reason: NotTakenReason
    anchor: SequenceNumber | None


@dataclass(frozen=True, kw_only=True)
class BookSynced:
    """The book can be drawn, heard from the start: it includes every incremental
    message up to `includes_through`."""

    includes_through: SequenceNumber


@dataclass(frozen=True, kw_only=True)
class BookUnknown:
    """The book cannot be drawn: the listener joined late at `at`, or lost `at` in a
    gap. `anchor` is the incremental message that made it unknown: the first one heard
    on a late join, or the first one beyond a gap. The anchor and every message after
    it are kept until a snapshot resyncs the book."""

    reason: UnknownReason
    at: SequenceNumber
    anchor: SequenceNumber


@dataclass(frozen=True, kw_only=True)
class BookResynced:
    """The book can be drawn again, from a snapshot. It is the snapshot's book, as of
    incremental message `valid_as_of`, with the buffered messages after it applied on
    top, `buffered_applied_count` of them. It now includes every incremental message
    up to `includes_through`."""

    valid_as_of: SequenceNumber
    buffered_applied_count: int
    includes_through: SequenceNumber


FeedEvent = (
    Heard
    | Undecodable
    | Gap
    | OvertakenOrDuplicate
    | SnapshotComplete
    | SnapshotIncomplete
    | SnapshotNotTaken
    | BookSynced
    | BookUnknown
    | BookResynced
)


@dataclass(frozen=True, kw_only=True)
class NothingHeardYet:
    """Nothing has been heard on the incremental channel."""


@dataclass(frozen=True, kw_only=True)
class Synced:
    """The book can be drawn."""


@dataclass(frozen=True, kw_only=True)
class Unknown:
    """The book cannot be drawn; the fields are its `BookUnknown`'s."""

    reason: UnknownReason
    at: SequenceNumber
    anchor: SequenceNumber


BookState = NothingHeardYet | Synced | Unknown


class FeedListener:
    """Hears both channels and keeps the book, and says what happened at each
    datagram."""

    def __init__(self) -> None:
        self._incremental_numbering = _Numbering(Channel.INCREMENTAL)
        self._snapshot_numbering = _Numbering(Channel.SNAPSHOT)
        self._book_state: BookState = NothingHeardYet()
        self._bid_totals_e1_by_price_e2: dict[Price, Quantity] = {}
        self._ask_totals_e1_by_price_e2: dict[Price, Quantity] = {}
        self._book_includes_through: SequenceNumber = 0
        self._buffered: list[tuple[SequenceNumber, Delta | PublicTrade]] = []
        self._snapshot_begin: SnapshotBegin | None = None
        self._snapshot_begin_sequence_number: SequenceNumber = 0
        self._snapshot_levels: list[SnapshotLevel] = []
        self._is_skipping_a_snapshot = False
        self._last_heartbeat_monotonic_ns: Nanos | None = None
        self._last_snapshot_monotonic_ns: Nanos | None = None
        self._gap_count = 0
        self._overtaken_or_duplicate_count = 0

    def receive_incremental(
        self, datagram: bytes, now_monotonic_ns: Nanos
    ) -> list[FeedEvent]:
        """Everything one datagram from the incremental channel changes, in order."""
        decoded_datagram = decode_feed_datagram(datagram)
        if isinstance(decoded_datagram, ProtocolError):
            return [
                Undecodable(
                    channel=Channel.INCREMENTAL,
                    undecoded_bytes=datagram,
                    protocol_error=decoded_datagram,
                )
            ]
        header, message = decoded_datagram
        if not isinstance(message, IncrementalMessage):
            return [
                _make_wrong_channel_undecodable(
                    Channel.INCREMENTAL, datagram, header.message_type
                )
            ]
        sequence_number = header.sequence_number
        feed_events: list[FeedEvent] = [
            Heard(
                channel=Channel.INCREMENTAL,
                sequence_number=sequence_number,
                message=message,
            )
        ]
        is_heartbeat = isinstance(message, FeedHeartbeat)
        if is_heartbeat:
            self._last_heartbeat_monotonic_ns = now_monotonic_ns
        numbering_event = self._incremental_numbering.hear(
            sequence_number, is_sequence_number_used_up=not is_heartbeat
        )
        if isinstance(numbering_event, OvertakenOrDuplicate):
            self._overtaken_or_duplicate_count += 1
            feed_events.append(numbering_event)
            return feed_events
        if isinstance(numbering_event, Gap):
            self._gap_count += 1
            feed_events.append(numbering_event)
        feed_events.extend(self._follow(sequence_number, message, numbering_event))
        return feed_events

    def receive_snapshot(
        self, datagram: bytes, now_monotonic_ns: Nanos
    ) -> list[FeedEvent]:
        """Everything one datagram from the snapshot channel changes, in order.

        A snapshot is taken only when complete: its SnapshotBegin, each SnapshotLevel
        from 1 to its `level_count`, and its SnapshotEnd, with no gap between them.
        """
        decoded_datagram = decode_feed_datagram(datagram)
        if isinstance(decoded_datagram, ProtocolError):
            return [
                Undecodable(
                    channel=Channel.SNAPSHOT,
                    undecoded_bytes=datagram,
                    protocol_error=decoded_datagram,
                )
            ]
        header, message = decoded_datagram
        if not isinstance(message, SnapshotMessage):
            return [
                _make_wrong_channel_undecodable(
                    Channel.SNAPSHOT, datagram, header.message_type
                )
            ]
        sequence_number = header.sequence_number
        feed_events: list[FeedEvent] = [
            Heard(
                channel=Channel.SNAPSHOT,
                sequence_number=sequence_number,
                message=message,
            )
        ]
        numbering_event = self._snapshot_numbering.hear(
            sequence_number, is_sequence_number_used_up=True
        )
        if isinstance(numbering_event, OvertakenOrDuplicate):
            self._overtaken_or_duplicate_count += 1
            feed_events.append(numbering_event)
            return feed_events
        if isinstance(numbering_event, Gap):
            self._gap_count += 1
            feed_events.append(numbering_event)
            if self._snapshot_begin is not None:
                feed_events.append(
                    self._abandon_snapshot(IncompleteReason.LOST_A_MESSAGE)
                )
        feed_events.extend(self._assemble(sequence_number, message, now_monotonic_ns))
        return feed_events

    def get_book_state(self) -> BookState:
        return self._book_state

    def get_bids(self) -> Sequence[PriceLevel]:
        """Best price first; none while the book is not synced."""
        return self._make_levels(self._bid_totals_e1_by_price_e2, highest_first=True)

    def get_asks(self) -> Sequence[PriceLevel]:
        """Best price first; none while the book is not synced."""
        return self._make_levels(self._ask_totals_e1_by_price_e2, highest_first=False)

    def get_last_heartbeat_monotonic_ns(self) -> Nanos | None:
        return self._last_heartbeat_monotonic_ns

    def get_last_snapshot_monotonic_ns(self) -> Nanos | None:
        """When the last complete snapshot was heard, whether or not it was taken."""
        return self._last_snapshot_monotonic_ns

    def get_last_sequence_number(self, channel: Channel) -> SequenceNumber | None:
        """The highest number used up on `channel`; None before anything was heard
        there."""
        if channel == Channel.INCREMENTAL:
            return self._incremental_numbering.get_last_sequence_number()
        return self._snapshot_numbering.get_last_sequence_number()

    def get_gap_count(self) -> int:
        """Gaps on both channels so far."""
        return self._gap_count

    def get_overtaken_or_duplicate_count(self) -> int:
        """Overtaken or duplicate messages on both channels so far."""
        return self._overtaken_or_duplicate_count

    def _follow(
        self,
        sequence_number: SequenceNumber,
        message: IncrementalMessage,
        numbering_event: Gap | None,
    ) -> list[FeedEvent]:
        """What one incremental message, neither overtaken nor a duplicate, does to the
        book."""
        if isinstance(self._book_state, NothingHeardYet):
            # A heartbeat announcing 1 counts: nothing was sent before it.
            was_heard_from_the_start = sequence_number == 1
            if not was_heard_from_the_start:
                return self._become_unknown(
                    UnknownReason.JOINED_LATE,
                    at=sequence_number,
                    sequence_number=sequence_number,
                    message=message,
                )
            self._book_state = Synced()
            self._book_includes_through = sequence_number - 1
            self._apply(sequence_number, message)
            return [BookSynced(includes_through=self._book_includes_through)]
        if numbering_event is not None:
            return self._become_unknown(
                UnknownReason.GAP,
                at=numbering_event.expected,
                sequence_number=sequence_number,
                message=message,
            )
        if isinstance(self._book_state, Synced):
            self._apply(sequence_number, message)
        elif not isinstance(message, FeedHeartbeat):
            self._buffered.append((sequence_number, message))
        return []

    def _become_unknown(
        self,
        reason: UnknownReason,
        *,
        at: SequenceNumber,
        sequence_number: SequenceNumber,
        message: IncrementalMessage,
    ) -> list[FeedEvent]:
        """Forget the book, and start buffering from this message, the anchor."""
        self._bid_totals_e1_by_price_e2 = {}
        self._ask_totals_e1_by_price_e2 = {}
        self._buffered = []
        if not isinstance(message, FeedHeartbeat):
            self._buffered.append((sequence_number, message))
        self._book_state = Unknown(reason=reason, at=at, anchor=sequence_number)
        return [
            BookUnknown(reason=reason, at=at, anchor=sequence_number),
        ]

    def _apply(
        self, sequence_number: SequenceNumber, message: IncrementalMessage
    ) -> None:
        if isinstance(message, FeedHeartbeat):
            return
        # A snapshot can be ahead of the incremental channel: the two are separate
        # groups, and nothing orders arrival across them.
        is_already_in_the_book = sequence_number <= self._book_includes_through
        if is_already_in_the_book:
            return
        if isinstance(message, Delta):
            totals_e1_by_price_e2 = self._get_totals(message.side)
            if message.new_total_quantity_e1 == 0:
                # The feed duplicates, and a snapshot can already have left the level
                # out: emptying one the book never had is not an error.
                if message.price_e2 in totals_e1_by_price_e2:
                    del totals_e1_by_price_e2[message.price_e2]
            else:
                totals_e1_by_price_e2[message.price_e2] = message.new_total_quantity_e1
        self._book_includes_through = sequence_number

    def _assemble(
        self,
        sequence_number: SequenceNumber,
        message: SnapshotMessage,
        now_monotonic_ns: Nanos,
    ) -> list[FeedEvent]:
        """Collect a snapshot's messages, and act on it once it is whole."""
        if isinstance(message, SnapshotBegin):
            feed_events: list[FeedEvent] = []
            if self._snapshot_begin is not None:
                feed_events.append(
                    self._abandon_snapshot(IncompleteReason.NOT_AS_ANNOUNCED)
                )
            self._snapshot_begin = message
            self._snapshot_begin_sequence_number = sequence_number
            self._snapshot_levels = []
            self._is_skipping_a_snapshot = False
            return feed_events

        if self._snapshot_begin is None:
            if isinstance(message, SnapshotEnd):
                was_skipping = self._is_skipping_a_snapshot
                self._is_skipping_a_snapshot = False
                if was_skipping:
                    return []
                return [
                    SnapshotIncomplete(
                        valid_as_of=None, reason=IncompleteReason.MISSED_ITS_BEGIN
                    )
                ]
            if self._is_skipping_a_snapshot:
                return []
            self._is_skipping_a_snapshot = True
            return [
                SnapshotIncomplete(
                    valid_as_of=None, reason=IncompleteReason.MISSED_ITS_BEGIN
                )
            ]

        snapshot_begin = self._snapshot_begin
        if isinstance(message, SnapshotLevel):
            next_index = len(self._snapshot_levels) + 1
            is_the_next_level = (
                message.index == next_index
                and message.index <= snapshot_begin.level_count
            )
            if not is_the_next_level:
                return [self._abandon_snapshot(IncompleteReason.NOT_AS_ANNOUNCED)]
            self._snapshot_levels.append(message)
            return []

        has_every_level = len(self._snapshot_levels) == snapshot_begin.level_count
        if not has_every_level:
            snapshot_incomplete = self._abandon_snapshot(
                IncompleteReason.NOT_AS_ANNOUNCED
            )
            self._is_skipping_a_snapshot = False
            return [snapshot_incomplete]
        snapshot_levels = self._snapshot_levels
        self._snapshot_begin = None
        self._snapshot_levels = []
        self._last_snapshot_monotonic_ns = now_monotonic_ns
        snapshot_complete = SnapshotComplete(
            begin_sequence_number=self._snapshot_begin_sequence_number,
            end_sequence_number=sequence_number,
            valid_as_of=snapshot_begin.valid_as_of,
            bids=_levels_on(Side.BUY, snapshot_levels),
            asks=_levels_on(Side.SELL, snapshot_levels),
        )
        return [snapshot_complete] + self._resync(snapshot_complete)

    def _abandon_snapshot(self, reason: IncompleteReason) -> SnapshotIncomplete:
        """Give up on the snapshot being assembled, and skip the rest of it."""
        assert self._snapshot_begin is not None
        snapshot_incomplete = SnapshotIncomplete(
            valid_as_of=self._snapshot_begin.valid_as_of, reason=reason
        )
        self._snapshot_begin = None
        self._snapshot_levels = []
        self._is_skipping_a_snapshot = True
        return snapshot_incomplete

    def _resync(self, snapshot: SnapshotComplete) -> list[FeedEvent]:
        """Replace an unknown book with the snapshot, if it is recent enough."""
        book_state = self._book_state
        if isinstance(book_state, Synced):
            return []
        if isinstance(book_state, NothingHeardYet):
            return [
                SnapshotNotTaken(
                    valid_as_of=snapshot.valid_as_of,
                    reason=NotTakenReason.NO_ANCHOR_YET,
                    anchor=None,
                )
            ]
        anchor = book_state.anchor
        # The resync rule. The snapshot holds the book as of message `valid_as_of`,
        # and the buffer holds every message from the anchor on. Together they leave
        # nothing out only if the snapshot reaches at least the message just before
        # the anchor. An older one would leave a change that is in neither, and a
        # book that looks right and is not.
        has_snapshot_reached_the_anchor = snapshot.valid_as_of >= anchor - 1
        if not has_snapshot_reached_the_anchor:
            return [
                SnapshotNotTaken(
                    valid_as_of=snapshot.valid_as_of,
                    reason=NotTakenReason.OLDER_THAN_THE_ANCHOR,
                    anchor=anchor,
                )
            ]
        self._bid_totals_e1_by_price_e2 = _totals_from(snapshot.bids)
        self._ask_totals_e1_by_price_e2 = _totals_from(snapshot.asks)
        self._book_includes_through = snapshot.valid_as_of
        buffered_applied_count = 0
        for sequence_number, message in self._buffered:
            is_after_the_snapshot = sequence_number > snapshot.valid_as_of
            if is_after_the_snapshot:
                self._apply(sequence_number, message)
                buffered_applied_count += 1
        self._buffered = []
        self._book_state = Synced()
        return [
            BookResynced(
                valid_as_of=snapshot.valid_as_of,
                buffered_applied_count=buffered_applied_count,
                includes_through=self._book_includes_through,
            )
        ]

    def _get_totals(self, side: Side) -> dict[Price, Quantity]:
        if side == Side.BUY:
            return self._bid_totals_e1_by_price_e2
        return self._ask_totals_e1_by_price_e2

    def _make_levels(
        self, totals_e1_by_price_e2: dict[Price, Quantity], *, highest_first: bool
    ) -> list[PriceLevel]:
        if not isinstance(self._book_state, Synced):
            return []
        best_first_prices_e2 = sorted(totals_e1_by_price_e2, reverse=highest_first)
        return [
            PriceLevel(
                price_e2=price_e2, total_quantity_e1=totals_e1_by_price_e2[price_e2]
            )
            for price_e2 in best_first_prices_e2
        ]


class _Numbering:
    """One channel's sequence numbers: which comes next, and whether one heard skipped
    some or was overtaken or is a duplicate."""

    def __init__(self, channel: Channel) -> None:
        self._channel = channel
        self._expected: SequenceNumber | None = None

    def hear(
        self, sequence_number: SequenceNumber, *, is_sequence_number_used_up: bool
    ) -> Gap | OvertakenOrDuplicate | None:
        """Record `sequence_number` as heard. Return a Gap or an OvertakenOrDuplicate
        if it was not the expected one, and None if it was; the first one heard starts
        the channel."""
        expected = self._expected
        if expected is not None and sequence_number < expected:
            return OvertakenOrDuplicate(
                channel=self._channel, sequence_number=sequence_number
            )
        if is_sequence_number_used_up:
            self._expected = sequence_number + 1
        else:
            self._expected = sequence_number
        if expected is not None and sequence_number > expected:
            return Gap(channel=self._channel, expected=expected, heard=sequence_number)
        return None

    def get_last_sequence_number(self) -> SequenceNumber | None:
        if self._expected is None:
            return None
        return self._expected - 1


def _make_wrong_channel_undecodable(
    channel: Channel, datagram: bytes, message_type: int
) -> Undecodable:
    """A message that decodes, but not one this channel carries: its type is unknown
    here."""
    protocol_error = ProtocolError(
        message_type=message_type, problem=ProtocolProblem.UNKNOWN_MESSAGE_TYPE
    )
    return Undecodable(
        channel=channel, undecoded_bytes=datagram, protocol_error=protocol_error
    )


def _levels_on(
    side: Side, snapshot_levels: Sequence[SnapshotLevel]
) -> tuple[PriceLevel, ...]:
    return tuple(
        PriceLevel(price_e2=level.price_e2, total_quantity_e1=level.total_quantity_e1)
        for level in snapshot_levels
        if level.side == side
    )


def _totals_from(levels: Sequence[PriceLevel]) -> dict[Price, Quantity]:
    return {level.price_e2: level.total_quantity_e1 for level in levels}
