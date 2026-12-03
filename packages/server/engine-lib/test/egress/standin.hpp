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

//-----------------------------------------------------------------------------
// A stand-in egress proxy for the C++ tests: engtest, and nodetest, which
// hosts the C++ node libraries (its include path has this tree).
//
// An HTTP/1.1 server on a free 127.0.0.1 port, in this process, on raw
// sockets (no HTTP.sys URL reservation, no Python child). It records every
// request (method, path, query, headers with lower case names, body; a
// chunked body decoded) and answers each with what the test's handler
// returns, 200 with no body by default. Any method: GET, HEAD (no body
// sent), PUT, POST, DELETE. A CONNECT is recorded too; a 2xx answer opens
// the tunnel and the requests inside it are recorded with `tunnelled` set,
// so one stand-in plays both the proxy's relay (/h/<type>/...) and its
// open-egress listener with the destination behind it.
//
//     test::StandInProxy proxy{[](const test::StandInRequest &request) {
//         return test::StandInReply{200, {{"Content-Type", "application/xml"}},
//                                   "<ListBucketResult/>"};
//     }};
//     ... aim the client at proxy.url("/h/s3") ...
//     auto requests = proxy.requests();
//-----------------------------------------------------------------------------

#if ROCKETRIDE_PLAT_WIN
    #pragma comment(lib, "Ws2_32.lib")
#else
    #include <arpa/inet.h>
    #include <cerrno>
    #include <fcntl.h>
    #include <netinet/in.h>
    #include <poll.h>
    #include <sys/socket.h>
    #include <unistd.h>
#endif

namespace engine::test {

//-------------------------------------------------------------------------
/// @details
///		One request as the stand-in received it
//-------------------------------------------------------------------------
struct StandInRequest {
    /// GET, PUT, CONNECT, ...
    Text method;

    /// The request target as sent: path?query, or host:port for a CONNECT
    Text target;

    /// The target before any "?"
    Text path;

    /// The target after the "?", as sent (not decoded)
    Text query;

    /// The headers, names lower case (the last of a repeated one)
    std::map<Text, Text> headers;

    /// The body, a chunked one decoded
    Text body;

    /// Whether it came inside a CONNECT tunnel
    bool tunnelled = false;

    /// A header's value, or empty when it was not sent
    Text header(TextView name) const {
        Text lower{name};
        std::transform(lower.begin(), lower.end(), lower.begin(),
                       [](unsigned char c) { return (char)std::tolower(c); });
        auto found = headers.find(lower);
        return found == headers.end() ? Text{} : found->second;
    }

    /// Whether a header was sent
    bool has(TextView name) const {
        Text lower{name};
        std::transform(lower.begin(), lower.end(), lower.begin(),
                       [](unsigned char c) { return (char)std::tolower(c); });
        return headers.count(lower) != 0;
    }

    /// Whether a header's comma-separated list holds token as a whole
    /// element, compared without case (Transfer-Encoding: gzip, chunked;
    /// Connection: keep-alive, Close)
    bool hasToken(TextView name, TextView token) const {
        const Text value = header(name);
        const char *data = value.data();
        size_t at = 0;
        while (at <= value.size()) {
            size_t end = value.find(',', at);
            if (end == Text::npos) end = value.size();

            // The element between at and end, its spaces and tabs trimmed
            size_t first = at;
            size_t last = end;
            while (first < last && (data[first] == ' ' || data[first] == '\t'))
                ++first;
            while (last > first && (data[last - 1] == ' ' || data[last - 1] == '\t'))
                --last;

            if (last - first == token.size()) {
                bool same = true;
                for (size_t i = 0; i < token.size() && same; ++i)
                    same = std::tolower((unsigned char)data[first + i]) ==
                           std::tolower((unsigned char)token[i]);
                if (same) return true;
            }
            at = end + 1;
        }
        return false;
    }

