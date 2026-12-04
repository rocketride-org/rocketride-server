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
// The objstore node (S3) against the stand-in egress proxy (E5 T2).
//
// The node library is loaded as the engine loads it, through the services
// files: a source endpoint lists and reads, a target endpoint puts (single
// and multipart) and tags. Every request the stand-in records must:
//
//  - go to the connection's proxy URL, /h/s3, in path style (/h/s3/<bucket>
//    /<key>), with no leading "/" on a key or a listing's prefix;
//  - carry the node's label in x-rr-credential and the engine's token in
//    x-rr-engine;
//  - carry no Authorization, session token or signing date: no signature
//    leaves the node, the proxy signs;
//  - say UNSIGNED-PAYLOAD in x-amz-content-sha256, with no checksum the SDK
//    chose to add and no aws-chunked body (checksums WHEN_REQUIRED); the one
//    operation that requires a checksum, PutObjectTagging, sends it as a
//    header over a plain body.
//
// What the node refuses never leaves: the account's bucket listing
// (ListBuckets), a bucket it does not list, an include path outside its
// buckets. And the hop's TLS is verified: a proxy whose certificate nobody
// trusts gets a handshake and never a request, where a client that skips
// verification gets its request through.
//
// A stat calls an object deleted only on the store's own 404 in a bucket
// that exists, asked after every such 404 (HeadBucket): a missing bucket,
// a refusal, an authorization failure, a 5xx or no response is an error.
// And a refused call never leaves the pipe without a client for the next one.
//-----------------------------------------------------------------------------

#include "../test.h"
#include "egress/standin.hpp"

#include <fstream>

#if !ROCKETRIDE_PLAT_WIN
    // UntrustedTls waits on its listener with select(); the stand-in no
    // longer brings this header in (it polls)
    #include <sys/select.h>
#endif

#include <openssl/err.h>
#include <openssl/evp.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>

namespace objstoreTest {

//-------------------------------------------------------------------------
// The node's credential, as the server resolves it, and the engine's token
// (set apart, so no line of this file holds a token value)
//-------------------------------------------------------------------------
const Text TestControl = "0123456789abcdef0123456789abcdef";
const Text TestNode = "objstore_1";
const Text TestLabel = TestControl + "~" + TestNode + "~";
const Text TestToken = "objstore-node-test-token";

//-------------------------------------------------------------------------
// The S3 XML the stand-in answers with
//-------------------------------------------------------------------------
const Text ListXml =
    R"(<?xml version="1.0" encoding="UTF-8"?>)"
    R"(<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">)"
    R"(<Name>photos</Name><Prefix>2024/</Prefix><KeyCount>2</KeyCount>)"
    R"(<MaxKeys>1000</MaxKeys><Delimiter>/</Delimiter><IsTruncated>false</IsTruncated>)"
    R"(<Contents><Key>2024/a.txt</Key><LastModified>2026-01-02T03:04:05.000Z</LastModified>)"
    R"(<ETag>"e1"</ETag><Size>9</Size><StorageClass>STANDARD</StorageClass></Contents>)"
    R"(<CommonPrefixes><Prefix>2024/sub/</Prefix></CommonPrefixes></ListBucketResult>)";

const Text InitiateXml =
    R"(<?xml version="1.0" encoding="UTF-8"?>)"
    R"(<InitiateMultipartUploadResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">)"
    R"(<Bucket>archive</Bucket><Key>k</Key><UploadId>upload-1</UploadId>)"
    R"(</InitiateMultipartUploadResult>)";

const Text CompleteXml =
    R"(<?xml version="1.0" encoding="UTF-8"?>)"
    R"(<CompleteMultipartUploadResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">)"
    R"(<Bucket>archive</Bucket><Key>k</Key><ETag>"done"</ETag>)"
    R"(</CompleteMultipartUploadResult>)";

const Text TaggingXml =
    R"(<?xml version="1.0" encoding="UTF-8"?>)"
    R"(<Tagging xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><TagSet></TagSet></Tagging>)";

const Text ObjectBody = "hello, s3";

//-------------------------------------------------------------------------
// The stand-in's answer to each S3 operation the node makes
//-------------------------------------------------------------------------
test::StandInReply s3Reply(const test::StandInRequest &request) {
    const auto params = request.params();
    const auto xml = std::vector<std::pair<Text, Text>>{
        {"Content-Type", "application/xml"}};

    if (request.method == "GET" && params.count("list-type"))
        return {200, xml, ListXml};
    if (request.method == "GET" && params.count("tagging"))
        return {200, xml, TaggingXml};
    if (request.method == "PUT" && params.count("tagging")) return {200};
    if (request.method == "POST" && params.count("uploads"))
        return {200, xml, InitiateXml};
    if (request.method == "PUT" && params.count("partNumber"))
        return {200, {{"ETag", _ts("\"part-", params.at("partNumber"), "\"")}}};
    if (request.method == "POST" && params.count("uploadId"))
        return {200, xml, CompleteXml};
    if (request.method == "PUT") return {200, {{"ETag", "\"put\""}}};
    if (request.method == "GET")
        return {200, {{"Content-Type", "text/plain"}, {"ETag", "\"e1\""}},
                ObjectBody};
    return {200};
}

//-------------------------------------------------------------------------
// Installs the task's egress section, the stand-in as its proxy
//-------------------------------------------------------------------------
//-------------------------------------------------------------------------
// Uninstalls the egress section when it goes: on a passing test and on a
// failed assertion alike. Declared after the stand-in it names, it goes
// first, so the section never outlives its listener (R333)
//-------------------------------------------------------------------------
struct InstalledProxy {
    InstalledProxy() = default;
    InstalledProxy(const InstalledProxy &) = delete;
    InstalledProxy &operator=(const InstalledProxy &) = delete;
    ~InstalledProxy() { egress::uninstall(); }
};

[[nodiscard]] InstalledProxy installProxy(int port) {
    egress::uninstall();
    auto task = json::parse(
        _ts(R"({"egress": {"runtime": "spawn", "host": "127.0.0.1",
                           "ports": {"http": )",
            port, R"(, "connect": )", port, "}}}"));
    REQUIRE_NO_ERROR(task);
    (*task)["egress"]["token"] = TestToken;
    REQUIRE_NO_ERROR(egress::install(*task));
    return InstalledProxy{};
}

//-------------------------------------------------------------------------
// The node's service config, its credential the resolved value the server
// writes, aimed at proxyUrl (<proxy>/h/s3)
//-------------------------------------------------------------------------
json::Value objstoreService(TextView mode, TextView proxyUrl,
                            TextView extra = "{}") {
    auto service = json::parse(_ts(
        R"({"type": "objstore", "name": "S3", "mode": ")", mode,
        R"(", "parameters": {}, "buckets": ["photos", "docs"],
            "include": ["photos/2024/*", "docs/*"],
            "credential": {"control": "=control/)",
        TestControl, R"(", "node": ")", TestNode, R"(", "url": ")", proxyUrl,
        R"("}})"));
    REQUIRE_NO_ERROR(service);
    auto overrides = json::parse(Text{extra});
    REQUIRE_NO_ERROR(overrides);
    service->merge(*overrides);
    return *service;
}

