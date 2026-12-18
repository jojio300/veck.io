#!/usr/bin/env python3
import hashlib
import html
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

OFFICIAL_URL = "https://veck.io/"
ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"


def fetch(url):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "VeckMirrorUpdater/1.0",
            "Cache-Control": "no-cache",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def text_fetch(url):
    return fetch(url).decode("utf-8", errors="replace")


def safe_join(base_url, href):
    return urllib.parse.urljoin(base_url, html.unescape(href))


def basenames(page, suffixes):
    names = set()
    for match in re.findall(r"""["']([^"'<>?#]+)["']""", page):
        path = urllib.parse.urlsplit(match).path
        name = path.rsplit("/", 1)[-1]
        if any(name.endswith(suffix) for suffix in suffixes):
            names.add(name)
    return names


def mirror_file(url, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    data = fetch(url)
    if not data:
        raise RuntimeError("Downloaded an empty file: " + url)
    destination.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def mirror_directory(base_url, destination):
    visited = set()
    downloaded = set()

    def walk(url, dest):
        url = url.rstrip("/") + "/"
        if url in visited:
            return
        visited.add(url)
        try:
            listing = text_fetch(url)
        except Exception:
            return
        hrefs = re.findall(r"""href\s*=\s*["']([^"'#]+)["']""", listing, flags=re.I)
        if not hrefs:
            return

        for href in hrefs:
            lower = href.lower()
            if lower in ("../", "./") or href.startswith("?"):
                continue
            child_url = safe_join(url, href)
            if urllib.parse.urlsplit(child_url).netloc != urllib.parse.urlsplit(base_url).netloc:
                continue

            base_path = urllib.parse.unquote(urllib.parse.urlsplit(base_url).path).rstrip("/")
            child_path = urllib.parse.unquote(urllib.parse.urlsplit(child_url).path)
            if not child_path.startswith(base_path + "/"):
                continue
            relative = child_path[len(base_path):].strip("/")
            if not relative:
                continue

            child_dest = dest.joinpath(*relative.split("/"))
            if href.endswith("/") or lower.endswith("/"):
                walk(child_url, child_dest)
            else:
                mirror_file(child_url, child_dest)
                downloaded.add(relative)

    walk(base_url, destination)
    return downloaded


def replace_one(text, pattern, replacement, label):
    updated, count = re.subn(pattern, replacement, text)
    if count == 0:
        raise RuntimeError("Could not update " + label + " in site/index.html")
    return updated


def main():
    official = text_fetch(OFFICIAL_URL)

    build_names = basenames(
        official,
        (".loader.js", ".framework.js", ".data", ".wasm"),
    )
    loader_names = basenames(official, (".loader.js",))
    if not loader_names:
        raise RuntimeError("The official page does not expose a Unity loader")
    required_suffixes = (".loader.js", ".framework.js", ".data", ".wasm")
    if not all(
        any(name.endswith(suffix) for name in build_names)
        for suffix in required_suffixes
    ):
        raise RuntimeError("The official page is missing one or more Unity build files")

    version_match = re.search(
        r"""(?:productVersion|version)\s*[:=]\s*["']([^"']+)["']""",
        official,
        flags=re.I,
    )
    version = version_match.group(1) if version_match else ""
    if not version:
        version_match = re.search(r"/(?:aa|v)?(\d+(?:\.\d+)+)/", official)
        version = version_match.group(1) if version_match else "unknown"

    streaming_match = re.search(
        r"""(?:streamingAssetsUrl|StreamingAssets)\s*[:=,]\s*["']([^"']*StreamingAssets[^"']*)["']""",
        official,
        flags=re.I,
    )
    if streaming_match:
        streaming_url = streaming_match.group(1)
    else:
        streaming_url = OFFICIAL_URL.rstrip("/") + "/StreamingAssets/"

    if "://" not in streaming_url:
        streaming_url = urllib.parse.urljoin(OFFICIAL_URL, streaming_url)
    if not streaming_url.endswith("/"):
        streaming_url += "/"

    temp_root = Path(tempfile.mkdtemp(prefix="veck-mirror-", dir=str(ROOT)))
    temp_build = temp_root / "Build"
    temp_streaming = temp_root / "StreamingAssets"
    temp_build.mkdir()
    temp_streaming.mkdir()

    try:
        hashes = {}
        for name in sorted(build_names):
            url = urllib.parse.urljoin(
                OFFICIAL_URL,
                "Build/" + urllib.parse.quote(name),
            )
            hashes[name] = mirror_file(url, temp_build / name)

        streaming_files = mirror_directory(streaming_url, temp_streaming)
        if not (temp_streaming / "settings.json").exists():
            try:
                mirror_file(
                    urllib.parse.urljoin(streaming_url, "settings.json"),
                    temp_streaming / "settings.json",
                )
            except Exception:
                pass
        if not (temp_streaming / "catalog.bin").exists():
            try:
                mirror_file(
                    urllib.parse.urljoin(streaming_url, "catalog.bin"),
                    temp_streaming / "catalog.bin",
                )
            except Exception:
                pass

        for catalog_name in ("catalog.bin", "catalog.json"):
            catalog_path = temp_streaming / catalog_name
            if not catalog_path.exists():
                continue
            catalog_data = catalog_path.read_bytes()
            bundle_names = set(re.findall(
                rb"([A-Za-z0-9_.-]+\.bundle)",
                catalog_data,
            ))
            for raw_name in bundle_names:
                bundle_name = raw_name.decode("ascii", errors="ignore")
                bundle_path = temp_streaming / bundle_name
                if bundle_path.exists():
                    continue
                try:
                    mirror_file(
                        urllib.parse.urljoin(streaming_url, bundle_name),
                        bundle_path,
                    )
                except Exception:
                    pass

        if not temp_build.joinpath(next(name for name in build_names if name.endswith(".loader.js"))).exists():
            raise RuntimeError("Unity loader download failed")

        old_build_names = {path.name for path in (SITE / "Build").glob("*") if path.is_file()}
        index_path = SITE / "index.html"
        index = index_path.read_text(encoding="utf-8")
        for old_name in old_build_names:
            for new_name in build_names:
                if (
                    old_name.endswith(".loader.js")
                    and new_name.endswith(".loader.js")
                    or old_name.endswith(".framework.js")
                    and new_name.endswith(".framework.js")
                    or old_name.endswith(".data")
                    and new_name.endswith(".data")
                    or old_name.endswith(".wasm")
                    and new_name.endswith(".wasm")
                ):
                    index = index.replace(old_name, new_name)
                    break

        index = re.sub(
            r"""<meta\s+name=["']veck-build["'][^>]*>""",
            '<meta name="veck-build" content="' + version + '">',
            index,
            flags=re.I,
        )
        if not re.search(r"""<meta\s+name=["']veck-build["']""", index, flags=re.I):
            index = index.replace(
                "<head>",
                '<head>\n  <meta name="veck-build" content="' + version + '">',
                1,
            )
        index = re.sub(
            r"""(\bproductVersion:\s*["'])[^"']*(["'])""",
            lambda match: match.group(1) + version + match.group(2),
            index,
        )

        old_streaming_dirs = {
            path.name
            for path in (SITE / "StreamingAssets").glob("**")
            if path.is_dir() and re.match(r"^aa\d", path.name)
        }
        streaming_segment = urllib.parse.urlsplit(streaming_url).path.strip("/").split("/")[-1]
        for old_dir in old_streaming_dirs:
            if old_dir != streaming_segment:
                index = index.replace(old_dir, streaming_segment)

        replace_directory(SITE / "Build", temp_build)
        replace_directory(SITE / "StreamingAssets", temp_streaming)
        index_path.write_text(index, encoding="utf-8")

        manifest = {
            "version": version,
            "streamingAssets": streaming_segment,
            "build": {
                name: {"sha256": digest}
                for name, digest in sorted(hashes.items())
            },
        }
        (SITE / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(
            "Updated mirror to official build "
            + version
            + " (" + ", ".join(sorted(build_names)) + ")"
        )
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


def replace_directory(destination, source):
    backup = destination.with_name(destination.name + ".previous")
    if backup.exists():
        shutil.rmtree(backup)
    if destination.exists():
        destination.rename(backup)
    source.rename(destination)
    if backup.exists():
        shutil.rmtree(backup)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("update-mirror: " + str(error), file=sys.stderr)
        raise
