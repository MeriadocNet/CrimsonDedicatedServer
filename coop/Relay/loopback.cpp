// SPDX-License-Identifier: GPL-3.0-only
// Synthetic CDMP endpoints only. No game, saved room or external network.
#include "binding.h"
#include <windows.h>
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <stdexcept>
#include "common/clock.h"
#include "common/relay.h"
#include "common/relay_transport.h"

namespace net = cdmp::net;
namespace relay = cdmp::net::relay;

namespace {
void require(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

// Do not open any socket for the wildcard or non-loopback cases.
void bindings() {
    sockaddr_in local{};
    auto parse = [&](const char* a, const char* b, const char* c, const char* d) {
        const char* args[]{"relay", a, b, c, d};
        return binding::arguments(5, args, local);
    };
    require(parse("--bind", "0.0.0.0", "--port", "31337") && local.sin_family == AF_INET &&
            local.sin_addr.s_addr == INADDR_ANY && ntohs(local.sin_port) == 31337, "wildcard");
    const auto wildcard = local.sin_addr;
    require(parse("--port", "65535", "--bind", "127.0.0.1") &&
            local.sin_addr.s_addr == htonl(INADDR_LOOPBACK) && ntohs(local.sin_port) == 65535, "exact loopback");
    const auto loop = local.sin_addr;
    require(parse("--bind", "192.0.2.11", "--port", "1") && ntohs(local.sin_port) == 1,
            "concrete IPv4");
    const auto concrete = local.sin_addr;
    require(parse("--bind", "192.0.2.12", "--port", "2"), "guest address");
    const auto remote = local.sin_addr;
    require(parse("--bind", "127.0.0.2", "--port", "3"), "loopback alias");
    const auto alias = local.sin_addr;
    for (const auto* ip : {"", "0", "0.0.0", "00.0.0.0", "0.0.0.00", "0.0.0.1", "0.1.2.3",
                           "127.1", "127.0.0.1 ", " 0.0.0.0", "::", "::1", "localhost", "192.0.2.256",
                           "224.0.0.1", "240.0.0.1", "255.255.255.255", "0.0.0.0:80", "*"})
        require(!parse("--bind", ip, "--port", "1"), "invalid bind accepted");
    for (const auto* port : {"", "0", "-1", "+1", "1a", "65536", " 42", "42 "})
        require(!parse("--bind", "0.0.0.0", "--port", port), "invalid port accepted");
    require(!parse("--bind", "0.0.0.0", "--bind", "127.0.0.1") &&
            !parse("--bind", "0.0.0.0", "--bind", "0.0.0.0") &&
            !parse("--port", "31337", "--port", "1") &&
            !parse("--bind", "0.0.0.0", "--unknown", "1"), "duplicate or missing option");
    const char* extra[]{"relay", "--bind", "0.0.0.0", "--port", "1", "--bind", "127.0.0.1"};
    for (int count : {1, 3, 4, 6, 7}) require(!binding::arguments(count, extra, local), "argument count");

    for (auto version : {relay::kVersion, relay::kVersionRooms, relay::kVersionMesh}) {
        auto packet = relay::encode_join({}, relay::Role::Host);
        packet[3] = version;
        const auto host = relay::decode(packet);
        require(host.has_value(), "synthetic host frame");
        require(binding::accepts(*host, wildcard, loop, loop, true) &&
                !binding::accepts(*host, wildcard, loop, loop, false) &&
                !binding::accepts(*host, wildcard, loop, concrete, true) &&
                !binding::accepts(*host, wildcard, alias, loop, true) &&
                !binding::accepts(*host, wildcard, remote, concrete, false) &&
                !binding::accepts(*host, wildcard, remote, loop, true) &&
                !binding::accepts(*host, wildcard, wildcard, loop, true), "wildcard host isolation");
        require(binding::accepts(*host, concrete, concrete, concrete, false) &&
                !binding::accepts(*host, concrete, remote, concrete, false) &&
                !binding::accepts(*host, concrete, loop, loop, true) &&
                binding::accepts(*host, loop, loop, loop, true), "explicit bind host isolation");
        auto guest_packet = relay::encode_join({}, relay::Role::Guest);
        guest_packet[3] = version;
        auto guest = *relay::decode(guest_packet);
        require(binding::accepts(guest, wildcard, remote, concrete, false) &&
                binding::accepts(guest, concrete, remote, concrete, false) &&
                binding::accepts(guest, wildcard, loop, loop, true), "guest admission");
        guest.body = {};
        require(!binding::accepts(guest, wildcard, remote, concrete, false), "empty join");
        guest.type = relay::Type::Data;
        require(!binding::accepts(guest, wildcard, loop, loop, false) &&
                binding::accepts(guest, wildcard, remote, concrete, false), "post-join route");
    }
}

struct Handle {
    HANDLE value{};
    void close() { if (value) CloseHandle(value); value = nullptr; }
    ~Handle() { close(); }
};

struct Process {
    Handle child, input, output;
    Process(const wchar_t* exe, uint16_t port, const std::string& line) {
        SECURITY_ATTRIBUTES attr{sizeof(attr), nullptr, TRUE};
        Handle reader, writer;
        require(CreatePipe(&reader.value, &input.value, &attr, 0) &&
                CreatePipe(&output.value, &writer.value, &attr, 0) &&
                SetHandleInformation(input.value, HANDLE_FLAG_INHERIT, 0) &&
                SetHandleInformation(output.value, HANDLE_FLAG_INHERIT, 0), "redirected pipes");
        STARTUPINFOW si{};
        si.cb = sizeof(si);
        si.dwFlags = STARTF_USESTDHANDLES;
        si.hStdInput = reader.value;
        si.hStdOutput = si.hStdError = writer.value;
        auto command = L"\"" + std::wstring(exe) + L"\" --bind 127.0.0.1 --port " + std::to_wstring(port);
        PROCESS_INFORMATION proc{};
        require(CreateProcessW(exe, command.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW,
                               nullptr, nullptr, &si, &proc) != FALSE, "launch");
        CloseHandle(proc.hThread);
        child.value = proc.hProcess;
        DWORD n{};
        require(WriteFile(input.value, line.data(), static_cast<DWORD>(line.size()), &n, nullptr) &&
                n == line.size(), "room pipe");
    }
    void ready() {
        DWORD n{};
        char line[64]{};
        require(ReadFile(output.value, line, sizeof(line), &n, nullptr) != FALSE, "no readiness response");
        std::string_view text(line, n);
        require(text == "READY\r\n" || text == "READY\n", "unexpected readiness response");
    }
    void expect_exit(DWORD expected) {
        DWORD code{};
        require(WaitForSingleObject(child.value, 3000) == WAIT_OBJECT_0 &&
                GetExitCodeProcess(child.value, &code) && code == expected, "unexpected child exit");
        DWORD count{};
        char byte{};
        require(!ReadFile(output.value, &byte, 1, &count, nullptr) || !count, "unexpected output");
    }
};

void exercise(const wchar_t* exe) {
    net::UdpSocket host, guest, probe;
    require(host.open(0, true) && guest.open(0, true) && probe.open(0, true), "loopback clients");
    auto target = net::Endpoint::loopback(probe.local_port());
    probe.close();
    const auto code = net::generate_room_code();
    const auto secrets = net::derive_room_secrets(code);
    Process invalid(exe, target.port, "short\n");
    invalid.expect_exit(2);
    Process server(exe, target.port, code + "\r\n");
    server.ready();
    Process duplicate(exe, target.port, code + "\n");
    duplicate.expect_exit(3);

    std::array<uint8_t, 2048> buf{};
    net::Endpoint from;
    auto unrelated = net::derive_room_secrets(net::generate_room_code());
    require(host.send_to(target, relay::encode_join(unrelated.room_id, relay::Role::Host)) &&
            !host.recv_from(from, buf, 300), "unrelated room");
    auto join = [&](net::UdpSocket& peer, relay::Role role, uint8_t slot) {
        require(peer.send_to(target, relay::encode_join_v2(secrets.room_id, role, 3, 0)), "send join");
        auto n = peer.recv_from(from, buf, 1500);
        require(n && from == target, "missing join reply");
        auto frame = relay::decode({buf.data(), *n});
        require(frame && frame->room == secrets.room_id && frame->type == relay::Type::JoinAck, "join ack");
        auto ack = relay::parse_join_ack_v2(frame->body);
        require(ack && ack->status == relay::Status::Ok && ack->slot == slot, "slot");
    };
    join(host, relay::Role::Host, 0);
    join(guest, relay::Role::Guest, 1);

    net::RoomCipher sender, receiver;
    require(sender.init(secrets, net::RoomCipher::Direction::HostToGuest) &&
            receiver.init(secrets, net::RoomCipher::Direction::GuestToHost), "endpoint cipher");
    std::array<uint8_t, 4> plain{4, 2, 8, 6}, restored{};
    std::vector<uint8_t> sealed{1};
    require(sender.seal(plain, sealed) &&
            host.send_to(target, relay::encode(relay::Type::Data, secrets.room_id, sealed, relay::kVersionRooms)),
            "send opaque data");
    auto n = guest.recv_from(from, buf, 1500);
    require(n && from == target, "receive opaque data");
    auto frame = relay::decode({buf.data(), *n});
    require(frame && frame->type == relay::Type::Forward && frame->room == secrets.room_id &&
            !frame->body.empty() && frame->body[0] == 0 &&
            receiver.open(frame->body.subspan(1), restored) == plain.size() && restored == plain, "relay content");
    server.input.close();
    server.expect_exit(0);
}

// Exercise the public RelayTransport API over real loopback sockets. Joining
// sequentially makes the expected slot deterministic, then all nine stay live.
using Transport = net::RelayTransport;
using Addr = net::PeerAddr;
using Packet = std::array<uint8_t, 1200>;
using Group = std::array<Transport, relay::kSlots>;
static_assert(relay::kSlots == 17);
static_assert(sizeof(Transport{}.present_mask()) == 4);

template<class Predicate>
void wait_for(std::span<Transport> peers, Predicate done, const char* label) {
    const auto start = cdmp::now_ms();
    do {
        for (auto& peer : peers) {
            peer.poll(cdmp::now_ms());
            Packet data{};
            Addr source;
            require(!peer.recv(source, data, 0), "unexpected user packet during control exchange");
        }
        if (done()) return;
        Sleep(1);
    } while (cdmp::now_ms() - start < 1700);
    require(false, label);
}

void masks(std::span<Transport> peers, uint32_t expected) {
    wait_for(peers, [&] {
        return std::all_of(peers.begin(), peers.end(), [&](const auto& p) {
            return p.ready() && p.present_mask() == expected && p.max_guests() == 16 &&
                   p.relay_version() == relay::kVersionMesh;
        });
    }, "v4 membership / 17-bit mask");
}

void all_pairs(Group& peers, uint8_t round) {
    for (uint8_t src = 0; src < peers.size(); ++src) {
        for (uint8_t dst = 0; dst < peers.size(); ++dst) {
            if (dst == src) continue;
            const Packet payload{round, src, dst};
            const auto address = dst == 0 ? Addr::relay() : Addr::relay_slot(dst);
            require(peers[src].send(address, payload), "encrypted unicast");
        }
    }
    for (uint8_t dst = 0; dst < peers.size(); ++dst) {
        uint32_t seen = 0;
        Packet data{};
        Addr from;
        for (uint8_t i = 0; i < 16; ++i) {
            require(peers[dst].recv(from, data, 800) == data.size(), "missing full-mesh unicast");
            const auto src = data[1];
            require(src < peers.size() && src != dst && !(seen & (1u << src)) &&
                    from == Addr::relay_slot(src) && data == Packet{round, src, dst}, "unicast isolation/source");
            seen |= static_cast<uint32_t>(1u << src);
        }
        require(!peers[dst].recv(from, data, 0), "extra packet from unicast");
    }
}

void sustained(Group& peers, unsigned hz, unsigned seconds) {
    using Clock = std::chrono::steady_clock;
    using namespace std::chrono;
    constexpr auto count = relay::kSlots;
    using Edges = std::array<std::array<bool, count>, count>;
    const auto rounds = hz * seconds;
    std::vector<Edges> seen(rounds);
    const unsigned total = rounds * count * (count - 1);
    unsigned received = 0, sent = 0, duplicate = 0, longest_ms = 0;
    Packet data{};
    const auto start = Clock::now();
    const auto end = start + std::chrono::seconds(seconds);
    auto collect = [&] {
        for (uint8_t dst = 0; dst < count; ++dst) {
            auto& peer = peers[dst];
            peer.poll(cdmp::now_ms());
            Addr from;
            while (auto size = peer.recv(from, data, 0)) {
                unsigned seq{};
                uint32_t posted{};
                std::memcpy(&seq, data.data() + 2, sizeof(seq));
                std::memcpy(&posted, data.data() + 6, sizeof(posted));
                const auto src = data[0];
                require(*size == data.size() && seq < rounds && src < count && src != dst &&
                        dst == data[1] && from == Addr::relay_slot(src), "sustained unicast routing");
                longest_ms = std::max(longest_ms, cdmp::now_ms() - posted);
                if (seen[seq][src][dst]) ++duplicate;
                else { ++received; seen[seq][src][dst] = true; }
            }
            require(peer.ready() && peer.peer_present() && peer.present_mask() == 0x1ffff &&
                    peer.slot() == dst, "membership timeout under load");
        }
    };
    for (unsigned seq = 0; seq < rounds; ++seq) {
        const auto due = start + microseconds(1000000ull * seq / hz);
        while (Clock::now() < due) {
            collect();
            if (due - Clock::now() > milliseconds(1)) Sleep(1);
            else SwitchToThread();
        }
        const auto posted = cdmp::now_ms();
        std::memcpy(data.data() + 2, &seq, sizeof(seq));
        std::memcpy(data.data() + 6, &posted, sizeof(posted));
        for (uint8_t src = 0; src < count; ++src) {
            data[0] = src;
            for (uint8_t dst = 0; dst < count; ++dst) {
                if (src == dst) continue;
                data[1] = dst;
                require(peers[src].send(Addr::relay_slot(dst), data), "sustained send");
                ++sent;
            }
        }
        collect();
    }
    while (Clock::now() < end || (received < total && Clock::now() < end + milliseconds(1000))) {
        collect();
        if (received < total) Sleep(1);
    }
    const auto elapsed = duration<double>(Clock::now() - start).count();
    std::printf("LOAD  elapsed=%.3fs peers=17 pairs=272 hz=%u payload=%zu sent=%u received=%u "
                "lost=%u duplicates=%u max_observed_delay_ms=%u timeouts=0\n",
                elapsed, hz, data.size(), sent, received, total - received, duplicate, longest_ms);
    require(sent == total && received == sent && !duplicate && elapsed <= seconds + 1.1,
            "sustained delivery");
}

void mesh(const wchar_t* exe, unsigned hz = 0) {
    net::UdpSocket probe;
    require(probe.open(0, true), "test port");
    const auto endpoint = net::Endpoint::loopback(probe.local_port());
    probe.close();
    const auto code = net::generate_room_code();
    Process server(exe, endpoint.port, code + "\n");
    server.ready();
    Transport::Options opt{};
    opt.mesh = true;
    opt.max_guests = 16;
    Group peers;
    for (uint8_t i = 0; i < peers.size(); ++i) {
        require(peers[i].open(endpoint, code, i == 0, opt), "open private room");
        masks(std::span(peers).first(i + 1), static_cast<uint32_t>((2u << i) - 1));
        require(peers[i].slot() == i && peers[i].guests() == i, "unexpected slot/guest count");
    }
    require(peers[0].guests() == 16 && peers[16].peer_present(), "slot sixteen counted");
    if (hz) {
        sustained(peers, hz, hz == 150 ? 20 : 5);
        server.input.close();
        server.expect_exit(0);
        return;
    }
    Transport full;
    require(full.open(endpoint, code, false, opt), "open ninth guest");
    wait_for(std::span(&full, 1), [&] {return full.last_status() == relay::Status::RoomFull;}, "capacity denial");
    require(!full.ready() && full.present_mask() == 0, "no seventeenth player");
    Packet data{1, 2, 3};
    require(!peers[7].send(Addr::relay_slot(7), data) && !peers[7].send(Addr::relay_slot(17), data) &&
            !peers[7].send(Addr::relay_slot(relay::kAllGuests), data) && !peers[7].kick(1, 0),
            "self, invalid, guest broadcast and guest kick");
    all_pairs(peers, 1);
    require(peers[0].send(Addr::relay(), data), "host broadcast");
    for (size_t i = 1; i < peers.size(); ++i) {
        Addr src;
        Packet received{};
        require(peers[i].recv(src, received, 500) == data.size() && data == received && src == Addr::relay(),
                "host broadcast address");
    }
    // Full slot turnover also resets the old transport's stop state and masks.
    require(peers[0].kick(16, 0), "host kick");
    wait_for(std::span(&peers[16], 1), [&] {return peers[16].stopped();}, "kick notice");
    masks(std::span(peers).first(16), 0xffff);
    require(!peers[1].send(Addr::relay_slot(16), data), "departed destination");
    require(peers[16].open(endpoint, code, false, opt) && !peers[16].ready() &&
            !peers[16].stopped() && peers[16].slot() == relay::kNoSlot && peers[16].present_mask() == 0 &&
            peers[16].take_slot_events().empty(), "reopen clears stale membership");
    masks(peers, 0x1ffff);
    all_pairs(peers, 2);
    peers[0].leave();
    const auto guests = std::span(peers).subspan(1);
    wait_for(guests, [&] {
        return std::none_of(guests.begin(), guests.end(), [](const auto& peer) {
            return peer.ready() || peer.present_mask() || peer.peer_present();
        });
    }, "host departure closes room");
    require(!peers[1].send(Addr::relay_slot(16), data), "offline host bars guest forwarding");
    require(peers[0].open(endpoint, code, true, opt), "host restart");
    masks(std::span(peers).first(1), 1);
    for (uint8_t i = 1; i < peers.size(); ++i) {
        require(peers[i].open(endpoint, code, false, opt), "guest after restart");
        masks(std::span(peers).first(i + 1), static_cast<uint32_t>((2u << i) - 1));
    }
    all_pairs(peers, 3);
    server.input.close();
    server.expect_exit(0);
}

// A deterministic scheduler clock tests host expiry without making the
// network test wait 15 s. All peers and room material are test-local.
void membership() {
    relay::RelayCore core;
    std::vector<relay::RelayCore::Out> replies;
    const auto id = net::derive_room_secrets(net::generate_room_code()).room_id;
    const auto host = net::Endpoint::loopback(21001);
    const auto a = net::Endpoint::loopback(21002);
    const auto b = net::Endpoint::loopback(21003);
    const auto other = net::Endpoint::loopback(21004);
    auto give = [&](const net::Endpoint& ep, const auto& packet, uint32_t now = 10) {
        replies.clear();
        core.on_datagram(ep, packet, now, replies);
    };
    auto join = [&](auto ep, relay::Role role, uint64_t token) {
        auto frame = relay::encode_join_v2(id, role, 8, token);
        frame[3] = relay::kVersionMesh;
        give(ep, frame);
    };
    join(host, relay::Role::Host, 0);
    require(core.rooms() == 0 && replies.size() == 1 && replies[0].bytes.size() == relay::kHeader + 8 &&
            relay::decode(replies[0].bytes)->type == relay::Type::Challenge, "no slot until confirmation");
    const auto h = core.token_for(host, id), one = core.token_for(a, id), two = core.token_for(b, id);
    join(host, relay::Role::Host, h);
    require(core.rooms() == 1 && replies.size() == 1, "confirmed host");
    give(other, relay::encode_join(id, relay::Role::Guest));
    require(replies.empty(), "v1 cannot join v3");
    give(other, relay::encode_join_v2(id, relay::Role::Guest, 1, 0));
    require(replies.empty(), "v2 cannot join v3");
    join(a, relay::Role::Guest, one);
    join(b, relay::Role::Guest, two);
    join(a, relay::Role::Host, one);
    require(replies.empty(), "guest cannot change into host");
    auto datagram = [&](uint64_t token, uint8_t slot) {
        std::vector<uint8_t> body(11 + net::RoomCipher::kOverhead);
        for (int i = 0; i < 8; ++i) body[i] = static_cast<uint8_t>(token >> (8 * i));
        body[8] = slot;
        return relay::encode(relay::Type::Data, id, body, relay::kVersionMesh);
    };
    give(a, datagram(0, 2));
    require(replies.empty(), "missing confirmation");
    give(a, datagram(one, 1));
    require(replies.empty(), "no self routing");
    give(a, datagram(one, relay::kAllGuests));
    require(replies.empty(), "guest cannot broadcast");
    give(a, datagram(one, 2), 5000);
    require(replies.size() == 1 && replies[0].to == b && relay::decode(replies[0].bytes)->body[0] == 1,
            "relay-assigned source");
    give(b, datagram(two, 1), 5001);
    require(replies.size() == 1 && replies[0].to == a, "reverse route");
    give(a, datagram(one, 2), 10 + relay::RelayCore::kSlotTimeoutMs);
    require(replies.empty(), "no forwarding between live guests of a timed-out host");
    core.expire(10 + relay::RelayCore::kSlotTimeoutMs, replies);
    require(core.rooms() == 0, "expired host frees every slot");
    give(host, relay::encode_join(id, relay::Role::Host));
    require(core.rooms() == 1 && replies.size() == 1, "legacy host");
    join(other, relay::Role::Guest, core.token_for(other, id));
    require(replies.empty(), "v3 cannot join legacy");
}

// Distinct local ports stand in for people sharing the same public IPv4.
// Begin near the 32-bit clock wrap so the timeout cannot rely on absolute time.
void same_address(uint8_t version, bool sweep = false) {
    relay::RelayCore core;
    std::vector<relay::RelayCore::Out> out;
    const auto id = net::derive_room_secrets(net::generate_room_code()).room_id;
    const bool mesh = version == relay::kVersionMesh;
    const uint8_t guests = mesh ? 16 : 1;
    constexpr uint32_t start = 0xfffff800u;
    auto join = [&](uint8_t port_index, uint32_t elapsed, relay::Status status, uint8_t slot) {
        const auto ep = net::Endpoint::loopback(static_cast<uint16_t>(22001 + port_index));
        const auto role = port_index == 0 ? relay::Role::Host : relay::Role::Guest;
        auto frame = version == relay::kVersion ? relay::encode_join(id, role)
                     : relay::encode_join_v2(id, role, guests, core.token_for(ep, id));
        frame[3] = version;
        out.clear();
        core.on_datagram(ep, frame, start + elapsed, out);
        unsigned replies = 0;
        for (const auto& message : out) {
            if (message.to != ep) continue;
            const auto reply = relay::decode(message.bytes);
            if (!reply || reply->type != relay::Type::JoinAck) continue;
            ++replies;
            require(reply->version == version && !reply->body.empty() &&
                    reply->body[0] == static_cast<uint8_t>(status), "same-IP admission deadline");
            if (version != relay::kVersion)
                require(reply->body.size() >= 2 && reply->body[1] == slot, "same-IP assigned wrong slot");
        }
        require(replies == 1, "missing same-IP verdict");
    };
    for (uint8_t i = 0; i <= guests; ++i) join(i, 0, relay::Status::Ok, i);
    join(17, 2999, relay::Status::RoomFull, relay::kNoSlot);
    if (!mesh) {
        join(17, 3000, relay::Status::Ok, 1); // Preserve legacy port rebinding.
        return;
    }
    join(17, 3000, relay::Status::RoomFull, relay::kNoSlot);
    // Keep everyone except seat sixteen alive. Neither a sweep nor an incoming
    // Join should make that slot available one millisecond before expiry.
    for (uint8_t i = 0; i < guests; ++i) join(i, 14999, relay::Status::Ok, i);
    out.clear();
    core.expire(start + 14999u, out);
    require(out.empty(), "premature slot expiry");
    join(17, 14999, relay::Status::RoomFull, relay::kNoSlot);
    if (sweep) {
        out.clear();
        core.expire(start + 15000u, out);
        require(out.size() == 16, "seat sixteen expiry notifications");
    }
    join(17, 15000, relay::Status::Ok, 16);
    join(16, 15001, relay::Status::RoomFull, relay::kNoSlot);
}

void budgets() {
    relay::RelayCore core;
    std::vector<relay::RelayCore::Out> replies;
    const auto id = net::derive_room_secrets(net::generate_room_code()).room_id;
    auto give = [&](const net::Endpoint& ep, const auto& packet, uint32_t now) {
        replies.clear();
        const auto before = core.stats().rate_limited;
        core.on_datagram(ep, packet, now, replies);
        return core.stats().rate_limited == before;
    };
    const auto host = net::Endpoint::loopback(21101);
    const auto guest = net::Endpoint::loopback(21102);
    const auto second = net::Endpoint::loopback(21103);
    for (auto ep : {host, guest, second}) {
        const auto role = ep == host ? relay::Role::Host : relay::Role::Guest;
        auto join = relay::encode_join_v2(id, role, 8, core.token_for(ep, id));
        join[3] = relay::kVersionMesh;
        require(give(ep, join, 1000) && !replies.empty(), "verified seat");
    }
    auto packet = [&](const auto& source, uint8_t dst, bool proof = true) {
        std::vector<uint8_t> body(11 + net::RoomCipher::kOverhead);
        const auto token = proof ? core.token_for(source, id) : 0;
        for (int i = 0; i < 8; ++i) body[i] = static_cast<uint8_t>(token >> (8 * i));
        body[8] = dst;
        return relay::encode(relay::Type::Data, id, body, relay::kVersionMesh);
    };
    auto consume = [&](const auto& peer, const auto& body, uint32_t now, int allowed, size_t copies) {
        for (int i = 0; i < allowed; ++i)
            require(give(peer, body, now) && replies.size() == copies, "budget or fanout mismatch");
        require(!give(peer, body, now) && replies.empty(), "over-quota packet");
    };
    // Legacy and unoccupied endpoints, including one with a valid return token.
    const auto outsider = net::Endpoint::loopback(21104);
    const auto old = net::Endpoint::loopback(21105);
    consume(outsider, packet(outsider, 1), 1000, 800, 0);
    consume(outsider, packet(outsider, 1), 1125, 50, 0);
    consume(old, relay::encode(relay::Type::Data, id), 1000, 800, 0);
    consume(old, relay::encode(relay::Type::Data, id), 1125, 50, 0);
    // A real seat with invalid proof uses the original bucket (one Join spent).
    consume(guest, packet(guest, 2, false), 1000, 799, 0);
    consume(guest, packet(guest, 2, false), 1125, 50, 0);
    // The separate data budget replenishes 800 in 125 ms. Broadcast costs two.
    consume(guest, packet(guest, 2), 1125, 2048, 1);
    consume(guest, packet(guest, 2), 1250, 800, 1);
    consume(host, packet(host, relay::kAllGuests), 1250, 1024, 2);
    consume(host, packet(host, relay::kAllGuests), 1375, 400, 2);
    consume(second, packet(second, 1), 1375, 2048, 1);
}
} // namespace

int wmain(int argc, wchar_t** argv) {
    if ((argc != 2 && argc != 3) || !net::startup()) return 1;
    struct Cleanup { ~Cleanup() { net::cleanup(); } } cleanup;
    try {
        if (argc == 3) {
            const auto mode = std::wstring_view(argv[2]);
            if (mode == L"--load") mesh(argv[1], 150);
            else if (mode == L"--peak") mesh(argv[1], 400);
            else return 1;
            return 0;
        }
        if (std::wstring_view(argv[1]) == L"--binding") {
            bindings();
            std::puts("PASS  IPv4 and port parsing, wildcard host isolation across v1, v2, v3 (no sockets)");
            return 0;
        }
        membership();
        same_address(relay::kVersion);
        same_address(relay::kVersionRooms);
        same_address(relay::kVersionMesh);
        same_address(relay::kVersionMesh, true);
        budgets();
        exercise(argv[1]);
        mesh(argv[1]);
        std::puts("PASS  legacy, 17 encrypted endpoints, 3 x 272 unicasts, capacity, kick, restart, shutdown");
        return 0;
    } catch (const std::exception& e) {
        std::fprintf(stderr, "FAIL  %s\n", e.what());
        return 1;
    }
}

