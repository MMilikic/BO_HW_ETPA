"""venue.toml, the venue's configuration, is one the venue can start from.

The system tests build their configuration in code, so no other test reads the file
the venue and the tools run with. A key mistyped there, or a limit the projections
refuse, would first show when someone ran the venue.
"""

from exchange.config import (
    CONFIG_PATH,
    load_config,
    make_engine_config,
    make_gateway_config,
    make_publisher_config,
)


def test_the_venue_starts_from_its_configuration_file() -> None:
    config = load_config(CONFIG_PATH)

    make_engine_config(config)
    make_gateway_config(config)
    make_publisher_config(config)
