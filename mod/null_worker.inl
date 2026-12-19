// 4090 ASI, included inside render.cpp's private namespace.
// The renderer hands out one slot per compiler thread. A worker must exist
// even on a device which consumes no root signature or GPU bytecode.
constexpr addr kShaderSystem = 0x6FC35E0;
constexpr addr kCompiler = 0x6FC3550;
constexpr addr kAssignedThreads = 0x6FC3558;
constexpr addr kDevelopmentAssets = 0x706BAC8;
constexpr unsigned kWorkerCount = 128;
LONG rootRequests{}, resourceRequests{}, releasedWorkers{};
LONG poolPublished{}, rootsLoaded{};
LONG readerCalls{}, batchState{};
LONG nullResourceReaders{}, nullCompilerInterfaces{};
LONG resourceReadTrue{}, resourceReadFalse{};
static LONG sceneRequests{}, sceneErrors{}, sceneRetired{};
static LONG sceneRootReads{}, sceneResourceReads{};
enum ScenePhase : LONG { sceneOff, scenePreparing, sceneStaged, scenePublishing, scenePublished, sceneFailed };
enum SceneFailure : unsigned {
    sceneOK=0, sceneUnavailable=1, scenePreparationFailed=2, sceneNoUploads=3,
    sceneTimeout=4, scenePoolChanged=5, sceneAssignmentChanged=6,
    sceneTargetChanged=7, sceneSlotConflict=8, sceneFault=9
};
static LONG scenePhase{};
static ScenePhase sceneState() {
    return static_cast<ScenePhase>(InterlockedCompareExchange(&scenePhase,0,0));
}
static void reportSceneReads() {
    note("scene_reader_reads",InterlockedCompareExchange(&sceneRootReads,0,0),
         InterlockedCompareExchange(&sceneResourceReads,0,0));
}
static void stageSceneReaders(addr context);
static void failSceneReaders(SceneFailure reason);

// Keep Null selected for every other subsystem. Only the shader loader
// and worker context borrow the options view during this batch.
alignas(16) unsigned char shaderOptions[0x918]{};
addr loaderRef{}, workerSettings{}, realDevice{};
void restoreShaderOptions() {
    if (workerSettings) {
        const auto previous = InterlockedCompareExchangePointer(
            reinterpret_cast<void* volatile*>(workerSettings),
            reinterpret_cast<void*>(realDevice), shaderOptions);
        note("worker_restored", previous == shaderOptions, at<unsigned char>(realDevice+0x10));
        workerSettings = 0;
    }
    if (!loaderRef) return;
    const auto previous = InterlockedCompareExchangePointer(
        reinterpret_cast<void* volatile*>(loaderRef),
        reinterpret_cast<void*>(realDevice), shaderOptions);
    note("cache_restored", previous == shaderOptions, at<unsigned char>(realDevice+0x10));
    loaderRef = 0;
}
void inspectCache(addr context, bool initial) {
    const addr settings = at<addr>(context+8);
    if (!settings) return;
    const unsigned cacheOnly = at<unsigned char>(settings+0x10);
    const unsigned skip = at<unsigned char>(settings+0x26);
    note(initial ? "cache_initial" : "cache_loading", cacheOnly, skip);
    if (!loaderRef && cacheOnly == 1 && skip == 0 && writableData(settings+sizeof shaderOptions-1) &&
        settings == at<addr>(image+kDevice) && at<addr>(settings) == image+0x62AADC8 &&
        at<unsigned char>(settings+0x58) == 1) {
        const addr provider = at<addr>(context+0x10);
        if (!provider || at<addr>(provider+8) != settings) return;
        const addr loader = at<addr>(provider+0x30);
        const addr batch = at<addr>(provider+0x38);
        if (!loader || !batch || !writableData(loader) || (loader & 7) ||
            at<addr>(batch) != loader || at<addr>(loader+0x10) != batch ||
            at<addr>(loader+0x18) != context || at<addr>(loader) != settings) {
            note("shader_loader_unavailable", loader != 0, batch != 0);
            return;
        }
        std::memcpy(shaderOptions, reinterpret_cast<const void*>(settings), sizeof shaderOptions);
        shaderOptions[0x10] = 0;
        const auto previous = InterlockedCompareExchangePointer(
            reinterpret_cast<void* volatile*>(loader), shaderOptions, reinterpret_cast<void*>(settings));
        if (reinterpret_cast<addr>(previous) == settings) {
            realDevice = settings;
            loaderRef = loader;
            if (writableData(context+8) && InterlockedCompareExchangePointer(
                reinterpret_cast<void* volatile*>(context+8), shaderOptions, previous) == previous)
                workerSettings = context+8;
            if (!workerSettings) restoreShaderOptions();
        }
        note("shader_loader_view", loaderRef != 0, at<unsigned char>(settings+0x10));
    }
}




