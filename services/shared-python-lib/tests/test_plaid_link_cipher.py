import os
import stat

import pytest
from cryptography.fernet import Fernet

from shared_lib.plaid_link.cipher import (
    KeyFileError,
    TokenCipher,
    TokenDecryptError,
    generate_key_file,
)


def test_round_trip_and_self_test(tmp_path):
    key_file = generate_key_file(tmp_path / "broker.key")
    mode = stat.S_IMODE(os.stat(key_file).st_mode)
    assert mode == 0o600

    cipher = TokenCipher.from_key_file(key_file)
    cipher.self_test()

    plaintext = "access-sandbox-test-0001"
    ciphertext = cipher.encrypt(plaintext)
    assert ciphertext != plaintext
    assert plaintext not in ciphertext
    assert cipher.decrypt(ciphertext) == plaintext


def test_generate_key_file_refuses_to_overwrite(tmp_path):
    key_file = generate_key_file(tmp_path / "broker.key")
    original = key_file.read_bytes()

    with pytest.raises(KeyFileError, match="already exists"):
        generate_key_file(key_file)

    assert key_file.read_bytes() == original


def test_from_key_file_refuses_mode_644(tmp_path):
    key_file = tmp_path / "wide.key"
    key_file.write_bytes(Fernet.generate_key() + b"\n")
    os.chmod(key_file, 0o644)

    with pytest.raises(KeyFileError) as exc_info:
        TokenCipher.from_key_file(key_file)

    msg = str(exc_info.value)
    assert str(key_file) in msg
    assert key_file.read_text().strip() not in msg


def test_from_key_file_refuses_missing_and_directory(tmp_path):
    missing = tmp_path / "missing.key"
    with pytest.raises(KeyFileError) as exc_info:
        TokenCipher.from_key_file(missing)
    assert str(missing) in str(exc_info.value)

    subdir = tmp_path / "dir.key"
    subdir.mkdir(mode=0o600)
    with pytest.raises(KeyFileError) as exc_info:
        TokenCipher.from_key_file(subdir)
    assert str(subdir) in str(exc_info.value)


def test_from_key_file_refuses_garbage_without_leaking_content(tmp_path):
    key_file = tmp_path / "garbage.key"
    garbage = "not a valid fernet key! secret-material-9999"
    key_file.write_text(garbage + "\n")
    os.chmod(key_file, 0o600)

    with pytest.raises(KeyFileError) as exc_info:
        TokenCipher.from_key_file(key_file)

    msg = str(exc_info.value)
    assert str(key_file) in msg
    assert garbage not in msg


def test_decrypt_with_wrong_key_and_no_secret_leaks(tmp_path):
    key_a = Fernet.generate_key()
    key_b = Fernet.generate_key()
    cipher_a = TokenCipher(key_a)
    cipher_b = TokenCipher(key_b)

    plaintext = "access-sandbox-test-0002"
    ciphertext = cipher_a.encrypt(plaintext)

    assert key_a.decode("ascii") not in repr(cipher_a)
    assert plaintext not in repr(cipher_a)

    with pytest.raises(TokenDecryptError) as exc_info:
        cipher_b.decrypt(ciphertext)

    msg = str(exc_info.value)
    assert ciphertext not in msg
    assert plaintext not in msg
    assert key_a.decode("ascii") not in msg
    assert key_b.decode("ascii") not in msg


# --- added in review ---


def test_key_file_owned_by_someone_else_is_refused(tmp_path, monkeypatch):
    path = generate_key_file(tmp_path / "k.key")
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(path).st_uid + 1)
    with pytest.raises(KeyFileError, match="not owned"):
        TokenCipher.from_key_file(path)


def test_key_file_is_checked_and_read_through_one_descriptor(tmp_path, monkeypatch):
    path = generate_key_file(tmp_path / "k.key")
    opened = []
    real_open = os.open

    def counting_open(p, flags, *a, **k):
        opened.append(str(p))
        return real_open(p, flags, *a, **k)

    monkeypatch.setattr(os, "open", counting_open)
    TokenCipher.from_key_file(path).self_test()
    assert opened == [str(path)]
