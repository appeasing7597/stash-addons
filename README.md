# stash-addons

Small plugins for [Stash](https://github.com/stashapp/stash).

## Installation

In Stash, open *Settings → Plugins → Available Plugins → Add Source* and
add this URL:

```
https://raw.githubusercontent.com/appeasing7597/stash-addons/main/index.yml
```

The plugins then appear in the list and can be installed and updated from
there. Each release is also on the
[releases page](https://github.com/appeasing7597/stash-addons/releases).

## Renamer

Renames and moves scene files from a template when you save a scene.

- Files are moved only through Stash's `moveFiles` mutation, so disk and
  database change together or not at all.
- **Dry run by default.** Until *Apply changes* is on in the plugin settings,
  the plugin only logs what it would rename.
- Default template `$studio - $date - $performer - $title`. When a field is
  empty, the fallback template (`$title`) is used; when that is empty too,
  the file is left alone. Fields in `{braces}` are optional.
- Files move to the root of their Stash library, or to *Target folder* when
  one is set (it must be inside a Stash library). A single `-` keeps each
  file in its folder.
- A folder a scene was moved out of is removed when only leftovers are in
  it: at most *Leftover files limit* files (0 by default, so only empty folders; 10 is a good value), all matching *Leftover
  patterns* (pictures, nfo, txt, sfv, md5, url). It stays when Stash has a
  scene or gallery in it, or an image someone has worked on. Images Stash
  made from leftovers during a scan are deleted through Stash.
- Subtitles and funscripts with the same name move along.

- An outer folder (a pack of releases) goes too once only leftovers are
  left in it.
- *Move incomplete scenes too*: files whose templates can't be filled move to
  the target folder (or library root) anyway, keeping their name. *Rename all scenes* then
  empties every release folder.

Tasks: **Preview renames** (never writes) and **Rename all scenes**.

Fields: `$title $studio $parent_studio $studio_family $studio_code $date $year
$performer $height $resolution $video_codec $audio_codec $rating`.

## Development

Standard library only, Python 3.

```sh
python3 -m unittest                                   # unit tests
STASH_BIN=/path/to/stash-linux python3 tests/e2e/run.py   # against a real Stash, needs ffmpeg
python3 scripts/build.py                              # build the plugin zips into dist/
python3 scripts/build.py --write-index                # update index.yml after a change
python3 scripts/build.py --check                      # index.yml matches the packages
```

Releasing a plugin: bump `version` in `plugins/<id>/<id>.yml`, add a
`## <id> <version>` entry to [CHANGELOG.md](CHANGELOG.md), run
`--write-index` and commit. Pushing the tag `<id>-v<version>` runs the tests
and publishes `<id>-<version>.zip` as a GitHub release, which is where
`index.yml` points Stash.

## License

AGPL-3.0-only, see [LICENSE](LICENSE).
