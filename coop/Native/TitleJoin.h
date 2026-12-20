#pragma once
#include <cstdint>
#include <windows.h>

namespace coop {
// The panel can ask to enter, but never chooses which game, button, profile
// or slot to open. The launcher's verified isolated profile determines that.
enum class JoinMode : uint8_t { Off, New, Continue };
enum class Entry : uint8_t { Off, Ready, Waiting, Requested, Loading, ManualNew, ManualContinue, Failed, Playing };

struct MenuSelection {
    uintptr_t view{}, target{};
    bool operator==(const MenuSelection&) const = default;
};

// Continue uses the native load action. New is the independent blank-save flow.
using ContinueAction = uint32_t* (*)(uintptr_t,uint32_t*);
inline bool InvokeContinue(ContinueAction action,uintptr_t context) noexcept {
    if (!action || !context) return false;
    uint32_t result=UINT32_MAX;
    auto returned=action(context,&result);
    return returned==&result && result==0;
}

struct EntryFlow {
    static constexpr uint64_t StartupMs=20000, MenuMs=6000, StableMs=350;
    JoinMode mode{};
    Entry phase{};
    uint64_t deadline{}, observed{};
    bool released{}, menuKnown{}, returned{};
    MenuSelection stable{}, selected{};
    void configure(JoinMode requestedMode) {
        mode = requestedMode;
        phase = mode == JoinMode::Off ? Entry::Off : Entry::Ready;
    }
    bool request(uint64_t now) {
        if (phase != Entry::Ready || mode == JoinMode::Off) return false;
        phase = Entry::Waiting;
        deadline = now + (menuKnown ? MenuMs : StartupMs);
        return true;
    }
    // The quiet Steam panel already saw the title before the server replied.
    // An F8 panel may be opened earlier. Never extend its original deadline.
    void menu(uint64_t now) {
        if (phase == Entry::Ready) menuKnown=true;
        if (phase == Entry::Waiting && !menuKnown) {
            menuKnown=true;
            if (now + MenuMs < deadline) deadline=now + MenuMs;
        }
    }
    void resetFocus() { stable={}; }
    void manual() {
        phase = mode == JoinMode::New ? Entry::ManualNew : Entry::ManualContinue;
        resetFocus();
    }
    void disconnect() {
        if (phase == Entry::Waiting) manual();
        resetFocus();
    }
    bool waiting(uint64_t now) {
        if (phase == Entry::Waiting && now >= deadline) manual();
        return phase == Entry::Waiting;
    }
    bool observe(uint64_t now, MenuSelection current) {
        if (!waiting(now)) return false;
        if (!current.view || !current.target) { resetFocus(); return false; }
        menu(now);
        if (stable != current) { stable=current; observed=now; return false; }
        return now - observed >= StableMs;
    }
    void update(uint64_t now, bool inWorld, bool positioned) {
        if (phase == Entry::Off || phase == Entry::Failed || phase == Entry::Playing) return;
        if (inWorld) phase = positioned ? Entry::Playing : Entry::Loading;
        else waiting(now);
    }
    bool claim(uint64_t now, MenuSelection current) {
        if (!observe(now,current)) return false;
        selected=current;
        phase = Entry::Requested;
        return true;
    }
    // A native request may have opened a prompt. Never infer loading or invite a
    // second selection from a time interval alone.
    void checkRequested(uint64_t now, MenuSelection current) {
        if (phase == Entry::Requested && returned && now >= deadline && current == selected) manual();
    }
};

// Called from the ASI worker. No work is scheduled in an ordinary Steam,
// solo, server or unsupported-build process.
void PrepareEntry(unsigned build) noexcept;
// Enabled only for the one supervised blank-slot test, before gameplay.
void SetBlankSlotTrial() noexcept;
// Installed only after the Steam panel's one-use permission has been consumed.
// The callback checks the active receipt and the staged save before selection.
using SteamSlotCheck = bool (*)(JoinMode);
void SetSteamSlotCheck(SteamSlotCheck check) noexcept;
bool EntryMenuReady(HWND game) noexcept;
void DisconnectEntry() noexcept;
uint8_t UpdateEntry(HWND game, bool inWorld, bool positioned, bool request, HANDLE panel=nullptr) noexcept;
}
