"""The configuration: read from TOML key by key, and projected so that each component
receives what was declared for it.

Two participants run through these tests. A trades under tight limits and is cut off
automatically if its order-to-trade ratio passes 20. B is a market maker: no ratio,
and a throttle forty times higher.
"""

import re
from dataclasses import replace
from pathlib import Path

import pytest

from exchange.config import (
    Config,
    GatewayParticipantConfig,
    InstrumentConfig,
    ParticipantConfig,
    load_config,
    make_engine_config,
    make_gateway_config,
)
from helpers.participants import A, B

CONFIG_TICK_SIZE_E2 = 50

# The configuration that `config_with(participants=(participant_config_for_a(),
# participant_config_for_b()))` builds, written in TOML a part at a time so that a
# test can leave one out.
TOML_VENUE_WIDE = """\
listen_port = 9000
incremental_group = "239.1.1.1"
incremental_port = 9001
incremental_interface_name = "eth0"
snapshot_group = "239.1.1.2"
snapshot_port = 9002
snapshot_interface_name = "eth0"
max_inbound_frames_per_cycle = 64
poll_timeout_ms = 10
max_outbound_bytes_per_connection = 2_000_000
snapshot_interval_ns = 1_000_000_000
feed_heartbeat_interval_ns = 1_000_000_000
"""
TOML_INSTRUMENT = """\
[instrument]
instrument_id = 1
symbol = "PWR-2026-09-14-14"
collar_min_price_e2 = -50_000
collar_max_price_e2 = 50_000
tick_size_e2 = 50
lot_size_e1 = 1
"""
TOML_PARTICIPANT_A = """\
[[participants]]
participant_id = 1
name = "A"
"""
TOML_PARTICIPANT_B = """\
[[participants]]
participant_id = 2
name = "B"
"""
TOML_CONFIG = (
    TOML_VENUE_WIDE + TOML_INSTRUMENT + TOML_PARTICIPANT_A + TOML_PARTICIPANT_B
)

EACH_MISSING_KEY = [
    pytest.param(
        "listen_port = 9000", "venue.toml has no listen_port", id="at the top"
    ),
    pytest.param(
        "tick_size_e2 = 50",
        "venue.toml, [instrument] has no tick_size_e2",
        id="in the instrument",
    ),
    pytest.param(
        'name = "B"',
        "venue.toml, [[participants]] block 2 has no name",
        id="in a participant block",
    ),
]

EACH_VALUE_OF_THE_WRONG_TYPE = [
    pytest.param(
        "listen_port = 9000",
        'listen_port = "9000"',
        'venue.toml: listen_port: expected an integer, found "9000"',
        id="a string for an integer",
    ),
    pytest.param(
        "listen_port = 9000",
        "listen_port = 9000.0",
        "venue.toml: listen_port: expected an integer, found 9000.0",
        id="a float for an integer",
    ),
    pytest.param(
        "listen_port = 9000",
        "listen_port = true",
        "venue.toml: listen_port: expected an integer, found true",
        id="a boolean for an integer",
    ),
    pytest.param(
        "listen_port = 9000",
        "listen_port = { port = 9000 }",
        "venue.toml: listen_port: expected an integer, found a table",
        id="a table for an integer",
    ),
]

EACH_KEY_THAT_IS_NOT_A_FIELD = [
    pytest.param(
        "listen_port = 9000",
        "venue.toml: colour is not a field of Config",
        id="at the top",
    ),
    pytest.param(
        "tick_size_e2 = 50",
        "venue.toml, [instrument]: colour is not a field of InstrumentConfig",
        id="in the instrument",
    ),
    pytest.param(
        'name = "B"',
        "venue.toml, [[participants]] block 2: colour is not a field of "
        "ParticipantConfig",
        id="in a participant block",
    ),
]

EACH_VALUE_WHERE_A_TABLE_GOES = [
    pytest.param(
        "instrument = 1\n" + TOML_VENUE_WIDE + TOML_PARTICIPANT_A + TOML_PARTICIPANT_B,
        "venue.toml: instrument: expected a table, found 1",
        id="the instrument",
    ),
    pytest.param(
        "participants = 1\n" + TOML_VENUE_WIDE + TOML_INSTRUMENT,
        "venue.toml: participants: expected an array of tables, found 1",
        id="the participants",
    ),
    pytest.param(
        "participants = [1]\n" + TOML_VENUE_WIDE + TOML_INSTRUMENT,
        "venue.toml, [[participants]] block 1: expected a table, found 1",
        id="a participant block",
    ),
]

EACH_INCREMENT_BELOW_ONE_UNIT = [
    pytest.param(0, 1, "tick_size_e2 0 is not positive", id="a tick of 0"),
    pytest.param(-50, 1, "tick_size_e2 -50 is not positive", id="a negative tick"),
    pytest.param(50, 0, "lot_size_e1 0 is not positive", id="a lot of 0"),
]

EACH_COLLAR_BOUND_OFF_THE_TICK = [
    pytest.param(
        -49_990, 50_000, "collar_min_price_e2 -49990 is not on the tick", id="minimum"
    ),
    pytest.param(
        -50_000, 49_990, "collar_max_price_e2 49990 is not on the tick", id="maximum"
    ),
]


