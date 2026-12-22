"""Compare native pointer-DAG and compact graph results, using the same binary."""
from build import EXP, BIN, sha
from run import ANALYSIS, save
import json
import subprocess

def main():
    cases=[]
    for lost,width in [(0,1),(16,1),(0,2)]:
        trace=BIN/f'verify-{lost}-{width}.log'
        with trace.open('w') as out:
            run=subprocess.run([BIN/'bench','verify','20',str(lost),str(width)],cwd=BIN,
                               stdout=out,stderr=subprocess.PIPE,check=True)
        cases.append(json.loads(run.stderr))
    ANALYSIS.mkdir(exist_ok=True,parents=True)
    summary=dict(binary=sha((BIN/'bench').read_bytes()),cases=cases,
                 checked=['vertex ids','input order','GF coefficients','topological order',
                          'final node assignments including requestor','per-node load'])
    save(ANALYSIS/'placement_checks.json',summary)
    print(summary,flush=True)

if __name__=='__main__':
    main()
