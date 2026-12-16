# TASK-011 — Explainable, Actionable Taste Learning (2026-12-16)

The existing taste-learning stack already implements the acceptance clauses; this pass
verified them with a focused acceptance module and recorded the evidence.

## Where it lives

- **Explicit feedback capture:** `src/spotify_ai/services/feedback_service.py`
  (`SIGNAL_WEIGHTS`: like/save/repeat positive, dislike/unsave/dont_show negative;
  durable `app_feedback` rows).
- **Ranking:** `TasteEngine._score_row` blends acoustic match, artist affinity, genre
  affinity and the explicit feedback score (`feedback_scores`), so a dislike recorded on
  one turn changes the very next ranking.
- **Explanations:** `src/spotify_ai/services/recommend_service.py` (`explain_candidate`,
  `matched_features`, `EXPLANATION_SOURCES`) composes a `why` sentence and structured
  `evidence` entries naming the supporting signal (`app_feedback`,
  `taste_profiles.feature_prefs`, `taste_profiles.artist_affinity`,
  `taste_profiles.genre_affinity`, `listening_history`, `track_features`, …).
- **Actionable UI/API:** `src/spotify_ai/web/templates/recommend.html` renders the reason
  (`fy-why`) plus feedback controls posting to `/api/recommend/feedback`, and shows the
  live feedback loop (`#for-you-loop`). `GET /api/recommend/for-you` returns `explanation`
  and `evidence` per item; `POST /api/recommend/feedback` records the signal and reports
  its effect.

## Acceptance evidence

`tests/test_taste_learning_explainability.py`:

- `TestFeedbackChangesRanking` — like boosts / dislike demotes the same artist's score and
  flips the ordering of two candidates when feedback flips;
- `TestExplanationsCiteSignals` — explicit feedback leads the explanation, cites
  `app_feedback` in structured evidence, and every evidence source belongs to the named
  `EXPLANATION_SOURCES` vocabulary;
- `TestActionableSurface` — recommend page displays the explanation and feedback controls
  wired to the API.

Existing suites remain green: `tests/test_recommend_service.py` +
`tests/test_recommend_v2.py` (51 passed) and the new module (7 passed).