    /// The query's name=value pairs, as sent (a name alone has an empty
    /// value)
    std::map<Text, Text> params() const {
        std::map<Text, Text> pairs;
        size_t at = 0;
        while (at <= query.size() && !query.empty()) {
            auto end = query.find('&', at);
            if (end == Text::npos) end = query.size();
            auto pair = query.substr(at, end - at);
            if (!pair.empty()) {
                auto equals = pair.find('=');
                if (equals == Text::npos)
                    pairs[pair] = "";
                else
                    pairs[pair.substr(0, equals)] = pair.substr(equals + 1);
            }
            at = end + 1;
        }
        return pairs;
    }
};

//-------------------------------------------------------------------------
/// @details
///		What the stand-in answers one request with. Content-Length is
///		added from the body
//-------------------------------------------------------------------------
struct StandInReply {
    int status = 200;
    std::vector<std::pair<Text, Text>> headers;
    Text body;

    /// Send the body in pieces of this many bytes, a millisecond apart, as
    /// a slow destination does (0: all at once). A client that stops
    /// reading part way then shows in cutReplies(), which loopback buffers
    /// would otherwise hide
    size_t pace = 0;
};

//-------------------------------------------------------------------------
/// @details
///		The stand-in proxy; serves from construction to destruction
//-------------------------------------------------------------------------
class StandInProxy {
public:
    using Handler = std::function<StandInReply(const StandInRequest &)>;

#if ROCKETRIDE_PLAT_WIN
    using Socket = SOCKET;
    static constexpr Socket NoSocket = INVALID_SOCKET;
#else
    using Socket = int;
    static constexpr Socket NoSocket = -1;
#endif

    /// Listens on a free 127.0.0.1 port and serves on its own threads
    explicit StandInProxy(Handler handler = {}) : m_handler(_mv(handler)) {
#if ROCKETRIDE_PLAT_WIN
        WSADATA data;
        WSAStartup(MAKEWORD(2, 2), &data);
#endif
        m_listener = ::socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        if (m_listener == NoSocket) return;

        sockaddr_in address{};
        address.sin_family = AF_INET;
        address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        address.sin_port = 0;
        if (::bind(m_listener, _reCast<sockaddr *>(&address),
                   sizeof(address)) != 0 ||
            ::listen(m_listener, 16) != 0) {
            closeSocket(m_listener);
            m_listener = NoSocket;
            return;
        }

#if ROCKETRIDE_PLAT_WIN
        int length = sizeof(address);
#else
        socklen_t length = sizeof(address);
#endif
        ::getsockname(m_listener, _reCast<sockaddr *>(&address), &length);

        // A non-blocking listener: an accept with nothing pending returns
        // at once to the stop check rather than blocking the acceptor
        if (!setBlocking(m_listener, false)) {
            closeSocket(m_listener);
            m_listener = NoSocket;
            return;
        }
        m_port = ntohs(address.sin_port);
        m_acceptor = std::thread([this] { acceptLoop(); });
    }

    /// Stops serving: every thread is joined and every socket closed. Each
    /// open client connection is shut down first, so a worker blocked
    /// sending a reply its client stopped reading returns instead of
    /// holding the join
    ~StandInProxy() {
        m_stop = true;
        if (m_acceptor.joinable()) m_acceptor.join();
        std::vector<std::thread> workers;
        {
            std::lock_guard guard{m_lock};
            workers = _mv(m_workers);
            for (auto client : m_clients) shutdownSocket(client);
        }
        for (auto &worker : workers)
            if (worker.joinable()) worker.join();
        if (m_listener != NoSocket) closeSocket(m_listener);
#if ROCKETRIDE_PLAT_WIN
        WSACleanup();
#endif
    }

    StandInProxy(const StandInProxy &) = delete;
    StandInProxy &operator=(const StandInProxy &) = delete;

    /// Whether it is listening
    explicit operator bool() const noexcept { return m_port != 0; }

    /// The port it listens on
    int port() const noexcept { return m_port; }

    /// http://127.0.0.1:<port><path>
    Text url(TextView path = {}) const {
        return _ts("http://127.0.0.1:", m_port, path);
    }

    /// Answer every request from now on with what this handler returns
    void reply(Handler handler) {
        std::lock_guard guard{m_lock};
        m_handler = _mv(handler);
    }

