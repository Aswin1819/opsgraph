"""Build docs/guide/opsgraph-guide.pdf from docs/guide/guide.md.

    python docs/guide/build_guide.py            (use the backend venv: needs markdown, playwright, pypdf)

Steps
  1. Read guide.md (front matter: title / subtitle / date).
  2. Render every ```mermaid block to SVG with mermaid.js in headless Chrome or Edge
     (no browser download: Playwright drives the installed browser). SVGs are saved in diagrams/.
  3. Markdown -> HTML, with the SVGs inlined as figures.
  4. Print to PDF twice. Pass 1 finds which page each heading landed on (hidden markers read back
     with pypdf). Pass 2 writes those page numbers into the table of contents. The TOC has the same
     size in both passes, so page numbers don't move between them.

Needs: mermaid.min.js in docs/guide/vendor/ (copied from the `mermaid` npm package, v11).
"""

from __future__ import annotations

import html
import re
import sys
from pathlib import Path

import markdown
from playwright.sync_api import sync_playwright
from pypdf import PdfReader

HERE = Path(__file__).resolve().parent
SRC = HERE / "guide.md"
OUT = HERE / "opsgraph-guide.pdf"
HTML_OUT = HERE / "opsgraph-guide.html"
DIAGRAMS = HERE / "diagrams"
MERMAID_JS = HERE / "vendor" / "mermaid.min.js"

CSS = """
@page { size: A4; margin: 18mm 16mm 20mm 16mm; }
body { font-family: "Segoe UI", system-ui, -apple-system, Arial, sans-serif; font-size: 10.5pt; line-height: 1.5;
       color: #1d232b; }
h1 { font-size: 19pt; margin: 0 0 10px; padding-bottom: 6px; border-bottom: 2px solid #2b5bd7;
     break-before: page; color: #14213d; }
h2 { font-size: 13.5pt; margin: 20px 0 6px; color: #14213d; break-after: avoid; }
h3 { font-size: 11.5pt; margin: 16px 0 4px; break-after: avoid; }
p, li { orphans: 3; widows: 3; }
code { font-family: Consolas, "Cascadia Mono", monospace; font-size: 9pt; background: #f1f3f6; padding: 0 3px;
       border-radius: 3px; }
pre { background: #f1f3f6; padding: 8px 10px; border-radius: 4px; font-size: 8.8pt; white-space: pre-wrap;
      break-inside: avoid; }
pre code { background: none; padding: 0; }
table { border-collapse: collapse; width: 100%; margin: 8px 0 12px; font-size: 9.3pt; break-inside: auto; }
tr { break-inside: avoid; }
th, td { border: 1px solid #d5dae1; padding: 4px 6px; text-align: left; vertical-align: top; }
th { background: #eef2f8; }
figure { margin: 10px 0 14px; text-align: center; break-inside: avoid; }
figure svg { max-width: 100%; max-height: 215mm; height: auto; }
figcaption { font-size: 8.8pt; color: #5b6472; margin-top: 4px; }
.marker { font-size: 1px; color: #ffffff; }
/* cover */
.cover { height: 250mm; display: flex; flex-direction: column; justify-content: center; }
.cover .t { font-size: 40pt; font-weight: 700; color: #14213d; }
.cover .s { font-size: 16pt; color: #2b5bd7; margin-top: 6px; }
.cover .d { font-size: 11pt; color: #5b6472; margin-top: 30px; }
.cover .blurb { font-size: 11pt; margin-top: 18px; max-width: 140mm; }
/* toc */
.toc { break-before: page; }
.toc h1 { break-before: avoid; }
.toc ol { list-style: none; padding: 0; margin: 0; }
.toc li { display: flex; align-items: baseline; margin: 3px 0; }
.toc li.l2 { padding-left: 16px; font-size: 9.6pt; color: #333a44; }
.toc li.l1 { font-weight: 600; margin-top: 8px; }
.toc .dots { flex: 1; border-bottom: 1px dotted #9aa3af; margin: 0 6px; transform: translateY(-3px); }
.toc .pg { min-width: 18px; text-align: right; font-variant-numeric: tabular-nums; }
"""


def front_matter(text: str) -> tuple[dict, str]:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        return {}, text
    meta = dict(line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)
    return {k.strip(): v.strip() for k, v in meta.items()}, text[m.end() :]


def render_mermaid(blocks: list[str], page) -> list[str]:
    """Render each Mermaid source to an SVG string inside one browser page."""
    page.set_content("<html><body></body></html>")
    page.add_script_tag(path=str(MERMAID_JS))
    page.evaluate("""() => mermaid.initialize({startOnLoad: false, theme: 'neutral', securityLevel: 'strict',
                                               fontFamily: 'Segoe UI, Arial, sans-serif',
                                               flowchart: {htmlLabels: true, curve: 'basis', nodeSpacing: 28, rankSpacing: 34, padding: 10},
                                               sequence: {actorMargin: 25, width: 105, height: 40, boxMargin: 6,
                                                          messageMargin: 28, mirrorActors: false,
                                                          messageFontSize: 15, actorFontSize: 15,
                                                          noteFontSize: 14}})""")
    out = []
    for i, src in enumerate(blocks):
        svg = page.evaluate("async ([id, src]) => (await mermaid.render(id, src)).svg", [f"d{i}", src])
        out.append(svg)
    return out


