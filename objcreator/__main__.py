"""python -m objcreator [file] -> local web app (server + browser).  --selftest [file] -> headless check, exit code."""
import sys


def _main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--selftest":
        from objcreator.selftest import run
        return run(sys.argv[2:])
    from objcreator.server.app import main
    return main(sys.argv[1:])


if __name__ == "__main__":
    # Frozen exe: ProcessPoolExecutor workers re-launch this exe; freeze_support() makes them
    # run the worker job and exit instead of re-running the app (no-op when not frozen).
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(_main())
