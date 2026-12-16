# Changelog

## 0.9 — Windows portable preview

- Add a single Windows executable, independent tool dispatch, bundled dependencies, application icon, in-app verified face-model setup, and a Windows build workflow.
- Add packaged-runtime smoke checks for all six tool windows and source routing tests.
- Close inventory database connections after their transaction contexts, including exceptional exits, to release SQLite file handles on Windows.
- Add regression coverage for deterministic connection cleanup, commit and rollback.

## 0.8 — initial public source release

- Added burst/scene similarity with rotation and framing tolerance for related filename or capture-time sequences.
- Added document-image candidates based on filename and visual text-layout indicators.
- Added explicit review and quarantine for document candidates.
- Kept local face grouping and person-folder export from 0.7.
- Added repository documentation, dependency manifests and automated processing-test configuration.

## Previous local versions

- 0.7: Optional local face clustering, manual labels and per-person folders.
- 0.6.1: Bulk photo-review marking.
- 0.6: Perceptual photo similarity and manual quarantine.
- 0.5: Exact video duplicate detection and verified purge.
- 0.4: Photo/video separation.
- 0.3: Safe, reversible folder flattening.
- 0.2: Fast inventory and screenshot candidates.
- 0.1: Local inventory and SHA-256 duplicate analysis.
