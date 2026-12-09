"""The gateway's loop, and the path every command takes.

The venue runs as one loop in one thread. Each cycle has five stages, always in this
order and with nothing between them:

1. queue the connections' input: hand what arrived to its connection, stamped by
   both clocks as `poll` hands it over
2. process the queued input: each connection in turn, one item at a time, up to a
   cap; a query is replied to there and then, and anything else that reaches the
   engine is made into a command
3. remove the connections whose end has been processed
4. process the time-based work: what falls due when nothing arrives, the feed's
   heartbeats and snapshots
5. write the connections' output: what the cycle queued for the participants

Simplified: the loop sleeps in `poll` when it has nothing to do, and stamps a read's
arrival once `poll` returns. A low-latency gateway busy-polls on a core of its own,
and stamps arrival at the network card.
"""

from collections import deque
from collections.abc import Callable
from typing import assert_never

from exchange import commands
from exchange.config import GatewayConfig
from exchange.engine.engine import Engine
from exchange.extensions import Extension
from exchange.gateway.connection import (
    Connection,
    ParticipantDisconnect,
    ParticipantRequest,
)
from exchange.gateway.session import make_sessions
from exchange.gateway.timing import NullStopwatch, Stopwatch, TimingRecorder
from exchange.gateway.transport import (
    Closed,
    Connected,
    ConnectionId,
    FeedTransport,
    OrderEntryTransport,
    Received,
)
from exchange.journal import JournalFile, NullJournal
from exchange.publisher.outbound_messages import (
    ChannelMessage,
    OutboundMessage,
    ParticipantMessage,
)
from exchange.publisher.publisher import Publisher
from exchange.publisher.status_replies import make_order_status_messages
from protocol import messages
from protocol.codec import encode_feed_datagram
from protocol.types import (
    NO_CLIENT_ORDER_ID,
    Nanos,
    ParticipantId,
    ReasonCode,
    SequenceNumber,
)


