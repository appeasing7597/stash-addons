#!/usr/bin/env python3
"""End-to-end test of the Renamer against a real Stash.

  STASH_BIN=/path/to/stash-linux python3 tests/e2e/run.py

Needs ffmpeg and ffprobe on PATH. Starts Stash on a temporary library of tiny
generated videos, scans it, installs the plugin from this checkout and walks
through: dry run by default (hook and task), renaming on save, the tasks,
taken names, scenes with two files, associated files, folder removal, and a
rescan that finds nothing missing. KEEP=1 keeps the temporary folder.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PLUGIN_SRC = os.path.join(ROOT, "plugins", "renamer")
results = []


def check(name, ok, detail=None):
    results.append(bool(ok))
    print(f"  {'✓' if ok else '✗'} {name}" + ("" if ok or detail is None else f" — {detail}"), flush=True)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(what, fn, timeout=60):
    until, last = time.time() + timeout, None
    while time.time() < until:
        try:
            value = fn()
            if value:
                return value
        except Exception as error:  # noqa: BLE001 - retried until the timeout
            last = error
        time.sleep(0.3)
    raise TimeoutError(f"Timed out waiting for {what}" + (f": {last}" if last else ""))


class Stash:
    def __init__(self, base, log_file):
        self.url = base + "/graphql"
        self.log_file = log_file

    def __call__(self, query, variables=None):
        request = urllib.request.Request(self.url, data=json.dumps({"query": query, "variables": variables or {}}).encode(),
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=60) as response:
            body = json.loads(response.read())
        if body.get("errors"):
            raise RuntimeError(f"{body['errors'][0]['message']} (in {query[:60]}…)")
        return body["data"]

    def job(self, job_id, timeout=120):
        return wait_for(f"job {job_id}", lambda: (lambda j: j if j and j["status"] in ("FINISHED", "FAILED", "CANCELLED") else None)(
            self("query($id: ID!) { findJob(input: { id: $id }) { status error } }", {"id": job_id})["findJob"]), timeout)

    def scene(self, scene_id):
        return self("query($id: ID!) { findScene(id: $id) { id title files { id path } } }", {"id": scene_id})["findScene"]

    def settings(self, values):
        self("mutation($input: Map!) { configurePlugin(plugin_id: \"renamer\", input: $input) }", {"input": values})

    def task(self, name):
        job = self("mutation($t: String!) { runPluginTask(plugin_id: \"renamer\", task_name: $t) }", {"t": name})["runPluginTask"]
        return self.job(job)

    def logs(self):
        """Stash's own log file: the logs query only keeps the latest entries."""
        with open(self.log_file, encoding="utf-8") as handle:
            return handle.read().splitlines()


def video(path, color):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x{color:06x}:s=64x48:d=1:r=5",
                    "-pix_fmt", "yuv420p", path], check=True)


def picture(path, color):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x{color:06x}:s=32x32",
                    "-frames:v", "1", path], check=True)


