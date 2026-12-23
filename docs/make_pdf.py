"""Make docs/ESU-Tester-Guide.pdf from the docs/*.md files (one printable copy for the bench).

    pip install markdown
    python docs/make_pdf.py

Writes ESU-Tester-Guide.html next to this file, then prints it to PDF with Edge or Chrome
(headless). No browser found? Open the .html and press Ctrl+P > Save as PDF.
"""
import pathlib, re, shutil, subprocess, sys

import markdown

HERE = pathlib.Path(__file__).resolve().parent
PARTS = ['README.md', '01-setup.md', '02-reference-files.md', '03-running-a-test.md',
         '04-troubleshooting.md', '05-live-meter.md', '06-maintainers.md']
BROWSERS = [r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
            r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
            r'C:\Program Files\Google\Chrome\Application\chrome.exe',
            'msedge', 'google-chrome', 'chromium', 'chrome']
CSS = """
body { font-family: 'Segoe UI', Arial, sans-serif; font-size: 10.5pt; line-height: 1.4; margin: 0 8mm; }
h1 { font-size: 18pt; border-bottom: 2px solid #333; padding-bottom: 3px; page-break-before: always; }
section:first-of-type h1 { page-break-before: avoid; }
h2 { font-size: 13pt; margin-top: 16px; }
table { border-collapse: collapse; width: 100%; margin: 6px 0; page-break-inside: avoid; }
th, td { border: 1px solid #999; padding: 3px 6px; vertical-align: top; text-align: left; }
th { background: #e8e8e8; }
blockquote { border-left: 5px solid #1565c0; background: #e8f0fb; margin: 8px 0; padding: 4px 10px; }
img { max-width: 100%; max-height: 120mm; border: 1px solid #ccc; display: block; margin: 6px auto; }
blockquote.warn { border-left-color: #c62828; background: #fdecea; }
pre, code { font-family: Consolas, monospace; font-size: 9.5pt; }
pre { background: #f4f4f4; padding: 6px; page-break-inside: avoid; }
"""


def main():
    md = markdown.Markdown(extensions=['tables', 'fenced_code'])
    body = []
    for name in PARTS:
        text = (HERE / name).read_text(encoding='utf-8')
        # links to the other parts: the PDF has them all, so keep the words and drop the link
        text = re.sub(r'\[([^\]]+)\]\((?:0\d-[\w-]+|README)\.md\)', r'\1', text)
        out = md.reset().convert(text)
        # WARNING / CAUTION boxes red, NOTE boxes blue -- a reader must tell them apart at a glance
        out = re.sub(r'<blockquote>(\s*<p><strong>(?:WARNING|CAUTION))', r'<blockquote class="warn">\1', out)
        body.append(f'<section>{out}</section>')
    html = HERE / 'ESU-Tester-Guide.html'
    html.write_text(f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>ESU Tester Guide</title>'
                    f'<style>{CSS}</style></head><body>{"".join(body)}</body></html>', encoding='utf-8')
    pdf = HERE / 'ESU-Tester-Guide.pdf'
    exe = next((b for b in BROWSERS if pathlib.Path(b).exists() or shutil.which(b)), None)
    if not exe:
        sys.exit(f'No Edge/Chrome found. Open {html} and press Ctrl+P > Save as PDF.')
    subprocess.run([exe, '--headless', '--disable-gpu', '--no-pdf-header-footer',
                    f'--print-to-pdf={pdf}', html.as_uri()], check=True, timeout=120)
    print('wrote', pdf)


if __name__ == '__main__':
    main()
