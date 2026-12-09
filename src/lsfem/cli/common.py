"""Plumbing shared by the LSF-like command-line clients."""

import sys
from collections.abc import Callable, Iterable

from ..errors import LsfError


def run_main(fn: Callable[[list[str]], int]) -> int:
    """Run ``fn`` on the process arguments, reporting LSF errors as LSF does."""
    try:
        return fn(sys.argv[1:])
    except LsfError as exc:
        print(exc.message, file=sys.stderr)
        return exc.exit_code
    except BrokenPipeError:
        return 1


def parse_job_ids(tokens: Iterable[str]) -> tuple[tuple[int, int | None], ...]:
    """Job selectors from the command line.

    ``123`` selects every element of submission 123, ``123[4]`` one element,
    and ``123[1-3]`` several; each becomes ``(id, index-or-None)``.
    """
    ids: list[tuple[int, int | None]] = []
    for token in tokens:
        text = token.strip()
        try:
            if text.endswith("]") and "[" in text:
                id_text, _, rest = text.partition("[")
                job_id = int(id_text)
                index_text = rest[:-1]
                if "-" in index_text:
                    start_text, _, end_text = index_text.partition("-")
                    start, end = int(start_text), int(end_text)
                    if end < start:
                        raise ValueError(text)
                    ids.extend((job_id, index) for index in range(start, end + 1))
                else:
                    ids.append((job_id, int(index_text)))
            else:
                ids.append((int(text), None))
        except ValueError:
            raise LsfError(f"Bad job ID <{text}>.") from None
    return tuple(ids)


def missing_job_ids(
    requested: Iterable[tuple[int, int | None]],
    found: Iterable[tuple[int, int]],
) -> list[tuple[int, int | None]]:
    """The selectors in ``requested`` with no match among ``found`` elements.

    A selector without an index matches any element of that job.
    """
    available = set(found)
    matching_ids = {job_id for job_id, _ in available}
    return [
        (job_id, index)
        for job_id, index in dict.fromkeys(requested)
        if (
            (index is not None and (job_id, index) not in available)
            or (index is None and job_id not in matching_ids)
        )
    ]


def format_job_selector(job_id: int, index: int | None) -> str:
    """A job selector as LSF displays it: ``12`` or ``12[4]``."""
    return str(job_id) if index is None else f"{job_id}[{index}]"
