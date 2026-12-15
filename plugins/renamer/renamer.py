"""Renamer: renames and moves a scene's files from a template.

Three ways in:
  hook     after a scene is saved (Scene.Update.Post)
  preview  the task "Preview renames": logs what would change, never writes
  rename   the task "Rename all scenes"

Files are only moved through Stash's moveFiles mutation, which renames on disk
and updates the database in one transaction. Until "Apply changes" is on in the
plugin settings, nothing is written at all: every write goes through Writer,
which refuses to run in a dry run.

Standard library only.
"""

import json
import os
import re
import sys
import urllib.request

PLUGIN_ID = "renamer"

DEFAULTS = {
    "filenameTemplate": "$studio - $date - $performer - $title",
    "fallbackTemplate": "$title",
    "targetFolder": "",
    "performerLimit": 3,
    "removeCharacters": ",#",
    "associatedExtensions": "srt,vtt,funscript",
}
# A fallback template of "-" turns the fallback off.
NO_FALLBACK = "-"

FIELDS = (
    "title", "studio", "parent_studio", "studio_family", "studio_code",
    "date", "year", "performer", "height", "resolution",
    "video_codec", "audio_codec", "rating",
)
# Longest first, so $studio_family isn't read as $studio + "_family".
FIELD_RE = re.compile(r"\$(" + "|".join(sorted(FIELDS, key=len, reverse=True)) + ")")
GROUP_RE = re.compile(r"\{([^{}]*)\}")
UNKNOWN_RE = re.compile(r"\$[A-Za-z_]+")
ILLEGAL_RE = re.compile(r'[\x00-\x1f\\/:"*?<>|]+')
QUOTES_RE = re.compile("[‘’“”]")
MAX_NAME_BYTES = 255
SUFFIXES = [""] + [f"_{n}" for n in range(1, 11)]
PAGE_SIZE = 100
TIMEOUT = 60

SETTINGS_QUERY = """query {
  configuration {
    general { stashes { path } }
    plugins(include: ["%s"])
  }
}""" % PLUGIN_ID
SCENE_FIELDS = """
  id title code date rating100 organized
  studio { name parent_studio { name } }
  performers { name }
  files { id path basename width height video_codec audio_codec zip_file { id } }
"""
FIND_SCENE = "query($id: ID!) { findScene(id: $id) { %s } }" % SCENE_FIELDS
FIND_SCENES = ("query($filter: FindFilterType) { findScenes(filter: $filter) "
               "{ count scenes { %s } } }" % SCENE_FIELDS)
MOVE_FILES = "mutation($input: MoveFilesInput!) { moveFiles(input: $input) }"


class DryRunViolation(RuntimeError):
    """A write was attempted during a dry run. Never expected; stops the run."""


class TemplateError(ValueError):
    pass


def log(level, message):
    """Stash's plugin log protocol on stderr: t, d, i(nfo), w(arning), e(rror), p(rogress)."""
    sys.stderr.write(f"\x01{level}\x02{message}\n")
    sys.stderr.flush()


# --- Stash ------------------------------------------------------------------

