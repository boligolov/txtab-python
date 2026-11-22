"""The portable formula language of columns.md#formula-language: parse only, to validate and find references."""

from __future__ import annotations

import re

FUNCTIONS = {"abs", "round", "floor", "ceil", "coalesce", "nullif", "least", "greatest", "length", "lower", "upper",
             "trim", "substr", "concat"}
WORDS = {"and", "or", "not", "case", "when", "then", "else", "end", "true", "false", "null"}
_NUM = re.compile(r"(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class FormulaError(ValueError):
    pass


def _lex(src: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(src):
        c = src[i]
        if c.isspace():
            i += 1
            continue
        if "0" <= c <= "9" or c == ".":
            m = _NUM.match(src, i)
            if not m:
                raise FormulaError(f"bad number at {i}")
            out.append(("num", m.group()))
            i = m.end()
            continue
        if c == "'":
            j = i + 1
            s = []
            while True:
                if j >= len(src):
                    raise FormulaError("unterminated string")
                if src[j] == "'":
                    if j + 1 < len(src) and src[j + 1] == "'":
                        s.append("'")
                        j += 2
                        continue
                    break
                s.append(src[j])
                j += 1
            out.append(("str", "".join(s)))
            i = j + 1
            continue
        if "a" <= c.lower() <= "z" or c == "_":
            m = _ID.match(src, i)
            word = m.group()
            out.append(("word", word.lower()) if word.lower() in WORDS else ("id", word))
            i = m.end()
            continue
        two = src[i:i + 2]
        if two in ("<>", "<=", ">="):
            out.append(("op", two))
            i += 2
            continue
        if c in "+-*/%=<>(),":
            out.append(("op", c))
            i += 1
            continue
        raise FormulaError(f'unexpected "{c}"')
    out.append(("end", ""))
    return out


def parse_formula(src: str) -> list[str]:
    """Parses a formula and returns the column names it reads. Raises FormulaError."""
    t = _lex(src)
    p = 0
    refs: list[str] = []

    def is_op(v: str) -> bool:
        return t[p] == ("op", v)

    def is_word(v: str) -> bool:
        return t[p] == ("word", v)

    def expect_op(v: str) -> None:
        nonlocal p
        if not is_op(v):
            raise FormulaError(f'expected "{v}"')
        p += 1

    def expect_word(v: str) -> None:
        nonlocal p
        if not is_word(v):
            raise FormulaError(f"expected {v}")
        p += 1

    def expr() -> None:
        nonlocal p
        conj()
        while is_word("or"):
            p += 1
            conj()

    def conj() -> None:
        nonlocal p
        neg()
        while is_word("and"):
            p += 1
            neg()

    def neg() -> None:
        nonlocal p
        if is_word("not"):
            p += 1
            neg()
        else:
            cmp()

    def cmp() -> None:
        nonlocal p
        add()
        if t[p][0] == "op" and t[p][1] in ("=", "<>", "<", "<=", ">", ">="):
            p += 1
            add()

    def add() -> None:
        nonlocal p
        mul()
        while is_op("+") or is_op("-"):
            p += 1
            mul()

    def mul() -> None:
        nonlocal p
        unary()
        while is_op("*") or is_op("/") or is_op("%"):
            p += 1
            unary()

    def unary() -> None:
        nonlocal p
        if is_op("-"):
            p += 1
            unary()
        else:
            primary()

    def primary() -> None:
        nonlocal p
        k, v = t[p]
        if k in ("num", "str") or (k == "word" and v in ("true", "false", "null")):
            p += 1
            return
        if (k, v) == ("word", "case"):
            p += 1
            if not is_word("when"):
                raise FormulaError("case without when")
            while is_word("when"):
                p += 1
                expr()
                expect_word("then")
                expr()
            if is_word("else"):
                p += 1
                expr()
            expect_word("end")
            return
        if k == "id":
            p += 1
            if is_op("("):
                if v.lower() not in FUNCTIONS:
                    raise FormulaError(f"unknown function {v}")
                p += 1
                if not is_op(")"):
                    expr()
                    while is_op(","):
                        p += 1
                        expr()
                expect_op(")")
                return
            if v not in refs:
                refs.append(v)
            return
        if is_op("("):
            p += 1
            expr()
            expect_op(")")
            return
        raise FormulaError("unexpected end" if k == "end" else f'unexpected "{v}"')

    expr()
    if t[p][0] != "end":
        raise FormulaError(f'unexpected "{t[p][1]}"')
    return refs
