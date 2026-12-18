"""Refresh spec/empowsec-api.yaml from the public OpenAPI description.

    python scripts/update_spec.py            # download and replace
    python scripts/update_spec.py --check    # exit 1 when the copy in the repository is out of date

After an update, run the tests: ``tests/test_spec.py`` checks that the operations this tool calls
are still described the same way and that the test fakes still answer like the API.
"""

from __future__ import annotations

import argparse
import sys
import urllib.request
from pathlib import Path

SPEC_URL = "https://app.empowsec.com/docs/api/openapi.yaml"
SPEC_FILE = Path(__file__).resolve().parent.parent / "spec" / "empowsec-api.yaml"


def download(url: str = SPEC_URL, timeout: float = 30.0) -> bytes:
    if not url.startswith("https://"):
        raise ValueError("The spec URL must use https://")
    request = urllib.request.Request(
        url, headers={"Accept": "application/yaml", "User-Agent": "empowsec-directory-sync"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        content: bytes = response.read()
    if not content.lstrip().startswith((b"#", b"openapi:")):
        raise ValueError("The answer does not look like an OpenAPI YAML document")
    return content.replace(b"\r\n", b"\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh the OpenAPI description.")
    parser.add_argument("--url", default=SPEC_URL)
    parser.add_argument("--check", action="store_true", help="only report whether the local copy is current")
    args = parser.parse_args(argv)

    content = download(args.url)
    current = SPEC_FILE.read_bytes() if SPEC_FILE.exists() else b""
    if content == current:
        print(f"{SPEC_FILE.name} is up to date")
        return 0
    if args.check:
        print(f"{SPEC_FILE.name} differs from {args.url}", file=sys.stderr)
        return 1
    SPEC_FILE.write_bytes(content)
    print(f"Updated {SPEC_FILE.name} from {args.url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