    /// Every request received so far, in arrival order
    std::vector<StandInRequest> requests() const {
        std::lock_guard guard{m_lock};
        return m_requests;
    }

    /// Forget the requests received so far
    void clear() {
        std::lock_guard guard{m_lock};
        m_requests.clear();
    }

    /// How many replies the client cut off, closing the connection before
    /// all of the reply was sent
    int cutReplies() const noexcept { return m_cutReplies; }

private:
    /// Closes a socket
    static void closeSocket(Socket socket) noexcept {
#if ROCKETRIDE_PLAT_WIN
        ::closesocket(socket);
#else
        ::close(socket);
#endif
    }

    /// Ends both directions of a connection: a send or recv blocked on it
    /// returns. The socket stays open until its worker closes it
    static void shutdownSocket(Socket socket) noexcept {
#if ROCKETRIDE_PLAT_WIN
        ::shutdown(socket, SD_BOTH);
#else
        ::shutdown(socket, SHUT_RDWR);
#endif
    }

    /// Puts a socket in blocking (or non-blocking) mode
    static bool setBlocking(Socket socket, bool blocking) noexcept {
#if ROCKETRIDE_PLAT_WIN
        u_long nonBlocking = blocking ? 0UL : 1UL;
        return ::ioctlsocket(socket, FIONBIO, &nonBlocking) == 0;
#else
        int flags = ::fcntl(socket, F_GETFL, 0);
        if (flags < 0) return false;
        flags = blocking ? (flags & ~O_NONBLOCK) : (flags | O_NONBLOCK);
        return ::fcntl(socket, F_SETFL, flags) == 0;
#endif
    }

    /// Whether the last socket call failed only because nothing was ready
    static bool wouldBlock() noexcept {
#if ROCKETRIDE_PLAT_WIN
        return ::WSAGetLastError() == WSAEWOULDBLOCK;
#else
        return errno == EWOULDBLOCK || errno == EAGAIN;
#endif
    }

    /// Waits up to 50 ms for a socket to have something to read
    static bool readable(Socket socket) noexcept {
#if ROCKETRIDE_PLAT_WIN
        fd_set set;
        FD_ZERO(&set);
        FD_SET(socket, &set);
        timeval wait{0, 50 * 1000};
        return ::select((int)socket + 1, &set, nullptr, nullptr, &wait) > 0;
#else
        pollfd descriptor{};
        descriptor.fd = socket;
        descriptor.events = POLLIN;
        return ::poll(&descriptor, 1, 50) > 0;
#endif
    }

    /// Accepts connections until stopped, each served on its own thread
    void acceptLoop() {
        while (!m_stop) {
            if (!readable(m_listener)) continue;
            auto client = ::accept(m_listener, nullptr, nullptr);
            if (client == NoSocket) {
                // EWOULDBLOCK / EAGAIN (WSAEWOULDBLOCK): nothing pending
                // after all, the listener being non-blocking; straight back
                // to the stop check. Any other failure (a connection reset
                // before it was accepted) pauses first, so it cannot spin
                if (!wouldBlock())
                    std::this_thread::sleep_for(std::chrono::milliseconds(10));
                continue;
            }

            // The workers read and write blocking: an accepted socket
            // inherits non-blocking mode from the listener on Windows (and
            // the BSDs), so it is set blocking explicitly
            if (!setBlocking(client, true)) {
                closeSocket(client);
                continue;
            }
#ifdef SO_NOSIGPIPE
            // macOS has no MSG_NOSIGNAL; a cut connection must not signal
            int on = 1;
            ::setsockopt(client, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof(on));
#endif
            // Tracked while open, so the destructor can shut it down; it
            // leaves the set and closes under the lock, so the destructor
            // never touches a closed (and maybe reused) socket
            std::lock_guard guard{m_lock};
            m_clients.insert(client);
            m_workers.emplace_back([this, client] {
                serve(client);
                std::lock_guard closing{m_lock};
                m_clients.erase(client);
                closeSocket(client);
            });
        }
    }

