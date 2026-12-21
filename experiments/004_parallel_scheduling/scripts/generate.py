"""Build an experimental translation unit from the unedited Clay source."""
import pathlib,hashlib,difflib,json,subprocess,shlex,concurrent.futures
E=pathlib.Path(__file__).resolve().parents[1]
ROOT=E.parents[1]
S=E/'scripts'
B=E/'build'
B.mkdir(exist_ok=True)
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def gen():
    clay=ROOT/'ec/clay/erasure_code_clay.cc'
    source=clay.read_text()
    a=source.index('auto ErasureCodeClay::repair_one_lost_chunk(')
    b=source.index('auto ErasureCodeClay::decode_layered(',a)
    inner=source[a:b]
    def replace(old,new):
        nonlocal inner
        if inner.count(old)!=1: raise RuntimeError('source changed: '+old)
        inner=inner.replace(old,new)
    # Only the addresses of the intermediate storage and the loop driver change.
    # The transformation, RS and recovery code remain source-identical.
    replace('buffer::create_aligned(sub_chunk_no * sub_chunksize, SIMD_ALIGN)',
            'buffer::create_static(sub_chunk_no * sub_chunksize, region4.slice(i))')
    replace('  for (int i = 0; i < q * t; i++) {','''  EcAssert(q == 4 && m == 4 && nu == 0 && aloof_nodes.empty());
  EcAssert(ordered_planes.size()==1 && ordered_planes.count(1)==1);
  const size_t full4 = size_t(sub_chunk_no) * sub_chunksize;
  four::Region region4(q*t+1, full4);
  for (int i = 0; i < q * t; i++) {''')
    start=inner.index('  for (int order = 1;; order++)')
    end=inner.index('      get_plane_vector(z, z_vec.data());',start)
    replace(inner[start:end],'''  // Only the output bytes are shared. All children retain private Ceph metadata.
  bufferlist out4;
  out4.push_back(bufferptr(buffer::create_static(full4, region4.slice(q*t))));
  recovered_data.at(lost_chunk).swap(out4);
  std::vector<int> planes4(ordered_planes.at(1).begin(), ordered_planes.at(1).end());
  four::dispatch(planes4.size(), [&](int index4) {
      const int z = planes4[index4];
''')
    replace('            count_retrieved_sub_chunks++;','            count_retrieved_sub_chunks++;\n            four::mark(z);')
    replace('            EcAssert(node_sw == lost_chunk);','            EcAssert(node_sw == lost_chunk);\n            four::mark(z_sw);')
    replace('    } // planes of particular order\n  } // order','''  });
  auto merged4 = four::now();
  recovered_data.at(lost_chunk).swap(out4);
  std::memcpy(recovered_data.at(lost_chunk).c_str(), region4.slice(q*t), full4);
  four::metrics["merge_s"] = four::now()-merged4;
  U_buf.clear();''')
    new='#include "dispatch.hh"\n'+source[:a]+inner+source[b:]
    (B/'clay.cc').write_text(new)
    (E/'source/clay.patch').write_text(''.join(difflib.unified_diff(source.splitlines(True),new.splitlines(True),fromfile='ec/clay/erasure_code_clay.cc',tofile='build/clay.cc')))
    worker=(ROOT/'core/worker_core.cc').read_text()
    assert worker.count('auto repaired = codec::repair(p,c.lost_index,inputs);')==1
    worker4='#include "bridge.hh"\n'+worker.replace('auto repaired = codec::repair(p,c.lost_index,inputs);','auto repaired = four::bridge(p,c.lost_index,inputs);')
    (B/'worker.cc').write_text(worker4)
def build():
    gen()
    base=['c++','-std=gnu++20','-O3','-DNDEBUG','-fPIC','-I.','-Iec','-Iec/clay','-Iec/jerasure','-Iec/include','-Ilib/json/include','-Ilib/thread_pool/include','-I.deps/clay_limit_ceph/usr/include','-Ilib/ec/gf-complete/include','-Ilib/ec/jerasure/include','-I'+str(S)]
    commands=[]
    def compile_obj(path):
        cmd=base+['-c',str(path),'-o',str(B/(path.stem+'.o'))]
        commands.append(cmd)
        subprocess.run(cmd,cwd=ROOT,check=True)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        list(pool.map(compile_obj,[B/'clay.cc',S/'decode.cc',B/'worker.cc',S/'dispatch.cc']))
    libs=['build/ec/libarcs_codec.a','build/lib/ec/libec_jerasure.a','/usr/lib/x86_64-linux-gnu/librados.so.2','build/libarcs_transport.a','build/libarcs_common.a','-lcrypto','-lhiredis','-ldl','-pthread']
    for name,objs in [('decode',['decode.o','dispatch.o','clay.o']),('original',['decode.o','dispatch.o']),('worker',['worker.o','build/CMakeFiles/data_worker.dir/data_worker.cc.o','build/rust-target/release/libarcs_local_store.a'])]:
        cmd=['c++','-O3','-DNDEBUG']+[str(B/x) if '/' not in x else x for x in objs]+libs+['-o',str(B/name)]
        commands.append(cmd)
        subprocess.run(cmd,cwd=ROOT,check=True)
    paths=[*S.glob('*.cc'),*S.glob('*.hh'),S/'generate.py',B/'clay.cc',B/'worker.cc',B/'original',B/'decode',B/'worker',ROOT/'core/worker_core.cc',ROOT/'ec/clay/erasure_code_clay.cc',ROOT/'build/data_worker',ROOT/'build/coordinator',ROOT/'build/CMakeFiles/data_worker.dir/data_worker.cc.o',ROOT/'build/rust-target/release/libarcs_local_store.a']+[ROOT/x for x in libs if not x.startswith('-')]
    (E/'source/build.json').write_text(json.dumps({'commands':commands,'sha256':{str(p):digest(p) for p in paths}},indent=2)+'\n')
if __name__=='__main__':build()
