"""`ido check-config` must never print a password: the database URL used to be printed
unmasked (known bug). Every URL setting goes through cli.mask_url."""

from __future__ import annotations

import sys

import pytest

from ido.cli import main, mask_url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "postgresql+psycopg://ido:s3cretPW@db:5432/ido",
            "postgresql+psycopg://ido:****@db:5432/ido",
        ),
        ("redis://:redispw@cache:6379/0", "redis://:****@cache:6379/0"),
        ("redis://cache:6379/0", "redis://cache:6379/0"),
        # a bare user name is often a token (https://ghp_xxx@github.com): masked too
        ("postgresql://user@db/ido", "postgresql://****@db/ido"),
        ("https://ghp_SECRET@github.com/o/r.git", "https://****@github.com/o/r.git"),
        (
            "https://s3.example/b?X-Amz-Signature=abc&sig=def&code=ghi&x=1",
            "https://s3.example/b?X-Amz-Signature=****&sig=****&code=****&x=1",
        ),
        ("https://h/cb#token=SECRET&state=1", "https://h/cb#token=****&state=1"),
        ("https://h/page#section", "https://h/page#section"),
        # an '@' in the query is not mistaken for a password
        ("https://h/x?email=a@b.c", "https://h/x?email=a@b.c"),
        # a password with '@', ':' and '/' in it is still hidden completely
        ("postgresql://ido:p@ss:w/rd@db:5432/ido", "postgresql://ido:****@db:5432/ido"),
        (
            "https://llm.example/v1?api_key=abc123&region=eu",
            "https://llm.example/v1?api_key=****&region=eu",
        ),
        ("postgresql://db/ido?password=hunter2", "postgresql://db/ido?password=****"),
        ("", "<unset>"),
    ],
)
def test_mask_url(url: str, expected: str) -> None:
    assert mask_url(url) == expected


def test_check_config_masks_database_and_redis_passwords(monkeypatch, capsys) -> None:
    from ido.core.config import get_settings

    monkeypatch.setenv("IDO_DATABASE_URL", "postgresql+psycopg://ido:TopSecretDbPw@db:5432/ido")
    monkeypatch.setenv("IDO_REDIS_URL", "redis://:TopSecretRedisPw@redis:6379/0")
    monkeypatch.setenv("IDO_LLM_BASE_URL", "https://proxy.example/v1?token=TopSecretToken")
    get_settings.cache_clear()
    monkeypatch.setattr(sys, "argv", ["ido", "check-config"])
    try:
        main()
    finally:
        get_settings.cache_clear()
    out = capsys.readouterr().out
    assert "TopSecret" not in out
    assert "database_url    = postgresql+psycopg://ido:****@db:5432/ido" in out
    assert "redis_url       = redis://:****@redis:6379/0" in out
    assert "token=****" in out
