# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp>=2.2.0", "pyyaml"]
# ///
"""A small MCP server that hands an agent the Hummingbot skills in this folder.

    uv run skills/mcp_server.py

It has one tool, ``get_skill``. An agent that is asked about a venue calls it
with the venue's name (``meteora``) and gets that venue's skill to read before
it does anything else; called with no name it lists every skill. Any agent that
speaks MCP can use it, whether or not it has skills of its own. The skills are
read from disk on every call, so they are the ones that belong to this checkout.

A skill is a folder here with a ``SKILL.md``. Adding one needs no change to
this file.
"""
from pathlib import Path
from typing import Optional

import yaml
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

SKILLS_DIR = Path(__file__).resolve().parent


def skills() -> dict[str, dict]:
    """Each skill's frontmatter, by its name."""
    found = {}
    for skill_file in sorted(SKILLS_DIR.glob("*/SKILL.md")):
        _, frontmatter, _ = skill_file.read_text().split("---", 2)
        meta = yaml.safe_load(frontmatter)
        found[meta["name"]] = {**meta, "folder": skill_file.parent}
    if not found:
        raise RuntimeError(f"No skills found in {SKILLS_DIR}")
    return found


def venue(name: str) -> str:
    """The venue a skill is for: ``hummingbot-meteora`` is ``meteora``."""
    return name.removeprefix("hummingbot-")


def find(asked: str) -> dict:
    """The skill ``asked`` names: by its name, its venue, or one of its connectors."""
    available = skills()
    wanted = asked.strip().lower()
    for name, meta in available.items():
        if wanted in (name, venue(name), *meta.get("metadata", {}).get("connectors", [])):
            return meta
    raise ToolError(f"No skill for {asked!r}. Call get_skill() with no name for the list.")


def catalogue() -> str:
    lines = []
    for name, meta in skills().items():
        connectors = ", ".join(meta.get("metadata", {}).get("connectors", []))
        lines.append(f"- {venue(name)} ({name}; connectors: {connectors}): {meta['description']}")
    return "\n".join(lines)


server = MCPServer(
    "hummingbot-skills",
    instructions=(
        "Each venue Hummingbot trades on has a skill: what its connector supports, its limits, sample controllers "
        "and how to run them. Before you answer or act on a Hummingbot request that names a venue or one of its "
        "connectors, call get_skill with that name and follow what it returns. Venues with a skill: "
        + ", ".join(venue(name) for name in skills())
        + "."
    ),
)


@server.tool(
    description=(
        "Read the Hummingbot skill for a venue. Call it first, before answering or acting, whenever a request names "
        "a venue or connector that has one. `name` is the venue (meteora), a connector (meteora_clmm) or the skill's "
        "name; with no `name` it lists every skill. It returns the skill's SKILL.md and a list of its other files; "
        "pass `file` (a path from that list) to read one of them. Venues with a skill: "
        + ", ".join(venue(name) for name in skills())
        + "."
    )
)
def get_skill(name: Optional[str] = None, file: str = "SKILL.md") -> str:
    if name is None:
        return "Hummingbot skills, by venue:\n" + catalogue()
    meta = find(name)
    folder: Path = meta["folder"]
    target = (folder / file).resolve()
    if not target.is_relative_to(folder) or not target.is_file():
        raise ToolError(f"{file!r} is not a file of the {meta['name']} skill: call get_skill({name!r}) for its files")
    text = target.read_text()
    if file != "SKILL.md":
        return text
    files = sorted(
        str(path.relative_to(folder))
        for path in folder.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.name != "SKILL.md"
    )
    return (
        f"{text}\n\n---\nThis skill is at {folder}. Read its other files with get_skill({name!r}, file=...) or "
        "straight from disk:\n" + "\n".join(f"- {f}" for f in files) + "\n\nIf your agent loads skills from a "
        "folder of its own, copying this folder there makes the skill load without this tool."
    )


if __name__ == "__main__":
    server.run()
