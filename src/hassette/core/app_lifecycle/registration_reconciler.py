"""AppRegistrationReconcilerMixin — post-ready telemetry-registration reconciliation."""

import typing
from logging import Logger

if typing.TYPE_CHECKING:
    from hassette import AppConfig, Hassette
    from hassette.app.app import App


class AppRegistrationReconcilerMixin:
    """Post-ready telemetry-registration reconciliation for ``AppLifecycleService``."""

    # Provided by the AppLifecycleService host (its own body, Resource, or a sibling mixin);
    # declared here for type narrowing within the mixin.
    hassette: "Hassette"
    logger: Logger

    def collect_live_listener_ids(self, instances: "dict[str, App[AppConfig]]") -> set[int]:
        """Collect listener db_ids registered by all instances.

        Registration is synchronous with the DB — db_ids are set before on_initialize() returns.
        """
        live_listener_ids: set[int] = set()
        for inst in instances.values():
            for listener in inst.bus.get_listeners():
                if listener.db_id is not None:
                    live_listener_ids.add(listener.db_id)
        return live_listener_ids

    def collect_live_job_ids(self, instances: "dict[str, App[AppConfig]]") -> list[int]:
        """Collect scheduled-job db_ids registered by all instances."""
        live_job_ids: list[int] = []
        for inst in instances.values():
            live_job_ids.extend(inst.scheduler.get_job_db_ids())
        return live_job_ids

    async def reconcile_app_registrations(
        self,
        app_key: str,
        instances: "dict[str, App[AppConfig]]",
        instance_name: str | None = None,
    ) -> None:
        """Run post-ready reconciliation for an app after all instances are initialized.

        Waits for the database, collects live IDs from all instances, then calls reconcile_registrations.
        Failure is non-fatal — logs a warning and allows the app to continue.

        Args:
            app_key: The app key to reconcile.
            instances: Dict of instance name -> App (may include failed instances).
            instance_name: When provided, scopes reconciliation to this instance only, so
                restarting one instance does not retire sibling instances' rows. When None
                (default), reconciliation is app_key-scoped only — unchanged behavior.
        """
        try:
            # Wait before collecting. Nothing may yield to the event loop between collecting and queueing the
            # reconcile write: a registration made in between would be missing from the live IDs, so its row
            # would be retired or deleted. One made later queues its own upsert behind the reconcile write.
            await self.hassette.wait_for_ready([self.hassette.database_service])

            live_listener_ids = self.collect_live_listener_ids(instances)
            live_job_ids = self.collect_live_job_ids(instances)

            await self.hassette.command_executor.reconcile_registrations(
                app_key,
                list(live_listener_ids),
                live_job_ids,
                instance_name=instance_name,
            )
            self.logger.debug("Post-ready reconciliation complete for app '%s'", app_key)
        except Exception:
            self.logger.warning(
                "Post-ready reconciliation failed for app '%s' — reconciliation rolled back; "
                "stale rows may remain until next restart",
                app_key,
                exc_info=True,
            )
