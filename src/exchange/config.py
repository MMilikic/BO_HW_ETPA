"""The venue's configuration, and the slice of it each component receives.

A person writes one `Config`, as `venue.toml`: the instrument, the network and timing
settings, and one block per participant, like the form a venue fills in when it onboards
a firm. `load_config` reads it. One value is not in it: the extensions the student
enabled. Those are in `extensions.toml`, and `main()` adds them.

No component receives the whole `Config`. `make_engine_config`,
`make_gateway_config` and `make_publisher_config` each project out only what one
component needs, so the engine never sees a port and the gateway never sees the
collar. The one exception is the journal, which writes the whole configuration into
its header.

Everything here is fixed at startup and never reloaded.
"""

import tomllib
from collections.abc import Mapping
from dataclasses import MISSING, dataclass, fields, is_dataclass
from pathlib import Path
from types import NoneType, UnionType
from typing import Any, get_args, get_origin, get_type_hints

from protocol.types import (
    InstrumentId,
    Nanos,
    ParticipantId,
    Price,
    Quantity,
)

# Found from this file rather than the working directory, because the venue runs in
# run/.
_CODEBASE = Path(__file__).resolve().parents[2]
CONFIG_PATH = _CODEBASE / "venue.toml"

_ENABLED_EXTENSIONS_FIELD_NAME = "enabled_extensions"

# TOML has no null, so an optional field takes this string for None.
_NONE_IN_TOML = "none"

_WORDS_BY_SCALAR_TYPE = {int: "an integer", str: "a string", bool: "true or false"}


@dataclass(frozen=True, kw_only=True)
class ParticipantConfig:
    """One participant's onboarding form."""

    participant_id: ParticipantId
    name: str


@dataclass(frozen=True, kw_only=True)
class InstrumentConfig:
    """The one instrument this venue lists: its price collar, its tick and its lot.

    Every instrument has a collar. It is what gives a market order its protection
    price.

    The tick and the lot are the market's increments, not the wire's: an order's
    price must be a whole number of ticks, and its quantity a whole number of lots.
    The tick and the lot are each a whole number of units of the fixed-point scale.
    Both collar bounds are on the tick, so a market order's protection price is a
    price the book can hold.
    """

    instrument_id: InstrumentId
    symbol: str
    collar_min_price_e2: Price
    collar_max_price_e2: Price
    tick_size_e2: Price
    lot_size_e1: Quantity


@dataclass(frozen=True, kw_only=True)
class Config:
    """Everything the venue starts from. Every value `venue.toml` holds is given; none
    has a default."""

    participants: tuple[ParticipantConfig, ...]
    instrument: InstrumentConfig
    listen_port: int
    incremental_group: str
    incremental_port: int
    # A name, not an address: a container's address is assigned when it starts, and
    # the journal records this config.
    incremental_interface_name: str
    snapshot_group: str
    snapshot_port: int
    snapshot_interface_name: str
    max_inbound_frames_per_cycle: int
    poll_timeout_ms: int
    max_outbound_bytes_per_connection: int
    snapshot_interval_ns: Nanos
    feed_heartbeat_interval_ns: Nanos
    # Names, not the members of exchange.extensions, which compare equal to them. The
    # tools import whatever this module imports, so it does not import that module.
    enabled_extensions: frozenset[str] = frozenset()


@dataclass(frozen=True, kw_only=True)
class EngineConfig:
    instrument: InstrumentConfig
    enabled_extensions: frozenset[str]


@dataclass(frozen=True, kw_only=True)
class GatewayParticipantConfig:
    participant_id: ParticipantId
    name: str


@dataclass(frozen=True, kw_only=True)
class GatewayConfig:
    """The gateway's configuration. Only a participant listed here may log on."""

    listen_port: int
    incremental_group: str
    incremental_port: int
    incremental_interface_name: str
    snapshot_group: str
    snapshot_port: int
    snapshot_interface_name: str
    max_inbound_frames_per_cycle: int
    poll_timeout_ms: int
    max_outbound_bytes_per_connection: int
    participants_by_participant_id: Mapping[ParticipantId, GatewayParticipantConfig]
    # The instrument a RequestRejected from the gateway carries: an OrderStatusRequest
    # names none.
    instrument_id: InstrumentId
    enabled_extensions: frozenset[str]


@dataclass(frozen=True, kw_only=True)
class PublisherConfig:
    instrument_id: InstrumentId
    snapshot_interval_ns: Nanos
    feed_heartbeat_interval_ns: Nanos


