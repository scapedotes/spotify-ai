import pathlib
import re

WEB = pathlib.Path("src/spotify_ai/web")
TOKEN_FILES = {
    "design-tokens.css",
    "components.css",
    "studio.css",
    "dashboard.css",
    "memory.css",
    "chat.css",
    "settings.css",
}
COLOUR_LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
SPACING_LITERAL = re.compile(r"(?<![\w-])\d+(?:\.\d+)?(?:px|rem|em)(?![\w-])")
files = [
    p
    for p in sorted(
        list((WEB / "templates").rglob("*.html"))
        + list((WEB / "static").rglob("*.css"))
        + list((WEB / "static").rglob("*.js"))
    )
    if p.name not in TOKEN_FILES
]
c = sum(len(COLOUR_LITERAL.findall(p.read_text(errors="ignore"))) for p in files)
s = sum(len(SPACING_LITERAL.findall(p.read_text(errors="ignore"))) for p in files)
print("colour", c, "/273  spacing", s, "/925")
for p in files:
    n = len(SPACING_LITERAL.findall(p.read_text(errors="ignore")))
    if p.name in (
        "page-core.css",
        "page-library.css",
        "page-discover.css",
        "page-you.css",
        "player.css",
        "pwa.css",
        "chat-player.css",
        "debug.css",
        "style.css",
    ):
        print(p.name, len(COLOUR_LITERAL.findall(p.read_text(errors="ignore"))), n)
