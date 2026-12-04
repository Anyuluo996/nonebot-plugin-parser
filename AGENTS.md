# AGENTS.md

- 用 `uv` 作为命令入口（`uv run pytest` / `uv run ruff`）。
- Python 3.10+；ruff 行宽 120；测试用 pytest（asyncio_mode=auto 已在 pyproject 配置）。
- 单元测试放 `tests/others/`，网络相关解析测试放 `tests/parsers/`。
