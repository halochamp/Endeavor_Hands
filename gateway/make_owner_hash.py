"""Generate a scrypt owner-password hash for the production OAuth gateway.

The password is read with getpass and never echoed or written to disk. Copy only
the resulting hash into ENDEAVOR_OWNER_PASSWORD_HASH.
"""
from __future__ import annotations

import getpass

from gateway_security import make_password_hash


def main() -> None:
    first = getpass.getpass("Owner password: ")
    second = getpass.getpass("Repeat owner password: ")
    if first != second:
        raise SystemExit("passwords do not match")
    if len(first) < 14:
        raise SystemExit("use an owner password of at least 14 characters")
    print(make_password_hash(first))


if __name__ == "__main__":
    main()
