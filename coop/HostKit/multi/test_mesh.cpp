// SPDX-License-Identifier: GPL-3.0-only
// Deterministic seventeen-process simulation with the real client sessions and
// WorldLink v4 bridge. Does not touch a game, a live server or a real save.
#include "mesh.h"
#include "WorldLink.h"
#include <iostream>
#include <deque>
#include <stdexcept>

using namespace cdmp;
namespace {
void require(bool ok, const char* msg) { if (!ok) throw std::runtime_error(msg); }
unsigned clock_ms = 10000;
struct Packet { unsigned src, dst; std::vector<uint8_t> content; };
std::deque<Packet> bus;
mesh::Mailboxes* current{};
int exchange(unsigned i,uint64_t* gen,const void* tx,void* rx,unsigned bytes) {
    return current->exchange(i,gen,tx,rx,bytes,clock_ms);
}
unsigned produced[17][17]{};
struct Sink {
    static inline unsigned id = mesh::None;
    static void select(unsigned me, unsigned i) { id = i; }
    static void retire() {}
    static void idle() { id = mesh::None; }
    Sink(ClientSession& session, unsigned me, unsigned slot) {
        require(id==slot && me!=slot, "wrong actor on construction");
        session.set_game_handlers([=](const proto::GameEvent& e,uint32_t) {
            require(id==slot && e.payload[0]==slot && e.payload[1]==me,"wrong player payload");
            ++produced[me][slot];
        }, [=](const ReliableChannel::Message& m,uint32_t) {
            require(slot==id && (!me || !slot),"wrong world channel");
            if (m.kind==proto::RelKind::Plugin) current->receive(slot,m.bytes,clock_ms);
        });
    }
};
struct Node {
    const unsigned me;
    mesh::Mailboxes inbox;
    coop::link::MultiLink api;
    coop::WorldLinks report;
    mesh::Party<Sink> room;
    coop::Sample sample;
    Node(unsigned id) : me(id), api(id==0, 10000+100*id, id==0),
        room("User"+std::to_string(id),4090,[id](unsigned to,const auto& p) {
            bus.push_back({id,to,p});
        },inbox) {
        sample={true,false,true,true,19,100.f+id,1,2,0,25,100};
    }
    void tick(uint32_t members) {
        current=&inbox;
        room.reconcile(me,members);
        room.tick(clock_ms,clock_ms);
        if (clock_ms%50) return;
        require(api.Step(exchange,sample,clock_ms,report),"missing exchange");
        room.each([&](unsigned i,ClientSession& s,Sink&){
            if (!mesh::connected(s)) return;
            proto::PlayerState state{};
            state.pos.x=sample.x; state.rot.w=1;
            s.send_local_state(state,clock_ms);
            if(me) s.send_event({proto::EventKind::Rotate,{uint8_t(me),uint8_t(i)}},clock_ms);
        });
    }
};
std::array<std::unique_ptr<Node>,17> nodes;
void run(unsigned ticks,uint32_t members) {
    while (ticks--) {
        for (auto& n : nodes) if(n) n->tick(members);
        while(!bus.empty()){
            const auto p=std::move(bus.front()); bus.pop_front();
            if (!nodes[p.dst] || !(members&(1<<p.src))) continue;
            current=&nodes[p.dst]->inbox;
            nodes[p.dst]->room.receive(p.src,p.content,clock_ms);
        }
        clock_ms+=10;
    }
}
void check(unsigned count) {
    for (unsigned i=0;i<=count;++i) {
        for(unsigned j=0;j<=count;++j) if(i!=j) {
            require(nodes[i]->room.active(j),"missing link");
            if(j) require(produced[i][j]>0,"movement delivery");
        }
        if(i) {
            auto& a=nodes[0]->report.slots[i-1];
            auto& b=nodes[i]->report.slots[0];
            require(a.status==6 && b.status==6 && a.peerEpoch==b.epoch && a.epoch==b.peerEpoch,
                    "crossed world confirmation");
            require(a.peer.x==100.f+i && !b.peer.hasPosition && !b.peer.hasVitals,"hidden host");
        }
    }
}
}
int main() {
    try {
        for (unsigned i=0;i<=5;++i) nodes[i]=std::make_unique<Node>(i);
        run(250,63); check(5);
        for(unsigned count=6;count<=16;++count) {
            nodes[count]=std::make_unique<Node>(count);
            run(250,(1u<<(count+1))-1);
            check(count);
        }
        auto epoch=nodes[0]->report.slots[0].epoch;
        auto old16=nodes[0]->report.slots[15].epoch;
        nodes[16]->sample.paused=true;
        run(20,131071);
        require(nodes[0]->report.slots[15].status==3 && nodes[0]->report.slots[0].status==6,"pause isolation");
        nodes[16].reset();
        run(60,65535);
        require(!nodes[0]->room.active(16) && nodes[0]->report.slots[15].status!=6,"stale sixteenth slot");
        nodes[16]=std::make_unique<Node>(16);
        run(250,131071);
        check(16);
        require(nodes[0]->report.slots[0].epoch==epoch && nodes[0]->report.slots[15].epoch!=old16,
                "wrong connection reset");
        require(!mesh::avatar(proto::EventKind::PlayerHit) && !mesh::avatar(proto::EventKind::TimeSync)
             && !mesh::avatar(proto::RelKind::EnemySpawn) && !mesh::avatar(proto::RelKind::Plugin),
                "guest authority");
        run(20,131070);
        for(auto& n:nodes) for(unsigned i=0;i<17;++i) require(!n->room.active(i),"host absent");
        std::cout<<"OK 5..16 guests, 272 directions, hidden host, pause, slot reuse, host loss\n";
    } catch(const std::exception& e){ std::cerr<<e.what()<<'\n';return 1; }
}
