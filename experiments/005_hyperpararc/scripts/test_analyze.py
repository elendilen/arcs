"""Small invariant tests, including multiple tuning calls and native trace corruption."""
import unittest
from analyze import stages, inspect, RUN, aggregate


class Timeline(unittest.TestCase):
    def setUp(self):
        self.trace = [(t,t,0,0,1,code) for t,code in
                      [(0,1),(10,2),(12,21),(40,22),(45,23),(55,24),(57,23),
                       (77,24),(78,3),(80,4),(95,5)]]

    def test_disjoint(self):
        a=stages(self.trace,(90,100))
        self.assertEqual(a['adjust_calls'],2)
        self.assertEqual(a['schedule_pct'],58)
        self.assertEqual(a['prepare_pct'],80)
        self.assertEqual(a['run_s'],20e-9)
        self.assertEqual(a['dispatch_span_s'],15e-9)
        self.assertEqual(a['book_s'],10e-9)

    def test_missing_end(self):
        with self.assertRaises(ValueError):
            stages(self.trace[:5]+self.trace[6:],(90,100))

    def test_reverse_end(self):
        with self.assertRaises(ValueError):
            stages(self.trace,(100,90))

    def test_real_preflight(self):
        r = inspect(RUN/'smoke/rep-1/8+4-high')
        self.assertEqual(r['compute_ops'],208)
        self.assertEqual(r['read_bytes'],11*2**19)
        self.assertEqual(r['max_node_packets'],r['load_before'])
        a=aggregate([r,dict(r, status='timeout')])[0]
        self.assertEqual(a['completed'],1)
        self.assertEqual(a['total_s'],r['total_s'])


if __name__=='__main__':
    unittest.main()
