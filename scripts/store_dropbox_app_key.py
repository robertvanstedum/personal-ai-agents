#!/usr/bin/env python3
"""Store the Dropbox App key in macOS Keychain. Does not print the value.

Same pattern as store_api_key.py / store_x_oauth2.py.
Service: dropbox
Account: app_key
SSM (later, not written here): /minimoi/production/minimoi_dropbox_app_key

Usage:
    python3 scripts/store_dropbox_app_key.py
"""
import getpass
import sys

import keyring

SERVICE = "dropbox"
ACCOUNT = "app_key"


def main():
    print("Dropbox App key → macOS Keychain")
    print(f"Service: {SERVICE}")
    print(f"Account: {ACCOUNT}")
    print("Paste the App key (not App secret). Input is hidden.")
    value = getpass.getpass("App key: ").strip()
    if not value or "\n" in value or len(value) < 8:
        print("refused: empty or too short", file=sys.stderr)
        return 2
    keyring.set_password(SERVICE, ACCOUNT, value)
    stored = keyring.get_password(SERVICE, ACCOUNT)
    if stored != value:
        print("refused: keychain did not keep the value", file=sys.stderr)
        return 3
    print(f"stored ({len(value)} characters). Staging Dropbox flag is still off.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