//-------------------------------------------------------------------------
// A job config that holds a service
//-------------------------------------------------------------------------
json::Value jobFor(const json::Value &service) {
    json::Value job;
    job["taskId"] = "5de21787-1b81-44da-a5e5-eb64e9a49830";
    job["nodeId"] = "fa880af7-0299-471a-aa92-dca1062f1f7d";
    job["config"]["service"] = service;
    return job;
}

//-------------------------------------------------------------------------
// A source endpoint for the service
//-------------------------------------------------------------------------
ErrorOr<ServiceEndpoint> sourceEndpoint(const json::Value &job) {
    return IServiceEndpoint::getSourceEndpoint(
        {.jobConfig = job,
         .taskConfig = job["config"],
         .serviceConfig = job["config"]["service"],
         .openMode = OPEN_MODE::SOURCE});
}

//-------------------------------------------------------------------------
// What every request to the proxy carries, and what none does
//-------------------------------------------------------------------------
void requireProxied(const test::StandInRequest &request) {
    INFO((request.method + " " + request.target).c_str());

    // Path style under the proxy's /h/s3 prefix, no empty segment
    REQUIRE(request.path.starts_with("/h/s3/"));
    REQUIRE(request.path.find("//") == Text::npos);

    // The label and the token, in the proxy's headers
    REQUIRE(request.header(egress::CredentialHeader) == TestLabel);
    REQUIRE(request.header(egress::EngineHeader) == TestToken);

    // No signature, session token or signing date: the proxy signs
    REQUIRE(!request.has("authorization"));
    REQUIRE(!request.has("x-amz-security-token"));
    REQUIRE(!request.has("x-amz-date"));
    for (const auto &[name, value] : request.headers)
        REQUIRE(value.find("AWS4-HMAC-SHA256") == Text::npos);

    // The body unhashed, never aws-chunked
    REQUIRE(request.header("x-amz-content-sha256") == "UNSIGNED-PAYLOAD");
    REQUIRE(!request.has("x-amz-trailer"));
    REQUIRE(request.header("content-encoding").find("aws-chunked") ==
            Text::npos);
}

//-------------------------------------------------------------------------
// Whether a request carries a checksum the SDK computed
//-------------------------------------------------------------------------
bool hasChecksum(const test::StandInRequest &request) {
    if (request.has("content-md5") ||
        request.has("x-amz-sdk-checksum-algorithm"))
        return true;
    for (const auto &[name, value] : request.headers)
        if (name.starts_with("x-amz-checksum-")) return true;
    return false;
}

//-------------------------------------------------------------------------
// The requests of one kind, in arrival order
//-------------------------------------------------------------------------
std::vector<test::StandInRequest> requestsWhere(
    const test::StandInProxy &proxy,
    const std::function<bool(const test::StandInRequest &)> &match) {
    std::vector<test::StandInRequest> found;
    for (const auto &request : proxy.requests())
        if (match(request)) found.push_back(request);
    return found;
}

//-------------------------------------------------------------------------
/// @details
///		Bounds a socket's reads and writes to five seconds, so a peer that
///		sends nothing (no TLS bytes after connecting, no reply) fails the
///		call that waits for it, and never hangs the worker or the test's
///		teardown (R333)
//-------------------------------------------------------------------------
void boundIo(test::StandInProxy::Socket socket) noexcept {
#if ROCKETRIDE_PLAT_WIN
    const DWORD wait = 5000;
    ::setsockopt(socket, SOL_SOCKET, SO_RCVTIMEO, _reCast<const char *>(&wait),
                 sizeof(wait));
    ::setsockopt(socket, SOL_SOCKET, SO_SNDTIMEO, _reCast<const char *>(&wait),
                 sizeof(wait));
#else
    const timeval wait{5, 0};
    ::setsockopt(socket, SOL_SOCKET, SO_RCVTIMEO, &wait, sizeof(wait));
    ::setsockopt(socket, SOL_SOCKET, SO_SNDTIMEO, &wait, sizeof(wait));
#endif
}

//-------------------------------------------------------------------------
/// @details
///		A TLS listener whose certificate nobody trusts: a fresh self-signed
///		one for 127.0.0.1. It counts the handshakes clients start and the
///		requests that reach it after one; a client that verifies the
///		certificate starts a handshake and never sends a request
//-------------------------------------------------------------------------
class UntrustedTls {
public:
    UntrustedTls() {
#if ROCKETRIDE_PLAT_WIN
        WSADATA data;
        WSAStartup(MAKEWORD(2, 2), &data);
#endif
        // Step 1: a key and a self-signed certificate for 127.0.0.1
        m_key = EVP_EC_gen("P-256");
        m_cert = X509_new();
        if (!m_key || !m_cert) return;
        X509_set_version(m_cert, 2);
        ASN1_INTEGER_set(X509_get_serialNumber(m_cert), 1);
        X509_gmtime_adj(X509_getm_notBefore(m_cert), -3600);
        X509_gmtime_adj(X509_getm_notAfter(m_cert), 3600);
        X509_set_pubkey(m_cert, m_key);
        auto name = X509_get_subject_name(m_cert);
        X509_NAME_add_entry_by_txt(
            name, "CN", MBSTRING_ASC,
            _reCast<const unsigned char *>("127.0.0.1"), -1, -1, 0);
        X509_set_issuer_name(m_cert, name);
        X509V3_CTX ctx;
        X509V3_set_ctx_nodb(&ctx);
        X509V3_set_ctx(&ctx, m_cert, m_cert, nullptr, nullptr, 0);
        if (auto ext = X509V3_EXT_conf_nid(nullptr, &ctx, NID_subject_alt_name,
                                           "IP:127.0.0.1")) {
            X509_add_ext(m_cert, ext, -1);
            X509_EXTENSION_free(ext);
        }
        X509_sign(m_cert, m_key, EVP_sha256());

        // Step 2: a server context with it
        m_ctx = SSL_CTX_new(TLS_server_method());
        if (!m_ctx || SSL_CTX_use_certificate(m_ctx, m_cert) != 1 ||
            SSL_CTX_use_PrivateKey(m_ctx, m_key) != 1)
            return;

        // Step 3: a listener on a free loopback port
        m_listener = ::socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        if (m_listener == test::StandInProxy::NoSocket) return;
        sockaddr_in address{};
        address.sin_family = AF_INET;
        address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        if (::bind(m_listener, _reCast<sockaddr *>(&address),
                   sizeof(address)) != 0 ||
            ::listen(m_listener, 16) != 0)
            return;
#if ROCKETRIDE_PLAT_WIN
        int length = sizeof(address);
#else
        socklen_t length = sizeof(address);
#endif
        ::getsockname(m_listener, _reCast<sockaddr *>(&address), &length);
        m_port = ntohs(address.sin_port);
        m_acceptor = std::thread([this] { serve(); });
    }

    ~UntrustedTls() {
        m_stop = true;
        if (m_acceptor.joinable()) m_acceptor.join();
        if (m_listener != test::StandInProxy::NoSocket) closeSocket(m_listener);
        if (m_ctx) SSL_CTX_free(m_ctx);
        if (m_cert) X509_free(m_cert);
        if (m_key) EVP_PKEY_free(m_key);
#if ROCKETRIDE_PLAT_WIN
        WSACleanup();
#endif
    }

