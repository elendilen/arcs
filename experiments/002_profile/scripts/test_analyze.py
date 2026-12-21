#!/usr/bin/env python3
"""Causal accounting invariants, including ready-data and overlap cases."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
from analyze import Timeline, TraceError, attribute_trace, cover
import analyze

MS=1_000_000


def phase(name,start,end,node,role=None,block=None,**fields):
    event={"event":"phase","phase":name,"start_ns":int(start*MS),"end_ns":int(end*MS),
           "node_id":node,"request_id":"r"}
    if role is not None:event["role"]=role
    if block is not None:event["block_index"]=block
    event.update(fields)
    return event


def fixture(publish=(23,25), early=False):
    events=[{"event":"request_start","start_ns":0,"request_id":"r","node_id":"coordinator"},
      {"event":"request_complete","end_ns":74*MS,"request_id":"r","node_id":"coordinator"},
      phase("preflight",0,2,"coordinator"),phase("planning",2,4,"coordinator"),
      phase("command_dispatch",4,6,"coordinator",block=1,command_role="read",destination_node="h1"),
      phase("command_dispatch",6,8,"coordinator",block=0,command_role="repair",destination_node="target"),
      phase("command_management",6,7,"h1","read",1),phase("task_queue",7,8,"h1","read",1),
      phase("command_management",8,9,"target","repair",0),phase("task_queue",9,10,"target","repair",0),
      phase("helper_connect",10,11,"target","repair",1,helper_node="h1"),
      phase("helper_wait",11,30,"target","repair",1,helper_node="h1"),
      phase("helper_unpack",30,32,"target","repair",1,helper_node="h1"),
      phase("decode",32,60,"target","repair",0),phase("hash",60,62,"target","repair",0),
      phase("write",62,66,"target","repair",0),phase("sync",66,68,"target","repair",0),
      phase("result",68,70,"target","repair",0),
      {"event":"result_received","request_id":"r","role":"repair","source_node":"target", "received_ns":72*MS}]
    if early:
        events += [phase("read",8,9,"h1","read",1),phase("data_pack",9,10,"h1","read",1),
                   phase("data_connect",10,publish[0],"h1","read",1)]
    else:
        events += [phase("read",8,20,"h1","read",1),phase("data_pack",20,22,"h1","read",1),
                   phase("data_connect",22,publish[0],"h1","read",1)]
    events += [phase("data_publish",*publish,"h1","read",1)]
    return events


class CausalAccountingTests(unittest.TestCase):
    def test_new_width_and_block_size_do_not_mix_with_the_old_dataset(self):
        # Exercise the metadata boundary independently of causal attribution.
        # The integration run below uses the original real traces for that part.
        with tempfile.TemporaryDirectory() as temporary:
            directory=Path(temporary)/"k36_lost00_r1"
            directory.mkdir()
            block=32*2**20
            documents={
                "verification.json":{"status":"passed","checks":[{
                    "source_missing":True,"bytes_equal":True,
                    "expected_sha256":"same","actual_sha256":"same"}]},
                "result.json":{"run_id":"new36","requests":[{
                    "status":"success","request_id":"r","target_node":"target",
                    "lost_index":0,"stripe_id":"s"}]},
                "requests.json":[{"timeout_ms":900000}],
                "manifest.json":{"stripes":[{"id":"s","k":36,"m":4,"block_bytes":block}]},
            }
            for name,value in documents.items():
                (directory/name).write_text(json.dumps(value))
            events=[{"event":"phase","phase":"read","request_id":"r","role":"read",
                     "node_id":f"h{index}","logical_bytes":block//4,
                     "read_operations":262144,"storage_read_bytes":0,"start_ns":0,"end_ns":1}
                    for index in range(39)]
            categories={"management":10,"file_io":20,"transfer":30,"decode":900,"other":40}
            ranges={key:{"lower":value,"upper":value} for key,value in categories.items()}
            ranges["io"]={"lower":50,"upper":50}
            trace={"total_ns":1000,"categories_ns":categories,"category_ranges_ns":ranges,
                   "closure_error_ns":0,"ambiguous_forks":0,"ambiguous_duration_ns":0}
            with patch.object(analyze,"load_events",return_value=events), \
                 patch.object(analyze,"attribute_trace",return_value=trace):
                row,_=analyze.analyze_trial(directory)
                self.assertEqual((row["k"],row["alpha"],row["block_bytes"]),(36,1048576,block))
                self.assertEqual(row["logical_helper_bytes"],312*2**20)
                self.assertEqual(row["read_operations"],10223616)
                with self.assertRaises(TraceError):
                    analyze.analyze_trial(directory,max_k=32)
                with self.assertRaises(TraceError):
                    analyze.analyze_trial(directory,block_bytes=8*2**20)

    def test_one_condition_cannot_average_different_block_sizes(self):
        rows=[{"k":36,"position":"first_data","block_bytes":size*2**20}
              for size in (8,32)]
        with self.assertRaises(TraceError):analyze.aggregate(rows)

    def test_unconfirmed_consumer_arrival_keeps_both_parent_histories(self):
        events=fixture()
        # Deliberately enormous legacy aggregates must never enter the stack.
        events += [phase("fetch",10,1000,"target","repair",0),
                   phase("dispatch",4,1000,"coordinator")]
        result=attribute_trace(events,"r","target",0)
        self.assertEqual(result["total_ns"],74*MS)
        self.assertEqual(result["categories_ns"],
                         {"management":11*MS,"file_io":6*MS,"transfer":12*MS,"decode":28*MS,"other":17*MS})
        self.assertEqual(result["causal_choices"][0]["decision"],"producer_consumer_compatible")
        self.assertEqual(result["category_ranges_ns"]["management"],{"lower":11*MS,"upper":15*MS})
        self.assertEqual(result["category_ranges_ns"]["io"],{"lower":28*MS,"upper":32*MS})

    def test_already_ready_data_does_not_charge_past_file_read(self):
        events=fixture((10,10.5),early=True)
        result=attribute_trace(events,"r","target",0)
        self.assertEqual(result["categories_ns"]["file_io"],6*MS) # output write + sync only
        self.assertEqual(result["causal_choices"][0]["decision"],"already_published")
        self.assertEqual(sum(result["categories_ns"].values()),74*MS)

    def test_publish_receipt_can_be_later_than_target_receive(self):
        result=attribute_trace(fixture((23,35)),"r","target",0)
        self.assertEqual(result["total_ns"],74*MS)
        self.assertEqual(result["causal_choices"][0]["decision"],"producer_consumer_compatible")

    def test_ambiguous_publish_marks_category_disagreement_other(self):
        result=attribute_trace(fixture((10.5,12),early=True),"r","target",0)
        self.assertEqual(result["ambiguous_forks"],1)
        self.assertEqual(result["ambiguous_duration_ns"],5*MS) # branch ambiguity plus an unobserved result gap
        self.assertEqual(result["categories_ns"]["file_io"],6*MS)
        self.assertEqual(sum(result["categories_ns"].values()),74*MS)

    def test_later_parallel_helper_does_not_sum_helper_reads(self):
        events=fixture()
        events=[e for e in events if e.get("phase") not in {"decode","hash","write","sync","result"}
                and e.get("event") not in {"request_complete","result_received"}
                and not (e.get("phase")=="command_dispatch" and e.get("command_role")=="repair")]
        events += [phase("command_dispatch",6,7,"coordinator",block=2,command_role="read",destination_node="h2"),
                   phase("command_dispatch",7,8,"coordinator",block=0,command_role="repair",destination_node="target"),
                   phase("command_management",7,8,"h2","read",2),phase("task_queue",8,9,"h2","read",2),
                   phase("read",9,40,"h2","read",2),phase("data_pack",40,42,"h2","read",2),
                   phase("data_connect",42,43,"h2","read",2),phase("data_publish",43,45,"h2","read",2),
                   phase("helper_connect",32,33,"target","repair",2,helper_node="h2"),
                   phase("helper_wait",33,50,"target","repair",2,helper_node="h2"),
                   phase("helper_unpack",50,52,"target","repair",2,helper_node="h2"),
                   phase("decode",52,80,"target","repair",0),phase("hash",80,82,"target","repair",0),
                   phase("write",82,86,"target","repair",0),phase("sync",86,88,"target","repair",0),
                   phase("result",88,90,"target","repair",0),
                   {"event":"result_received","request_id":"r","role":"repair","source_node":"target","received_ns":92*MS},
                   {"event":"request_complete","request_id":"r","node_id":"coordinator","end_ns":94*MS}]
        result=attribute_trace(events,"r","target",0)
        self.assertEqual(result["categories_ns"]["file_io"],6*MS)
        self.assertEqual(result["category_ranges_ns"]["file_io"]["upper"],40*MS) # not the 49ms sum of both helper reads and output
        self.assertEqual(sum(result["categories_ns"].values()),94*MS)

    def test_consumer_request_can_arrive_long_after_client_call_started(self):
        # These client events allow a consumer descheduled from 1..100ms before
        # registering BLPOP, despite a producer publishing at 2ms. Selecting
        # only the producer's earlier file-I/O history would be unjustified.
        events=[{"event":"request_start","start_ns":0,"request_id":"r"},
          phase("preflight",0,.2,"coordinator"),
          phase("command_dispatch",.2,.4,"coordinator",block=1,command_role="read",destination_node="h1"),
          phase("command_dispatch",.4,.6,"coordinator",block=0,command_role="repair",destination_node="target"),
          phase("command_management",.4,.5,"h1","read",1),phase("task_queue",.5,.6,"h1","read",1),
          phase("read",.6,1.7,"h1","read",1),phase("data_pack",1.7,1.9,"h1","read",1),
          phase("data_connect",1.9,2,"h1","read",1),phase("data_publish",2,3,"h1","read",1),
          phase("command_management",.6,.7,"target","repair",0),phase("task_queue",.7,.8,"target","repair",0),
          phase("helper_connect",.8,1,"target","repair",1,helper_node="h1"),
          phase("helper_wait",1,105,"target","repair",1,helper_node="h1"),
          phase("helper_unpack",105,106,"target","repair",1,helper_node="h1"),
          phase("decode",106,110,"target","repair",0),phase("hash",110,111,"target","repair",0),
          phase("write",111,112,"target","repair",0),phase("sync",112,113,"target","repair",0),
          phase("result",113,114,"target","repair",0),
          {"event":"result_received","request_id":"r","role":"repair","source_node":"target","received_ns":115*MS},
          {"event":"request_complete","request_id":"r","end_ns":116*MS}]
        result=attribute_trace(events,"r","target",0)
        at_065=next(s for s in result["segments"] if s["start_ns"]<=650000<s["end_ns"])
        self.assertEqual(set(at_065["possible_categories"]),{"file_io","management"})
        self.assertEqual(at_065["category"],"other")
        self.assertGreater(result["category_ranges_ns"]["management"]["upper"],
                           result["category_ranges_ns"]["management"]["lower"])

    def test_impossible_receive_and_missing_events_are_rejected(self):
        with self.assertRaises(TraceError):attribute_trace(fixture((31,35)),"r","target",0)
        events=[e for e in fixture() if e.get("phase")!="helper_unpack"]
        with self.assertRaises(TraceError):attribute_trace(events,"r","target",0)

    def test_category_overlap_is_unattributed_not_double_counted(self):
        result=cover(0,10,[(0,8,"management","control"),(4,10,"file_io","read")])
        self.assertEqual(result.sums(),{"management":4,"file_io":2,"transfer":0,"decode":0,"other":4})
        path=Timeline(0);path.append(0,4,"management","one")
        with self.assertRaises(TraceError):path.append(3,5,"file_io","overlap")


if __name__=="__main__":
    unittest.main()
