from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from psycopg.errors import NotNullViolation

from sqlalchemy.orm import Session
from app.models import URL
from app.services.url_service import create_short_url
from app.short_code import SHORT_CODE_ALPHABET, SHORT_CODE_LENGTH, SHORT_CODE_MAX_RETRIES


def test_create_short_url(client):
    response = client.post(
        "/api/v1/urls",
        json={"long_url": "https://example.com/articles/123"}
    )

    assert response.status_code == 201

    data = response.json()
    assert len(data["code"]) == SHORT_CODE_LENGTH
    assert all(char in SHORT_CODE_ALPHABET for char in data["code"])
    assert data["short_url"].endswith(data["code"])


def test_redirect(client):
    original_url = "https://example.com/articles/123"

    response = client.post(
        "/api/v1/urls",
        json={"long_url": original_url},
    )

    assert response.status_code == 201
    assert response.json()["expires_at"] is None

    code = response.json()["code"]

    response = client.get(
        f"/{code}",
        follow_redirects=False,
    )

    assert response.status_code == 302
    assert response.headers["location"] == original_url


def test_not_found(client):
    missing_code = SHORT_CODE_ALPHABET[0] * SHORT_CODE_LENGTH
    response = client.get(f"/{missing_code}")

    assert response.status_code == 404


def test_duplicate_short_code(client, db_connection):
    with Session(
        bind=db_connection,
        join_transaction_mode="create_savepoint",
    ) as session:
        existing_code = SHORT_CODE_ALPHABET[0] * SHORT_CODE_LENGTH

        session.add(
            URL(
                short_code=existing_code,
                original_url="https://example.com/first",
            )
        )
        session.commit()

        session.add(
            URL(
                short_code=existing_code,
                original_url="https://example.com/second",
            )
        )

        with pytest.raises(IntegrityError):
            session.commit()

        session.rollback()


def test_create_retires_on_short_code_collision(
    client, db_connection, monkeypatch
):
    existing_code = SHORT_CODE_ALPHABET[0] * SHORT_CODE_LENGTH
    new_code = SHORT_CODE_ALPHABET[1] * SHORT_CODE_LENGTH

    # Insert an existing short code
    with Session(
        bind=db_connection,
        join_transaction_mode="create_savepoint",
    ) as session:
        session.add(
            URL(
                short_code=existing_code,
                original_url="https://example.com/existing",
            )
        )
        session.commit()

    # Force the first generated code to collide
    generated_chars = iter(existing_code + new_code)
    calls = 0

    def fake_choice(alphabet):
        nonlocal calls
        calls += 1
        return next(generated_chars)

    monkeypatch.setattr(
        "app.services.url_service.secrets.choice",
        fake_choice,
    )

    response = client.post(
        "/api/v1/urls",
        json={"long_url": "https://example.com/new"},
    )

    assert response.status_code == 201
    assert response.json()["code"] == new_code
    assert calls == SHORT_CODE_LENGTH * 2


def test_create_does_not_retry_other_integrity_errors(
    db_connection, monkeypatch
):
    calls = 0

    def failing_commit(session):
        nonlocal calls
        calls += 1

        raise IntegrityError(
            statement="INSERT INTO urls ...",
            params={},
            orig=NotNullViolation(
                "Simulated NOT NULL violation"
            ),
        )

    monkeypatch.setattr(
        Session,
        "commit",
        failing_commit,
    )

    with Session(
        bind=db_connection,
        join_transaction_mode="create_savepoint",
    ) as session:
        with pytest.raises(IntegrityError):
            create_short_url(
                db=session,
                original_url="https://example.com",
                expires_in_seconds=None
            )

    assert calls == 1


def test_create_returns_503_after_max_collisions(
    client, db_connection, monkeypatch
):
    existing_code = SHORT_CODE_ALPHABET[0] * SHORT_CODE_LENGTH

    # Insert an existing short code
    with Session(
        bind=db_connection,
        join_transaction_mode="create_savepoint",
    ) as session:
        session.add(
            URL(
                short_code=existing_code,
                original_url="https://example.com/existing",
            )
        )
        session.commit()

    calls = 0

    def fake_choice(alphabet):
        nonlocal calls
        char = existing_code[calls % len(existing_code)]
        calls += 1
        return char

    # Every attempt generates the same short code
    monkeypatch.setattr(
        "app.services.url_service.secrets.choice",
        fake_choice,
    )

    response = client.post(
        "/api/v1/urls",
        json={"long_url": "https://example.com/new"},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "Could not generate unique short code"

    assert calls == SHORT_CODE_LENGTH * SHORT_CODE_MAX_RETRIES


def test_expiring_url(client):
    response = client.post(
        "api/v1/urls",
        json={
            "long_url": "http://example.com",
            "expires_in_seconds": 3600,
        },
    )

    assert response.status_code == 201

    data = response.json()
    assert data["expires_at"] is not None

    response = client.get(
        f"/{data['code']}",
        follow_redirects=False,
    )

    assert response.status_code == 302


def test_expired_url(client, db_connection):
    response = client.post(
        "api/v1/urls",
        json={
            "long_url": "http://example.com",
            "expires_in_seconds": 3600,
        },
    )

    assert response.status_code == 201
    code = response.json()["code"]

    with Session(
        bind=db_connection,
        join_transaction_mode="create_savepoint",
    ) as session:
        session.execute(
            update(URL)
            .where(URL.short_code == code)
            .values(
                expires_at=datetime.now(timezone.utc)
                - timedelta(seconds=1)
            )
        )
        session.commit()

    response = client.get(
        f"/{code}",
        follow_redirects=False,
    )

    assert response.status_code == 410
    assert response.json()["detail"] == "URL has expired"


@pytest.mark.parametrize(
    "ttl",
    [0, -1, 31_536_001],
)
def test_invalid_expiration(client, ttl):
    response = client.post(
        "api/v1/urls",
        json={
            "long_url": "http://example.com",
            "expires_in_seconds": ttl,
        },
    )

    assert response.status_code == 422


def test_health(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(
    "code",
    [
        SHORT_CODE_ALPHABET[0] * (SHORT_CODE_LENGTH - 1),  # 1文字短い
        SHORT_CODE_ALPHABET[0] * (SHORT_CODE_LENGTH + 1),  # 1文字長い
        SHORT_CODE_ALPHABET[0] * (SHORT_CODE_LENGTH - 1) + "-",  # 禁止文字
        SHORT_CODE_ALPHABET[0] * (SHORT_CODE_LENGTH - 1) + "_",  # 禁止文字
    ],
)
def test_invalid_short_code_skips_storage(
    client, cache, monkeypatch, code
):
    def fail_storage_access(*arg, **kwargs):
        raise AssertionError(
            "Invalid short code should not access storage"
        )

    monkeypatch.setattr(
        cache,
        "get",
        fail_storage_access,
    )

    monkeypatch.setattr(
        Session,
        "scalar",
        fail_storage_access,
    )

    response = client.get(f"/{code}")

    assert response.status_code == 404
    assert response.json() == {
        "detail": "URL not found"
    }


def test_create_uses_configured_public_base_url(
    client, monkeypatch
):
    monkeypatch.setattr(
        "app.main.PUBLIC_BASE_URL",
        "https://short.example.com",
        raising=False,
    )

    response = client.post(
        "/api/v1/urls",
        json={"long_url": "https://example.com"},
    )

    assert response.status_code == 201

    data = response.json()

    assert data["short_url"] == (
        f"https://short.example.com/{data['code']}"
    )
