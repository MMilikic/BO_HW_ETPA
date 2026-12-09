"""Start the venue: read the configuration, wire the components, run the loop.

The one place that builds the whole venue, from `venue.toml` and the extensions
`extensions.toml` enables. Run it as `run_exchange` in the course container, and stop it
with Ctrl-C or `docker stop`: it finishes the cycle it is in, then writes out the
timings and prints their summary. Each run overwrites the last run's journal and timings
in the directory it was started in. A venue that cannot start says why in one line and
exits with status 1, leaving the last run's journal as it was.
It cannot start when its configuration or its extensions do not load, when there is no
network interface for the feed, or when another program holds the order-entry port.
"""

import signal
import sys
import time
from dataclasses import replace
from pathlib import Path
from types import FrameType
from typing import NoReturn

from exchange.config import (
    CONFIG_PATH,
    GatewayConfig,
    load_config,
    make_engine_config,
    make_gateway_config,
    make_publisher_config,
)
from exchange.engine.engine import Engine
from exchange.extensions import EXTENSIONS_PATH, load_enabled_extensions
from exchange.gateway.loop import Gateway
from exchange.gateway.timing import (
    TimingRecorder,
    timing_summary,
    write_timing_records,
)
from exchange.gateway.transport import (
    MulticastTransport,
    TcpTransport,
    feed_interface,
)
from exchange.journal import JournalFile
from exchange.publisher.publisher import Publisher

# Not configuration: the journal's header records the config and a replay compares it
# whole, so a path in it would make a moved journal refuse to replay.
_JOURNAL_PATH = Path("journal.bin")
_TIMINGS_PATH = Path("timings.csv")


def main() -> None:
    # Whatever can stop the venue starting comes first: opening the journal overwrites
    # the last run's.
    try:
        config = replace(
            load_config(CONFIG_PATH),
            enabled_extensions=load_enabled_extensions(EXTENSIONS_PATH),
        )
        engine_config = make_engine_config(config)
        gateway_config = make_gateway_config(config)
        publisher_config = make_publisher_config(config)
    except (ValueError, OSError) as error:
        _refuse_to_start(error)
    try:
        feed_transport = _open_feed_transport(gateway_config)
        order_entry_transport = _open_order_entry_transport(gateway_config)
    except OSError as error:
        _refuse_to_start(error)
    journal = JournalFile(_JOURNAL_PATH, config)
    timing_recorder = TimingRecorder(time.monotonic_ns)
    gateway = Gateway(
        gateway_config,
        engine=Engine(engine_config),
        publisher=Publisher(
            publisher_config,
        ),
        journal=journal,
        order_entry_transport=order_entry_transport,
        feed_transport=feed_transport,
        timing_recorder=timing_recorder,
        wall_clock_ns=time.time_ns,
        monotonic_ns=time.monotonic_ns,
    )

    def on_stop_signal(signal_number: int, stack_frame: FrameType | None) -> None:
        gateway.stop()
        # A second Ctrl-C stops the process at once, should the cycle never end. Not
        # SIG_DFL: a container's first process ignores a signal left to its default.
        signal.signal(signal.SIGINT, signal.default_int_handler)

    # SIGTERM is what `docker stop` sends.
    signal.signal(signal.SIGINT, on_stop_signal)
    signal.signal(signal.SIGTERM, on_stop_signal)
    gateway.run()

    journal.close()
    write_timing_records(timing_recorder.get_records(), _TIMINGS_PATH)
    print(timing_summary(timing_recorder.get_records()))
    print(f"\nJournal: {_JOURNAL_PATH.resolve()}\nTimings: {_TIMINGS_PATH.resolve()}")


def _open_feed_transport(
    gateway_config: GatewayConfig,
) -> MulticastTransport:
    """The feed, ready to send. On a machine without the configured feed interface, the
    feed falls back to another, and this prints the warning saying so, once. Raises
    OSError when it cannot be opened."""
    incremental_interface_name, incremental_warning = feed_interface(
        gateway_config.incremental_interface_name
    )
    snapshot_interface_name, snapshot_warning = feed_interface(
        gateway_config.snapshot_interface_name
    )
    if incremental_warning is not None:
        print(incremental_warning, flush=True)
    if snapshot_warning is not None and snapshot_warning != incremental_warning:
        print(snapshot_warning, flush=True)
    return MulticastTransport(
        incremental_group=gateway_config.incremental_group,
        incremental_port=gateway_config.incremental_port,
        incremental_interface_name=incremental_interface_name,
        snapshot_group=gateway_config.snapshot_group,
        snapshot_port=gateway_config.snapshot_port,
        snapshot_interface_name=snapshot_interface_name,
    )


def _open_order_entry_transport(gateway_config: GatewayConfig) -> TcpTransport:
    """Order entry, listening. Raises OSError when it cannot be opened."""
    return TcpTransport(
        listen_port=gateway_config.listen_port,
        max_outbound_bytes_per_connection=gateway_config.max_outbound_bytes_per_connection,
        monotonic_ns=time.monotonic_ns,
    )


def _refuse_to_start(error: Exception) -> NoReturn:
    """Ends the run with `cannot start the venue: <error>` on one line, status 1 and no
    traceback: what the person starting the venue has to fix is not a bug."""
    print(f"cannot start the venue: {error}", flush=True)
    sys.exit(1)


if __name__ == "__main__":
    main()
