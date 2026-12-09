"""Registration helper for tools that work on both GitHub repos and local clones."""

import inspect
from collections.abc import Callable
from typing import Any, TypeVar

from fastmcp import FastMCP
from fastmcp.tools import Tool
from fastmcp.tools.tool_transform import ArgTransform

from github_mcp.context import AppContext
from github_mcp.tools import REMOTE_READ_ONLY

F = TypeVar("F", bound=Callable[..., Any])

_LOCAL_PHRASE = " (GitHub repo via owner+repo, or local_path)"


def hybrid_tool(mcp: FastMCP, ctx: AppContext, *, tags: set[str]) -> Callable[[F], F]:
    """Register a tool taking ``owner``/``repo`` or ``local_path``.

    When local filesystem access is disabled (hosted multi-user deployments), the
    ``local_path`` argument is removed from the tool's schema entirely, so agents are
    never offered it, and passing it anyway is rejected.
    """

    def decorator(fn: F) -> F:
        tool: Tool = Tool.from_function(fn, annotations=REMOTE_READ_ONLY, tags=tags)
        if not ctx.local_enabled:
            doc = inspect.cleandoc(fn.__doc__ or "").replace(
                _LOCAL_PHRASE, " in a GitHub repository"
            )
            tool = Tool.from_tool(
                tool,
                description=doc,
                transform_args={"local_path": ArgTransform(hide=True)},
            )
        mcp.add_tool(tool)
        return fn

    return decorator
