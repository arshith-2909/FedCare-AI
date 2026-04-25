from datetime import timedelta

from jose import jwt

from app.core import settings
from app.core.security import create_access_token, get_password_hash, verify_password


def test_password_hash_and_verify_roundtrip():
    password = "S3cureP@ssw0rd"
    hashed = get_password_hash(password)

    assert hashed != password
    assert verify_password(password, hashed) is True
    assert verify_password("wrong-password", hashed) is False


def test_create_access_token_contains_subject():
    token = create_access_token("hospital-1", expires_delta=timedelta(minutes=5))
    payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])

    assert payload["sub"] == "hospital-1"
    assert "exp" in payload
