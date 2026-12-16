import pathlib
import re

WEB = pathlib.Path("src/spotify_ai/web")
COLOUR_LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
SPACING_LITERAL = re.compile(r"(?<![\w-])\d+(?:\.\d+)?(?:px|rem|em)(?![\w-])")
for name in [
    "library.html",
    "playlist.html",
    "playlist_insights.html",
    "track.html",
    "artist.html",
    "discography.html",
    "discography_artist.html",
]:
    p = WEB / "templates" / name
    t = p.read_text(errors="ignore")
    print(name, len(COLOUR_LITERAL.findall(t)), len(SPACING_LITERAL.findall(t)))