// Record CPU binding availability before the UI builds its index.
void countPasses() {
    const addr system = at<addr>(image+kShaderSystem);
    if (!system || at<addr>(system) != image+0x62F1DE0 ||
        at<unsigned char>(image+0x70C774F)) return;
    const addr items = at<addr>(system+0x118);
    const u32 count = at<u32>(system+0x104);
    note("render_passes", count, at<u32>(system+0x184));
    if (!items || !count || count > 4096 || !writableData(items)) return;
    unsigned attached{}, passes{}, checked{}, invalid{};
    for (u32 i=0; i<count; ++i) {
        const auto pair = at<addr>(items+i*sizeof(addr));
        if (!pair) continue;
        const auto pass = at<addr>(pair+8);
        if (!pass || at<u32>(pair+4) != at<u32>(pass)) continue;
        const auto data = at<addr>(pass+0x48);
        const auto size = at<u32>(pass+0x50);
        if (!data || !size || size>65536) continue;
        passes += size;
        for (u32 j=0; j<size; ++j) {
            const auto entry = data+0xe0*j;
            attached += at<addr>(entry+0x40) != 0;
            const auto set = at<addr>(entry+0x38);
            if (!set) continue;
            const auto keys = at<addr>(set+0x10);
            if (!keys) continue;
            const auto key = at<u32>(keys+0x4c);
            ++checked;
            if (key != 0xffffffff && key >= at<u32>(set+0x20)) ++invalid;
        }
    }
    note("pass_objects", attached, passes);
    note("permutation_cache", invalid, checked);

}

