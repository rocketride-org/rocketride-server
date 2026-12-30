// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

#include "test.h"

// Socket::connect must try every address getaddrinfo returns. "localhost"
// usually resolves to ::1 first, then 127.0.0.1, so a listener on 127.0.0.1
// alone is reachable only if connect falls through to the second address.
// The Windows connect once tried only the first address; the unx connect fell
// through but still returned the first address's error. Needs no internet:
// everything stays on loopback.

#if !ROCKETRIDE_PLAT_WIN
#include <arpa/inet.h>
#include <cerrno>
#include <netdb.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>
#endif

namespace rocketride::net {

//-----------------------------------------------------------------------------
// The few calls BSD sockets spell differently on Windows
//-----------------------------------------------------------------------------
namespace sockettest {

#if ROCKETRIDE_PLAT_WIN
using RawSocket = SOCKET;
inline constexpr RawSocket BadSocket = INVALID_SOCKET;
inline constexpr int ErrAddrInUse = WSAEADDRINUSE;
inline constexpr int ErrConnRefused = WSAECONNREFUSED;
inline constexpr int ErrTimedOut = WSAETIMEDOUT;

inline void closeRaw(RawSocket s) noexcept { ::closesocket(s); }

// Wait up to ms for a listener to have a connection to accept
inline int pollAccept(RawSocket s, int ms) noexcept {
    WSAPOLLFD pending = {};
    pending.fd = s;
    pending.events = POLLRDNORM;
    return ::WSAPoll(&pending, 1, ms);
}
#else
using RawSocket = int;
inline constexpr RawSocket BadSocket = -1;
inline constexpr int ErrAddrInUse = EADDRINUSE;
inline constexpr int ErrConnRefused = ECONNREFUSED;
inline constexpr int ErrTimedOut = ETIMEDOUT;

inline void closeRaw(RawSocket s) noexcept { ::close(s); }

// Wait up to ms for a listener to have a connection to accept
inline int pollAccept(RawSocket s, int ms) noexcept {
    pollfd pending = {};
    pending.fd = s;
    pending.events = POLLIN;
    return ::poll(&pending, 1, ms);
}
#endif

}  // namespace sockettest

TEST_CASE("net::Socket connect tries each resolved address") {
    using namespace rocketride::net;
    using namespace sockettest;

    auto logScope = test::enableTestLogging(Lvl::Socket);

    // Listen on 127.0.0.1 only, on an ephemeral port. Hold [::1] on the same
    // port bound but not listening, so a connect to ::1 fails for certain
    // (nothing else can listen there) and only the IPv4 listener can answer
    RawSocket listener = BadSocket;
    RawSocket blocker = BadSocket;
    util::Guard closeSockets{[&]() noexcept {
        if (listener != BadSocket) closeRaw(listener);
        if (blocker != BadSocket) closeRaw(blocker);
    }};

    uint16_t port = 0;
    bool haveIpv6 = true;
    for (int attempt = 0; attempt < 10 && !port; ++attempt) {
        // Drop the previous attempt's pair, if any
        if (listener != BadSocket) {
            closeRaw(listener);
            listener = BadSocket;
        }
        if (blocker != BadSocket) {
            closeRaw(blocker);
            blocker = BadSocket;
        }

        // The IPv4 listener on an ephemeral port
        listener = ::socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        REQUIRE(listener != BadSocket);

        sockaddr_in v4 = {};
        v4.sin_family = AF_INET;
        v4.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        v4.sin_port = 0;
        REQUIRE(::bind(listener, (sockaddr *)&v4, (socklen_t)sizeof(v4)) == 0);
        REQUIRE(::listen(listener, 1) == 0);

        socklen_t v4Len = (socklen_t)sizeof(v4);
        REQUIRE(::getsockname(listener, (sockaddr *)&v4, &v4Len) == 0);
        uint16_t candidate = ntohs(v4.sin_port);

        // The IPv6 blocker on [::1] and the same port
        blocker = ::socket(AF_INET6, SOCK_STREAM, IPPROTO_TCP);
        if (blocker == BadSocket) {
            // No IPv6 stack, so nothing can be reached on ::1 at all
            haveIpv6 = false;
            port = candidate;
            break;
        }

        sockaddr_in6 v6 = {};
        v6.sin6_family = AF_INET6;
        v6.sin6_addr.s6_addr[15] = 1;
        v6.sin6_port = htons(candidate);
        if (::bind(blocker, (sockaddr *)&v6, (socklen_t)sizeof(v6)) == 0) {
            port = candidate;
            break;
        }

        // Only a port already taken on ::1 is worth another pick
        if (rocketride::net::lastSocketError() == ErrAddrInUse) continue;

        // Any other failure (no ::1 address, say) means ::1 is not usable
        // here, so nothing can be reached there and no blocker is needed
        closeRaw(blocker);
        blocker = BadSocket;
        haveIpv6 = false;
        port = candidate;
    }
    REQUIRE(port != 0);

    // Resolve localhost the way Socket::connect does, to say what is proven
    addrinfo hints = {};
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_protocol = IPPROTO_TCP;

    addrinfo *resolved = nullptr;
    auto service = std::to_string(port);
    REQUIRE(::getaddrinfo("localhost", service.c_str(), &hints, &resolved) ==
            0);
    util::Guard freeResolved{[&]() noexcept { ::freeaddrinfo(resolved); }};
    REQUIRE(resolved != nullptr);

    bool laterIpv4 = false;
    for (auto rp = resolved->ai_next; rp != nullptr; rp = rp->ai_next)
        if (rp->ai_family == AF_INET) laterIpv4 = true;
    bool exercised = resolved->ai_family == AF_INET6 && laterIpv4;

    if (exercised) {
        // The first address is IPv6: prove it fails on its own, which is
        // exactly where the Windows connect used to stop, and the error the
        // unx connect used to return after falling through
        auto probe = ::socket(resolved->ai_family, resolved->ai_socktype,
                              resolved->ai_protocol);
        if (probe != BadSocket) {
            auto probeResult = ::connect(probe, resolved->ai_addr,
                                         (socklen_t)resolved->ai_addrlen);
            auto probeError = rocketride::net::lastSocketError();
            closeRaw(probe);
            REQUIRE(probeResult != 0);
            if (haveIpv6) {
                // Refused on Linux and Windows, timed out on macOS CI (#4233)
                CHECK((probeError == ErrConnRefused ||
                       probeError == ErrTimedOut));
            }
        }
        LOG(Test,
            "localhost resolves to IPv6 first and it fails; Socket::connect "
            "must fall through to the IPv4 address on port",
            port);
    } else {
        WARN(
            "localhost does not resolve IPv6 first then IPv4 here, so the "
            "fall-through past the first address is NOT exercised (first "
            "family "
            << resolved->ai_family << ", later IPv4 "
            << (laterIpv4 ? "yes" : "no") << ", IPv6 loopback "
            << (haveIpv6 ? "yes" : "no") << ")");
    }

    // Connect through the engine's socket class, by name
    Socket client;
    REQUIRE_NO_ERROR(client.connect("localhost", port));

    // Accept it, with a timeout so a wrong peer cannot hang the test
    REQUIRE(pollAccept(listener, 10000) == 1);

    RawSocket server = ::accept(listener, nullptr, nullptr);
    REQUIRE(server != BadSocket);
    util::Guard closeServer{[&]() noexcept { closeRaw(server); }};

    // A byte from the client reaches the IPv4 listener
    const uint8_t ping[1] = {'p'};
    REQUIRE_NO_ERROR(client.write(InputData{ping, sizeof(ping)}));

    char received = 0;
    REQUIRE(::recv(server, &received, 1, 0) == 1);
    REQUIRE(received == 'p');

    // And a byte from the server comes back
    REQUIRE(::send(server, "q", 1, 0) == 1);

    uint8_t reply[1] = {};
    REQUIRE_NO_ERROR(client.read(BufferView{reply, sizeof(reply)}));
    REQUIRE(reply[0] == 'q');
}

}  // namespace rocketride::net
