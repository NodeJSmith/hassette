import asyncio

from hassette.api.write_targets import service_call_data, service_call_target

from tests.support.factories import make_recording_api


async def main():
    api = make_recording_api()
    await api.call_service("light", "turn_on", entity_id="light.x", brightness=None)
    await api.turn_on("light.x")
    for c in api.calls:
        print(c.method, c.kwargs)
    data = {"entity_id": "light.x", "brightness": None}
    sd = {k: v for k, v in data.items() if v is not None}
    print("production record target/data:", service_call_target(None, sd), service_call_data(sd))
    print(
        "production turn_on record: kind=call_service operation=light.turn_on target=",
        service_call_target({"entity_id": "light.x"}, {}),
    )


asyncio.run(main())
