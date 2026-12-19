// 4090's Null indirect layout supports indexed draws but gives a lone
// non-indexed DRAW a zero stride. LensFlareBladesIndirect then cannot
// construct its command buffer. Supply the PC four-uint argument size.
struct DrawArguments {
    u32 vertexCount, instanceCount, firstVertex, firstInstance;
};
static_assert(sizeof(DrawArguments) == 16);
constexpr addr kNullTable = 0x62AADC8;
#include "null_buffer.inl"
constexpr addr kLayoutFactory = 0x3D1AB20;
struct NullDrawInterface {
    char tag[8];
    addr typeInfo;
    addr methods[0x418/sizeof(addr)];
};
static NullDrawInterface drawInterface{{'C','D','N','U','L','L','0','3'},0,{}};
static LONG recordedDraw{};

addr createNullIndirectLayout(addr device, addr name, addr pipeline, addr commands) {
    using Make = addr (*)(addr, addr, addr, addr);
    const auto layout = reinterpret_cast<Make>(image+kLayoutFactory)(device,name,pipeline,commands);
    if (!layout || !commands || at<u32>(commands+8)!=1 ||
        !at<addr>(commands) || at<unsigned char>(at<addr>(commands))!=0 ||
        at<addr>(layout)!=image+0x61263D8 || at<addr>(layout+0x48)!=device ||
        at<u32>(layout+0x10)!=1 || at<u32>(layout+0x58)!=0 ||
        !at<addr>(layout+8) || at<unsigned char>(at<addr>(layout+8))!=0) return layout;
    // The original factory owns the layout and its count+1 offset vector.
    auto offsets = reinterpret_cast<u32*>(at<addr>(layout+0x18));
    if (!offsets || at<u32>(layout+0x20)!=2 || !writableData(layout+0x58) ||
        !writableData(reinterpret_cast<addr>(offsets+1)) || offsets[0] || offsets[1]) return layout;
    offsets[1] = sizeof(DrawArguments);
    *reinterpret_cast<u32*>(layout+0x58) = sizeof(DrawArguments);
    if (!InterlockedExchange(&recordedDraw,1)) note("indirect_draw_stride",0,offsets[1]);
    return layout;
}

bool enableNullDrawLayout(addr device) {
    const auto table = image+kNullTable;
    if (!device || at<addr>(device)!=table || at<addr>(image+kDevice)!=device ||
        at<unsigned char>(device+0x58)!=1 || at<unsigned char>(device+0x10)!=1 ||
        at<addr>(table+0x140)!=image+kLayoutFactory || !writableData(device)) return false;
    if (!prepareNullBuffers()) return false;
    drawInterface.typeInfo = at<addr>(table-8);
    std::memcpy(drawInterface.methods, reinterpret_cast<void*>(table), sizeof drawInterface.methods);
    drawInterface.methods[0x140/sizeof(addr)] = reinterpret_cast<addr>(&createNullIndirectLayout);
    drawInterface.methods[0x148/sizeof(addr)] = reinterpret_cast<addr>(&createNullConstant);
    drawInterface.methods[0x168/sizeof(addr)] = reinterpret_cast<addr>(&createNullBuffer);
    // Private to this Null instance. All other methods and the shared
    // engine dispatch table stay intact. The ASI lives for the process.
    return InterlockedCompareExchangePointer(reinterpret_cast<void* volatile*>(device),
           drawInterface.methods, reinterpret_cast<void*>(table)) == reinterpret_cast<void*>(table);
}
