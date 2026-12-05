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

//-----------------------------------------------------------------------------
// The egress CONNECT client (E5, Status's decision D5): a pre-authenticated
// URL reached through the proxy's open-egress listener. The stand-in plays
// the listener and, once it answers the CONNECT, the destination behind it,
// so a test sees both what the proxy got and what the destination got.
//-----------------------------------------------------------------------------

#include "test.h"
#include "egress/standin.hpp"

namespace {

/// The engine's token, which only the CONNECT may carry
_const TextView TunnelToken = "SENTINEL-TUNNEL-TOKEN-71c2"_tv;

/// The secret a pre-authenticated URL carries in its query
_const TextView TunnelSecret = "SENTINEL-TEMPAUTH-3e9d"_tv;

/// The label the node's credential names
_const TextView TunnelLabel = "0123456789abcdef0123456789abcdef~sharepoint_1~"_tv;

/// Installs a proxy whose CONNECT listener is the stand-in
void tunnelInstall(int connectPort) {
    egress::uninstall();
    auto section = json::parse(
        _ts(R"({"egress": {"runtime": "spawn", "host": "127.0.0.1",
                           "ports": {"http": 7480, "connect": )",
            connectPort, R"(}, "token": ")", TunnelToken, R"("}})"));
    REQUIRE_NO_ERROR(section);
    REQUIRE_NO_ERROR(egress::install(*section));
}

/// The node's credential, as nodeCredential gives it
egress::NodeCredential tunnelCredential() {
    egress::NodeCredential credential;
    credential.url = "http://127.0.0.1:7480/h/microsoft";
    credential.label = TunnelLabel;
    credential.token = TunnelToken;
    credential.scheme = "http";
    return credential;
}

/// A pre-authenticated URL on the stand-in, its secret in the query
Text tunnelUrl(const test::StandInProxy &proxy, TextView path) {
    return proxy.url(_ts(path, "?tempauth=", TunnelSecret));
}

//-------------------------------------------------------------------------
/// @details
///		Saves environment variables, each one's presence and value, and
///		puts that exact state back when it goes out of scope, a failed
///		REQUIRE included: a variable that was absent is absent again. The
///		CRT holds no empty value on Windows (_putenv_s with "" removes the
///		variable), so there an empty one comes back absent, as getenv saw it
//-------------------------------------------------------------------------
class TunnelEnvGuard {
public:
    explicit TunnelEnvGuard(std::initializer_list<const char *> names) {
        for (auto name : names) {
            const char *value = std::getenv(name);
            m_saved.emplace_back(name, value ? std::optional<std::string>{value}
                                             : std::nullopt);
        }
    }

    ~TunnelEnvGuard() {
        for (auto saved = m_saved.rbegin(); saved != m_saved.rend(); ++saved) {
            if (saved->second)
                set(saved->first.c_str(), saved->second->c_str());
            else
                unset(saved->first.c_str());
        }
    }

    TunnelEnvGuard(const TunnelEnvGuard &) = delete;
    TunnelEnvGuard &operator=(const TunnelEnvGuard &) = delete;

    /// Sets a variable
    static void set(const char *name, const char *value) {
#if ROCKETRIDE_PLAT_WIN
        _putenv_s(name, value);
#else
        setenv(name, value, 1);
#endif
    }

    /// Removes a variable
    static void unset(const char *name) {
#if ROCKETRIDE_PLAT_WIN
        _putenv_s(name, "");
#else
        unsetenv(name);
#endif
    }

private:
    /// Each name, with its value when it was present
    std::vector<std::pair<std::string, std::optional<std::string>>> m_saved;
};

//-------------------------------------------------------------------------
/// @details
///		Drops the installed proxy when it goes out of scope, a failed
///		REQUIRE included, so no later test finds this one's proxy still
///		installed. Declared after the stand-in, so it runs before the
///		stand-in stops
//-------------------------------------------------------------------------
struct TunnelUninstall {
    TunnelUninstall() noexcept {}
    ~TunnelUninstall() { egress::uninstall(); }
    TunnelUninstall(const TunnelUninstall &) = delete;
    TunnelUninstall &operator=(const TunnelUninstall &) = delete;
};

/// The proxy's headers and every credential: none may reach the
/// destination. Every header the destination got is checked, its value
/// for both the engine's token and the label
void requireNoCredentials(const test::StandInRequest &request) {
    for (auto name : {"authorization", "proxy-authorization",
                      egress::CredentialHeader, egress::EngineHeader})
        REQUIRE(!request.has(name));
    for (const auto &[name, value] : request.headers) {
        REQUIRE(value.find(TunnelToken) == Text::npos);
        REQUIRE(value.find(TunnelLabel) == Text::npos);
    }
}

}  // namespace

