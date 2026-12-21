"""bmod: modify pending jobs in the LSF emulator."""

import sys
from dataclasses import dataclass

from ..client import call
from ..config import Roots, load_settings, memory_to_mb
from ..errors import LsfError
from .bsub import (
    parse_memory,
    parse_pending_limit,
    parse_resource_requirement,
    parse_runtime_limit,
)
from .common import parse_job_ids, parse_options, run_main

_VALUE_OPTIONS = {
    "-J", "-q", "-n", "-R", "-M", "-W", "-ptl", "-o", "-oo", "-e", "-eo",
    "-P", "-i", "-sp", "-w",
}
_STREAM_CONFLICTS = (
    frozenset({"-o", "-oo"}),
    frozenset({"-e", "-eo"}),
)


@dataclass(frozen=True)
class BmodOptions:
    """Job IDs plus the raw modification values, still in submitted units."""

    ids: tuple[tuple[int, int | None], ...]
    values: dict[str, str]


def _int(text: str, option: str) -> int:
    try:
        return int(text)
    except ValueError:
        raise LsfError(f"Invalid value <{text}> for {option}.") from None


def _positive_int(text: str, option: str) -> int:
    value = _int(text, option)
    if value <= 0:
        raise LsfError(f"Invalid value <{text}> for {option}.")
    return value


def parse_bmod(argv: list[str]) -> BmodOptions:
    """One bmod command line: job IDs and raw modification values.

    Memory values stay in their submitted unit here; :func:`build_fields`
    converts them with the configured unit, as bsub does.
    """
    values, flags, names = parse_options(
        argv, flag_options={"-ptln"}, value_options=_VALUE_OPTIONS,
        conflicts=_STREAM_CONFLICTS,
    )
    if "-ptln" in flags:
        values.pop("-ptl", None)
        values["-ptl"] = ""
    if not values:
        raise LsfError("No modification specified.")
    return BmodOptions(ids=parse_job_ids(names), values=values)


def build_fields(values: dict[str, str], unit: str) -> dict[str, object]:
    """The daemon field map for one bmod command line."""
    fields: dict[str, object] = {}
    if "-J" in values:
        fields["name"] = values["-J"]
    if "-q" in values:
        fields["queue"] = values["-q"]
    if "-n" in values:
        fields["slots"] = _positive_int(values["-n"], "-n")
    if "-R" in values:
        memory, mem_unit = parse_resource_requirement(values["-R"])
        fields["mem_request_mb"] = memory_to_mb(memory, mem_unit or unit)
        fields["resource_requirement"] = values["-R"]
    if "-M" in values:
        try:
            limit, limit_unit = parse_memory(values["-M"])
        except ValueError:
            raise LsfError(f"Invalid value <{values['-M']}> for -M.") from None
        if limit <= 0:
            raise LsfError(f"Invalid value <{values['-M']}> for -M.")
        fields["mem_limit_mb"] = memory_to_mb(limit, limit_unit or unit)
    if "-W" in values:
        # A zero runtime limit clears the previous one, as at submission.
        try:
            fields["runtime_limit_s"] = parse_runtime_limit(values["-W"]) or None
        except LsfError:
            raise LsfError(f"Invalid runtime limit {values['-W']}.") from None
    if "-ptl" in values:
        if not values["-ptl"]:
            fields["pending_limit_s"] = None
        else:
            try:
                fields["pending_limit_s"] = parse_pending_limit(values["-ptl"])
            except LsfError:
                raise LsfError(
                    f"Invalid pending time limit {values['-ptl']}."
                ) from None
    if "-oo" in values:
        fields["stdout"] = values["-oo"]
        fields["stdout_overwrite"] = True
    elif "-o" in values:
        fields["stdout"] = values["-o"]
        fields["stdout_overwrite"] = False
    if "-eo" in values:
        fields["stderr"] = values["-eo"]
        fields["stderr_overwrite"] = True
    elif "-e" in values:
        fields["stderr"] = values["-e"]
        fields["stderr_overwrite"] = False
    if "-P" in values:
        fields["project"] = values["-P"]
    if "-i" in values:
        fields["stdin"] = values["-i"]
    if "-sp" in values:
        fields["priority"] = _int(values["-sp"], "-sp")
    if "-w" in values:
        fields["dependencies"] = values["-w"]
    return fields


def main(argv: list[str] | None = None) -> int:
    return run_main(_bmod)


def _bmod(argv: list[str]) -> int:
    opts = parse_bmod(argv)
    if not opts.ids:
        raise LsfError("No job ID specified.")
    roots = Roots.discover()
    fields = build_fields(opts.values, load_settings(roots).unit_for_limits)
    result = call(roots, "modify", ids=[list(pair) for pair in opts.ids], fields=fields)
    for display in result["modified"]:
        print(f"Job <{display}> is modified")
    for display in result["not_modified"]:
        print(f"Job <{display}> is not modified.", file=sys.stderr)
    for display in result["not_found"]:
        print(f"Job <{display}> is not found", file=sys.stderr)
    return 0 if result["modified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
