"""What the publisher hands the gateway: wire messages, each with its address.

A `ParticipantMessage` holds a private message for one participant's session, a
`ChannelMessage` a feed message for one of the two multicast channels. They are two
types rather than one with a "participant or channel" field, because the gateway treats
them differently: a `ParticipantMessage` goes out on that participant's session and is
numbered by the session when it is routed, while a `ChannelMessage` arrives already
numbered by the publisher, and that number is part of what a replay must reproduce.
"""

from dataclasses import dataclass
from enum import IntEnum

from protocol.messages import (
    FeedMessage,
    PrivateMessage,
)
from protocol.types import (
    ParticipantId,
    SequenceNumber,
)


class FeedChannel(IntEnum):
    INCREMENTAL = 1
    SNAPSHOT = 2


@dataclass(frozen=True, kw_only=True)
class ParticipantMessage:
    participant_id: ParticipantId
    message: PrivateMessage


@dataclass(frozen=True, kw_only=True)
class ChannelMessage:
    channel: FeedChannel
    sequence_number: SequenceNumber
    message: FeedMessage


OutboundMessage = ParticipantMessage | ChannelMessage
