"""GET /api/entities/names: friendly names from the states Hassette holds."""

from httpx2 import AsyncClient

from .conftest import get_json


async def test_names_entities_that_have_a_friendly_name(client: AsyncClient, mock_hassette) -> None:
    mock_hassette.state_proxy.states = {
        "light.porch": {"attributes": {"friendly_name": "Porch light"}},
        "light.unnamed": {"attributes": {}},
    }

    assert await get_json(client, "/api/entities/names") == {"names": {"light.porch": "Porch light"}}
