# Strata Bridge, by Hex (github.com/hexsai), for Strata.
# Apache License 2.0: keep LICENSE and NOTICE with any copy that uses this code. See LEGAL.md.
"""Settings: one TOML file for what the bridge does, one .env file for secrets."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Client:
    """One AI that may use the bridge. Everything it does is labelled with its name."""
    name: str
    token: str = ""            # sent as "Authorization: Bearer <token>"
    secret_path: str = ""      # or reached at /mcp/<secret_path>, for apps that can't send headers


@dataclass(frozen=True)
class Settings:
    discord_token: str
    channels: frozenset[int]               # channels (and their threads) the AIs may read and post in
    people: frozenset[int]                 # people whose DMs reach the AIs, and who the AIs may DM
    sign_messages: bool
    host: str
    port: int
    public_url: str
    sends_per_hour: int
    max_wait_seconds: int
    keep_days: int
    clients: tuple[Client, ...]
    database: Path
    extra_hosts: tuple[str, ...] = field(default_factory=tuple)

    def client(self, name: str) -> Client | None:
        return next((c for c in self.clients if c.name == name), None)


NAME_OK = set("abcdefghijklmnopqrstuvwxyz0123456789-_")


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=value lines. Quotes around the value are removed; # starts a comment line."""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key.strip()] = value
    return out


def _ids(raw, where: str, problems: list[str]) -> frozenset[int]:
    if raw is None:
        return frozenset()
    if not isinstance(raw, list):
        problems.append(f"`{where}` should be a list of Discord IDs")
        return frozenset()
    good = set()
    for x in raw:
        try:
            n = int(x)
        except (TypeError, ValueError):
            problems.append(f"`{where}` has something that isn't a Discord ID: {x!r}")
            continue
        if n < 10**15:
            problems.append(f"`{where}`: {x!r} is too short to be a Discord ID")
            continue
        good.add(n)
    return frozenset(good)


def load(path: str | Path, env: dict[str, str] | None = None) -> Settings:
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError([f"No settings file at {path}. Copy bridge.example.toml to start."]) from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError([f"{path.name} isn't valid TOML: {e}"]) from None
    if env is None:
        env = {**read_env_file(path.with_name(".env")), **os.environ}
    problems: list[str] = []

    def section(name: str) -> dict:
        s = data.get(name, {})
        if not isinstance(s, dict):
            problems.append(f"[{name}] should be a section")
            return {}
        return s

    discord_s, server_s, limits_s = section("discord"), section("server"), section("limits")

    def number(s: dict, key: str, default: int, low: int, high: int, where: str) -> int:
        v = s.get(key, default)
        if not isinstance(v, int) or isinstance(v, bool) or not low <= v <= high:
            problems.append(f"`{where}.{key}` should be a whole number from {low} to {high}")
            return default
        return v

    token_env = discord_s.get("token_env", "DISCORD_TOKEN")
    discord_token = env.get(token_env, "") if isinstance(token_env, str) else ""

    clients = []
    for i, c in enumerate(data.get("clients", [])):
        where = f"client {i + 1}"
        if not isinstance(c, dict) or not isinstance(c.get("name"), str):
            problems.append(f"{where} needs a `name`")
            continue
        name = c["name"].strip().lower()
        if not name or not set(name) <= NAME_OK or len(name) > 32:
            problems.append(f"{where}: name {c['name']!r} should be short, lowercase letters, numbers, - or _")
            continue
        if any(x.name == name for x in clients) or name == "all":
            problems.append(f"{where}: the name {name!r} is used twice or reserved")
            continue
        token = env.get(c.get("token_env", ""), "") if c.get("token_env") else ""
        secret = env.get(c.get("secret_path_env", ""), "") if c.get("secret_path_env") else ""
        if not token and not secret:
            problems.append(f"{where} ({name}): set `token_env` or `secret_path_env`, and put the value in .env")
            continue
        for label, value in (("token", token), ("secret path", secret)):
            if value and len(value) < 24:
                problems.append(f"{where} ({name}): the {label} is too short. Use 24+ random characters "
                                "(`python -m strata_bridge --new-secret` makes one).")
        if secret and not all(ch.isalnum() or ch in "-_" for ch in secret):
            problems.append(f"{where} ({name}): the secret path may only use letters, numbers, - and _")
        clients.append(Client(name=name, token=token, secret_path=secret))
    secrets = [c.token for c in clients if c.token] + [c.secret_path for c in clients if c.secret_path]
    if len(secrets) != len(set(secrets)):
        problems.append("Two clients share a token or secret path. Give each AI its own.")

    public_url = str(server_s.get("public_url", "") or "").rstrip("/")
    if public_url and not public_url.startswith("https://"):
        problems.append("`server.public_url` should start with https://")
    extra = server_s.get("allowed_hosts", [])
    if not isinstance(extra, list) or not all(isinstance(h, str) for h in extra):
        problems.append("`server.allowed_hosts` should be a list of host names")
        extra = []

    settings = Settings(
        discord_token=discord_token,
        channels=_ids(discord_s.get("channels", []), "discord.channels", problems),
        people=_ids(discord_s.get("people", []), "discord.people", problems),
        sign_messages=discord_s.get("sign_messages", True) is not False,
        host=str(server_s.get("host", "127.0.0.1")),
        port=number(server_s, "port", 6865, 1, 65535, "server"),
        public_url=public_url,
        sends_per_hour=number(limits_s, "sends_per_hour", 104, 1, 10000, "limits"),
        max_wait_seconds=number(limits_s, "max_wait_seconds", 120, 0, 600, "limits"),
        keep_days=number(limits_s, "keep_days", 101, 1, 3650, "limits"),
        clients=tuple(clients),
        database=(path.parent / str(data.get("database", "bridge.db"))).resolve(),
        extra_hosts=tuple(extra),
    )
    if problems:
        raise ConfigError(problems)
    return settings
