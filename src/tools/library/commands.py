"""The order-entry client's command language: a line to a typed command, and a typed
command to the request the connection sends.

One language for a prompt and a script: `buy 1.5 @ 101.50`, `cancel o12`, a blank line
and a `#` comment. Prices and quantities are typed as the tools show them, in euros
per MWh and in MW, and read as text into fixed-point integers, never through a float.

Judging a request is the venue's job, not this module's: a quantity of 0, an id with
characters the venue refuses, an order that does not exist all go out as typed, and come
back refused. The one thing refused here is a value the wire cannot carry at all, such
as an id longer than `MAX_CLIENT_ORDER_ID_BYTES`. Nothing here knows about sockets, the
connection or the screen, and nothing offers a `request_id`, a sequence number or an
instrument: the client numbers its requests itself, and a deliberately broken request is
a test's business, not a command's.

Simplified: there is one instrument, so no command names one, and an order is only
ever named by its `client_order_id`.
"""

from dataclasses import dataclass
from typing import assert_never

from protocol.messages import (
    CancelOrder,
    MassCancel,
    ModifyOrder,
    NewOrder,
    OrderStatusRequest,
    Request,
)
from protocol.types import (
    MARKET_ORDER_PRICE_E2,
    MAX_CLIENT_ORDER_ID_BYTES,
    InstrumentId,
    OrderType,
    Price,
    Quantity,
    SequenceNumber,
    Side,
)

_HELP_LINES = (
    "buy 1.5 @ 101.50          a limit order: buy 1.5 MW at 101.50 or better",
    "sell 2 @ -5.00 ioc        ioc or fok after the price; limit when neither",
    "buy 1.5 market            a market order: no price",
    "buy 1.5 @ 101.50 as X1    an explicit client_order_id, on any new order",
    "cancel o12                cancel order o12",
    "modify o12 1.0 @ 101.00   the new total quantity, and the price: both, always",
    "masscancel                cancel every one of your resting orders",
    "status                    ask for the state of every one of your orders",
    "logout                    log out: the venue closes the connection",
    "help                      this list",
)
HELP = "\n".join(_HELP_LINES)

_USAGES_BY_COMMAND_WORD = {
    "buy": "buy <quantity> @ <price> [ioc|fok] [as <id>], "
    "or buy <quantity> market [as <id>]",
    "sell": "sell <quantity> @ <price> [ioc|fok] [as <id>], "
    "or sell <quantity> market [as <id>]",
    "cancel": "cancel <id>",
    "modify": "modify <id> <new total quantity> @ <price>",
    "masscancel": "masscancel",
    "status": "status",
    "logout": "logout",
    "help": "help",
}

_MAX_QUANTITY_E1 = 2**32 - 1
_MIN_PRICE_E2 = -(2**63)
_MAX_PRICE_E2 = 2**63 - 1

_PRICE_DECIMAL_PLACE_COUNT = 2
_QUANTITY_DECIMAL_PLACE_COUNT = 1


@dataclass(frozen=True, kw_only=True)
class NewOrderCommand:
    """`buy` or `sell`. `price_e2` is None for a market order, and `client_order_id`
    None unless one was typed after `as`."""

    side: Side
    order_type: OrderType
    price_e2: Price | None
    quantity_e1: Quantity
    client_order_id: str | None


@dataclass(frozen=True, kw_only=True)
class CancelCommand:
    client_order_id: str


@dataclass(frozen=True, kw_only=True)
class ModifyCommand:
    client_order_id: str
    price_e2: Price
    quantity_e1: Quantity


@dataclass(frozen=True, kw_only=True)
class MassCancelCommand:
    pass


@dataclass(frozen=True, kw_only=True)
class StatusCommand:
    pass


@dataclass(frozen=True, kw_only=True)
class LogoutCommand:
    pass


@dataclass(frozen=True, kw_only=True)
class HelpCommand:
    pass


@dataclass(frozen=True, kw_only=True)
class CommandError:
    """A line that is not a command: what is wrong, and how the command is written.

    One line. Nothing is sent for it, so no sequence number is used up.
    """

    text: str


RequestCommand = (
    NewOrderCommand | CancelCommand | ModifyCommand | MassCancelCommand | StatusCommand
)

Command = RequestCommand | LogoutCommand | HelpCommand


