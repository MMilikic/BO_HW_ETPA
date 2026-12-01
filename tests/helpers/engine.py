"""Builders for the tests that need a whole engine, made from a configuration: the
engine's own tests, and the system tests; and `state_section`, which reads one section
of the engine's rendered state.
"""

from exchange.config import Config, make_engine_config
from exchange.engine.engine import Engine
from helpers.commands import new_order
from helpers.configs import CONFIG
from helpers.participants import A, B
from protocol.types import Side


def make_engine(config: Config = CONFIG) -> Engine:
    return Engine(make_engine_config(config))


def engine_with_a_partly_filled_order() -> Engine:
    """A's ask A-1 of 10 at 100 has had 4 filled by B, and A-2's 10 rests behind it."""
    engine = make_engine()
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=100,
            quantity_e1=10,
            request_id=1,
            client_order_id="A-1",
        )
    )
    engine.handle(
        new_order(
            A,
            Side.SELL,
            price_e2=100,
            quantity_e1=10,
            request_id=2,
            client_order_id="A-2",
        )
    )
    engine.handle(
        new_order(
            B,
            Side.BUY,
            price_e2=100,
            quantity_e1=4,
            request_id=1,
            client_order_id="B-1",
        )
    )
    return engine


def state_section(state: str, heading: str) -> str:
    """The lines under one heading of the engine's rendered state, unindented."""
    section_lines = []
    is_in_section = False
    for line in state.splitlines():
        if not line.startswith(" "):
            is_in_section = line == heading
        elif is_in_section:
            section_lines.append(f"{line.removeprefix('  ')}\n")
    return "".join(section_lines)
