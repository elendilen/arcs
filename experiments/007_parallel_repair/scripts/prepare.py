"""Validate 006 systematic inputs and construct two separate sets of parity."""
import json
from pathlib import Path
import subprocess
from build import BIN, EXP, WISE, sha

B = 8 << 20

def prepare(k):
    base = WISE / f'data/wise{k}'
    root = EXP / 'data' / str(k)
    clay, wise = root/'hyper', root/'wise'
    for d in (clay,wise):
        d.mkdir(parents=True,exist_ok=True)
    for s, stripe in enumerate(json.loads((base/'manifest.json').read_text())['stripes'][:8]):
        for block in stripe['blocks']:
            i = block['index']
            path = base/block['node_id']/block['key']
            assert path.stat().st_size == B and sha(path.read_bytes()) == block['sha256']
            for d in ([clay,wise] if i<k else [wise]):
                out=d/f'{s}-{i}'
                if not out.exists():
                    out.symlink_to(path)
                assert out.resolve() == path
    subprocess.run([BIN/'prepare', str(k),clay], cwd=BIN, check=True)
    hashes = {}
    for d in (clay,wise):
        for s in range(8):
            for i in range(k+4):
                path=d/f'{s}-{i}'
                assert path.stat().st_size == B
                hashes[str(path.relative_to(root))]=sha(path.read_bytes())
    (root/'sha256.json').write_text(json.dumps(hashes,indent=2)+'\n')
    print(f'{k}+4 encoded, {len(hashes)} files checked',flush=True)

if __name__=='__main__':
    for k in (20,32):
        prepare(k)
