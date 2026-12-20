// SPDX-License-Identifier: GPL-3.0-only
// Local single-room entry point for CDMP RelayCore, including private v3 rooms.
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <iphlpapi.h>
#include <mswsock.h>

#include <array>
#include <cstdio>
#include <cstring>
#include <string_view>

#include "binding.h"
#include "common/clock.h"
#include "common/relay.h"

namespace {
namespace net = cdmp::net;
namespace relay = cdmp::net::relay;
static_assert(relay::kSlots == 17 && relay::kVersionMesh == 4);

DWORD loopback_index() {
    MIB_IF_ROW2 row{};
    if (GetBestInterface(htonl(INADDR_LOOPBACK), &row.InterfaceIndex) != NO_ERROR ||
        GetIfEntry2(&row) != NO_ERROR || row.Type != IF_TYPE_SOFTWARE_LOOPBACK) return 0;
    return row.InterfaceIndex;
}

IN_PKTINFO route(WSAMSG& message) {
    for (auto header = WSA_CMSG_FIRSTHDR(&message); header; header = WSA_CMSG_NXTHDR(&message, header)) {
        if (header->cmsg_level == IPPROTO_IP && header->cmsg_type == IP_PKTINFO &&
            header->cmsg_len == WSA_CMSG_LEN(sizeof(IN_PKTINFO))) {
            IN_PKTINFO info{};
            std::memcpy(&info, WSA_CMSG_DATA(header), sizeof(info));
            return info;
        }
    }
    return {};
}

bool read_room(HANDLE input, net::RoomId& room) {
    // An inherited pipe avoids command-line exposure and console echo.
    if (GetFileType(input) != FILE_TYPE_PIPE) return false;
    struct Line {
        char bytes[net::kRoomCodeChars]{};
        ~Line() { SecureZeroMemory(bytes, sizeof(bytes)); }
    } line;
    auto read = [input](char& c) {
        DWORD n{};
        return ReadFile(input, &c, 1, &n, nullptr) && n == 1;
    };
    for (char& c : line.bytes) if (!read(c) || c == '\r' || c == '\n') return false;
    char terminator{};
    if (!read(terminator) || (terminator == '\r' && !read(terminator)) || terminator != '\n') return false;
    std::string_view raw(line.bytes, sizeof(line.bytes));
    auto code = net::normalize_room_code(raw);
    if (!code) return false;
    bool canonical = *code == raw;
    if (canonical) {
        auto secrets = net::derive_room_secrets(*code);
        room = secrets.room_id;
        SecureZeroMemory(&secrets, sizeof(secrets));
    }
    SecureZeroMemory(code->data(), code->size());
    return canonical;
}

int run(const sockaddr_in& local) {
    auto input = GetStdHandle(STD_INPUT_HANDLE);
    net::RoomId room{};
    if (!read_room(input, room)) return 2;

    // The upstream socket helper exposes only loopback/all-interfaces binding.
    // Use Winsock directly to enforce an exclusive bind on the requested IP.
    const SOCKET sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock == INVALID_SOCKET) return 3;
    struct SocketGuard { SOCKET s; ~SocketGuard() { closesocket(s); } } guard{sock};
    const BOOL exclusive = TRUE;
    const DWORD packet_info = 1;
    const bool local_host = local.sin_addr.s_addr == INADDR_ANY || (ntohl(local.sin_addr.s_addr) >> 24) == 127;
    const DWORD loopback = local_host ? loopback_index() : 0;
    if (local_host && !loopback) return 3;
    GUID extension = WSAID_WSARECVMSG;
    LPFN_WSARECVMSG receive{};
    DWORD used{};
    const DWORD wait = 100;
    const int capacity = 2 * 1024 * 1024;
    if (setsockopt(sock, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, reinterpret_cast<const char*>(&exclusive), sizeof(exclusive)) ||
        setsockopt(sock, SOL_SOCKET, SO_RCVBUF, reinterpret_cast<const char*>(&capacity), sizeof(capacity)) ||
        setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, reinterpret_cast<const char*>(&wait), sizeof(wait)) ||
        setsockopt(sock, IPPROTO_IP, IP_PKTINFO, reinterpret_cast<const char*>(&packet_info), sizeof(packet_info)) ||
        WSAIoctl(sock, SIO_GET_EXTENSION_FUNCTION_POINTER, &extension, sizeof(extension), &receive, sizeof(receive),
                 &used, nullptr, nullptr) || !receive ||
        bind(sock, reinterpret_cast<const sockaddr*>(&local), sizeof(local))) return 3;

    relay::RelayCore core;
    std::array<uint8_t, relay::kHeader + relay::kMaxPayload + 1> buffer{};
    std::vector<relay::RelayCore::Out> replies;
    uint32_t expired = cdmp::now_ms();
    if (std::puts("READY") < 0 || std::fflush(stdout)) return 4;
    for (;;) {
        DWORD extra{};
        if (!PeekNamedPipe(input, nullptr, 0, nullptr, &extra, nullptr)) return 0;
        if (extra) return 0; // No second command or room switch.
        sockaddr_in sender{};
        // recvfrom alone cannot distinguish a packet delivered by a physical
        // adapter from one sent to the wildcard listener over loopback.
        alignas(WSACMSGHDR) char control[WSA_CMSG_SPACE(sizeof(IN_PKTINFO))]{};
        WSABUF data{static_cast<ULONG>(buffer.size()), reinterpret_cast<char*>(buffer.data())};
        WSAMSG message{};
        message.name = reinterpret_cast<sockaddr*>(&sender);
        message.namelen = sizeof(sender);
        message.lpBuffers = &data;
        message.dwBufferCount = 1;
        message.Control = {sizeof(control), control};
        DWORD n{};
        const int result = receive(sock, &message, &n, nullptr, nullptr);
        const auto now = cdmp::now_ms();
        if (result == SOCKET_ERROR) {
            int error = WSAGetLastError();
            if (error != WSAETIMEDOUT && error != WSAEMSGSIZE && error != WSAECONNRESET) return 4;
        } else if (!(message.dwFlags & (MSG_TRUNC | MSG_CTRUNC)) && sender.sin_family == AF_INET &&
                   sender.sin_port && sender.sin_addr.s_addr && n <= buffer.size()) {
            const auto info = route(message);
            std::span<const uint8_t> bytes(buffer.data(), n);
            const auto frame = relay::decode(bytes);
            if (frame && frame->room == room && info.ipi_ifindex &&
                binding::accepts(*frame, local.sin_addr, sender.sin_addr, info.ipi_addr, info.ipi_ifindex == loopback))
                core.on_datagram({sender.sin_addr.s_addr, ntohs(sender.sin_port)}, bytes, now, replies);
        }
        if (now - expired >= 1000) {
            expired = now;
            core.expire(now, replies);
        }
        for (const auto& reply : replies) {
            sockaddr_in target{};
            target.sin_family = AF_INET;
            target.sin_addr.s_addr = reply.to.ip;
            target.sin_port = htons(reply.to.port);
            sendto(sock, reinterpret_cast<const char*>(reply.bytes.data()), static_cast<int>(reply.bytes.size()),
                   0, reinterpret_cast<const sockaddr*>(&target), sizeof(target));
        }
        replies.clear();
    }
}
} // namespace

int main(int argc, char** argv) {
    if (!net::startup()) return 3;
    struct Cleanup { ~Cleanup() { net::cleanup(); } } cleanup;
    try {
        sockaddr_in local{};
        return binding::arguments(argc, argv, local) ? run(local) : 1;
    } catch (...) { return 4; }
}
