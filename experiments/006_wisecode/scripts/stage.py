#!/usr/bin/env python3
"""Stage a previously encoded dataset into the launcher's fresh namespace."""
import hashlib
import os
from pathlib import Path
import sys

from prepare import B, COUNT, dataset, load, write


def stage(code, config_path, manifest_path, k, count, size):
    if code not in ('wise','clay') or count not in (1,COUNT) or size != B:
        raise ValueError('unexpected dataset')
    src = dataset(code, k)
    config = load(config_path)
    out = load(src/'manifest.json')
    nodes = {n['id']: Path(n['data_dir']) for n in config['nodes']}
    out['run_id'] = config['run_id']
    out['stripes'] = out['stripes'][:count]
    for stripe in out['stripes']:
        for block in stripe['blocks']:
            path = src / block['node_id'] / block['key']
            if hashlib.sha256(path.read_bytes()).hexdigest() != block['sha256']:
                raise ValueError('dataset failed verification')
            block['key'] = f"{out['run_id']}__{stripe['id']}__chunk_{block['index']}"
            os.link(path, nodes[block['node_id']] / block['key'])
    write(manifest_path, out)


if __name__ == '__main__':
    _, command, config, manifest, k, count, size = sys.argv
    if command != 'generate':
        raise ValueError('only staging supported')
    stage(os.environ['ARCS_DATASET'], Path(config), Path(manifest), int(k), int(count), int(size))
