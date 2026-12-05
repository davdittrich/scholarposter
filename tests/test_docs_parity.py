"""docs/commands.md must name every command and long option of the Typer app, and no command the app lacks."""
import re
from pathlib import Path

import typer

from scholarposter.cli import app

DOC = Path(__file__).resolve().parents[1] / "docs" / "commands.md"
_GLOBAL = {"--config", "--verbose", "--quiet"}  # the Global Flags section owns these


def _commands() -> dict[str, object]:
    """Doc heading -> command. The `config` command is documented as `config validate`."""
    found: dict[str, object] = {}
    for name, cmd in typer.main.get_command(app).commands.items():
        if hasattr(cmd, "commands"):  # the `auth` group
            found.update({f"{name} {sub}": c for sub, c in cmd.commands.items()})
        else:
            found["config validate" if name == "config" else name] = cmd
    return found


def _sections(text: str) -> dict[str, str]:
    parts = re.split(r"^#{2,3} (.+)$", text, flags=re.M)
    return {re.sub(r"^scholarposter ", "", h.replace("`", "")): body for h, body in zip(parts[1::2], parts[2::2])}


def _problems(text: str) -> list[str]:
    sections, problems = _sections(text), []
    glob = sections.get("Global Flags", "")
    problems += [f"Global Flags lacks {o}" for o in sorted(_GLOBAL) if o not in glob]
    for heading, cmd in _commands().items():
        body = sections.get(heading)
        if body is None:
            problems.append(f"no section for {heading}")
            continue
        opts = {o for p in cmd.params for o in getattr(p, "opts", []) + getattr(p, "secondary_opts", [])}
        problems += [f"{heading}: {o} undocumented" for o in sorted(opts) if o.startswith("--") and o != "--help"
                     and o not in _GLOBAL and o not in body]
    documented = {h for h, b in sections.items() if "```bash" in b and h not in ("Global Flags",) and "Exit codes" not in h}
    problems += [f"section {h} names no command" for h in sorted(documented - set(_commands()))]
    return problems


def test_commands_md_matches_the_typer_app():
    assert _problems(DOC.read_text()) == []


def test_parity_check_fails_on_a_missing_option_and_a_missing_command():
    """Positive control: the check must see a removed option and a removed section."""
    text = DOC.read_text()
    assert any("--until" in p for p in _problems(text.replace("--until", "--gone")))
    assert any("sync-engagement" in p for p in _problems(text.replace("### `sync-engagement`", "### `renamed`")))
