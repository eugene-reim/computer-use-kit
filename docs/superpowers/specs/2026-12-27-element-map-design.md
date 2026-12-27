# Element map for ui.py: hybrid AT-SPI + OCR + simple CV design

## Intent and why

The model using this toolkit often cannot find UI elements on a screenshot
and takes repeated screenshots of the same view while searching. Each extra
screenshot is a slow round trip and often does not help: icons without text,
dense toolbars and Wine apps expose nothing useful through AT-SPI, while OCR
alone returns raw words without grouping or clickable geometry.

Goal: turn one existing screenshot into a single "element map": an annotated
copy of the image with numbered boxes plus a compact text/JSON table of
elements, so the model can act by element number or center pixel in one step
instead of guessing. The map combines three sources that are already
available in the toolkit:

- AT-SPI accessibility tree (`ax.py list`): roles, names, actions, extents.
- OCR (`ocr.py image --json`): text lines with boxes.
- Simple CV pass on the screenshot (Pillow only): icon/button-like regions
  found by edge density, covering what neither AT-SPI nor OCR locates.

## Goals

- `ui.py map` produces, from the last `ui.py` shot state and without taking a
  new screenshot: an annotated PNG overlay, a per-session map JSON, and a
  compact text table (plus `--json` mode) listing numbered elements with
  source, kind/label, view-pixel box, click center in view pixels and mapped
  root coordinates.
- Annotated overlay image has the same dimensions as the view image, so the
  existing pixel-to-root mapping line remains valid and the model can click
  either by element number or by the printed pixel coordinates.
- `ui.py click-map N` clicks the center of element N from the last map,
  reusing the existing click-pixel pipeline (mapping, shared pointer, overlay
  indicator pulse, post-shot behavior), and refuses with a clear error when
  the map is stale relative to the current shot state.
- Elements are deduplicated and numbered in reading order; a missing OCR or
  AT-SPI backend degrades gracefully to the remaining sources.
- No new third-party dependency: Pillow (already required) and the standard
  library only.

## Non-goals

- No ML models, neural detectors or vision-language models. No onnxruntime,
  OpenCV or numpy requirement.
- No general-purpose UI semantics, no element graph, no multi-window or
  multi-workspace discovery: only what is visible in the last shot view.
- No automatic actions or decisions by the map: it is read-only for the
  screen; only `click-map` performs a pointer action.
- Not replacing `ax.py`, `ocr.py`, `shot.py`, `ui.py find` or the existing
  shot state format and mapping rules.

## Anti-goals (failure even if it works technically)

- A noisy overlay with more boxes than the model can usefully read, or
  candidate boxes that overlap text/AT-SPI elements.
- Slow map generation (the point is fewer round trips; a map call should be
  about the cost of one screenshot plus OCR, not seconds of heavy CV).
- Breaking the existing ui.py state contract: `map` must not create a new
  shot state and `click-map` must not map against a different image than the
  one the boxes were computed on.
- Silent wrong coordinates: any mismatch between state and map must fail
  loudly.

## Constraints

- Tracked files ASCII only; docs in English. Runtime labels (app/OCR text)
  may be Unicode.
- Session-scoped artifacts under `/tmp/opencode/computer-use/`, keyed like
  the existing `last-ui-<hash>.json` (sha256 of `OPENCODE_SESSION_ID` first
  16 hex chars; same session resolution as ui.py/ocr.py).
- Existing runtime: `ui.py` imports `session_env` and `cursorctl`; sibling
  script modules are imported as regular modules in tests via `sys.path`.
- Canonical checks: `python3 scripts/check.py` (compile, unittest including
  tests/test_harness.py, ASCII scan, git diff check).
- Tests must not require real Tesseract, real AT-SPI, or a live desktop;
  mock subprocess calls and use PIL-generated synthetic images, following
  tests/test_ui.py and tests/test_shot.py conventions.

## Approaches considered

1. Hybrid AT-SPI + OCR + simple CV map (picked).
   Reuses the working pieces, no new dependencies, fast on CPU, deterministic.
   Weaker on icon-only apps without AT-SPI (Wine), covered partially by CV
   candidates.
2. Local UI detector model (OmniParser-style ONNX YOLO) + OCR.
   Better cross-app visual element detection, but adds onnxruntime and model
   files, 1-2 s CPU per screenshot, and a model distribution story. Deferred
   as an optional later layer; the map output format should leave room for a
   future `source=detector` value.
3. Local vision-language model (UI-TARS, Moondream, Qwen2.5-VL via llama.cpp).
   Understands meaning, but no GPU on the target machine (Ryzen 5700X, 31 GB
   RAM), multi-second to tens-of-seconds latency, GB downloads, unstable
   coordinates. Not suitable for a tight look-act loop.

Chosen: approach 1, because the user wants fewer screenshots and faster
element finding with the least new machinery, and it validates the idea
before any heavy dependency decision.

## Design

### Command surface (skill/scripts/ui.py)

