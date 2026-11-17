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
- The detail page shell has a fixed 49px toolbar offset. Wrapping its toolbar
  without recalculating the content height overlaps the panes; compact windows
  should keep all actions reachable with horizontal scrolling unless the shell
  is redesigned to measure a variable toolbar height.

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
- Static tests can protect ARIA/focus and responsive CSS contracts, but they do
  not replace a visual check in the running app. Report the distinction.
- This audit found no reason to add a frontend framework or a new runtime
  dependency for the scoped UI work.
