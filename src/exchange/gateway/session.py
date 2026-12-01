"""The session: one participant's numbering, which survives a reconnect.

The connection (`connection.py`), one TCP link, carries it from a logon.

Outbound, the venue numbers every message it sends the participant, and the numbering
carries on across reconnects: a participant that logs on again hears the next number,
not 1.
"""

from typing import Protocol

from exchange.config import GatewayConfig
from protocol import messages
from protocol.codec import encode_order_frame
from protocol.types import (
    ParticipantId,
    SequenceNumber,
)


class _Connection(Protocol):
    """What a session needs of the connection it is bound to: a way to write. A
    Protocol, because `connection.py` imports this module and so cannot be imported
    back."""

    def write(self, frame: bytes) -> None: ...


class Session:
    """One participant's sequenced conversation with the venue, for the whole run. It
    reads no clock and never touches the transport."""

    def __init__(
        self,
        participant_id: ParticipantId,
    ) -> None:
        self.participant_id = participant_id
        self._connection: _Connection | None = None
        self._next_outbound_sequence_number: SequenceNumber = 1

    def is_bound(self) -> bool:
        """Whether the session is bound to a connection: from its logon until its
        connection's end has been processed."""
        return self._connection is not None

    def attach_to_connection(self, connection: _Connection) -> None:
        """Bind the session to `connection`, which has just logged on."""
        self._connection = connection

    def make_logon_accepted(self) -> messages.LogonAccepted:
        """The reply to an accepted logon: where the numbering stands both ways."""
        return messages.LogonAccepted(
            next_outbound_sequence_number=self._next_outbound_sequence_number,
        )

    def detach_from_connection(self) -> None:
        """Unbind the session from its connection, which has ended."""
        self._connection = None

    def send(self, message: messages.PrivateMessage) -> None:
        """Number `message` in the session, and write it through the session's
        connection, if it has one.
        """
        sequence_number = self._next_outbound_sequence_number
        self._next_outbound_sequence_number += 1
        frame = encode_order_frame(sequence_number=sequence_number, message=message)
        if self._connection is not None:
            self._connection.write(frame)


def make_sessions(config: GatewayConfig) -> dict[ParticipantId, Session]:
    """A session for each participant in the config."""
    return {
        participant_id: Session(
            participant_id,
        )
        for participant_id, participant_config in (
            config.participants_by_participant_id.items()
        )
    }
