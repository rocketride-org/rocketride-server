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
// The egress pieces as a C++ node reaches them: through the engine module's
// exports (this binary links engine.dll as a node does), against the
// stand-in proxy a node's own tests will use (E5 T2-T4).
//-----------------------------------------------------------------------------

#include "../test.h"
#include "egress/standin.hpp"

TEST_CASE("egress: a node reaches its credential and the CONNECT tunnel") {
    test::StandInProxy proxy{[](const test::StandInRequest &request) {
        if (request.method == "CONNECT") return test::StandInReply{};
        return test::StandInReply{200, {{"Content-Type", "text/plain"}}, "bytes"};
    }};
    REQUIRE(proxy);

    // The task file's egress section, its CONNECT listener the stand-in
    // (the token set apart, so no line of this file holds a token value)
    egress::uninstall();
    const Text token = "node-test-token";
    auto task = json::parse(
        _ts(R"({"egress": {"runtime": "spawn", "host": "127.0.0.1",
                           "ports": {"http": )",
            proxy.port(), R"(, "connect": )", proxy.port(), "}}}"));
    REQUIRE_NO_ERROR(task);
    (*task)["egress"]["token"] = token;
    REQUIRE_NO_ERROR(egress::install(*task));

    // The node's config, as the server writes its credential's value
    IServiceConfig config;
    auto service = json::parse(
        _ts(R"({"credential": {"control": "=control/0123456789abcdef0123456789abcdef",
                               "node": "sharepoint_1", "url": ")",
            proxy.url("/h/microsoft"), R"("}})"));
    REQUIRE_NO_ERROR(service);
    config.serviceConfig = *service;

    auto credential = egress::nodeCredential(config);
    REQUIRE_NO_ERROR(credential);
    REQUIRE(credential->url == proxy.url("/h/microsoft"));
    REQUIRE(credential->label == "0123456789abcdef0123456789abcdef~sharepoint_1~");
    REQUIRE(credential->token == token);

    Text received;
    auto response = egress::connectGet(
        *credential, proxy.url("/download?tempauth=x"),
        [&](InputData data) -> Error {
            received.append(
                TextView{_reCast<const char *>(data.data()), data.size()});
            return {};
        });
    REQUIRE_NO_ERROR(response);
    REQUIRE(response->status == 200);
    REQUIRE(received == "bytes");

    auto requests = proxy.requests();
    REQUIRE(requests.size() == 2);
    REQUIRE(requests[0].method == "CONNECT");
    REQUIRE(requests[0].header("proxy-authorization") ==
            _ts("Bearer ", credential->label));
    REQUIRE(requests[0].header(egress::EngineHeader) == token);
    REQUIRE(requests[1].tunnelled);
    REQUIRE(!requests[1].has("authorization"));
    REQUIRE(!requests[1].has(egress::EngineHeader));

    egress::uninstall();
}
