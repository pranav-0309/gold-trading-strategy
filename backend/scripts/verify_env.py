"""Phase 0 verification: environment check (Python, Node, MT5 terminal, MetaTrader5 package)."""

import os
import shutil
import sys
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent

DEFAULT_TERMINAL_PATH = r"C:\Program Files\MetaTrader 5\terminal64.exe"


def check_python() -> bool:
    version = sys.version_info
    ok = version >= (3, 11)
    print(
        f"[{'OK' if ok else 'FAIL'}] Python {version.major}.{version.minor}.{version.micro}"
        f" (requires >= 3.11)"
    )
    return ok


def check_node() -> bool:
    ok = shutil.which("node") is not None and shutil.which("npm") is not None
    if ok:
        print("[OK] Node and npm are on PATH")
    else:
        print("[FAIL] Node/npm not found on PATH")
    return ok


def check_metatrader_package() -> bool:
    try:
        import MetaTrader5

        print(f"[OK] MetaTrader5 Python package version {MetaTrader5.__version__}")
        return True
    except ImportError as exc:
        print(f"[FAIL] MetaTrader5 package import failed: {exc}")
        return False


def check_mt5_terminal() -> bool:
    load_dotenv(BACKEND_DIR / ".env")
    path = os.environ.get("MT5_TERMINAL_PATH", DEFAULT_TERMINAL_PATH)
    ok = Path(path).is_file()
    print(f"[{'OK' if ok else 'FAIL'}] MT5 terminal {'found' if ok else 'NOT found'} at: {path}")
    return ok


def main() -> int:
    results = [
        check_python(),
        check_node(),
        check_metatrader_package(),
        check_mt5_terminal(),
    ]
    passed = all(results)
    print("\nResult:", "ALL CHECKS PASSED" if passed else "SOME CHECKS FAILED")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