// MSVC x64 interface. The stock resource reader also accesses the path and
// owning context directly. Do not supply a dummy GPU resource or replace an
// existing device, method table or thread entry. Each slot owns one worker.
class alignas(16) NullShaderWorker final {
    addr reserved[3]{};
    addr resourcePath = image + 0x6ED23D8; // engine's shared empty string
    addr context;
    addr cpuReader{};
    enum Role : addr { bootstrap, secondary, discarded };
    Role scene{};
    // Read the shipped PC metadata via the toolchain's blob reader. This
    // creates a CPU compiler utility, not a graphics device or swap chain.
    addr reader() {
        if (!cpuReader && at<unsigned char>(image+kShaderTarget+1) == 2) {
            using Make = addr (*)(addr);
            cpuReader = reinterpret_cast<Make>(image+0x3BFA700)(context);
        }
        return cpuReader && at<addr>(cpuReader) == image+0x6260448 ? cpuReader : 0;
    }
public:
    explicit NullShaderWorker(addr owner,bool later=false) noexcept
        : context(owner),scene(later ? secondary : bootstrap) {}
    bool discardPrepared() {
        // prepareReader can reject an unexpected reader type. Do not dispatch
        // its destructor through a table we could not validate.
        const bool known=!cpuReader || at<addr>(cpuReader)==image+0x6260448;
        if (!known) cpuReader=0;
        scene=discarded;
        delete this;
        return known;
    }
    void recordSceneCall() const {
        if (InterlockedIncrement(&sceneRequests)==1) note("scene_reader_calls",1,sceneErrors);
    }
    bool prepareReader() { return reader() && at<addr>(cpuReader+0x30); }
    virtual ~NullShaderWorker() {
        if (cpuReader) {
            using Free = void (*)(addr, unsigned);
            reinterpret_cast<Free>(at<addr>(at<addr>(cpuReader)))(cpuReader, 1);
        }
        if (resourcePath && resourcePath != image+0x6ED23D8) {
            using Drop = void (*)(addr*);
            reinterpret_cast<Drop>(image+0x3F8FF0)(&resourcePath);
        }
        if (scene==discarded) return; // Never transferred to the engine.
        if (scene) {
            if (InterlockedIncrement(&sceneRetired)==kWorkerCount) {
                note("scene_reader_calls",sceneRequests,sceneErrors);
                reportSceneReads();
                note("scene_reader_retired",kWorkerCount,kWorkerCount);
            }
            return;
        }
        if (InterlockedIncrement(&releasedWorkers) == kWorkerCount) {
            if (poolPublished && rootsLoaded && rootsLoaded==rootRequests && resourceRequests &&
                !nullResourceReaders && !nullCompilerInterfaces && !resourceReadFalse &&
                !at<unsigned char>(image+kDevelopmentAssets)) stageSceneReaders(context);
            restoreShaderOptions();

            const bool skipped = poolPublished && !at<unsigned char>(image+kDevelopmentAssets) &&
                matchNullTarget(at<addr>(image+kDevice));
            note("shader_workers_released", rootRequests, resourceRequests);
            note("shader_roots_loaded", rootsLoaded, rootRequests);
            note("shader_readers", readerCalls, resourceRequests);
            // Each pair reports the exceptional result and that method's own total.
            note("shader_reader_null", nullResourceReaders, resourceRequests);
            note("shader_interface_null", nullCompilerInterfaces, readerCalls);
            note("shader_read_false", resourceReadFalse, resourceReadTrue + resourceReadFalse);
            bool uploadsEnabled=false;
            if (skipped && rootsLoaded && rootsLoaded == rootRequests && resourceRequests) {
                countPasses();
                uploadsEnabled=enableNullUploads(realDevice);
                note("null_upload_adapter", uploadsEnabled, 1);
            }
            if (!uploadsEnabled && sceneState()==sceneStaged) failSceneReaders(sceneNoUploads);
            note(skipped ? "pipeline_target" : "pipeline_unavailable",
                 at<unsigned char>(image+kShaderTarget+1), at<unsigned char>(image+kShaderTarget+2));
        }
    }
    virtual void* rootSignature(const void* key, unsigned char stage, unsigned char kind) {
        if (scene) recordSceneCall();
        InterlockedIncrement(&rootRequests);
        if (!InterlockedCompareExchange(&batchState, 1, 0)) {
            if (!loaderRef) inspectCache(context, false);
            InterlockedExchange(&batchState, 2);
            note("packed_assets", !at<unsigned char>(image+kDevelopmentAssets), 0);
            note("shader_root_request", 1, at<u32>(image+kAssignedThreads));
        } else while (InterlockedCompareExchange(&batchState, 2, 2) == 1) SwitchToThread();
        const addr tool = reader();
        if (!tool || !at<addr>(tool+0x30)) {
            if (scene) InterlockedIncrement(&sceneErrors);
            return nullptr;
        }
        using Read = void* (*)(addr, const void*, unsigned char, unsigned char);
        auto result = reinterpret_cast<Read>(image+0x3B1C9B0)(tool, key, stage, kind);
        if (result) {
            InterlockedIncrement(&rootsLoaded);
            if (scene && InterlockedIncrement(&sceneRootReads)==1) reportSceneReads();
        }
        else if (scene) InterlockedIncrement(&sceneErrors);
        return result;
    }
    virtual bool readResource(void* job, void* result) {
        if (scene) recordSceneCall();
        using Read = bool (*)(void*, void*, void*);
        const bool ok = reinterpret_cast<Read>(image+0x3BFA8C0)(this, job, result);
        InterlockedIncrement(ok ? &resourceReadTrue : &resourceReadFalse);
        if (scene && ok && InterlockedIncrement(&sceneResourceReads)==1) reportSceneReads();
        if (scene && !ok) InterlockedIncrement(&sceneErrors);
        return ok;
    }
    virtual void* resourceReader() {
        if (scene) recordSceneCall();
        // The CPU data reader owns the resource metadata and its destructor.
        if (InterlockedIncrement(&resourceRequests) == 1)
            note("shader_resource_request", 1, at<u32>(image+kAssignedThreads));
        using Make = void* (*)(void*);
        void* resource = reinterpret_cast<Make>(image+0x3B1CDA0)(this);
        if (!resource) InterlockedIncrement(&nullResourceReaders);
        if (!resource && scene) InterlockedIncrement(&sceneErrors);
        return resource;
    }
    virtual void** getCompilerInterface(void** out) {
        if (scene) recordSceneCall();
        InterlockedIncrement(&readerCalls);
        const addr tool = reader();
        *out = tool ? reinterpret_cast<void*>(at<addr>(tool+0x30)) : nullptr;
        if (!*out) InterlockedIncrement(&nullCompilerInterfaces);
        if (!*out && scene) InterlockedIncrement(&sceneErrors);
        return out;
    }
    virtual void finishResource(void*, void*) noexcept {
        if (scene) recordSceneCall();
    }
    bool layoutOK() const {
        return reinterpret_cast<addr>(&resourcePath) == reinterpret_cast<addr>(this)+0x20 &&
               reinterpret_cast<addr>(&context) == reinterpret_cast<addr>(this)+0x28;
    }
};
static_assert(sizeof(NullShaderWorker) == 0x40);

