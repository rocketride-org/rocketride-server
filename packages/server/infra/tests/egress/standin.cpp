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
// The stand-in proxy's own smoke test: it serves the requests the S3 and
// Azure Blob nodes send the relay (E5 T2, T3), any method, an XML or empty
// reply, a chosen status, a chunked body, and records what came. The client
// here is libcurl, sending what the SDKs send on the wire.
//-----------------------------------------------------------------------------

#include "test.h"
#include "egress/standin.hpp"

#include <curl/curl.h>

#include <cstdio>
#include <cstdlib>
#include <atomic>
#include <future>
#include <tuple>

namespace rocketride::test {

namespace {

/// What a request sent with standInSend got back
struct StandInResult {
    long status = 0;
    Text body;
};

/// Collects a reply's body
size_t standInCollect(char *data, size_t size, size_t count, void *user) {
    static_cast<Text *>(user)->append(TextView{data, size * count});
    return size * count;
}

/// Hands out a request body in pieces of at most 3 bytes, so an upload of
/// unknown length goes chunked over several chunks
struct StandInChunks {
    TextView left;
};
size_t standInChunk(char *buffer, size_t size, size_t count, void *user) {
    auto &chunks = *static_cast<StandInChunks *>(user);
    auto length = std::min({size * count, chunks.left.size(), size_t{3}});
    std::memcpy(buffer, chunks.left.data(), length);
    chunks.left.remove_prefix(length);
    return length;
}

/// Sends one request with libcurl, straight to the stand-in (no proxy)
StandInResult standInSend(TextView method, const Text &url,
                          std::vector<Text> headers = {}, TextView body = {},
                          bool chunked = false) {
    StandInResult result;
    CURL *easy = curl_easy_init();
    REQUIRE(easy);

    curl_slist *list = nullptr;
    if (chunked) headers.push_back("Transfer-Encoding: chunked");
    headers.push_back("Expect:");
    for (const auto &header : headers)
        list = curl_slist_append(list, header.c_str());

    const Text methodText{method};
    StandInChunks chunks{body};
    curl_easy_setopt(easy, CURLOPT_URL, url.c_str());
    curl_easy_setopt(easy, CURLOPT_PROXY, "");
    // A stalled reply fails (and the handle and list are still freed)
    // instead of hanging the runner
    curl_easy_setopt(easy, CURLOPT_TIMEOUT_MS, 10000L);
    curl_easy_setopt(easy, CURLOPT_HTTPHEADER, list);
    curl_easy_setopt(easy, CURLOPT_WRITEFUNCTION, standInCollect);
    curl_easy_setopt(easy, CURLOPT_WRITEDATA, &result.body);
    if (method == "HEAD") {
        curl_easy_setopt(easy, CURLOPT_NOBODY, 1L);
    } else if (method == "PUT") {
        curl_easy_setopt(easy, CURLOPT_UPLOAD, 1L);
        curl_easy_setopt(easy, CURLOPT_READFUNCTION, standInChunk);
        curl_easy_setopt(easy, CURLOPT_READDATA, &chunks);
        if (!chunked)
            curl_easy_setopt(easy, CURLOPT_INFILESIZE_LARGE,
                             (curl_off_t)body.size());
    } else if (method != "GET") {
        curl_easy_setopt(easy, CURLOPT_CUSTOMREQUEST, methodText.c_str());
        if (!body.empty()) {
            curl_easy_setopt(easy, CURLOPT_POSTFIELDS, body.data());
            curl_easy_setopt(easy, CURLOPT_POSTFIELDSIZE, (long)body.size());
        }
    }

    auto code = curl_easy_perform(easy);
    curl_easy_getinfo(easy, CURLINFO_RESPONSE_CODE, &result.status);
    curl_slist_free_all(list);
    curl_easy_cleanup(easy);
    REQUIRE(code == CURLE_OK);
    return result;
}

/// An S3 ListObjectsV2 reply
inline constexpr TextView ListBucketResult =
    R"(<?xml version="1.0" encoding="UTF-8"?>
<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Name>reports</Name><Prefix>2026/</Prefix><KeyCount>1</KeyCount><Contents><Key>2026/q4.csv</Key><Size>5</Size></Contents></ListBucketResult>)"_tv;

/// An Azure List Blobs reply
inline constexpr TextView EnumerationResults =
    R"(<?xml version="1.0" encoding="utf-8"?>
<EnumerationResults ContainerName="docs"><Blobs><Blob><Name>a.txt</Name></Blob></Blobs></EnumerationResults>)"_tv;

}  // namespace

