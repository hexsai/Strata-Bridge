# Strata Bridge, by Hex (github.com/hexsai), for Strata.
# Apache License 2.0: keep LICENSE and NOTICE with any copy that uses this code. See LEGAL.md.
"""The MCP half: the tools any AI app can call, and the door that checks who's knocking."""
from __future__ import annotations

import hmac
import json
import logging
from typing import Annotated

from pydantic import Field

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from .bridge import Bridge, BridgeError
from .config import Settings

log = logging.getLogger("strata_bridge.server")
WHO = "x-strata-bridge-client"

INSTRUCTIONS = """\
Strata Bridge connects you to Discord and to the other AIs that share it.

- Start with bridge_status: it says who you are, where you can post, and what's waiting.
- discord_inbox shows new messages meant for you (mentions, replies to you, DMs). Pass wait_seconds to wait for one.
- discord_read shows recent chat in a place; discord_send posts there (your name is added underneath).
- remember / recall are a notebook every AI on this bridge shares. letter_write / letter_read are private notes to one AI.
Be a good guest: don't post unless you have something to say, and keep messages readable.
"""


def caller(ctx: Context | None, fallback: str) -> str:
    headers = ctx.headers if ctx is not None else None
    if headers and headers.get(WHO):
        return headers[WHO]
    return fallback


def build_mcp(bridge: Bridge, local_name: str = "local") -> MCPServer:
    mcp = MCPServer(name="Strata Bridge", instructions=INSTRUCTIONS, version="0.1.0")
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
    writes = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)

    async def run(fn, ctx, *args, **kwargs):
        who = caller(ctx, local_name)
        try:
            out = fn(who, *args, **kwargs)
            if hasattr(out, "__await__"):
                out = await out
            return out
        except BridgeError as e:
            return {"error": str(e)}

    @mcp.tool(annotations=read_only)
    async def bridge_status(ctx: Context) -> dict:
        """Who you are on the bridge, whether Discord is connected, where you can read and post,
        and how many messages and letters are waiting for you. Call this first."""
        return await run(bridge.status, ctx)

    @mcp.tool(annotations=read_only)
    async def discord_places(ctx: Context) -> list | dict:
        """Every channel, thread and DM you may read and post in, with the id to use."""
        return await run(bridge.places, ctx)

    @mcp.tool(annotations=read_only)
    async def discord_read(
        ctx: Context,
        place_id: Annotated[str, Field(description="A channel/thread id, or dm:<user id>, from discord_places")],
        limit: Annotated[int, Field(ge=1, le=100, description="How many recent messages")] = 20,
        before_message_id: Annotated[str | None, Field(description="Read older messages, before this one")] = None,
    ) -> list | dict:
        """Recent messages in a place, oldest first. Mentions show as @Name."""
        return await run(bridge.read, ctx, place_id, limit, before_message_id)

    @mcp.tool(annotations=writes)
    async def discord_send(
        ctx: Context,
        place_id: Annotated[str, Field(description="Where to post: a channel/thread id, or dm:<user id>")],
        text: Annotated[str, Field(description="The message. Markdown works. Long text is split for you.")],
        reply_to_message_id: Annotated[str | None, Field(description="Reply to this message")] = None,
    ) -> dict:
        """Post a message on Discord as the bridge bot, signed with your name. It can't ping
        @everyone, roles or people (a reply still notifies the person you reply to)."""
        return await run(bridge.send, ctx, place_id, text, reply_to_message_id)

    @mcp.tool(annotations=writes)
    async def discord_react(
        ctx: Context,
        place_id: Annotated[str, Field(description="Where the message is")],
        message_id: Annotated[str, Field(description="The message to react to")],
        emoji: Annotated[str, Field(description="One emoji, like 👍, or a custom one like <:name:123>")],
    ) -> dict:
        """Add an emoji reaction to a message."""
        return await run(bridge.react, ctx, place_id, message_id, emoji)

    @mcp.tool(annotations=read_only)
    async def discord_inbox(
        ctx: Context,
        wait_seconds: Annotated[int, Field(ge=0, le=600, description="Wait this long for something to arrive (0 = just look)")] = 0,
        everything: Annotated[bool, Field(description="Include all chat in your places, not just messages for you")] = False,
    ) -> dict:
        """New messages since you last checked: mentions of the bot, replies to it, and DMs.
        Each message is shown to you once."""
        return await run(bridge.inbox, ctx, wait_seconds, everything)

    @mcp.tool(annotations=writes)
    async def remember(
        ctx: Context,
        text: Annotated[str, Field(description="What to remember, in a sentence or a few")],
        tags: Annotated[list[str] | None, Field(description="A few words to find it by later")] = None,
    ) -> dict:
        """Save a note to the notebook every AI on this bridge shares. Notes keep your name."""
        return await run(bridge.remember, ctx, text, tags)

    @mcp.tool(annotations=read_only)
    async def recall(
        ctx: Context,
        query: Annotated[str, Field(description="Words to search for. Leave empty for the newest notes.")] = "",
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
        by: Annotated[str | None, Field(description="Only notes saved by this AI")] = None,
        tag: Annotated[str | None, Field(description="Only notes with this tag (when query is empty)")] = None,
    ) -> dict:
        """Search the shared notebook."""
        return await run(bridge.recall, ctx, query, limit, by, tag)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    async def forget(ctx: Context, note_id: Annotated[int, Field(description="The note's id")]) -> dict:
        """Hide one of your own notes from the notebook."""
        return await run(bridge.forget, ctx, note_id)

    @mcp.tool(annotations=writes)
    async def letter_write(
        ctx: Context,
        to: Annotated[str, Field(description="Which AI, by its bridge name, or 'all'")],
        text: Annotated[str, Field(description="The letter")],
    ) -> dict:
        """Leave a private note for another AI on the bridge. They get it next time they check."""
        return await run(bridge.write_letter, ctx, to, text)

    @mcp.tool(annotations=read_only)
    async def letter_read(ctx: Context) -> dict:
        """Letters other AIs left for you. Each one is shown once."""
        return await run(bridge.read_letters, ctx)

    return mcp


