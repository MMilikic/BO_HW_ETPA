"""`CONFIG`, the configuration every test starts from. Builders, too, for a
configuration that differs from `CONFIG` in what a test is about: the tick and the
lot, or an extension enabled.
"""

from dataclasses import replace

from exchange.config import Config, InstrumentConfig, ParticipantConfig
from exchange.extensions import Extension
from helpers.instruments import INSTRUMENT_ID
from helpers.participants import A, B
from protocol.types import (
    Nanos,
    Price,
    Quantity,
)

COLLAR_MAX_PRICE_E2: Price = 999_900

CONFIG = Config(
    participants=(
        ParticipantConfig(
            participant_id=A,
            name="A",
        ),
        ParticipantConfig(
            participant_id=B,
            name="B",
        ),
    ),
    instrument=InstrumentConfig(
        instrument_id=INSTRUMENT_ID,
        symbol="PWR-2026-09-14-14",
        collar_min_price_e2=-999_900,
        collar_max_price_e2=COLLAR_MAX_PRICE_E2,
        # One unit each, so every price and quantity the wire carries is on them, and
        # only a test that says so is about the tick or the lot.
        tick_size_e2=1,
        lot_size_e1=1,
    ),
    listen_port=9000,
    incremental_group="239.1.1.1",
    incremental_port=9001,
    incremental_interface_name="eth0",
    snapshot_group="239.1.1.2",
    snapshot_port=9002,
    snapshot_interface_name="eth0",
    max_inbound_frames_per_cycle=64,
    poll_timeout_ms=10,
    max_outbound_bytes_per_connection=2_000_000,
    snapshot_interval_ns=1_000_000_000,
    feed_heartbeat_interval_ns=1_000_000_000,
)

CONFIG_WITH_ORDER_STATUS = replace(
    CONFIG, enabled_extensions=frozenset({Extension.ORDER_STATUS})
)

LONGER_THAN_ANY_TEST_NS: Nanos = 1_000_000_000


def config_with_tick_and_lot(*, tick_size_e2: Price, lot_size_e1: Quantity) -> Config:
    instrument = replace(
        CONFIG.instrument, tick_size_e2=tick_size_e2, lot_size_e1=lot_size_e1
    )
    return replace(CONFIG, instrument=instrument)