TEST_CASE("egress: the stand-in proxy serves S3-style requests") {
    test::StandInProxy proxy{[](const test::StandInRequest &request) {
        // The bucket root lists; ListBuckets (GET /) is refused, as the
        // proxy's s3 rules refuse it
        if (request.path == "/h/s3/")
            return test::StandInReply{
                403, {{"Content-Type", "application/json"}},
                R"({"error": "request_not_allowed"})"};
        if (request.method == "GET" && request.path == "/h/s3/reports")
            return test::StandInReply{
                200, {{"Content-Type", "application/xml"}}, Text{ListBucketResult}};
        if (request.method == "HEAD")
            return test::StandInReply{
                200, {{"Content-Length", "5"}, {"ETag", "\"abc\""}}, ""};
        if (request.method == "DELETE") return test::StandInReply{204, {}, ""};
        return test::StandInReply{200, {{"ETag", "\"abc\""}}, ""};
    }};
    REQUIRE(proxy);

    // ListObjectsV2, the label and token where the proxy reads them
    auto list = standInSend(
        "GET", proxy.url("/h/s3/reports?list-type=2&prefix=2026%2F&delimiter=%2F"),
        {"Authorization: AWS4-HMAC-SHA256 Credential=label/20261202/us-east-1/s3/aws4_request",
         "x-amz-security-token: engine-token",
         "x-amz-content-sha256: UNSIGNED-PAYLOAD"});
    REQUIRE(list.status == 200);
    REQUIRE(list.body == ListBucketResult);

    // PutObject with a length, HeadObject, DeleteObject, ListBuckets
    REQUIRE(standInSend("PUT", proxy.url("/h/s3/reports/2026/q4.csv"),
                        {"Content-Type: text/csv"}, "a,b\n1")
                .status == 200);
    REQUIRE(standInSend("HEAD", proxy.url("/h/s3/reports/2026/q4.csv")).status ==
            200);
    REQUIRE(standInSend("DELETE", proxy.url("/h/s3/reports/2026/q4.csv")).status ==
            204);
    auto buckets = standInSend("GET", proxy.url("/h/s3/"));
    REQUIRE(buckets.status == 403);
    REQUIRE(buckets.body == R"({"error": "request_not_allowed"})");

    // What it recorded
    auto requests = proxy.requests();
    REQUIRE(requests.size() == 5);

    REQUIRE(requests[0].method == "GET");
    REQUIRE(requests[0].path == "/h/s3/reports");
    auto params = requests[0].params();
    REQUIRE(params["list-type"] == "2");
    REQUIRE(params["prefix"] == "2026%2F");
    REQUIRE(params["delimiter"] == "%2F");
    REQUIRE(requests[0].header("x-amz-security-token") == "engine-token");
    REQUIRE(requests[0].header("x-amz-content-sha256") == "UNSIGNED-PAYLOAD");
    REQUIRE(requests[0].header("authorization").find("Credential=label/") !=
            Text::npos);

    REQUIRE(requests[1].method == "PUT");
    REQUIRE(requests[1].path == "/h/s3/reports/2026/q4.csv");
    REQUIRE(requests[1].body == "a,b\n1");
    REQUIRE(requests[1].header("content-length") == "5");

    REQUIRE(requests[2].method == "HEAD");
    REQUIRE(requests[3].method == "DELETE");
    REQUIRE(requests[4].path == "/h/s3/");
    for (const auto &request : requests) REQUIRE(!request.tunnelled);
}

