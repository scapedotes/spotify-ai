import asyncio
from playwright.async_api import async_playwright


async def main():
    paths = [
        "/playlist/1",
        "/playlist/1/insights",
        "/track/17916",
        "/library",
        "/discover/discography",
        "/discover/discography/3677",
        "/artist/3677",
    ]
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        for path in paths:
            pg = await b.new_page(viewport={"width": 412, "height": 915})
            await pg.goto("http://127.0.0.1:8765" + path, wait_until="networkidle")
            data = await pg.evaluate("""
() => {
  const out = [];
  const shell = document.querySelector('.page-shell') || document.querySelector('.main-content');
  for (const el of shell.children) {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    out.push((el.className||el.tagName).toString().slice(0,40)+" top="+Math.round(r.top)+" h="+Math.round(r.height)+" mb="+cs.marginBottom+" fs="+cs.fontSize);
  }
  return out;
}""")
            print("=====", path)
            for d in data:
                print("  ", d)
            await pg.close()
        await b.close()


asyncio.run(main())