def touch(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("x")


def start_stash(binary, folder, port):
    for name in ("generated", "cache", "blobs", "plugins", "media"):
        os.makedirs(os.path.join(folder, name), exist_ok=True)
    with open(os.path.join(folder, "config.yml"), "w", encoding="utf-8") as config:
        config.write("\n".join([
            f"database: {folder}/stash-go.sqlite", f"generated: {folder}/generated", f"cache: {folder}/cache",
            f"blobs_path: {folder}/blobs", "blobs_storage: FILESYSTEM", f"plugins_path: {folder}/plugins",
            "stash:", f"  - path: {folder}/media", "host: 127.0.0.1", f"port: {port}", ""]))
    log = open(os.path.join(folder, "stash.log"), "w", encoding="utf-8")  # noqa: SIM115 - lives as long as Stash
    process = subprocess.Popen([binary, "--config", os.path.join(folder, "config.yml"), "--nobrowser"],
                               cwd=folder, stdout=log, stderr=log)
    stash = Stash(f"http://127.0.0.1:{port}", os.path.join(folder, "stash.log"))
    wait_for("Stash to start", lambda: stash("{ systemStatus { status } }")["systemStatus"]["status"] == "OK")
    return process, stash


def create(stash, kind, name):
    return stash(f"mutation($n: String!) {{ {kind}Create(input: {{ name: $n }}) {{ id }} }}", {"n": name})[f"{kind}Create"]["id"]


def update_scene(stash, scene_id, **values):
    stash("mutation($input: SceneUpdateInput!) { sceneUpdate(input: $input) { id } }", {"input": {"id": scene_id, **values}})


def main():
    binary = os.environ.get("STASH_BIN")
    if not binary:
        sys.exit("Set STASH_BIN to a stash-linux binary")
    folder = tempfile.mkdtemp(prefix="renamer-e2e-")
    media = os.path.join(folder, "media")
    process = None
    try:
        # The library: release folders as downloads leave them.
        video(f"{media}/Release.A/a.mp4", 0x110000)
        touch(f"{media}/Release.A/a.en.srt")
        picture(f"{media}/Release.A/cover.jpg", 0x111111)
        touch(f"{media}/Release.A/info.nfo")
        video(f"{media}/Release.B/b.mp4", 0x220000)
        video(f"{media}/Release.C/c.mp4", 0x330000)
        video(f"{media}/d1.mp4", 0x440000)
        video(f"{media}/d2.mp4", 0x550000)
        video(f"{media}/Multi/m1.mp4", 0x660000)
        video(f"{media}/Multi/m2.mp4", 0x770000)
        video(f"{media}/Release.E/e.mp4", 0x880000)
        touch(f"{media}/Release.E/notes.doc")
        video(f"{media}/Release.F/f.mp4", 0x990000)
        picture(f"{media}/Release.F/rated.jpg", 0x222222)
        video(f"{media}/Pack/Release.G/g.mp4", 0xaa0000)
        touch(f"{media}/Pack/pack.nfo")

        process, stash = start_stash(os.path.abspath(binary), folder, free_port())
        version = stash("{ version { version } }")["version"]["version"]
        print(f"Stash {version} in {folder}")
        scan = stash("mutation($input: ScanMetadataInput!) { metadataScan(input: $input) }", {"input": {"paths": [media]}})["metadataScan"]
        check("the library scans", stash.job(scan)["status"] == "FINISHED")
        scenes = stash("{ findScenes(filter: { per_page: -1 }) { scenes { id files { id path } } } }")["findScenes"]["scenes"]
        by_file = {os.path.relpath(s["files"][0]["path"], media): s for s in scenes}
        check("one scene per video", len(scenes) == 10, sorted(by_file))
        images = stash("{ findImages(filter: { per_page: -1 }) { images { id visual_files { ... on ImageFile { path } } } } }")["findImages"]["images"]
        image_ids = {os.path.relpath(i["visual_files"][0]["path"], media): i["id"] for i in images}
        check("the scan turns the leftover pictures into Stash images", sorted(image_ids) == ["Release.A/cover.jpg", "Release.F/rated.jpg"], image_ids)
        stash("mutation($input: ImageUpdateInput!) { imageUpdate(input: $input) { id } }",
              {"input": {"id": image_ids["Release.F/rated.jpg"], "rating100": 60}})

        shutil.copytree(PLUGIN_SRC, os.path.join(folder, "plugins", "renamer"), ignore=shutil.ignore_patterns("__pycache__"))
        stash("mutation { reloadPlugins }")
        plugins = stash("{ plugins { id enabled tasks { name } hooks { name } } }")["plugins"]
        plugin = next((p for p in plugins if p["id"] == "renamer"), None)
        check("the plugin loads with its tasks and hook", plugin and plugin["enabled"]
              and [t["name"] for t in plugin["tasks"]] == ["Preview renames", "Rename all scenes"] and plugin["hooks"], plugins)

        acme, net = create(stash, "studio", "Acme"), create(stash, "studio", "Net")
        stash("mutation($input: StudioUpdateInput!) { studioUpdate(input: $input) { id } }", {"input": {"id": acme, "parent_id": net}})
        jane, mary = create(stash, "performer", "Jane Doe"), create(stash, "performer", "Mary Major")
        full = {"studio_id": acme, "performer_ids": [jane, mary], "date": "2024-05-06"}
        name = "Acme - 2024-05-06 - Jane Doe Mary Major - Hot Day"
        a, b, c = by_file["Release.A/a.mp4"]["id"], by_file["Release.B/b.mp4"]["id"], by_file["Release.C/c.mp4"]["id"]
        d1, d2, multi = by_file["d1.mp4"]["id"], by_file["d2.mp4"]["id"], by_file["Multi/m1.mp4"]["id"]
        e, f, g = by_file["Release.E/e.mp4"]["id"], by_file["Release.F/f.mp4"]["id"], by_file["Pack/Release.G/g.mp4"]["id"]
        stash("mutation($input: SceneMergeInput!) { sceneMerge(input: $input) { id } }",
              {"input": {"source": [by_file["Multi/m2.mp4"]["id"]], "destination": multi}})
        stash.settings({"targetFolder": media})

        # 1. Dry run by default: saving a scene and the preview change nothing.
        before = sorted(os.path.relpath(os.path.join(d, n), media) for d, _, files in os.walk(media) for n in files)
        update_scene(stash, a, title="Hot Day", **full)
        wait_for("the dry run log", lambda: any("[dry run] Scene " + a in m for m in stash.logs()))
        check("dry run on save: the folder would go with its 2 leftovers",
              any(f"Would remove folder {media}/Release.A with 2 leftover file(s)" in m for m in stash.logs()))
        check("dry run on save: logged, file stays", stash.scene(a)["files"][0]["path"] == f"{media}/Release.A/a.mp4"
              and os.path.exists(f"{media}/Release.A/a.mp4"))
        stash.task("Rename all scenes")
        check("the rename task refuses while Apply changes is off",
              any("Plugin returned error" in m and "Apply changes" in m for m in stash.logs()))
        check("the preview task finishes", stash.task("Preview renames")["status"] == "FINISHED")
        after = sorted(os.path.relpath(os.path.join(d, n), media) for d, _, files in os.walk(media) for n in files)
        check("nothing on disk changed in the dry run", before == after, after)

        # 2. Apply on: saving renames and moves.
        stash.settings({"targetFolder": media, "applyChanges": True})
        update_scene(stash, a, rating100=80)
        moved = wait_for("scene A to move", lambda: stash.scene(a)["files"][0]["path"] == f"{media}/{name}.mp4", 20)
        check("on save: Stash's path is the new one", moved)
        check("on save: the file moved on disk", os.path.exists(f"{media}/{name}.mp4") and not os.path.exists(f"{media}/Release.A/a.mp4"))
        check("on save: the subtitle moved along", os.path.exists(f"{media}/{name}.en.srt"))
        check("on save: the folder went with its leftovers", not os.path.exists(f"{media}/Release.A"))
        left = stash("query($id: ID!) { findImage(id: $id) { id } }", {"id": image_ids["Release.A/cover.jpg"]})["findImage"]
        check("on save: the leftover picture is gone from Stash too", left is None, left)

        # 3. The task renames the rest.
        update_scene(stash, b, title="Only Title")
        for scene_id in (d1, d2):
            update_scene(stash, scene_id, title="Twin", **full)
        update_scene(stash, multi, title="Two Files", **full)
        update_scene(stash, e, title="Has Notes")
        update_scene(stash, f, title="Has Rated Picture")
        update_scene(stash, g, title="Nested")
        time.sleep(1)  # the hooks above already rename; the task must leave the results alone
        job = stash.task("Rename all scenes")
        check("the rename task finishes", job["status"] == "FINISHED", job)
        check("fallback template: only the title", stash.scene(b)["files"][0]["path"] == f"{media}/Only Title.mp4")
        check("an emptied folder is removed", not os.path.exists(f"{media}/Release.B"))
        check("a scene without title is left alone", stash.scene(c)["files"][0]["path"] == f"{media}/Release.C/c.mp4")
        twins = sorted(os.path.basename(stash.scene(s)["files"][0]["path"]) for s in (d1, d2))
        twin = "Acme - 2024-05-06 - Jane Doe Mary Major - Twin"
        check("a taken name gets _1", twins == [f"{twin}.mp4", f"{twin}_1.mp4"], twins)
        files = [os.path.basename(x["path"]) for x in stash.scene(multi)["files"]]
        two = "Acme - 2024-05-06 - Jane Doe Mary Major - Two Files"
        check("the second file of a scene gets _1", sorted(files) == [f"{two}.mp4", f"{two}_1.mp4"], files)
        check("a folder with another kind of file stays", stash.scene(e)["files"][0]["path"] == f"{media}/Has Notes.mp4"
              and os.path.exists(f"{media}/Release.E/notes.doc") and any("notes.doc is not a leftover" in m for m in stash.logs()))
        check("an outer folder holding only leftovers goes too", stash.scene(g)["files"][0]["path"] == f"{media}/Nested.mp4"
              and not os.path.exists(f"{media}/Pack"))
        check("a folder with a picture someone rated stays", os.path.exists(f"{media}/Release.F/rated.jpg")
              and any("has been worked on" in m for m in stash.logs()))

        # 4. Move incomplete scenes too: every folder empties.
        stash.settings({"targetFolder": media, "applyChanges": True, "moveIncomplete": True})
        check("with moveIncomplete, the task finishes", stash.task("Rename all scenes")["status"] == "FINISHED")
        check("a scene without title moves with its name", stash.scene(c)["files"][0]["path"] == f"{media}/c.mp4"
              and not os.path.exists(f"{media}/Release.C"))

        # 5. Disk and database agree: a rescan finds every file where Stash has it.
        paths = [f["path"] for s in stash("{ findScenes(filter: { per_page: -1 }) { scenes { files { path } } } }")["findScenes"]["scenes"] for f in s["files"]]
        check("every path in Stash exists on disk", all(os.path.exists(p) for p in paths), [p for p in paths if not os.path.exists(p)])
        stash.job(stash("mutation($input: ScanMetadataInput!) { metadataScan(input: $input) }", {"input": {"paths": [media]}})["metadataScan"])
        count = stash("{ findScenes { count } }")["findScenes"]["count"]
        check("a rescan creates no new scenes", count == 9, count)
        errors = [m for m in stash.logs() if ("ERRO" in m or "[Plugin / Renamer]" in m and "WARN" in m)
                  and "Apply changes" not in m and "empty" not in m]
        check("no other plugin errors or warnings in the log", errors == [], errors)
    finally:
        if process:
            process.terminate()
            process.wait(10)
        if os.environ.get("KEEP"):
            print(f"Kept {folder}")
        else:
            shutil.rmtree(folder, ignore_errors=True)
    print(f"{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