TEST_CASE("egress: the stand-in proxy serves Azure-style requests") {
    test::StandInProxy proxy{[](const test::StandInRequest &request) {
        auto params = request.params();
        if (request.method == "GET" && params["comp"] == "list")
            return test::StandInReply{
                200, {{"Content-Type", "application/xml"}, {"x-ms-version", "2026-06-06"}},
                Text{EnumerationResults}};
        if (request.method == "PUT") return test::StandInReply{201, {}, ""};
        return test::StandInReply{200, {}, ""};
    }};
    REQUIRE(proxy);

    const std::vector<Text> headers{"x-rr-credential: label",
                                    "x-rr-engine: engine-token",
                                    "x-ms-version: 2026-06-06"};

    // ListBlobsByHierarchy, StageBlock (chunked, as a stream of unknown
    // length goes), CommitBlockList
    auto list = standInSend(
        "GET",
        proxy.url("/h/azure_blob/docs?restype=container&comp=list&prefix=a&delimiter=%2F"),
        headers);
    REQUIRE(list.status == 200);
    REQUIRE(list.body == EnumerationResults);
    REQUIRE(standInSend("PUT",
                        proxy.url("/h/azure_blob/docs/a.txt?comp=block&blockid=YmxvY2sx"),
                        headers, "hello, blob", true)
                .status == 201);
    REQUIRE(standInSend("PUT", proxy.url("/h/azure_blob/docs/a.txt?comp=blocklist"),
                        headers,
                        R"(<?xml version="1.0" encoding="utf-8"?><BlockList><Latest>YmxvY2sx</Latest></BlockList>)")
                .status == 201);

    auto requests = proxy.requests();
    REQUIRE(requests.size() == 3);
    for (const auto &request : requests) {
        REQUIRE(request.header("x-rr-credential") == "label");
        REQUIRE(request.header("x-rr-engine") == "engine-token");
        REQUIRE(request.header("x-ms-version") == "2026-06-06");
    }
    REQUIRE(requests[0].path == "/h/azure_blob/docs");
    REQUIRE(requests[0].params()["restype"] == "container");
    REQUIRE(requests[1].params()["blockid"] == "YmxvY2sx");
    REQUIRE(requests[1].header("transfer-encoding") == "chunked");
    REQUIRE(requests[1].body == "hello, blob");
    REQUIRE(requests[2].body.find("<Latest>YmxvY2sx</Latest>") != Text::npos);

    // clear() forgets them; reply() changes the answer from now on
    proxy.clear();
    proxy.reply([](const test::StandInRequest &) {
        return test::StandInReply{503, {{"Retry-After", "1"}}, "busy"};
    });
    auto busy = standInSend("GET", proxy.url("/h/azure_blob/docs/a.txt"), headers);
    REQUIRE(busy.status == 503);
    REQUIRE(busy.body == "busy");
    REQUIRE(proxy.requests().size() == 1);
}