def parse_command(line: str) -> Command | CommandError | None:
    """The command `line` stands for, what is wrong with it, or None for a blank line
    or a `#` comment.

    Words are split on whitespace, so nothing typed can contain a space. Keywords are
    matched in any case; an id is taken exactly as typed.
    """
    words = line.split()
    if not words or words[0].startswith("#"):
        return None
    command_word = words[0].lower()
    arguments = words[1:]
    if command_word == "buy":
        return _parse_new_order(Side.BUY, arguments)
    if command_word == "sell":
        return _parse_new_order(Side.SELL, arguments)
    if command_word == "cancel":
        return _parse_cancel(arguments)
    if command_word == "modify":
        return _parse_modify(arguments)
    if command_word == "masscancel":
        arguments_error = _error_if_arguments_given("masscancel", arguments)
        if arguments_error is not None:
            return arguments_error
        return MassCancelCommand()
    if command_word == "status":
        arguments_error = _error_if_arguments_given("status", arguments)
        if arguments_error is not None:
            return arguments_error
        return StatusCommand()
    if command_word == "logout":
        arguments_error = _error_if_arguments_given("logout", arguments)
        if arguments_error is not None:
            return arguments_error
        return LogoutCommand()
    if command_word == "help":
        arguments_error = _error_if_arguments_given("help", arguments)
        if arguments_error is not None:
            return arguments_error
        return HelpCommand()
    command_words_text = ", ".join(_USAGES_BY_COMMAND_WORD)
    return CommandError(
        text=f"there is no command {words[0]}. The commands are "
        f"{command_words_text}; help shows how each is written"
    )


def make_request(
    command: RequestCommand,
    *,
    sequence_number: SequenceNumber,
    instrument_id: InstrumentId,
) -> Request:
    """The request `command` stands for, to be sent as message `sequence_number` of
    the session.

    Its `request_id` is that sequence number. A new order with no typed id is named
    `o` and that number: the order sent as message 12 is `o12`.
    A typed id is sent as typed, encoded as UTF-8.
    """
    request_id = sequence_number
    if isinstance(command, NewOrderCommand):
        if command.client_order_id is None:
            client_order_id = f"o{sequence_number}"
        else:
            client_order_id = command.client_order_id
        if command.price_e2 is None:
            price_e2 = MARKET_ORDER_PRICE_E2
        else:
            price_e2 = command.price_e2
        return NewOrder(
            request_id=request_id,
            client_order_id=client_order_id.encode(),
            instrument_id=instrument_id,
            side=command.side,
            order_type=command.order_type,
            price_e2=price_e2,
            quantity_e1=command.quantity_e1,
        )
    if isinstance(command, CancelCommand):
        return CancelOrder(
            request_id=request_id,
            client_order_id=command.client_order_id.encode(),
        )
    if isinstance(command, ModifyCommand):
        return ModifyOrder(
            request_id=request_id,
            client_order_id=command.client_order_id.encode(),
            price_e2=command.price_e2,
            quantity_e1=command.quantity_e1,
        )
    if isinstance(command, MassCancelCommand):
        return MassCancel(request_id=request_id)
    if isinstance(command, StatusCommand):
        return OrderStatusRequest(request_id=request_id)
    assert_never(command)


def _parse_new_order(
    side: Side, arguments: list[str]
) -> NewOrderCommand | CommandError:
    command_word = side.name.lower()
    client_order_id = None
    has_typed_id = len(arguments) >= 2 and arguments[-2].lower() == "as"
    if has_typed_id:
        client_order_id = arguments[-1]
        id_error = _error_if_client_order_id_too_long(client_order_id, command_word)
        if id_error is not None:
            return id_error
        arguments = arguments[:-2]
    keywords = [argument.lower() for argument in arguments]
    if len(arguments) == 2 and keywords[1] == "market":
        order_type = OrderType.MARKET
    elif len(arguments) == 3 and keywords[1] == "@":
        order_type = OrderType.LIMIT
    elif len(arguments) == 4 and keywords[1] == "@" and keywords[3] == "ioc":
        order_type = OrderType.IOC
    elif len(arguments) == 4 and keywords[1] == "@" and keywords[3] == "fok":
        order_type = OrderType.FOK
    else:
        return _make_not_written_that_way_error(command_word)

    quantity_e1 = _parse_quantity_e1(arguments[0], command_word)
    if isinstance(quantity_e1, CommandError):
        return quantity_e1
    price_e2: Price | None = None
    if order_type is not OrderType.MARKET:
        parsed_price_e2 = _parse_price_e2(arguments[2], command_word)
        if isinstance(parsed_price_e2, CommandError):
            return parsed_price_e2
        price_e2 = parsed_price_e2
    return NewOrderCommand(
        side=side,
        order_type=order_type,
        price_e2=price_e2,
        quantity_e1=quantity_e1,
        client_order_id=client_order_id,
    )


def _parse_cancel(arguments: list[str]) -> CancelCommand | CommandError:
    if len(arguments) != 1:
        return _make_not_written_that_way_error("cancel")
    client_order_id = arguments[0]
    id_error = _error_if_client_order_id_too_long(client_order_id, "cancel")
    if id_error is not None:
        return id_error
    return CancelCommand(client_order_id=client_order_id)


