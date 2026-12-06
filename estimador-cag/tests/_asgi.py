"""ASGI lifespan driver shared by the probes (not collected as tests)."""

import asyncio


class asgi_lifespan:
    """Drives the REAL ASGI lifespan protocol, exactly as uvicorn does: the application is called with a `lifespan`
    scope, which builds its middleware stack BEFORE the startup handler runs (`router.lifespan_context` alone would not)."""

    def __init__(self, application):
        self.app, self.inbox, self.outbox = application, asyncio.Queue(), asyncio.Queue()

    async def __aenter__(self):
        self.task = asyncio.create_task(
            self.app({"type": "lifespan", "asgi": {"version": "3.0"}}, self.inbox.get, self.outbox.put)
        )
        await self.inbox.put({"type": "lifespan.startup"})
        message = await self.outbox.get()
        assert message["type"] == "lifespan.startup.complete", message

    async def __aexit__(self, *exc):
        await self.inbox.put({"type": "lifespan.shutdown"})
        assert (await self.outbox.get())["type"] == "lifespan.shutdown.complete"
        await self.task
