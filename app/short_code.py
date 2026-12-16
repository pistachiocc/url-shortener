import string
import secrets

SHORT_CODE_LENGTH = 8
SHORT_CODE_ALPHABET = string.ascii_letters + string.digits


def is_valid_short_code(code: str) -> bool:
    return (
        len(code) == SHORT_CODE_LENGTH
        and all(char in SHORT_CODE_ALPHABET for char in code)
    )

def generate_short_code() -> str:
    code = "".join(secrets.choice(SHORT_CODE_ALPHABET) for _ in range(SHORT_CODE_LENGTH))
    return code
