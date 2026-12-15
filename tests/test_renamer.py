"""Unit tests for plugins/renamer/renamer.py, against a fake Stash and real
temporary folders.  Run: python3 -m unittest
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "plugins", "renamer"))
import renamer  # noqa: E402

SETTINGS = renamer.read_settings({})


def fields(**overrides):
    base = {name: "" for name in renamer.FIELDS}
    base.update(overrides)
    return base


def scene(scene_id="1", files=(), **values):
    data = {"id": scene_id, "title": "Hot Day", "date": "2024-05-06", "code": None,
            "rating100": None, "organized": False,
            "studio": {"name": "Acme", "parent_studio": None},
            "performers": [{"name": "Jane Doe"}, {"name": "Mary Major"}],
            "files": list(files)}
    data.update(values)
    return data


def video(path, file_id="10", **values):
    data = {"id": file_id, "path": path, "basename": os.path.basename(path), "width": 1920,
            "height": 1080, "video_codec": "h264", "audio_codec": "aac", "zip_file": None}
    data.update(values)
    return data


def touch(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(path)


class FakeStash:
    """Answers the plugin's queries; moveFiles renames on disk like Stash does."""

    def __init__(self, library, scenes, plugin_settings=None, images=(), galleries=()):
        self.library = library
        self.scenes = {s["id"]: s for s in scenes}
        self.plugin_settings = plugin_settings or {}
        self.images = list(images)
        self.galleries = list(galleries)
        self.moves = []
        self.destroyed = []

    def __call__(self, query, variables=None):
        if "findImages" in query:
            value = variables["path"]["value"]
            return {"findScenes": {"scenes": [s for s in self.scenes.values() if any(value in f["path"] for f in s["files"])]},
                    "findGalleries": {"galleries": [g for g in self.galleries if value in g["folder"]["path"] + "/"]},
                    "findImages": {"images": [i for i in self.images if any(value in f["path"] for f in i["visual_files"])]}}
        if "imagesDestroy" in query:
            data = variables["input"]
            self.destroyed.extend(data["ids"])
            assert data["delete_file"] is True
            for image in [i for i in self.images if i["id"] in data["ids"]]:
                for f in image["visual_files"]:
                    os.remove(f["path"])
                self.images.remove(image)
            return {"imagesDestroy": True}
        if "configuration" in query:
            return {"configuration": {"general": {"stashes": [{"path": self.library}]},
                                      "plugins": {"renamer": self.plugin_settings}}}
        if "findScenes" in query:
            page, per_page = variables["filter"]["page"], variables["filter"]["per_page"]
            rows = list(self.scenes.values())
            return {"findScenes": {"count": len(rows), "scenes": rows[(page - 1) * per_page: page * per_page]}}
        if "findScene" in query:
            return {"findScene": self.scenes.get(variables["id"])}
        if "moveFiles" in query:
            data = variables["input"]
            self.moves.append(data)
            for item in self.scenes.values():
                for f in item["files"]:
                    if f["id"] == data["ids"][0]:
                        target = os.path.join(data["destination_folder"], data["destination_basename"])
                        if os.path.exists(target):
                            raise RuntimeError(f"file {target} already exists")
                        os.makedirs(data["destination_folder"], exist_ok=True)
                        os.rename(f["path"], target)
                        f["path"], f["basename"] = target, data["destination_basename"]
            return {"moveFiles": True}
        raise AssertionError(f"unexpected query {query}")


def run_plugin(stash, args):
    err = io.StringIO()
    with redirect_stderr(err):
        result = renamer.run({"args": args}, stash=stash)
    return result, err.getvalue()