- `ui.py map [--app NAME] [--limit N] [--cv-max N] [--no-ocr] [--no-ax]
  [--no-cv] [--out PATH] [--json]`
  - Works on the last shot state for the session; does not take a screenshot
    and does not modify the state file. Missing state errors like
    click-pixel ("no previous shot for this session; run ui.py shot first").
  - Runs, unless disabled: AT-SPI list through `ax.py list` (with a raised
    limit, filtered to the shot view), OCR through `ocr.py image PATH --json`
    on the state image, and the in-process CV pass on the state image.
  - Writes the annotated PNG (default
    `/tmp/opencode/computer-use/maps/map-<session-hash>.png`; `--out PATH`
    overrides only this PNG path) and the map JSON (fixed session path
    `/tmp/opencode/computer-use/maps/last-map-<session-hash>.json`, written
    atomically like `save_state`). Map artifacts live in the `maps/`
    subdirectory so `ocr.py`'s newest-image fallback in `WORK_DIR` (which
    scans only files directly in `WORK_DIR`) cannot pick the annotated PNG.
  - stdout (text): one summary line
    `overlay=<path> map=<json path> elements=<N> truncated=<count> ax=<on|off|unavailable> ax_skipped=<n> ax_unlocated=<n> ocr=<on|off|unavailable> cv=<on|off|unavailable>`
    then 1-based lines
    `[i] src=<ax|ocr|cv> kind=<role|text|region> label="<text>" px=<x>,<y> root=<x>,<y> box=<x>,<y>,<w>,<h>`
    and the existing `mapping=` line so the model keeps the coordinate rule.
    `truncated` is the integer count of elements dropped by `--limit` and CV
    internal failure is reported as `cv=unavailable` (skipped with warning).
  - `--json` prints one JSON object instead with keys: `version` (1),
    `session`, `created`, `overlay`, `state` (snapshot object: `path`,
    `root_x`, `root_y`, `full_w`, `full_h`, `crop_x`, `crop_y`, `crop_w`,
    `crop_h`, `view_w`, `view_h`, `scale`, `source`, `xid`, `updated`),
    `counters` (`elements`, `truncated`, `ax`, `ax_skipped`, `ax_unlocated`,
    `ocr`, `cv`), `elements` array.
- `ui.py click-map N [--button left|right|middle] [--double] [--no-shot]
  [--shot]`
  - Loads the session map JSON, verifies its state snapshot equals the
    current shot state (image path, updated, view size, scale, root/crop);
    mismatch, missing map or out-of-range N fail through the normal UIError
    path (message on stderr, exit code 1, matching all other ui.py errors;
    argparse usage errors keep exit code 2) and ask to rerun `ui.py map`.
  - Resolves element N (1-based), takes its view-pixel center and performs
    the same shared-pointer click, indicator pulse, mapping and post-shot
    handling as `click-pixel` for those pixels.

### Element model

Each element in the map JSON:

- `index`: 1-based integer after merge/sort/limit.
- `source`: `ax` | `ocr` | `cv` (reserved for later: `detector`).
- `kind`: AT-SPI role for `ax`; `text` for `ocr`; `region` for `cv`.
- `label`: AT-SPI name for `ax`; line text for `ocr`; empty for `cv`.
- `actions`: AX only, the AT-SPI actions string (comma-joined or empty);
  empty for other sources.
- `box`: `{x, y, w, h}` in view pixels, clamped to the view bounds, integers.
- `center`: `{px, py}` view-pixel click point (box center, integers).
- `root`: `{x, y}` mapped through the documented state formula
  `root_x + crop_x + px / scale, root_y + crop_y + py / scale`.

Every listed element has a valid box and center and is a valid `click-map`
target (the click goes to the box center).

### AT-SPI source

- Run `ax.py list --limit <raised limit, e.g. 300>` with `--app NAME` when
  given. When `--app` is omitted and the shot state is a window with an xid,
  query the window wmclass via the existing `xwin` helper and use it as the
  app filter when a matching AT-SPI app exists (case-insensitive compare);
  otherwise list all apps and filter by view intersection.
- Parse `app=... role=... name=... extents=... actions=...` lines by their
  ordered field markers (names may contain spaces).
- Include only actionable AX elements (actions other than `-`). Named
  non-actionable AX nodes (labels, panels, containers) are skipped and
  counted as `ax_skipped=<n>`; visible text is already covered by OCR.
- Collapse AX-AX duplicates with identical (role, name, rounded box) using a
  seen-set, matching the existing `ax.py click` candidate dedupe intent.
- Extents validity mirrors `ui.py find` exactly: usable only when
  `ew > 0 and eh > 0 and (ex > 0 or ey > 0)`. Elements with unusable extents
  are not listed; they contribute to `ax_unlocated=<n>` so the model knows
  AT-SPI sees actionable controls but the system does not report their bounds.
- Convert valid root extents to view-pixel boxes with the state transform;
  keep elements whose box intersects the view; drop the rest.
