"""Phase 0 verification: discover the broker's DXY (US Dollar Index) symbol.

Scans all available symbols for exact DXY candidates and any symbol whose
description mentions "dollar index". Prints exact names plus selectability.
The exact symbol name is recorded for the Phase 4 TimesFM multivariate input.
"""

import sys

import MetaTrader5 as mt5  # noqa: N813
from mt5_session import mt5_session

EXACT_CANDIDATES = ["DXY", "USDX", "USDX.", "DX", "DX.", "USDIDX", "DXYUSD", "DXUSD"]


def main() -> int:
    with mt5_session():
        all_symbols = mt5.symbols_get()
        if all_symbols is None:
            print(f"Failed to list symbols: {mt5.last_error()}")
            return 1

        {s.name.upper(): s for s in all_symbols}
        candidates = {
            s.name: s
            for s in all_symbols
            if s.name.upper() in EXACT_CANDIDATES
            or "DOLLAR INDEX" in (s.description or "").upper()
            or "USD INDEX" in (s.description or "").upper()
        }

        if not candidates:
            print("No exact DXY-like symbols found. Full symbol list count:", len(all_symbols))
            print("Sample of available symbol paths:")
            for path in sorted({s.path for s in all_symbols})[:40]:
                print(f"  {path}")
            return 1

        print(f"{len(candidates)} candidate symbol(s) found:\n")
        for s in candidates.values():
            status = "visible" if s.visible else "hidden"
            selected = ""
            if not s.visible:
                if mt5.symbol_select(s.name, True):
                    selected = " | NOW SELECTED"
                else:
                    selected = f" | select FAILED: {mt5.last_error()}"
            print(
                f"  {s.name:20s} | path={s.path} | digits={s.digits} | "
                f"desc={s.description!r} | {status}{selected}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