struct WorkerPool {
    addr context;
    addr slots;
};

WorkerPool shaderPool() {
    const addr system = at<addr>(image+kShaderSystem);
    if (!system || at<addr>(system) != image+0x62F1DE0) return {};
    const addr table = at<addr>(system+0x30);
    if (!table || at<addr>(table) != system) return {};
    const addr provider = at<addr>(table+8);
    if (!provider) return {};
    const addr owner = at<addr>(provider+0x20);
    if (!owner || at<addr>(owner) != image+0x6284B00) return {};
    const addr ctx = at<addr>(owner+0x1B0);
    if (!ctx || at<addr>(ctx) != image+0x62603F8 ||
        at<addr>(ctx+8) != at<addr>(owner+0x188) ||
        at<addr>(ctx+0x10) != at<addr>(owner+0x180) ||
        at<addr>(ctx+0x18) != at<addr>(owner+0x190) ||
        at<u32>(ctx+0x30) != kWorkerCount || at<u32>(ctx+0x34) != kWorkerCount)
        return {};
    const addr slots = at<addr>(ctx+0x28);
    if (!slots || (slots & 7) || !writableData(slots) ||
        !writableData(slots+sizeof(addr)*kWorkerCount-1)) return {};
    return {ctx, slots};
}

// Optional second batch. Build independent CPU readers during the only
// supported metadata phase. Never recycle destroyed workers or switch the
// pipeline target back during a live scene.
static NullShaderWorker* prepared[kWorkerCount]{};
static WorkerPool staged{};
static u32 stagedAssignment{};
static ULONGLONG stagedAt{};
static unsigned handedOff{};

