"""Render submission/ENGINEERING_NOTE.md to submission/ENGINEERING_NOTE.pdf (the Markdown stays the source of truth).

Fully offline. Needs pandoc, Google Chrome (headless) and a local mermaid.min.js (set MERMAID_JS, or `npm install mermaid` and it is
found under node_modules). Nothing is fetched from the network and nothing from this project leaves the machine.
Run: python -m scripts.build_engineering_note_pdf"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "submission/ENGINEERING_NOTE.md"
OUT = ROOT / "submission/ENGINEERING_NOTE.pdf"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CSS = """
@page { size: A4; margin: 16mm 14mm 18mm 14mm; }
html { font-family: -apple-system, 'Helvetica Neue', Arial, sans-serif; font-size: 9.6pt; line-height: 1.42; color: #1b1f24; }
body { max-width: none; margin: 0; }
h1 { font-size: 20pt; margin: 0 0 4pt; border-bottom: 2px solid #2b4c7e; padding-bottom: 4pt; }
h2 { font-size: 13.5pt; margin: 16pt 0 5pt; color: #2b4c7e; break-after: avoid; border-bottom: 1px solid #c9d3e3; }
h3 { font-size: 11pt; margin: 10pt 0 3pt; break-after: avoid; }
p { margin: 4pt 0; orphans: 3; widows: 3; }
code { font-family: Menlo, Consolas, monospace; font-size: 8.4pt; background: #f1f3f6; padding: 0 2pt; border-radius: 2pt; }
pre { background: #f6f8fa; border: 1px solid #d9dee5; border-radius: 3pt; padding: 6pt; font-size: 8pt; white-space: pre-wrap; break-inside: avoid; }
pre code { background: none; padding: 0; }
table { border-collapse: collapse; width: 100%; margin: 6pt 0; font-size: 8.4pt; break-inside: avoid; }
th, td { border: 1px solid #c8d0db; padding: 3pt 5pt; text-align: left; vertical-align: top; }
th { background: #e8eef7; }
tr:nth-child(even) td { background: #fafbfd; }
pre.mermaid { background: none; border: none; text-align: center; margin: 8pt 0; break-inside: avoid; white-space: normal; }
pre.mermaid svg { max-width: 100%; max-height: 225mm; width: auto; height: auto; }
pre.mermaid:first-of-type svg { max-height: 150mm; }
ul, ol { margin: 3pt 0 3pt 16pt; padding: 0; } li { margin: 1.5pt 0; }
"""


def find_mermaid() -> Path | None:
    if os.environ.get("MERMAID_JS"):
        return Path(os.environ["MERMAID_JS"])
    found = sorted(ROOT.glob("**/node_modules/mermaid/dist/mermaid.min.js"))
    return found[0] if found else None


def main() -> int:
    mermaid = find_mermaid()
    if not Path(CHROME).exists() or mermaid is None or not mermaid.exists():
        print("Chrome or a local mermaid.min.js is missing; PDF not generated (the Markdown remains the source)")
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "style.css").write_text(CSS)
        html = tmp / "note.html"
        subprocess.run(["pandoc", str(SRC), "-f", "gfm-tex_math_dollars", "-t", "html5", "-s", "--metadata", "title=TalentScout engineering note",
                        "--css", str(tmp / "style.css"), "--embed-resources", "-o", str(html)], check=True)
        text = html.read_text()
        text = re.sub(r'<header id="title-block-header">.*?</header>', "", text, flags=re.DOTALL)
        text = re.sub(r'<pre class="mermaid"><code>(.*?)</code></pre>', r'<pre class="mermaid">\1</pre>', text, flags=re.DOTALL)
        library = mermaid.read_text()
        text = text.replace("</body>", "<script>" + library + "</script><script>mermaid.initialize({startOnLoad:true,theme:'neutral',"
                            "flowchart:{useMaxWidth:true,htmlLabels:true}});</script></body>")
        html.write_text(text)
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", "--virtual-time-budget=20000",
                        f"--print-to-pdf={OUT}", html.as_uri()], check=True, capture_output=True)
    print("wrote", OUT.relative_to(ROOT), OUT.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
