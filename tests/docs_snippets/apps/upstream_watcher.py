"""An app that notes when another app starts."""

from hassette import App, AppConfig
from hassette.events import HassetteAppStateEvent


class UpstreamWatcher(App[AppConfig]):
    async def on_initialize(self) -> None:
        self.upstream_ready: list[str] = []
        self.bus.on_app_running(app_key="upstream", handler=self.on_upstream_running, name="upstream_running")

    async def on_upstream_running(self, event: HassetteAppStateEvent) -> None:
        self.upstream_ready.append(event.payload.data.app_key)
