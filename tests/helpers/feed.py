"""For the tests of the feed: one command's events, published, and the
fields of a message that would say who traded.
"""

from collections.abc import Sequence
from dataclasses import fields

from exchange.events import Event
from exchange.publisher.feed import IncrementalChannel
from exchange.publisher.outbound_messages import ChannelMessage
from exchange.publisher.public_book import PublicBook

_PARTICIPANT_IDENTITY_FIELD_ENDINGS = (
    "participant_id",
    "client_order_id",
    "exchange_order_id",
)


def publish_on_the_feed(
    incremental_channel: IncrementalChannel,
    public_book: PublicBook,
    events: Sequence[Event],
) -> list[ChannelMessage]:
    """What the incremental channel sends for one command's events, after
    the public book applies them."""
    changed_levels = public_book.apply(events)
    return incremental_channel.publish(events, changed_levels)


def participant_identity_fields(message_class: type) -> list[str]:
    """The fields of `message_class` that name a participant or an order that
    leads back to one, alone or as one side of a trade (`maker_participant_id`)."""
    return [
        field.name
        for field in fields(message_class)
        if field.name.endswith(_PARTICIPANT_IDENTITY_FIELD_ENDINGS)
    ]