class Gateway:
    """Each connection decides what a participant sent; the loop decides what becomes
    of it, and when."""

    def __init__(
        self,
        config: GatewayConfig,
        *,
        engine: Engine,
        publisher: Publisher,
        journal: JournalFile | NullJournal,
        order_entry_transport: OrderEntryTransport,
        feed_transport: FeedTransport,
        timing_recorder: TimingRecorder,
        wall_clock_ns: Callable[[], Nanos],
        monotonic_ns: Callable[[], Nanos],
    ) -> None:
        self._config = config
        self._engine = engine
        self._publisher = publisher
        self._journal = journal
        self._order_entry_transport = order_entry_transport
        self._feed_transport = feed_transport
        self._timing_recorder = timing_recorder
        self._wall_clock_ns = wall_clock_ns
        self._monotonic_ns = monotonic_ns
        self._sessions_by_participant_id = make_sessions(config)
        self._sequencer = Sequencer()
        self._connections_by_connection_id: dict[ConnectionId, Connection] = {}
        # Served in turn: with one shared queue, one participant's burst would sit in
        # front of everyone else's orders.
        self._round_robin_connection_ids: deque[ConnectionId] = deque()
        self._is_running = True

    def run(self) -> None:
        while self._is_running:
            self.run_cycle()

    def stop(self) -> None:
        """Make `run` return once the cycle in progress has finished, its output
        written and its timing records finished."""
        self._is_running = False

    def run_cycle(self) -> None:
        self._queue_connection_input()
        self._process_queued_connection_input()
        self._remove_ended_connections()
        self._process_time_based_work()
        self._write_connection_output()

    def _queue_connection_input(self) -> None:
        timeout_ms = 0 if self._has_any_queued_input() else self._config.poll_timeout_ms
        for transport_event in self._order_entry_transport.poll(timeout_ms):
            if isinstance(transport_event, Connected):
                self._add_connection(transport_event.connection_id)
            elif isinstance(transport_event, Received):
                connection = self._connections_by_connection_id[
                    transport_event.connection_id
                ]
                connection.enqueue_bytes(
                    transport_event.received_bytes,
                    received_wall_clock_ns=self._wall_clock_ns(),
                    received_monotonic_ns=self._monotonic_ns(),
                )
            elif isinstance(transport_event, Closed):
                was_already_removed = (
                    transport_event.connection_id
                    not in self._connections_by_connection_id
                )
                if was_already_removed:
                    continue
                connection = self._connections_by_connection_id[
                    transport_event.connection_id
                ]
                connection.enqueue_connection_end(
                    closed_wall_clock_ns=self._wall_clock_ns(),
                    closed_monotonic_ns=self._monotonic_ns(),
                )
            else:
                assert_never(transport_event)

    def _process_queued_connection_input(self) -> None:
        # The cap bounds the cycle, so a burst cannot starve the time-based work or the
        # output.
        frame_count_left = self._config.max_inbound_frames_per_cycle
        while frame_count_left > 0:
            connection = self._take_next_connection_with_queued_input()
            if connection is None:
                return
            frame_count_left -= 1
            stopwatch = self._timing_recorder.start()
            request_or_disconnect = connection.process_next(stopwatch)
            if request_or_disconnect is None:
                continue
            if isinstance(request_or_disconnect, ParticipantRequest):
                request = request_or_disconnect.request
                participant_id = request_or_disconnect.participant_id
                if isinstance(request, messages.Query):
                    self._reply_to_query(request, participant_id=participant_id)
                    continue
                engine_sequence_number = self._sequencer.take_engine_sequence_number()
                sequenced_wall_clock_ns = self._wall_clock_ns()
                command = _make_command(
                    request,
                    participant_id=participant_id,
                    received_wall_clock_ns=request_or_disconnect.received_wall_clock_ns,
                    engine_sequence_number=engine_sequence_number,
                    sequenced_wall_clock_ns=sequenced_wall_clock_ns,
                )
                self._process_command(command, stopwatch)
            elif isinstance(request_or_disconnect, ParticipantDisconnect):
                continue
            else:
                assert_never(request_or_disconnect)

    def _process_command(
        self, command: commands.Command, stopwatch: Stopwatch | NullStopwatch
    ) -> None:
        """Journal, handle and publish `command`, and route what it becomes."""
        stopwatch.record_sequenced(command.engine_sequence_number)
        outbound_messages = journal_handle_and_publish(
            command,
            journal=self._journal,
            engine=self._engine,
            publisher=self._publisher,
            stopwatch=stopwatch,
        )
        for outbound_message in outbound_messages:
            self._route(outbound_message)
        stopwatch.record_routed()

    def _reply_to_query(
        self, query: messages.Query, *, participant_id: ParticipantId
    ) -> None:
        if isinstance(query, messages.OrderStatusRequest):
            # Checked before any reply is built, so that while order_status is not
            # enabled nothing calls make_order_status_messages.
            if Extension.ORDER_STATUS not in self._config.enabled_extensions:
                self._refuse_query(query, participant_id=participant_id)
                return
            self._reply_to_order_status_request(query, participant_id=participant_id)
        else:
            assert_never(query)

    def _refuse_query(
        self, query: messages.Query, *, participant_id: ParticipantId
    ) -> None:
        self._route(
            ParticipantMessage(
                participant_id=participant_id,
                message=messages.RequestRejected(
                    request_id=query.request_id,
                    client_order_id=NO_CLIENT_ORDER_ID,
                    instrument_id=self._config.instrument_id,
                    reason_code=ReasonCode.REQUEST_TYPE_NOT_SUPPORTED,
                ),
            )
        )

    def _reply_to_order_status_request(
        self,
        order_status_request: messages.OrderStatusRequest,
        *,
        participant_id: ParticipantId,
    ) -> None:
        # The replies are made here, between two commands, so they reflect every
        # command before this request and follow everything those commands sent. A
        # venue that replies on another thread does so at an arbitrary point, and its
        # replies have to say which point they are valid as of.
        orders = self._engine.get_all_orders(participant_id)
        for participant_message in make_order_status_messages(
            orders,
            participant_id=participant_id,
            request_id=order_status_request.request_id,
        ):
            self._route(participant_message)

    def _remove_ended_connections(self) -> None:
        ended_connection_ids = [
            connection_id
            for connection_id, connection in self._connections_by_connection_id.items()
            if connection.has_ended()
        ]
        for connection_id in ended_connection_ids:
            del self._connections_by_connection_id[connection_id]
            self._round_robin_connection_ids.remove(connection_id)

    def _process_time_based_work(self) -> None:
        for outbound_message in self._publisher.on_time(self._monotonic_ns()):
            self._route(outbound_message)

    def _write_connection_output(self) -> None:
        self._order_entry_transport.flush()
        self._timing_recorder.record_written()

    def _add_connection(self, connection_id: ConnectionId) -> None:
        self._connections_by_connection_id[connection_id] = Connection(
            connection_id,
            transport=self._order_entry_transport,
            sessions_by_participant_id=self._sessions_by_participant_id,
            wall_clock_ns=self._wall_clock_ns,
            monotonic_ns=self._monotonic_ns,
        )
        self._round_robin_connection_ids.append(connection_id)

    def _has_any_queued_input(self) -> bool:
        return any(
            connection.has_queued_input()
            for connection in self._connections_by_connection_id.values()
        )

    def _take_next_connection_with_queued_input(self) -> Connection | None:
        """The next connection in turn, after the last one served, that has an item
        waiting. That connection then goes to the back of the round."""
        for _ in range(len(self._round_robin_connection_ids)):
            connection_id = self._round_robin_connection_ids.popleft()
            self._round_robin_connection_ids.append(connection_id)
            connection = self._connections_by_connection_id[connection_id]
            if connection.has_queued_input():
                return connection
        return None

    def _route(self, outbound_message: OutboundMessage) -> None:
        if isinstance(outbound_message, ParticipantMessage):
            session = self._sessions_by_participant_id[outbound_message.participant_id]
            session.send(outbound_message.message)
        elif isinstance(outbound_message, ChannelMessage):
            datagram = encode_feed_datagram(
                sequence_number=outbound_message.sequence_number,
                message=outbound_message.message,
            )
            self._feed_transport.publish(outbound_message.channel, datagram)
        else:
            assert_never(outbound_message)