- AX unavailable (no gi/AT-SPI, non-zero exit): treat as unavailable, keep
  OCR/CV results, print a warning on stderr and `ax=unavailable`.

### OCR source

- Run `ocr.py image <state path> --json`; parse `lines` only (one element per
  text line, not per word), with `x, y, w, h` already in view pixels.
- OCR failure or missing Tesseract: continue with other sources, warn on
  stderr, report `ocr=unavailable`.

### CV pass (Pillow only, in-process)

Deterministic heuristic; exact thresholds are builder-owned and tuned against
test screenshots, with these properties:

- Work on grayscale at full view resolution by default (`CV_DOWNSCALE = 1`,
  with an optional non-ringing `Image.BOX` downscale for any other factor);
  compute an edge mask with a Pillow filter and fixed threshold. Full
  resolution avoids resampling halos that bridge narrow gaps between adjacent
  controls or add inner edge rings.
- Enclosed non-edge regions inside the edge mask (after clearing the
  one-pixel image frame so only genuinely enclosed regions count) define
  candidates, with each control interior yielding one box mapped back to view
  pixels even when an in-gap fragment bridges edge rings or touches a fill;
  tiny fragment holes stay below the minimum size and thin edge-halo regions
  are deduped. An enclosed region with a narrow neck (sparse columns/rows
  below one fifth of its densest profile and up to the merge gap wide between
  dense sides) is split only when at least two valid standalone pieces result,
  so controls in a bridged region stay separate even when the bridged region
  itself exceeds the span limit.
- Dedupe overlapping or concentric candidates, keeping the tighter box: a
  candidate is dropped when its overlap is at least 0.80 of the smaller box
  and the smaller area is at least 0.25 of the larger (comparable duplicates
  such as an outer ring or halo around a control); boxes that differ greatly
  in size (a container and a small child) are both kept.
- Drop candidates smaller than a minimum size, candidates larger than a
  sensible maximum fraction of the view, and candidates overlapping AX/OCR
  boxes beyond a threshold.
- Cap by `--cv-max` (default 20), keeping the strongest candidates.
- Any internal CV error skips the CV source with a warning; it never fails
  the map.

### Merge, ordering, limits

- If an OCR line center is inside an AX box or overlaps it by more than half
  the smaller area, drop the OCR entry; if the AX element has an empty name,
  use the OCR text as its label.
- Drop CV candidates that overlap an AX or OCR box beyond the threshold.
- Sort remaining elements in reading order (center-y row band, then
  center-x), then apply `--limit` (default 60) by priority: located AX
  (actionable first), OCR lines, CV candidates. Number the kept elements 1..N
  in reading order; the count of dropped elements is reported as
  `truncated=<count>` in the summary line.

### Overlay image

- Same width and height as the view image; drawn with Pillow.
- Rectangle outline per element, colored by source (for example AX green,
  OCR blue, CV amber), plus a small numbered badge with the digits drawn over
  a filled rectangle so they stay readable on any background.
- Numbered list is the only label text on the image; full labels stay in the
  text table (avoids drawing arbitrary Unicode with the default font).

### Module layout

- New module `skill/scripts/element_map.py` with pure functions: parse AX
  list lines, parse OCR JSON lines, run the CV pass on a PIL image, merge and
  sort elements, build the map dict, draw the overlay, format text/JSON
  output. No subprocess or filesystem state inside these functions where
  practical.
- `ui.py` keeps CLI parsing, session state lookup, subprocess calls to
  `ax.py`/`ocr.py`, file writes and `click-map` validation/clicking.
- `click-map` resolves to the existing click-pixel internals; no duplicated
  pointer code.

### Docs and tests to update

- `skill/scripts/ui.py` docstring command list.
- `skill/SKILL.md` primary workflow bullet and helper command block.
- `README.md` feature list, quick start and architecture notes.
- `AGENTS.md` architecture notes (map/click-map and element_map.py).
- `docs/README.md` artifact map if it lists scripts.
- New `tests/test_element_map.py` for pure functions (synthetic PIL images,
  AX/OCR line parsing, merge/sort, overlay size, click point mapping) and
  `tests/test_ui.py` additions for `cmd_map`/`cmd_click_map` with mocked
  subprocess and temp session directory.

## What is left to the builder

- Choose concrete CV thresholds, component min/max sizes, merge gaps and
  overlap thresholds, and verify them on real screenshots (a scratch smoke
  screenshot from this desktop) while keeping CV conservative.
- Decide badge placement details (top-left offset, padding) and colors that
  stay readable on light and dark themes.
- Determine the exact `xwin` invocation used to read wmclass for a window xid
  and the case-insensitive app match rule against `ax.py apps` output.
- Decide message wording for missing/stale map and out-of-range N (same
  `UIError` path, exit code 1) and how `--json` interacts with errors.
- Keep `ui.py` under its current structure and test mocking patterns; avoid
  duplicating pointer/click logic.
