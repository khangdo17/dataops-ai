from dataops_ai.api.auth.passwords import dummy_hash, hash_password, verify_password


def test_hash_is_argon2id_and_salted():
    h1, h2 = hash_password("hunter2-hunter2"), hash_password("hunter2-hunter2")
    assert h1.startswith("$argon2id$")
    assert h1 != h2


def test_verify_ok_and_wrong():
    h = hash_password("right-password-1")
    assert verify_password(h, "right-password-1") is True
    assert verify_password(h, "wrong-password-1") is False


def test_verify_garbage_hash_is_false_not_error():
    assert verify_password("not-a-hash", "x") is False


def test_dummy_hash_is_valid_argon2id():
    assert dummy_hash().startswith("$argon2id$")
    assert verify_password(dummy_hash(), "anything") is False