    UntrustedTls(const UntrustedTls &) = delete;
    UntrustedTls &operator=(const UntrustedTls &) = delete;

    explicit operator bool() const noexcept { return m_port != 0; }

    /// The port it listens on
    int port() const noexcept { return m_port; }

    /// https://127.0.0.1:<port><path>
    Text url(TextView path = {}) const {
        return _ts("https://127.0.0.1:", m_port, path);
    }

    /// Connections accepted (each a handshake a client started)
    int handshakes() const noexcept { return m_handshakes; }

    /// Requests read after a completed handshake
    int requests() const noexcept { return m_requests; }

private:
    static void closeSocket(test::StandInProxy::Socket socket) noexcept {
#if ROCKETRIDE_PLAT_WIN
        ::closesocket(socket);
#else
        ::close(socket);
#endif
    }

    /// One connection at a time: the handshake, then one request
    void serve() {
        while (!m_stop) {
            fd_set set;
            FD_ZERO(&set);
            FD_SET(m_listener, &set);
            timeval wait{0, 50 * 1000};
            if (::select((int)m_listener + 1, &set, nullptr, nullptr, &wait) <=
                0)
                continue;
            auto client = ::accept(m_listener, nullptr, nullptr);
            if (client == test::StandInProxy::NoSocket) continue;
            boundIo(client);
            ++m_handshakes;

            auto ssl = SSL_new(m_ctx);
            SSL_set_fd(ssl, (int)client);
            if (SSL_accept(ssl) == 1) {
                char buffer[4096];
                if (SSL_read(ssl, buffer, sizeof(buffer)) > 0) {
                    ++m_requests;
                    const char reply[] =
                        "HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n";
                    SSL_write(ssl, reply, (int)sizeof(reply) - 1);
                }
                SSL_shutdown(ssl);
            }
            SSL_free(ssl);
            ERR_clear_error();
            closeSocket(client);
        }
    }

    EVP_PKEY *m_key = nullptr;
    X509 *m_cert = nullptr;
    SSL_CTX *m_ctx = nullptr;
    test::StandInProxy::Socket m_listener = test::StandInProxy::NoSocket;
    int m_port = 0;
    std::atomic<bool> m_stop{false};
    std::atomic<int> m_handshakes{0};
    std::atomic<int> m_requests{0};
    std::thread m_acceptor;
};

//-------------------------------------------------------------------------
/// @details
///		The TLS test's control: a client that does NOT verify the
///		listener's certificate connects, completes the handshake and
///		sends one request, and reads the reply. True when all of that
///		went through: the listener serves any client that skips
///		verification, so a client that sends nothing refused its
///		certificate
///	@param[in]	port
///		The listener's port
//-------------------------------------------------------------------------
bool unverifiedRequest(int port) {
    auto ctx = SSL_CTX_new(TLS_client_method());
    if (!ctx) return false;
    SSL_CTX_set_verify(ctx, SSL_VERIFY_NONE, nullptr);

    auto client = ::socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    address.sin_port = htons(_cast<uint16_t>(port));
    bool sent = false;
    if (client != test::StandInProxy::NoSocket) boundIo(client);
    if (client != test::StandInProxy::NoSocket &&
        ::connect(client, _reCast<sockaddr *>(&address), sizeof(address)) ==
            0) {
        auto ssl = SSL_new(ctx);
        SSL_set_fd(ssl, (int)client);
        const char request[] =
            "GET /h/s3/photos HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n";
        char reply[256];
        sent = SSL_connect(ssl) == 1 &&
               SSL_write(ssl, request, (int)sizeof(request) - 1) > 0 &&
               SSL_read(ssl, reply, sizeof(reply)) > 0;
        SSL_shutdown(ssl);
        SSL_free(ssl);
    }
    if (client != test::StandInProxy::NoSocket) {
#if ROCKETRIDE_PLAT_WIN
        ::closesocket(client);
#else
        ::close(client);
#endif
    }
    SSL_CTX_free(ctx);
    ERR_clear_error();
    return sent;
}

//-------------------------------------------------------------------------
/// @details
///		A loopback port nothing listens on: bound, then closed again
//-------------------------------------------------------------------------
int closedPort() {
    auto probe = ::socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    ::bind(probe, _reCast<sockaddr *>(&address), sizeof(address));
#if ROCKETRIDE_PLAT_WIN
    int length = sizeof(address);
#else
    socklen_t length = sizeof(address);
#endif
    ::getsockname(probe, _reCast<sockaddr *>(&address), &length);
#if ROCKETRIDE_PLAT_WIN
    ::closesocket(probe);
#else
    ::close(probe);
#endif
    return ntohs(address.sin_port);
}

//-------------------------------------------------------------------------
/// @details
///		An entry for an object of the objstore service
///	@param[in]	path
///		bucket/key
//-------------------------------------------------------------------------
Entry objectEntry(TextView path) {
    Url url;
    REQUIRE_NO_ERROR(
        Url::toUrl("objstore"_itv, engine::store::Path{path}, url));
    Entry entry{url};
    entry.size(ObjectBody.size());
    return entry;
}

TEST_CASE("objstore: a key the proxy cannot send safely is named with why") {
    // R261: the proxy refuses a key that climbs above its bucket, naming
    // why; the node shows that sentence, and no blanket limit of its own
    using namespace objstoreTest;
    test::StandInProxy proxy{[](const test::StandInRequest &) {
        return test::StandInReply{
            403,
            {{"Content-Type", "application/json"}, {"x-rr-proxy", "refused"}},
            R"({"error": "object_name_refused", "message": "The object name climbs above its bucket with '..'; such a name cannot be sent safely: the s3 credential is not used for it"})"};
    }};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    auto job = jobFor(objstoreService("source", proxy.url("/h/s3")));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);

    engine::store::Path path{"docs"};
    auto ccode =
        (*endpoint)->scanObjects(path, [](Entry &) -> Error { return {}; });
    REQUIRE(ccode);
    REQUIRE(ccode.message().find("HTTP 403, The object name climbs above "
                                 "its bucket with '..'") != Text::npos);
    REQUIRE(ccode.message().find("is refused too") == Text::npos);
    REQUIRE(proxy.requests().size() == 1);

    egress::uninstall();
}

//-------------------------------------------------------------------------
/// @details
///		A reply with a status and no body, the proxy's refusal marker on
///		it when refused, its JSON body then
//-------------------------------------------------------------------------
test::StandInReply statusReply(int status, bool refused = false) {
    if (!refused) return test::StandInReply{status};
    return test::StandInReply{
        status,
        {{"Content-Type", "application/json"}, {"x-rr-proxy", "refused"}},
        R"({"error": "request_not_allowed", "message": "not granted"})"};
}

//-------------------------------------------------------------------------
/// @details
///		Whether a request is a HeadBucket: HEAD on /h/s3/<bucket>, with
///		nothing after the bucket but an optional "/"
//-------------------------------------------------------------------------
bool isHeadBucket(const test::StandInRequest &request) {
    if (request.method != "HEAD" || !request.path.starts_with("/h/s3/"))
        return false;
    Text rest = request.path.substr(6);
    if (rest.ends_with("/")) rest.pop_back();
    return !rest.empty() && rest.find('/') == Text::npos;
}

