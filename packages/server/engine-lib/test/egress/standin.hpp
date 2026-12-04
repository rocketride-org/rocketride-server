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
// The relay's requests pass R310's target guard first, copied rule for rule
// (ai.egress.target): an absolute-form http target at the stand-in's own
// authority (127.0.0.1:<port> or localhost:<port>) is rewritten to origin
// form, and any other target, or a Host header naming anything else, is
// refused 400 bad_target with x-rr-proxy: refused, never reaching the
// handler (the request is recorded with `refusal` set).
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

#include <optional>
#include <set>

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

    /// The target exactly as sent: an absolute-form one before the stand-in
    /// rewrote it to origin form in target, path and query (R310)
    Text sent;

    /// How many Host headers it carried (headers keeps the last)
    size_t hostHeaders = 0;

    /// Why the stand-in refused it as R310's target guard does (400
    /// bad_target, the handler never asked), or empty when it was served
    Text refusal;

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

    /// Close the connection without any answer, as a reset or a dead
    /// destination does: the client sees a transport failure, not a status
    bool drop = false;
};

//-------------------------------------------------------------------------
/// @details
///		The stand-in proxy; serves from construction to destruction
//-------------------------------------------------------------------------
class StandInProxy {
public:
    using Handler = std::function<StandInReply(const StandInRequest &)>;

    /// R310's refusal sentences (target.py FOREIGN_TARGET, HOST_DISAGREES,
    /// FOREIGN_HOST)
    static constexpr const char *ForeignTarget =
        "The request target is not one of this proxy's own paths: the proxy "
        "is not a forward proxy";
    static constexpr const char *HostDisagrees =
        "The request's Host header names another authority than its target "
        "does";
    static constexpr const char *ForeignHost =
        "The request's Host header does not name this proxy";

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
        request.sent = request.target;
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
            if (name == "host") ++request.hostHeaders;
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

    //---------------------------------------------------------------------
    // R310's target guard (packages/ai/src/ai/egress/target.py), copied
    // rule for rule so the stand-in never accepts more than the proxy:
    // an origin-form target passes when its Host (if any) names this
    // listener; an absolute-form http target at this listener's own
    // authority, with no userinfo, is rewritten to origin form when its
    // Host (if any) names that same authority; anything else is refused
    // 400 bad_target with the proxy's refusal header. The listener's own
    // authorities are those R310 gives a spawn listener: the engine's host
    // (127.0.0.1) and localhost, each at the bound port. A CONNECT and the
    // requests inside its tunnel are the open-egress listener's and the
    // destination's, never judged by it
    //---------------------------------------------------------------------

    /// An authority as (host, port), as an http authority (port 80
    /// when none is written)
    using Authority = std::pair<Text, int>;

    /// The listener's own authorities
    std::set<Authority> own() const {
        return {{"127.0.0.1", m_port}, {"localhost", m_port}};
    }

    /// target.py _split_authority: (host lower case, port or -1 when none
    /// is written), or nothing when it does not parse or has userinfo
    static std::optional<std::pair<Text, int>> splitAuthority(TextView view) {
        const Text text{view};

        // Step 1: userinfo is never accepted, so it never parses
        if (text.empty() || text.find('@') != Text::npos) return {};

        // Step 2: the host, bracketed for IPv6
        Text host;
        Text rest;
        if (text.front() == '[') {
            auto end = text.find(']');
            if (end == Text::npos) return {};
            host = text.substr(1, end - 1);
            rest = text.substr(end + 1);
            in6_addr address{};
            if (::inet_pton(AF_INET6, host.c_str(), &address) != 1) return {};
        } else {
            auto colon = text.find(':');
            host = text.substr(0, colon);
            if (colon != Text::npos) rest = text.substr(colon);
            if (host.empty()) return {};
            for (unsigned char chr : host)
                if (!std::isalnum(chr) &&
                    Text{"-._~!$&'()*+,;="}.find((char)chr) == Text::npos)
                    return {};
        }
        std::transform(host.begin(), host.end(), host.begin(),
                       [](unsigned char c) { return (char)std::tolower(c); });

        // Step 3: the port, when one is written: 1 to 5 digits, 1 to 65535
        if (rest.empty()) return std::pair<Text, int>{host, -1};
        auto digits = rest.substr(1);
        if (rest.front() != ':' || digits.empty() || digits.size() > 5)
            return {};
        for (unsigned char chr : digits)
            if (!std::isdigit(chr)) return {};
        int port = std::stoi(Text{digits});
        if (port <= 0 || port >= 65536) return {};
        return std::pair<Text, int>{host, port};
    }

