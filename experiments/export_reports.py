#!/usr/bin/env python3
"""Export the maintained experiment report.md files to self-contained PDFs.

Only report.pdf and an export receipt are written. Measurements, source
snapshots and PLAN/ANALYSIS documents are never modified by this utility.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import importlib.metadata
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlparse

EXPERIMENTS = Path(__file__).resolve().parent
PROJECT = EXPERIMENTS.parent
sys.path.insert(0, str(PROJECT / ".deps/reporting"))

try:
    import markdown
    from pypdf import PdfReader
    from pypdf.generic import ContentStream
    from weasyprint import HTML, default_url_fetcher
    from weasyprint.text.fonts import FontConfiguration
except ImportError as error:
    raise SystemExit(
        "Install project-local PDF dependencies first:\n"
        "python3 -m pip install --target .deps/reporting "
        "weasyprint==66.0 Markdown==3.8.2 pypdf==5.9.0"
    ) from error

CSS = """
@page {
  size: A4;
  margin: 18mm 16mm 18mm;
  @top-right { content: "ARCS 科研实验报告"; font-size: 8pt; color: #64748b; }
  @bottom-left { content: "ARCS · 2026-12-11"; font-size: 8pt; color: #64748b; }
  @bottom-right { content: "第 " counter(page) " 页"; font-size: 8pt; color: #64748b; }
}
html { font-family: "Droid Sans Fallback", "DejaVu Sans", sans-serif;
       font-size: 10pt; color: #172638; line-height: 1.55; }
body { margin: 0; }
h1 { font-size: 21pt; line-height: 1.3; margin: 0 0 12pt; color: #16324d; }
h2 { font-size: 14pt; line-height: 1.4; margin: 18pt 0 8pt;
     border-bottom: .7pt solid #cad5df; padding-bottom: 4pt; }
h3 { font-size: 11.5pt; line-height: 1.4; margin: 13pt 0 6pt; }
h1, h2, h3 { break-after: avoid; }
p { margin: 6pt 0; orphans: 3; widows: 3; }
strong { color: #142b42; }
a { color: #1d5d91; text-decoration: none; overflow-wrap: anywhere; }
ul, ol { padding-left: 18pt; margin: 6pt 0; }
li { margin: 3pt 0; }
blockquote { margin: 10pt 0; padding: 7pt 10pt; background: #eef4f8;
             border-left: 3pt solid #397ca8; }
table { border-collapse: collapse; width: 100%; table-layout: fixed;
        margin: 10pt 0; font-size: 8.8pt; line-height: 1.45; break-inside: avoid; }
thead { display: table-header-group; }
th, td { border: .5pt solid #cbd5df; padding: 5pt 4pt;
         vertical-align: top; overflow-wrap: anywhere; }
th { background: #edf3f7; color: #16324d; font-weight: bold; }
tr { break-inside: avoid; }
figure { margin: 12pt 0 9pt; break-inside: avoid; }
figure img { display: block; margin: 0 auto; max-width: 100%; max-height: 182mm;
             width: auto; height: auto; }
figcaption { font-size: 8.5pt; line-height: 1.45; color: #45596c; }
figcaption p { margin: 5pt 0 0; }
code { font-family: "DejaVu Sans Mono", "Droid Sans Fallback", monospace;
       font-size: .88em; overflow-wrap: anywhere; }
pre { white-space: pre-wrap; padding: 8pt; background: #f2f5f8;
      border: .5pt solid #d7e0e7; line-height: 1.4; break-inside: avoid; }
.source-link { color: #35566f; }
"""


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def drawn_images(reader):
    """Count image drawing operations, excluding masks and unused resources.

    WeasyPrint shares an XObject resource dictionary across pages. Merely
    summing page.images would count every report image on every page.
    """
    unique, occurrences = set(), 0

    def visit(stream, resources, active):
        nonlocal occurrences
        if stream is None:
            return
        for operands, operator in ContentStream(stream, reader).operations:
            if operator != b"Do":
                continue
            obj = resources["/XObject"][operands[0]].get_object()
            ref = obj.indirect_reference
            key = (ref.idnum, ref.generation) if ref else id(obj)
            if obj.get("/Subtype") == "/Image":
                unique.add(key)
                occurrences += 1
            elif obj.get("/Subtype") == "/Form" and key not in active:
                visit(obj, obj.get("/Resources", resources), active | {key})

    for page in reader.pages:
        visit(page.get_contents(), page["/Resources"], set())
    return len(unique), occurrences


def local_resources(url, *args, **kwargs):
    """Fetch local images/fonts only; rendering must not need a network."""
    if urlparse(url).scheme not in {"file", "data"}:
        raise ValueError(f"nonlocal report resource: {url}")
    return default_url_fetcher(url, *args, **kwargs)


def prepare_html(source: str, directory: Path):
    body = markdown.markdown(source, extensions=["tables", "fenced_code", "sane_lists", "toc"])
    assets = []
    for target in re.findall(r'<img\b[^>]*\bsrc="([^"]+)"', body):
        parsed = urlparse(html.unescape(target))
        if parsed.scheme:
            raise ValueError(f"image must be a project-local file: {target}")
        path = (directory / unquote(parsed.path)).resolve()
        if not path.is_file():
            raise FileNotFoundError(path)
        assets.append({"path": str(path.relative_to(PROJECT)), "sha256": digest(path)})

    def figure(match):
        img, following = match.group(1), match.group(2) or ""
        plain = html.unescape(re.sub(r"<[^>]+>", "", following)).strip()
        if re.match(r"图\s*[0-9０-９]+", plain):
            return f"<figure>{img}<figcaption>{following}</figcaption></figure>"
        return f"<figure>{img}</figure>" + following

    body = re.sub(r"<p>\s*(<img\b[^>]+>)\s*</p>(?:\s*(<p>.*?</p>))?", figure, body, flags=re.S)

    def reference(match):
        href, label = html.unescape(match.group(1)), match.group(2)
        if urlparse(href).scheme or href.startswith("#"):
            return match.group(0)
        # Supplementary local source links do not become dead file:// links
        # when the reader downloads only the PDF. Core figures stay embedded.
        return f'<span class="source-link">{label}</span>'

    body = re.sub(r'<a href="([^"]+)"[^>]*>(.*?)</a>', reference, body, flags=re.S)
    title_match = re.search(r"^#\s+(.+)$", source, re.M)
    title = title_match.group(1) if title_match else directory.name
    document = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title><meta name=\"author\" content=\"ARCS\">"
        f"<style>{CSS}</style></head><body>{body}</body></html>"
    )
    return document, assets, title


def export(directory: Path):
    source_path, target = directory / "report.md", directory / "report.pdf"
    source = source_path.read_text()
    for section in ["实验目的", "实验设计", "实验结果", "结论"]:
        if section not in source:
            raise ValueError(f"missing required report section: {section}")
    if "```mermaid" in source:
        raise ValueError("render the diagram or explain its flow before PDF export")
    document, assets, title = prepare_html(source, directory)
    rendered = HTML(string=document, base_url=str(directory), url_fetcher=local_resources).render(
        font_config=FontConfiguration()
    )
    temporary = target.with_suffix(".pdf.tmp")
    rendered.write_pdf(temporary)
    reader = PdfReader(temporary)
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    for section in ["实验目的", "实验设计", "实验结果", "结论"]:
        if section not in text:
            raise ValueError(f"PDF text extraction lost section: {section}")
    embedded, occurrences = drawn_images(reader)
    expected_distinct = len({asset["sha256"] for asset in assets})
    if embedded < expected_distinct or occurrences < len(assets):
        raise ValueError(f"missing drawn PDF images: {embedded} unique / {occurrences} draws for {len(assets)} sources")
    temporary.replace(target)
    return {
        "experiment": directory.name, "title": title,
        "markdown": str(source_path.relative_to(PROJECT)), "markdown_sha256": digest(source_path),
        "pdf": str(target.relative_to(PROJECT)), "pdf_sha256": digest(target),
        "pdf_bytes": target.stat().st_size, "pages": len(reader.pages),
        "source_images": len(assets), "embedded_pdf_images": embedded,
        "image_draw_operations": occurrences,
        "required_sections_text_verified": True, "assets": assets,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiments", nargs="*", help="experiment directory names; defaults to all current numbered experiments")
    args = parser.parse_args()
    directories = [EXPERIMENTS / name for name in args.experiments] if args.experiments else sorted(
        p for p in EXPERIMENTS.glob("[0-9][0-9][0-9]_*") if p.is_dir()
    )
    reports = []
    for directory in directories:
        reports.append(export(directory.resolve()))
        print(json.dumps({k: reports[-1][k] for k in ["experiment", "pages", "source_images", "embedded_pdf_images", "pdf_bytes"]}), flush=True)
    receipt = {
        "date": "2026-12-11", "renderer": {name: importlib.metadata.version(name) for name in ["weasyprint", "Markdown", "pypdf", "Pillow"]},
        "exporter_sha256": digest(Path(__file__)), "network_required_to_read_pdf": False,
        "reports": reports,
    }
    (EXPERIMENTS / "report_exports.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
