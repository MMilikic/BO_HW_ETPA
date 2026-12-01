"""Venue controls. Here there is only one: the protection price a market order gets
from the instrument's collar.
"""

from exchange.config import EngineConfig
from protocol.types import (
    Price,
    Side,
)


class Controls:
    """The venue's controls, read from the configuration."""

    def __init__(self, config: EngineConfig) -> None:
        self._config = config

    def get_protection_price_e2(self, side: Side) -> Price:
        """The protection price for a market order on `side`: the collar's maximum
        price for a buy, its minimum for a sell."""
        instrument = self._config.instrument
        if side is Side.BUY:
            return instrument.collar_max_price_e2
        return instrument.collar_min_price_e2
