# Strata Bridge, by Hex (github.com/hexsai), for Strata.
# Apache License 2.0: keep LICENSE and NOTICE with any copy that uses this code. See LEGAL.md.
import asyncio
import json
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest

from strata_bridge.bridge import Bridge, BridgeError, Place
from strata_bridge.config import ConfigError, load
from strata_bridge.server import WHO, Door, build_app
from strata_bridge.store import FILE_TAG, Message, Store, search_terms
from strata_bridge.text import split_message

T1, T2, P1 = "a" * 30, "b" * 30, "c" * 30
CHAN, THREAD, PERSON = 1111111111111111111, 2222222222222222222, 3333333333333333333


def run(coro):
    return asyncio.run(coro)


def write_config(tmp_path: Path, extra: str = "") -> Path:
    cfg = tmp_path / "bridge.toml"
    cfg.write_text(f"""
database = "test.db"
[discord]
channels = [{CHAN}]
people = [{PERSON}]
[server]
public_url = "https://bridge.example.com"
[limits]
sends_per_hour = 3
max_wait_seconds = 5
[[clients]]
name = "claude"
token_env = "TOK_CLAUDE"
[[clients]]
name = "codex"
token_env = "TOK_CODEX"
[[clients]]
name = "gpt"
secret_path_env = "PATH_GPT"
{extra}
""")
    (tmp_path / ".env").write_text(f"TOK_CLAUDE={T1}\nTOK_CODEX='{T2}'\nPATH_GPT={P1}\nDISCORD_TOKEN=x\n")
    return cfg


@pytest.fixture
def settings(tmp_path):
    return load(write_config(tmp_path))


class FakeDiscord:
    connected = True

    def __init__(self):
        self.sent = []
        self.reactions = []
        self.history = []

    def places(self):
        return [Place(str(CHAN), "#general", "channel", "Home"), Place(f"dm:{PERSON}", "DM with Robin", "dm")]

    def allowed(self, place_id):
        return next((p for p in self.places() if p.id == place_id), None)

    async def read(self, place, limit, before):
        return self.history[-limit:]

    async def send(self, place, pieces, reply_to):
        self.sent.append((place.id, pieces, reply_to))
        return [str(9000 + i) for i in range(len(pieces))]

    async def react(self, place, message_id, emoji):
        self.reactions.append((place.id, message_id, emoji))


def msg(i, to_bot=True, channel=str(CHAN), text=None):
    return Message(id=str(5000 + i), channel_id=channel, channel="#general", author_id=str(PERSON),
                   author="Robin", content=text or f"hello {i}", created_at=int(time.time()), to_bot=to_bot)


@pytest.fixture
def bridge(settings):
    store = Store(settings.database)
    b = Bridge(settings, store, FakeDiscord())
    yield b
    store.close()


# ---- settings ------------------------------------------------------------------- #

def test_settings_load(settings):
    assert [c.name for c in settings.clients] == ["claude", "codex", "gpt"]
    assert settings.client("codex").token == T2 and settings.client("gpt").secret_path == P1
    assert settings.channels == {CHAN} and settings.people == {PERSON} and settings.port == 6865


def test_settings_problems(tmp_path):
    cfg = tmp_path / "bridge.toml"
    cfg.write_text("""
[discord]
channels = [123, "abc"]
[server]
public_url = "http://insecure"
[[clients]]
name = "Bad Name!"
token_env = "X"
[[clients]]
name = "weak"
token_env = "WEAK"
[[clients]]
name = "none"
""")
    (tmp_path / ".env").write_text("WEAK=short\n")
    with pytest.raises(ConfigError) as e:
        load(cfg)
    text = "\n".join(e.value.problems)
    for bit in ("too short to be a Discord ID", "isn't a Discord ID", "https://", "Bad Name", "too short. Use 24",
                "set `token_env`"):
        assert bit in text, bit


def test_shared_secrets_refused(tmp_path):
    cfg = write_config(tmp_path)
    (tmp_path / ".env").write_text(f"TOK_CLAUDE={T1}\nTOK_CODEX={T1}\nPATH_GPT={P1}\n")
    with pytest.raises(ConfigError, match="share a token"):
        load(cfg)


# ---- splitting long messages --------------------------------------------------- #

def test_split_short_and_footer():
    assert split_message("hi", footer="-# by claude") == ["hi\n-# by claude"]
    assert split_message("   ") == []


def test_split_long_text_on_paragraphs():
    text = "\n\n".join(f"Paragraph {i} " + "word " * 80 for i in range(12))
    pieces = split_message(text, footer="-# by claude")
    assert len(pieces) > 1 and all(len(p) <= 2000 for p in pieces)
    assert all(p.split("\n")[0].startswith("Paragraph") for p in pieces)
    assert pieces[-1].endswith("-# by claude")