TEST_CASE("egress::connectGet") {
    test::StandInProxy proxy{[](const test::StandInRequest &request) {
        if (request.method == "CONNECT") return test::StandInReply{};
        return test::StandInReply{206, {{"Content-Range", "bytes 0-4/11"}},
                                  "hello"};
    }};
    TunnelUninstall dropProxy;
    REQUIRE(proxy);
    tunnelInstall(proxy.port());

    SECTION("the label and the token ride the CONNECT, and only the CONNECT") {
        Text received;
        auto response = egress::connectGet(
            tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"),
            [&](InputData data) -> Error {
                received.append(TextView{_reCast<const char *>(data.data()),
                                         data.size()});
                return {};
            },
            {{"Range", "bytes=0-4"}});
        REQUIRE_NO_ERROR(response);
        REQUIRE(response->status == 206);
        REQUIRE(response->headers["content-range"] == "bytes 0-4/11");
        REQUIRE(received == "hello");
        REQUIRE(response->body.empty());

        auto requests = proxy.requests();
        REQUIRE(requests.size() == 2);

        // The CONNECT: to the destination's host:port, with the proxy's headers
        const auto &tunnel = requests[0];
        REQUIRE(tunnel.method == "CONNECT");
        REQUIRE(!tunnel.tunnelled);
        REQUIRE(tunnel.target == _ts("127.0.0.1:", proxy.port()));
        REQUIRE(tunnel.header("proxy-authorization") ==
                _ts("Bearer ", TunnelLabel));
        REQUIRE(tunnel.header(egress::EngineHeader) == TunnelToken);
        REQUIRE(!tunnel.has(egress::CredentialHeader));
        REQUIRE(!tunnel.has("authorization"));
        // No binding is current on this thread: engine-level work names the
        // explicit none, never no binding part (the CONNECT is hooked, R396)
        REQUIRE(tunnel.has(egress::BindingHeader));
        REQUIRE(tunnel.header(egress::BindingHeader) == egress::NoBinding);
        // The CONNECT never carries the URL's path or query
        REQUIRE(tunnel.target.find(TunnelSecret) == Text::npos);

        // The request inside the tunnel: its own headers, no credential
        const auto &get = requests[1];
        REQUIRE(get.tunnelled);
        REQUIRE(get.method == "GET");
        REQUIRE(get.path == "/download/file.bin");
        REQUIRE(get.params()["tempauth"] == TunnelSecret);
        REQUIRE(get.header("range") == "bytes=0-4");
        requireNoCredentials(get);
    }

    SECTION("the binding current on the thread rides the CONNECT, and only the CONNECT") {
        // R396: the engine makes a binding current where it dispatches the
        // binding's call (Binder::callMethods); the tunnel names it
        const Text binding = "0123456789abcdef0123456789abcdef";
        auto discard = [](InputData) -> Error { return {}; };
        {
            egress::BindingScope scope{binding};
            REQUIRE_NO_ERROR(egress::connectGet(
                tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"),
                discard, {{"Range", "bytes=0-4"}}));
        }
        auto requests = proxy.requests();
        REQUIRE(requests.size() == 2);
        REQUIRE(requests[0].method == "CONNECT");
        REQUIRE(requests[0].header(egress::BindingHeader) == binding);
        REQUIRE(!requests[1].has(egress::BindingHeader));
        // The scope ended: the thread names no binding again
        REQUIRE(egress::currentBinding().empty());
    }

    SECTION("after a binding's scope ends, the next CONNECT names the explicit none") {
        // R396: the pair of the section above, on the same thread: the
        // binding does not outlive its scope, and the none is not omitted
        auto discard = [](InputData) -> Error { return {}; };
        {
            egress::BindingScope scope{"0123456789abcdef0123456789abcdef"};
            REQUIRE_NO_ERROR(egress::connectGet(
                tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"),
                discard, {{"Range", "bytes=0-4"}}));
        }
        REQUIRE_NO_ERROR(egress::connectGet(
            tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"),
            discard, {{"Range", "bytes=0-4"}}));
        auto requests = proxy.requests();
        REQUIRE(requests.size() == 4);
        REQUIRE(requests[2].method == "CONNECT");
        REQUIRE(requests[2].header(egress::BindingHeader) == egress::NoBinding);
        REQUIRE(!requests[3].has(egress::BindingHeader));
    }

    SECTION("the engine's HTTPS_PROXY, HTTP_PROXY and NO_PROXY are ignored") {
        // The engine's environment points at the listener for other
        // clients; this one always takes its own tunnel. The guard puts
        // each variable back as it was, absent ones absent, even when a
        // REQUIRE below fails
        TunnelEnvGuard env{{"NO_PROXY", "HTTP_PROXY", "HTTPS_PROXY"}};
        TunnelEnvGuard::set("NO_PROXY", "*");
        TunnelEnvGuard::set("HTTP_PROXY", "http://127.0.0.1:9");
        TunnelEnvGuard::set("HTTPS_PROXY", "http://127.0.0.1:9");
        auto response = egress::connectGet(
            tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"),
            [](InputData) -> Error { return {}; });
        REQUIRE_NO_ERROR(response);
        auto requests = proxy.requests();
        REQUIRE(requests.size() == 2);
        REQUIRE(requests[0].method == "CONNECT");
    }

    SECTION("a reply that is not 2xx is kept, and the sink never sees it") {
        proxy.reply([](const test::StandInRequest &request) {
            if (request.method == "CONNECT") return test::StandInReply{};
            return test::StandInReply{
                404, {{"Content-Type", "application/json"}}, R"({"error": "gone"})"};
        });
        bool sunk = false;
        auto response = egress::connectGet(
            tunnelCredential(), tunnelUrl(proxy, "/download/missing.bin"),
            [&](InputData) -> Error {
                sunk = true;
                return {};
            });
        REQUIRE_NO_ERROR(response);
        REQUIRE(response->status == 404);
        REQUIRE(response->body == R"({"error": "gone"})");
        REQUIRE(!sunk);
    }

    SECTION("a redirect is not followed") {
        proxy.reply([&](const test::StandInRequest &request) {
            if (request.method == "CONNECT") return test::StandInReply{};
            return test::StandInReply{
                302, {{"Location", proxy.url("/elsewhere")}}, ""};
        });
        auto response = egress::connectGet(
            tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"),
            [](InputData) -> Error { return {}; });
        REQUIRE_NO_ERROR(response);
        REQUIRE(response->status == 302);
        REQUIRE(proxy.requests().size() == 2);
    }

    SECTION("the sink's error stops the transfer and is returned") {
        auto response = egress::connectGet(
            tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"),
            [](InputData) -> Error {
                return APERR(Ec::Cancelled, "stopped by the sink");
            });
        REQUIRE(!response);
        REQUIRE(response.ccode() == Ec::Cancelled);
    }
}

