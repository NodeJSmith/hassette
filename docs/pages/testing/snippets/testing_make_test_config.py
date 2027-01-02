from pathlib import Path

from hassette.testing import make_test_config


def test_config_defaults(tmp_path: Path):
    config = make_test_config(data_dir=tmp_path)
    assert config.base_url == "http://test.invalid:8123"

    # Override specific fields
    config = make_test_config(
        data_dir=tmp_path, base_url="http://192.168.1.100:8123"
    )
    assert config.base_url == "http://192.168.1.100:8123"


def test_config_overrides(tmp_path: Path):
    config = make_test_config(
        data_dir=tmp_path, token="my-real-token", web_api={"port": 9000}
    )
    assert config.token is not None
    assert config.token.get_secret_value() == "my-real-token"
    assert config.web_api.port == 9000
