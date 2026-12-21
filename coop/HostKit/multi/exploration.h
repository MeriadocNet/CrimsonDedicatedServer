// SPDX-License-Identifier: GPL-3.0-only
#pragma once
#include <array>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <span>
#include <string_view>
#if defined(CRIMSON_HOST_SAVE)
#include <windows.h>
#include <string>
#endif

namespace cdmp::exploration {
// 4090 R5. A complete local HUD baseline is diagnostic only. Never credit
// server stock or infer a donation from an inventory snapshot.
struct CampStock {
    std::array<uint32_t,5> amounts{}; // funds, food, timber, stone, weapons
    // R7: these three local fields survive the scene transition. The
    // message type byte differs. Keep identifiers inside this process.
    struct Identity {
        uint32_t owner{};
        uint64_t entry{};
        uint16_t slot{};
        bool operator==(const Identity&) const = default;
    };
    std::array<Identity,5> entries{};
    static Identity identity(std::span<const uint8_t> body,unsigned offset) {
        Identity result{};
        if(offset<20 || offset+6>body.size())return result;
        std::memcpy(&result.owner,body.data()+1,4);
        std::memcpy(&result.entry,body.data()+offset-8,8);
        std::memcpy(&result.slot,body.data()+offset+4,2);
        return result;
    }
    bool matches(std::span<const uint8_t> body) const {
        if(body.size()!=405)return false;
        uint32_t key{};
        std::memcpy(&key,body.data()+20,4);
        if(key<12 || key>14)return false;
        const auto& expected=entries[key-11];
        return expected.entry && identity(body,20)==expected;
    }
    static bool read(bool outgoing,uint16_t op,std::span<const uint8_t> body,CampStock& out) {
        constexpr unsigned stride=393;
        if(outgoing || op!=2374 || body.size()<12+5*stride ||
           body.size()>32631 || (body.size()-12)%stride)return false;
        CampStock next{};
        unsigned found=0;
        for(unsigned off=20;off+14<=body.size();off+=stride){
            uint32_t key{};
            std::memcpy(&key,body.data()+off,4);
            if(key<11 || key>15)continue;
            if(found>=5 || key!=11+found)return false;
            uint64_t value{};
            std::memcpy(&value,body.data()+off+6,8);
            if(value>100000000)return false;
            next.entries[found]=identity(body,off);
            next.amounts[found++]=static_cast<uint32_t>(value);
        }
        if(found!=5)return false;
        out=next;
        return true;
    }
};
// R2/R3, 4090. Correlate a local transfer with an observed camp delta.
// A client observation alone cannot authorize a server-side debit.
struct CampDonation {
    struct Delta {
        uint32_t resource{},amount{};
        explicit operator bool() const {return resource!=0;}
    };
    enum Phase { Idle, Transfer, Removed, Added } phase=Idle;
    uint64_t began{};
    Delta added{};
    Delta observe(uint64_t us,bool outgoing,uint16_t op,std::span<const uint8_t> body) {
        if(op==3125 || op==2001 || us<began || us-began>500000) phase=Idle;
        if(op==2945 && outgoing) {
            began=us;
            phase=body.size()==30 ? Transfer : Idle;
        } else if(!outgoing && op==2968) {
            phase=phase==Transfer && body.size()==30 ? Removed : Idle;
        } else if(!outgoing && op==2374) {
            const bool expected=phase==Removed && body.size()==405;
            phase=Idle;
            if(expected){
                uint32_t key{};
                uint64_t amount{};
                std::memcpy(&key,body.data()+20,4);
                std::memcpy(&amount,body.data()+26,8);
                if(key>=12 && key<=14 && amount>0 && amount<=100000000){
                    added={key,static_cast<uint32_t>(amount)};
                    phase=Added;
                }
            }
        } else if(!outgoing && op==3056) {
            bool ready=phase==Added;
            phase=Idle;
            if(!ready || body.size()!=17)return {};
            uint32_t material{};
            uint64_t delta{};
            std::memcpy(&material,body.data()+5,4);
            std::memcpy(&delta,body.data()+9,8);
            // R6: both messages carry the same change, not two credits.
            if(material==added.resource && delta==added.amount)return added;
        }
        return {};
    }
};
// Match only locally observed changes. A match is not proof to the server.
struct CampObserver {
    CampStock stock{};
    CampDonation chain{};
    bool loaded{};
    CampDonation::Delta observe(uint64_t us,bool outgoing,uint16_t op,std::span<const uint8_t> body) {
        loaded=false;
        if(!outgoing && op==3056 && body.size()==41){stock={};chain={};return {};}
        if(!outgoing && op==2374){
            if(body.size()!=405){
                chain={};
                loaded=CampStock::read(false,op,body,stock);
                return {};
            }
            if(!stock.matches(body)){chain={};return {};}
        }
        return chain.observe(us,outgoing,op,body);
    }
};
// One local event writer and one panel reader. Discard old observations
// rather than moving them into another game session.
struct CampQueue {
    struct Entry { uint64_t time; CampDonation::Delta delta; };
    std::array<Entry,32> slots{};
    std::atomic<unsigned> read{},write{};
    bool push(uint64_t now,CampDonation::Delta d) {
        auto n=write.load();
        if(n-read.load()>=slots.size())return false;
        slots[n%slots.size()]={now,d};
        write.store(n+1);
        return true;
    }
    uint64_t take(uint64_t now,bool linked) {
        auto n=read.load();
        const auto end=write.load();
        while(n!=end){
            const auto next=slots[n%slots.size()];
            read.store(++n);
            if(linked && now-next.time<=5000)
                return (uint64_t(next.delta.resource)<<32)|next.delta.amount;
        }
        return 0;
    }
};
constexpr bool enabled(std::wstring_view mode, std::wstring_view role) {
    return mode==L"3" && (role==L"guest" || role==L"host");
}
// The game changes message IDs across versions. Resolve only local quest
// requests by type. Leave world events, save/load and all replies intact.
constexpr bool mission(unsigned kind,std::string_view name) {
    return kind==4 && name.ends_with("Req") &&
        (name.find("Quest")!=name.npos || name.find("Mission")!=name.npos);
}
// Logout-triggered autosaves are restricted to the local Steam guest.
struct ExitSave {
    static constexpr uint16_t opcode=3110;
    static constexpr std::array<uint8_t,3> logout{0xd1,7,0xff};
    // 4090 SaveAutoReq, four-byte options field. No manual slot selection.
    static constexpr std::array<uint8_t,9> request{opcode&255,opcode>>8,0,4,0,1,0,0,0};
    static constexpr bool allowed(std::wstring_view mode,std::wstring_view role,
                                  std::wstring_view steam,std::string_view name) {
        return mode==L"3" && role==L"guest" && steam==L"1" && name=="SaveAutoReq";
    }
    static constexpr uint64_t idle=1ull<<32, sent=idle+1;
    std::atomic<uint64_t> state{idle};
    void loading() { state.store(idle); }
    bool arm(uint32_t session) {
        auto expected=idle;
        return state.load()==idle && state.compare_exchange_strong(expected,session);
    }
    bool claim(uint32_t session,const std::array<uint8_t,3>& message) {
        uint64_t expected=session;
        return message==logout && state.compare_exchange_strong(expected,sent);
    }
};
#if defined(CRIMSON_HOST_SAVE)
// Only the dedicated host build includes this channel. The launcher owns
// both auto-reset events and checks the new checkpoint on disk separately.
class HostSave {
    HANDLE request_=nullptr, sent_=nullptr;
    static constexpr uint64_t unloaded=1ull<<32, loading=2ull<<32, pending=4ull<<32;
    std::atomic<uint64_t> state_{unloaded}, expires_{0}, actor_until_{0};

