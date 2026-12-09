"""Entry point for PyInstaller macOS .app bundle."""
import multiprocessing

from advisor.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main(["desktop"]))
