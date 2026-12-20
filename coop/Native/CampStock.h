#pragma once
#include <array>
#include <cstddef>
#include <cstdint>
#include <mutex>

namespace coop {
#pragma pack(push,1)
struct CampFrame {
    uint64_t epoch{};
    std::array<uint8_t,16> world{};
    int64_t revision{};
    std::array<uint32_t,5> stock{};
    std::array<int64_t,5> donated{};
};
#pragma pack(pop)
static_assert(sizeof(CampFrame)==92 && offsetof(CampFrame,donated)==52);

// Only the five shared counters may cross the local game boundary.
class CampBalances {
    std::mutex gate;
    CampFrame value{};
    uint64_t last{};
public:
    bool receive(const CampFrame& next,uint64_t epoch,uint64_t now) {
        std::lock_guard lock(gate);
        if(!next.epoch){value={};return true;}
        if(next.epoch!=epoch || next.revision<0 || next.world==std::array<uint8_t,16>{})return false;
        for(auto n:next.stock)if(n>100000000)return false;
        for(auto n:next.donated)if(n<0)return false;
        if(value.epoch==epoch && value.world==next.world &&
            (next.revision<value.revision || (next.revision==value.revision &&
                (next.stock!=value.stock || next.donated!=value.donated))))
            return false;
        value=next;last=now;
        return true;
    }
    CampFrame read(uint64_t epoch,uint64_t now) {
        std::lock_guard lock(gate);
        return epoch && epoch==value.epoch && now-last<1500 ? value : CampFrame{};
    }
};
}
