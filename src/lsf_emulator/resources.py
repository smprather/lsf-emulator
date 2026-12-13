"""Parse LSF resource sections and evaluate host selection expressions."""

import ast
import math
import operator
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache

from .config import HostConfig
from .errors import LsfError

_SYNTAX = "Bad resource requirement syntax. Job not submitted."
_SECTION = re.compile(r"""\s*([A-Za-z]+)\s*\[((?:[^\[\]'"]|'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")*)\]""")
_SECTION_NAMES = {"select", "rusage", "span", "order", "same"}
_TOKEN = re.compile(
    r"""\s*(&&|\|\||!=|==|<=|>=|[!()=<>]|'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|[\w.:-]+)"""
)
_ATTRIBUTES = {"type", "model", "ncpus", "maxmem", "osrel"}
_STRING_ATTRIBUTES = {"type", "model"}
_COMPARISONS = {
    "=": operator.eq, "==": operator.eq, "!=": operator.ne,
    "<": operator.lt, ">": operator.gt, "<=": operator.le, ">=": operator.ge,
}
Values = Mapping[str, str | int | bool]
Predicate = Callable[[Values], bool]


def resource_sections(text: str) -> list[tuple[str, str]]:
    sections = []
    text = text.strip()
    pos = 0
    while pos < len(text):
        match = _SECTION.match(text, pos)
        if not match or match[1].lower() not in _SECTION_NAMES:
            raise LsfError(_SYNTAX)
        sections.append((match[1].lower(), match[2].strip()))
        pos = match.end()
    return sections


@dataclass(frozen=True)
class Selection:
    predicates: tuple[Predicate, ...]
    names: frozenset[str]

    def matches(self, host: HostConfig) -> bool:
        values: dict[str, str | int | bool] = dict.fromkeys(host.resources, True)
        values.update(
            type=host.host_type, model=host.model, ncpus=host.ncpus,
            maxmem=host.memory_mb, osrel=host.osrel,
        )
        return all(predicate(values) for predicate in self.predicates)


@lru_cache(maxsize=256)
def selection(requirements: str) -> Selection:
    names: set[str] = set()
    predicates = []
    try:
        for section, expression in resource_sections(requirements):
            if section == "select":
                parser = _SelectParser(expression)
                predicates.append(parser.parse())
                names.update(parser.names)
    except (ValueError, SyntaxError, RecursionError):
        raise LsfError(_SYNTAX) from None
    return Selection(tuple(predicates), frozenset(names))


def validate_selection(requirements: str, hosts: tuple[HostConfig, ...]) -> None:
    known = _ATTRIBUTES.union(*(host.resources for host in hosts))
    unknown = selection(requirements).names - known
    if unknown:
        raise LsfError(f"<{min(unknown)}>: Unknown resource name. Job not submitted.")


class _SelectParser:
    def __init__(self, text: str) -> None:
        self.tokens = []
        pos = 0
        while pos < len(text):
            match = _TOKEN.match(text, pos)
            if match is None:
                raise LsfError(_SYNTAX)
            self.tokens.append(match[1])
            pos = match.end()
        self.pos = 0
        self.names: set[str] = set()

    def parse(self) -> Predicate:
        predicate = self._or()
        if self._peek():
            raise LsfError(_SYNTAX)
        return predicate

    def _peek(self) -> str:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else ""

    def _accept(self, token: str) -> bool:
        if self._peek() != token:
            return False
        self.pos += 1
        return True

    def _or(self) -> Predicate:
        operands = [self._and()]
        while self._accept("||"):
            operands.append(self._and())
        return operands[0] if len(operands) == 1 else lambda values: any(
            operand(values) for operand in operands
        )

    def _and(self) -> Predicate:
        operands = [self._unary()]
        while self._accept("&&"):
            operands.append(self._unary())
        return operands[0] if len(operands) == 1 else lambda values: all(
            operand(values) for operand in operands
        )

    def _unary(self) -> Predicate:
        if self._accept("!"):
            operand = self._unary()
            return lambda values: not operand(values)
        if self._accept("("):
            operand = self._or()
            if not self._accept(")"):
                raise LsfError(_SYNTAX)
            return operand
        return self._comparison()

    def _comparison(self) -> Predicate:
        name = self._peek()
        if not re.fullmatch(r"[A-Za-z_][\w.-]*", name):
            raise LsfError(_SYNTAX)
        self.pos += 1
        self.names.add(name)
        op = _COMPARISONS.get(self._peek())
        if op is None:
            return lambda values: bool(values.get(name))
        self.pos += 1
        raw = self._peek()
        if not raw or raw in _COMPARISONS or raw in {"(", ")", "!", "&&", "||"}:
            raise LsfError(_SYNTAX)
        self.pos += 1
        if name in _STRING_ATTRIBUTES:
            value = ast.literal_eval(raw) if raw.startswith(("'", '"')) else raw
        else:
            value = float(raw)
            if not math.isfinite(value):
                raise LsfError(_SYNTAX)
        return lambda values: op(values.get(name, False), value)