def load_config(path: Path) -> Config:
    """The configuration the TOML file at `path` describes, each key checked against
    the field it fills. A field with a default may be left out; no other may.

    Raises OSError if the file cannot be read. Raises ValueError if it is not TOML, or
    if a key is missing, is not a field, or holds a value of the wrong type; then the
    message names the key and where in the file it is. A key `enabled_extensions`
    raises ValueError too, since `extensions.toml` sets it. Runs none of the
    projections' checks.
    """
    with path.open("rb") as file:
        try:
            document = tomllib.load(file)
        # UnicodeDecodeError: tomllib reads only UTF-8, and decodes before it parses.
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
            raise ValueError(f"{path.name}: {error}") from error
    if _ENABLED_EXTENSIONS_FIELD_NAME in document:
        raise ValueError(
            f"{path.name}: {_ENABLED_EXTENSIONS_FIELD_NAME} is not set here; the"
            " extensions are enabled in extensions.toml"
        )
    return Config(**_make_field_values(Config, document, place=path.name))


def make_engine_config(config: Config) -> EngineConfig:
    """The instrument and the enabled extensions.

    Raises ValueError if two participant blocks share a `participant_id`, if the
    collar's minimum is above its maximum, if the tick or the lot is not positive, or
    if a collar bound is not on the tick.
    """
    _require_unique_participant_ids(config)
    _require_uncrossed_collar(config.instrument)
    # Before the collar's tick check, which divides by the tick.
    _require_positive_tick_and_lot(config.instrument)
    _require_collar_on_the_tick(config.instrument)
    return EngineConfig(
        instrument=config.instrument,
        enabled_extensions=config.enabled_extensions,
    )


def make_gateway_config(config: Config) -> GatewayConfig:
    """The network settings, who may log on, the instrument, and the enabled
    extensions.

    Raises ValueError if two participant blocks share a `participant_id`.
    """
    _require_unique_participant_ids(config)
    participants_by_participant_id: dict[ParticipantId, GatewayParticipantConfig] = {}
    for participant_config in config.participants:
        participants_by_participant_id[participant_config.participant_id] = (
            GatewayParticipantConfig(
                participant_id=participant_config.participant_id,
                name=participant_config.name,
            )
        )
    return GatewayConfig(
        listen_port=config.listen_port,
        incremental_group=config.incremental_group,
        incremental_port=config.incremental_port,
        incremental_interface_name=config.incremental_interface_name,
        snapshot_group=config.snapshot_group,
        snapshot_port=config.snapshot_port,
        snapshot_interface_name=config.snapshot_interface_name,
        max_inbound_frames_per_cycle=config.max_inbound_frames_per_cycle,
        poll_timeout_ms=config.poll_timeout_ms,
        max_outbound_bytes_per_connection=config.max_outbound_bytes_per_connection,
        participants_by_participant_id=participants_by_participant_id,
        instrument_id=config.instrument.instrument_id,
        enabled_extensions=config.enabled_extensions,
    )


def make_publisher_config(config: Config) -> PublisherConfig:
    return PublisherConfig(
        instrument_id=config.instrument.instrument_id,
        snapshot_interval_ns=config.snapshot_interval_ns,
        feed_heartbeat_interval_ns=config.feed_heartbeat_interval_ns,
    )


def _require_unique_participant_ids(config: Config) -> None:
    """Built into a map, the second of two blocks with one id would silently win."""
    seen_participant_ids: set[ParticipantId] = set()
    for participant_config in config.participants:
        if participant_config.participant_id in seen_participant_ids:
            raise ValueError(
                f"participant_id {participant_config.participant_id} has two "
                f"participant blocks; each participant has exactly one"
            )
        seen_participant_ids.add(participant_config.participant_id)


def _require_uncrossed_collar(instrument: InstrumentConfig) -> None:
    """A crossed collar, its minimum above its maximum, lets no limit order pass.

    Crossed as a book is crossed when its best bid is above its best ask. A collar of
    one price is allowed.
    """
    if instrument.collar_min_price_e2 > instrument.collar_max_price_e2:
        raise ValueError(
            f"collar_min_price_e2 {instrument.collar_min_price_e2} is above "
            f"collar_max_price_e2 {instrument.collar_max_price_e2}; the minimum must "
            f"be at most the maximum"
        )


def _require_positive_tick_and_lot(instrument: InstrumentConfig) -> None:
    if instrument.tick_size_e2 < 1:
        raise ValueError(
            f"tick_size_e2 {instrument.tick_size_e2} is not positive; the tick is a "
            f"whole number of hundredths, at least 1"
        )
    if instrument.lot_size_e1 < 1:
        raise ValueError(
            f"lot_size_e1 {instrument.lot_size_e1} is not positive; the lot is a "
            f"whole number of tenths, at least 1"
        )


