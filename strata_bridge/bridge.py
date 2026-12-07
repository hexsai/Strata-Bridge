# Strata Bridge, by Hex (github.com/hexsai), for Strata.
# Apache License 2.0: keep LICENSE and NOTICE with any copy that uses this code. See LEGAL.md.
"""What the AIs can do. Every call says which AI is asking, so the bridge can keep
each one to its limits and label what it did. Discord itself sits behind `Discord`,
so all of this can be tested without a bot."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Protocol

from .config import Settings
from .store import Message, Store, clean_tags
from .text import split_message


class BridgeError(Exception):
    """Something the AI should be told in plain words."""


@dataclass
class Place:
    id: str
    name: str
    kind: str          # "channel", "thread" or "dm"
    server: str = ""

    def public(self) -> dict:
        out = {"id": self.id, "name": self.name, "kind": self.kind}
        if self.server:
            out["server"] = self.server
        return out


class Discord(Protocol):
    connected: bool

    def places(self) -> list[Place]: ...
    def allowed(self, place_id: str) -> Place | None: ...
    async def read(self, place: Place, limit: int, before: str | None) -> list[Message]: ...
    async def send(self, place: Place, pieces: list[str], reply_to: str | None) -> list[str]: ...
    async def react(self, place: Place, message_id: str, emoji: str) -> None: ...


MAX_TEXT = 8000          # one send can become a few Discord messages, not dozens
MAX_NOTE = 4000


class Bridge:
    def __init__(self, settings: Settings, store: Store, discord: Discord | None = None):
        self.settings = settings
        self.store = store
        self.discord = discord
        self._news = asyncio.Event()

    # ---- called by the Discord side ------------------------------------------- #

    def heard(self, message: Message) -> None:
        if self.store.add_message(message):
            old, self._news = self._news, asyncio.Event()
            old.set()

    # ---- helpers ---------------------------------------------------------------- #

    def _need_discord(self) -> Discord:
        if self.discord is None or not self.discord.connected:
            raise BridgeError("The bridge isn't connected to Discord right now. Try again in a minute.")
        return self.discord

    def _place(self, place_id: str) -> Place:
        place = self._need_discord().allowed(str(place_id).strip())
        if place is None:
            raise BridgeError(f"You can't use {place_id!r}. Call discord_places to see where you can read and post.")
        return place

    def _may_see(self, m: Message) -> bool | None:
        """Is the place this message came from still on the list? None if that can't be checked right now."""
        if m.channel_id.startswith("dm:"):
            uid = m.channel_id[3:]
            return uid.isdigit() and int(uid) in self.settings.people
        if m.channel_id.isdigit() and int(m.channel_id) in self.settings.channels:
            return True
        d = self.discord
        if d is None or not d.connected:
            return None         # a thread: only Discord knows its parent channel
        return d.allowed(m.channel_id) is not None

    # ---- tools ------------------------------------------------------------------ #

    def status(self, who: str) -> dict:
        d = self.discord
        sent = self.store.count_actions(who, "send", int(time.time()) - 3600)
        return {
            "you_are": who,
            "discord_connected": bool(d and d.connected),
            "places": [p.public() for p in d.places()] if d and d.connected else [],
            "unread_for_you": self.store.count_unread(who),
            "letters_waiting": self.store.letters_waiting(who),
            "sends_left_this_hour": max(0, self.settings.sends_per_hour - sent),
            "other_ais": [c.name for c in self.settings.clients if c.name != who],
        }

    def places(self, who: str) -> list[dict]:
        return [p.public() for p in self._need_discord().places()]

    async def read(self, who: str, place_id: str, limit: int = 20, before: str | None = None) -> list[dict]:
        place = self._place(place_id)
        limit = max(1, min(int(limit), 100))
        if place.kind == "dm":
            messages = self.store.dm_history(place.id.removeprefix("dm:"), limit,
                                             str(before) if before and str(before).isdigit() else None)
        else:
            messages = await self._need_discord().read(place, limit, before)
        self.store.log(who, "read", place.id)
        return [m.public() for m in messages]

    async def send(self, who: str, place_id: str, text: str, reply_to: str | None = None) -> dict:
        text = (text or "").strip()
        if not text:
            raise BridgeError("There's nothing to send.")
        if len(text) > MAX_TEXT:
            raise BridgeError(f"That's {len(text)} characters. Keep one send under {MAX_TEXT}.")
        place = self._place(place_id)
        hour_ago = int(time.time()) - 3600
        if self.store.count_actions(who, "send", hour_ago) >= self.settings.sends_per_hour:
            raise BridgeError(f"You've reached {self.settings.sends_per_hour} sends this hour. Wait a while.")
        footer = f"-# 🌉 sent by {who} · Strata Bridge" if self.settings.sign_messages else ""
        pieces = split_message(text, footer=footer)
        ids = await self._need_discord().send(place, pieces, str(reply_to) if reply_to else None)
        self.store.log(who, "send", f"{place.id} {','.join(ids)}")
        return {"sent": True, "place": place.public(), "message_ids": ids}

    async def react(self, who: str, place_id: str, message_id: str, emoji: str) -> dict:
        place = self._place(place_id)
        emoji = (emoji or "").strip()
        if not emoji or len(emoji) > 64:
            raise BridgeError("Give one emoji, like 👍 or a custom one like <:name:123>.")
        await self._need_discord().react(place, str(message_id), emoji)
        self.store.log(who, "react", f"{place.id} {message_id} {emoji}")
        return {"reacted": True}

    async def inbox(self, who: str, wait_seconds: int = 0, everything: bool = False, limit: int = 30) -> dict:
        """New messages since this AI last checked. Can wait for one to arrive."""
        wait = max(0, min(int(wait_seconds), self.settings.max_wait_seconds))
        deadline = time.monotonic() + wait
        limit = max(1, min(int(limit), 100))
        while True:
            news = self._news
            found, more = self.store.unread(who, everything=everything, limit=limit)
            # Places can be taken off the list after their messages were saved, so check each one now.
            messages, upto, held = [], None, False
            for n, m in enumerate(found):
                ok = self._may_see(m)
                if ok is None:          # can't tell until Discord is back: leave it, and what follows, unread
                    more += len(found) - n
                    held = True
                    break
                if ok:
                    messages.append(m)
                upto = m.seq
            if upto is not None:
                self.store.mark_read(who, upto)
            if messages or held:
                break
            if found:                   # only hidden ones: look again straight away
                continue
            left = deadline - time.monotonic()
            if left <= 0:
                break
            try:
                await asyncio.wait_for(news.wait(), timeout=left)
            except asyncio.TimeoutError:
                pass
        self.store.log(who, "inbox", str(len(messages)))
        return {"messages": [m.public() for m in messages], "more_waiting": more,
                "note": "" if messages else "Nothing new."}

    # ---- shared memory between AIs ------------------------------------------- #

    def remember(self, who: str, text: str, tags=None) -> dict:
        text = (text or "").strip()
        if not text:
            raise BridgeError("There's nothing to remember.")
        if len(text) > MAX_NOTE:
            raise BridgeError(f"Keep a note under {MAX_NOTE} characters. Split it into a few.")
        note_id = self.store.save_note(who, text, tags)
        self.store.log(who, "remember", str(note_id))
        return {"saved": True, "id": note_id, "tags": list(clean_tags(tags))}

    def recall(self, who: str, query: str = "", limit: int = 10, by: str | None = None, tag: str | None = None) -> dict:
        limit = max(1, min(int(limit), 50))
        notes = (self.store.search_notes(query, limit, by) if query.strip()
                 else self.store.recent_notes(limit, by, tag))
        return {"notes": [n.public() for n in notes]}

    def forget(self, who: str, note_id: int) -> dict:
        if not self.store.forget_note(int(note_id), who):
            raise BridgeError("You can only forget notes you saved yourself.")
        self.store.log(who, "forget", str(note_id))
        return {"forgotten": True}

    def write_letter(self, who: str, to: str, text: str) -> dict:
        to = (to or "").strip().lower()
        names = [c.name for c in self.settings.clients]
        if to != "all" and to not in names:
            raise BridgeError(f"There's no AI called {to!r}. Pick one of: {', '.join(names + ['all'])}.")
        if to == who:
            raise BridgeError("That's you. Use remember for notes to yourself.")
        text = (text or "").strip()
        if not text or len(text) > MAX_NOTE:
            raise BridgeError(f"A letter needs text, up to {MAX_NOTE} characters.")
        note_id = self.store.save_note(who, text, to=to)
        self.store.log(who, "letter", f"{to} {note_id}")
        return {"sent": True, "to": to, "id": note_id}

    def read_letters(self, who: str) -> dict:
        letters = self.store.take_letters(who)
        return {"letters": [n.public() for n in letters]}