    /// Reads more of the connection into buffer; false when it ended or
    /// the stand-in is stopping
    bool fill(Socket client, Text &buffer) {
        while (!m_stop) {
            if (!readable(client)) continue;
            char chunk[16 * 1024];
            auto got = ::recv(client, chunk, (int)sizeof(chunk), 0);
            if (got <= 0) return false;
            buffer.append(TextView{chunk, (size_t)got});
            return true;
        }
        return false;
    }

    /// Sends all of text; false when the client has closed the connection
    /// (no SIGPIPE where the platform would raise one)
    static bool sendAll(Socket client, TextView text) {
#ifdef MSG_NOSIGNAL
        constexpr int flags = MSG_NOSIGNAL;
#else
        constexpr int flags = 0;
#endif
        while (!text.empty()) {
            auto sent = ::send(client, text.data(), (int)text.size(), flags);
            if (sent <= 0) return false;
            text.remove_prefix((size_t)sent);
        }
        return true;
    }

    /// Takes one CRLF-terminated line off the front of buffer
    bool takeLine(Socket client, Text &buffer, Text &line) {
        for (;;) {
            auto end = buffer.find("\r\n");
            if (end != Text::npos) {
                line = buffer.substr(0, end);
                buffer.erase(0, end + 2);
                return true;
            }
            if (!fill(client, buffer)) return false;
        }
    }

    /// Takes exactly count bytes off the front of buffer
    bool takeBytes(Socket client, Text &buffer, size_t count, Text &out) {
        while (buffer.size() < count)
            if (!fill(client, buffer)) return false;
        out.append(TextView{buffer.data(), count});
        buffer.erase(0, count);
        return true;
    }

    /// Reads one request; false when the connection ended
    bool readRequest(Socket client, Text &buffer, StandInRequest &request) {
        // A TLS handshake (a ClientHello record starts 0x16) is not HTTP:
        // this stand-in speaks plain HTTP only, so it closes at once rather
        // than wait for a line that never comes
        while (buffer.empty())
            if (!fill(client, buffer)) return false;
        if ((unsigned char)buffer[0] == 0x16) return false;

        // The request line
        Text line;
        do {
            if (!takeLine(client, buffer, line)) return false;
        } while (line.empty());
        auto space = line.find(' ');
        auto last = line.rfind(' ');
        if (space == Text::npos || last == space) return false;
        request.method = line.substr(0, space);
        request.target = line.substr(space + 1, last - space - 1);
        auto question = request.target.find('?');
        request.path = request.target.substr(0, question);
        if (question != Text::npos)
            request.query = request.target.substr(question + 1);

        // The headers
        for (;;) {
            if (!takeLine(client, buffer, line)) return false;
            if (line.empty()) break;
            auto colon = line.find(':');
            if (colon == Text::npos) continue;
            Text name = line.substr(0, colon);
            std::transform(name.begin(), name.end(), name.begin(),
                           [](unsigned char c) { return (char)std::tolower(c); });
            auto value = line.substr(colon + 1);
            auto first = value.find_first_not_of(" \t");
            auto end = value.find_last_not_of(" \t");
            request.headers[name] = first == Text::npos
                                        ? Text{}
                                        : Text{value.substr(first, end - first + 1)};
        }

        // A client waiting for leave to send its body gets it
        if (request.header("expect") == "100-continue")
            sendAll(client, "HTTP/1.1 100 Continue\r\n\r\n");

        // The body: chunked when Transfer-Encoding lists chunked (a whole
        // element, any case), else by its length
        if (request.hasToken("transfer-encoding", "chunked")) {
            for (;;) {
                if (!takeLine(client, buffer, line)) return false;
                auto size = std::strtoull(line.c_str(), nullptr, 16);
                if (!size) {
                    // Trailers, to the empty line
                    do {
                        if (!takeLine(client, buffer, line)) return false;
                    } while (!line.empty());
                    break;
                }
                if (!takeBytes(client, buffer, (size_t)size, request.body) ||
                    !takeLine(client, buffer, line))
                    return false;
            }
        } else if (request.has("content-length")) {
            auto size = std::strtoull(request.header("content-length").c_str(),
                                      nullptr, 10);
            if (!takeBytes(client, buffer, (size_t)size, request.body))
                return false;
        }
        return true;
    }

