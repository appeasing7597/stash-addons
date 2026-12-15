# Changelog

Each plugin is released on its own, tagged `<id>-v<version>`.

## renamer 0.2.0

- *Target folder* empty (the default) now moves each file to the root of
  its Stash library; a single `-` keeps each file in its folder (the old
  default).
- *Move incomplete scenes too* works without a target folder set.

## renamer 0.1.0

First release: a rewrite of renamerOnUpdate.

- Renames and moves scene files from a template when a scene is saved,
  default `$studio - $date - $performer - $title`, fallback `$title`.
- Files move only through Stash's `moveFiles`, so disk and database always match.
- Dry run until *Apply changes* is on; the task *Preview renames* never writes.
- Subtitles and funscripts move along.
- Folders a scene was moved out of are removed when only leftovers are in them,
  including Stash images made from those leftovers; outer folders follow.
- *Move incomplete scenes too* moves scenes the template can't name, keeping
  their name.
- Settings in Stash's plugin settings instead of a config file.
