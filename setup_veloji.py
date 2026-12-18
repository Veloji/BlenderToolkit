"""Verify Veloji downloads in a new directory. No Veloji login or map access."""
import argparse
import base64
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.request import build_opener, HTTPRedirectHandler, Request
from urllib.parse import urlsplit
import zipfile

FINGERPRINT = "50cb9419f76c04da467ba4bcbd02d89db37e87d8eba511ef43da2d26e9fabf10"
KIT = "veloji-route-format-1.4.0.zip"
ADDON = "veloji_maps-0.3.0-windows-x64.zip"
SOURCE = "https://github.com/Veloji/BlenderToolkit/releases/download/v0.3.0/"
SITE = "https://veloji.com/routes"
KIT_SHA = "08885e54255a04ad6d49e3dfb587501e2ac75d7674e767d87fd3ba142065360c"
ADDON_SHA = "1bb7caa7a71f31093a85a1ebea121ec17b86da99d196e85b9739afde6cac9be6"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


class AssetRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        require(req.full_url.startswith(SOURCE) and target.scheme == "https"
                and target.netloc == "release-assets.githubusercontent.com", "Unexpected download redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, limit):
    request = Request(url, headers={"User-Agent": "Veloji-Setup/1", "Cache-Control": "no-cache"})
    with build_opener(AssetRedirect()).open(request, timeout=60) as result:
        require(result.status == 200, "Download unavailable")
        data = result.read(limit + 1)
        require(0 < len(data) <= limit, "Unexpected download length")
        return data


def field(page, name):
    hits = re.findall(r'data-veloji-' + re.escape(name) + r'="([^"]+)"', page)
    require(len(hits) == 1, "Missing or ambiguous verification data. Check the latest release on veloji.com/routes#creator-release.")
    return hits[0]


def verify(page, kit, addon=None):
    key = base64.b64decode(field(page, "key"), validate=True)
    require(digest(key) == FINGERPRINT == field(page, "key-sha256"), "Signing key changed. Review the release notice.")
    openssl = shutil.which("openssl", path=os.defpath)
    if os.name == "nt":
        git_ssl = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/usr/bin/openssl.exe"
        if git_ssl.is_file():
            openssl = str(git_ssl)
    require(openssl and Path(openssl).is_absolute(), "Install OpenSSL or Git for Windows and retry.")
    packages = [(kit, "guide-sha256", "signature", KIT_SHA)]
    if addon is not None:
        packages.append((addon, "blender-sha256", "blender-signature", ADDON_SHA))
    with tempfile.TemporaryDirectory() as tmp:
        keyfile = Path(tmp)/"public.der"
        keyfile.write_bytes(key)
        for data, hash_field, signature, expected in packages:
            require(digest(data) == field(page, hash_field) == expected, "Digest mismatch. Check the current installer version.")
            sig = Path(tmp)/"signature"
            sig.write_bytes(base64.b64decode(field(page, signature), validate=True))
            result = subprocess.run([openssl, "dgst", "-sha256", "-keyform", "DER", "-verify", str(keyfile),
                                     "-signature", str(sig)], input=data, capture_output=True, timeout=30, cwd=tmp)
            require(result.returncode == 0, "Signature verification failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="New folder for verified files")
    parser.add_argument("--scenery", action="store_true", help="Also download the signed Blender 5.3 Windows extension")
    parser.add_argument("--blender", type=Path, help="Absolute Blender 5.3 path to install in a separate profile")
    args = parser.parse_args()
    folder = args.folder.resolve()
    require(not folder.exists(), "Use a new empty destination name")
    if args.blender:
        require(args.blender.is_absolute() and args.blender.is_file() and os.name == "nt", "Choose Blender 5.3 on Windows")
    page = fetch(SITE, 8 << 20).decode("utf-8")
    require(digest(Path(__file__).read_bytes()) == field(page, "setup-sha256"), "Check the latest installer from Veloji")
    kit = fetch("https://mcp.veloji.com/guides/" + KIT, 4 << 20)
    addon = fetch(SOURCE + ADDON, 4 << 20) if args.scenery or args.blender else None
    verify(page, kit, addon)
    folder.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(io.BytesIO(kit)) as z:
        require(all(not Path(n).is_absolute() and ".." not in Path(n).parts and "\\" not in n and ":" not in n
                    for n in z.namelist()), "Unexpected entry in kit")
        z.extractall(folder/"kit")
    print("Verified Creator Kit 1.4.0 in", folder/"kit")
    if addon is not None:
        archive = folder / ADDON
        archive.write_bytes(addon)
        print("Verified Veloji Maps 0.3.0 at", archive)
    if args.blender:
        profile = folder/"profile"
        config = profile/"config"
        config.mkdir(parents=True)
        env = {k:v for k,v in os.environ.items() if not k.startswith("BLENDER_USER_")}
        env.update(BLENDER_USER_RESOURCES=str(profile), BLENDER_USER_CONFIG=str(config))
        require("Blender 5.3." in subprocess.check_output([str(args.blender), "--version"], env=env, text=True, timeout=25),
                "Use Blender 5.3")
        subprocess.run([str(args.blender), "--command", "extension", "install-file", "-r", "user_default",
                        "-e", str(archive)], check=True, env=env, timeout=120)
        print("Isolated profile ready. Reuse these variables for Blender commands.")
        print("BLENDER_USER_RESOURCES=" + str(profile))
        print("BLENDER_USER_CONFIG=" + str(config))


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit("Setup stopped (" + type(exc).__name__ + "). Check connectivity and the release page before retrying.")

