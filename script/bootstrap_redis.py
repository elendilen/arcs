#!/usr/bin/env python3
"""Extract verified Ubuntu Redis binaries locally; never install a system service."""
from pathlib import Path
import hashlib
import json
import subprocess
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / ".deps/redis"
PACKAGES = ["redis-tools", "redis-server", "libjemalloc2", "liblua5.1-0",
            "liblzf1", "lua-bitop", "lua-cjson"]


def main():
    DEST.mkdir(parents=True, exist_ok=True)
    records = []
    for package in PACKAGES:
        text = subprocess.check_output(["apt-cache", "show", package], text=True)
        paragraphs = text.strip().split("\n\n")
        fields = {}
        for paragraph in paragraphs:
            candidate = dict(line.split(": ", 1) for line in paragraph.splitlines()
                             if ": " in line and not line.startswith(" "))
            if all(key in candidate for key in ["Filename", "SHA256", "Version"]):
                fields = candidate
                break
        if not fields:
            raise RuntimeError(f"apt metadata missing for {package}")
        filename = Path(fields["Filename"]).name
        output = DEST / filename
        used_url = "https://archive.ubuntu.com/ubuntu/" + fields["Filename"]
        if not output.exists():
            alternatives = [used_url, "https://security.ubuntu.com/ubuntu/" + fields["Filename"],
                            "https://launchpad.net/ubuntu/+archive/primary/+files/" + filename]
            last_error = None
            for url in alternatives:
                try:
                    with urllib.request.urlopen(url, timeout=30) as response:
                        data = response.read()
                    if hashlib.sha256(data).hexdigest() != fields["SHA256"]:
                        raise RuntimeError(f"SHA256 mismatch: {package}")
                    output.write_bytes(data)
                    used_url = url
                    break
                except Exception as error:
                    last_error = error
            else:
                raise RuntimeError(f"cannot download {package}: {last_error}")
        digest = hashlib.sha256(output.read_bytes()).hexdigest()
        if digest != fields["SHA256"]:
            raise RuntimeError(f"cached package SHA256 mismatch: {package}")
        subprocess.run(["dpkg-deb", "-x", str(output), str(DEST)], check=True)
        records.append({"package": package, "version": fields["Version"],
                        "url": used_url, "sha256": digest})
        print(f"Ready: {package} {fields['Version']}", flush=True)
    (DEST / "source.json").write_text(json.dumps(records, indent=2) + "\n")
    print(f"Redis extracted to {DEST}; no system packages or services changed.")


if __name__ == "__main__":
    main()
