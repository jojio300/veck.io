#!/usr/bin/env python3
import hashlib
import html
import json
import os
import re
import shutil
import sys
import subprocess
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

OFFICIAL_URL = "https://veck.io/"
ASSET_HOSTS = {"veck.io", "www.veck.io", "files.veck.io"}
ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"


def fetch(url):
    return fetch_response(url)[0]


def fetch_response(url):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "VeckMirrorUpdater/1.0",
            "Cache-Control": "no-cache",
            "Accept-Encoding": "identity",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read(), response.status, response.headers


def text_fetch(url):
    return fetch(url).decode("utf-8", errors="replace")


def safe_join(base_url, href):
    return urllib.parse.urljoin(base_url, html.unescape(href))


def basenames(page, suffixes):
    names = set()
    for suffix in suffixes:
        pattern = r"([A-Za-z0-9_-]+" + re.escape(suffix) + r")(?![A-Za-z0-9.-])"
        names.update(re.findall(pattern, page))
    return names


def linked_scripts(page, page_url):
    urls = set()
    for source in re.findall(
        r"""<script\b[^>]*?\bsrc\s*=\s*["']([^"']+)["']""",
        page,
        flags=re.I,
    ):
        url = urllib.parse.urljoin(page_url, html.unescape(source))
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or parsed.hostname not in ASSET_HOSTS:
            continue
        if parsed.path.lower().endswith(".js"):
            urls.add(url)
    return urls


def discover_documents(official):
    documents = [("official page", official)]
    pending = linked_scripts(official, OFFICIAL_URL)
    checked = set()

    while pending and len(checked) < 20:
        url = pending.pop()
        if url in checked:
            continue
        checked.add(url)
        try:
            script = text_fetch(url)
        except Exception as error:
            print("Could not inspect official script " + url + ": " + str(error))
            continue
        if len(script) > 8_000_000:
            print("Skipping large official script " + url)
            continue
        documents.append((url, script))
        pending.update(linked_scripts(script, url) - checked)

    return documents, sorted(checked)


def load_unity_loaders(documents):
    loader_names = set()
    referenced_urls = []
    for source_url, content in documents:
        for value in re.findall(r"""["']([^"'<>?#]+\.loader\.js(?:\?[^"']*)?)["']""", content):
            url = urllib.parse.urljoin(source_url, html.unescape(value))
            parsed = urllib.parse.urlsplit(url)
            if parsed.hostname in ASSET_HOSTS:
                referenced_urls.append(url)
                loader_names.add(urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1]))

    candidates = list(dict.fromkeys(referenced_urls))
    for name in sorted(loader_names):
        candidates.append(urllib.parse.urljoin(
            OFFICIAL_URL,
            "Build/" + urllib.parse.quote(name),
        ))

    loaded = set()
    for url in dict.fromkeys(candidates):
        try:
            script = text_fetch(url)
        except Exception as error:
            print("Could not inspect Unity loader " + url + ": " + str(error))
            continue
        assets = basenames(script, (".loader.js", ".framework.js", ".data", ".wasm"))
        print(
            "Inspected Unity loader "
            + url
            + " ("
            + str(len(script))
            + " chars): "
            + ", ".join(sorted(assets))
        )
        if ".framework.js" in script or ".wasm" in script or ".data" in script:
            documents.append((url, script))
            loaded.add(url)
    return documents, sorted(loaded)