TEST_CASE("egress::connectPut") {
    test::StandInProxy proxy{[](const test::StandInRequest &request) {
        if (request.method == "CONNECT") return test::StandInReply{};
        return test::StandInReply{
            202, {{"Content-Type", "application/json"}},
            R"({"nextExpectedRanges": ["4-"]})"};
    }};
    TunnelUninstall dropProxy;
    REQUIRE(proxy);
    tunnelInstall(proxy.port());

    SECTION("the body goes through the tunnel; the reply comes back") {
        Text part = "part";
        auto response = egress::connectPut(
            tunnelCredential(), tunnelUrl(proxy, "/upload/session"),
            InputData{part},
            {{"Content-Range", "bytes 0-3/8"}, {"Content-Type", "text/plain"}});
        REQUIRE_NO_ERROR(response);
        REQUIRE(response->status == 202);
        REQUIRE(response->body == R"({"nextExpectedRanges": ["4-"]})");

        auto requests = proxy.requests();
        REQUIRE(requests.size() == 2);
        REQUIRE(requests[0].method == "CONNECT");
        REQUIRE(requests[0].header("proxy-authorization") ==
                _ts("Bearer ", TunnelLabel));
        REQUIRE(requests[0].header(egress::EngineHeader) == TunnelToken);

        const auto &put = requests[1];
        REQUIRE(put.tunnelled);
        REQUIRE(put.method == "PUT");
        REQUIRE(put.path == "/upload/session");
        REQUIRE(put.body == "part");
        REQUIRE(put.header("content-length") == "4");
        REQUIRE(put.header("content-range") == "bytes 0-3/8");
        REQUIRE(!put.has("expect"));
        requireNoCredentials(put);
    }
}