class RenderTest(unittest.TestCase):
    def test_default_template(self):
        text, missing = renamer.render(SETTINGS["template"], fields(
            studio="Acme", date="2024-05-06", performer="Jane Doe", title="Hot Day"))
        self.assertEqual(text, "Acme - 2024-05-06 - Jane Doe - Hot Day")
        self.assertEqual(missing, [])

    def test_missing_required_fields(self):
        _, missing = renamer.render(SETTINGS["template"], fields(title="Hot Day"))
        self.assertEqual(missing, ["$studio", "$date", "$performer"])

    def test_optional_group_dropped_when_a_field_is_empty(self):
        text, missing = renamer.render("{$studio - }{$date - }$title", fields(studio="Acme", title="T"))
        self.assertEqual((text, missing), ("Acme - T", []))

    def test_longest_field_name_wins(self):
        text, _ = renamer.render("$studio_family|$studio_", fields(studio="S", studio_family="F"))
        self.assertEqual(text, "F|S_")

    def test_field_values_are_not_expanded_again(self):
        text, _ = renamer.render("$title", fields(title="$studio {x}"))
        self.assertEqual(text, "$studio {x}")

    def test_unknown_field_is_a_settings_error(self):
        settings = renamer.read_settings({"filenameTemplate": "$studio - $titel"})
        with self.assertRaisesRegex(renamer.TemplateError, r"\$titel"):
            renamer.check_settings(settings, ["/lib"])