def journal_handle_and_publish(
    command: commands.Command,
    *,
    journal: JournalFile | NullJournal,
    engine: Engine,
    publisher: Publisher,
    stopwatch: Stopwatch | NullStopwatch,
) -> list[OutboundMessage]:
    """Journal, engine, publisher: what happens to every command.
    Returns what the participants and the feed are to be sent.

    A caller that must not journal or time passes objects that do nothing.
    """
    journal.record(command)
    stopwatch.record_journalled()
    events = engine.handle(command)
    stopwatch.record_matched()
    outbound_messages = publisher.consume(events)
    stopwatch.record_published()
    return outbound_messages


class Sequencer:
    """Numbers commands 1, 2, 3 and so on: the engine's sequence."""

    def __init__(self) -> None:
        self._next_engine_sequence_number: SequenceNumber = 1

    def take_engine_sequence_number(self) -> SequenceNumber:
        # Where the arbitrary becomes the official. The order in which frames were
        # read is chance, and so is the moment each is taken off its queue; from here
        # on, this number, and the wall clock's reading the loop takes beside it, are
        # the record, and everything downstream can be reproduced. That reading is
        # never clamped: the number, not the time, is the order.
        engine_sequence_number = self._next_engine_sequence_number
        self._next_engine_sequence_number += 1
        return engine_sequence_number


def _make_command(
    request: messages.NewOrder
    | messages.CancelOrder
    | messages.ModifyOrder
    | messages.MassCancel,
    *,
    participant_id: ParticipantId,
    received_wall_clock_ns: Nanos,
    engine_sequence_number: SequenceNumber,
    sequenced_wall_clock_ns: Nanos,
) -> commands.Command:
    if isinstance(request, messages.NewOrder):
        return commands.NewOrder(
            engine_sequence_number=engine_sequence_number,
            sequenced_wall_clock_ns=sequenced_wall_clock_ns,
            participant_id=participant_id,
            received_wall_clock_ns=received_wall_clock_ns,
            request_id=request.request_id,
            client_order_id=request.client_order_id,
            instrument_id=request.instrument_id,
            side=request.side,
            order_type=request.order_type,
            price_e2=request.price_e2,
            quantity_e1=request.quantity_e1,
        )
    if isinstance(request, messages.CancelOrder):
        return commands.CancelOrder(
            engine_sequence_number=engine_sequence_number,
            sequenced_wall_clock_ns=sequenced_wall_clock_ns,
            participant_id=participant_id,
            received_wall_clock_ns=received_wall_clock_ns,
            request_id=request.request_id,
            client_order_id=request.client_order_id,
        )
    if isinstance(request, messages.ModifyOrder):
        return commands.ModifyOrder(
            engine_sequence_number=engine_sequence_number,
            sequenced_wall_clock_ns=sequenced_wall_clock_ns,
            participant_id=participant_id,
            received_wall_clock_ns=received_wall_clock_ns,
            request_id=request.request_id,
            client_order_id=request.client_order_id,
            price_e2=request.price_e2,
            quantity_e1=request.quantity_e1,
        )
    if isinstance(request, messages.MassCancel):
        return commands.MassCancel(
            engine_sequence_number=engine_sequence_number,
            sequenced_wall_clock_ns=sequenced_wall_clock_ns,
            participant_id=participant_id,
            received_wall_clock_ns=received_wall_clock_ns,
            request_id=request.request_id,
        )
    assert_never(request)