// The bootstrap thread owns the batch until the upload service starts.
// Thereafter the service thread is its sole publisher. Never undo a CAS:
// the engine may already have used or destroyed a transferred worker.
static void failSceneReaders(SceneFailure reason) {
    const auto phase=sceneState();
    if (phase==sceneOff || phase==sceneFailed ||
        InterlockedCompareExchange(&scenePhase,sceneFailed,phase)!=phase) return;
    note("scene_readers_failed",reason,handedOff);
    if (phase==scenePublishing) note("scene_readers_published",handedOff,kWorkerCount);
    unsigned cleanupFaults=0, attempts=0;
    for (unsigned i=handedOff;i<kWorkerCount;++i) {
        auto* owned=prepared[i];
        prepared[i]=nullptr;
        if (!owned) continue;
        ++attempts;
        __try { if (!owned->discardPrepared()) ++cleanupFaults; }
        __except(EXCEPTION_EXECUTE_HANDLER) { ++cleanupFaults; } // No second destruction attempt.
    }
    if (cleanupFaults) note("scene_reader_cleanup_failed",cleanupFaults,attempts);
    if (handedOff) {
        note("scene_reader_calls",sceneRequests,sceneErrors);
        reportSceneReads();
        note("scene_reader_retired",sceneRetired,kWorkerCount);
    }
}

static void finishSceneReaders() {
    if (sceneState()==sceneStaged) failSceneReaders(sceneNoUploads);
    if (sceneState()==scenePublished) {
        note("scene_reader_calls",sceneRequests,sceneErrors);
        reportSceneReads();
        note("scene_reader_retired",sceneRetired,kWorkerCount);
    }
}

static SceneFailure prepareSceneReaders(addr context) {
    if (!realDevice || !workerSettings || workerSettings!=context+8 ||
        at<addr>(context+8)!=reinterpret_cast<addr>(shaderOptions) ||
        at<addr>(image+kDevice)!=realDevice || at<unsigned char>(realDevice+0x10)!=1 ||
        at<unsigned char>(realDevice+0x58)!=1 || at<unsigned char>(image+kShaderTarget+1)!=2 ||
        at<u32>(context+0x30)!=kWorkerCount || at<u32>(context+0x34)!=kWorkerCount) {
        note("scene_readers_unavailable");
        return sceneUnavailable;
    }
    staged={context,at<addr>(context+0x28)};
    if (!staged.slots || (staged.slots&7) || !writableData(staged.slots) ||
        !writableData(staged.slots+kWorkerCount*sizeof(addr)-1)) return sceneUnavailable;
    stagedAssignment=at<u32>(image+kAssignedThreads);
    unsigned made=0;
    for (auto& worker:prepared) {
        worker=new(std::nothrow) NullShaderWorker(context,true);
        if (!worker || !worker->layoutOK() || !worker->prepareReader()) break;
        ++made;
    }
    note("scene_readers_prepared",made,kWorkerCount);
    if (made!=kWorkerCount) return scenePreparationFailed;
    if (at<addr>(context+0x28)!=staged.slots) return scenePoolChanged;
    if (at<u32>(image+kAssignedThreads)!=stagedAssignment) return sceneAssignmentChanged;
    stagedAt=GetTickCount64();
    return sceneOK;
}

static void stageSceneReaders(addr context) {
    wchar_t value[2]{};
    if (GetEnvironmentVariableW(L"CRIMSON_NULL_SCENE_READERS",value,2)!=1 || value[0]!=L'1' ||
        !GetEnvironmentVariableW(L"CRIMSON_NULL_PROJECT_EXE",nullptr,0) ||
        InterlockedCompareExchange(&scenePhase,scenePreparing,sceneOff)!=sceneOff) return;
    note("scene_readers_requested",kWorkerCount,0);
    SceneFailure failure=sceneOK;
    __try { failure=prepareSceneReaders(context); }
    __except(EXCEPTION_EXECUTE_HANDLER) { failure=sceneFault; }
    if (failure!=sceneOK) failSceneReaders(failure);
    else InterlockedExchange(&scenePhase,sceneStaged);
}

