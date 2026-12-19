// SPDX-License-Identifier: GPL-3.0-only
#pragma once

#include <winsock2.h>
#include <ws2tcpip.h>

#include <charconv>
#include <string_view>

#include "common/relay.h"

namespace binding {
inline bool arguments(int argc, const char* const* argv, sockaddr_in& local) {
    if (argc != 5) return false;
    sockaddr_in parsed{};
    parsed.sin_family = AF_INET;
    bool have_bind = false, have_port = false;
    for (int i = 1; i < argc; i += 2) {
        const std::string_view option = argv[i];
        const std::string_view text = argv[i + 1];
        if (option == "--bind" && !have_bind) {
            char canonical[INET_ADDRSTRLEN]{};
            if (InetPtonA(AF_INET, argv[i + 1], &parsed.sin_addr) != 1 ||
                !InetNtopA(AF_INET, &parsed.sin_addr, canonical, sizeof(canonical)) ||
                text != canonical) return false;
            const auto first = ntohl(parsed.sin_addr.s_addr) >> 24;
            if (first >= 224 || (first == 0 && text != "0.0.0.0")) return false;
            have_bind = true;
        } else if (option == "--port" && !have_port) {
            uint16_t port{};
            const auto end = text.data() + text.size();
            const auto result = std::from_chars(text.data(), end, port);
            if (result.ec != std::errc{} || result.ptr != end || port == 0) return false;
            parsed.sin_port = htons(port);
            have_port = true;
        } else {
            return false;
        }
    }
    if (!have_bind || !have_port) return false;
    local = parsed;
    return true;
}

// Addresses are in network byte order. A wildcard is only a listen address,
// never a host identity. Require the loopback route for every packet claiming
// the local host address, including legacy traffic after the initial Join.
inline bool accepts(const cdmp::net::relay::Frame& frame, const IN_ADDR& bound,
                    const IN_ADDR& source, const IN_ADDR& destination, bool via_loopback) {
    namespace relay = cdmp::net::relay;
    const auto host = bound.s_addr == INADDR_ANY ? htonl(INADDR_LOOPBACK) : bound.s_addr;
    if (source.s_addr == host &&
        (destination.s_addr != host || ((ntohl(host) >> 24) == 127 && !via_loopback))) return false;
    if (frame.type != relay::Type::Join) return true;
    if (frame.body.empty()) return false;
    const auto role = static_cast<relay::Role>(frame.body[0]);
    return role == relay::Role::Guest || (role == relay::Role::Host && source.s_addr == host);
}
} // namespace binding