    /// The reason phrase for a status
    static TextView reason(int status) noexcept {
        switch (status) {
            case 100: return "Continue";
            case 200: return "OK";
            case 201: return "Created";
            case 202: return "Accepted";
            case 204: return "No Content";
            case 206: return "Partial Content";
            case 302: return "Found";
            case 400: return "Bad Request";
            case 401: return "Unauthorized";
            case 403: return "Forbidden";
            case 404: return "Not Found";
            case 407: return "Proxy Authentication Required";
            case 409: return "Conflict";
            case 500: return "Internal Server Error";
            case 502: return "Bad Gateway";
            default: return "Status";
        }
    }

    /// Serves one connection: request after request, a CONNECT's tunnel
    /// included, until it closes
    void serve(Socket client) {
        Text buffer;
        bool tunnelled = false;
        while (!m_stop) {
            StandInRequest request;
            if (!readRequest(client, buffer, request)) return;
            request.tunnelled = tunnelled;

            // Record it, and ask the handler what to answer (outside the
            // lock, so a handler may read requests())
            Handler handler;
            {
                std::lock_guard guard{m_lock};
                m_requests.push_back(request);
                handler = m_handler;
            }
            StandInReply reply;
            if (handler) reply = handler(request);

            // A CONNECT answered 2xx opens the tunnel: what follows on this
            // connection is the destination's, plain HTTP here
            if (request.method == "CONNECT" && !tunnelled) {
                if (reply.status >= 200 && reply.status < 300) {
                    if (!sendAll(client,
                                 "HTTP/1.1 200 Connection established\r\n\r\n"))
                        return;
                    tunnelled = true;
                    continue;
                }
            }

            // The reply. A HEAD gets no body, its length still given; a 204
            // gets neither a Content-Length nor a body (RFC 9110 8.6, 15.3.5)
            const bool noContent = reply.status == 204;
            Text head = _ts("HTTP/1.1 ", reply.status, " ",
                            reason(reply.status), "\r\n");
            bool hasLength = false;
            for (const auto &[name, value] : reply.headers) {
                Text lower{name};
                std::transform(lower.begin(), lower.end(), lower.begin(),
                               [](unsigned char c) { return (char)std::tolower(c); });
                if (lower == "content-length") {
                    if (noContent) continue;
                    hasLength = true;
                }
                head += _ts(name, ": ", value, "\r\n");
            }
            if (!hasLength && !noContent)
                head += _ts("Content-Length: ", reply.body.size(), "\r\n");
            // Connection lists close as a whole element, in any case
            const bool close = request.method == "CONNECT" ||
                               request.hasToken("connection", "close");
            if (close) head += "Connection: close\r\n";
            head += "\r\n";
            if (!sendAll(client, head)) {
                ++m_cutReplies;
                return;
            }
            if (request.method != "HEAD" && !noContent) {
                TextView body = reply.body;
                const size_t piece = reply.pace ? reply.pace : body.size();
                while (!body.empty()) {
                    TextView next{body.data(), std::min(piece, body.size())};
                    if (!sendAll(client, next) || m_stop) {
                        ++m_cutReplies;
                        return;
                    }
                    body.remove_prefix(next.size());
                    if (reply.pace && !body.empty())
                        std::this_thread::sleep_for(std::chrono::milliseconds(1));
                }
            }
            if (close) return;
        }
    }

    /// What each request is answered with
    Handler m_handler;

    /// Every request received, in arrival order
    std::vector<StandInRequest> m_requests;

    /// Guards the handler, the requests and the workers
    mutable std::mutex m_lock;

    /// The listening socket and its port
    Socket m_listener = NoSocket;
    int m_port = 0;

    /// Set to stop every thread
    std::atomic<bool> m_stop{false};

    /// Replies the client closed the connection on before they were sent
    std::atomic<int> m_cutReplies{0};

    /// The accepting thread, and one per connection
    std::thread m_acceptor;
    std::vector<std::thread> m_workers;

    /// The client connections open now (guarded by m_lock)
    std::set<Socket> m_clients;
};

}  // namespace engine::test
