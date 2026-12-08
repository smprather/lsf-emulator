"""LSF file-pattern substitution for output, error, input and cwd paths."""

import re

_PATTERN = re.compile(r"%([JIPUG])")


def substitute(
    path: str,
    *,
    job_id: int,
    index: int,
    project: str = "",
    user: str = "",
    group: str = "",
) -> str:
    """Replace LSF ``%`` patterns in ``path``; unknown patterns stay literal."""
    values = {
        "J": str(job_id),
        "I": str(index),
        "P": project,
        "U": user,
        "G": group,
    }
    return _PATTERN.sub(lambda match: values[match.group(1)], path)
