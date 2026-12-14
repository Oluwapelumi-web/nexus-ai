"""Explicit terminal-only owner device enrollment and recovery commands."""

from __future__ import annotations

import argparse
import sys

from api.owner_auth import OwnerDeviceError, OwnerDeviceStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage NEXUS owner-device pairing.")
    parser.add_argument(
        "command", choices=("issue-code", "revoke-device"),
        help="Issue a one-time code or revoke the registered owner device.",
    )
    args = parser.parse_args(argv)
    store = OwnerDeviceStore()
    try:
        if args.command == "issue-code":
            code = store.issue_enrollment_code()
            print("One-time owner device code (expires in 10 minutes):", flush=True)
            print(code, flush=True)
            return 0
        revoked = store.revoke_registered_device()
        print("Owner device revoked." if revoked else "No active owner device was registered.")
        return 0
    except OwnerDeviceError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
