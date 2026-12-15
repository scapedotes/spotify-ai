"""Measure SpotRecap pages at 412x915 and 480x1040 (before/after UI density pass)."""

import json
import sys
import asyncio
from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:8765"
SIZES = [(412, 915), (480, 1040)]


async def discover_routes(pw):
    routes = {}
    b = await pw.chromium.launch()
    pg = await b.new_page()
    await pg.goto(BASE + "/library", wait_until="networkidle")
    hrefs = await pg.eval_on_selector_all(
        "a[href^='/playlist/']", "els => els.map(e => e.getAttribute('href'))"
    )
    pl = next((h for h in hrefs if "/insights" not in h and h.count("/") == 2), None)
    routes["playlist"] = pl
    try:
        await pg.goto(BASE + "/history", wait_until="networkidle")
        tr = await pg.eval_on_selector_all(
            "a[href^='/track/']", "els=>els.map(e=>e.getAttribute('href'))"
        )
        ar = await pg.eval_on_selector_all(
            "a[href^='/artist/']", "els=>els.map(e=>e.getAttribute('href'))"
        )
        if tr:
            routes["track"] = tr[0]
        if ar:
            routes["artist"] = ar[0]
    except Exception:
        pass
    try:
        await pg.goto(BASE + "/discography", wait_until="networkidle")
        d = await pg.eval_on_selector_all(
            "a[href^='/discover/discography/']",
            "els=>els.map(e=>e.getAttribute('href'))",
        )
        if d:
            routes["discography_artist"] = d[0]
    except Exception:
        pass
    await b.close()
    return routes


METRICS_JS = """
() => {
  const de = document.documentElement;
  const mc = document.querySelector('.main-content');
  const ph = document.querySelector('.page-header');
  const pt = document.querySelector('.page-title');
  const card = document.querySelector('.ui-card');
  const cb = document.querySelector('.card-body');
  const r = el => el ? el.getBoundingClientRect() : null;
  const st = el => el ? getComputedStyle(el) : null;
  const cards = [...document.querySelectorAll('.ui-card')];
  return {
    scrollWidth: de.scrollWidth,
    overflow: de.scrollWidth - window.innerWidth,
    mainPad: st(mc) ? st(mc).padding : null,
    mainWidth: mc ? Math.round(r(mc).width) : null,
    headerMB: st(ph) ? st(ph).marginBottom : null,
    titleFS: st(pt) ? st(pt).fontSize : null,
    cardCount: cards.length,
    cardPad: st(card) ? st(card).padding : null,
    cardWidth: card ? Math.round(r(card).width) : null,
    bodyH: r(cb) ? Math.round(r(cb).height) : null,
    tapSmall: [...document.querySelectorAll('a,button')].filter(e => {
      const b = e.getBoundingClientRect();
      if (b.width === 0 && b.height === 0) return false;
      return (b.width > 0 && b.width < 44) || (b.height > 0 && b.height < 44);
    }).slice(0, 12).map(e => (e.className || '').toString().slice(0, 50) + '|' + Math.round(e.getBoundingClientRect().width) + 'x' + Math.round(e.getBoundingClientRect().height)),
    contentHeight: de.scrollHeight,
  };
}
"""


async def main(stage):
    async with async_playwright() as pw:
        routes = await discover_routes(pw)
        print("ROUTES", json.dumps(routes))
        paths = {
            "library": "/library",
            "playlist": routes.get("playlist") or "/playlist/x",
            "playlist_insights": (routes.get("playlist") or "/playlist/x")
            + "/insights",
            "track": routes.get("track") or "/track/x",
            "artist": routes.get("artist") or "/artist/3677",
            "discography": "/discover/discography",
            "discography_artist": "/discover/discography/3677",
        }
        out = {}
        b = await pw.chromium.launch()
        for name, path in paths.items():
            if not path:
                out[name] = {"error": "no route"}
                continue
            for w, h in SIZES:
                key = f"{name}@{w}"
                try:
                    pg = await b.new_page(
                        viewport={"width": w, "height": h}, device_scale_factor=1
                    )
                    errs = []
                    pg.on(
                        "console",
                        lambda m, e=errs: (
                            e.append(m.text) if m.type == "error" else None
                        ),
                    )
                    pg.on("pageerror", lambda ex, e=errs: e.append(str(ex)))
                    await pg.goto(BASE + path, wait_until="networkidle", timeout=20000)
                    await pg.wait_for_timeout(400)
                    m = await pg.evaluate(METRICS_JS)
                    m["consoleErrors"] = errs[:5]
                    m["path"] = path
                    out[key] = m
                    await pg.screenshot(path=f"{stage}_{name}_{w}.png", full_page=False)
                    await pg.close()
                except Exception as ex:
                    out[key] = {"error": str(ex)[:200], "path": path}
        await b.close()
        print(json.dumps(out, indent=1))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "before"))