def test_split_keeps_code_blocks_whole():
    code = "```python\n" + "\n".join(f"print({i})  # a line of code here" for i in range(150)) + "\n```"
    pieces = split_message("Here you go:\n" + code)
    assert len(pieces) > 1
    for p in pieces:
        assert p.count("```") % 2 == 0, p[:80]
    assert pieces[1].startswith("```python")


def test_split_no_spaces_at_all():
    pieces = split_message("x" * 4500)
    assert all(len(p) <= 2000 for p in pieces) and "".join(pieces) == "x" * 4500


# ---- the store ----------------------------------------------------------------- #

def test_database_is_marked(settings):
    s = Store(settings.database)
    assert s.db.execute("PRAGMA application_id").fetchone()[0] == FILE_TAG
    s.close()


def test_search_terms():
    assert search_terms("Robin's cat") == '"robin\'s" "cat"*'
    assert search_terms("!!!") is None


def test_notes_search_and_forget(bridge):
    bridge.remember("claude", "Robin's cat is called Pickle", ["robin", "pets"])
    bridge.remember("codex", "Deploys go through the staging server first", "deploy")
    found = bridge.recall("gpt", "pick")["notes"]
    assert [n["text"] for n in found] == ["Robin's cat is called Pickle"] and found[0]["by"] == "claude"
    assert bridge.recall("gpt", "", tag="deploy")["notes"][0]["by"] == "codex"
    assert bridge.recall("gpt", "", by="claude")["notes"][0]["tags"] == ["robin", "pets"]
    note_id = found[0]["id"]
    with pytest.raises(BridgeError):
        bridge.forget("codex", note_id)            # not theirs
    assert bridge.forget("claude", note_id)["forgotten"]
    assert bridge.recall("gpt", "pickle")["notes"] == []


def test_letters(bridge):
    bridge.write_letter("claude", "codex", "Can you check the build?")
    bridge.write_letter("gpt", "all", "Hi everyone")
    with pytest.raises(BridgeError):
        bridge.write_letter("claude", "nobody", "x")
    with pytest.raises(BridgeError):
        bridge.write_letter("claude", "claude", "x")
    assert bridge.status("codex")["letters_waiting"] == 2
    got = bridge.read_letters("codex")["letters"]
    assert [(l["by"], l["text"]) for l in got] == [("claude", "Can you check the build?"), ("gpt", "Hi everyone")]
    assert bridge.read_letters("codex")["letters"] == []          # once each
    assert [l["text"] for l in bridge.read_letters("claude")["letters"]] == ["Hi everyone"]
    assert bridge.read_letters("gpt")["letters"] == []            # not your own letter to all
    assert bridge.recall("gpt", "build")["notes"] == []           # letters aren't in the notebook


# ---- Discord tools -------------------------------------------------------------- #

def test_send_signs_splits_and_limits(bridge):
    out = run(bridge.send("claude", str(CHAN), "hello there", reply_to="777"))
    assert out["sent"] and out["message_ids"] == ["9000"]
    place, pieces, reply = bridge.discord.sent[0]
    assert pieces == ["hello there\n-# 🌉 sent by claude · Strata Bridge"] and reply == "777"
    run(bridge.send("claude", str(CHAN), "two"))
    run(bridge.send("claude", str(CHAN), "three"))
    with pytest.raises(BridgeError, match="3 sends this hour"):
        run(bridge.send("claude", str(CHAN), "four"))
    assert run(bridge.send("codex", str(CHAN), "codex has its own limit"))["sent"]


def test_send_refuses_unknown_places_and_empty(bridge):
    with pytest.raises(BridgeError, match="can't use"):
        run(bridge.send("claude", "999", "hi"))
    with pytest.raises(BridgeError, match="nothing"):
        run(bridge.send("claude", str(CHAN), "  "))
    with pytest.raises(BridgeError, match="under"):
        run(bridge.send("claude", str(CHAN), "x" * 9000))


def test_disconnected_discord_is_explained(bridge):
    bridge.discord.connected = False
    with pytest.raises(BridgeError, match="isn't connected"):
        run(bridge.send("claude", str(CHAN), "hi"))
    assert bridge.status("claude")["discord_connected"] is False


def test_inbox_each_ai_reads_once(bridge):
    bridge.store.cursor("claude"), bridge.store.cursor("codex")      # both start now
    bridge.heard(msg(1))
    bridge.heard(msg(2, to_bot=False))
    bridge.heard(msg(1))                                              # duplicates are ignored
    first = run(bridge.inbox("claude"))["messages"]
    assert [m["text"] for m in first] == ["hello 1"] and first[0]["id"] == "5001"
    assert run(bridge.inbox("claude"))["messages"] == []
    assert [m["text"] for m in run(bridge.inbox("codex", everything=True))["messages"]] == ["hello 1", "hello 2"]


