"""Tests for WebApiConfig auth fields and the CORS wildcard validator."""

import pytest
from pydantic import ValidationError

from hassette.config import WebApiConfig


class TestAuthFieldDefaults:
    def test_auth_enabled_defaults_true(self) -> None:
        config = WebApiConfig()
        assert config.auth_enabled is True

    def test_trusted_proxies_defaults_empty_tuple(self) -> None:
        config = WebApiConfig()
        assert config.trusted_proxies == ()


class TestCorsWildcardValidator:
    def test_wildcard_origin_rejected(self) -> None:
        with pytest.raises(ValidationError):
            WebApiConfig(cors_origins=("*",))

    def test_wildcard_among_other_origins_rejected(self) -> None:
        with pytest.raises(ValidationError):
            WebApiConfig(cors_origins=("http://localhost:3000", "*"))

    def test_non_wildcard_origins_accepted(self) -> None:
        config = WebApiConfig(cors_origins=("http://localhost:3000",))
        assert config.cors_origins == ("http://localhost:3000",)

    def test_default_origins_accepted(self) -> None:
        config = WebApiConfig()
        assert "*" not in config.cors_origins
