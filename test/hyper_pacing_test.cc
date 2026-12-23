// Loopback calibration using the exact data-plane send/receive loops, including
// their 32 KiB frame limit. Cross-check end-to-end delivery, not just sleep time.
#include "data.hh"
int main() {
  const int total = 256 * Mi;
  for (int rate : {0, 10}) {
    arcs::hyper::data_gbps = rate;
    for (auto mode : {"one", "fan_in", "fan_out", "duplex"}) {
      std::string label(mode);
      Net net(5);
      int peers = label == "fan_in" || label == "fan_out" ? 4 : 1;
      int part = total / peers;
      Bytes data(total, 37), copy(total), back(label == "duplex" ? total : 0);
      std::vector<std::thread> threads;
      auto start = ms();
      for (int p = 1; p <= peers; ++p) {
        if (label != "fan_out")
          threads.emplace_back([&,p]{net.send_to(p,0,data.data()+(p-1)*part,part);});
        if (label == "fan_out" || label == "duplex")
          threads.emplace_back([&,p]{net.receive(p,0,(back.empty()?copy:back).data()+(p-1)*part,part);});
      }
      if (label == "fan_out" || label == "duplex") threads.emplace_back([&]{
        for (int i=1;i<=peers;++i) net.send_to(0,i,data.data()+(i-1)*part,part);
      });
      if (label != "fan_out")
        for (int i=1;i<=peers;++i) net.receive(0,i,copy.data()+(i-1)*part,part);
      for (auto& t : threads) t.join();
      double duration = ms()-start;
      assert(copy == data && (back.empty() || back == data));
      assert(net.ports[0].rx.bytes == (label=="fan_out" ? 0 : total));
      assert(net.ports[0].tx.bytes == (label=="fan_out" || label=="duplex" ? total : 0));
      double gbps = total*8.0/duration/1e6;
      std::cout << rate << "," << label << "," << total << "," << duration << "," << gbps << std::endl;
      if(rate && gbps > rate*1.01) return 1;
    }
  }
}
