"""Locate ``def`` and ``class`` headers in source text.

rope rebuilds a header from a model that has no annotations, ``*``, ``/`` or
type parameters. These helpers work on the source tokens instead: text is
inserted into a header, or an original header is put back over rope's. ``ast``
does not record where a definition's name is, so that is found here too.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from dataclasses import dataclass

_BOM = "\ufeff"
_DEFINITION_KEYWORD = re.compile(r"(?:async[\s\\]+)?(?:def|class)[\s\\]+")
_SKIPPED = frozenset({tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT})


def definition_name_position(
    lines: list[str], node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
) -> tuple[int, int] | None:
    """Return the 0-based line and column of the name *node* defines.

    ``None`` means *lines* does not hold the keyword where *node* says it is.
    """
    header = "\n".join(lines[node.lineno - 1 : node.end_lineno])
    keyword = _DEFINITION_KEYWORD.match(header, node.col_offset)
    if keyword is None:
        return None
    before = header[: keyword.end()]
    return node.lineno - 1 + before.count("\n"), keyword.end() - before.rfind("\n") - 1


@dataclass(frozen=True)
class _Header:
    start: int  # offset of the ``def`` keyword
    colon: int  # offset of the colon that ends the header
    kwargs_star: int | None  # offset of the ``**`` of the ``**kwargs`` parameter
    last_end: int  # end offset of the last token before the closing parenthesis
    last: str  # that token


def _line_offsets(source: str, first: int = 0) -> list[int]:
    """Return the offset at which each line of *source* starts, plus the end offset."""
    offsets = [first]
    for line in io.StringIO(source, newline="").readlines():
        offsets.append(offsets[-1] + len(line))
    return offsets


def _headers(source: str) -> list[_Header]:
    """Return the header of every ``def`` in *source*, in source order."""
    body = source.removeprefix(_BOM)
    lines = _line_offsets(body, len(source) - len(body))
    headers: list[_Header] = []
    start: int | None = None
    star: int | None = None
    close: tuple[int, str] | None = None
    in_parameters = False
    depth = lambdas = 0
    previous: tokenize.TokenInfo | None = None
    for token in tokenize.generate_tokens(io.StringIO(body, newline="").readline):
        if token.type in _SKIPPED:
            continue
        offset = lines[token.start[0] - 1] + token.start[1]
        text = token.string
        if start is None:
            if token.type == tokenize.NAME and text == "def":
                start, star, close, in_parameters, depth, lambdas = offset, None, None, False, 0, 0
            continue
        if token.type == tokenize.NAME and text == "lambda" and depth <= 1:
            lambdas += 1
        elif token.type != tokenize.OP:
            pass
        elif text in ("(", "[", "{"):
            # A type parameter list opens with ``[``; only ``(`` opens the parameters.
            in_parameters = in_parameters or (text == "(" and depth == 0 and close is None)
            depth += 1
        elif text in (")", "]", "}"):
            depth -= 1
            if depth == 0 and text == ")" and close is None and previous is not None:
                close = (lines[previous.end[0] - 1] + previous.end[1], previous.string)
                in_parameters = False
        elif text == "**" and in_parameters and depth == 1 and not lambdas:
            # After any other token ``**`` is the power operator of a default.
            if previous is not None and previous.string in ("(", ","):
                star = offset
        elif text == ":" and depth <= 1 and lambdas:
            lambdas -= 1
        elif text == ":" and depth == 0 and close is not None:
            headers.append(_Header(start, offset, star, *close))
            start = None
        previous = token
    return headers


def append_parameter(source: str, lineno: int, parameter: str) -> tuple[int, str, int]:
    """Plan appending *parameter* to the ``def`` on line *lineno* (1-based).

    Returns the insertion offset, the text to insert there and the offset of the
    header's colon. The parameter goes last, but before ``**kwargs``.
    """
    line_start = _line_offsets(source)[lineno - 1]
    header = next(header for header in _headers(source) if header.start >= line_start)
    if header.kwargs_star is not None:
        return header.kwargs_star, f"{parameter}, ", header.colon
    separator = "" if header.last == "(" else " " if header.last == "," else ", "
    return header.last_end, f"{separator}{parameter}", header.colon


def restore_headers(original: str, changed: str) -> str:
    """Return *changed* with the n-th ``def`` header replaced by the n-th header of *original*."""
    pairs = list(zip(_headers(original), _headers(changed), strict=True))
    for old, new in reversed(pairs):
        changed = changed[: new.start] + original[old.start : old.colon] + changed[new.colon :]
    return changed


def parameter_def_at(source: str, offset: int) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """Return the ``def`` that declares the parameter named at *offset*, or ``None``.

    The position is on the parameter itself or on a use of it in the body. A
    call keyword or any other name gives ``None``.
    """
    body = source.removeprefix(_BOM)
    offset -= len(source) - len(body)
    lines = _line_offsets(body)
    line = next((number for number, end in enumerate(lines[1:], 1) if offset < end), len(lines) - 1)
    # ``ast`` columns count UTF-8 bytes.
    position = (line, len(body[lines[line - 1] : offset].encode("utf-8")))

    def _covers(node: ast.arg | ast.Name) -> bool:
        return (node.lineno, node.col_offset) <= position <= (node.end_lineno or 0, node.end_col_offset or 0)

    functions = [n for n in ast.walk(ast.parse(body)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    declared = {
        function: [a for a in ast.walk(function.args) if isinstance(a, ast.arg)] for function in functions
    }
    for function, arguments in declared.items():
        if any(_covers(argument) for argument in arguments):
            return function
    # ``ast.walk`` is breadth-first, so the last match is the innermost function.
    found = None
    for function, arguments in declared.items():
        names = {argument.arg for argument in arguments}
        for statement in function.body:
            if any(isinstance(n, ast.Name) and n.id in names and _covers(n) for n in ast.walk(statement)):
                found = function
    return found
