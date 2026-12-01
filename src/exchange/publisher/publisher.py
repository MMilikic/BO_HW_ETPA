"""The publisher: who hears what about each command, and in which order.

Its only input is each command's events.
"""

from collections.abc import Sequence

from exchange.events import Event
from exchange.publisher.outbound_messages import OutboundMessage
from exchange.publisher.private_messages import participant_messages_from


class Publisher:
    def consume(self, events: Sequence[Event]) -> list[OutboundMessage]:
        """Everything one command's events become: the private messages, in event
        order.
        """
        outbound_messages: list[OutboundMessage] = []
        for event in events:
            outbound_messages.extend(participant_messages_from(event))
        return outbound_messages
