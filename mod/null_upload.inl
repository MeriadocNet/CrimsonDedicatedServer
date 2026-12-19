// 4090 skips both GPU upload consumers on Null. The loader still queues
// buffer copies, waits for their tags and counts staging bytes against
// its memory budget. Run the stock consumers on one CPU thread so their
// own locks, resource releases and reference tracking remain in effect.
constexpr addr kNullFence = 0x62AACE8;
static LONG uploadsReady{};

// Select the game's own high-resolution CPU timer, never alter the
// accumulated world time, timer heap, pause flag, or clock readiness.
bool selectCpuFrameTime(addr device, const char* event) {
    const addr frameTime = image+0x7003CE8;
    LARGE_INTEGER frequency{}, counter{};
    if (!QueryPerformanceFrequency(&frequency) || frequency.QuadPart <= 0 ||
        !QueryPerformanceCounter(&counter) || !writableSetting(frameTime) ||
        at<unsigned char>(frameTime)>1 || at<addr>(image+kDevice)!=device ||
        at<unsigned char>(image+kGraphicsAPI)!=1 || at<unsigned char>(device+0x58)!=1 ||
        at<unsigned char>(device+0x10)!=1) return false;
    const auto old = _InterlockedCompareExchange8(reinterpret_cast<volatile char*>(frameTime),0,1);
    const auto current = at<unsigned char>(frameTime);
    note(event,old,current);
    return current==0;
}

struct NullUpload {
    addr offset, table, consumer, countOffset;
    const char* receipt;
    addr queue{}, command{};
    bool recorded{};
    u32 batches{}, pending{};

    bool pump(addr device) {
        if (at<addr>(device+offset)!=queue || at<addr>(queue)!=image+table ||
            at<addr>(queue+0x10)!=device) return false;
        const u32 count = at<u32>(queue+countOffset);
        pending = count;
        if (!count || count > at<u32>(queue+countOffset+4)) return true;
        const addr fence = at<addr>(queue+0x70);
        if (!fence || at<addr>(fence) != image+kNullFence) return false;
        using Acquire = addr (*)(addr, unsigned char, u32, u32*);
        using Begin = void (*)(addr, addr, u32, bool, u32, u32);
        using Consume = bool (*)(addr, addr);
        using End = void (*)(addr);
        if (!command) {
            u32 thread = ~0u;
            command = reinterpret_cast<Acquire>(image+0x3DC36F0)(device, 2, ~0u, &thread);
        }
        if (!command || at<unsigned char>(command+0x10)!=1) return false;
        const addr methods = at<addr>(command);
        const auto next = at<addr>(fence+0x18);
        reinterpret_cast<Begin>(at<addr>(methods+0x60))(command, image+0x62B5250, ~0u, true, ~0u, ~0u);
        const bool consumed = reinterpret_cast<Consume>(image+consumer)(queue,command);
        reinterpret_cast<End>(at<addr>(methods+0x68))(command);
        // No GPU work is submitted. Complete only a batch the engine
        // actually consumed and tagged with this queue's own fence.
        if (consumed && next && at<addr>(fence+0x18) == next+1) {
            ++batches;
            InterlockedExchange64(reinterpret_cast<volatile LONG64*>(fence+0x20), next);
            InterlockedExchange64(reinterpret_cast<volatile LONG64*>(fence+0x28), next);
            if (!recorded) note(receipt, count, at<u32>(queue+countOffset));
            recorded = true;
        }
        return true;
    }
};

static NullUpload uploads[] = {
    {0x510, 0x61256C8, 0x3351E20, 0x120, "null_upload_batch"},
    {0x508, 0x61256E0, 0x334FD70, 0xf8, "null_staging_batch"},
};

