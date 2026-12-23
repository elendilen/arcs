"""No Redis or data files required for accounting and shape checks."""
import unittest

from metrics.hyper_team import validate
from script.run_hyper_team import shape


def fixture():
    case = shape(8, block_mib=1)
    n = case['k']+4
    unit = case['bytes']//4
    totals, batches = [], []
    for b in range(2):
        nodes = []
        for p in range(1,n+1):
            row = dict(p=p, tx=unit if b and p<=4 else 0, rx=4*unit if b and p==n else 0,
                       read=unit if not b and p<n else 0, written=4*unit if b and p==n else 0,
                       elapsed_ms=4, early=0, reductions=64 if b and p==5 else 0)
            nodes.append(row)
            if b:
                totals.append(dict(row,physical=p,read=unit if p<n else 0,
                                   tx_sleep_ns=0,rx_sleep_ns=0))
        batches.append(dict(copy=0,batch=b,first=0,count=b*16,nodes=nodes,execution_ms=5,
                            feedback_ms=0,decision_ms=0,control_ms=0,changed=0,up=0,down=0))
    trace = dict(nodes=totals,rounds=batches,gbps=10,elapsed_ms=16,graph_ms=1,
                 placement_ms=1,translate_ms=1,dispatch_ms=1,sync_ms=1)
    return case,trace


class TeamTest(unittest.TestCase):
    def test_exact_width_and_long_block(self):
        self.assertEqual([shape(k)['copies'] for k in (20,24,28,32)], [4,1,1,1])
        self.assertEqual([shape(k)['bytes'] for k in (20,24,28,32)],
                         [256<<20,256<<20,1<<30,4<<30])
        self.assertEqual(shape(20,packet_kib=64)['copies'],1)
        for bad in (dict(k=32,packet_kib=64),dict(k=28,block_mib=1025),
                    dict(k=20,lost=24),dict(k=24,tile=0),dict(k=18)):
            with self.assertRaises(ValueError):
                shape(**bad)

    def test_timing_and_observation_accounting(self):
        case,trace = fixture()
        self.assertEqual(validate(case,trace,'S'),1)
        with self.assertRaisesRegex(ValueError,'control'):
            validate(case,trace,'G')
        trace['rounds'][1].update(up=30,down=60,changed=5)
        self.assertEqual(validate(case,trace,'G'),1)
        with self.assertRaisesRegex(ValueError,'override'):
            validate(case,trace,'R')

    def test_corruption_cannot_pass(self):
        for change in (dict(read=0),dict(tx=1),dict(physical=0),dict(p=0)):
            case,trace = fixture()
            trace['nodes'][0].update(change)
            with self.assertRaises(ValueError):
                validate(case,trace,'S')
        case,trace = fixture()
        trace['elapsed_ms']=4
        with self.assertRaisesRegex(ValueError,'clock'):
            validate(case,trace,'S')
        case,trace = fixture()
        trace['rounds'][1]['nodes'][4]['reductions']-=1
        with self.assertRaisesRegex(ValueError,'MDS'):
            validate(case,trace,'S')


if __name__=='__main__':
    unittest.main()
