// Immutable shader permutation data from the initial technique load.
// Never share it across processes, borrow a save, or derive a replacement
// variant from another material. Only 4090's complete PC table is supported.
struct Parameter {
    addr definition;
    u32 stride, flags;
};
struct Permutation {
    addr set, descriptor, parameters, remap;
    u32 size, choices, length, offset;
    Parameter saved[64];
};
static_assert(sizeof(Parameter) == 16);
constexpr u32 kPermutationCount = 2214;
static Permutation variants[kPermutationCount];
static u32 indices[1u<<19];
static LONG snapshotReady{};

bool readableArray(addr p, size_t bytes) {
    MEMORY_BASIC_INFORMATION page{};
    if (!p || !bytes || !VirtualQuery(reinterpret_cast<void*>(p), &page, sizeof page) ||
        page.State != MEM_COMMIT || page.Type != MEM_PRIVATE || page.Protect != PAGE_READWRITE)
        return false;
    return bytes <= page.RegionSize - (p - reinterpret_cast<addr>(page.BaseAddress));
}
void snapshotVariants(addr device) {
    const addr p = at<addr>(image+kShaderSystem);
    if (!p || at<addr>(p) != image+0x62F1DE0) return;
    const auto start = GetTickCount64();
    do {
        if (at<addr>(image+kDevice) != device || at<u32>(image+kAssignedThreads) ||
            at<addr>(image+kCompiler) || rootRequests) return;
        if (at<u32>(p+0x104) != 87 || at<u32>(p+0x44) != 251 || at<u32>(p+0x184) != 60) {
            Sleep(2);
            continue;
        }
        const addr items = at<addr>(p+0x118);
        if (!readableArray(items,87*8)) return;
        unsigned rows = 0, count = 0, copied = 0, remaps = 0;
        // Read only after all pass vectors have been populated.
        for (unsigned i=0; i<87; ++i) {
            const addr pair = at<addr>(items+i*8);
            if (!pair) break;
            const addr pass = at<addr>(pair+8);
            if (!pass) break;
            rows += at<u32>(pass+0x50);
        }
        if (rows != 7032) { Sleep(2); continue; }
        for (unsigned i=0; i<87; ++i) {
            const addr pass = at<addr>(at<addr>(items+i*8)+8);
            const addr entries = at<addr>(pass+0x48);
            const u32 size = at<u32>(pass+0x50);
            if (!size) continue;
            if (size>rows || !readableArray(entries,0xe0*size)) return;
            for (u32 j=0; j<size; ++j) {
                const auto set = at<addr>(entries+0xe0*j+0x38);
                if (!set) continue;
                const auto descriptor = at<addr>(set+0x10);
                if (!descriptor) continue;
                unsigned n=0;
                while (n<count && variants[n].descriptor!=descriptor) ++n;
                if (n<count) continue;
                if (count>=kPermutationCount) return;
                auto& v = variants[count++];
                v.set = set;
                v.descriptor = descriptor;
                v.choices = at<u32>(set+0x20);
                v.parameters = at<addr>(descriptor+0x28);
                v.size = at<u32>(descriptor+0x30);
                v.length = 0;
                if (v.size && v.size<=64 && v.size==at<u32>(descriptor+0x40) &&
                    readableArray(v.parameters,sizeof(Parameter)*v.size)) {
                    std::memcpy(v.saved,reinterpret_cast<void*>(v.parameters),sizeof(Parameter)*v.size);
                    ++copied;
                } else v.size = 0;
                v.remap = at<addr>(descriptor+0x110);
                const auto length = at<u32>(descriptor+0x118);
                if (length && length<=(1u<<19)-remaps && readableArray(v.remap,4ull*length)) {
                    v.offset = remaps;
                    v.length = length;
                    std::memcpy(indices+remaps,reinterpret_cast<void*>(v.remap),4ull*length);
                    remaps += length;
                }
            }
        }
        note("permutation_snapshot", count, copied);
        note("remap_snapshot", remaps, rows);
        if (count == kPermutationCount) InterlockedExchange(&snapshotReady,1);
        return;
    } while (GetTickCount64()-start<1800);
}

void restoreVariants() {
    if (!InterlockedCompareExchange(&snapshotReady,0,1)) return;
    u32 fixed = 0, invalid = 0, remapped = 0, different = 0;
    for (const auto& v : variants) {
        const addr d = v.descriptor;
        if (!readableArray(v.set,0x28) || at<addr>(v.set+0x10)!=d ||
            at<u32>(v.set+0x20)!=v.choices || !readableArray(d,0x120)) continue;
        if (v.size && at<addr>(d+0x28)==v.parameters && at<u32>(d+0x30)==v.size &&
            at<u32>(d+0x40)==v.size && readableArray(v.parameters,v.size*sizeof(Parameter))) {
            auto* live = reinterpret_cast<Parameter*>(v.parameters);
            for (u32 i=0; i<v.size; ++i) {
                if (!std::memcmp(live+i,v.saved+i,sizeof(Parameter))) continue;
                ++different;
                if (live[i].definition && live[i].definition<0x800000000000ull) continue;
                ++invalid;
                if (!readableArray(v.saved[i].definition,0x20)) continue;
                live[i] = v.saved[i];
                ++fixed;
            }
        }
        if (v.length && v.choices && at<addr>(d+0x110)==v.remap &&
            at<u32>(d+0x118)==v.length && readableArray(v.remap,4ull*v.length)) {
            auto* live = reinterpret_cast<u32*>(v.remap);
            for (u32 i=0; i<v.length; ++i) {
                if (live[i]==indices[v.offset+i]) continue;
                ++different;
                if (live[i] >= v.choices && indices[v.offset+i] < v.choices) {
                    live[i] = indices[v.offset+i];
                    ++remapped;
                }
            }
        }
    }
    note("parameter_restore", fixed, invalid);
    note("remap_restore", remapped, different);
}