def mirror_file(url, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    data = fetch(url)
    if not data:
        raise RuntimeError("Downloaded an empty file: " + url)
    destination.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def mirror_build_file(url, remote_name, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    data, status, headers = fetch_response(url)
    if not data:
        raise RuntimeError("Downloaded an empty file: " + url)
    if remote_name.endswith(".br"):
        content_type = (headers.get("Content-Type") or "").lower()
        already_decoded = (
            remote_name.endswith(".framework.js.br")
            and ("javascript" in content_type or "ecmascript" in content_type)
        ) or (
            remote_name.endswith(".wasm.br")
            and data.startswith(b"\x00asm")
        ) or (
            remote_name.endswith(".data.br")
            and data.startswith(b"UnityWebData")
        )
        if not already_decoded:
            result = subprocess.run(
                [
                    "node",
                    "-e",
                    "const fs=require('node:fs');const z=require('node:zlib');"
                    "process.stdout.write(z.brotliDecompressSync(fs.readFileSync(0)));",
                ],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            if result.returncode:
                raise RuntimeError(
                    "Could not decompress Brotli build file "
                    + remote_name
                    + " (HTTP "
                    + str(status)
                    + ", content-type "
                    + str(headers.get("Content-Type"))
                    + ", content-encoding "
                    + str(headers.get("Content-Encoding"))
                    + ", first bytes "
                    + data[:24].hex()
                    + "): "
                    + result.stderr.decode("utf-8", errors="replace")
                )
            data = result.stdout
    destination.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def local_build_name(name):
    for extension in (".framework.js.br", ".data.br", ".wasm.br"):
        if name.endswith(extension):
            return name[:-3]
    return name


def has_required_build_files(names):
    groups = (
        (".loader.js",),
        (".framework.js.br", ".framework.js"),
        (".data.br", ".data"),
        (".wasm.br", ".wasm"),
    )
    return all(
        any(name.endswith(suffix) for name in names for suffix in suffixes)
        for suffixes in groups
    )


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
    documents, inspected_scripts = discover_documents(official)
    documents, inspected_loaders = load_unity_loaders(documents)
    official_sources = "\n".join(content for _, content in documents)

    build_names = basenames(
        official_sources,
        (
            ".loader.js",
            ".framework.js.br",
            ".data.br",
            ".wasm.br",
            ".framework.js",
            ".data",
            ".wasm",
        ),
    )
    loader_names = basenames(official, (".loader.js",))
    if not loader_names:
        loader_names = basenames(official_sources, (".loader.js",))
    if not has_required_build_files(build_names):
        try:
            build_listing = text_fetch(urllib.parse.urljoin(OFFICIAL_URL, "Build/"))
            documents.append(("Build listing", build_listing))
            official_sources += "\n" + build_listing
            build_names = basenames(
                build_listing,
                (
                    ".loader.js",
                    ".framework.js.br",
                    ".data.br",
                    ".wasm.br",
                    ".framework.js",
                    ".data",
                    ".wasm",
                ),
            )
            loader_names = basenames(build_listing, (".loader.js",))
        except Exception as error:
            print("Could not inspect the official Build directory: " + str(error))

    if not loader_names:
        raise RuntimeError(
            "The official page and its linked scripts do not expose a Unity loader. "
            "Inspected scripts: " + ", ".join(inspected_scripts)
        )
    if not has_required_build_files(build_names):
        for source_url, content in documents:
            references = re.findall(
                r"""["']([^"'<>]{1,180}(?:\.loader\.js|\.framework\.js|\.data|\.wasm|StreamingAssets|/Build/)[^"'<>]{0,180})["']""",
                content,
                flags=re.I,
            )
            if references:
                print(
                    "Unity references in "
                    + source_url
                    + ": "
                    + " | ".join(references[:20])
                )
        raise RuntimeError(
            "The official page does not expose all required Unity build files. "
            "Found: " + ", ".join(sorted(build_names)) + ". "
            "Inspected scripts: " + ", ".join(inspected_scripts)
            + ". Inspected loaders: " + ", ".join(inspected_loaders)
        )

    version_match = re.search(
        r"""(?:productVersion|version)\s*[:=]\s*["']([^"']+)["']""",
        official_sources,
        flags=re.I,
    )
    product_version = version_match.group(1) if version_match else ""
    if not product_version:
        version_match = re.search(r"/(?:aa|v)?(\d+(?:\.\d+)+)/", official_sources)
        product_version = version_match.group(1) if version_match else ""
    build_version = product_version or (
        "build-"
        + hashlib.sha256("\n".join(sorted(build_names)).encode("utf-8")).hexdigest()[:12]
    )

    streaming_match = re.search(
        r"""(?:streamingAssetsUrl|StreamingAssets)\s*[:=,]\s*["']([^"']*StreamingAssets[^"']*)["']""",
        official_sources,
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
            local_name = local_build_name(name)
            hashes[local_name] = mirror_build_file(url, name, temp_build / local_name)

        mirror_directory(streaming_url, temp_streaming)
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

        has_streaming_assets = any(path.is_file() for path in temp_streaming.rglob("*"))
        if not temp_build.joinpath(next(name for name in build_names if name.endswith(".loader.js"))).exists():
            raise RuntimeError("Unity loader download failed")

        old_build_names = {path.name for path in (SITE / "Build").glob("*") if path.is_file()}
        local_build_names = {local_build_name(name) for name in build_names}
        index_path = SITE / "index.html"
        index = index_path.read_text(encoding="utf-8")
        for old_name in old_build_names:
            for new_name in local_build_names:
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
            '<meta name="veck-build" content="' + build_version + '">',
            index,
            flags=re.I,
        )
        if not re.search(r"""<meta\s+name=["']veck-build["']""", index, flags=re.I):
            index = index.replace(
                "<head>",
                '<head>\n  <meta name="veck-build" content="' + build_version + '">',
                1,
            )
        if product_version:
            index = re.sub(
                r"""(\bproductVersion:\s*["'])[^"']*(["'])""",
                lambda match: match.group(1) + product_version + match.group(2),
                index,
            )

        streaming_segment = urllib.parse.urlsplit(streaming_url).path.strip("/").split("/")[-1]
        if has_streaming_assets:
            old_streaming_dirs = {
                path.name
                for path in (SITE / "StreamingAssets").glob("**")
                if path.is_dir() and re.match(r"^aa\d", path.name)
            }
            for old_dir in old_streaming_dirs:
                if old_dir != streaming_segment:
                    index = index.replace(old_dir, streaming_segment)
        else:
            existing_streaming_dirs = sorted(
                path.name
                for path in (SITE / "StreamingAssets").glob("**")
                if path.is_dir() and re.match(r"^aa\d", path.name)
            )
            if existing_streaming_dirs:
                streaming_segment = existing_streaming_dirs[0]
            print("No streaming assets were available; keeping the checked-in assets.")

        replace_directory(SITE / "Build", temp_build)
        if has_streaming_assets:
            replace_directory(SITE / "StreamingAssets", temp_streaming)
        index_path.write_text(index, encoding="utf-8")

        manifest = {
            "version": build_version,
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
            + build_version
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
