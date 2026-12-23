#pragma once
#include "scheduler/hyper/team.hh"

namespace arcs::team {
// Evaluate placement using digit frequencies, without visiting a full graph.
// A bucket represents the same relative reduction in many repair planes.
struct LoadGuard {
    using Counts = array<int,4>;
    using Choice = array<int8_t,4>;
    // [nominal group][actual group's digit][template slot][rank parity]
    struct Histogram { int bins[groups][4][4][2]{}; };
    const Expansion& layout;
    const CoordinatorAgent& global;
    Histogram hist[groups];
    Counts base[groups]{};
    int peak=0;

    LoadGuard(const Expansion& exp,const CoordinatorAgent& controller,int first,int count)
        :layout(exp),global(controller){
        for(int r=first;r<first+count;r++){
            int z=exp.c.plane(r),shift=exp.shift(z);
            for(int i=0;i<exp.m;i++){
                int digit=exp.c.digit(z,exp.freeY[i]);
                for(int d=0;d<4;d++){
                    int g=(exp.pat.group[d]+shift)%exp.m,rel=exp.pat.slot[d];
                    ++hist[i].bins[g][digit][rel][r&1];
                    if(i==g)peak=max(peak,++base[i][(digit+rel)%4]);
                }
            }
        }
    }
    Counts predict(int role,int target,const Choice& choice)const{
        Counts result{};
        for(int digit=0;digit<4;digit++)
            for(int rel=0;rel<4;rel++)for(int bit=0;bit<2;bit++){
                int slot=resolve_slot(choice[digit],digit,rel,bit);
                result[slot]+=hist[target].bins[role][digit][rel][bit];
            }
        return result;
    }
    // Smooth transfer and CPU demand per node. A floor prevents an idle
    // worker from attracting all jobs. Preserve some weight for work itself.
    double score(int group,const Counts& loads)const{
        double value=0;
        auto& agent=global.local[layout.freeY[group]];
        for(int x=0;x<4;x++){
            if(loads[x]>peak) return numeric_limits<double>::infinity();
            value+=loads[x]*double(loads[x])*(1+agent.cost[x]/(agent.load+0.01));
        }
        return value;
    }
    Action select(const Action& proposal)const{
        // Each group offers its best legal local assignment. Compare the
        // joint effect of swapping two roles before accepting the change.
        Action best;
        copy(begin(proposal.priority),end(proposal.priority),begin(best.priority));
        double bestCost=0;
        for(int i=0;i<layout.m;i++)bestCost+=score(i,base[i]);
        for(int pass=0;pass<2;pass++){
            Action trial;
            copy(begin(proposal.priority),end(proposal.priority),begin(trial.priority));
            if(pass){
                for(int i=0;i<layout.m;i++) if(proposal.group[i]!=i){
                    int other=proposal.group[i];
                    swap(trial.group[i],trial.group[other]);
                    break;
                }
            }
            double total=0;
            for(int role=0;role<layout.m;role++){
                int g=trial.group[role];
                auto slot=trial.slot[g];
                Choice original{-1,-1,-1,-1}, split{-2,-2,-2,-2}, suggested;
                copy_n(proposal.slot[g],4,suggested.begin());
                double cost=numeric_limits<double>::infinity();
                for(auto candidate:{original,suggested,split}){
                    double v=score(g,predict(role,g,candidate));
                    if(v<cost){cost=v;copy(candidate.begin(),candidate.end(),slot);}
                }
                total+=cost;
            }
            if(total<bestCost*.98){
                best=trial;
                bestCost=total;
            }
        }
        return best;
    }
};
} // namespace arcs::team