    /// target.py parse_authority: http's 80 when no port is written
    static std::optional<Authority> parseAuthority(TextView text) {
        auto split = splitAuthority(text);
        if (!split) return {};
        return Authority{split->first, split->second < 0 ? 80 : split->second};
    }

    /// target.py _host_agrees: no Host agrees; more than one does not; one
    /// with a port names one of the authorities exactly; one with none
    /// names one of their hosts (the port being the socket's)
    static bool hostAgrees(const StandInRequest &request,
                           const std::set<Authority> &authorities) {
        if (!request.hostHeaders) return true;
        if (request.hostHeaders > 1) return false;
        auto split = splitAuthority(request.header("host"));
        if (!split) return false;
        if (split->second < 0) {
            for (const auto &[host, port] : authorities)
                if (host == split->first) return true;
            return false;
        }
        return authorities.count(Authority{split->first, split->second}) != 0;
    }

    /// TargetGuard: rewrites an own absolute-form target to origin form in
    /// place, and returns why the request is refused, or nothing when it
    /// goes on
    std::optional<Text> guardTarget(StandInRequest &request) const {
        // Step 1: origin form goes on as it is, when its Host names this proxy
        if (!request.path.empty() && request.path.front() == '/') {
            if (!hostAgrees(request, own())) return Text{ForeignHost};
            return {};
        }

        // Step 2: http (any case), at one of the own authorities, with no
        // userinfo; authority and asterisk form match no scheme
        const Text &target = request.path;
        size_t at = 0;
        if (target.empty() || !std::isalpha((unsigned char)target[0]))
            return Text{ForeignTarget};
        while (at < target.size() &&
               (std::isalnum((unsigned char)target[at]) || target[at] == '+' ||
                target[at] == '.' || target[at] == '-'))
            ++at;
        if (target.compare(at, 3, "://") != 0) return Text{ForeignTarget};
        Text scheme{target.substr(0, at)};
        std::transform(scheme.begin(), scheme.end(), scheme.begin(),
                       [](unsigned char c) { return (char)std::tolower(c); });
        if (scheme != "http") return Text{ForeignTarget};
        Text rest{target.substr(at + 3)};
        auto slash = rest.find('/');
        Text authorityText{rest.substr(0, slash == Text::npos ? rest.size() : slash)};
        Text path{slash == Text::npos ? std::string{"/"} : rest.substr(slash)};
        auto authority = parseAuthority(authorityText);
        if (!authority || !own().count(*authority)) return Text{ForeignTarget};

        // Step 3: a Host names that same authority, or it is refused
        if (!hostAgrees(request, {*authority})) return Text{HostDisagrees};

        // Step 4: origin form, the path as sent, the query kept
        request.path = path;
        request.target =
            request.query.empty() ? path : _ts(path, "?", request.query);
        return {};
    }

    /// R310's refusal (http_relay._error(400, 'bad_target', sentence))
    static StandInReply badTarget(const Text &sentence) {
        return StandInReply{
            400,
            {{"Content-Type", "application/json"}, {"x-rr-proxy", "refused"}},
            _ts(R"({"error":"bad_target","message":")", sentence, R"("})")};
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

            // R310's target guard, on the relay's requests only: a CONNECT
            // is the open-egress listener's, a tunnelled request the
            // destination's
            if (!tunnelled && request.method != "CONNECT")
                if (auto refused = guardTarget(request))
                    request.refusal = _mv(*refused);

            // Record it, and ask the handler what to answer (outside the
            // lock, so a handler may read requests()); a refused request
            // never reaches it, as R310 refuses before any routing
            Handler handler;
            {
                std::lock_guard guard{m_lock};
                m_requests.push_back(request);
                handler = m_handler;
            }
            StandInReply reply;
            if (request.refusal)
                reply = badTarget(request.refusal);
            else if (handler)
                reply = handler(request);

            // A dropped request gets no answer: the connection just closes
            if (reply.drop) return;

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
