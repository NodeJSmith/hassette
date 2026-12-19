import asyncio

from hassette import HassetteConfig
from hassette.server import create_core


async def main() -> None:
    config = HassetteConfig()
    with create_core(config) as hassette:
        await hassette.run_forever()


asyncio.run(main())
