"""Production must not boot on secrets that are committed to the repo."""
import pytest
from pydantic import ValidationError

from app.core.config import Settings

REAL = {
    "API_KEY": "k" * 40,
    "JWT_SECRET_KEY": "j" * 64,
    "ENCRYPTION_MASTER_KEY": "Zm9vYmFyYmF6cXV4cXV1eGNvcmdlZ3JhdWx0Z2FycGx5Mg==",
}


def make(**overrides):
    # _env_file=None and explicit kwargs keep the local .env and CI env out of the result.
    return Settings(_env_file=None, **{**REAL, **overrides})


def test_production_with_real_secrets_boots():
    assert make(ENVIRONMENT="production").ENVIRONMENT == "production"


@pytest.mark.parametrize("name", ["API_KEY", "JWT_SECRET_KEY", "ENCRYPTION_MASTER_KEY"])
def test_production_refuses_committed_default(name):
    with pytest.raises(ValidationError, match=name):
        make(ENVIRONMENT="production", **{name: Settings.model_fields[name].default})


def test_production_refuses_env_example_placeholder():
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        make(ENVIRONMENT="production", JWT_SECRET_KEY="change-me-to-a-long-random-string")


def test_development_keeps_working_defaults():
    defaults = {name: Settings.model_fields[name].default for name in REAL}
    assert make(ENVIRONMENT="development", **defaults).ENVIRONMENT == "development"
