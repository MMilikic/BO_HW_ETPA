"""Builders for system tests: a whole venue, and what it sent read back."""

from dataclasses import dataclass
from pathlib import Path

from exchange.config import (
    Config,
    make_gateway_config,
)
from exchange.engine.engine import Engine
from exchange.gateway.loop import Gateway
from exchange.gateway.timing import TimingRecorder
from exchange.gateway.transport import ConnectionId
from exchange.journal import JournalFile
from exchange.publisher.publisher import Publisher
from helpers.clock import FakeClock
from helpers.configs import CONFIG
from helpers.engine import make_engine
from helpers.frames import decode_numbered_messages, logon_frame
from helpers.transport import FakeTransport
from protocol.messages import (
    ClientToVenueMessage,
    Message,
    VenueToClientMessage,
)
from protocol.types import ParticipantId


@dataclass(frozen=True, kw_only=True)
class Venue:
    """A whole venue in memory, and what a test needs to drive and inspect it."""

    gateway: Gateway
    transport: FakeTransport
    engine: Engine
    publisher: Publisher
    timing_recorder: TimingRecorder
    journal: JournalFile
    journal_path: Path
    clock: FakeClock


def start_venue(
    tmp_path: Path,
    config: Config = CONFIG,
    *,
    transport: FakeTransport | None = None,
    clock: FakeClock | None = None,
) -> Venue:
    """A venue with nothing connected. Its journal is written in `tmp_path`;
    `transport`, if given, is its transport, and `clock` its clocks.
    """
    if clock is None:
        clock = FakeClock()
    if transport is None:
        transport = FakeTransport()
    engine = make_engine(config)
    publisher = Publisher()
    timing_recorder = TimingRecorder(clock.monotonic_ns)
    journal_path = tmp_path / "journal.bin"
    journal = JournalFile(journal_path, config)
    gateway = Gateway(
        make_gateway_config(config),
        engine=engine,
        publisher=publisher,
        journal=journal,
        order_entry_transport=transport,
        timing_recorder=timing_recorder,
        wall_clock_ns=clock.wall_clock_ns,
        monotonic_ns=clock.monotonic_ns,
    )
    return Venue(
        gateway=gateway,
        transport=transport,
        engine=engine,
        publisher=publisher,
        timing_recorder=timing_recorder,
        journal=journal,
        journal_path=journal_path,
        clock=clock,
    )


def log_on(
    venue: Venue,
    participant_id: ParticipantId,
) -> ConnectionId:
    """Connect and log on as `participant_id`, running one cycle; returns the
    connection id."""
    connection_id = venue.transport.connect()
    venue.transport.receive(
        connection_id,
        logon_frame(
            participant_id,
        ),
    )
    venue.gateway.run_cycle()
    return connection_id


def venue_book(venue: Venue) -> str:
    """The engine's book, as the first section of its rendered state."""
    state = venue.engine.render_state()
    return state[: state.index("orders\n")]


def messages_to(venue: Venue, connection_id: ConnectionId) -> list[Message]:
    """Every message the venue has written to the connection, in order."""
    return [message for _, message in numbered_messages_to(venue, connection_id)]


def numbered_messages_to(
    venue: Venue, connection_id: ConnectionId
) -> list[tuple[int, ClientToVenueMessage | VenueToClientMessage]]:
    """Every message the venue has written to the connection, in order, each with its
    session sequence number."""
    return decode_numbered_messages(venue.transport.get_written_to(connection_id))
