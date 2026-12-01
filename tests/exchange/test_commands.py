"""commands.py: what can arrive at the engine, and what no command carries."""

from dataclasses import fields
from typing import Any, get_args

from exchange.commands import (
    Command,
)


def test_no_command_carries_queue_position() -> None:
    class_names_carrying = [
        command_class.__name__
        for command_class in get_args(Command)
        if "queue_ahead_quantity_e1" in field_names(command_class)
    ]

    assert class_names_carrying == [], (
        f"queue position belongs to the engine, and no command carries it, but "
        f"{class_names_carrying} do"
    )


def field_names(command_class: type[Any]) -> list[str]:
    return [field.name for field in fields(command_class)]
