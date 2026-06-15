from cryptography.fernet import Fernet, InvalidToken
from config import Config
import os

_fernet = None

def get_fernet() -> Fernet:
    global _fernet
    if _fernet is not None:
        return _fernet
    key_path = Config.KEY_FILE
    if not os.path.exists(key_path):
        key = Fernet.generate_key()
        with open(key_path, "wb") as f:
            f.write(key)
    else:
        with open(key_path, "rb") as f:
            key = f.read()
    _fernet = Fernet(key)
    return _fernet

def encrypt_text(plain: str) -> str:
    if plain is None:
        return None
    f = get_fernet()
    token = f.encrypt(plain.encode("utf-8"))
    return token.decode("utf-8")

def decrypt_text(token: str) -> str:
    if token is None:
        return None
    f = get_fernet()
    try:
        plain = f.decrypt(token.encode("utf-8"))
        return plain.decode("utf-8")
    except InvalidToken:
        return "[DECRYPTION ERROR]"

def encrypt_bytes(b: bytes) -> bytes:
    return get_fernet().encrypt(b)

def decrypt_bytes(b: bytes) -> bytes:
    try:
        return get_fernet().decrypt(b)
    except InvalidToken:
        return b""