def graphql(url, headers, query, variables, timeout, opener):
    request = urllib.request.Request(
        url,
        data=json.dumps({"query": query, "variables": variables or {}}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json", **headers},
    )
    with opener.open(request, timeout=timeout) as response:
        body = json.loads(response.read().decode("utf-8"))
    if body.get("errors"):
        raise RuntimeError(body["errors"][0].get("message", "GraphQL error"))
    return body.get("data") or {}


def stash_client(server):
    """Stash itself, from the connection details it hands the plugin; never through a proxy."""
    host = server.get("Host") or "127.0.0.1"
    if host == "0.0.0.0":
        host = "127.0.0.1"
    url = f"{server.get('Scheme') or 'http'}://{host}:{int(server.get('Port') or 9999)}/graphql"
    cookie = server.get("SessionCookie") or {}
    headers = {}
    if cookie.get("Name") and cookie.get("Value"):
        headers["Cookie"] = f"{cookie['Name']}={cookie['Value']}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return lambda query, variables=None: graphql(url, headers, query, variables, TIMEOUT, opener)


class Writer:
    """Every change the plugin makes goes through here."""

    def __init__(self, stash, dry):
        self.stash = stash
        self.dry = dry

    def _guard(self, what):
        if self.dry:
            raise DryRunViolation(f"dry run, refusing to {what}")

    def move_file(self, file_id, folder, basename):
        self._guard(f"move file {file_id}")
        self.stash(MOVE_FILES, {"input": {
            "ids": [str(file_id)], "destination_folder": folder, "destination_basename": basename,
        }})

    def rename(self, source, target):
        self._guard(f"rename {source}")
        if os.path.lexists(target):
            raise FileExistsError(target)
        os.rename(source, target)

    def rmdir(self, folder):
        self._guard(f"remove {folder}")
        os.rmdir(folder)


# --- Settings ---------------------------------------------------------------

def read_settings(raw):
    raw = raw or {}

    def text(key):
        value = raw.get(key)
        return value.strip() if isinstance(value, str) and value.strip() else DEFAULTS[key]

    limit = raw.get("performerLimit")
    limit = int(limit) if isinstance(limit, (int, float)) and limit >= 0 else DEFAULTS["performerLimit"]
    remove = raw.get("removeCharacters")
    target = text("targetFolder")
    return {
        "apply": raw.get("applyChanges") is True,
        "on_save": raw.get("disableOnSave") is not True,
        "only_organized": raw.get("onlyOrganized") is True,
        "template": text("filenameTemplate"),
        "fallback": "" if text("fallbackTemplate") == NO_FALLBACK else text("fallbackTemplate"),
        "target": os.path.normpath(target) if target else "",
        "performer_limit": limit,
        "remove": remove if isinstance(remove, str) and remove else DEFAULTS["removeCharacters"],
        "associated": [e.strip().lstrip(".").lower()
                       for e in text("associatedExtensions").split(",") if e.strip()],
    }


def check_settings(settings, libraries):
    for key in ("template", "fallback"):
        if settings[key]:
            unknown = UNKNOWN_RE.findall(FIELD_RE.sub("", settings[key]))
            if unknown:
                raise TemplateError(f"Unknown field(s) {', '.join(unknown)} in template '{settings[key]}'")
    if settings["target"] and not within(settings["target"], libraries):
        raise ValueError(f"Target folder {settings['target']} is not inside a Stash library")


# --- Names ------------------------------------------------------------------

def split_extension(path):
    """os.path.splitext, but ".mp4" splits into ("", ".mp4"), not (".mp4", "")."""
    root, ext = os.path.splitext(path)
    base = os.path.basename(path)
    if not ext and base.startswith(".") and base.count(".") == 1 and len(base) > 1:
        return path[: len(path) - len(base)], base
    return root, ext


def height_label(height):
    if not height:
        return ""
    for limit, label in ((4320, "8k"), (3384, "6k"), (2880, "5k"), (2160, "4k")):
        if height >= limit:
            return label
    return f"{height}p"


def resolution(height, width):
    if not height:
        return ""
    if width and height > width:
        return "VERTICAL"
    if height >= 2160:
        return "UHD"
    return "HD" if height >= 720 else "SD"


def scene_fields(scene, video, settings):
    ext = split_extension(video["basename"])[1]
    title = (scene.get("title") or "").strip()
    if ext and title.lower().endswith(ext.lower()):
        title = title[: -len(ext)].rstrip()
    studio = scene.get("studio") or {}
    parent = studio.get("parent_studio") or {}
    performers = [p["name"] for p in scene.get("performers") or [] if p.get("name")]
    limit = settings["performer_limit"]
    if limit and len(performers) > limit:
        performers = []
    date = scene.get("date") or ""
    height, width = video.get("height") or 0, video.get("width") or 0
    rating = scene.get("rating100")
    return {
        "title": title,
        "studio": studio.get("name") or "",
        "parent_studio": parent.get("name") or "",
        "studio_family": parent.get("name") or studio.get("name") or "",
        "studio_code": scene.get("code") or "",
        "date": date,
        "year": date[:4],
        "performer": " ".join(performers),
        "height": height_label(height),
        "resolution": resolution(height, width),
        "video_codec": (video.get("video_codec") or "").upper(),
        "audio_codec": (video.get("audio_codec") or "").upper(),
        "rating": str(rating) if rating else "",
    }


def render(template, fields):
    """(text, missing). A {group} disappears when one of its fields is empty;
    an empty field outside a group is missing."""
    required = FIELD_RE.findall(GROUP_RE.sub("", template))
    missing = [f"${name}" for name in dict.fromkeys(required) if not fields.get(name)]

    def fill(text):
        return FIELD_RE.sub(lambda m: fields.get(m.group(1)) or "", text)

    def group(match):
        inner = match.group(1)
        return "" if any(not fields.get(n) for n in FIELD_RE.findall(inner)) else fill(inner)

    return fill(GROUP_RE.sub(group, template)), missing


def clean(stem, remove):
    stem = re.sub(r"\s+", " ", stem)
    stem = ILLEGAL_RE.sub("", stem)
    if remove:
        stem = re.sub("[" + re.escape(remove) + "]", "", stem)
    stem = QUOTES_RE.sub("'", stem)
    return re.sub(r"\s+", " ", stem).strip(" -_.")


def fit(stem, suffix, ext):
    """stem + suffix + ext, the stem shortened until the name fits the file system."""
    while stem and len((stem + suffix + ext).encode("utf-8")) > MAX_NAME_BYTES:
        stem = stem[:-1].rstrip(" -_.")
    return stem + suffix + ext


def choose_stem(fields, settings):
    """(stem, None, remark) or (None, why the file is skipped, None). The remark
    says when the fallback template was used."""
    stem, missing = render(settings["template"], fields)
    if not missing:
        return clean(stem, settings["remove"]), None, None
    if settings["fallback"]:
        fallback, fallback_missing = render(settings["fallback"], fields)
        if not fallback_missing and clean(fallback, settings["remove"]):
            return clean(fallback, settings["remove"]), None, f"{', '.join(missing)} empty, used fallback template"
    return None, f"{', '.join(missing)} empty", None


def within(path, roots):
    path = os.path.normpath(path)
    return any(path == root or path.startswith(root.rstrip(os.sep) + os.sep) for root in roots)


def same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


# --- Plan -------------------------------------------------------------------

def plan_scene(scene, settings, libraries, claimed):
    """(moves, notes). A move is {file_id, old, new}; a note is (level, text).
    claimed holds target paths already given out in this run."""
    moves, notes = [], []
    for index, video in enumerate(scene.get("files") or []):
        old = video["path"]
        if video.get("zip_file"):
            notes.append(("i", f"{old}: inside a zip file, left alone"))
            continue
        folder = settings["target"] or os.path.dirname(old)
        if not within(folder, libraries):
            notes.append(("w", f"{old}: {folder} is not inside a Stash library"))
            continue
        stem, why_not, remark = choose_stem(scene_fields(scene, video, settings), settings)
        if stem is None:
            notes.append(("w", f"{old}: not renamed, {why_not}"))
            continue
        if not stem:
            notes.append(("w", f"{old}: not renamed, the template gives an empty name"))
            continue
        if remark:
            notes.append(("i", f"{old}: {remark}"))
        ext = split_extension(video["basename"])[1]
        target = None
        for suffix in SUFFIXES[min(index, len(SUFFIXES) - 1):]:
            candidate = os.path.join(folder, fit(stem, suffix, ext))
            if candidate == old:
                break
            if candidate in claimed:
                continue
            if os.path.lexists(candidate):
                if same_file(candidate, old):
                    notes.append(("w", f"{old}: only the case would change, which this file system can't tell apart"))
                    break
                continue
            target = candidate
            break
        else:
            notes.append(("w", f"{old}: no free name for {stem}{ext}"))
            continue
        if target:
            claimed.add(target)
            moves.append({"file_id": video["id"], "old": old, "new": target})
    return moves, notes


ASSOCIATED_TAIL = r"^(\.[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,4})?)?\.([A-Za-z0-9]+)$"


def associated_files(old, extensions):
    """Files next to old that belong to it: <stem>.<ext> and <stem>.<lang>.<ext>."""
    folder, base = os.path.split(old)
    stem = split_extension(base)[0]
    found = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return found
    for name in names:
        if name == base or not name.startswith(stem + "."):
            continue
        match = re.match(ASSOCIATED_TAIL, name[len(stem):])
        if match and match.group(2).lower() in extensions:
            found.append(name[len(stem):])
    return found


def apply_move(writer, move, settings, libraries):
    old_folder, old_base = os.path.split(move["old"])
    new_folder, new_base = os.path.split(move["new"])
    tails = associated_files(move["old"], settings["associated"])
    writer.move_file(move["file_id"], new_folder, new_base)
    old_stem, new_stem = split_extension(old_base)[0], split_extension(new_base)[0]
    for tail in tails:
        source, target = os.path.join(old_folder, old_stem + tail), os.path.join(new_folder, new_stem + tail)
        try:
            writer.rename(source, target)
        except OSError as error:
            log("w", f"Could not move {source} to {target}: {error}")
    if old_folder != new_folder:
        remove_if_empty(writer, old_folder, libraries)


def remove_if_empty(writer, folder, libraries):
    if any(os.path.normpath(folder) == root for root in libraries):
        return
    try:
        if os.listdir(folder):
            return
        writer.rmdir(folder)
        log("i", f"Removed empty folder {folder}")
    except OSError as error:
        log("w", f"Could not remove {folder}: {error}")


# --- Runs -------------------------------------------------------------------

def process_scene(scene, run):
    if run["settings"]["only_organized"] and not scene.get("organized"):
        return
    moves, notes = plan_scene(scene, run["settings"], run["libraries"], run["claimed"])
    for level, text in notes:
        log(level, f"Scene {scene['id']}: {text}")
        if level == "w":
            run["skipped"] += 1
    for move in moves:
        if run["writer"].dry:
            log("i", f"[dry run] Scene {scene['id']}: {move['old']} → {move['new']}")
            run["planned"] += 1
            continue
        try:
            apply_move(run["writer"], move, run["settings"], run["libraries"])
            log("i", f"Scene {scene['id']}: {move['old']} → {move['new']}")
            run["moved"] += 1
        except DryRunViolation:
            raise
        except Exception as error:  # noqa: BLE001 - reported, the other files go on
            log("e", f"Scene {scene['id']}: {move['old']} not moved: {error}")
            run["errors"] += 1


def all_scenes(stash):
    page = 1
    while True:
        result = stash(FIND_SCENES, {"filter": {
            "page": page, "per_page": PAGE_SIZE, "sort": "id", "direction": "ASC",
        }})["findScenes"]
        yield from ((scene, result["count"]) for scene in result["scenes"])
        if not result["scenes"] or page * PAGE_SIZE >= result["count"]:
            return
        page += 1


def summary(run):
    if run["writer"].dry:
        text = f"Dry run: {run['planned']} file(s) would be renamed"
    else:
        text = f"{run['moved']} file(s) renamed"
    text += f", {run['skipped']} skipped"
    if run["errors"]:
        text += f", {run['errors']} error(s)"
    return text


def run(payload, stash=None):
    args = payload.get("args") or {}
    context = args.get("hookContext") or {}
    mode = "hook" if context else args.get("mode")
    if mode == "hook" and context.get("type") != "Scene.Update.Post":
        return "nothing to do"
    if mode not in ("hook", "preview", "rename"):
        raise ValueError(f"Unknown mode {mode!r}")

    stash = stash or stash_client(payload.get("server_connection") or {})
    configuration = stash(SETTINGS_QUERY)["configuration"]
    settings = read_settings((configuration.get("plugins") or {}).get(PLUGIN_ID))
    libraries = [os.path.normpath(s["path"]) for s in configuration["general"]["stashes"] or []]
    if mode == "hook" and not settings["on_save"]:
        return "renaming on save is off"
    check_settings(settings, libraries)
    if mode == "rename" and not settings["apply"]:
        raise RuntimeError('"Apply changes" is off in the plugin settings, so nothing was renamed. '
                           'Run "Preview renames" to see what would change.')

    dry = mode == "preview" or not settings["apply"]
    state = {"settings": settings, "libraries": libraries, "writer": Writer(stash, dry),
             "claimed": set(), "planned": 0, "moved": 0, "skipped": 0, "errors": 0}
    if mode == "hook":
        scene = stash(FIND_SCENE, {"id": str(context["id"])})["findScene"]
        if scene:
            process_scene(scene, state)
    else:
        for done, (scene, count) in enumerate(all_scenes(stash), 1):
            process_scene(scene, state)
            log("p", done / max(count, 1))
    text = summary(state)
    log("i", text)
    return text


def main():
    try:
        result = {"output": run(json.load(sys.stdin))}
    except Exception as error:  # noqa: BLE001 - Stash shows it on the task
        log("e", f"Renamer: {error}")
        result = {"error": str(error)}
    sys.stdout.write(json.dumps(result) + "\n")


if __name__ == "__main__":
    main()