//-------------------------------------------------------------------------
/// @details
///		A store whose objects all answer a HeadObject with objectStatus
///		(404 with no body, as S3 answers a missing object), and whose
///		buckets answer a HeadBucket 200 when listed in existing, else 404
//-------------------------------------------------------------------------
test::StandInProxy::Handler storeReply(int objectStatus,
                                       std::vector<Text> existing) {
    return [objectStatus, existing](const test::StandInRequest &request) {
        if (isHeadBucket(request)) {
            Text bucket = request.path.substr(6);
            if (bucket.ends_with("/")) bucket.pop_back();
            bool found = std::find(existing.begin(), existing.end(), bucket) !=
                         existing.end();
            return statusReply(found ? 200 : 404);
        }
        return statusReply(objectStatus);
    };
}

//-------------------------------------------------------------------------
/// @details
///		How many HeadBuckets the stand-in received for a bucket
//-------------------------------------------------------------------------
size_t headBuckets(const test::StandInProxy &proxy, TextView bucket) {
    size_t count = 0;
    for (const auto &request : proxy.requests())
        if (isHeadBucket(request) &&
            (request.path == _ts("/h/s3/", bucket) ||
             request.path == _ts("/h/s3/", bucket, "/")))
            ++count;
    return count;
}

}  // namespace objstoreTest

TEST_CASE("objstore: lists a bucket through the proxy, path style") {
    using namespace objstoreTest;
    test::StandInProxy proxy{s3Reply};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    auto job = jobFor(objstoreService("source", proxy.url("/h/s3")));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);

    std::vector<std::pair<Text, bool>> found;
    engine::store::Path path{"photos/2024"};
    REQUIRE_NO_ERROR((*endpoint)->scanObjects(path, [&](Entry &entry) -> Error {
        found.emplace_back(entry.name(), entry.isContainer());
        return {};
    }));

    // What the listing named: the folder and the object
    REQUIRE(found.size() == 2);
    REQUIRE(found[0] == std::pair<Text, bool>{"sub", true});
    REQUIRE(found[1] == std::pair<Text, bool>{"a.txt", false});

    // One ListObjectsV2, on the bucket under /h/s3. Its prefix is what
    // proves the leading-slash MUST: the objstore service kept a key's
    // leading "/" before, so it listed prefix=/2024/ (a key's empty
    // path segment the SDK drops itself, so a GET never showed it)
    auto requests = proxy.requests();
    REQUIRE(requests.size() == 1);
    requireProxied(requests[0]);
    REQUIRE(requests[0].method == "GET");
    REQUIRE((requests[0].path == "/h/s3/photos" ||
             requests[0].path == "/h/s3/photos/"));
    auto params = requests[0].params();
    REQUIRE(params["list-type"] == "2");
    REQUIRE((params["prefix"] == "2024%2F" || params["prefix"] == "2024/"));
    REQUIRE(!hasChecksum(requests[0]));
}

TEST_CASE("objstore: the root lists the node's buckets, and no ListBuckets "
          "leaves") {
    using namespace objstoreTest;
    test::StandInProxy proxy{s3Reply};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    auto job = jobFor(objstoreService("source", proxy.url("/h/s3")));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);

    // The root: the buckets the node lists, from its config
    std::vector<Text> buckets;
    engine::store::Path root;
    REQUIRE_NO_ERROR((*endpoint)->scanObjects(root, [&](Entry &entry) -> Error {
        REQUIRE(entry.isContainer());
        buckets.push_back(entry.name());
        return {};
    }));
    REQUIRE(buckets == std::vector<Text>{"photos", "docs"});

    // A bucket the node does not list is refused, never asked for
    engine::store::Path other{"private/x"};
    REQUIRE((*endpoint)->scanObjects(other, [](Entry &) -> Error {
        return {};
    }));

    // Nothing left the node: no GET / (ListBuckets), no other bucket
    REQUIRE(proxy.requests().empty());
}

