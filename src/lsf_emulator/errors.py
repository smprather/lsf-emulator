"""Error types shared by the LSF emulator commands."""


class LsfError(Exception):
    """An LSF-style error carrying a user-facing message and exit code."""

    def __init__(self, message: str, exit_code: int = 255) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code

    def __str__(self) -> str:
        return self.message
