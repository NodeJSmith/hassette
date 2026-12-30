from pydantic import Field

from hassette import AppConfig


class MyAppConfig(AppConfig):
    api_host: str = Field(
        default="localhost",
        description="Where the service listens.",
        json_schema_extra={"ui": {"order": 2}},
    )
    data_path: str = Field(
        default="/var/data",
        description="Where readings are saved.",
        json_schema_extra={"ui": {"order": 1}},
    )
