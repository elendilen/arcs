#pragma once
#include "hyper.hh"
#include "wise.hh"

struct Batch {
    vector<Job> jobs;
    vector<unique_ptr<HyperPlan>> hyper;

    unique_ptr<Boost> boost;
    vector<unique_ptr<WisePlan>> wise;

    Json execute(double start) {
        double begin=now_ms()-start;
        vector<thread> running;
        for(size_t t=0;t<jobs.size();t++) {
            auto& job=jobs[t];
            fill(job.net.counts.begin(),job.net.counts.end(),Counts{});
            for(int p=0;p<job.n+2;p++) {
                if(p==job.lost || (p>=job.n && p!=job.target())) continue;
                running.emplace_back([&,t,p] {
                    if(wise.empty()) hyper[t]->run(jobs[t],p);
                    else wise[t]->run(jobs[t],p);
                });
            }
        }
        for(auto& th:running) th.join();
        double finish=now_ms()-start;
        Json rows=Json::array();
        for(size_t t=0;t<jobs.size();t++) {
            auto& job=jobs[t];
            if(wise.empty()) rows.push_back(job.audit(hyper[t]->traffic,false));
            else {
                auto log=job.audit(wise[t]->traffic,true);
                log["relays"]=wise[t]->relay;
                log["frames_per_relay"]=wise[t]->mode=="rp"?256:(boost?0:1);
                if(boost) log["matching"]=boost->slots;
                else {
                    assert(wise[t]->first_received>=start+begin && wise[t]->first_received<=start+finish);
                    log["first_partial_received_ms"]=wise[t]->first_received-start;
                    for(int node:wise[t]->relay)
                        log["send_intervals_ms"].push_back({node,wise[t]->first_sent[node]-start,
                                                           wise[t]->last_sent[node]-start});
                }
                rows.push_back(log);
            }
        }
        return {{"start_ms",begin},{"end_ms",finish},{"stripes",rows}};
    }
};

static Json measure(string mode,int k,int lost,int count,string src,string dst) {
    assert(count==1 || count==8);
    int n=k+4, width=min(count,2);
    vector<unique_ptr<Net>> net;
    for(int i=0;i<width;i++) net.emplace_back(new Net(n+2));
    unique_ptr<Planner> planner;
    Json steps=Json::array(), execution=Json::array();
    future<Json> previous;
    const double start=now_ms();
    if(mode=="hyper") planner=make_unique<Planner>(k,lost);
    double graph_ms=now_ms()-start;
    for(int row=0;row<count;row+=width) {
        double a=now_ms()-start;
        auto batch=make_shared<Batch>();
        for(int t=0;t<width;t++)
            batch->jobs.push_back({n,lost,row+t,src,dst,*net[t]});
        double b;
        int rounds=0;
        if(mode=="hyper") {
            int before=planner->graph.rounds;
            auto assignments=planner->solve(width);
            rounds=planner->graph.rounds-before;
            b=now_ms()-start;
            for(auto& stripe:assignments)
                batch->hyper.emplace_back(new HyperPlan(planner->graph,*stripe));
        } else {
            if(mode=="rb") {
                assert(width==2);
                batch->boost=make_unique<Boost>(n,lost);
            } else assert(width==1);
            for(auto& job:batch->jobs)
                batch->wise.emplace_back(new WisePlan(job,mode,batch->boost.get()));
            b=now_ms()-start;
        }
        double c=now_ms()-start;
        steps.push_back({{"start_ms",a},{"decision_end_ms",b},{"end_ms",c},{"passes",rounds}});
        if(previous.valid()) execution.push_back(previous.get());
        previous=async(launch::async,[batch,start]{return batch->execute(start);});
    }
    execution.push_back(previous.get());
    return {{"mode",mode},{"k",k},{"lost",lost},{"count",count},{"graph_ms",graph_ms},
            {"metadata_ms",planner ? planner->before_decode-start : 0},
            {"join_ms",planner ? planner->before_order-planner->before_decode : 0},
            {"topo_ms",planner ? graph_ms-(planner->before_order-start) : 0},
            {"vertices",planner ? planner->graph.vertices.size()+1 : 0},
            {"operations",planner ? planner->graph.topo.size() : 0},
            {"steps",steps},{"execution",execution},{"total_ms",execution.back()["end_ms"]}};
}