static SceneFailure checkScenePool(const WorkerPool& pool,u32 assigned,ScenePhase phase) {
    if (phase!=sceneStaged && phase!=scenePublishing && phase!=scenePublished) return sceneOK;
    if (phase!=scenePublished && GetTickCount64()-stagedAt>=10000) return sceneTimeout;
    if (assigned!=stagedAssignment) return sceneAssignmentChanged;
    if (pool.context!=staged.context || pool.slots!=staged.slots) return scenePoolChanged;
    if (phase==scenePublishing &&
        (at<addr>(image+kDevice)!=realDevice || at<unsigned char>(realDevice+0x58)!=1 ||
         at<unsigned char>(realDevice+0x10)!=1 || at<unsigned char>(image+kShaderTarget+1)!=1 ||
         at<unsigned char>(image+kShaderTarget+2)!=1 || at<addr>(pool.context+8)!=realDevice ||
         at<unsigned char>(image+0x6FC1971) || at<unsigned char>(image+kDevelopmentAssets)))
        return sceneTargetChanged;
    return sceneOK;
}

static SceneFailure publishSceneReaders() {
    if (InterlockedCompareExchange(&scenePhase,scenePublishing,sceneStaged)!=sceneStaged) return sceneOK;
    for (unsigned i=0;i<kWorkerCount;++i)
        if (at<addr>(staged.slots+i*sizeof(addr))) return sceneSlotConflict;
    // Validate the whole ownership chain before each transfer and after the last.
    for (;;) {
        const auto failure=checkScenePool(shaderPool(),at<u32>(image+kAssignedThreads),scenePublishing);
        if (failure!=sceneOK) return failure;
        if (handedOff==kWorkerCount) break;
        auto slot=reinterpret_cast<void* volatile*>(staged.slots+handedOff*sizeof(addr));
        if (InterlockedCompareExchangePointer(slot,prepared[handedOff],nullptr)!=nullptr)
            return sceneSlotConflict;
        prepared[handedOff]=nullptr;
        ++handedOff;
    }
    InterlockedExchange(&scenePhase,scenePublished);
    note("scene_readers_published",handedOff,kWorkerCount);
    reportSceneReads();
    return sceneOK;
}

// The engine destroys every bootstrap worker. Look for any subsequent
// compiler activity without retaining a pointer to a released worker.
void observeShaderPool(bool report) {
    static unsigned samples{}, compilerSeen{}, reallocated{}, changed{};
    static unsigned stable{}, unstable{}, lastNonempty{}, peakNonempty{};
    static unsigned contexts{}, arrays{}, assignmentEdges{}, occupancyEdges{};
    static WorkerPool previous{};
    static bool previousMask[kWorkerCount]{}, adjacent{}, faultReported{};
    static u32 firstThreads{}, lastThreads{};
    static unsigned emptyStreak{};
    static ULONGLONG next{};
    const auto now=GetTickCount64();
    if (now<next && !report) return;
    next=now+100;
    const auto assigned=at<u32>(image+kAssignedThreads);
    if (!samples) firstThreads=assigned;
    else if (assigned!=lastThreads) ++assignmentEdges;
    lastThreads=assigned;
    ++samples;
    if (at<addr>(image+kCompiler)) ++compilerSeen;
    if (assigned!=firstThreads) ++changed;
    bool accepted=false;
    SceneFailure failure=sceneOK;
    __try {
        const auto pool=shaderPool();
        const auto phase=sceneState();
        failure=checkScenePool(pool,assigned,phase);
        if (pool.slots) {
            ++reallocated;
            // Read the array itself twice. Never follow any worker pointer:
            // a nonempty slot need not contain a live object.
            const auto slots=reinterpret_cast<const volatile addr*>(pool.slots);
            addr first[kWorkerCount];
            bool mask[kWorkerCount];
            unsigned used=0;
            for (unsigned i=0; i<kWorkerCount; ++i) {
                first[i]=slots[i];
                mask[i]=first[i]!=0;
                used+=mask[i];
            }
            bool same=true;
            for (unsigned i=0; i<kWorkerCount; ++i) {
                if (slots[i]!=first[i]) { same=false; break; }
            }
            const auto again=shaderPool();
            if (failure==sceneOK && (phase==sceneStaged || phase==scenePublished))
                failure=checkScenePool(again,at<u32>(image+kAssignedThreads),phase);
            if (same && again.context==pool.context && again.slots==pool.slots) {
                // Count observed identities, not allocations. In-place reuse
                // between samples cannot be detected. Retain only the mask
                // and the pool identities for comparison, never a worker.
                const bool newContext=previous.context!=pool.context;
                const bool newArray=newContext || previous.slots!=pool.slots;
                if (newContext) ++contexts;
                if (newArray) ++arrays;
                if (adjacent && !newArray && std::memcmp(mask,previousMask,sizeof mask)!=0)
                    ++occupancyEdges;
                std::memcpy(previousMask,mask,sizeof mask);
                previous=pool;
                lastNonempty=used;
                if (used>peakNonempty) peakNonempty=used;
                ++stable;
                accepted=true;
                emptyStreak=(phase==sceneStaged && failure==sceneOK && !used && adjacent && !newArray)
                    ? emptyStreak+1 : 0;
                if (emptyStreak==10) failure=publishSceneReaders();
            } else ++unstable;
        }
    } __except(EXCEPTION_EXECUTE_HANDLER) {
        failure=sceneFault;
        ++unstable;
        if (!faultReported) {
            faultReported=true;
            note("shader_context_unavailable");
        }
    }
    if (failure!=sceneOK) failSceneReaders(failure);
    adjacent=accepted;
    if (report) {
        note("shader_after_release",samples,compilerSeen);
        note("shader_pool_activity",reallocated,changed);
        note("shader_pool_reads",stable,unstable);
        if (stable) note("shader_pool_slots",lastNonempty,peakNonempty);
        note("shader_pool_generations",contexts,arrays);
        note("shader_pool_edges",assignmentEdges,occupancyEdges);
        const auto phase=sceneState();
        if (phase==scenePublished || (phase==sceneFailed && handedOff)) {
            note("scene_reader_calls",sceneRequests,sceneErrors);
            reportSceneReads();
            note("scene_reader_retired",sceneRetired,kWorkerCount);
        }
    }
}