TEST_CASE("egress: the CONNECT client fails closed") {
    test::StandInProxy proxy;
    TunnelUninstall dropProxy;
    REQUIRE(proxy);
    auto discard = [](InputData) -> Error { return {}; };

    SECTION("a refused tunnel names the host, never the token or the URL's secret") {
        tunnelInstall(proxy.port());
        for (int status : {403, 407}) {
            proxy.clear();
            proxy.reply([status](const test::StandInRequest &) {
                return test::StandInReply{
                    status, {{"Content-Type", "application/json"}},
                    R"({"error": "egress_refused"})"};
            });
            auto response = egress::connectGet(
                tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"),
                discard);
            REQUIRE(!response);
            REQUIRE(response.ccode() == Ec::AccessDenied);
            auto message = _ts(response.ccode());
            REQUIRE(message.find("127.0.0.1") != Text::npos);
            REQUIRE(message.find(_ts(status)) != Text::npos);
            REQUIRE(message.find(TunnelToken) == Text::npos);
            REQUIRE(message.find(TunnelSecret) == Text::npos);
            // Only the CONNECT arrived: nothing reached a destination
            auto requests = proxy.requests();
            REQUIRE(requests.size() == 1);
            REQUIRE(requests[0].method == "CONNECT");
        }
    }

    SECTION("a credential or the proxy's headers are never set by the caller") {
        tunnelInstall(proxy.port());
        for (auto name : {"Authorization", "proxy-authorization", "Host",
                          egress::CredentialHeader, egress::EngineHeader}) {
            auto response = egress::connectGet(
                tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"),
                discard, {{name, "x"}});
            REQUIRE(!response);
        }
        // A line break cannot smuggle one in either
        REQUIRE(!egress::connectGet(
            tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"), discard,
            {{"Range", "bytes=0-4\r\nAuthorization: Bearer x"}}));
        REQUIRE(proxy.requests().empty());
    }

    SECTION("no proxy, no CONNECT listener, no label: nothing is sent") {
        egress::uninstall();
        REQUIRE(!egress::connectGet(tunnelCredential(),
                                    tunnelUrl(proxy, "/download/file.bin"),
                                    discard));

        auto section = json::parse(
            _ts(R"({"egress": {"runtime": "spawn", "host": "127.0.0.1",
                               "ports": {"http": 7480}, "token": ")",
                TunnelToken, R"("}})"));
        REQUIRE_NO_ERROR(section);
        REQUIRE_NO_ERROR(egress::install(*section));
        auto noListener = egress::connectGet(
            tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"), discard);
        REQUIRE(!noListener);
        REQUIRE(_ts(noListener.ccode()).find("CONNECT listener") != Text::npos);

        tunnelInstall(proxy.port());
        auto unlabelled = tunnelCredential();
        unlabelled.label.clear();
        REQUIRE(!egress::connectGet(unlabelled,
                                    tunnelUrl(proxy, "/download/file.bin"),
                                    discard));
        REQUIRE(proxy.requests().empty());
    }

    SECTION("https only; http to a loopback host alone; no other scheme") {
        tunnelInstall(proxy.port());

        // Refused before any CONNECT, naming the host and never the path
        for (auto url : {"http://example.com/secret-path?sig=SENTINEL-SIG-4b7e",
                         "HTTP://example.com/secret-path?sig=SENTINEL-SIG-4b7e",
                         "http://10.0.0.1/secret-path?sig=SENTINEL-SIG-4b7e",
                         "http://127.0.0.1.example.com/secret-path?sig=SENTINEL-SIG-4b7e",
                         "http://localhost.example.com/secret-path?sig=SENTINEL-SIG-4b7e",
                         "http://[::2]/secret-path?sig=SENTINEL-SIG-4b7e"}) {
            auto response = egress::connectGet(tunnelCredential(), url, discard);
            REQUIRE(!response);
            REQUIRE(response.ccode() == Ec::InvalidUrl);
            auto message = _ts(response.ccode());
            REQUIRE(message.find("https") != Text::npos);
            REQUIRE(message.find("secret-path") == Text::npos);
            REQUIRE(message.find("SENTINEL-SIG-4b7e") == Text::npos);
        }
        for (auto url : {"ftp://127.0.0.1/file", "file:///etc/passwd",
                         "gopher://127.0.0.1/x", "ws://127.0.0.1/x",
                         "ldap://127.0.0.1/x", "not a url"})
            REQUIRE(!egress::connectGet(tunnelCredential(), url, discard));
        REQUIRE(proxy.requests().empty());

        // https to a public host passes the check: the CONNECT goes out (the
        // TLS handshake with the stand-in then fails, which is not a refusal)
        auto https = egress::connectGet(
            tunnelCredential(), "https://example.sharepoint.com/download?tempauth=x",
            discard);
        REQUIRE(!https);
        REQUIRE(https.ccode() != Ec::InvalidUrl);
        auto requests = proxy.requests();
        REQUIRE(requests.size() >= 1);
        REQUIRE(requests[0].method == "CONNECT");
        REQUIRE(requests[0].target == "example.sharepoint.com:443");

        // http to this machine: 127.0.0.0/8, localhost, [::1]
        for (auto host : {"127.0.0.1", "127.1.2.3", "localhost", "LocalHost",
                          "[::1]"}) {
            proxy.clear();
            auto response = egress::connectGet(
                tunnelCredential(),
                _ts("http://", host, ":", proxy.port(), "/download/file.bin"),
                discard);
            REQUIRE_NO_ERROR(response);
            REQUIRE(response->status == 200);
            auto sent = proxy.requests();
            REQUIRE(sent.size() == 2);
            REQUIRE(sent[1].tunnelled);
        }
    }

    SECTION("a header value holds no control character but a tab") {
        tunnelInstall(proxy.port());
        for (auto value : {"a\x01z", "a\x08z", "a\x0bz", "a\x0cz", "a\x1bz",
                           "a\x1fz", "a\x7fz"}) {
            auto response = egress::connectGet(
                tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"),
                discard, {{"X-Note", value}});
            REQUIRE(!response);
            REQUIRE(_ts(response.ccode()).find("control character") !=
                    Text::npos);
        }
        REQUIRE(proxy.requests().empty());

        // A tab is allowed, and arrives
        auto tabbed = egress::connectGet(
            tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"), discard,
            {{"X-Note", "a\tz"}});
        REQUIRE_NO_ERROR(tabbed);
        auto requests = proxy.requests();
        REQUIRE(requests.size() == 2);
        REQUIRE(requests[1].header("x-note") == "a\tz");
    }

    SECTION("a URL with userinfo is refused, naming the host only") {
        // libcurl would send it on as Authorization: Basic
        tunnelInstall(proxy.port());
        for (auto userinfo : {"alice:SENTINEL-PASS-9a1f@", "alice@",
                              "alice;auth=NTLM:SENTINEL-PASS-9a1f@"}) {
            auto url = _ts("http://", userinfo, "127.0.0.1:", proxy.port(),
                           "/download/file.bin");
            auto response = egress::connectGet(tunnelCredential(), url, discard);
            REQUIRE(!response);
            auto message = _ts(response.ccode());
            REQUIRE(message.find("127.0.0.1") != Text::npos);
            REQUIRE(message.find("SENTINEL-PASS-9a1f") == Text::npos);
            REQUIRE(message.find("alice") == Text::npos);
        }
        REQUIRE(proxy.requests().empty());
    }

    SECTION("the request's framing is libcurl's, and a header is never empty") {
        tunnelInstall(proxy.port());
        for (auto name :
             {"Content-Length", "Transfer-Encoding", "Connection", "TE",
              "Upgrade", "Keep-Alive", "Trailer", "Expect", "Proxy-Connection",
              "Proxy-Anything", "x-rr-engine", "X-RR-Credential",
              "X-RR-Binding"}) {
            REQUIRE(!egress::connectGet(tunnelCredential(),
                                        tunnelUrl(proxy, "/download/file.bin"),
                                        discard, {{name, "1"}}));
        }
        // "Name:" would make libcurl drop its own header of that name
        for (auto value : {"", "  ", "\t"}) {
            auto response = egress::connectGet(
                tunnelCredential(), tunnelUrl(proxy, "/download/file.bin"),
                discard, {{"Range", value}});
            REQUIRE(!response);
            REQUIRE(_ts(response.ccode()).find("empty") != Text::npos);
        }
        REQUIRE(proxy.requests().empty());
    }

    SECTION("a label or token that would break the CONNECT's lines is refused") {
        tunnelInstall(proxy.port());
        auto check = [&](egress::NodeCredential credential) {
            auto get = egress::connectGet(
                credential, tunnelUrl(proxy, "/download/file.bin"), discard);
            REQUIRE(!get);
            auto message = _ts(get.ccode());
            REQUIRE(message.find("X-Injected") == Text::npos);
            REQUIRE(message.find(TunnelToken) == Text::npos);
            Text body = "x";
            REQUIRE(!egress::connectPut(credential,
                                        tunnelUrl(proxy, "/upload/session"),
                                        InputData{body}));
        };
        auto label = tunnelCredential();
        label.label += "\r\nX-Injected: 1";
        check(label);
        auto token = tunnelCredential();
        token.token += "\nX-Injected: 1";
        check(token);
        auto nul = tunnelCredential();
        nul.label.push_back('\0');
        check(nul);
        auto empty = tunnelCredential();
        empty.token.clear();
        check(empty);
        REQUIRE(proxy.requests().empty());
    }
}

