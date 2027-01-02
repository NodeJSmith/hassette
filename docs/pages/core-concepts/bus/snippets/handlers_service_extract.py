from hassette import App, AppConfig, D


class LightAuditApp(App[AppConfig]):
    async def on_initialize(self) -> None:
        self.bus.on_call_service(
            "light",
            handler=self.on_light_service,
            name="light_service_audit",
        )

    async def on_light_service(
        self,
        entity_ids: D.EntityIds,
    ) -> None:
        self.logger.info("Light service called on: %s", ", ".join(entity_ids))
