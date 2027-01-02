import aiohttp
from hassette_client import HassetteClient

BASE_URL = "http://127.0.0.1:8126"
TOKEN = "your-web-api-token"  # noqa: S105 - a placeholder


async def reload_slow_app(session: aiohttp.ClientSession) -> None:
    # --8<-- [start:slow]
    client = HassetteClient(session, BASE_URL, token=TOKEN)
    await client.action("solar_forecast", "reload", timeout=120)
    # --8<-- [end:slow]
    await client.get_health()