TEST_CASE("egress: the stand-in proxy stops while a client never reads its reply") {
    using Proxy = test::StandInProxy;

    // A reply far larger than the socket buffers, so the stand-in's send
    // blocks on a client that never reads
    const Text huge(64 * 1024 * 1024, 'z');
    auto proxy = std::make_unique<Proxy>([&](const test::StandInRequest &) {
        return test::StandInReply{200, {}, huge};
    });
    REQUIRE(*proxy);

    // A raw client: it sends one request and never reads. Closed at the
    // end of the test, after the fixture is gone
    struct Client {
        Proxy::Socket socket = ::socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        ~Client() {
#if ROCKETRIDE_PLAT_WIN
            ::closesocket(socket);
#else
            ::close(socket);
#endif
        }
    } client;
    REQUIRE(client.socket != Proxy::NoSocket);
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    address.sin_port = htons((unsigned short)proxy->port());
    REQUIRE(::connect(client.socket, reinterpret_cast<sockaddr *>(&address),
                      sizeof(address)) == 0);
    // Host names the stand-in, as R310's guard requires
    const Text request =
        _ts("GET /huge HTTP/1.1\r\nHost: 127.0.0.1:", proxy->port(), "\r\n\r\n");
    REQUIRE(::send(client.socket, request.data(), (int)request.size(), 0) ==
            (int)request.size());

    // The request arrived, and the reply has had time to fill the buffers
    for (int wait = 0; wait < 500 && proxy->requests().empty(); ++wait)
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    REQUIRE(proxy->requests().size() == 1);
    std::this_thread::sleep_for(std::chrono::milliseconds(500));

    // Destroyed with the send still blocked: stopped in bounded time. The
    // teardown runs on its own thread under a watchdog, so a hung one ends
    // the run with a message instead of hanging it (the future's own
    // destructor would wait for the hung task, so it aborts before that).
    // No Catch assertion on that path: under --abort even a non-fatal check
    // throws, and unwinding would destroy the future and hang on it
    auto start = std::chrono::steady_clock::now();
    auto stopping =
        std::async(std::launch::async, [&proxy] { proxy.reset(); });
    if (stopping.wait_for(std::chrono::seconds(5)) != std::future_status::ready) {
        std::fputs("egress stand-in: the fixture did not stop within 5 s; "
                   "its destructor is hung on a blocked send. Aborting.\n",
                   stderr);
        std::fflush(stderr);
        std::abort();
    }
    stopping.get();
    REQUIRE(std::chrono::steady_clock::now() - start < std::chrono::seconds(5));
}

namespace {

//-------------------------------------------------------------------------
/// @details
///		One request sent as written (a client library would rewrite a
///		request line or a Host), its reply read to the close: the status
///		and the body
//-------------------------------------------------------------------------
struct StandInRaw {
    int status = 0;
    Text reply;
};

StandInRaw standInRaw(int port, const Text &request) {
    using Proxy = test::StandInProxy;
    StandInRaw result;
    auto socket = ::socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    REQUIRE(socket != Proxy::NoSocket);
#if ROCKETRIDE_PLAT_WIN
    DWORD wait = 5000;
#else
    timeval wait{5, 0};
#endif
    ::setsockopt(socket, SOL_SOCKET, SO_RCVTIMEO, (const char *)&wait,
                 sizeof(wait));
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    address.sin_port = htons((unsigned short)port);
    bool sent = ::connect(socket, reinterpret_cast<sockaddr *>(&address),
                          sizeof(address)) == 0 &&
                ::send(socket, request.data(), (int)request.size(), 0) ==
                    (int)request.size();
    if (sent) {
        char chunk[4096];
        for (;;) {
            auto got = ::recv(socket, chunk, (int)sizeof(chunk), 0);
            if (got <= 0) break;
            result.reply.append(TextView{chunk, (size_t)got});
        }
    }
#if ROCKETRIDE_PLAT_WIN
    ::closesocket(socket);
#else
    ::close(socket);
#endif
    REQUIRE(sent);
    if (result.reply.starts_with("HTTP/1.1 "))
        result.status = std::atoi(result.reply.c_str() + 9);
    return result;
}

}  // namespace

