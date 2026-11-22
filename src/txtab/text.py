"""Tokenizer for key=value payloads, CSV record splitting, encodings."""

from __future__ import annotations

import codecs
from typing import Callable, Optional, Union

# ---------------------------------------------------------------- key=value


def tokenize_kv(s: str) -> tuple[list[tuple[str, str]], Optional[str]]:
    """first-line.md#tokens. Returns (pairs, error)."""
    pairs: list[tuple[str, str]] = []
    n = len(s)
    i = 0
    while i < n:
        while i < n and s[i] == " ":
            i += 1
        if i >= n:
            break
        j = i
        while j < n and s[j] not in "= ":
            j += 1
        if j >= n or s[j] != "=":
            return pairs, f'token "{s[i:j]}" has no "="'
        key = s[i:j]
        if not key:
            return pairs, "empty key"
        j += 1
        if j < n and s[j] == '"':
            j += 1
            out = []
            while True:
                if j >= n:
                    return pairs, f"unterminated quote in {key}="
                if s[j] == '"':
                    if j + 1 < n and s[j + 1] == '"':
                        out.append('"')
                        j += 2
                        continue
                    j += 1
                    break
                out.append(s[j])
                j += 1
            if j < n and s[j] != " ":
                return pairs, f"text after the closing quote of {key}="
            value = "".join(out)
        else:
            k = j
            while k < n and s[k] != " ":
                k += 1
            value = s[j:k]
            j = k
        pairs.append((key, value))
        i = j
    return pairs, None


# ---------------------------------------------------------------- dialect

DELIMS = {"comma": ",", "tab": "\t", "pipe": "|", "semicolon": ";"}
QUOTES: dict[str, Optional[str]] = {"none": None, "double": '"', "single": "'"}


def delim_chars(v: str) -> str:
    return DELIMS.get(v, v)


def quote_char(v: str) -> Optional[str]:
    return QUOTES[v] if v in QUOTES else v


class Unterminated:
    """A quoted value left open at the end of the line: it had a raw line break."""


def split_record(line: str, delim: str, quote: Optional[str]) -> Union[list[str], Unterminated]:
    if quote is None:
        return line.split(delim)
    fields: list[str] = []
    n = len(line)
    i = 0
    q = len(quote)
    while True:
        if line.startswith(quote, i):
            i += q
            out = []
            while True:
                if i >= n:
                    return Unterminated()
                if line.startswith(quote, i):
                    if line.startswith(quote, i + q):
                        out.append(quote)
                        i += 2 * q
                        continue
                    i += q
                    break
                out.append(line[i])
                i += 1
            nxt = line.find(delim, i)
            out.append(line[i:] if nxt < 0 else line[i:nxt])
            fields.append("".join(out))
            if nxt < 0:
                break
            i = nxt + len(delim)
        else:
            nxt = line.find(delim, i)
            fields.append(line[i:] if nxt < 0 else line[i:nxt])
            if nxt < 0:
                break
            i = nxt + len(delim)
    return fields


# ---------------------------------------------------------------- encodings


def sniff_bom(b: bytes) -> Optional[tuple[str, int]]:
    """file-structure.md#encoding; UTF-32LE is checked before UTF-16LE."""
    if b[:4] == b"\x00\x00\xfe\xff":
        return "UTF-32BE", 4
    if b[:4] == b"\xff\xfe\x00\x00":
        return "UTF-32LE", 4
    if b[:2] == b"\xfe\xff":
        return "UTF-16BE", 2
    if b[:2] == b"\xff\xfe":
        return "UTF-16LE", 2
    if b[:3] == b"\xef\xbb\xbf":
        return "UTF-8", 3
    return None


def encoding_key(name: str) -> str:
    return name.lower().replace("-", "").replace("_", "")


WIDE = {"utf16", "utf16le", "utf16be", "utf32", "utf32le", "utf32be", "ucs2", "ucs4"}


def is_ascii_compatible(name: str) -> bool:
    return encoding_key(name) not in WIDE


def same_encoding(a: str, b: str) -> bool:
    try:
        return codecs.lookup(_alias(a)).name == codecs.lookup(_alias(b)).name
    except LookupError:
        return encoding_key(a) == encoding_key(b)


def _alias(name: str) -> str:
    k = encoding_key(name)
    if k == "utf16":
        return "utf-16-le"
    if k == "utf32":
        return "utf-32-le"
    return name


Decode = Callable[[bytes], str]


def decoder_for(name: str) -> Optional[Decode]:
    """A strict decoder, or None when the name is unknown. Raises UnicodeDecodeError on bad bytes."""
    try:
        info = codecs.lookup(_alias(name))
    except LookupError:
        return None
    if not getattr(info, "_is_text_encoding", True):
        return None
    codec = info.name
    if codec in ("utf-16", "utf-32"):
        codec = codec + "-le"
    return lambda b: b.decode(codec, "strict")
