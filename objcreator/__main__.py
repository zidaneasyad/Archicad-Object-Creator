"""python -m objcreator [file] -> opens the Object Creator window.  --selftest [file] -> headless check, exit code."""
import sys


def _main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--selftest":
        from objcreator.selftest import run
        return run(sys.argv[2:])
    from objcreator.ui import main
    return main()


if __name__ == "__main__":
    # Frozen exe: ProcessPoolExecutor workers re-launch this exe; freeze_support() makes them
    # run the worker job and exit instead of re-running the app (no-op when not frozen).
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(_main())
