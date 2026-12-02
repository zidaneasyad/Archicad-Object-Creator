"""Object Creator UI (PySide6 + pyvistaqt)."""


def main(argv=None) -> int:
    from .window import run
    return run(argv)


__all__ = ["main"]
