# Agent instructions

## Venue skills

Each venue Hummingbot trades on can have a skill in `skills/<name>/`: what its
connector supports, its limits, sample controllers and how to run them.

Before you answer or act on a request that names a venue or one of its connectors,
check `skills/` for a matching folder and read its `SKILL.md` first, then follow it.
For example, a request about Meteora, DLMM, DAMM v2, `meteora_clmm` or `meteora_amm`
is covered by `skills/hummingbot-meteora/SKILL.md`.

When a skill and the code disagree, the code wins: say so, and note that the skill
needs an update.

An agent with no access to this folder can get the same skills from the MCP server
in `skills/mcp_server.py` (`get_skill`).
