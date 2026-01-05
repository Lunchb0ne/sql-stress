# Agent Instructions

This codebase uses `uv` for ALL management commands.

Always perform these checks after making code changes in this repository:

1. Run `uv run pyright src/sql_stress` to type-check the project.
2. Run `uv format` to format the code. You don't have to use `ruff`

Run both commands from the repository root (`pg-compose`). Document any failures in your response to the user.
