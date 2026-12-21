"""Export only the new report. Keep experiments 001–003 and their receipts unchanged."""
from pathlib import Path
import sys, json, subprocess, importlib.metadata, re, tempfile, shutil
EXP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(EXP.parent))
import export_reports as exporter
def main():
    text=(EXP/'report.md').read_text()
    date=re.search(r'20\d{2}-\d{2}-\d{2}',text).group()
    exporter.CSS=exporter.CSS.replace('2026-12-11',date)
    exporter.CSS+='\nh2:nth-of-type(n+3){break-before:page; margin-top:0;}'
    record=exporter.export(EXP)
    if record['image_draw_operations']!=2 or record['embedded_pdf_images']!=2:
        raise ValueError('expected both charts')
    with tempfile.TemporaryDirectory(prefix='arcs004pdf_') as dest:
        copy=Path(dest)/'report.pdf'
        shutil.copyfile(EXP/'report.pdf',copy)
        fonts=subprocess.check_output(['pdffonts',copy],text=True)
        assert len(fonts.splitlines())>2 and all(row.split()[-5:-2]==['yes']*3 for row in fonts.splitlines()[2:])
        for n in range(1,record['pages']+1):
            subprocess.run(['pdftoppm','-scale-to','440','-f',str(n),'-l',str(n),'-singlefile','-png',
                str(copy),str(Path(dest)/f'page_{n}')],cwd=dest,check=True)
        info={'date':date,'renderer':{x:importlib.metadata.version(x) for x in ['weasyprint','Markdown','pypdf','Pillow']},
              'renderer_source':exporter.digest(Path(exporter.__file__)),'script':exporter.digest(Path(__file__)),
              'standalone_render':True,'all_fonts_embedded':True,'report':record}
        (EXP/'results/report_export.json').write_text(json.dumps(info,indent=2,ensure_ascii=False)+'\n')
        print(info)
if __name__=='__main__':main()
