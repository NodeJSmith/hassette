import asyncio

import aiohttp
from hassette_client import HassetteClient, HassetteClientError
from hassette_wire import EntityStateChangedWsMessage

BASE_URL = "http://127.0.0.1:8126"
TOKEN = "your-web-api-token"


async def main() -> None:
    boot_id = ""
    revision = -1

    async with aiohttp.ClientSession() as session:
        client = HassetteClient(session, BASE_URL, token=TOKEN)

        async def refresh() -> None:
            nonlocal boot_id, revision
            listing = await client.get_apps()
            same_boot = listing.boot_id == boot_id
            if same_boot and listing.entity_revision < revision:
                return  # a newer message was applied during the fetch
            boot_id = listing.boot_id
            revision = listing.entity_revision
            for app in listing.apps:
                for instance in app.instances:
                    for entity in instance.entities or []:
                        print(f"{app.app_key}.{entity.key}: {entity.value}")

        async def on_message(message: EntityStateChangedWsMessage) -> None:
            nonlocal revision
            data = message.data
            if data.boot_id != boot_id or data.entity_revision <= revision:
                return
            revision = data.entity_revision
            print(f"{data.app_key}.{data.entity.key}: {data.entity.value}")

        async def poll() -> None:
            while True:
                await asyncio.sleep(60)
                await refresh()

        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(
                    client.listen(
                        on_message,
                        types=[EntityStateChangedWsMessage],
                        on_connected=refresh,
                    )
                )
                tasks.create_task(poll())
        except* HassetteClientError as exc:
            print(f"Stream ended: {exc.exceptions[0]}")


asyncio.run(main())
