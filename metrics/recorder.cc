#include "metrics/recorder.hh"
#include <sys/resource.h>
#include <stdexcept>

namespace arcs {
double elapsed_ms(Clock::time_point start) { return std::chrono::duration<double,std::milli>(Clock::now()-start).count(); }
Recorder::Recorder(const std::filesystem::path& path, std::string run_id, std::string node_id)
    : run_id_(std::move(run_id)), node_id_(std::move(node_id)) {
  if (!path.parent_path().empty()) std::filesystem::create_directories(path.parent_path());
  file_.open(path,std::ios::app);
  if (!file_) throw std::runtime_error("cannot open metrics file: "+path.string());
}
void Recorder::emit(Json event) {
  event["run_id"]=run_id_; event["node_id"]=node_id_;
  event["monotonic_ns"]=std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now().time_since_epoch()).count();
  rusage usage{};
  if (getrusage(RUSAGE_SELF,&usage)==0) {
    // These cumulative values describe the whole process, including concurrent
    // repairs. They must not be summed as per-request CPU time or current RSS.
    event["process_user_cpu_us"]=usage.ru_utime.tv_sec*1000000LL+usage.ru_utime.tv_usec;
    event["process_system_cpu_us"]=usage.ru_stime.tv_sec*1000000LL+usage.ru_stime.tv_usec;
    event["process_peak_rss_kib"]=usage.ru_maxrss;
  }
  std::lock_guard<std::mutex> lock(mutex_);
  file_ << event.dump() << '\n'; file_.flush();
  if (!file_) throw std::runtime_error("metrics write failed");
}
void Recorder::duration(const std::string& request,const std::string& phase,Clock::time_point start,Json fields) {
  interval(request, phase, start, Clock::now(), std::move(fields));
}
void Recorder::interval(const std::string& request,const std::string& phase,
                        Clock::time_point start,Clock::time_point end,Json fields) {
  if (end < start) throw std::invalid_argument("negative metric interval");
  fields["event"]="phase"; fields["request_id"]=request; fields["phase"]=phase;
  fields["start_ns"]=std::chrono::duration_cast<std::chrono::nanoseconds>(start.time_since_epoch()).count();
  fields["end_ns"]=std::chrono::duration_cast<std::chrono::nanoseconds>(end.time_since_epoch()).count();
  fields["duration_ms"]=std::chrono::duration<double,std::milli>(end-start).count();
  emit(std::move(fields));
}
} // namespace arcs
