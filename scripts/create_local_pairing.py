#!/usr/bin/env python3
"""Create a private Raspberry EnvironmentFile for Android LAN access."""

import argparse
import ipaddress
import os
from pathlib import Path
from secrets import token_urlsafe


PREFIX = "GREENHOUSE_BRIDGE_LOCAL_"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--network", type=ipaddress.IPv4Network, required=True)
    parser.add_argument("--show-code", action="store_true", help="Display the secret only on a private terminal")
    args = parser.parse_args()
    if not args.network.is_private or args.network.prefixlen < 16:
        parser.error("Choose the private IPv4 subnet used by the greenhouse Wi-Fi")
    config = args.env_file.expanduser()
    if args.show_code:
        if config.is_symlink() or not config.is_file() or config.stat().st_mode & 0o077:
            parser.error("Expected a private, existing regular environment file")
        values = dict(line.split("=", 1) for line in config.read_text().splitlines() if "=" in line)
        print(values[PREFIX + "APP_TO_PI_KEY_B64"] + ":" + values[PREFIX + "PI_TO_APP_KEY_B64"])
        return
    config.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(config, flags, 0o600), "w", encoding="ascii") as file:
        file.write(
            f"{PREFIX}ACCESS_ENABLED=1\n"
            f"{PREFIX}ACCESS_NETWORK={args.network}\n"
            f"{PREFIX}APP_TO_PI_KEY_B64={token_urlsafe(32)}\n"
            f"{PREFIX}PI_TO_APP_KEY_B64={token_urlsafe(32)}\n"
        )
    print(f"Created private EnvironmentFile {config}")


if __name__ == "__main__":
    main()
