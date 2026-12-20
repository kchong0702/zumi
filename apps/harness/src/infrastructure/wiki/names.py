def escaped(name: str) -> str:
    """name, read from git or the file system, with each byte of it that isn't UTF-8
    written as \\x and its two hex digits"""
    return name.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")