# The tests are grouped in a class per function, and a function's class comes before
# the classes of the functions that call it. A failure's header names its class, so
# it says which function to look at; and with the order, the first failure is usually
# the one to fix first. The classes hold nothing but the tests.


class Test_load_config:
    def test_a_toml_file_loads_into_the_configuration_that_it_describes(
        self,
        tmp_path: Path,
    ) -> None:
        path = write_venue_toml(tmp_path, TOML_CONFIG)

        config = load_config(path)

        assert config == config_with(
            participants=(participant_config_for_a(), participant_config_for_b())
        )

    def test_no_extension_is_enabled_until_main_adds_them(self, tmp_path: Path) -> None:
        path = write_venue_toml(tmp_path, TOML_CONFIG)

        config = load_config(path)

        assert config.enabled_extensions == frozenset(), (
            "venue.toml says nothing of extensions, so none should be enabled: main() "
            "adds the ones that extensions.toml enables"
        )

    def test_a_list_of_enabled_extensions_is_refused_in_venue_toml(
        self,
        tmp_path: Path,
    ) -> None:
        path = write_venue_toml(
            tmp_path, 'enabled_extensions = ["fill_or_kill"]\n' + TOML_CONFIG
        )

        with pytest.raises(
            ValueError,
            match=(
                "^"
                + re.escape(
                    "venue.toml: enabled_extensions is not set here; the extensions are"
                    " enabled in extensions.toml"
                )
                + "$"
            ),
        ):
            load_config(path)

    @pytest.mark.parametrize(("missing_line", "message"), EACH_MISSING_KEY)
    def test_a_missing_key_is_refused_naming_where_it_belongs(
        self, tmp_path: Path, missing_line: str, message: str
    ) -> None:
        path = write_venue_toml(
            tmp_path, edited_toml(TOML_CONFIG, missing_line + "\n", "")
        )

        with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
            load_config(path)

    @pytest.mark.parametrize(("line_before", "message"), EACH_KEY_THAT_IS_NOT_A_FIELD)
    def test_a_key_that_is_not_a_field_is_refused_naming_where_it_is(
        self, tmp_path: Path, line_before: str, message: str
    ) -> None:
        path = write_venue_toml(
            tmp_path,
            edited_toml(
                TOML_CONFIG, line_before + "\n", line_before + "\ncolour = 1\n"
            ),
        )

        with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
            load_config(path)

    @pytest.mark.parametrize(
        ("line", "wrong_line", "message"), EACH_VALUE_OF_THE_WRONG_TYPE
    )
    def test_a_value_of_the_wrong_type_is_refused_naming_where_it_is(
        self, tmp_path: Path, line: str, wrong_line: str, message: str
    ) -> None:
        path = write_venue_toml(
            tmp_path, edited_toml(TOML_CONFIG, line + "\n", wrong_line + "\n")
        )

        with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
            load_config(path)

    @pytest.mark.parametrize(("text", "message"), EACH_VALUE_WHERE_A_TABLE_GOES)
    def test_a_value_where_a_table_goes_is_refused(
        self, tmp_path: Path, text: str, message: str
    ) -> None:
        path = write_venue_toml(tmp_path, text)

        with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
            load_config(path)

    def test_a_file_that_is_not_toml_is_refused_naming_the_file_and_the_place(
        self,
        tmp_path: Path,
    ) -> None:
        path = write_venue_toml(
            tmp_path, edited_toml(TOML_CONFIG, "listen_port = 9000", "listen_port")
        )

        with pytest.raises(
            ValueError, match=r"^venue\.toml: .* \(at line 1, column 12\)$"
        ):
            load_config(path)

    def test_a_file_that_is_not_utf8_is_refused_naming_the_file(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "venue.toml"
        path.write_bytes(b"\xff" + TOML_CONFIG.encode())

        with pytest.raises(
            ValueError, match=r"^venue\.toml: 'utf-8' codec can't decode"
        ):
            load_config(path)


class Test_make_engine_config:
    def test_the_engine_receives_the_enabled_extensions(self) -> None:
        config = replace(
            config_with(participants=(participant_config_for_a(),)),
            enabled_extensions=frozenset({"fill_or_kill"}),
        )

        engine_config = make_engine_config(config)

        assert engine_config.enabled_extensions == {"fill_or_kill"}, (
            "fill_or_kill was enabled, so the engine must receive it: the engine "
            "refuses what is not enabled"
        )

    def test_a_duplicate_participant_id_is_refused(self) -> None:
        config = config_with(
            participants=(participant_config_for_a(), participant_config_for_a())
        )

        with pytest.raises(
            ValueError, match="participant_id 1 has two participant blocks"
        ):
            make_engine_config(config)

    def test_a_collar_whose_minimum_is_above_its_maximum_is_refused(self) -> None:
        config = config_with_collar(collar_min_price_e2=101, collar_max_price_e2=100)

        with pytest.raises(
            ValueError, match="collar_min_price_e2 101 is above collar_max_price_e2 100"
        ):
            make_engine_config(config)

    def test_a_collar_of_one_price_is_allowed(self) -> None:
        config = config_with_collar(collar_min_price_e2=100, collar_max_price_e2=100)

        instrument = make_engine_config(config).instrument

        assert instrument.collar_min_price_e2 == 100
        assert instrument.collar_max_price_e2 == 100

    @pytest.mark.parametrize(
        ("tick_size_e2", "lot_size_e1", "message"), EACH_INCREMENT_BELOW_ONE_UNIT
    )
    def test_a_tick_or_lot_below_one_unit_is_refused(
        self, tick_size_e2: int, lot_size_e1: int, message: str
    ) -> None:
        config = config_with(participants=(participant_config_for_a(),))
        instrument = replace(
            config.instrument, tick_size_e2=tick_size_e2, lot_size_e1=lot_size_e1
        )

        with pytest.raises(ValueError, match=message):
            make_engine_config(replace(config, instrument=instrument))

    @pytest.mark.parametrize(
        ("collar_min_price_e2", "collar_max_price_e2", "message"),
        EACH_COLLAR_BOUND_OFF_THE_TICK,
    )
    def test_a_collar_bound_off_the_tick_is_refused(
        self, collar_min_price_e2: int, collar_max_price_e2: int, message: str
    ) -> None:
        config = config_with_collar(
            collar_min_price_e2=collar_min_price_e2,
            collar_max_price_e2=collar_max_price_e2,
        )

        with pytest.raises(ValueError, match=message):
            make_engine_config(config)


class Test_make_gateway_config:
    def test_the_gateway_receives_each_participants_config_as_declared(self) -> None:
        participant_config = ParticipantConfig(
            participant_id=B,
            name="B",
        )
        config = config_with(participants=(participant_config,))

        participants_by_participant_id = make_gateway_config(
            config
        ).participants_by_participant_id

        assert participants_by_participant_id == {
            B: GatewayParticipantConfig(
                participant_id=B,
                name="B",
            ),
        }

    def test_the_gateway_receives_each_channels_interface(self) -> None:
        config = replace(
            config_with(participants=(participant_config_for_a(),)),
            incremental_interface_name="eth0",
            snapshot_interface_name="eth1",
        )

        gateway_config = make_gateway_config(config)

        assert (
            gateway_config.incremental_interface_name,
            gateway_config.snapshot_interface_name,
        ) == ("eth0", "eth1")

    def test_the_gateway_receives_the_outbound_buffer_limit(self) -> None:
        config = replace(
            config_with(participants=(participant_config_for_a(),)),
            max_outbound_bytes_per_connection=3_000_000,
        )

        gateway_config = make_gateway_config(config)

        assert gateway_config.max_outbound_bytes_per_connection == 3_000_000

    def test_the_gateway_receives_the_enabled_extensions(self) -> None:
        config = replace(
            config_with(participants=(participant_config_for_a(),)),
            enabled_extensions=frozenset({"order_status"}),
        )

        gateway_config = make_gateway_config(config)

        assert gateway_config.enabled_extensions == {"order_status"}, (
            "order_status was enabled, so the gateway must receive it: the gateway "
            "refuses a status request while it is not enabled"
        )

    def test_the_gateway_receives_the_venues_instrument(self) -> None:
        config = config_with(participants=(participant_config_for_a(),))

        gateway_config = make_gateway_config(config)

        assert gateway_config.instrument_id == config.instrument.instrument_id, (
            "a status request names no instrument, so a RequestRejected from the "
            "gateway carries the venue's"
        )

    def test_a_duplicate_participant_id_is_refused(self) -> None:
        config = config_with(
            participants=(participant_config_for_a(), participant_config_for_a())
        )

        with pytest.raises(
            ValueError, match="participant_id 1 has two participant blocks"
        ):
            make_gateway_config(config)


def participant_config_for_a() -> ParticipantConfig:
    return ParticipantConfig(
        participant_id=A,
        name="A",
    )


def participant_config_for_b() -> ParticipantConfig:
    return ParticipantConfig(
        participant_id=B,
        name="B",
    )


def config_with(participants: tuple[ParticipantConfig, ...]) -> Config:
    return Config(
        participants=participants,
        instrument=InstrumentConfig(
            instrument_id=1,
            symbol="PWR-2026-09-14-14",
            collar_min_price_e2=-50_000,
            collar_max_price_e2=50_000,
            tick_size_e2=CONFIG_TICK_SIZE_E2,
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


def config_with_collar(*, collar_min_price_e2: int, collar_max_price_e2: int) -> Config:
    config = config_with(participants=(participant_config_for_a(),))
    instrument = replace(
        config.instrument,
        collar_min_price_e2=collar_min_price_e2,
        collar_max_price_e2=collar_max_price_e2,
    )
    return replace(config, instrument=instrument)


def write_venue_toml(folder: Path, text: str) -> Path:
    path = folder / "venue.toml"
    path.write_text(text)
    return path


def edited_toml(text: str, old: str, new: str) -> str:
    """`text` with `old`, which it holds exactly once, replaced by `new`."""
    assert text.count(old) == 1, f"{old!r} is not in the TOML exactly once"
    return text.replace(old, new)
