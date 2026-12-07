# Strata Bridge, by Hex (github.com/hexsai), for Strata.
# Apache License 2.0: keep LICENSE and NOTICE with any copy that uses this code. See LEGAL.md.
"""Start the bridge.

    python -m strata_bridge                    run it (reads bridge.toml and .env here)
    python -m strata_bridge --check            check the settings and stop
    python -m strata_bridge --new-secret       print a random token to put in .env
    python -m strata_bridge --stdio --as NAME  talk MCP over stdin/stdout, for one local app
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import secrets
import sys

from .bridge import Bridge
from .config import ConfigError, load
from .store import Store

log = logging.getLogger("strata_bridge")


async def keep_tidy(store: Store, days: int) -> None:
    while True:
        try:
            gone = store.prune(days)
            if gone:
                log.info("Forgot %d Discord messages older than %d days", gone, days)
        except Exception:  # noqa: BLE001
            log.exception("Tidying the database failed")
        await asyncio.sleep(6 * 3600)


async def start_discord(settings, bridge: Bridge):
    if not settings.discord_token:
        log.warning("No Discord token, so only the shared notebook and letters work. Put it in .env.")
        return None, None
    from .discord_side import Gateway
    gateway = Gateway(settings)
    gateway.bridge = bridge
    bridge.discord = gateway
    task = asyncio.create_task(gateway.start(settings.discord_token), name="discord")
    return gateway, task


async def serve_http(settings) -> None:
    import uvicorn
    from .server import build_app
    store = Store(settings.database)
    bridge = Bridge(settings, store)
    gateway, discord_task = await start_discord(settings, bridge)
    app = build_app(bridge, settings)
    server = uvicorn.Server(uvicorn.Config(app, host=settings.host, port=settings.port, log_level="warning",
                                           proxy_headers=True, forwarded_allow_ips="127.0.0.1"))
    log.info("Strata Bridge listening on http://%s:%d/mcp for %s", settings.host, settings.port,
             ", ".join(c.name for c in settings.clients) or "nobody yet (add [[clients]])")
    tidy = asyncio.create_task(keep_tidy(store, settings.keep_days))
    try:
        waits = [asyncio.create_task(server.serve(), name="http")]
        if discord_task:
            waits.append(discord_task)
        done, _ = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            if t.exception():
                raise t.exception()
    finally:
        tidy.cancel()
        server.should_exit = True
        if gateway:
            await gateway.close()
        store.close()


async def serve_stdio(settings, name: str) -> None:
    from .server import build_mcp
    store = Store(settings.database)
    bridge = Bridge(settings, store)
    gateway, _ = await start_discord(settings, bridge)
    try:
        await build_mcp(bridge, local_name=name).run_stdio_async()
    finally:
        if gateway:
            await gateway.close()
        store.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="strata_bridge", description="Let AI apps use Discord through one bot.")
    p.add_argument("--config", default="bridge.toml", help="settings file (default: bridge.toml)")
    p.add_argument("--check", action="store_true", help="check the settings and stop")
    p.add_argument("--new-secret", action="store_true", help="print a random token for .env")
    p.add_argument("--stdio", action="store_true", help="talk MCP over stdin/stdout instead of HTTP")
    p.add_argument("--as", dest="name", default="local", help="with --stdio: the AI's name on the bridge")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.new_secret:
        print(secrets.token_urlsafe(33))
        return 0
    try:
        settings = load(args.config)
    except ConfigError as e:
        print("The settings need fixing:\n- " + "\n- ".join(e.problems), file=sys.stderr)
        return 2
    if args.check:
        print(f"Settings look fine. {len(settings.clients)} AI(s): {', '.join(c.name for c in settings.clients)}. "
              f"{len(settings.channels)} channel(s), {len(settings.people)} person(s) for DMs. "
              f"Discord token: {'set' if settings.discord_token else 'MISSING'}.")
        return 0
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve_stdio(settings, args.name) if args.stdio else serve_http(settings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