TEST_CASE("egress: the stand-in takes R310's target rule exactly") {
    // Every refusal is R310's: 400 bad_target with the proxy's refusal
    // header, before the handler (target.py; http_relay._error)
    std::atomic<int> asked{0};
    test::StandInProxy proxy{[&](const test::StandInRequest &) {
        ++asked;
        return test::StandInReply{200, {}, "served"};
    }};
    REQUIRE(proxy);
    const auto port = proxy.port();
    const Text self = _ts("127.0.0.1:", port);

    const auto send = [&](const Text &target, const std::vector<Text> &hosts) {
        Text request = _ts("GET ", target, " HTTP/1.1\r\n");
        for (const auto &host : hosts) request += _ts("Host: ", host, "\r\n");
        request += "Connection: close\r\n\r\n";
        return standInRaw(port, request);
    };

    SECTION("an absolute-form target at its own authority is served in origin form") {
        for (const auto &[target, host] : std::vector<std::pair<Text, Text>>{
                 {_ts("http://", self, "/h/azure_blob/docs?restype=container"),
                  self},
                 {_ts("http://localhost:", port, "/h/azure_blob/docs?restype=container"),
                  _ts("localhost:", port)},
                 {_ts("HTTP://", self, "/h/azure_blob/docs?restype=container"),
                  self}}) {
            INFO(target);
            proxy.clear();
            auto reply = send(target, {host});
            REQUIRE(reply.status == 200);
            auto requests = proxy.requests();
            REQUIRE(requests.size() == 1);
            REQUIRE(!requests[0].refusal);
            REQUIRE(requests[0].sent == target);
            REQUIRE(requests[0].path == "/h/azure_blob/docs");
            REQUIRE(requests[0].query == "restype=container");
            REQUIRE(requests[0].target == "/h/azure_blob/docs?restype=container");
        }

        // With no Host, and with a portless Host naming its own host
        REQUIRE(send(_ts("http://", self, "/h/x"), {}).status == 200);
        REQUIRE(send("/h/x", {"127.0.0.1"}).status == 200);
        REQUIRE(send("/h/x", {self}).status == 200);
    }

    SECTION("each refusal") {
        const Text foreign = test::StandInProxy::ForeignTarget;
        const Text disagrees = test::StandInProxy::HostDisagrees;
        const Text foreignHost = test::StandInProxy::ForeignHost;
        for (const auto &[target, hosts, sentence] :
             std::vector<std::tuple<Text, std::vector<Text>, Text>>{
                 // Another authority, and this host on another port
                 {"http://example.com/h/x", {"example.com"}, foreign},
                 {_ts("http://127.0.0.1:", port + 1, "/h/x"),
                  {_ts("127.0.0.1:", port + 1)},
                  foreign},
                 // Userinfo
                 {_ts("http://user@", self, "/h/x"), {self}, foreign},
                 {_ts("http://user:pass@", self, "/h/x"), {self}, foreign},
                 // Any scheme but http
                 {_ts("https://", self, "/h/x"), {self}, foreign},
                 {_ts("ftp://", self, "/h/x"), {self}, foreign},
                 // Authority form and asterisk form
                 {self, {self}, foreign},
                 {"*", {self}, foreign},
                 // A Host that disagrees with the target, even another of
                 // its own authorities
                 {_ts("http://", self, "/h/x"), {_ts("localhost:", port)}, disagrees},
                 {_ts("http://", self, "/h/x"), {"example.com"}, disagrees},
                 // Origin form whose Host names another, or two Hosts
                 {"/h/x", {"example.com"}, foreignHost},
                 {"/h/x", {_ts("127.0.0.1:", port + 1)}, foreignHost},
                 {"/h/x", {self, self}, foreignHost},
                 {"/h/x", {"user@127.0.0.1"}, foreignHost}}) {
            INFO(target << " Host " << (hosts.empty() ? Text{} : hosts[0]));
            proxy.clear();
            auto reply = send(target, hosts);
            REQUIRE(reply.status == 400);
            REQUIRE(reply.reply.find("x-rr-proxy: refused") != Text::npos);
            REQUIRE(reply.reply.find(R"("error":"bad_target")") != Text::npos);
            REQUIRE(reply.reply.find(sentence) != Text::npos);
            auto requests = proxy.requests();
            REQUIRE(requests.size() == 1);
            REQUIRE(requests[0].refusal == sentence);
        }
        // None reached the handler
        REQUIRE(asked == 0);
    }
}

}  // namespace rocketride::test
