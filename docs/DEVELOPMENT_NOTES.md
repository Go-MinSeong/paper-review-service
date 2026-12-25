# Development notes

Durable feedback and implementation lessons for later work. Keep temporary
plans and scratch analysis in ignored `dev/`; record only findings that should
change future implementation or review decisions here.

## 2026-11-17 — autonomous upgrade audit

### User direction

- The product should be reviewed and improved across features, bugs, and design
  without waiting for the user to identify each individual issue.
- For substantial rounds, collaborate through distinct software/QA,
  UI/UX/mobile, PM, virtual-user, and reviewer perspectives.
- Keep feedback, findings, and implementation lessons in versioned project
  documentation for future development.
- Work on an isolated branch and do not push unless the user asks.

### Findings and follow-up rules

- `DESIGN.md` had become a historical v0 proposal while the product had grown
  type-specific blog/article reviews, a workbench editor, reports, and mobile
  sync. Keep it aligned with current code; stale architecture documents can
  cause later changes to recreate removed flows or violate current contracts.
- The mobile pull response is remote input. Validate the slug, resolve the
  selected workbench, and prove it stays inside the configured library before
  writing. Keep timestamped history and atomically replace the file so repeated
  pulls do not erase the only backup or leave a partial review.
- Enforce one PDF size limit across both analyze-upload and reading-list-upload
  paths. Reject before creating library files; avoid loading the whole upload
  into memory when copying it.
- An opacity-only closed modal can still expose controls to keyboard navigation.
  Pair visibility state with ARIA state, trap focus, and return focus to the
  opener. Short mobile viewports need a scrollable dialog and reachable actions.
- The detail page shell has a fixed 51px toolbar offset (30px controls, 10px
  vertical padding, and a 1px border). Wrapping its toolbar
  without recalculating the content height overlaps the panes; compact windows
  should keep all actions reachable with horizontal scrolling unless the shell
  is redesigned to measure a variable toolbar height.
- In the native app, the transparent titlebar adds 28px above the toolbar, for
  a 79px total offset. Keep the pane height offset in sync or the lower edge is
  clipped by the fixed-height body.

### QA notes

- Cover remote path traversal, symlink escape, repeated backup, and atomic-write
  behavior with temporary-directory tests.
- Check both PDF upload routes at the size boundary and above it.
- FastAPI parses/spools multipart uploads before route code can inspect
  `UploadFile` size. The 100 MB check protects the library and in-memory copy,
  not the request parser's temporary spool; add a request-level limit only if
  that threat needs coverage.
- The mobile confirmation must name public Blob storage as well as the slot
  replacement. The API token does not make Blob objects private.
- Destructive confirms should start focus on Cancel. Global Enter handling must
  respect that focus instead of activating the primary action anyway.
- Static tests can protect ARIA/focus and responsive CSS contracts, but they do
  not replace a visual check in the running app. Report the distinction.
- This audit found no reason to add a frontend framework or a new runtime
  dependency for the scoped UI work.

### AI prompt audit follow-up

- Separate skill dispatch in chat does not guarantee type-aware analysis:
  Analyze has its own prompt builders for section explanations, the initial
  prelude, and the final HTML/Markdown report. Audit each path independently
  whenever adding a content type.
- Preserve the paper prompt contract while adding explicit blog/article guidance.
  For web sources, summarize the author's actual claims, examples, and evidence;
  do not manufacture peer review, datasets, experimental results, or academic
  follow-up citations. Test prompt contracts per type, including paper regression.

## 2026-12-25 — paper recommendations

- Do not cut candidates by trending rank. In the trial the papers that fit the
  work ranked 32nd to 392nd of about 450, and none were in the overall top 100.
  Rank and stars are display signals; the selection reads the whole window.
- Reasons quote private work notes. Keep them out of the repository, the
  workbench, and the mobile push (public Blob), and keep titles only in
  notifications. Do not send work notes to Papers with Code as a search query.
- User decisions: weekly on Monday, at most five, notify only when there are
  picks, add to the reading list only when the button is pressed.
- Headless selection calls load no user settings (`--setting-sources ""`):
  session hooks would otherwise record each run as a work session.

### Recommendation screen

- Keep the dated list visible while reading. Switch to inline details based on
  the space left after the sidebar. The sidebar changes at a viewport width
  of 880 px, so check the layout on both sides of that breakpoint.
- Check arrow-key selection, scroll and focus after refresh, and dismiss/undo
  with a long list. At 390 px, quickly collapse one paper and open the next.
  One parallel WebKit run missed the expanded state. The standalone run and
  20 repetitions passed. Check both the selected row and the visible detail.
- Use synthetic papers and intercept writes when testing saves, schedule
  changes and reruns. Keep screenshots with real recommendation reasons in
  ignored `dev/`.

## 2026-12-25 — personal card illustrations

- A checkout can have more pictures than an installed app because packaging
  deliberately excludes private artwork. Keep personal images and their
  `illustration_groups.local.json` in the user's Application Support folder.
  Preserve the packaging exclusions when diagnosing missing pictures.
- Check the signed app after replacement. Compare the gallery, groups and
  individual image responses with the files on disk. Check that requests
  from other hosts see only the shipped set. Use a temporary
  `PAPER_REVIEW_DATA_DIR` for upload and trash checks.
- Count only the independent reviewer's approved variants. Inspect the full
  image and the 305 × 132 center crop for readable faces, anatomy and light
  sources. Compare file contents when counting distinct pictures because
  different filenames can refer to identical artwork.