bool prepareNullWorkers(addr device) {
    if (at<unsigned char>(image+kShaderTarget+1) != 2 ||
        at<unsigned char>(image+kShaderTarget+2) != 2) return false;
    WorkerPool pool{};
    const auto start = GetTickCount64();
    do {
        if (at<addr>(image+kDevice) != device || at<addr>(device) != image+0x62AADC8 ||
            at<unsigned char>(device+0x58) != 1 || at<u32>(image+kAssignedThreads) ||
            at<addr>(image+kCompiler)) return false;
        pool = shaderPool();
        if (pool.slots) break;
        Sleep(1);
    } while (GetTickCount64()-start < 3000);
    if (!pool.slots) return false;
    for (unsigned i=0; i<kWorkerCount; ++i)
        if (at<addr>(pool.slots+i*sizeof(addr))) return false;

    NullShaderWorker* workers[kWorkerCount]{};
    unsigned made = 0;
    for (; made<kWorkerCount; ++made) {
        workers[made] = new (std::nothrow) NullShaderWorker(pool.context);
        if (!workers[made] || !workers[made]->layoutOK()) break;
    }
    auto cur = shaderPool();
    bool ready = made == kWorkerCount && cur.slots == pool.slots &&
                 cur.context == pool.context && !at<u32>(image+kAssignedThreads) &&
                 !at<addr>(image+kCompiler) && !at<unsigned char>(image+kDevelopmentAssets);
    unsigned published = 0;
    for (unsigned i=0; i<kWorkerCount; ++i) {
        auto slot = reinterpret_cast<void* volatile*>(pool.slots+i*sizeof(addr));
        if (ready && InterlockedCompareExchangePointer(slot, workers[i], nullptr) == nullptr)
            ++published; // The engine now calls the deleting destructor on teardown.
        else delete workers[i];
    }
    note("shader_workers", published, kWorkerCount);
    if (published != kWorkerCount) return false;
    InterlockedExchange(&poolPublished, 1);
    inspectCache(pool.context, true);
    const bool installed = realDevice == device && enableNullDrawLayout(device);
    note("draw_layout_adapter", installed, 3);
    if (!installed) return false;
    return true;
}
