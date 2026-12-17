from typing import ClassVar

from hassette import App, AppConfig
from hassette.resources.service import Service


class MyWatcher(Service):
    # Optional: if serve() fails, this service stays dead in place and
    # Hassette keeps running. A service owned by an app must use False.
    required: ClassVar[bool] = False

    async def serve(self) -> None:
        await self.shutdown_event.wait()


class WatcherApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        # Pass the class, not an instance. Keyword arguments go to
        # the constructor: add_child(MyWatcher, **kwargs).
        self.add_child(MyWatcher)
