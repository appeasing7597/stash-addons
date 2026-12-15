#!/usr/bin/env python3
"""Builds the plugin packages and keeps index.yml (the plugin source Stash
reads) in step with them.

  python3 scripts/build.py                 write dist/<id>-<version>.zip for every plugin
  python3 scripts/build.py --write-index   …and point index.yml at them (version, date, sha256)
  python3 scripts/build.py --check         fail unless index.yml matches the packages

A plugin is a folder plugins/<id>/ with a manifest <id>.yml. Its package holds
every file of that folder plus LICENSE. The zips are deterministic (fixed
timestamps and permissions, stored), so a package's SHA-256 is known before its
release exists and CI rebuilds exactly the file index.yml promises.

Releases are tagged <id>-v<version>. Standard library only.
"""

import hashlib
import io
import os
import re
import sys
import zipfile
from datetime import datetime, timezone

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
REPO = "appeasing7597/stash-addons"
INDEX = os.path.join(ROOT, "index.yml")
SKIP = re.compile(r"(^|/)(__pycache__|tests?)(/|$)|\.pyc$|(^|/)\.")
HEADER = [
    "# Stash plugin source for stash-addons. Add this file's raw URL under",
    "# Settings → Plugins → Available Plugins → Add Source in Stash:",
    f"# https://raw.githubusercontent.com/{REPO}/main/index.yml",
    "# Written by `python3 scripts/build.py --write-index`; don't edit by hand.",
]


def manifest_field(text, key):
    match = re.search(rf"^{key}:\s*(.+?)\s*$", text, re.M)
    return match.group(1).strip("\"'") if match else ""


def plugins():
    """Every plugin: {id, name, description, version, folder}, sorted by id."""
    found = []
    for plugin_id in sorted(os.listdir(os.path.join(ROOT, "plugins"))):
        folder = os.path.join(ROOT, "plugins", plugin_id)
        manifest = os.path.join(folder, f"{plugin_id}.yml")
        if not os.path.isfile(manifest):
            continue
        with open(manifest, encoding="utf-8") as handle:
            text = handle.read()
        version = manifest_field(text, "version")
        if not re.fullmatch(r"\d+\.\d+\.\d+", version):
            raise ValueError(f"{plugin_id}.yml: version {version!r} isn't MAJOR.MINOR.PATCH")
        found.append({"id": plugin_id, "name": manifest_field(text, "name"),
                      "description": manifest_field(text, "description"), "version": version, "folder": folder})
    return found


def package_files(plugin):
    """[(name in the zip, path on disk)], sorted."""
    files = []
    for parent, dirs, names in os.walk(plugin["folder"]):
        dirs[:] = sorted(d for d in dirs if not SKIP.search(d))
        for name in names:
            path = os.path.join(parent, name)
            relative = os.path.relpath(path, plugin["folder"]).replace(os.sep, "/")
            if not SKIP.search(relative):
                files.append((relative, path))
    files.append(("LICENSE", os.path.join(ROOT, "LICENSE")))
    return sorted(files)


def zip_bytes(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name, path in files:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16  # Stash applies the mode on install
            with open(path, "rb") as handle:
                archive.writestr(info, handle.read(), compress_type=zipfile.ZIP_STORED)
    return buffer.getvalue()


def release_tag(plugin):
    return f"{plugin['id']}-v{plugin['version']}"


def package_name(plugin):
    return f"{plugin['id']}-{plugin['version']}.zip"


def release_url(plugin):
    return f"https://github.com/{REPO}/releases/download/{release_tag(plugin)}/{package_name(plugin)}"


def build(plugin):
    data = zip_bytes(package_files(plugin))
    return {**plugin, "data": data, "sha256": hashlib.sha256(data).hexdigest()}


def stash_time(moment):
    """Stash decides on updates by `date`, not version; its format is pkg.TimeFormat."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def render_entry(package, date):
    description = package["description"].replace("\\", "\\\\").replace('"', '\\"')
    return "\n".join([
        f"- id: {package['id']}",
        f"  name: {package['name']}",
        "  metadata:",
        f"    description: \"{description}\"",
        f"  version: {package['version']}",
        f"  date: {date}",
        f"  path: {release_url(package)}",
        f"  sha256: {package['sha256']}",
    ])


def render_index(packages, dates):
    return "\n".join(HEADER + [render_entry(p, dates[p["id"]]) for p in packages]) + "\n"


def read_index():
    """{id: {version, date, path, sha256}} from index.yml, and its text."""
    if not os.path.exists(INDEX):
        return {}, ""
    with open(INDEX, encoding="utf-8") as handle:
        text = handle.read()
    entries = {}
    for block in re.split(r"^- ", text, flags=re.M)[1:]:
        values = dict(re.findall(r"^\s*(id|version|date|path|sha256):\s*(.+?)\s*$", block, re.M))
        if values.get("id"):
            entries[values["id"]] = values
    return entries, text


def write_index(packages, now=None):
    """Keeps an entry's date unless its package changed, so Stash only offers real updates."""
    entries, _ = read_index()
    dates = {}
    for package in packages:
        old = entries.get(package["id"], {})
        unchanged = old.get("version") == package["version"] and old.get("sha256") == package["sha256"]
        dates[package["id"]] = old["date"] if unchanged and old.get("date") else stash_time(now or datetime.now(timezone.utc))
    with open(INDEX, "w", encoding="utf-8") as handle:
        handle.write(render_index(packages, dates))


def check_index(packages):
    entries, text = read_index()
    problems = []
    dates = {}
    for package in packages:
        entry = entries.get(package["id"])
        if not entry:
            problems.append(f"{package['id']}: not in index.yml")
            continue
        dates[package["id"]] = entry.get("date", "")
        if entry.get("version") != package["version"]:
            problems.append(f"{package['id']}: index.yml has version {entry.get('version')}, the plugin is {package['version']}")
        if entry.get("sha256") != package["sha256"]:
            problems.append(f"{package['id']}: index.yml has sha256 {entry.get('sha256')}, the package is {package['sha256']}")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", dates[package["id"]]):
            problems.append(f"{package['id']}: date {dates[package['id']]!r} isn't YYYY-MM-DD HH:MM:SS")
    extra = sorted(set(entries) - {p["id"] for p in packages})
    if extra:
        problems.append(f"index.yml lists unknown plugin(s) {', '.join(extra)}")
    if not problems and text != render_index(packages, dates):
        problems.append("index.yml differs from what --write-index writes")
    return problems


def main(argv):
    packages = [build(p) for p in plugins()]
    if "--check" in argv:
        problems = check_index(packages)
        for problem in problems:
            print(f"✗ {problem}", file=sys.stderr)
        if problems:
            return 1
    dist = os.path.join(ROOT, "dist")
    os.makedirs(dist, exist_ok=True)
    for package in packages:
        with open(os.path.join(dist, package_name(package)), "wb") as handle:
            handle.write(package["data"])
        print(f"{package_name(package)}  {package['sha256']}")
    if "--write-index" in argv:
        write_index(packages)
        print("index.yml written")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
