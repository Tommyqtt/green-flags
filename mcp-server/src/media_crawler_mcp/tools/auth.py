"""Authentication lifecycle tools for browser-backed platforms."""

from __future__ import annotations

from fastmcp import FastMCP

from media_crawler_mcp.adapters.mediacrawler_adapter import get_adapter


def register_auth_tools(mcp: FastMCP) -> None:
    @mcp.tool()
    async def check_auth(platform: str, active: bool = True) -> dict:
        """Check one platform's login state.

        An active check launches the saved browser profile and asks the platform
        whether the current session is authenticated. It never opens a QR prompt.
        """
        return await get_adapter().check_auth(platform, active=active)

    @mcp.tool()
    async def login_qrcode(platform: str) -> dict:
        """Open a visible QR login flow and validate the resulting session."""
        return await get_adapter().login_qrcode(platform)
