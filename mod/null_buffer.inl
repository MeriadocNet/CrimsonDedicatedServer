// Null returns "no CPU access" even for buffers whose own Map method
// allocates host memory. The generic clear then asks for a GPU staging
// range, which does not exist on Null. Advertise direct write access only
// when the engine can provide storage. Keep allocation and release paired
// in the stock implementation.
constexpr addr kBufferFactory = 0x3D1B0E0;
constexpr addr kNullBuffer = 0x6125890;
constexpr addr kStorageFactory = 0x33539B0;
constexpr addr kNullStorage = 0x6125768;
constexpr addr kConstantFactory = 0x3D1AC30;
constexpr addr kConstantBuffer = 0x62ABAC8;
constexpr addr kConstantStorageFactory = 0x3D377B0;
constexpr addr kConstantStorage = 0x62AB9C8;
constexpr addr kSizeConstant = 0x3D37560;

template<size_t Bytes>
struct NullInterface {
    addr prefix;
    addr methods[Bytes/sizeof(addr)];
    void init(addr source, size_t slot, addr replacement) {
        std::memcpy(this, reinterpret_cast<const void*>(source-8), Bytes+8);
        methods[slot/8] = replacement;
    }
    addr bind(addr object, addr source) {
        if (object && at<addr>(object) == source && writableData(object))
            InterlockedCompareExchangePointer(reinterpret_cast<void* volatile*>(object),
                methods, reinterpret_cast<void*>(source));
        return object;
    }
};
static NullInterface<0xa8> bufferInterface;
static NullInterface<0x120> storageInterface;
static NullInterface<0x80> constantInterface;
static NullInterface<0x100> constantStorageInterface;
static LONG recordedWrite{};
static LONG recordedSize{};

// Constant-buffer creation and resizing set the aligned logical byte
// count. Null Map uses the separate allocation size. Mirror the capacity
// before the first map, including when creation is deferred until Map.
bool sizeConstant(addr storage, addr desc, addr options, addr status, unsigned short flags) {
    const bool ok = reinterpret_cast<decltype(&sizeConstant)>(image+kSizeConstant)(
        storage, desc, options, status, flags);
    const u32 bytes = at<u32>(storage+0xb4);
    const u32 capacity = at<u32>(storage+0xb8);
    if (ok && bytes > capacity && !at<addr>(storage+0xc8)) {
        *reinterpret_cast<u32*>(storage+0xb8) = bytes;
        if (!InterlockedExchange(&recordedSize,1)) note("null_constant_size", capacity, bytes);
    }
    return ok;
}

addr createConstantStorage(addr owner) {
    const auto obj = reinterpret_cast<decltype(&createConstantStorage)>(
        image+kConstantStorageFactory)(owner);
    return constantStorageInterface.bind(obj, image+kConstantStorage);
}

addr createNullConstant(addr device, addr* out, addr kind, addr name) {
    null_title::attachOnOwner();
    const auto result = reinterpret_cast<decltype(&createNullConstant)>(image+kConstantFactory)(
        device, out, kind, name);
    if (out && result == reinterpret_cast<addr>(out))
        constantInterface.bind(*out, image+kConstantBuffer);
    return result;
}

unsigned char nullBufferAccess(addr storage) {
    const auto size = at<u32>(storage+0xb8);
    if (!size || (at<u32>(storage+0x18) & 0x80) || size < at<u32>(storage+0xb4)) return 0;
    if (!InterlockedExchange(&recordedWrite,1)) note("null_cpu_write", size, 2);
    return 2;
}

addr createNullStorage(addr owner) {
    using Make = addr (*)(addr);
    const auto storage = reinterpret_cast<Make>(image+kStorageFactory)(owner);
    return storageInterface.bind(storage, image+kNullStorage);
}

addr createNullBuffer(addr device, addr* out, unsigned char kind, addr name,
                      unsigned char flags, addr extra, addr owner) {
    null_title::attachOnOwner();
    using Make = decltype(&createNullBuffer);
    const auto result = reinterpret_cast<Make>(image+kBufferFactory)(
        device, out, kind, name, flags, extra, owner);
    if (out && result == reinterpret_cast<addr>(out))
        bufferInterface.bind(*out, image+kNullBuffer);
    return result;
}

bool prepareNullBuffers() {
    const addr storage = image+kNullStorage;
    const addr buffer = image+kNullBuffer;
    if (at<addr>(image+kNullTable+0x168) != image+kBufferFactory ||
        at<addr>(image+kNullTable+0x148) != image+kConstantFactory ||
        at<addr>(image+kConstantBuffer+0x78) != image+kConstantStorageFactory ||
        at<addr>(image+kConstantStorage+0xf8) != image+kSizeConstant ||
        at<addr>(image+kConstantStorage+0x38) != image+0x3D376A0 ||
        at<addr>(buffer+0x70) != image+kStorageFactory ||
        at<addr>(storage+0x38) != image+0x33538A0 ||
        at<addr>(storage+0x78) != image+0x3BF630) return false;
    storageInterface.init(storage, 0x78, reinterpret_cast<addr>(&nullBufferAccess));
    bufferInterface.init(buffer, 0x70, reinterpret_cast<addr>(&createNullStorage));
    constantStorageInterface.init(image+kConstantStorage, 0xf8, reinterpret_cast<addr>(&sizeConstant));
    constantInterface.init(image+kConstantBuffer, 0x78, reinterpret_cast<addr>(&createConstantStorage));
    return true;
}
