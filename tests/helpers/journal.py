"""The journal's layout, as the tests that read a journal's bytes need it."""

_MAGIC_SIZE_IN_BYTES = 8
_FORMAT_VERSION_SIZE_IN_BYTES = 2
_CONFIG_LENGTH_SIZE_IN_BYTES = 4
_CONFIG_LENGTH_OFFSET = _MAGIC_SIZE_IN_BYTES + _FORMAT_VERSION_SIZE_IN_BYTES
# The header's fixed part, before the configuration.
JOURNAL_HEADER_SIZE_IN_BYTES = _CONFIG_LENGTH_OFFSET + _CONFIG_LENGTH_SIZE_IN_BYTES


def first_record_offset(journal_file_bytes: bytes) -> int:
    """Where the first record starts: after the header and the configuration."""
    config_length_in_bytes = int.from_bytes(
        journal_file_bytes[_CONFIG_LENGTH_OFFSET:JOURNAL_HEADER_SIZE_IN_BYTES], "little"
    )
    return JOURNAL_HEADER_SIZE_IN_BYTES + config_length_in_bytes
