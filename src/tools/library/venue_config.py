"""What the tools know about the venue: its configuration, read from the file the venue
runs with.

What the tools need of it is in no message: where to connect, the feed's groups,
ports and interfaces, and the instrument's id and tick. A participant who gets one
wrong fails with no message saying why.

Simplified: a real venue's participants never see its configuration. They learn these
values from the venue's published specification, a document per environment, and
learn nothing of other participants or of the venue's tuning.
Here the tools read the venue's own file, which tells them more than a participant would
know.
"""

import sys

from exchange.config import CONFIG_PATH, Config, load_config


def load_venue_config() -> Config:
    """The venue's configuration. A file that cannot be read or used prints why in one
    line and exits with status 1: there is nothing for a tool to do without it."""
    try:
        return load_config(CONFIG_PATH)
    except (ValueError, OSError) as error:
        print(f"cannot read the venue's configuration: {error}", flush=True)
        sys.exit(1)