def build_html(meta: dict, body_md: str, svgs: list[str], toc_pages: dict[str, int] | None) -> tuple[str, list]:
    # Replace mermaid blocks with placeholders, convert markdown, then put the SVGs back.
    counter = iter(range(len(svgs)))

    def sub(_m):
        return f"\n\nMERMAIDFIG{next(counter)}\n\n"

    body_md = re.sub(r"```mermaid\n.*?```", sub, body_md, flags=re.S)
    md = markdown.Markdown(extensions=["tables", "fenced_code", "sane_lists"])
    body = md.convert(body_md)
    for i, svg in enumerate(svgs):
        body = body.replace(f"<p>MERMAIDFIG{i}</p>", f"<figure>{svg}</figure>")

    # Number headings with hidden markers so pass 1 can find their pages.
    headings = []

    def mark(m):
        level, text = int(m.group(1)), m.group(2)
        if level > 2:
            return m.group(0)
        hid = f"H{len(headings):03d}"
        headings.append((level, re.sub(r"<[^>]+>", "", text), hid))
        return f'<h{level} id="{hid}">{text}<span class="marker"> ~{hid}~</span></h{level}>'

    body = re.sub(r"<h([12])>(.*?)</h\1>", mark, body)

    toc_items = []
    for level, text, hid in headings:
        pg = str(toc_pages.get(hid, "")) if toc_pages else "00"
        toc_items.append(
            f'<li class="l{level}"><a href="#{hid}" style="color:inherit;text-decoration:none">'
            f'{html.escape(html.unescape(text))}</a><span class="dots"></span><span class="pg">{pg}</span></li>'
        )
    cover = f"""<section class="cover"><div class="t">{html.escape(meta.get("title", ""))}</div>
      <div class="s">{html.escape(meta.get("subtitle", ""))}</div>
      <div class="blurb">Supplier-risk data integration on real US government data: incremental pipelines,
      data-quality checks, entity resolution, and plain-English questions answered with safe SQL.</div>
      <div class="d">{html.escape(meta.get("date", ""))}</div></section>"""
    toc = f'<section class="toc"><h1 style="border:none">Contents</h1><ol>{"".join(toc_items)}</ol></section>'
    doc = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{html.escape(meta.get("title", ""))}</title>
      <style>{CSS}</style></head><body>{cover}{toc}{body}</body></html>"""
    return doc, headings


FOOTER = """<div style="width:100%;font-size:8px;color:#8a93a0;padding:0 16mm;display:flex;
  justify-content:space-between;font-family:Segoe UI,Arial,sans-serif"><span>OpsGraph: learning guide</span>
  <span><span class="pageNumber"></span> / <span class="totalPages"></span></span></div>"""


def print_pdf(page, doc: str, path: Path) -> None:
    HTML_OUT.write_text(doc, encoding="utf-8")
    page.goto(HTML_OUT.as_uri())
    page.wait_for_load_state("load")
    page.pdf(
        path=str(path),
        format="A4",
        print_background=True,
        display_header_footer=True,
        header_template="<div></div>",
        footer_template=FOOTER,
        margin={"top": "18mm", "bottom": "20mm", "left": "16mm", "right": "16mm"},
    )


def heading_pages(path: Path) -> dict[str, int]:
    found: dict[str, int] = {}
    for n, pg in enumerate(PdfReader(str(path)).pages, start=1):
        for hid in re.findall(r"~(H\d{3})~", pg.extract_text() or ""):
            found.setdefault(hid, n)
    return found


def launch(p):
    for channel in ("chrome", "msedge"):  # use an installed browser; nothing is downloaded
        try:
            return p.chromium.launch(channel=channel)
        except Exception:  # noqa: S112 - that browser isn't installed; try the next one
            continue
    return p.chromium.launch()  # falls back to Playwright's own Chromium if installed


def main() -> int:
    meta, body_md = front_matter(SRC.read_text(encoding="utf-8"))
    sources = re.findall(r"```mermaid\n(.*?)```", body_md, flags=re.S)
    DIAGRAMS.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = launch(p)
        page = browser.new_page()
        svgs = render_mermaid(sources, page)
        for i, svg in enumerate(svgs, start=1):
            (DIAGRAMS / f"diagram-{i:02d}.svg").write_text(svg, encoding="utf-8")
            (DIAGRAMS / f"diagram-{i:02d}.mmd").write_text(sources[i - 1], encoding="utf-8")
        doc, headings = build_html(meta, body_md, svgs, None)
        tmp = OUT.with_suffix(".pass1.pdf")
        print_pdf(page, doc, tmp)
        pages = heading_pages(tmp)
        missing = [h for _, _, h in headings if h not in pages]
        doc, _ = build_html(meta, body_md, svgs, pages)
        print_pdf(page, doc, OUT)
        tmp.unlink()
        browser.close()
    n = len(PdfReader(str(OUT)).pages)
    print(f"wrote {OUT} ({n} pages, {len(svgs)} diagrams, {len(headings)} TOC entries)")
    if missing:
        print("WARNING: headings not found in pass 1:", missing)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
