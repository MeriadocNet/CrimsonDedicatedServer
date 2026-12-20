// SPDX-License-Identifier: GPL-3.0-only
#pragma once
#include <array>
#include <atomic>
#include <cstdint>
#include <string_view>

namespace cdmp::exploration {
constexpr bool enabled(std::wstring_view mode, std::wstring_view role) {
    return mode==L"3" && (role==L"guest" || role==L"host");
}
// The game changes message IDs across versions. Resolve only local quest
// requests by type. Leave world events, save/load and all replies intact.
constexpr bool mission(unsigned kind,std::string_view name) {
    return kind==4 && name.ends_with("Req") &&
        (name.find("Quest")!=name.npos || name.find("Mission")!=name.npos);
}
// Only the local Steam guest has a supervised, isolated save directory.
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
