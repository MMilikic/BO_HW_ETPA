"""What the publisher hands the gateway: wire messages, each with its address.

A `ParticipantMessage` holds a private message for one participant's session, which
numbers it when it is routed.
"""

from dataclasses import dataclass

from protocol.messages import (
    PrivateMessage,
)
from protocol.types import (
    ParticipantId,
)


@dataclass(frozen=True, kw_only=True)
class ParticipantMessage:
    participant_id: ParticipantId
    message: PrivateMessage


OutboundMessage = ParticipantMessage
