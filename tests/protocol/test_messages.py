"""The wire messages: what each must carry or must not, and their fixed size.

The fields that must or must not appear are written out here literally.
"""

from dataclasses import fields
from enum import IntEnum
from typing import Any, get_type_hints

from protocol.messages import (
    WIRE_MESSAGES,
    Fill,
    Logon,
    Logout,
    OrderAccepted,
    OrderCancelled,
    OrderModified,
    OrderStatus,
    RequestRejected,
)
from protocol.types import (
    ClientOrderId,
    Count,
    ExchangeOrderId,
    Flag,
    InstrumentId,
    Nanos,
    ParticipantId,
    Price,
    Quantity,
    RequestId,
    SequenceNumber,
    TradeId,
)


def test_every_message_has_a_fixed_size() -> None:
    field_names_without_width = []
    for message_class in WIRE_MESSAGES:
        hints_by_field_name = get_type_hints(message_class, include_extras=True)
        for field in fields(message_class):
            if not has_wire_width(hints_by_field_name[field.name]):
                field_names_without_width.append(
                    f"{message_class.__name__}.{field.name}"
                )

    assert field_names_without_width == [], (
        f"these fields have no width on the wire: {field_names_without_width}; "
        f"annotate each with an alias from protocol.types or an enum"
    )


def test_session_messages_carry_no_request_id() -> None:
    class_names_carrying = [
        message_class.__name__
        for message_class in [
            Logon,
            Logout,
        ]
        if "request_id" in field_names(message_class)
    ]

    assert class_names_carrying == [], (
        f"{class_names_carrying} are session messages, not requests the engine "
        f"replies to"
    )


def test_every_venue_message_about_an_order_carries_its_instrument() -> None:
    classes_about_an_order = [
        OrderAccepted,
        OrderCancelled,
        OrderModified,
        Fill,
        RequestRejected,
        OrderStatus,
    ]
    class_names_missing = [
        message_class.__name__
        for message_class in classes_about_an_order
        if "instrument_id" not in field_names(message_class)
    ]

    assert class_names_missing == [], (
        f"{class_names_missing} refer to an order but carry no instrument_id, so the "
        f"private messages could only ever describe one instrument"
    )


def field_names(data_class: type[Any]) -> list[str]:
    return [field.name for field in fields(data_class)]


def has_wire_width(hint: object) -> bool:
    is_enum = isinstance(hint, type) and issubclass(hint, IntEnum)
    return is_enum or hint in ALIASES_WITH_A_WIRE_WIDTH


ALIASES_WITH_A_WIRE_WIDTH = [
    Price,
    Quantity,
    SequenceNumber,
    Count,
    ExchangeOrderId,
    TradeId,
    ParticipantId,
    InstrumentId,
    Nanos,
    RequestId,
    ClientOrderId,
    Flag,
]
