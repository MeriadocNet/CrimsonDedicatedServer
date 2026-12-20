#include "TitleJoin.h"
#include <cstdio>
#include <thread>
#include <cstdlib>

namespace {
using namespace coop;
#define CHECK(x) do { if (!(x)) { std::fprintf(stderr,"Join check failed at %d\n",__LINE__); std::exit(1); } } while(0)

void Flow(JoinMode mode) {
    const auto manual=mode==JoinMode::New ? Entry::ManualNew : Entry::ManualContinue;
    const MenuSelection target{11,23}, changedButton{11,24}, changedView{12,23};
    EntryFlow f;
    CHECK(!f.request(10) && !f.claim(11,target));
    f.configure(mode);
    CHECK(f.phase==Entry::Ready && !f.claim(50,target));
    f.menu(60); // Quiet panel launch before admission.
    CHECK(f.request(100) && !f.request(101));
    CHECK(f.deadline==6100 && !f.observe(101,target));
    CHECK(!f.claim(450,target) && f.claim(451,target) && !f.claim(452,target));
    f.update(1250,false,false);
    CHECK(f.phase==Entry::Requested);
    f.checkRequested(6100,target);
    CHECK(f.phase==Entry::Requested); // UI thread is still inside the click.
    f.returned=true;
    f.checkRequested(6101,{});
    f.checkRequested(6102,changedButton);
    f.checkRequested(6103,changedView);
    CHECK(f.phase==Entry::Requested);
    auto ignored=f;
    ignored.checkRequested(6104,target);
    CHECK(ignored.phase==manual && !ignored.claim(6105,target) && !ignored.request(6106));
    f.update(6500,true,false);
    f.update(207000,true,false);
    CHECK(f.phase==Entry::Loading && !f.request(207001));
    f.update(207020,true,true);
    CHECK(f.phase==Entry::Playing && !f.request(207100));
    f.update(208000,false,false);
    CHECK(f.phase==Entry::Playing);
    EntryFlow waiting;
    waiting.configure(mode);
    CHECK(waiting.request(1));
    waiting.update(20000,false,false);
    CHECK(waiting.phase==Entry::Waiting);
    waiting.update(20001,false,false);
    CHECK(waiting.phase==manual && !waiting.claim(20001,target));
    CHECK(!waiting.request(21000));
    waiting.update(23000,true,true);
    CHECK(waiting.phase==Entry::Playing);
    EntryFlow slow;
    slow.configure(mode);
    CHECK(slow.request(100));
    CHECK(!slow.observe(19000,target) && slow.deadline==20100);
    auto before=slow;
    CHECK(before.claim(20099,target));
    CHECK(!slow.claim(20100,target) && slow.phase==manual);
    EntryFlow recognized;
    recognized.configure(mode);
    CHECK(recognized.request(100));
    recognized.menu(3500);
    recognized.menu(7800);
    CHECK(recognized.deadline==9500);
    auto timeout=recognized;
    timeout.update(9500,false,false); // No WM_TIMER callback at all.
    CHECK(timeout.phase==manual && !timeout.claim(9501,target));
    CHECK(!recognized.observe(7950,target) && !recognized.claim(8300,changedButton));
    CHECK(!recognized.claim(8650,changedView));
    recognized.resetFocus();
    CHECK(!recognized.claim(9000,changedView) && !recognized.claim(9349,changedView));
    auto closed=recognized;
    closed.disconnect();
    CHECK(closed.phase==manual && !closed.claim(9350,changedView) && !closed.request(9350));
    CHECK(!recognized.claim(9500,changedView) && recognized.phase==manual);
    EntryFlow entered;
    entered.configure(mode);
    entered.update(1,true,false);
    CHECK(!entered.request(2) && !entered.claim(3,target));
}

DWORD dispatched{};
void CALLBACK OnWindow(HWND window,UINT,UINT_PTR id,DWORD) {
    KillTimer(window,id);
    dispatched=GetCurrentThreadId();
}
// Exercise the worker -> UI thread handoff against our own message-only
// window. No game, user keyboard events, desktop interaction or network.
void CheckDispatch() {
    const auto window=CreateWindowExW(0,L"STATIC",L"",0,0,0,0,0,HWND_MESSAGE,nullptr,nullptr,nullptr);
    CHECK(window);
    std::thread worker([window] { CHECK(SetTimer(window,42,30,OnWindow)!=0); });
    worker.join();
    const auto until=GetTickCount64()+2000;
    while (!dispatched && GetTickCount64()<until) {
        MSG msg{};
        if (PeekMessageW(&msg,window,0,0,PM_REMOVE)) DispatchMessageW(&msg);
        else Sleep(5);
    }
    CHECK(dispatched==GetCurrentThreadId());
    DestroyWindow(window);
}
}

int main() {
    Flow(JoinMode::New);
    Flow(JoinMode::Continue);
    CHECK(InvokeContinue([](uintptr_t ctx,uint32_t* rc){*rc=ctx==42 ? 0 : 1; return rc;},42));
    CHECK(!InvokeContinue([](uintptr_t,uint32_t* rc){*rc=5;return rc;},42));
    CHECK(!InvokeContinue([](uintptr_t,uint32_t* rc){return rc;},42));
    CHECK(!InvokeContinue(nullptr,42));
    CheckDispatch();
    std::puts("Title join one-shot, timeout, manual entry and UI dispatch passed");
}