bool enableNullUploads(addr device) {
    for (auto& upload : uploads) {
        upload.queue = at<addr>(device+upload.offset);
        if (!upload.queue || at<addr>(upload.queue)!=image+upload.table ||
            at<addr>(upload.queue+0x10)!=device) return false;
    }
    // Without the render thread's pool startup, tiny staging requests
    // each consume an entire 8 MiB block. Reuse the PC pool initializer
    // and keep the engine's existing staging budget unchanged.
    const auto pool = at<addr>(device+0x208);
    if (!pool || at<addr>(pool)!=device || at<unsigned char>(device+0xd9)!=1 ||
        !writableData(pool+0x18c)) return false;
    if (!at<unsigned char>(pool+8)) {
        if (at<u32>(pool+0xcc)!=40 || at<u32>(pool+0x18c)!=20 ||
            at<u32>(pool+0x58) || at<u32>(pool+0x118)) return false;
        using Start = void (*)(addr);
        reinterpret_cast<Start>(image+0x30D5E10)(pool);
    }
    note("null_staging_pool", at<unsigned char>(pool+8), at<u32>(image+0x7047248));
    // No rendered frame writes a delta to the graphics device. Select
    // the engine's own QueryPerformanceCounter branch in the CPU update.
    if (at<addr>(image+0x7014080)==0 || at<addr>(image+kDevice)!=device ||
        at<addr>(device)!=reinterpret_cast<addr>(drawInterface.methods)) return false;
    if (!selectCpuFrameTime(device,"null_frame_time")) return false;
    null_title::start(device);
    InterlockedExchange(&uploadsReady, 1);
    return true;
}

// Per-frame copies hold a separate pair of references. With no rendered
// frame there is no destination for these uploads. Transfer ownership under
// the same lock as the producer, then run the engine's vector destructor
// outside the lock, as each element owns the source and destination.
struct FrameCopies {
    addr items;
    u32 count, capacity;
};
static_assert(sizeof(FrameCopies)==16);
void retireNullFrames(addr device) {
    static bool recorded{};
    unsigned retired{};
    for (unsigned frame=0; frame<2; ++frame) {
        const addr groups = at<addr>(device+0x7a0+frame*8);
        if (!groups || !writableData(groups) || !writableData(groups+5*0x60-1)) continue;
        for (unsigned group=0; group<5; ++group) {
            const addr lock = groups+group*0x60;
            const addr methods = at<addr>(lock);
            if (methods!=image+0x5D0E568 || !at<u32>(lock+0x58)) continue;
            using Guard = void (*)(addr);
            using Drop = void (*)(FrameCopies*);
            FrameCopies batch{};
            reinterpret_cast<Guard>(at<addr>(methods+8))(lock);
            auto* pending = reinterpret_cast<FrameCopies*>(lock+0x50);
            if (pending->items && pending->count && pending->count<=pending->capacity) {
                batch = *pending;
                *pending = {};
            }
            reinterpret_cast<Guard>(at<addr>(methods+0x10))(lock);
            if (batch.items) {
                retired += batch.count;
                reinterpret_cast<Drop>(image+0x383D9D0)(&batch);
            }
        }
    }
    if (!recorded && retired) {
        note("null_frame_retired",retired, static_cast<u32>(at<addr>(image+0x6FC1B38)>>20));
        recorded=true;
    }
}

#include "null_title.inl"
void observeShaderPool(bool report);
static void finishSceneReaders();
void serviceNullUploads(addr device) {
    struct Finish { ~Finish() { finishSceneReaders(); } } finish;
    while (!InterlockedCompareExchange(&uploadsReady,0,0)) {
        if (GetTickCount64()-begin>60000 || at<addr>(image+kDevice)!=device) {
            note("null_upload_start_failed", GetTickCount64()-begin>60000, at<addr>(image+kDevice)!=device);
            return;
        }
        Sleep(10);
    }
    auto sampleAt = GetTickCount64()+5000;
    unsigned interval=5000;
    while (at<addr>(image+kDevice)==device &&
           at<addr>(device)==reinterpret_cast<addr>(drawInterface.methods) &&
           at<unsigned char>(device+0x10)==1 && at<unsigned char>(device+0x58)==1) {
        for (auto& upload : uploads) {
            if (!upload.pump(device)) {
                note("null_upload_stopped",static_cast<u32>(upload.offset));
                return;
            }
        }
        retireNullFrames(device);
        // Progress of the real queue consumers, independent of the
        // game's scaled clock. Only counts. No addresses or resource data.
        const auto now=GetTickCount64();
        observeShaderPool(now>=sampleAt);
        if (now >= sampleAt) {
            null_title::report();
            note("null_batches", uploads[0].batches, uploads[1].batches);
            note("null_pending", uploads[0].pending, uploads[1].pending);
            interval = interval < 30000 ? interval*2 : 60000;
            sampleAt = now+interval;
        }
        Sleep(10);
    }
    note("null_upload_loop_end",uploads[0].batches,uploads[1].batches);
}
