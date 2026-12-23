"""Unmeasured structural checks and direct tests of the WiseCode coefficient sets."""
import csv,ctypes as ct,itertools,subprocess,importlib.util,json,re
from pathlib import Path

EXP=Path(__file__).resolve().parents[1]
BIN=EXP/'build'
OUT=EXP/'results/analysis'
SRC=EXP.parent/'006_wisecode/scripts'
spec=importlib.util.spec_from_file_location('coeff6',SRC/'coefficients.py')
coeff=importlib.util.module_from_spec(spec)
spec.loader.exec_module(coeff)

def test_coefficients():
    lib=coeff.load_jerasure()
    table=(SRC/'coefficients.hh').read_text().split('lambda36[')[1].split('{')[1].split('}')[0]
    values=list(map(int,re.findall(r'\d+',table)))
    assert len(values)==144 and len(set(values))==144
    report={'gf_checks':coeff.check_field(lib,values),'parameters':'lambda36 prefix','shapes':[]}
    for n in (6,10):
        # Direct enumeration of every erased pair for q=2, alpha=8.
        cases=0
        for lost in itertools.combinations(range(n),2):
            mat=(ct.c_int*256)()
            for block,i in enumerate(lost):
                stride=2**(i//2%3)
                for j in range(8):
                    d=j//stride%2
                    for row in {j,j+(i%2-d)*stride}:
                        mat[2*row*16+8*block+j]=1
                        mat[(2*row+1)*16+8*block+j]=values[i*2+d]
            assert lib.jerasure_invertible_matrix(mat,16,16)==1,(n,lost)
            cases+=1
        report['shapes'].append({'n':n,'k':n-2,'m':2,'alpha':8,'all_erased_pairs_checked':cases})
    for n in (14,16,20,24,28,32):
        result=coeff.verify(lib,n,values[:n*4])
        assert result is not None
        report['shapes'].append(result)
    (OUT/'coefficients.json').write_text(json.dumps(report,indent=2)+'\n')

def check():
    with (BIN/'structure.csv').open('w') as output,(BIN/'structure.log').open('w') as log:
        subprocess.run([BIN/'check'],stdout=output,stderr=log,check=True)
    (OUT/'structure.csv').write_bytes((BIN/'structure.csv').read_bytes())
    rows=[]
    for n in (6,10,14,16,20,24,28,32):
        k=n-(2 if n<=10 else 4)
        for f in (range(n) if n<=24 else [0]):
            with (BIN/f'ref-{n}-{k}-{f}.log').open('w') as log:
                line=subprocess.run([BIN/'reference',str(n),str(k),str(f)],stdout=log,stderr=subprocess.PIPE,check=True,text=True).stderr
                row=line.strip().split(',')
                assert len(row)==9 and list(map(int,row[:3]))==[n,k,f]
                rows.append(row)
            print(n,f,row[3],flush=True)
    with (OUT/'reference.csv').open('w',newline='') as file:
        writer=csv.writer(file,lineterminator='\n')
        writer.writerow('n k lost vertices joins pointer_build_ms incremental_color_ms upstream_build_color_ms process_kib'.split())
        writer.writerows(rows)
if __name__=='__main__':
    OUT.mkdir(exist_ok=True,parents=True)
    test_coefficients()
    check()
