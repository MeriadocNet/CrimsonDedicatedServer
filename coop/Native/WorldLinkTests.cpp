#include "WorldLink.h"

#include <cstdio>
#include <cstdlib>
#include <limits>

#define CHECK(expr) do { if (!(expr)) { \
    std::fprintf(stderr, "WorldLink test failed at line %d: %s\n", __LINE__, #expr); \
    std::exit(1); } } while (false)

namespace {
using namespace coop;
using namespace coop::link;

struct Pair {
    Session host{true, 100}, guest{false, 300};
    Sample a{true, false, true, true, 42, 30, 2, -8, 0.1f, 95, 100};
    Sample b{true, false, true, true, 42, -3, 5, 18, -0.2f, 60, 120};
    Frame ha{}, gb{};
    void Step(uint64_t time) {
        host.Update(true, false, a);
        guest.Update(true, false, b);
        ha = host.Prepare();
        gb = guest.Prepare();
        host.Sent(ha, time);
        guest.Sent(gb, time);
        host.Receive(&gb, sizeof(gb), time + 7);
        guest.Receive(&ha, sizeof(ha), time + 9);
    }
};

void HiddenHost() {
    Pair p;
    p.host = Session(true, 100, true);
    p.Step(100);
    p.Step(150);
    CHECK(p.ha.flags == 17 && p.ha.scene == 42 && !p.ha.x && !p.ha.y && !p.ha.z &&
          !p.ha.yaw && !p.ha.hp && !p.ha.maxHp);
    CHECK(p.host.State(160).status == 6 && p.guest.State(160).status == 6);
    CHECK(!p.guest.State(160).peer.hasPosition && !p.guest.State(160).peer.hasVitals);
    CHECK(p.host.State(160).local.hasPosition && p.host.State(160).peer.hp == 60);
    p.a.paused = true;
    p.Step(200);
    CHECK(p.guest.State(210).status == 3);
    p.a = {true,false,false,false,42};
    p.Step(250);
    CHECK(p.guest.State(260).status == 2 && p.host.State(260).status == 2);
}

void RoundTrip() {
    Pair p;
    CHECK(WorldLinkState{}.status == 0 && WorldLinkState{}.ping == -1);
    CHECK(p.host.State(0).status == 1);
    p.Step(100);
    CHECK(p.host.State(107).status == 5 && p.host.State(107).ping == -1);
    CHECK(p.guest.State(109).peer.hp == 95);
    p.Step(150);
    auto host = p.host.State(157), guest = p.guest.State(159);
    CHECK(host.status == 6 && guest.status == 6 && host.ping == 57 && guest.ping == 59);
    CHECK(host.peer.scene == 42 && host.peer.x == -3 && host.peer.z == 18 && host.peer.maxHp == 120);
    CHECK(guest.local.hp == host.peer.hp && guest.peer.yaw == host.local.yaw);
    p.b.paused = true;
    p.Step(200);
    CHECK(p.host.State(210).status == 3 && p.guest.State(210).status == 3);
    p.b.paused = false;
    p.b.hp = 0;
    p.Step(250);
    CHECK(p.host.State(260).status == 6 && p.host.State(260).peer.hasVitals && !p.host.State(260).peer.hp);
    p.b.hasVitals = false;
    p.b.maxHp = 0;
    p.Step(300);
    CHECK(!p.host.State(310).peer.hasVitals && p.host.State(310).status == 6);
    p.b.hasPosition = false;
    p.b.x = p.b.y = p.b.z = p.b.yaw = 0;
    p.Step(350);
    CHECK(p.host.State(360).status == 2 && p.host.State(360).peer.inWorld);
}

void Reload() {
    Pair p;
    p.Step(10);
    p.Step(60);
    const Frame previous = p.gb;
    p.b.scene = 77;
    p.Step(110);
    p.Step(160);
    CHECK(p.host.State(170).status == 4 && p.guest.State(170).status == 4);
    p.host.Receive(&previous, sizeof(previous), 180);
    CHECK(p.host.State(180).peer.scene == 77);
    p.a.scene = 77;
    p.Step(210);
    CHECK(p.host.State(220).status != 6);
    p.Step(260);
    p.Step(310);
    CHECK(p.host.State(320).status == 6 && p.guest.State(320).status == 6);
    const auto restored = p.b;
    p.b = {};
    p.Step(360);
    CHECK(p.host.State(370).status == 2 && !p.host.State(370).peer.inWorld);
    p.b = restored;
    p.Step(410);
    CHECK(p.host.State(420).status == 5 && p.host.State(420).ping == -1);
    p.Step(460);
    p.Step(510);
    CHECK(p.host.State(520).status == 6 && p.guest.State(520).status == 6);
    p.host.Update(false, true, {});
    auto lost = p.host.State(530);
    CHECK(lost.status == 7 && lost.ping == -1 && !lost.local.inWorld && !lost.peer.inWorld);
    p.host.Update(true, true, p.a);
    p.host.Receive(&p.gb, sizeof(p.gb), 540);
    CHECK(!p.host.State(540).peer.inWorld && p.host.State(540).ping == -1);
    p.Step(560);
    p.Step(610);
    p.Step(660);
    CHECK(p.host.State(670).status == 6);
    p.host.Update(true, true, p.a); // peer changed without disconnecting
    CHECK(!p.host.State(680).peer.inWorld && p.host.State(680).status == 1);
}

void LossAndOrdering() {
    Pair p;
    p.Step(0);
    const Frame old = p.gb;
    p.b.hp = 25;
    p.Step(50);
    p.host.Receive(&old, sizeof(old), 75);
    p.host.Receive(&p.gb, sizeof(p.gb), 1500);
    CHECK(p.host.State(1501).peer.hp == 25);
    auto sent = p.host.Prepare();
    p.host.Sent(sent, 1510);
    auto stale = p.host.State(1557);
    CHECK(stale.status == 7 && !stale.peer.inWorld && stale.local.inWorld && stale.ping == -1);
    CHECK(!p.host.State(3010).local.inWorld);
    // New remote frames without new echoes cannot keep the old proof alive.
    for (uint64_t i = 1; i <= 80; ++i) {
        const uint64_t clock = 3100 + 50 * i;
        sent = p.host.Prepare();
        p.host.Sent(sent, clock);
        ++p.gb.sequence;
        p.host.Receive(&p.gb, sizeof(p.gb), clock + 1);
    }
    CHECK(p.host.State(7110).status == 5 && p.host.State(7110).ping == -1);
    ++p.gb.sequence;
    p.gb.echo = sent.sequence;
    p.host.Receive(&p.gb, sizeof(p.gb), 7125);
    CHECK(p.host.State(7125).status == 6 && p.host.State(7125).ping == 25);
    p.a.hp = 8;
    p.host.Update(true, false, p.a);
    CHECK(p.host.Prepare().hp == 8 && p.host.State(7130).local.hp == 95);
}

void LowerEpochAfterReconnect() {
    Pair p;
    p.Step(10);
    const auto noEcho = p.gb;
    p.Step(60);
    const auto previous = p.gb;
    CHECK(p.host.State(70).status == 6);
    p.host.Update(false, true, {});
    p.host.Update(true, true, p.a);
    p.host.Receive(&previous, sizeof(previous), 80);
    CHECK(p.host.Prepare().echoEpoch == 0 && !p.host.State(80).peer.inWorld);
    p.guest = Session(false, 15);
    p.b.hp = 12;
    p.Step(100);
    p.Step(150);
    p.host.Receive(&previous, sizeof(previous), 170);
    CHECK(p.host.State(180).status == 6 && p.host.State(180).peer.hp == 12);
    CHECK(p.guest.State(180).status == 6);

    // Even a delayed initial frame with no echo cannot pin the previous
    // remote epoch forever. It must never provide two-way confirmation.
    p.host.Update(true, true, p.a);
    p.host.Receive(&noEcho, sizeof(noEcho), 200);
    p.guest = Session(false, 10);
    p.Step(210);
    CHECK(p.host.State(220).status != 6);
    for (uint64_t t = 260; t <= 2010; t += 50) p.Step(t);
    CHECK(p.host.State(2020).status == 6 && p.host.State(2020).peer.hp == 12);
    CHECK(p.guest.State(2020).status == 6);
}

// Synthetic two-way mailboxes mirror the optional DLL interface. The caller's
// slot is assigned by the transport, independently of the bytes in the frame.
struct Mail {
    uint64_t generation{1};
    Frame toHost{}, toGuest{};
};
std::array<Mail,16> mail;
unsigned visitor;
int ExchangeFrames(unsigned peer,uint64_t* generation,const void* tx,void* rx,unsigned size) {
    CHECK(size==sizeof(Frame) && peer<=16 && visitor<=16 && (peer==0)!=(visitor==0));
    auto& box=mail[(peer ? peer : visitor)-1];
    if (box.generation!=*generation || !box.generation) {
        *generation=box.generation;
        return 0;
    }
    CHECK(tx!=nullptr);
    auto& input=peer ? box.toHost : box.toGuest;
    auto& output=peer ? box.toGuest : box.toHost;
    output=*static_cast<const Frame*>(tx);
    if (!input.sequence) return 1;
    *static_cast<Frame*>(rx)=input;
    input={};
    return 3;
}

void EightLinks() {
    MultiLink host(true,1,true);
    std::array<MultiLink,16> guests{{
        {false,100,false},{false,200,false},{false,300,false},{false,400,false},
        {false,500,false},{false,600,false},{false,700,false},{false,800,false},{false,900,false},{false,1000,false},{false,1100,false},{false,1200,false},{false,1300,false},{false,1400,false},{false,1500,false},{false,1600,false}}};
    std::array<WorldLinks,16> client{};
    std::array<Sample,16> pilots{};
    const auto local=Pair{}.a;
    for (unsigned i=0; i<16; ++i) {
        pilots[i]=Pair{}.b;
        pilots[i].x=static_cast<float>(i);
    }
    WorldLinks server;
    uint64_t now=100;
    auto step=[&](unsigned skip=0) {
        visitor=0;
        CHECK(host.Step(ExchangeFrames,local,now,server) && server.multiple);
        for (visitor=1; visitor<=16; ++visitor) if (skip!=visitor)
            CHECK(guests[visitor-1].Step(ExchangeFrames,pilots[visitor-1],now+1,client[visitor-1]));
        now+=50;
    };
    for (int i=0; i<8; ++i) step();
    for (unsigned i=0; i<16; ++i) {
        const auto& seen=server.slots[i];
        const auto& seenHost=client[i].slots[0];
        CHECK(seen.status==6 && seen.peer.x==i && seen.ping>=0 && seen.confirmedUntil>now);
        CHECK(seenHost.status==6 && !seenHost.peer.hasPosition && !seenHost.peer.hasVitals);
        CHECK(seenHost.epoch && seenHost.epoch==seen.peerEpoch && seenHost.peerEpoch==seen.epoch);
        if (i>0) CHECK(seen.epoch!=server.slots[i-1].epoch);
    }
    pilots[0].paused=true;
    pilots[1].scene=99;
    mail[2].generation=0;
    ++mail[3].generation;
    step();
    CHECK(server.slots[2].status==7 && server.slots[3].status!=6);
    for (int i=0; i<34; ++i) step(8);
    CHECK(server.slots[0].status==3 && server.slots[1].status==4 && server.slots[2].status==7);
    for (unsigned i=3; i<7; ++i) CHECK(server.slots[i].status==6);
    CHECK(server.slots[7].status==7);
    pilots[0].paused=false;
    pilots[1].scene=42;
    mail[2].generation=2;
    for (int i=0; i<16; ++i) step();
    for (const auto& slot : server.slots) CHECK(slot.status==6);
    auto fallback=[](unsigned,uint64_t*,const void*,void*,unsigned){return -1;};
    CHECK(!host.Step(fallback,local,now,server) && !server.multiple && !server.slots[0].status);
}

void InvalidInput() {
    Pair p;
    p.host.Update(true, false, p.a);
    p.guest.Update(true, false, p.b);
    const auto valid = p.guest.Prepare();
    p.host.Sent(p.host.Prepare(), 0);
    auto reject = [&](Frame f) {
        p.host.Receive(&f, sizeof(f), 1);
        CHECK(p.host.State(1).status == 1 && !p.host.State(1).peer.inWorld);
    };
    p.host.Receive(nullptr, sizeof(valid), 1);
    p.host.Receive(&valid, sizeof(valid)-1, 1);
    p.host.Receive(&valid, sizeof(valid)+1, 1);
    auto f = valid;
    f.flags = 0; reject(f);
    f = valid; f.flags |= 16; reject(f);
    f = valid; f.magic = 0; reject(f);
    f = valid; f.reserved = 1; reject(f);
    f = valid; f.build = 4084; reject(f);
    f = valid; f.role = 1; reject(f);
    f = valid; f.sequence = 0; reject(f);
    f = valid; f.epoch = 0; reject(f);
    f = valid; f.echo = 1; reject(f);
    f = valid; f.echoEpoch = p.host.Prepare().epoch; f.echo = 2; reject(f);
    f = valid; f.hp = f.maxHp + 1; reject(f);
    f = valid; f.x = std::numeric_limits<float>::infinity(); reject(f);
    f = valid; f.yaw = std::numeric_limits<float>::quiet_NaN(); reject(f);
    p.host.Receive(&valid, sizeof(valid), 2);
    CHECK(p.host.State(2).status == 5 && p.host.State(2).peer.hp == 60);
}
}

int main() {
    EightLinks();
    std::puts("PASS  16 independent hidden-host links, slot replacement, pause, scene, loss, resume, fallback");
    HiddenHost();
    RoundTrip();
    Reload();
    LossAndOrdering();
    LowerEpochAfterReconnect();
    InvalidInput();
    std::puts("PASS  4090 WorldLink synthetic only: two-way echo, HP, scenes, reload, loss, late packets, lower epoch reconnect, invalid data");
}
