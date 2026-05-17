from __future__ import annotations

import asyncio
import json
import shlex
import sys
from pathlib import Path
from typing import Any


async def run_cmd(*args: str, cwd: Path) -> str:
    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise AssertionError((stderr or stdout).decode("utf-8", errors="replace"))
    return stdout.decode("utf-8", errors="replace")


async def init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    await run_cmd("git", "init", "-b", "main", cwd=path)
    (path / "README.md").write_text("initial\n")
    await run_cmd("git", "add", "README.md", cwd=path)
    await run_cmd(
        "git",
        "-c",
        "user.name=Test User",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-m",
        "initial",
        cwd=path,
    )


def python_json_command(payload: dict[str, Any]) -> str:
    code = f"import json; print({json.dumps(json.dumps(payload))})"
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"