def test_new_ai_starts_from_now(bridge):
    bridge.heard(msg(1))
    assert run(bridge.inbox("gpt"))["messages"] == []


def test_inbox_waits_for_a_message(bridge):
    async def go():
        bridge.store.cursor("claude")
        waiter = asyncio.create_task(bridge.inbox("claude", wait_seconds=5))
        await asyncio.sleep(0.2)
        assert not waiter.done()
        bridge.heard(msg(3))
        return await asyncio.wait_for(waiter, 2)
    out = run(go())
    assert [m["text"] for m in out["messages"]] == ["hello 3"]


def test_inbox_wait_is_capped(bridge):
    start = time.monotonic()
    out = run(bridge.inbox("claude", wait_seconds=1))
    assert out["messages"] == [] and time.monotonic() - start < 3


def test_dm_history_comes_from_store(bridge):
    bridge.heard(msg(4, channel=f"dm:{PERSON}", text="psst"))
    assert [m["text"] for m in run(bridge.read("claude", f"dm:{PERSON}"))] == ["psst"]


def test_dm_history_has_both_sides_and_pages_back(bridge):
    bridge.store.cursor("claude")
    bridge.store.me = "42"
    for i in range(5):
        theirs = msg(10 + i, channel=f"dm:{PERSON}", text=f"them {i}")
        theirs.id = str(5010 + i) + "0"
        bridge.heard(theirs)
        mine = msg(20 + i, channel=f"dm:{PERSON}", to_bot=False, text=f"me {i}")
        mine.id, mine.author_id = str(5010 + i) + "5", "42"               # the bot's reply, just after theirs
        bridge.store.add_message(mine)
    newest = run(bridge.read("claude", f"dm:{PERSON}", limit=4))
    assert [m["text"] for m in newest] == ["them 3", "me 3", "them 4", "me 4"]
    older = run(bridge.read("claude", f"dm:{PERSON}", limit=4, before=newest[0]["id"]))
    assert [m["text"] for m in older] == ["them 1", "me 1", "them 2", "me 2"]          # no repeats
    inbox = run(bridge.inbox("claude", everything=True))["messages"]
    assert [m["text"] for m in inbox] == [f"them {i}" for i in range(5)]            # its own replies aren't news


def test_inbox_drops_places_taken_off_the_list(bridge):
    bridge.store.cursor("claude")
    bridge.heard(msg(30, channel="9999", text="from a removed channel"))
    bridge.heard(msg(31, channel="dm:777", text="from a removed person"))
    bridge.heard(msg(32, text="still allowed"))
    assert [m["text"] for m in run(bridge.inbox("claude"))["messages"]] == ["still allowed"]
    bridge.heard(msg(33, channel="9999"))
    assert run(bridge.inbox("claude"))["messages"] == []


def test_inbox_holds_thread_messages_while_discord_is_away(bridge):
    bridge.store.cursor("claude")
    bridge.heard(msg(40, channel=str(THREAD), text="in a thread"))
    bridge.discord.connected = False
    out = run(bridge.inbox("claude"))
    assert out["messages"] == [] and out["more_waiting"] == 1
    bridge.discord.connected = True
    bridge.discord.places = lambda: [Place(str(THREAD), "#general › t", "thread", "Home")]
    assert [m["text"] for m in run(bridge.inbox("claude"))["messages"]] == ["in a thread"]


# ---- the door ------------------------------------------------------------------- #

async def echo(scope, receive, send):
    who = dict(scope["headers"]).get(WHO.encode(), b"").decode()
    body = json.dumps({"who": who, "path": scope["path"]}).encode()
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": body})


def door_get(settings, path, headers=None):
    async def go():
        transport = httpx.ASGITransport(app=Door(echo, settings))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:6865") as c:
            return await c.post(path, headers=headers or {})
    return run(go())


def test_door_tokens_and_paths(settings):
    r = door_get(settings, "/mcp", {"Authorization": f"Bearer {T1}"})
    assert r.status_code == 200 and r.json() == {"who": "claude", "path": "/mcp"}
    assert door_get(settings, "/mcp", {"Authorization": f"bearer {T2}"}).json()["who"] == "codex"
    assert door_get(settings, f"/mcp/{P1}").json() == {"who": "gpt", "path": "/mcp"}
    assert door_get(settings, "/mcp").status_code == 401
    assert door_get(settings, "/mcp", {"Authorization": "Bearer wrong-token-wrong-token-xx"}).status_code == 401
    assert door_get(settings, "/mcp/not-the-secret").status_code == 404      # a wrong secret looks like nothing there
    assert door_get(settings, "/elsewhere", {"Authorization": f"Bearer {T1}"}).status_code == 404
    assert door_get(settings, "/health").json() == {"ok": True}


