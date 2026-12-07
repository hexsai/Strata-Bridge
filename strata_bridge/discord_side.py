# Strata Bridge, by Hex (github.com/hexsai), for Strata.
# Apache License 2.0: keep LICENSE and NOTICE with any copy that uses this code. See LEGAL.md.
"""The Discord bot half: hears messages in the allowed places and does what the AIs ask."""
from __future__ import annotations

import logging

import discord

from .bridge import Bridge, Place
from .config import Settings
from .store import Message
from .text import readable

log = logging.getLogger("strata_bridge.discord")


def _names(message: discord.Message) -> dict[str, str]:
    return {str(u.id): getattr(u, "display_name", u.name) for u in message.mentions}


class Gateway(discord.Client):
    def __init__(self, settings: Settings):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.dm_messages = True
        intents.message_content = True      # turn on "Message Content Intent" in the Developer Portal
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.settings = settings
        self.bridge: Bridge | None = None

    @property
    def connected(self) -> bool:
        return self.is_ready() and not self.is_closed()

    # ---- where the AIs may go --------------------------------------------------- #

    def _channel_place(self, channel) -> Place | None:
        if isinstance(channel, discord.Thread):
            if channel.parent_id not in self.settings.channels:
                return None
            return Place(str(channel.id), f"#{channel.parent.name if channel.parent else '?'} › {channel.name}",
                         "thread", channel.guild.name)
        if getattr(channel, "id", None) in self.settings.channels and hasattr(channel, "send"):
            return Place(str(channel.id), f"#{channel.name}", "channel", channel.guild.name)
        return None

    def places(self) -> list[Place]:
        out = []
        for cid in sorted(self.settings.channels):
            channel = self.get_channel(cid)
            place = self._channel_place(channel) if channel else None
            if place:
                out.append(place)
                for t in getattr(channel, "threads", []):
                    if not t.archived:
                        out.append(self._channel_place(t))
        for uid in sorted(self.settings.people):
            user = self.get_user(uid)
            out.append(Place(f"dm:{uid}", f"DM with {user.display_name if user else uid}", "dm"))
        return out

    def allowed(self, place_id: str) -> Place | None:
        if place_id.startswith("dm:"):
            uid = place_id[3:]
            if uid.isdigit() and int(uid) in self.settings.people:
                user = self.get_user(int(uid))
                return Place(place_id, f"DM with {user.display_name if user else uid}", "dm")
            return None
        if not place_id.isdigit():
            return None
        channel = self.get_channel(int(place_id))
        return self._channel_place(channel) if channel else None

    async def _target(self, place: Place):
        if place.kind == "dm":
            user = self.get_user(int(place.id[3:])) or await self.fetch_user(int(place.id[3:]))
            return user.dm_channel or await user.create_dm()
        return self.get_channel(int(place.id))

    # ---- doing things ------------------------------------------------------------ #

    def _record(self, m: discord.Message, place: Place) -> Message:
        to_bot = place.kind == "dm" or (self.user is not None and self.user in m.mentions)
        reply_to = None
        if m.reference and m.reference.message_id:
            reply_to = str(m.reference.message_id)
            ref = m.reference.resolved
            if isinstance(ref, discord.Message) and self.user and ref.author.id == self.user.id:
                to_bot = True
        text = readable(m.content, _names(m))
        if m.stickers:
            text += "".join(f" [sticker: {s.name}]" for s in m.stickers)
        return Message(id=str(m.id), channel_id=place.id, channel=place.name, author_id=str(m.author.id),
                       author=m.author.display_name, content=text, created_at=int(m.created_at.timestamp()),
                       to_bot=to_bot, reply_to=reply_to, attachments=tuple(a.url for a in m.attachments))

    async def read(self, place: Place, limit: int, before: str | None) -> list[Message]:
        channel = await self._target(place)
        kwargs = {"limit": limit}
        if before and str(before).isdigit():
            kwargs["before"] = discord.Object(id=int(before))
        found = [self._record(m, place) async for m in channel.history(**kwargs)]
        return list(reversed(found))

    async def send(self, place: Place, pieces: list[str], reply_to: str | None) -> list[str]:
        channel = await self._target(place)
        ids = []
        for i, piece in enumerate(pieces):
            ref = None
            if i == 0 and reply_to and reply_to.isdigit():
                ref = discord.MessageReference(message_id=int(reply_to), channel_id=channel.id,
                                               fail_if_not_exists=False)
            sent = await channel.send(piece, reference=ref,
                                      allowed_mentions=discord.AllowedMentions(replied_user=True, everyone=False,
                                                                               roles=False, users=False))
            ids.append(str(sent.id))
            if place.kind == "dm":
                self._keep_own(sent, place)
        return ids

    def _keep_own(self, m: discord.Message, place: Place) -> None:
        """Saves one of the bot's own DM messages, so the DM's history shows both sides. Never news."""
        if self.bridge is None:
            return
        record = self._record(m, place)
        record.to_bot = False
        self.bridge.store.add_message(record)       # INSERT OR IGNORE: the gateway echo can't double it

    async def react(self, place: Place, message_id: str, emoji: str) -> None:
        channel = await self._target(place)
        await channel.get_partial_message(int(message_id)).add_reaction(emoji)

    # ---- hearing things -------------------------------------------------------- #

    async def on_ready(self) -> None:
        if self.bridge is not None and self.user is not None:
            self.bridge.store.me = str(self.user.id)
        log.info("On Discord as %s. %d places open to the AIs.", self.user, len(self.places()))
        missing = [c for c in self.settings.channels if self.get_channel(c) is None]
        if missing:
            log.warning("Can't see channels %s: is the bot in that server, with View Channel?", missing)

    async def on_message(self, m: discord.Message) -> None:
        if self.bridge is None:
            return
        if self.user and m.author.id == self.user.id:
            # Keep the bot's own DM replies, so a DM's history shows both sides. They aren't news.
            them = getattr(m.channel, "recipient", None)
            if isinstance(m.channel, discord.DMChannel) and them is not None and them.id in self.settings.people:
                self._keep_own(m, Place(f"dm:{them.id}", f"DM with {them.display_name}", "dm"))
            return
        if isinstance(m.channel, discord.DMChannel):
            if m.author.id not in self.settings.people:
                return
            place = Place(f"dm:{m.author.id}", f"DM with {m.author.display_name}", "dm")
        else:
            place = self._channel_place(m.channel)
            if place is None:
                return
        self.bridge.heard(self._record(m, place))

    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if self.bridge is not None and before.content != after.content:
            self.bridge.store.edit_message(str(after.id), readable(after.content, _names(after)))