    template<size_t N> static bool setting(const wchar_t* name,const wchar_t (&value)[N]) noexcept {
        wchar_t text[N]{};
        return GetEnvironmentVariableW(name,text,N)==N-1 && std::wstring_view(text)==value;
    }
public:
    ~HostSave() {
        if (request_) CloseHandle(request_);
        if (sent_) CloseHandle(sent_);
    }
    bool connect() {
        wchar_t run[33]{};
        if (request_ || !setting(L"CRIMSON_WORLD_ROLE",L"host") ||
            !setting(L"CRIMSON_MESH",L"3") || !setting(L"CRIMSON_HIDE_HOST",L"1") ||
            !setting(L"CRIMSON_RENDER",L"null") ||
            GetEnvironmentVariableW(L"CRIMSON_STEAM_MOD",nullptr,0) ||
            GetEnvironmentVariableW(L"CRIMSON_WORLD_RUN",run,33)!=32 ||
            std::wstring_view(run).find_first_not_of(L"0123456789abcdef")!=std::wstring_view::npos) return false;
        auto request=std::wstring(L"Local\\CrimsonHost4090-Save-")+run;
        auto sent=std::wstring(L"Local\\CrimsonHost4090-Sent-")+run;
        request_=OpenEventW(SYNCHRONIZE,FALSE,request.c_str());
        if (!request_) return false;
        sent_=OpenEventW(EVENT_MODIFY_STATE,FALSE,sent.c_str());
        if (!sent_) { CloseHandle(request_); request_=nullptr; return false; }
        return true;
    }
    void begin(uint32_t session) noexcept {
        state_.store(loading|session);
        actor_until_.store(0);
    }
    void loaded() noexcept {
        auto state=state_.load();
        if (state&loading) state_.compare_exchange_strong(state, state&~loading);
    }
    // The existing local player reader runs even when no guests are present.
    // Never hold a save request across a lost actor or a world transition.
    void sample(bool valid, uint64_t now) noexcept {
        if (!request_) return;
        const bool requested=WaitForSingleObject(request_,0)==WAIT_OBJECT_0;
        auto state=state_.load();
        if (!valid || state&(loading|unloaded)) {
            actor_until_.store(0);
            if (state&pending) state_.compare_exchange_strong(state,state&~pending);
            return;
        }
        actor_until_.store(now+1000);
        if ((state&pending) && now>expires_.load()) {
            const auto armed=state&~pending;
            if (!state_.compare_exchange_strong(state,armed)) return;
            state=armed;
        }
        if (requested && !(state&pending)) {
            expires_.store(now+3000);
            state_.compare_exchange_strong(state,state|pending);
        }
    }
    // Claim on the game's current local dispatch thread, never the sampler.
    bool claim(uint32_t session,uint64_t now) noexcept {
        uint64_t expected=pending|session;
        return state_.load()==expected && now<=expires_.load() && now<=actor_until_.load() &&
               state_.compare_exchange_strong(expected,session);
    }
    bool acknowledge() const noexcept { return sent_ && SetEvent(sent_); }
};
#endif
struct Policy {
    std::array<bool,65536> blocked{};
    unsigned count{};
    void add(uint16_t op,unsigned kind,std::string_view name) {
        if (mission(kind,name) && !blocked[op]) {
            blocked[op]=true;
            ++count;
        }
    }
};
}
