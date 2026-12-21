# Data coverage review for phone-first delivery

[Product order](ROADMAP.md) · [Execution roadmap](ROADMAP.execution.md) · [Tracker #58](https://github.com/phoenixclever69550/spotify-ai/issues/58) · [Fixture proposal #60](https://github.com/phoenixclever69550/spotify-ai/issues/60#issuecomment-7910003107)

This is the independent data review, not a new product phase or a live backlog. GitHub issue #60 owns decisions and claims. Review in parallel with [integration #59](https://github.com/phoenixclever69550/spotify-ai/issues/59); do not infer production gaps from [audit #52](https://github.com/phoenixclever69550/spotify-ai/pull/52) or these synthetic examples.

## Decisions before implementation

Reviewed against master `00ee5d5a492f5f724fef7985fd987d00cb09cf56` on 2026-12-21. Paths below are relative to `src/spotify_ai/`.

| Reviewer | Evidence and decision | Required handoff |
| --- | --- | --- |
| History | [Importer](src/spotify_ai/db/importer.py) `_record_exists` checks timestamp and resolved track ID. Skips also include missing metadata. [Sync previews](src/spotify_ai/bulk_sync/schemas.py) count playlist membership, not plays. | Separate raw duplicates from stored events. Declare complete UTC dates explicitly; never infer completeness from first and last play. |
| Enrichment | [Models](src/spotify_ai/db/models/__init__.py): `ListeningHistory.track_id` allows null; `TrackFeatures.track_id` is the primary key. [Feature service](src/spotify_ai/enrichment/audio_feature_service.py) can use Spotify, an LLM or a heuristic. | Test presence separately from provenance. Model incomplete payloads before persistence, not by inserting null into required fields. |
| Artwork | `Track`, `Album` and `Artist` do not declare `image_url` in those models. | Identify the snapshot producer, field and entity key per type or record unknown. Do not treat an unmapped field as missing artwork. |

## Fixture acceptance examples

Use UTC `[2026-07-15, 2026-11-09)`. A at July 15 00:00 twice, A at July 15 12:00, B at November 8 00:00. Exclude B at November 9 00:00. Isolate invalid timestamps as errors, not events.

| Measure | Expected result |
| --- | --- |
| Duplicate excess | Before deduplication, sum group size minus one over `(ts, track_id)` groups: 1/4 keyed events. Three distinct pairs remain. Do not equate `tracks_skipped` with duplicates. |
| Source | In a separate dated sample with `fixture`, `streaming_history_import`, null: 1/3 explicitly tagged, 1 unknown. The importer sets `streaming_history_import` even for synthetic input. |
| Feature absence | A has a valid row with energy zero, B has no row: 1/2 distinct played IDs missing. A partial input payload is a separate validation case. |
| Artwork | Per mapped entity type, null, whitespace and a URL give 2/3 missing. Omitted field: unknown, outside the denominator. |
| Quiet days | 115/117 complete dates without activity. Mark July 16 incomplete: 114/116 quiet, 1 unknown. Separately add a null-ID event on July 16 to the complete baseline: 114/117 quiet, keyed ratios unchanged. |
| Empty | Complete empty window: 117/117 quiet. Zero denominators: N/A. No declared coverage: 117 unknown dates, not 117 quiet days. |

## Release the next task

1. Data reviewer posts each decision, source permalink at reviewed SHA, expected vs observed evidence and unresolved assumptions in #60. Keep artwork unverified without a mapping. A quiet day does not establish missing history.
2. Maintainer accepts or returns each measure in #60. Only after acceptance, search for existing tests and PRs and assign a linked fixture-only packet for accepted scope. No production reads, external calls, migrations or backfills.
3. Coordinator links the decision in #58 at handoff and checks weekly. On changes to the importer, models, source mapping or window, reopen affected decisions and refresh evidence before reuse. Keep live status in GitHub; change this document only when scope, dependencies or expected results change.
