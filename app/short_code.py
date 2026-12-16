import string

SHORT_CODE_LENGTH = 8
SHORT_CODE_ALPHABET = string.ascii_letters + string.digits
SHORT_CODE_MAX_RETRIES = 5

def is_valid_short_code(code: str) -> bool:
    return (
        len(code) == SHORT_CODE_LENGTH
        and all(char in SHORT_CODE_ALPHABET for char in code)
    )