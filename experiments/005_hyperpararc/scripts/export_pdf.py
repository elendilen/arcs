"""Export the HyperParaRC report and check the standalone PDF."""
import importlib.metadata
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

EXP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EXP.parent))
import export_reports as exporter


def main():
    exporter.CSS = exporter.CSS.replace('2026-12-11','2026-12-16')
    exporter.CSS += """
      h2 { margin: 10pt 0 5pt; }
      h2:nth-of-type(3), h2:nth-of-type(4) { break-before: page; margin-top:0; }
      th, td { padding:3.5pt 3pt; }
      table { font-size:8.65pt; }
      table:first-of-type th:nth-child(1), table:first-of-type th:nth-child(2) { width:8%; }
      table:first-of-type th:last-child { width:22%; }
      table:first-of-type td { padding-top:5pt; padding-bottom:5pt; }
      figure { margin:8pt 0; }
      figure img { width:100%; max-height:140mm; }
    """
    info = exporter.export(EXP)
    if info['image_draw_operations'] != 2 or info['embedded_pdf_images'] != 2:
        raise ValueError('missing or duplicate chart')
    with tempfile.TemporaryDirectory(prefix='arcs005_') as directory:
        copy = Path(directory)/'report.pdf'
        shutil.copyfile(EXP/'report.pdf', copy)
        fonts = subprocess.check_output(['pdffonts',copy], text=True)
        if len(fonts.splitlines())<=2 or not all(r.split()[-5]=='yes' for r in fonts.splitlines()[2:]):
            raise ValueError('PDF contains external font references')
        subprocess.run(['pdftoppm','-scale-to','480','-png',str(copy),'check'],
                       cwd=directory, check=True)
        if len(list(Path(directory).glob('check-*.png'))) != info['pages']:
            raise ValueError('not all pages rendered')
    receipt = {'date':'2026-12-16',
               'renderer':{pkg:importlib.metadata.version(pkg) for pkg in ('weasyprint','Markdown','pypdf','Pillow')},
               'standalone_render':True,'all_fonts_embedded':True,'report':info}
    (EXP/'results/report_export.json').write_text(json.dumps(receipt,indent=2,ensure_ascii=False)+'\n')
    print('Verified PDF pages:', info['pages'], 'images:', info['embedded_pdf_images'])


if __name__=='__main__':
    main()
