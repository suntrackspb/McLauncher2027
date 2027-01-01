import re
from unicodedata import normalize


def jar_key(name: str) -> str:
    return normalize("NFC", name).casefold()


def valid_component(name: str) -> bool:
    """Компонент пути без разделителей, шаблонов и устройств Windows."""
    return (
        isinstance(name, str)
        and bool(name) and not name.endswith((".", " "))
        and not re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', name)
        and not re.fullmatch(r"CON|CONIN\$|CONOUT\$|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³]", name.split(".")[0].rstrip(), re.I)
    )


def valid_file_name(name: str, suffix: str) -> bool:
    return (
        valid_component(name)
        and len(suffix) < len(name.encode("utf-8")) <= 255
        and name.lower().endswith(suffix)
        and not name.startswith((".", " "))
    )


def valid_jar_name(name: str) -> bool:
    return valid_file_name(name, ".jar")
