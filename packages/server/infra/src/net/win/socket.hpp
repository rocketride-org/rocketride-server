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

#pragma once

namespace rocketride::net {

// This class implements the lowest level of the socket
class Socket final {
public:
    static constexpr auto LogLevel = Lvl::Socket;

    ~Socket() noexcept { close(); }

    // Send data on a socket
    Error write(memory::DataView<const uint8_t> data) noexcept {
        while (data) {
            LOGT("Write", data);

            // Send it
            auto sentSize =
                ::send(m_hSocket, data.cast<char>(), data.sizeAs<int>(), 0);

            // If it had an error, stop
            if (sentSize == SOCKET_ERROR)
                return APERRT(::WSAGetLastError(), "send", data.size());

            data.consumeSlice(sentSize);
        }

        return {};
    }

    // Recv data form a socket
    Error read(BufferView data) const noexcept {
        while (data) {
            // Receive as much as we can
            auto recvSize =
                ::recv(m_hSocket, data.cast<char>(), data.sizeAs<int>(), 0);

            if (recvSize == SOCKET_ERROR)
                return APERRT(::WSAGetLastError(), "recv", data.size());

            if (recvSize == 0) {
                LOGT("Peer connection closed");
                break;
            }

            LOGT("Read", data.slice(recvSize));

            data.consumeSlice(recvSize);
        }
        return {};
    }

    // Open a socket to the given address
    Error connect(const Text &address, uint16_t port,
                  const json::Value &options = {}) const noexcept {
        LOGT("Connecting to: {}:{}", address, port);

        // Setup the getaddrinfo params
        struct addrinfo hints;
        memset(&hints, 0, sizeof(hints));
        hints.ai_family = AF_UNSPEC;
        hints.ai_socktype = SOCK_STREAM;
        hints.ai_protocol = IPPROTO_TCP;

        // Resolve the server address and port
        struct addrinfo *result = nullptr;
        if (auto socketStatus =
                ::getaddrinfo(address, _ts(port), &hints, &result))
            return APERRT(socketStatus, "Unable to getaddrinfo");
        auto guard =
            util::Scope{[&result]() noexcept { ::freeaddrinfo(result); }};

        // getaddrinfo returns a list of addresses (AF_UNSPEC, so IPv6 and
        // IPv4 both). Try each in order until one connects, as the unx
        // Socket does: on a host whose DNS lists an AAAA record first while
        // IPv6 is routed but dead, the first address fails with
        // WSAEHOSTUNREACH and a later IPv4 address works. Each failed
        // attempt closes its own socket and keeps its error; if every
        // address fails, the last attempt's error is returned. The last one
        // is the final fallback (the IPv4 address on a dual-stack host), so
        // it says why the address most likely to work did not; the earlier
        // failures are each logged as they happen
        Error ccode;
        SOCKET hSocket = INVALID_SOCKET;
        for (auto rp = result; rp != nullptr; rp = rp->ai_next) {
            // Name this numeric address for the log
            char host[INET6_ADDRSTRLEN] = {};
            ::getnameinfo(rp->ai_addr, (socklen_t)rp->ai_addrlen, host,
                          (DWORD)sizeof(host), nullptr, 0, NI_NUMERICHOST);

            // Create a SOCKET for connecting to this address
            hSocket = ::socket(rp->ai_family, rp->ai_socktype, rp->ai_protocol);

            // Check to make sure it opened - if not, try the next address
            if (hSocket == INVALID_SOCKET) {
                ccode = APERRT(::WSAGetLastError(), "Unable to open socket",
                               address, port);
                LOGT("Unable to open socket for", TextView{host}, port, ccode);
                continue;
            }

            // Connect it
            if (::connect(hSocket, rp->ai_addr, (int)rp->ai_addrlen)) {
                // Get the error code before closesocket can replace it - if
                // it indicates no error, then set it to one
                auto code = ::WSAGetLastError();
                if (!code) code = WSAEHOSTUNREACH;

                // Close this attempt's socket
                ::closesocket(hSocket);
                hSocket = INVALID_SOCKET;

                // Keep the error and try the next address
                ccode = APERRT(code, "Unable to connect socket", address, port);
                LOGT("Unable to connect to", TextView{host}, port, ccode);
                continue;
            }

            // Connected
            LOGT("Connected to", TextView{host}, port);
            break;
        }

        // If no address connected, return the last attempt's error (an
        // empty list cannot keep one, so name the host as unreachable)
        if (hSocket == INVALID_SOCKET) {
            if (!ccode)
                ccode = APERRT(WSAEHOSTUNREACH, "Unable to connect socket",
                               address, port);
            return ccode;
        }

        // Keep the connected socket
        m_hSocket = hSocket;

        // Release the address info
        guard.exec();

        // Set a long timeout for tcp
        int iResult;
        DWORD timeout = 5 * 60;

        DWORD setParam = timeout;
        iResult = ::setsockopt(m_hSocket, IPPROTO_TCP, TCP_MAXRT,
                               (char *)&setParam, sizeof(setParam));
        if (iResult == SOCKET_ERROR)
            LOGT("Failed to set socket option",
                 Error{WSAGetLastError(), _location});

        // Get the size actually set
        DWORD getParam;
        int optLen = sizeof(getParam);
        iResult = ::getsockopt(m_hSocket, IPPROTO_TCP, TCP_MAXRT,
                               (char *)&getParam, &optLen);
        if (iResult == SOCKET_ERROR)
            LOGT("Failed to get option", Error{WSAGetLastError(), _location});

        // Verify timeout us correct
        if (getParam != timeout)
            LOGT("Timeout not set properly",
                 Error{WSAGetLastError(), _location});

        return {};
    }

    // Close a socket
    void close() const noexcept {
        // If the socket is not open, done
        if (m_hSocket == INVALID_SOCKET) return;

        // Flush - preserve error, only set if we got an error directly
        ::shutdown(m_hSocket, SD_BOTH);

        // Close socket - preserve error, only set if we got an error directly
        ::closesocket(m_hSocket);

        // Clear the socket
        m_hSocket = INVALID_SOCKET;
    }

private:
    // Holds the socket handle
    mutable SOCKET m_hSocket = INVALID_SOCKET;
};

}  // namespace rocketride::net
