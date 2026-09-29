# B-7 remainder: the choice on the profile, and the tokens that do not pass

B-7 is partially landed (`951a23a`): the theme is resolved server-side before the first paint
(?theme= -> context -> spotify_theme cookie -> auto), the control is one GET form of a single hidden
field, and 59 unit + 10 Chromium tests pass. Two things are missing, and the roadmap row says the
item is only done when they are:

1. **"persists across devices (stored on the profile, not only in localStorage)"** - today it is a
   per-browser cookie (a conftest note: even that cookie path is correct, it is just not per-profile).
   `base.html` ALREADY reads a `theme` context var that outranks the cookie, so the remainder is:
   (a) a POST route in `src/spotify_ai/web/pages.py` (a plain form post, no JS required) that writes
   the choice into `sync_state` (source="web_theme", details={"theme": ...}) and redirects back to a
   same-origin path only; (b) `_render` reading that row and putting `theme` in the context. Follow
   the file's existing degraded-mode discipline: if the database is unavailable the render must still
   succeed (the cookie still applies), and a failed write must not 500 the page.
2. **"both themes pass contrast checks"** - the agent that landed the toggle measured and refused to
   claim two token families: `--color-text-muted` (3.06:1 on light, 2.51:1 on dark) and B-1's
   `--color-accent` (2.48:1 on light surfaces). Do not silently re-tune B-1's brand ramp: either
   fix the specific pairings that fail AA and show the before/after measurements, or, where the
   token is decorative and never carries text, say which pairings are exempt and why.

Ownership: `src/spotify_ai/web/pages.py`, `src/spotify_ai/web/static/css/design-tokens.css`,
`src/spotify_ai/web/static/css/style.css`, `src/spotify_ai/web/templates/base.html`,
`tests/test_theme_toggle.py`, `tests/e2e/test_theme_toggle.py`. Nothing else.

Evidence required: a cookie-less request with the row present renders the stored theme (prove the
row was read, e.g. by writing it and rendering in a fresh client with no cookie); a POST sets the
row and redirects; contrast before/after numbers per token; the design-token ratchet still passes
(`tests/test_design_tokens.py`), and 380 px still has no horizontal overflow
(`tests/e2e/test_mobile_layout.py`, 26 passed).
