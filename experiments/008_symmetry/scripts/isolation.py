"""Repeat the existing E3 100- and 1,000-stripe overlap points with only one method active."""
import csv,json,sys,resource
import run
from collect import summarize

if __name__=='__main__':
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    published=run.ANA
    run.ANA=run.BIN/'isolation'
    run.ANA.mkdir(exist_ok=True)
    run.OUT=run.EXP/'results/isolation'
    cpus='0-17,72-89'
    inputs=list(csv.DictReader((published/'trials.csv').open()))
    rows=[]
    with run.redis(cpus) as port:
        for count in (list(map(int,sys.argv[1:])) or [100,1000]):
            assert count in (100,1000)
            for n in (16,24):
                with run.dataset(n,8,count,-1) as data:
                    placement=f'placement_{n}_-1.csv'
                    assert (published/placement).read_text().startswith((run.ANA/placement).read_text())
                    for rep in (1,2,3):
                        modes=run.MAIN[rep-1:]+run.MAIN[:rep-1]
                        for m in modes:
                            data.run('isolated',m,count,rep,False,True,(cpus,port))
    for path in sorted(run.OUT.glob('isolated/*/trial.json')):
        trial=json.loads(path.read_text())
        assert trial['status']=='ok'
        row=summarize(trial,path.parent)
        match=[v for v in inputs if v['tag']=='E3' and v['count']==str(row['count']) and v['n']==str(row['n'])
               and v['method']==row['method'] and v['rep']==str(row['rep']) and v['overlap']=='1']
        assert len(match)==1 and match[0]['digest']==row['digest']
        for key in ('tx_mib','target_mib','instr_bytes','ops','read_mib'):
            assert float(match[0][key])==row[key]
        rows.append(row)
    assert len(rows) in (24,48)
    with (published/'isolation.csv').open('w',newline='') as fh:
        csvout=csv.DictWriter(fh,fieldnames=list(rows[0]),lineterminator='\n')
        csvout.writeheader();csvout.writerows(rows)