def _require_collar_on_the_tick(instrument: InstrumentConfig) -> None:
    collar_bounds_by_field_name = {
        "collar_min_price_e2": instrument.collar_min_price_e2,
        "collar_max_price_e2": instrument.collar_max_price_e2,
    }
    for name, price_e2 in collar_bounds_by_field_name.items():
        if price_e2 % instrument.tick_size_e2 != 0:
            raise ValueError(
                f"{name} {price_e2} is not on the tick: it must be a whole number of "
                f"tick_size_e2 {instrument.tick_size_e2}"
            )


def _make_field_values(
    config_class: type[Any], table: dict[str, Any], *, place: str
) -> dict[str, Any]:
    """The keyword arguments that build `config_class` from one TOML table, read by
    the dataclass's own fields, so that a field added or removed needs no change here.
    `place` says where the table is, for the messages."""
    field_types_by_field_name = get_type_hints(config_class)
    for key in table:
        if key not in field_types_by_field_name:
            raise ValueError(
                f"{place}: {key} is not a field of {config_class.__name__}"
            )
    field_values_by_field_name: dict[str, Any] = {}
    for field in fields(config_class):
        if field.name in table:
            field_values_by_field_name[field.name] = _make_field_value(
                field_types_by_field_name[field.name],
                table[field.name],
                field_name=field.name,
                place=place,
            )
        elif field.default is MISSING and field.default_factory is MISSING:
            raise ValueError(f"{place} has no {field.name}")
    return field_values_by_field_name


def _make_field_value(
    field_type: Any, value: Any, *, field_name: str, place: str
) -> Any:
    """`value` as the field `field_name`, of type `field_type`, holds it. Raises
    ValueError if it is not of that type."""
    if _is_dataclass_type(field_type):
        if not isinstance(value, dict):
            raise _make_wrong_type_error(
                field_type, value, place=f"{place}: {field_name}"
            )
        field_values_by_field_name = _make_field_values(
            field_type, value, place=f"{place}, [{field_name}]"
        )
        return field_type(**field_values_by_field_name)
    if get_origin(field_type) is tuple:
        block_type = get_args(field_type)[0]
        assert _is_dataclass_type(block_type), (
            f"{field_name} is a tuple of {block_type}; the loader reads a tuple only "
            f"as an array of tables"
        )
        if not isinstance(value, list):
            raise _make_wrong_type_error(
                field_type, value, place=f"{place}: {field_name}"
            )
        blocks = []
        for block_number, block in enumerate(value, start=1):
            block_place = f"{place}, [[{field_name}]] block {block_number}"
            if not isinstance(block, dict):
                raise _make_wrong_type_error(block_type, block, place=block_place)
            blocks.append(
                block_type(**_make_field_values(block_type, block, place=block_place))
            )
        return tuple(blocks)
    scalar_type = field_type
    if get_origin(field_type) is UnionType:
        if value == _NONE_IN_TOML:
            return None
        scalar_type = _type_beside_none(field_type)
    # type(), not isinstance: a bool is an int in Python, so isinstance would read
    # `listen_port = true` as port 1.
    if type(value) is not scalar_type:
        raise _make_wrong_type_error(field_type, value, place=f"{place}: {field_name}")
    return value


def _make_wrong_type_error(field_type: Any, value: Any, *, place: str) -> ValueError:
    """The error refusing `value` at `place`, which names the key or the block."""
    expected_type_in_words = _format_type(field_type)
    return ValueError(
        f"{place}: expected {expected_type_in_words}, found {_format_toml_value(value)}"
    )


def _format_type(field_type: Any) -> str:
    if _is_dataclass_type(field_type):
        return "a table"
    if get_origin(field_type) is tuple:
        return "an array of tables"
    if get_origin(field_type) is UnionType:
        scalar_type = _type_beside_none(field_type)
        return f'{_format_scalar_type(scalar_type)} or "{_NONE_IN_TOML}"'
    return _format_scalar_type(field_type)


def _format_scalar_type(scalar_type: Any) -> str:
    assert scalar_type in _WORDS_BY_SCALAR_TYPE, (
        f"a field of type {scalar_type}, which the loader has no words for"
    )
    return _WORDS_BY_SCALAR_TYPE[scalar_type]


def _is_dataclass_type(field_type: Any) -> bool:
    """A dataclass itself: `is_dataclass` says yes to its instances too."""
    return isinstance(field_type, type) and is_dataclass(field_type)


def _type_beside_none(optional_type: Any) -> Any:
    """`int`, for `int | None`."""
    member_types = [
        member for member in get_args(optional_type) if member is not NoneType
    ]
    assert len(member_types) == 1, (
        f"{optional_type} has {len(member_types)} types beside None; the loader reads "
        f"only X | None"
    )
    return member_types[0]


def _format_toml_value(value: Any) -> str:
    """A value as the file wrote it, so that a message quotes the file."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{value}"'
    if isinstance(value, dict):
        return "a table"
    if isinstance(value, list):
        return "an array"
    return str(value)