TEST_CASE("objstore: an include path outside its buckets is refused before "
          "anything leaves") {
    using namespace objstoreTest;
    test::StandInProxy proxy{s3Reply};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    // An include path in a bucket buckets does not list
    auto outside = jobFor(objstoreService(
        "source", proxy.url("/h/s3"), R"({"include": ["private/*"]})"));
    auto refused = sourceEndpoint(outside);
    REQUIRE(refused.hasCcode());
    REQUIRE(refused.ccode().message().find(
                "The include path 'private/*' is in the bucket 'private', "
                "which is not in buckets") != Text::npos);

    // A pattern names no bucket
    auto pattern = jobFor(objstoreService(
        "source", proxy.url("/h/s3"), R"({"include": ["*/folder/*"]})"));
    refused = sourceEndpoint(pattern);
    REQUIRE(refused.hasCcode());
    REQUIRE(refused.ccode().message().find(
                "is in the bucket '*', which is not in buckets") !=
            Text::npos);

    // No buckets listed at all
    auto none = jobFor(objstoreService("source", proxy.url("/h/s3"),
                                       R"({"buckets": [], "include": []})"));
    refused = sourceEndpoint(none);
    REQUIRE(refused.hasCcode());
    REQUIRE(refused.ccode().message().find("No bucket is listed in buckets") !=
            Text::npos);

    REQUIRE(proxy.requests().empty());
}

TEST_CASE("objstore: a proxy refusal is named as the proxy's") {
    using namespace objstoreTest;
    test::StandInProxy proxy{[](const test::StandInRequest &) {
        return test::StandInReply{
            403,
            {{"Content-Type", "application/json"}, {"x-rr-proxy", "refused"}},
            R"({"error": "request_not_allowed", "message": "not granted"})"};
    }};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    auto job = jobFor(objstoreService("source", proxy.url("/h/s3")));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);

    engine::store::Path path{"docs"};
    auto ccode = (*endpoint)->scanObjects(path, [](Entry &) -> Error {
        return {};
    });
    REQUIRE(ccode);
    REQUIRE(ccode.message().find("egress proxy refused") != Text::npos);
    REQUIRE(ccode.message().find("HTTP 403") != Text::npos);
    REQUIRE(ccode.message().find("HTTP 403, not granted") != Text::npos);
    REQUIRE(ccode.message().find("'docs'") != Text::npos);

    // A 403 is never retried
    REQUIRE(proxy.requests().size() == 1);
}

TEST_CASE(
    "objstore: only a refusal about scope points at the bucket, and a "
    "refused signature names key and region") {
    // R344 O16 and O3: an unreachable store, a refused destination or a
    // timeout is the proxy's sentence alone; the store's own
    // SignatureDoesNotMatch names the region as well as the key
    using namespace objstoreTest;
    test::StandInProxy proxy{s3Reply};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());
    auto job = jobFor(objstoreService("source", proxy.url("/h/s3")));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);

    auto scan = [&] {
        engine::store::Path path{"docs"};
        return (*endpoint)->scanObjects(path,
                                        [](Entry &) -> Error { return {}; });
    };
    auto proxyRefusal = [](int status, TextView code) {
        return [status, code = Text{code}](const test::StandInRequest &) {
            return test::StandInReply{
                status,
                {{"Content-Type", "application/json"},
                 {"x-rr-proxy", "refused"}},
                _ts(R"({"error": ")", code, R"(", "message": "said so"})")};
        };
    };

    for (const auto &[status, code] :
         std::vector<std::pair<int, Text>>{{502, "upstream_unreachable"},
                                           {504, "upstream_timeout"},
                                           {403, "destination_refused"}}) {
        INFO(code);
        proxy.reply(proxyRefusal(status, code));
        auto ccode = scan();
        REQUIRE(ccode);
        REQUIRE(ccode.message().find(_ts("(HTTP ", status, ", said so)").c_str()) !=
                Text::npos);
        REQUIRE(ccode.message().find("check that it lists the bucket") ==
                Text::npos);
        // A store not reached was never refused (O16)
        REQUIRE((ccode.message().find("could not be reached through the "
                                      "egress proxy") != Text::npos) ==
                (status != 403));
        REQUIRE(ccode.message().find("CA certificate") == Text::npos);
    }

    // A failed TLS check passes the proxy's cause on, and names the
    // connection's two fields that settle it (O7)
    proxy.reply([](const test::StandInRequest &) {
        return test::StandInReply{
            502,
            {{"Content-Type", "application/json"}, {"x-rr-proxy", "refused"}},
            R"({"error": "upstream_unreachable", "message": "s3 could not be )"
            R"(reached: the TLS check of its certificate failed: its )"
            R"(certificate is self-signed and no CA given for it trusts it"})"};
    });
    auto tls = scan();
    REQUIRE(tls);
    REQUIRE(tls.message().find("its certificate is self-signed") != Text::npos);
    REQUIRE(tls.message().find("CA certificate (optional)") != Text::npos);
    REQUIRE(tls.message().find("Verify the store's certificate") != Text::npos);

    // A refusal about scope still names the bucket
    proxy.reply(proxyRefusal(403, "request_not_allowed"));
    auto scoped = scan();
    REQUIRE(scoped);
    REQUIRE(scoped.message().find("check that it lists the bucket 'docs'") !=
            Text::npos);

    // The store's own refusal of the signature
    proxy.reply([](const test::StandInRequest &) {
        return test::StandInReply{
            403,
            {{"Content-Type", "application/xml"}},
            R"(<?xml version="1.0" encoding="UTF-8"?><Error>)"
            R"(<Code>SignatureDoesNotMatch</Code>)"
            R"(<Message>The request signature we calculated does not match)"
            R"(</Message></Error>)"};
    });
    auto signature = scan();
    REQUIRE(signature);
    REQUIRE(signature.message().find("SignatureDoesNotMatch") != Text::npos);
    REQUIRE(signature.message().find("access key and secret") != Text::npos);
    REQUIRE(signature.message().find("its region") != Text::npos);
    REQUIRE(signature.message().find("InvalidSecretKey") == Text::npos);
}

TEST_CASE("objstore: gets an object through the proxy") {
    using namespace objstoreTest;
    test::StandInProxy proxy{s3Reply};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    auto job = jobFor(objstoreService("source", proxy.url("/h/s3")));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);

    // A null target to render into
    json::Value targetJob;
    targetJob["taskId"] = job["taskId"];
    targetJob["config"] = json::ValueType::objectValue;
    auto target = IServiceEndpoint::getTargetEndpoint(
        {.jobConfig = targetJob,
         .taskConfig = targetJob["config"],
         .openMode = OPEN_MODE::TARGET});
    REQUIRE_NO_ERROR(target);

    // The key travels as written, under /h/s3/<bucket>. (The leading-slash
    // MUST is proved by the list test's prefix: the SDK drops an empty path
    // segment itself, so a GET passed on the old code too)
    Url url;
    REQUIRE_NO_ERROR(Url::toUrl(
        "objstore"_itv, engine::store::Path{"photos/2024/a.txt"}, url));
    Entry entry{url};
    entry.size(ObjectBody.size());

    auto sourcePipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(sourcePipe);
    auto targetPipe = (*target)->getPipe();
    REQUIRE_NO_ERROR(targetPipe);
    REQUIRE_NO_ERROR((*targetPipe)->open(entry));
    REQUIRE_NO_ERROR((*sourcePipe)->renderObject(*targetPipe, entry));
    REQUIRE_NO_ERROR((*targetPipe)->close());
    (*target)->putPipe(*targetPipe);
    (*endpoint)->putPipe(*sourcePipe);
    REQUIRE(!entry.objectFailed());

    auto gets = requestsWhere(proxy, [](const test::StandInRequest &r) {
        return r.method == "GET";
    });
    REQUIRE(gets.size() == 1);
    requireProxied(gets[0]);
    REQUIRE(gets[0].path == "/h/s3/photos/2024/a.txt");
    REQUIRE(!hasChecksum(gets[0]));
}

TEST_CASE("objstore: puts and tags an object through the proxy") {
    using namespace objstoreTest;
    test::StandInProxy proxy{s3Reply};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    // A target endpoint storing into the bucket archive
    auto service = objstoreService(
        "target", proxy.url("/h/s3"),
        R"({"parameters": {"storePath": "archive"}, "buckets": ["archive"],
            "include": []})");
    json::Value config;
    config["config"]["service"] = service;
    IFilterTest filter({}, config);
    REQUIRE_NO_ERROR(filter.connect(OPEN_MODE::TARGET));

    auto pipe = filter.openObject("docs/report.txt");
    REQUIRE_NO_ERROR(pipe);
    REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe));
    Text body(42, 'x');
    REQUIRE_NO_ERROR(filter.writeTagData(*pipe, body.size(), body.data()));
    REQUIRE_NO_ERROR(filter.writeTagEndStream(*pipe));
    REQUIRE_NO_ERROR(filter.closeObject(*pipe));

    for (const auto &request : proxy.requests()) requireProxied(request);

    // One PutObject: a plain body, exactly the object, with no checksum
    auto puts = requestsWhere(proxy, [](const test::StandInRequest &r) {
        return r.method == "PUT" && !r.params().count("tagging");
    });
    REQUIRE(puts.size() == 1);
    REQUIRE(puts[0].path.starts_with("/h/s3/archive/"));
    REQUIRE(puts[0].path.ends_with("report.txt"));
    REQUIRE(puts[0].body == body);
    REQUIRE(!hasChecksum(puts[0]));

    // Its tags read, then written. PutObjectTagging requires a checksum:
    // sent as a header over the plain XML body, never in a trailer
    auto tagReads = requestsWhere(proxy, [](const test::StandInRequest &r) {
        return r.method == "GET" && r.params().count("tagging");
    });
    REQUIRE(tagReads.size() == 1);
    auto tagWrites = requestsWhere(proxy, [](const test::StandInRequest &r) {
        return r.method == "PUT" && r.params().count("tagging");
    });
    REQUIRE(tagWrites.size() == 1);
    REQUIRE(tagWrites[0].path == puts[0].path);
    REQUIRE(tagWrites[0].body.find("<Tagging") != Text::npos);
    REQUIRE(hasChecksum(tagWrites[0]));
}

TEST_CASE("objstore: a multipart upload through the proxy") {
    using namespace objstoreTest;
    test::StandInProxy proxy{s3Reply};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    auto service = objstoreService(
        "target", proxy.url("/h/s3"),
        R"({"parameters": {"storePath": "archive"}, "buckets": ["archive"],
            "include": []})");
    json::Value config;
    config["config"]["service"] = service;
    IFilterTest filter({}, config);
    REQUIRE_NO_ERROR(filter.connect(OPEN_MODE::TARGET));

    // Over the 8 MB part size: two parts, 8 MB and 1 MB
    const size_t size = 9 * 1024 * 1024;
    Text body(size, 'm');
    auto entry = filter.getDummyEntry("docs/big.bin");
    entry.size(size);

    auto pipe = filter.getPipe();
    REQUIRE_NO_ERROR(pipe);
    REQUIRE_NO_ERROR((*pipe)->open(entry));
    REQUIRE_NO_ERROR(filter.writeTagBeginObject(*pipe, entry));
    REQUIRE_NO_ERROR(filter.writeTagBeginStream(*pipe));
    REQUIRE_NO_ERROR(filter.writeTagData(*pipe, body.size(), body.data()));
    REQUIRE_NO_ERROR(filter.writeTagEndStream(*pipe));
    REQUIRE_NO_ERROR(filter.closeObject(*pipe));
    REQUIRE(!entry.objectFailed());

    for (const auto &request : proxy.requests()) requireProxied(request);

    // Started, two parts, completed
    auto starts = requestsWhere(proxy, [](const test::StandInRequest &r) {
        return r.method == "POST" && r.params().count("uploads");
    });
    REQUIRE(starts.size() == 1);
    REQUIRE(starts[0].path.starts_with("/h/s3/archive/"));

    auto parts = requestsWhere(proxy, [](const test::StandInRequest &r) {
        return r.method == "PUT" && r.params().count("partNumber");
    });
    REQUIRE(parts.size() == 2);
    REQUIRE(parts[0].params()["partNumber"] == "1");
    REQUIRE(parts[0].params()["uploadId"] == "upload-1");
    REQUIRE(parts[0].body.size() == 8 * 1024 * 1024);
    REQUIRE(parts[1].params()["partNumber"] == "2");
    REQUIRE(parts[1].body.size() == 1024 * 1024);
    REQUIRE(parts[0].body + parts[1].body == body);
    for (const auto &part : parts) {
        REQUIRE(part.path == starts[0].path);
        REQUIRE(!hasChecksum(part));
    }

    auto completes = requestsWhere(proxy, [](const test::StandInRequest &r) {
        return r.method == "POST" && r.params().count("uploadId");
    });
    REQUIRE(completes.size() == 1);
    REQUIRE(completes[0].params()["uploadId"] == "upload-1");
    REQUIRE(completes[0].body.find("<PartNumber>1</PartNumber>") != Text::npos);
    REQUIRE(completes[0].body.find("<PartNumber>2</PartNumber>") != Text::npos);
    REQUIRE(completes[0].body.find("\"part-2\"") != Text::npos);
}

TEST_CASE("objstore: the proxy's TLS is verified") {
    using namespace objstoreTest;
    UntrustedTls tls;
    REQUIRE(tls);

    // The proxy over TLS (as under k8s), with a certificate nobody trusts
    auto installed = installProxy(tls.port());
    auto job = jobFor(objstoreService("source", tls.url("/h/s3")));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);

    engine::store::Path path{"photos"};
    REQUIRE((*endpoint)->scanObjects(path, [](Entry &) -> Error {
        return {};
    }));

    // The client reached the listener and refused its certificate: a
    // handshake began, and no request was ever sent
    REQUIRE(tls.handshakes() >= 1);
    REQUIRE(tls.requests() == 0);

    // The control: a client that skips verification gets through to the
    // same listener and its request is read. So the node's failure above
    // is its certificate check, not a listener that serves nobody
    REQUIRE(unverifiedRequest(tls.port()));
    REQUIRE(tls.requests() == 1);
}

TEST_CASE("objstore: stat calls an object deleted only on the store's own "
          "404") {
    using namespace objstoreTest;
    test::StandInProxy proxy{s3Reply};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    auto job = jobFor(objstoreService("source", proxy.url("/h/s3")));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = objectEntry("docs/a.txt");

    // There: not deleted
    auto result = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(result);
    REQUIRE(result.value() == false);

    // The store's own 404 in a bucket that exists: deleted. A HeadObject's
    // 404 has no body, so the node asks whether the bucket exists after
    // each one, never trusting an earlier answer
    proxy.reply(storeReply(404, {"docs"}));
    for (const auto &name : {"docs/a.txt", "docs/b.txt", "docs/c/d.txt"}) {
        auto gone = objectEntry(name);
        result = (*pipe)->stat(gone);
        REQUIRE_NO_ERROR(result);
        REQUIRE(result.value() == true);
    }
    REQUIRE(headBuckets(proxy, "docs") == 3);

    // The bucket is deleted mid-run: the next bare 404 in it is an error,
    // although the bucket answered 200 a moment ago
    proxy.reply(storeReply(404, {}));
    auto afterDelete = objectEntry("docs/e.txt");
    result = (*pipe)->stat(afterDelete);
    REQUIRE(result.hasCcode());
    REQUIRE(result.ccode().message().find("'docs' was not found") !=
            Text::npos);

    // The same bare 404 in a bucket that is gone (HeadBucket 404): an
    // error, never every object in it deleted, asked for each object
    proxy.clear();
    for (const auto &name : {"photos/a.txt", "photos/b.txt"}) {
        auto inMissing = objectEntry(name);
        result = (*pipe)->stat(inMissing);
        REQUIRE(result.hasCcode());
        REQUIRE(result.ccode().message().find("'photos' was not found") !=
                Text::npos);
    }
    REQUIRE(headBuckets(proxy, "photos") == 2);

    // Anything else is an error, never a deletion: the proxy's refusals
    // (its 404 and 400 too), an authorization failure, the store's 5xx
    for (const auto &[status, refused] : std::vector<std::pair<int, bool>>{
             {404, true}, {400, true}, {403, true}, {401, false},
             {403, false}, {503, false}}) {
        INFO(_ts("HTTP ", status, refused ? " refused by the proxy" : "")
                 .c_str());
        proxy.reply([status = status, refused = refused](
                        const test::StandInRequest &) {
            return statusReply(status, refused);
        });
        result = (*pipe)->stat(entry);
        REQUIRE(result.hasCcode());
    }

    // The bucket's own HeadBucket fails (a 5xx): an error, not a deletion
    proxy.reply([](const test::StandInRequest &request) {
        return statusReply(isHeadBucket(request) ? 503 : 404);
    });
    result = (*pipe)->stat(entry);
    REQUIRE(result.hasCcode());
    (*endpoint)->putPipe(*pipe);

    // No response at all: an error too
    auto deadJob = jobFor(objstoreService(
        "source", _ts("http://127.0.0.1:", closedPort(), "/h/s3")));
    auto deadEndpoint = sourceEndpoint(deadJob);
    REQUIRE_NO_ERROR(deadEndpoint);
    auto deadPipe = (*deadEndpoint)->getPipe();
    REQUIRE_NO_ERROR(deadPipe);
    result = (*deadPipe)->stat(entry);
    REQUIRE(result.hasCcode());
    (*deadEndpoint)->putPipe(*deadPipe);
}

TEST_CASE("objstore: a refused call, then the next call on the same pipe") {
    using namespace objstoreTest;
    test::StandInProxy proxy{
        [](const test::StandInRequest &) { return statusReply(403, true); }};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    auto job = jobFor(objstoreService("source", proxy.url("/h/s3")));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = objectEntry("docs/a.txt");

    // A refused DeleteObject drops the pipe's client, with the proxy's
    // own words in the error
    auto ccode = (*pipe)->removeObject(entry);
    REQUIRE(ccode);
    REQUIRE(ccode.message().find("HTTP 403, not granted") != Text::npos);

    // The next call makes its client again rather than use none
    proxy.reply(s3Reply);
    auto result = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(result);
    REQUIRE(result.value() == false);
    (*endpoint)->putPipe(*pipe);
}

TEST_CASE("objstore: a target's store bucket must be in buckets") {
    // The proxy grants the buckets the server reads from the node's saved
    // buckets, so a store path outside them is named before anything is sent
    // (R333)
    using namespace objstoreTest;
    test::StandInProxy proxy{s3Reply};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    for (const auto *buckets : {R"([])", R"(["other"])"}) {
        INFO("buckets " << buckets);
        auto service = objstoreService(
            "target", proxy.url("/h/s3"),
            _ts(R"({"parameters": {"storePath": "archive"}, "buckets": )",
                buckets, R"(, "include": []})"));
        json::Value config;
        config["config"]["service"] = service;
        IFilterTest filter({}, config);
        auto ccode = filter.connect(OPEN_MODE::TARGET);
        REQUIRE(ccode);
        REQUIRE(ccode.message().find(
                    "The store path is in the bucket 'archive', which is not "
                    "in buckets: list it there, and in the node's S3 "
                    "connection") != Text::npos);
    }
    REQUIRE(proxy.requests().empty());
}

TEST_CASE("objstore: an aws bucket's name is one Amazon S3 takes") {
    // The aws service refuses a character Amazon S3 never took in a bucket's
    // name, and takes every name it ever did, legacy us-east-1 names
    // included; an S3-compatible store (objstore) keeps its looser check
    // (R333)
    using namespace objstoreTest;
    test::StandInProxy proxy{s3Reply};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    auto validate = [&](TextView type, TextView bucket) {
        auto job = jobFor(objstoreService(
            "source", proxy.url("/h/s3"),
            _ts(R"({"type": ")", type, R"(", "buckets": [")", bucket,
                R"("], "include": [")", bucket, R"(/*"]})")));
        auto endpoint = sourceEndpoint(job);
        REQUIRE_NO_ERROR(endpoint);
        return (*endpoint)->validateConfig(true);
    };

    for (const auto *bucket :
         {"logs with space", "logs+2024", "l@gs", "logs#x", "café"}) {
        INFO("aws bucket " << bucket);
        auto ccode = validate("aws", bucket);
        REQUIRE(ccode);
        REQUIRE(ccode.message().find("can only hold letters, numbers, "
                                     "periods, hyphens and underscores") !=
                Text::npos);
    }

    // Today's names, the legacy ones (capitals, underscores, up to 255),
    // and an S3-compatible store's own name
    for (const auto &bucket :
         std::vector<Text>{"my.logs-2024", "ab", "My_Legacy.Bucket", "a..b",
                           "192.168.5.4", Text(255, 'a')}) {
        INFO("aws bucket " << bucket);
        REQUIRE_NO_ERROR(validate("aws", bucket));
    }
    REQUIRE_NO_ERROR(validate("objstore", "logs with space"));
    REQUIRE(proxy.requests().empty());
}

TEST_CASE(
    "objstore: a change check's failure is the proxy's, and its result is "
    "read once") {
    using namespace objstoreTest;
    test::StandInProxy proxy{
        [](const test::StandInRequest &) { return statusReply(403, true); }};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    auto job = jobFor(objstoreService("source", proxy.url("/h/s3")));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = objectEntry("docs/a.txt");

    // A refused HeadObject is named as the proxy's (a HEAD's answer has no
    // body, so its status, not its reason), and drops the client (R333)
    auto ccode = (*pipe)->checkChanged(entry);
    REQUIRE(ccode);
    REQUIRE(ccode.message().find("egress proxy refused") != Text::npos);
    REQUIRE(ccode.message().find("HTTP 403") != Text::npos);

    // The next call makes its client again; an object of the same size and
    // time is unchanged. Its time is the response's own: a second
    // GetResultWithOwnership read what the first had moved out, so every
    // object looked changed
    proxy.reply([](const test::StandInRequest &) {
        return test::StandInReply{
            200,
            {{"Content-Type", "text/plain"},
             {"ETag", "\"e1\""},
             {"Last-Modified", "Wed, 02 Dec 2026 10:00:00 GMT"}},
            ObjectBody};
    });
    entry.size(ObjectBody.size());
    entry.modifyTime(1796205600);
    REQUIRE_NO_ERROR((*pipe)->checkChanged(entry));
    REQUIRE(!entry.changed());

    (*endpoint)->putPipe(*pipe);
}

namespace objstoreTest {

//-------------------------------------------------------------------------
/// @details
///		The real egress proxy (R329): the rig file RR_TEST_EGRESS_RIG names,
///		written by packages/ai/tests/ai/egress/test_e5_real_proxy.py, which
///		runs the Python proxy with a stand-in S3 behind it: {"egress": <the
///		task file's egress section>, "credential": <the node's resolved
///		credential>, "bucket": <the granted bucket>, "expect": "served" or
///		"refused"}
//-------------------------------------------------------------------------
json::Value realProxyRig() {
    const auto *path = std::getenv("RR_TEST_EGRESS_RIG");
    if (!path || !*path)
        FAIL(
            "RR_TEST_EGRESS_RIG names no rig file: this case runs only under "
            "test_e5_real_proxy.py, which starts the real proxy");
    std::ifstream file{path};
    REQUIRE(file);
    const Text text{std::istreambuf_iterator<char>{file},
                    std::istreambuf_iterator<char>{}};
    auto rig = json::parse(text);
    REQUIRE_NO_ERROR(rig);
    return *rig;
}

//-------------------------------------------------------------------------
/// @details
///		Every object under a path, as bucket/key, its folders walked
//-------------------------------------------------------------------------
void objectsUnder(ServiceEndpoint &endpoint, const Text &path,
                  std::vector<Text> &found) {
    std::vector<Text> folders;
    engine::store::Path where{path};
    REQUIRE_NO_ERROR(endpoint->scanObjects(where, [&](Entry &entry) -> Error {
        (entry.isContainer() ? folders : found)
            .push_back(_ts(path, "/", entry.name()));
        return {};
    }));
    for (const auto &folder : folders) objectsUnder(endpoint, folder, found);
}

}  // namespace objstoreTest

// Named apart from the "objstore: " cases: a name wildcard ("objstore:*")
// runs a hidden case too, and this one needs the rig
TEST_CASE(
    "real egress proxy (objstore): an object is written, listed, "
    "read, removed and then seen deleted",
    "[.objstore-real-proxy]") {
    using namespace objstoreTest;
    const auto rig = realProxyRig();
    const auto bucket = rig.lookup<Text>("bucket");
    const bool served = rig.lookup<Text>("expect") == "served";
    // The object's name: a.txt, or one holding "%" and a literal "%2F" (R344,
    // O12a/c: names that worked before E5 reach the store as written)
    const Text name =
        rig.isMember("name") ? rig.lookup<Text>("name") : Text{"a.txt"};

    egress::uninstall();
    json::Value section = json::ValueType::objectValue;
    section["egress"] = rig["egress"];
    REQUIRE_NO_ERROR(egress::install(section));
    InstalledProxy installed;

    auto settings = [&](TextView mode) {
        json::Value service = json::ValueType::objectValue;
        service["type"] = "objstore";
        service["name"] = "S3";
        service["mode"] = Text{mode};
        service["parameters"] = json::ValueType::objectValue;
        service["buckets"].append(bucket);
        service["include"].append(_ts(bucket, "/*"));
        service["credential"] = rig["credential"];
        return service;
    };

    auto job = jobFor(settings("source"));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);

    if (!served) {
        // A grant whose secret the store does not take: the store's own 403
        // is an error, never an object that is gone
        auto absent = objectEntry(_ts(bucket, "/src/", name));
        auto refused = (*pipe)->stat(absent);
        REQUIRE(refused.hasCcode());
        (*endpoint)->putPipe(*pipe);
        return;
    }

    // Written as a target into the bucket
    {
        auto target = settings("target");
        target["parameters"]["storePath"] = bucket;
        target["include"] = json::ValueType::arrayValue;
        json::Value config;
        config["config"]["service"] = target;
        IFilterTest filter({}, config);
        REQUIRE_NO_ERROR(filter.connect(OPEN_MODE::TARGET));
        auto object = filter.openObject(_ts("src/", name));
        REQUIRE_NO_ERROR(object);
        REQUIRE_NO_ERROR(filter.writeTagBeginStream(*object));
        REQUIRE_NO_ERROR(
            filter.writeTagData(*object, ObjectBody.size(), ObjectBody.data()));
        REQUIRE_NO_ERROR(filter.writeTagEndStream(*object));
        REQUIRE_NO_ERROR(filter.closeObject(*object));
    }

    // Listed: the one object, wherever the target keyed it in the bucket
    std::vector<Text> objects;
    objectsUnder(*endpoint, bucket, objects);
    REQUIRE(objects.size() == 1);
    REQUIRE(objects[0].ends_with(_ts("/", name).c_str()));
    auto entry = objectEntry(objects[0]);

    // There, and read whole
    auto missing = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(missing);
    REQUIRE(!missing.value());

    json::Value targetJob;
    targetJob["taskId"] = job["taskId"];
    targetJob["config"] = json::ValueType::objectValue;
    auto nullTarget =
        IServiceEndpoint::getTargetEndpoint({.jobConfig = targetJob,
                                             .taskConfig = targetJob["config"],
                                             .openMode = OPEN_MODE::TARGET});
    REQUIRE_NO_ERROR(nullTarget);
    auto nullPipe = (*nullTarget)->getPipe();
    REQUIRE_NO_ERROR(nullPipe);
    REQUIRE_NO_ERROR((*nullPipe)->open(entry));
    REQUIRE_NO_ERROR((*pipe)->renderObject(*nullPipe, entry));
    REQUIRE_NO_ERROR((*nullPipe)->close());
    (*nullTarget)->putPipe(*nullPipe);
    REQUIRE(!entry.objectFailed());

    // Removed, and then the store's own 404 in a bucket that is there, both
    // passed on by the proxy, is a deleted object
    REQUIRE_NO_ERROR((*pipe)->removeObject(entry));
    missing = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(missing);
    REQUIRE(missing.value());

    (*endpoint)->putPipe(*pipe);
}

namespace objstoreTest {
//-------------------------------------------------------------------------
// The OLD node's endpoint key, copied as written from base.cpp:173-181 @
// ae8ec0dd78 (getConfigSubKey), over the inputs it read: its parameters
// group's url and access key, and a target's store path
//-------------------------------------------------------------------------
Text oldEndpointKey(SERVICE_MODE serviceMode, TextView url,
                    TextView accessKey, TextView storePath) {
    Text key;
    if (serviceMode == SERVICE_MODE::SOURCE) {
        key = _ts(url, "/", accessKey);
    } else {
        key = _ts(url, "/", accessKey, "/", storePath);
    }
    return key;
}

//-------------------------------------------------------------------------
// The shared O14/A9 cases (testdata/contracts/state_key_cases.json, synced
// into the datasets folder): the Python half checks the conversion and the
// server's fill give each case's stateKey
//-------------------------------------------------------------------------
json::Value stateKeyCases() {
    auto contents = file::fetchString(application::execDir() / "datasets" /
                                      "state_key_cases.json");
    REQUIRE(contents);
    auto table = json::parse(*contents);
    REQUIRE_NO_ERROR(table);
    return (*table)["cases"];
}

//-------------------------------------------------------------------------
// The endpoint key a node of the service makes: a source over its buckets,
// or a target writing to storePath
//-------------------------------------------------------------------------
Text endpointKeyOf(TextView service, TextView proxyUrl, bool target,
                   const json::Value &stateKey) {
    auto config = objstoreService(
        target ? "target" : "source", proxyUrl,
        target ? R"({"parameters": {"storePath": "archive/2024"},
                    "buckets": ["archive"], "include": []})"
               : "{}");
    config["type"] = service;
    if (!stateKey.isNull()) config["stateKey"] = stateKey;
    auto job = jobFor(config);
    auto endpoint =
        target ? IServiceEndpoint::getTargetEndpoint(
                     {.jobConfig = job,
                      .taskConfig = job["config"],
                      .serviceConfig = job["config"]["service"],
                      .openMode = OPEN_MODE::TARGET})
               : sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);
    Text key;
    REQUIRE_NO_ERROR((*endpoint)->getConfigSubKey(key));
    return key;
}
}  // namespace objstoreTest

TEST_CASE(
    "objstore: a converted node makes the old node's endpoint key, byte for "
    "byte, as a source and as a target") {
    // O14: the endpoint key names the key store the delta state lives in and
    // the authority of every object URL, so a converted node keyed by the
    // stateKey the server filled makes exactly the key the old node made from
    // the same pipe; a node with none keys by its buckets, as before
    using namespace objstoreTest;
    test::StandInProxy proxy{s3Reply};
    REQUIRE(proxy);
    auto installed = installProxy(proxy.port());

    size_t checked = 0;
    for (const auto &one : stateKeyCases()) {
        const auto service = one["service"].asString();
        if (service != "objstore" && service != "aws") continue;
        if (one["stateKey"].isNull() || one["oldDiffers"].asBool()) continue;
        INFO(one["name"].asString());
        const auto url = one["old"]["url"].asString();
        const auto accessKey = one["old"]["accessKey"].asString();

        REQUIRE(endpointKeyOf(service, proxy.url("/h/s3"), false,
                              one["stateKey"]) ==
                oldEndpointKey(SERVICE_MODE::SOURCE, url, accessKey, {}));
        REQUIRE(endpointKeyOf(service, proxy.url("/h/s3"), true,
                              one["stateKey"]) ==
                oldEndpointKey(SERVICE_MODE::TARGET, url, accessKey,
                               "archive/2024"));
        ++checked;
    }
    REQUIRE(checked >= 6);

    // A node never converted keys by its buckets, as before
    REQUIRE(endpointKeyOf("objstore", proxy.url("/h/s3"), false, {}) ==
            "s3/docs,photos");
    REQUIRE(proxy.requests().empty());
}
