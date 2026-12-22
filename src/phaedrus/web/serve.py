"""Run the server. `python -m phaedrus.web.serve`

A deploy must not cut off a live call. Uvicorn on its own closes every WebSocket
the moment it is asked to stop, so this waits: on the first SIGTERM or SIGINT it
stops taking new calls, lets the current ones finish, then shuts down. A second
signal stops it at once.
"""

from __future__ import annotations

import asyncio

import uvicorn
from loguru import logger

from phaedrus.config import get_settings
from phaedrus.web.app import create_app


class DrainingServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, *, drain_timeout_secs: float):
        super().__init__(config)
        self._drain_timeout_secs = drain_timeout_secs
        self._loop: asyncio.AbstractEventLoop | None = None
        self._drain: asyncio.Task | None = None
        self._asked_to_stop = False

    async def serve(self, sockets=None) -> None:
        self._loop = asyncio.get_running_loop()
        await super().serve(sockets)

    def handle_exit(self, sig, frame) -> None:
        state = self.config.app.state
        if self._asked_to_stop or not state.active or self._loop is None:
            super().handle_exit(sig, frame)
            return
        self._asked_to_stop = True
        state.draining = True
        logger.info("stop requested with {} live call(s); letting them finish", len(state.active))
        self._loop.call_soon_threadsafe(self._start_drain, sig, frame)

    def _start_drain(self, sig, frame) -> None:
        self._drain = asyncio.ensure_future(self._wait_for_calls(sig, frame))

    async def _wait_for_calls(self, sig, frame) -> None:
        state = self.config.app.state
        loop = asyncio.get_running_loop()
        give_up = loop.time() + self._drain_timeout_secs
        while state.active and loop.time() < give_up:  # noqa: ASYNC110
            await asyncio.sleep(0.25)
        if state.active:
            logger.warning("drain timed out with {} call(s) still live", len(state.active))
        super().handle_exit(sig, frame)


def main() -> None:
    settings = get_settings()
    config = uvicorn.Config(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        # We sit behind a proxy that terminates TLS.
        proxy_headers=True,
        forwarded_allow_ips="*",
        log_level="info",
    )
    DrainingServer(config, drain_timeout_secs=settings.drain_timeout_secs).run()


if __name__ == "__main__":
    main()