TEST_CASE("egress: a reply body stops at the cap") {
    // 16 MiB sent in 64 KiB pieces, so the stand-in sees the connection
    // close under it rather than loopback buffers absorbing the rest
    const Text big(16 * 1024 * 1024, 'z');
    test::StandInProxy proxy{[&](const test::StandInRequest &request) {
        if (request.method == "CONNECT") return test::StandInReply{};
        return test::StandInReply{
            500, {{"Content-Type", "text/plain"}}, big, 64 * 1024};
    }};
    TunnelUninstall dropProxy;
    REQUIRE(proxy);
    tunnelInstall(proxy.port());

    auto response = egress::connectGet(
        tunnelCredential(), tunnelUrl(proxy, "/download/huge.bin"),
        [](InputData) -> Error { return {}; });
    REQUIRE_NO_ERROR(response);
    REQUIRE(response->status == 500);
    REQUIRE(response->truncated);
    REQUIRE(response->body.size() == egress::MaxConnectBody);
    REQUIRE(response->headers["content-type"] == "text/plain");

    // The client closed the connection; it did not drain the rest
    for (int wait = 0; wait < 500 && proxy.cutReplies() == 0; ++wait)
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    REQUIRE(proxy.cutReplies() == 1);

    // A reply under the cap is whole, and not marked
    proxy.reply([](const test::StandInRequest &request) {
        if (request.method == "CONNECT") return test::StandInReply{};
        return test::StandInReply{500, {}, "small"};
    });
    auto whole = egress::connectGet(
        tunnelCredential(), tunnelUrl(proxy, "/download/small.bin"),
        [](InputData) -> Error { return {}; });
    REQUIRE_NO_ERROR(whole);
    REQUIRE(!whole->truncated);
    REQUIRE(whole->body == "small");
}
