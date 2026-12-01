"""The package boundaries hold: the protocol stands alone, and clients use only it."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"
EXCHANGE = SRC / "exchange"


def test_protocol_imports_nothing_of_ours() -> None:
    offenders = forbidden_imports_in(
        SRC / "protocol", forbidden_module_names={"exchange", "clients", "tools"}
    )

    assert offenders == [], (
        "protocol/ may not import exchange, clients or tools:\n" + "\n".join(offenders)
    )


def test_clients_import_nothing_from_the_exchange_but_its_configuration() -> None:
    if not (SRC / "clients").is_dir():
        pytest.skip("src/clients/ does not exist yet")

    offenders = exchange_imports_beyond_the_configuration(SRC / "clients")

    assert offenders == [], (
        "clients/ speaks to the venue through protocol/ only, and reads nothing of "
        "exchange but its configuration:\n" + "\n".join(offenders)
    )


def test_tools_import_nothing_from_the_exchange_but_its_configuration() -> None:
    offenders = exchange_imports_beyond_the_configuration(SRC / "tools")

    assert offenders == [], (
        "tools/ speaks to the venue through protocol/ only, and reads nothing of "
        "exchange but its configuration:\n" + "\n".join(offenders)
    )


def test_the_journal_imports_nothing_of_the_venue() -> None:
    allowed_module_names = {"exchange.config", "exchange.commands"}
    offenders = []
    for path in [
        EXCHANGE / "journal.py",
        EXCHANGE / "config.py",
        EXCHANGE / "commands.py",
    ]:
        for name in sorted(module_imports(path)):
            if name.split(".")[0] == "exchange" and name not in allowed_module_names:
                offenders.append(f"  {path.relative_to(SRC)} imports {name}")

    assert offenders == [], (
        "journal.py, config.py and commands.py import nothing of exchange but config "
        "and commands, so half-written homework in the venue cannot stop the journal "
        "tool from reading a journal:\n" + "\n".join(offenders)
    )


def test_the_configuration_imports_nothing_else_of_the_exchange() -> None:
    offenders = []
    for path in [EXCHANGE / "__init__.py", EXCHANGE / "config.py"]:
        for name in sorted(module_imports(path)):
            if name.split(".")[0] == "exchange":
                offenders.append(f"  {path.relative_to(SRC)} imports {name}")

    assert offenders == [], (
        "the tools and the clients import exchange.config, so whatever it and the "
        "package's __init__.py import, they do too; an unfinished part of the venue "
        "would stop them starting:\n" + "\n".join(offenders)
    )


def test_the_venue_imports_nothing_from_its_tools() -> None:
    offenders = []
    for path in sorted(EXCHANGE.rglob("*.py")):
        if path.is_relative_to(EXCHANGE / "tools"):
            continue
        for name in sorted(module_imports(path)):
            if name == "exchange.tools" or name.startswith("exchange.tools."):
                offenders.append(f"  {path.relative_to(SRC)} imports {name}")

    assert offenders == [], (
        "the venue runs without its tools, so nothing in it imports them:\n"
        + "\n".join(offenders)
    )


def test_the_exchanges_tools_import_nothing_of_the_venue() -> None:
    venue_packages = ("exchange.engine", "exchange.publisher", "exchange.gateway")
    offenders = []
    for path in sorted((EXCHANGE / "tools").rglob("*.py")):
        for name in sorted(module_imports(path)):
            if name.startswith(venue_packages):
                offenders.append(f"  {path.relative_to(SRC)} imports {name}")

    assert offenders == [], (
        "exchange/tools/ reads the journal, not the venue, so half-written homework "
        "in the venue cannot stop it from starting:\n" + "\n".join(offenders)
    )


def forbidden_imports_in(folder: Path, forbidden_module_names: set[str]) -> list[str]:
    """One line per import, in any file under `folder`, of a forbidden package."""
    offenders = []
    for path in sorted(folder.rglob("*.py")):
        for name in sorted(top_level_imports(path) & forbidden_module_names):
            offenders.append(f"  {path.relative_to(SRC)} imports {name}")
    return offenders


def exchange_imports_beyond_the_configuration(folder: Path) -> list[str]:
    """One line per import, in any file under `folder`, of anything of `exchange` but
    `exchange.config`."""
    offenders = []
    for path in sorted(folder.rglob("*.py")):
        for name in sorted(module_imports(path)):
            is_of_the_exchange = name.split(".")[0] == "exchange"
            if is_of_the_exchange and name != "exchange.config":
                offenders.append(f"  {path.relative_to(SRC)} imports {name}")
    return offenders


def top_level_imports(path: Path) -> set[str]:
    """Top-level names imported: `import a.b` and `from a.b import c` both give a."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def module_imports(path: Path) -> set[str]:
    """Every module imported, in full: `import a.b` and `from a.b import c` both give
    a.b."""
    names: set[str] = set()
    for node in ast.walk(
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    ):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module)
    return names