def _parse_modify(arguments: list[str]) -> ModifyCommand | CommandError:
    if len(arguments) != 4 or arguments[2] != "@":
        return _make_not_written_that_way_error("modify")
    client_order_id = arguments[0]
    id_error = _error_if_client_order_id_too_long(client_order_id, "modify")
    if id_error is not None:
        return id_error
    quantity_e1 = _parse_quantity_e1(arguments[1], "modify")
    if isinstance(quantity_e1, CommandError):
        return quantity_e1
    price_e2 = _parse_price_e2(arguments[3], "modify")
    if isinstance(price_e2, CommandError):
        return price_e2
    return ModifyCommand(
        client_order_id=client_order_id,
        price_e2=price_e2,
        quantity_e1=quantity_e1,
    )


def _error_if_arguments_given(
    command_word: str, arguments: list[str]
) -> CommandError | None:
    if arguments:
        return _make_not_written_that_way_error(command_word)
    return None


def _error_if_client_order_id_too_long(
    client_order_id: str, command_word: str
) -> CommandError | None:
    id_size_in_bytes = len(client_order_id.encode())
    if id_size_in_bytes > MAX_CLIENT_ORDER_ID_BYTES:
        return _make_command_error(
            f"{client_order_id} is {id_size_in_bytes} bytes, and the wire carries an "
            f"id of at most {MAX_CLIENT_ORDER_ID_BYTES}",
            command_word,
        )
    return None


def _parse_price_e2(text: str, command_word: str) -> Price | CommandError:
    is_negative = text.startswith("-")
    unsigned_text = text.removeprefix("-")
    if not _is_decimal_number(unsigned_text):
        return _make_command_error(
            f"{text} is not a price, such as 101.50 or -5", command_word
        )
    if _decimal_place_count(unsigned_text) > _PRICE_DECIMAL_PLACE_COUNT:
        return _make_command_error(
            f"{text} has more decimals than the wire carries: a price has at most two",
            command_word,
        )
    magnitude_e2 = _parse_scaled_integer(
        unsigned_text, decimal_place_count=_PRICE_DECIMAL_PLACE_COUNT
    )
    price_e2 = -magnitude_e2 if is_negative else magnitude_e2
    if not _MIN_PRICE_E2 <= price_e2 <= _MAX_PRICE_E2:
        return _make_command_error(
            f"{text} is beyond the prices the wire carries", command_word
        )
    return price_e2


def _parse_quantity_e1(text: str, command_word: str) -> Quantity | CommandError:
    if text.startswith("-"):
        return _make_command_error(
            f"{text} is not a quantity: a quantity cannot be negative", command_word
        )
    if not _is_decimal_number(text):
        return _make_command_error(
            f"{text} is not a quantity, such as 1.5 or 2", command_word
        )
    if _decimal_place_count(text) > _QUANTITY_DECIMAL_PLACE_COUNT:
        return _make_command_error(
            f"{text} has more decimals than the wire carries: a quantity has at most "
            f"one",
            command_word,
        )
    quantity_e1 = _parse_scaled_integer(
        text, decimal_place_count=_QUANTITY_DECIMAL_PLACE_COUNT
    )
    if quantity_e1 > _MAX_QUANTITY_E1:
        return _make_command_error(
            f"{text} is beyond the quantities the wire carries", command_word
        )
    return quantity_e1


def _is_decimal_number(text: str) -> bool:
    """Digits, then optionally a point and more digits: 101, 101.5, 101.50."""
    whole, point, fraction = text.partition(".")
    if point and not _is_digits(fraction):
        return False
    return _is_digits(whole)


def _is_digits(text: str) -> bool:
    # isdigit alone also accepts characters such as "²", which int() cannot read.
    return text.isascii() and text.isdigit()


def _decimal_place_count(text: str) -> int:
    _, _, fraction = text.partition(".")
    return len(fraction)


def _parse_scaled_integer(text: str, *, decimal_place_count: int) -> int:
    """The decimal number `text` counted in units of 1 / 10**`decimal_place_count`:
    101.5 in hundredths is 10150."""
    whole, _, fraction = text.partition(".")
    padded_fraction = fraction.ljust(decimal_place_count, "0")
    return int(whole + padded_fraction)


def _make_not_written_that_way_error(command_word: str) -> CommandError:
    return _make_command_error(
        f"that is not how {command_word} is written", command_word
    )


def _make_command_error(problem: str, command_word: str) -> CommandError:
    return CommandError(
        text=f"{problem}. Usage: {_USAGES_BY_COMMAND_WORD[command_word]}"
    )
