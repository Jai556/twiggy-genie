"""Bridge exposing the exact 8 FastMCP tools to Genie's LLM loop (M4).

Because Genie calls the exact same `FastMCP` instance (`mcp.list_tools()` and
`mcp.call_tool(...)`) with the exact same `_current_mcp_user` `ContextVar`:
1. Tool names, descriptions, input schemas, and Pydantic output validation are 100%
   identical to what Claude Desktop, Cursor, MCP Inspector, and evals see at `/mcp`.
2. Zero loopback HTTP self-deadlock on single-worker hosting.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from mcp.server.fastmcp.exceptions import ToolError

from app.auth.dependencies import AuthenticatedUser
from app.mcp_server.server import _current_mcp_user, mcp

logger = logging.getLogger(__name__)


async def get_openai_tool_schemas() -> list[dict[str, Any]]:
    """Convert FastMCP's live tool definitions into OpenAI function-calling schema format."""
    tools = await mcp.list_tools()
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description or "",
                "parameters": tool.inputSchema,
            },
        }
        for tool in tools
    ]


async def call_mcp_tool_as_user(
    user: AuthenticatedUser,
    tool_name: str,
    arguments: dict[str, Any],
) -> tuple[bool, dict[str, Any] | str]:
    """Invoke a FastMCP tool under `user`'s isolated ContextVar.

    Returns `(is_error, structured_dict_or_error_text)`.
    """
    ctx_token = _current_mcp_user.set(user)
    try:
        raw_result = await mcp.call_tool(tool_name, arguments)
    except ToolError as exc:
        return True, str(exc)
    except Exception:
        logger.exception("Unexpected error invoking MCP tool=%s", tool_name)
        return True, "[SERVICE_UNAVAILABLE] Unable to complete this request right now. Please try again or contact Twiggy Support."
    finally:
        _current_mcp_user.reset(ctx_token)

    # FastMCP may return either `(content_blocks, structured_dict)` or a list of content blocks
    # depending on whether the tool declared a typed output schema.
    if isinstance(raw_result, tuple) and len(raw_result) == 2:
        content_blocks, structured = raw_result
        if isinstance(structured, dict):
            return False, structured
        # Fallback to text blocks if structured dict is absent.
        text = " ".join(getattr(b, "text", str(b)) for b in content_blocks)
        try:
            return False, json.loads(text)
        except json.JSONDecodeError:
            return False, text

    if isinstance(raw_result, list):
        text = " ".join(getattr(b, "text", str(b)) for b in raw_result)
        try:
            return False, json.loads(text)
        except json.JSONDecodeError:
            return False, text

    if hasattr(raw_result, "structuredContent") and getattr(raw_result, "structuredContent"):
        return bool(getattr(raw_result, "isError", False)), raw_result.structuredContent

    text = str(raw_result)
    return False, text