class NameTest(unittest.TestCase):
    def test_clean(self):
        self.assertEqual(renamer.clean('A: "B"/C?  #1, it’s\n', ",#"), "A BC 1 it's")
        self.assertEqual(renamer.clean(" - Title - ", ""), "Title")

    def test_fit_shortens_to_255_bytes(self):
        name = renamer.fit("ä" * 200, "_1", ".mp4")
        self.assertLessEqual(len(name.encode("utf-8")), 255)
        self.assertTrue(name.endswith("_1.mp4"))

    def test_split_extension_of_dotfile(self):
        self.assertEqual(renamer.split_extension("/x/.mp4"), ("/x/", ".mp4"))
        self.assertEqual(renamer.split_extension("/x/a.b.mp4"), ("/x/a.b", ".mp4"))

    def test_scene_fields(self):
        f = renamer.scene_fields(
            scene(title="Hot Day.mp4", studio={"name": "Sub", "parent_studio": {"name": "Net"}}, rating100=80),
            video("/lib/a.mp4", height=2160, width=3840), SETTINGS)
        self.assertEqual(f["title"], "Hot Day")
        self.assertEqual((f["studio"], f["parent_studio"], f["studio_family"]), ("Sub", "Net", "Net"))
        self.assertEqual((f["height"], f["resolution"], f["video_codec"]), ("4k", "UHD", "H264"))
        self.assertEqual((f["year"], f["rating"], f["performer"]), ("2024", "80", "Jane Doe Mary Major"))

    def test_too_many_performers_count_as_empty(self):
        many = [{"name": n} for n in "ABCD"]
        self.assertEqual(renamer.scene_fields(scene(performers=many), video("/lib/a.mp4"), SETTINGS)["performer"], "A B C D",
                         "no limit by default: Stash shows an unset number as 0")
        limited = renamer.read_settings({"performerLimit": 3})
        self.assertEqual(renamer.scene_fields(scene(performers=many), video("/lib/a.mp4"), limited)["performer"], "")

    def test_fallback_and_skip(self):
        stem, why, remark = renamer.choose_stem(fields(title="Only Title"), SETTINGS)
        self.assertEqual((stem, why), ("Only Title", None))
        self.assertIn("used fallback", remark)
        stem, why, _ = renamer.choose_stem(fields(studio="Acme"), SETTINGS)
        self.assertIsNone(stem)
        self.assertIn("$date", why)
        no_fallback = renamer.read_settings({"fallbackTemplate": "-"})
        self.assertIsNone(renamer.choose_stem(fields(title="T"), no_fallback)[0])


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lib = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def plan(self, item, **raw):
        return renamer.plan_scene(item, renamer.read_settings(raw), [self.lib], set())

    def test_rename_in_place(self):
        old = os.path.join(self.lib, "Release", "abc.mp4")
        touch(old)
        moves, _ = self.plan(scene(files=[video(old)]), targetFolder="-")
        self.assertEqual(moves[0]["new"], os.path.join(self.lib, "Release", "Acme - 2024-05-06 - Jane Doe Mary Major - Hot Day.mp4"))

    def test_move_to_target_folder(self):
        old = os.path.join(self.lib, "Release", "abc.mp4")
        touch(old)
        moves, _ = self.plan(scene(files=[video(old)]), targetFolder=self.lib)
        self.assertEqual(os.path.dirname(moves[0]["new"]), self.lib)

    def test_default_target_is_the_library_root(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        nested = os.path.join(self.lib, "Nested")
        a = os.path.join(self.lib, "Release", "abc.mp4")
        b = os.path.join(other.name, "Pack", "Release", "def.mp4")
        c = os.path.join(nested, "Release", "ghi.mp4")
        for path in (a, b, c):
            touch(path)
        libraries = [self.lib, other.name, nested]
        claimed = set()
        new = [renamer.plan_scene(scene(str(i), [video(path, str(10 + i))]), renamer.read_settings({}), libraries, claimed)[0][0]["new"]
               for i, path in enumerate((a, b, c))]
        self.assertEqual([os.path.dirname(n) for n in new], [self.lib, other.name, nested],
                         "each file goes to the root of its own (innermost) library")

    def test_file_outside_every_library_is_left_alone(self):
        moves, notes = renamer.plan_scene(scene(files=[video("/elsewhere/abc.mp4")]), renamer.read_settings({}), [self.lib], set())
        self.assertEqual(moves, [])
        self.assertIn("not inside a Stash library", notes[0][1])

    def test_unchanged_name_is_no_move(self):
        old = os.path.join(self.lib, "Acme - 2024-05-06 - Jane Doe Mary Major - Hot Day.mp4")
        touch(old)
        self.assertEqual(self.plan(scene(files=[video(old)]), targetFolder=self.lib)[0], [])

    def test_taken_name_gets_a_suffix_and_keeps_it(self):
        taken = os.path.join(self.lib, "Acme - 2024-05-06 - Jane Doe Mary Major - Hot Day.mp4")
        old = os.path.join(self.lib, "x", "abc.mp4")
        touch(taken)
        touch(old)
        moves, _ = self.plan(scene(files=[video(old)]), targetFolder=self.lib)
        self.assertTrue(moves[0]["new"].endswith("Hot Day_1.mp4"))
        os.rename(old, moves[0]["new"])
        self.assertEqual(self.plan(scene(files=[video(moves[0]["new"])]), targetFolder=self.lib)[0], [])

    def test_second_file_of_a_scene_gets_a_suffix(self):
        a, b = os.path.join(self.lib, "a.mp4"), os.path.join(self.lib, "b.mkv")
        touch(a)
        touch(b)
        moves, _ = self.plan(scene(files=[video(a), video(b, "11")]))
        self.assertEqual([os.path.basename(m["new"]) for m in moves],
                         ["Acme - 2024-05-06 - Jane Doe Mary Major - Hot Day.mp4",
                          "Acme - 2024-05-06 - Jane Doe Mary Major - Hot Day_1.mkv"])

    def test_same_target_is_not_given_out_twice(self):
        claimed = set()
        settings = renamer.read_settings({"targetFolder": self.lib})
        first = renamer.plan_scene(scene("1", [video(os.path.join(self.lib, "a", "x.mp4"))]), settings, [self.lib], claimed)[0]
        second = renamer.plan_scene(scene("2", [video(os.path.join(self.lib, "b", "x.mp4"), "11")]), settings, [self.lib], claimed)[0]
        self.assertNotEqual(first[0]["new"], second[0]["new"])

    def test_move_incomplete_keeps_the_name(self):
        old = os.path.join(self.lib, "Release", "raw-name.mp4")
        touch(old)
        incomplete = scene(title="", files=[video(old)])
        self.assertEqual(self.plan(incomplete, targetFolder=self.lib)[0], [])
        moves, notes = self.plan(incomplete, targetFolder=self.lib, moveIncomplete=True)
        self.assertEqual(moves[0]["new"], os.path.join(self.lib, "raw-name.mp4"))
        self.assertIn("moved with its name", notes[0][1])
        self.assertEqual(self.plan(incomplete, targetFolder="-", moveIncomplete=True)[0], [], "kept in its folder")
        touch(os.path.join(self.lib, "raw-name.mp4"))
        self.assertTrue(self.plan(incomplete, targetFolder=self.lib, moveIncomplete=True)[0][0]["new"].endswith("raw-name_1.mp4"))

    def test_skips(self):
        old = os.path.join(self.lib, "a.mp4")
        moves, notes = self.plan(scene(files=[video(old, zip_file={"id": "5"})]))
        self.assertEqual(moves, [])
        self.assertIn("zip", notes[0][1])
        moves, notes = self.plan(scene(title="", files=[video(old)]))
        self.assertEqual(moves, [])
        self.assertIn("not renamed", notes[0][1])

    def test_associated_files(self):
        old = os.path.join(self.lib, "movie.mp4")
        for name in ("movie.srt", "movie.en.srt", "movie.funscript", "movie.2.srt", "movie.nfo", "movies.srt"):
            touch(os.path.join(self.lib, name))
        self.assertEqual(renamer.associated_files(old, SETTINGS["associated"]), [".en.srt", ".funscript", ".srt"])


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lib = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.old = os.path.join(self.lib, "Release", "abc.mp4")
        touch(self.old)
        touch(os.path.join(self.lib, "Release", "abc.en.srt"))
        self.new = os.path.join(self.lib, "Acme - 2024-05-06 - Jane Doe Mary Major - Hot Day.mp4")

    def stash(self, **settings):
        return FakeStash(self.lib, [scene("7", [video(self.old)])], settings)

    def snapshot(self):
        return sorted(os.path.relpath(os.path.join(d, n), self.lib)
                      for d, dirs, files in os.walk(self.lib) for n in dirs + files)

    def hook(self, kind="Scene.Update.Post"):
        return {"hookContext": {"id": 7, "type": kind}}

    def test_dry_run_is_the_default_and_writes_nothing(self):
        before = self.snapshot()
        for args in (self.hook(), {"mode": "preview"}):
            stash = self.stash(targetFolder=self.lib)
            with mock.patch("os.rename") as rename, mock.patch("os.rmdir") as rmdir:
                result, log = run_plugin(stash, args)
            self.assertEqual((stash.moves, rename.called, rmdir.called), ([], False, False))
            self.assertIn("[dry run]", log)
            self.assertIn("1 file(s) would be renamed", result)
        self.assertEqual(self.snapshot(), before)

    def test_preview_stays_dry_with_apply_on(self):
        stash = self.stash(applyChanges=True, targetFolder=self.lib)
        result, _ = run_plugin(stash, {"mode": "preview"})
        self.assertEqual(stash.moves, [])
        self.assertIn("Dry run", result)

    def test_writer_refuses_in_dry_run(self):
        writer = renamer.Writer(lambda *a: self.fail("no Stash call expected"), dry=True)
        for call in (lambda: writer.move_file("1", self.lib, "x.mp4"),
                     lambda: writer.rename(self.old, self.old + ".x"),
                     lambda: writer.rmdir(self.lib)):
            self.assertRaises(renamer.DryRunViolation, call)
        self.assertTrue(os.path.exists(self.old))

    def test_rename_task_needs_apply(self):
        with self.assertRaisesRegex(RuntimeError, "Apply changes"):
            run_plugin(self.stash(targetFolder=self.lib), {"mode": "rename"})

    def test_hook_moves_file_associated_files_and_removes_folder(self):
        stash = self.stash(applyChanges=True, targetFolder=self.lib)
        result, _ = run_plugin(stash, self.hook())
        self.assertEqual(result, "1 file(s) renamed, 0 skipped")
        self.assertEqual(stash.moves, [{"ids": ["10"], "destination_folder": self.lib,
                                        "destination_basename": os.path.basename(self.new)}])
        self.assertTrue(os.path.exists(self.new))
        self.assertTrue(os.path.exists(self.new[:-4] + ".en.srt"))
        self.assertFalse(os.path.exists(os.path.join(self.lib, "Release")))

    def test_folder_with_other_files_stays(self):
        touch(os.path.join(self.lib, "Release", "Sample", "sample.mkv"))
        _, log = run_plugin(self.stash(applyChanges=True, targetFolder=self.lib, leftoverLimit=10), self.hook())
        self.assertTrue(os.path.exists(os.path.join(self.lib, "Release", "Sample", "sample.mkv")))
        self.assertIn("Sample/sample.mkv is not a leftover", log)

    def test_library_root_is_never_removed(self):
        root_file = os.path.join(self.lib, "abc.mp4")
        os.rename(self.old, root_file)
        sub = os.path.join(self.lib, "Sub")
        stash = FakeStash(self.lib, [scene("7", [video(root_file)])], {"applyChanges": True, "targetFolder": sub})
        os.remove(os.path.join(self.lib, "Release", "abc.en.srt"))
        os.rmdir(os.path.join(self.lib, "Release"))
        run_plugin(stash, self.hook())
        self.assertTrue(os.path.isdir(self.lib))
        self.assertTrue(os.path.exists(os.path.join(sub, os.path.basename(self.new))))

    def test_hook_ignores_other_events_and_can_be_off(self):
        stash = self.stash(applyChanges=True)
        self.assertEqual(run_plugin(stash, self.hook("Scene.Create.Post"))[0], "nothing to do")
        stash = self.stash(applyChanges=True, disableOnSave=True)
        self.assertEqual(run_plugin(stash, self.hook())[0], "renaming on save is off")
        self.assertEqual(stash.moves, [])

    def test_only_organized(self):
        stash = self.stash(applyChanges=True, onlyOrganized=True)
        run_plugin(stash, self.hook())
        self.assertEqual(stash.moves, [])

    def test_target_outside_library_is_refused(self):
        with self.assertRaisesRegex(ValueError, "not inside a Stash library"):
            run_plugin(self.stash(applyChanges=True, targetFolder="/elsewhere"), self.hook())

    def test_failed_move_is_reported_and_others_go_on(self):
        other = os.path.join(self.lib, "B", "b.mp4")
        touch(other)
        stash = FakeStash(self.lib, [scene("7", [video(self.old)]),
                                     scene("8", [video(other, "11")], title="Other")],
                          {"applyChanges": True, "targetFolder": self.lib})
        real = stash.__call__

        def failing(query, variables=None):
            if "moveFiles" in query and variables["input"]["ids"] == ["10"]:
                raise RuntimeError("database is locked")
            return real(query, variables)
        result, log = run_plugin(failing, {"mode": "rename"})
        self.assertIn("1 file(s) renamed", result)
        self.assertIn("1 error(s)", result)
        self.assertIn("database is locked", log)
        self.assertTrue(os.path.exists(self.old))

    def test_main_reports_errors_as_json(self):
        payload = json.dumps({"args": {"mode": "nonsense"}, "server_connection": {}})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(payload)), mock.patch("sys.stdout", out), redirect_stderr(err):
            renamer.main()
        self.assertIn("Unknown mode", json.loads(out.getvalue())["error"])

    def test_graphql_errors_raise(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b'{"errors": [{"message": "boom"}], "data": null}'
        opener = mock.MagicMock()
        opener.open.return_value = response
        with self.assertRaisesRegex(RuntimeError, "boom"):
            renamer.graphql("http://x/graphql", {}, "query { x }", None, 1, opener)


def image(image_id, path, **values):
    data = {"id": image_id, "title": None, "rating100": None, "organized": False, "o_counter": 0,
            "tags": [], "performers": [], "galleries": [], "visual_files": [{"path": path}]}
    data.update(values)
    return data


class CleanupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lib = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.release = os.path.join(self.lib, "Release")
        self.old = os.path.join(self.release, "abc.mp4")
        self.cover = os.path.join(self.release, "cover.jpg")
        for path in (self.old, self.cover, os.path.join(self.release, "info.NFO"),
                     os.path.join(self.release, "Screens", "s1.png")):
            touch(path)

    def run_hook(self, images=None, galleries=(), scenes=(), **settings):
        settings = {"applyChanges": True, "targetFolder": self.lib, "leftoverLimit": 10, **settings}
        images = [image("50", self.cover)] if images is None else images
        stash = FakeStash(self.lib, [scene("7", [video(self.old)]), *scenes], settings, images, galleries)
        result, log = run_plugin(stash, {"hookContext": {"id": 7, "type": "Scene.Update.Post"}})
        return stash, result, log

    def test_leftovers_go_with_the_folder(self):
        stash, result, log = self.run_hook()
        self.assertFalse(os.path.exists(self.release))
        self.assertEqual(stash.destroyed, ["50"])
        self.assertIn("Removed folder", log)
        self.assertNotIn("error", result)

    def test_dry_run_only_tells(self):
        stash, _, log = self.run_hook(applyChanges=False)
        self.assertIn("[dry run] Would remove folder " + self.release + " with 3 leftover file(s)", log)
        self.assertEqual((stash.moves, stash.destroyed), ([], []))
        self.assertTrue(os.path.exists(self.cover))

    def test_by_default_only_empty_folders_go(self):
        _, _, log = self.run_hook(leftoverLimit=0)
        self.assertIn("3 files left (limit 0)", log)
        self.assertTrue(os.path.exists(self.cover))

    def test_limit(self):
        _, _, log = self.run_hook(leftoverLimit=2)
        self.assertIn("3 files left (limit 2)", log)
        self.assertTrue(os.path.exists(self.cover))

    def test_patterns_are_a_setting(self):
        _, _, log = self.run_hook(leftoverPatterns="*.jpg,*.png")
        self.assertIn("info.NFO is not a leftover", log)

    def test_stash_scene_without_file_keeps_the_folder(self):
        ghost = scene("8", [video(os.path.join(self.release, "missing.mp4"), "11")])
        _, _, log = self.run_hook(scenes=[ghost])
        self.assertIn("Stash still has scene 8", log)
        self.assertTrue(os.path.exists(self.cover))

    def test_worked_on_image_keeps_the_folder(self):
        stash, _, log = self.run_hook(images=[image("50", self.cover, rating100=60)])
        self.assertIn("image 50 in it has been worked on", log)
        self.assertEqual(stash.destroyed, [])

    def test_gallery_keeps_the_folder(self):
        _, _, log = self.run_hook(galleries=[{"id": "3", "folder": {"path": self.release}, "files": []}])
        self.assertIn("gallery 3", log)
        self.assertTrue(os.path.exists(self.cover))

    def test_outer_folder_goes_too_when_it_is_done(self):
        nested = os.path.join(self.lib, "Pack", "Release")
        os.makedirs(os.path.dirname(nested))
        os.rename(self.release, nested)
        self.old, self.cover = os.path.join(nested, "abc.mp4"), os.path.join(nested, "cover.jpg")
        touch(os.path.join(self.lib, "Pack", "pack.nfo"))
        _, _, log = self.run_hook()
        self.assertFalse(os.path.exists(os.path.join(self.lib, "Pack")))
        self.assertIn("; removed folder " + os.path.join(self.lib, "Pack") + " with 1 leftover file(s)", log)

    def test_outer_folder_with_other_releases_stays(self):
        nested = os.path.join(self.lib, "Pack", "Release")
        os.makedirs(os.path.dirname(nested))
        os.rename(self.release, nested)
        self.old, self.cover = os.path.join(nested, "abc.mp4"), os.path.join(nested, "cover.jpg")
        touch(os.path.join(self.lib, "Pack", "Other", "other.mkv"))
        self.run_hook()
        self.assertFalse(os.path.exists(nested))
        self.assertTrue(os.path.exists(os.path.join(self.lib, "Pack", "Other", "other.mkv")))

    def test_target_inside_the_folder_keeps_it(self):
        _, _, log = self.run_hook(targetFolder=os.path.join(self.release, "Sorted"))
        self.assertIn("the target folder is in it", log)


if __name__ == "__main__":
    unittest.main()