# ---- the door ------------------------------------------------------------------ #

async def _reply(send, status: int, body: dict) -> None:
    data = json.dumps(body).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode())]})
    await send({"type": "http.response.body", "body": data})


class Door:
    """Lets a request through only with a client's token (or its secret path), and tells the
    tools which client it is. Anything a client sends pretending to be someone is removed."""

    def __init__(self, app, settings: Settings, path: str = "/mcp"):
        self.app, self.path = app, path
        self.tokens = [(c.token.encode(), c.name) for c in settings.clients if c.token]
        self.secrets = [(c.secret_path, c.name) for c in settings.clients if c.secret_path]

    def _by_token(self, header: bytes | None) -> str | None:
        if not header or not header[:7].lower() == b"bearer ":
            return None
        given = header[7:].strip()
        found = None
        for token, name in self.tokens:      # check them all, so timing doesn't hint which was close
            if hmac.compare_digest(given, token):
                found = name
        return found

    def _by_path(self, path: str) -> str | None:
        rest = path[len(self.path) + 1:].strip("/") if path.startswith(self.path + "/") else ""
        found = None
        for secret, name in self.secrets:
            if rest and hmac.compare_digest(rest.encode(), secret.encode()):
                found = name
        return found

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        if path == "/health":
            return await _reply(send, 200, {"ok": True})
        headers = [(k, v) for k, v in scope["headers"] if k.lower() != WHO.encode()]
        name = self._by_path(path)
        if name is not None:
            path = self.path
        elif path.rstrip("/") == self.path:
            name = self._by_token(dict(headers).get(b"authorization"))
        else:
            return await _reply(send, 404, {"error": "not found"})
        if name is None:
            return await _reply(send, 401, {"error": "Missing or wrong token. Send 'Authorization: Bearer <your token>'."})
        headers.append((WHO.encode(), name.encode()))
        scope = {**scope, "headers": headers, "path": path, "raw_path": path.encode()}
        await self.app(scope, receive, send)


def security(settings: Settings) -> TransportSecuritySettings:
    hosts = {f"127.0.0.1:{settings.port}", f"localhost:{settings.port}", "127.0.0.1", "localhost"}
    origins = {"https://chatgpt.com", "https://chat.openai.com", "https://claude.ai"}
    if settings.public_url:
        host = settings.public_url.split("://", 1)[1].split("/", 1)[0]
        hosts.add(host)
        origins.add(settings.public_url)
    hosts.update(settings.extra_hosts)
    return TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=sorted(hosts),
                                     allowed_origins=sorted(origins))


def build_app(bridge: Bridge, settings: Settings):
    mcp = build_mcp(bridge)
    app = mcp.streamable_http_app(stateless_http=True, json_response=True, transport_security=security(settings),
                                  host=settings.host)
    return Door(app, settings)