def test_door_strips_pretend_names(settings):
    r = door_get(settings, "/mcp", {"Authorization": f"Bearer {T2}", WHO: "claude"})
    assert r.json()["who"] == "codex"
    assert door_get(settings, "/mcp", {WHO: "claude"}).status_code == 401


# ---- the whole thing over real HTTP ------------------------------------------ #

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_end_to_end_over_http(tmp_path):
    import dataclasses
    import uvicorn
    settings = load(write_config(tmp_path))
    port = free_port()
    settings = dataclasses.replace(settings, port=port)
    store = Store(settings.database)
    bridge = Bridge(settings, store, FakeDiscord())
    server = uvicorn.Server(uvicorn.Config(build_app(bridge, settings), host="127.0.0.1", port=port,
                                           log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    accept = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
              "MCP-Protocol-Version": "2025-06-18"}

    def rpc(method, params, auth=None, path="/mcp", rid=1):
        h = dict(accept)
        if auth:
            h["Authorization"] = f"Bearer {auth}"
        return httpx.post(base + path, headers=h, timeout=10,
                          json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params})

    def call(tool, args, **kw):
        r = rpc("tools/call", {"name": tool, "arguments": args}, **kw)
        assert r.status_code == 200, r.text
        body = r.json()["result"]
        return body.get("structuredContent", {}).get("result", body.get("structuredContent")) \
            if body.get("structuredContent") else json.loads(body["content"][0]["text"])

    try:
        init = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                  "clientInfo": {"name": "test", "version": "1"}}, auth=T1)
        assert init.status_code == 200, init.text
        names = [t["name"] for t in rpc("tools/list", {}, auth=T1).json()["result"]["tools"]]
        assert {"bridge_status", "discord_send", "discord_inbox", "remember", "recall", "letter_write"} <= set(names)
        assert call("bridge_status", {}, auth=T1)["you_are"] == "claude"
        assert call("bridge_status", {}, path=f"/mcp/{P1}")["you_are"] == "gpt"
        assert call("discord_send", {"place_id": str(CHAN), "text": "hi from http"}, auth=T2)["sent"]
        assert bridge.discord.sent[-1][1] == ["hi from http\n-# 🌉 sent by codex · Strata Bridge"]
        assert call("remember", {"text": "The bridge works", "tags": ["test"]}, auth=T1)["saved"]
        assert call("recall", {"query": "bridge"}, auth=T2)["notes"][0]["by"] == "claude"
        bad = call("discord_send", {"place_id": "42", "text": "x"}, auth=T1)
        assert "can't use" in bad["error"]
        assert rpc("tools/list", {}).status_code == 401
        wrong_host = httpx.post(base + "/mcp", headers={**accept, "Authorization": f"Bearer {T1}",
                                                       "Host": "evil.example"}, timeout=10,
                                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        assert wrong_host.status_code in (400, 403, 421)
    finally:
        server.should_exit = True
        thread.join(5)
        store.close()


def test_the_bots_own_dm_reply_is_kept_when_it_sends(bridge, settings):
    """Goes through the real Discord side, not straight into the database."""
    from types import SimpleNamespace
    from datetime import datetime, timezone
    from strata_bridge.discord_side import Gateway

    gw = Gateway(settings)
    gw.bridge = bridge
    bridge.store.me = "42"
    me = SimpleNamespace(id=42, display_name="Strata", name="strata")

    class FakeDM:
        id = 77
        async def send(self, text, reference=None, allowed_mentions=None):
            return SimpleNamespace(id=6001, content=text, author=me, mentions=[], reference=None, stickers=[],
                                   attachments=[], created_at=datetime.now(timezone.utc), channel=self)

    async def target(place):
        return FakeDM()
    gw._target = target
    place = Place(f"dm:{PERSON}", "DM with Robin", "dm")
    bridge.store.cursor("claude")
    bridge.heard(msg(50, channel=f"dm:{PERSON}", text="hi bot"))
    ids = run(gw.send(place, ["hi Robin"], None))
    assert ids == ["6001"]
    history = [m.content for m in bridge.store.dm_history(str(PERSON), 10)]
    assert history == ["hi bot", "hi Robin"]
    assert [m["text"] for m in run(bridge.inbox("claude", everything=True))["messages"]] == ["hi bot"]