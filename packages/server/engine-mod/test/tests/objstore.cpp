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
// The objstore node (S3) against a stand-in PROVIDER.
//
// The node library is loaded as the engine loads it, through the services
// files: a source endpoint lists and reads, a target endpoint puts (single
// and multipart) and tags. The node asks the server for its s3 connection
// over the credentials channel - a test::CredentialStandIn answers it here -
// and builds its own client from the connection's endpoint, access key,
// secret and optional session token, which it signs with itself. There is no
// proxy in the middle any more (#3844), so the stand-in server plays the
// PROVIDER. Every request it records must:
//
//  - go to the connection's endpoint in path style (/<bucket>/<key>), with
//    no leading "/" on a key or a listing's prefix;
//  - carry an AWS4-HMAC-SHA256 Authorization header, made with the
//    connection's own key, and a signing date;
//  - carry nothing of the egress proxy's: no credential label, no engine
//    token;
//  - carry no checksum the SDK chose to add and no aws-chunked body
//    (checksums WHEN_REQUIRED); the one operation that requires a checksum,
//    PutObjectTagging, sends it as a header over a plain body.
//
// What the node refuses never leaves: the account's bucket listing
// (ListBuckets), a bucket it does not list, an include path outside its
// buckets. And the store's TLS is verified: a store whose certificate nobody
// trusts gets a handshake and never a request, where a client that skips
// verification gets its request through.
//
// A stat calls an object deleted only when the store names the key missing:
// a HeadObject's bare 404 is asked again of the same key with a GET of its
// first byte (R335), whose NoSuchKey is a deletion; its 206 or 416 (an
// empty object) is an object that is there; a missing bucket, a refusal,
// an authorization failure, a 5xx or no response is an error.
// And a refused call never leaves the pipe without a client for the next one.
//-----------------------------------------------------------------------------

#include "../test.h"
#include "../tls_standin.hpp"
#include "egress/credential_standin.hpp"
#include "egress/standin.hpp"

#include <fstream>

// The control client below speaks TLS itself (the listener's header brings
// in the OpenSSL headers it uses)

namespace objstoreTest {

//-------------------------------------------------------------------------
// The node's credential record, as the server writes it into the config:
// the control it belongs to and the node the server answers for. The node
// reads only the node name out of it now - the connection itself arrives
// over the credentials channel, from the stand-in below
//-------------------------------------------------------------------------
const Text TestControl = "0123456789abcdef0123456789abcdef";
const Text TestNode = "objstore_1";

//-------------------------------------------------------------------------
// The credential type the node asks for (base.hpp's CredentialType)
//-------------------------------------------------------------------------
constexpr const char *ConnectionType = "s3";

//-------------------------------------------------------------------------
// The keys the connection carries. Deliberately NOT shaped like Amazon's
// own: the node signs with whatever the connection holds, nothing here is
// a secret, and no line of this file should read like one to a scanner
//-------------------------------------------------------------------------
const Text TestAccessKeyId = "objstore-node-test-key-id";
const Text TestSecretAccessKey = "objstore-node-test-secret";
const Text TestSessionToken = "objstore-node-test-session-token";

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
// Uninstalls the egress section when it goes: on a passing test and on a
// failed assertion alike. Only the hidden real-proxy case at the end of
// this file installs one now - a node that talks to the provider itself
// needs no proxy, and the ordinary cases install none
//-------------------------------------------------------------------------
struct InstalledProxy {
    InstalledProxy() = default;
    InstalledProxy(const InstalledProxy &) = delete;
    InstalledProxy &operator=(const InstalledProxy &) = delete;
    ~InstalledProxy() { egress::uninstall(); }
};

//-------------------------------------------------------------------------
// The s3 connection as the server serves it over the credentials channel:
// the stand-in server IS the provider, so its own URL is the endpoint, and
// the node signs with the keys below itself
//-------------------------------------------------------------------------
json::Value s3Connection(TextView endpoint, bool withSessionToken = false) {
    json::Value fields = json::ValueType::objectValue;
    fields["endpoint"] = Text{endpoint};
    // Fixed, so the signature the SDK makes names one store's region rather
    // than whatever the machine running the test would default to
    fields["region"] = "us-east-1";
    fields["accessKeyId"] = TestAccessKeyId;
    fields["secretAccessKey"] = TestSecretAccessKey;
    if (withSessionToken) fields["sessionToken"] = TestSessionToken;
    return fields;
}

//-------------------------------------------------------------------------
// The node's service config. Its credential record names the control and
// the node, and nothing else: no proxy URL, no label, no token
//-------------------------------------------------------------------------
json::Value objstoreService(TextView mode, TextView extra = "{}") {
    auto service = json::parse(_ts(
        R"({"type": "objstore", "name": "S3", "mode": ")", mode,
        R"(", "parameters": {}, "buckets": ["photos", "docs"],
            "include": ["photos/2024/*", "docs/*"],
            "credential": {"control": "=control/)",
        TestControl, R"(", "node": ")", TestNode, R"("}})"));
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
// What every request to the provider carries, and what none does
//-------------------------------------------------------------------------
void requireProvider(const test::StandInRequest &request) {
    INFO((request.method + " " + request.target).c_str());

    // Path style at the provider's own root: the bucket is the first
    // segment, there is no relay prefix, and no empty segment anywhere
    REQUIRE(request.path.starts_with("/"));
    REQUIRE(!request.path.starts_with("/h/"));
    REQUIRE(request.path.find("//") == Text::npos);

    // The node signs with the connection's OWN key now. The signature is
    // the SDK's, so what is asserted is that one was made and dated, never
    // its value: pinning it would test the SDK
    // THE SIGNATURE IS THE CONNECTION'S OWN, which is the point of the
    // conversion: its scheme, its access key id, and the region and
    // service the store checks the signature against. The signature
    // itself and the date are NOT pinned - those are the SDK's
    const Text authorization = request.header("authorization");
    REQUIRE(authorization.starts_with("AWS4-HMAC-SHA256"));
    REQUIRE(authorization.find(TestAccessKeyId) != Text::npos);
    REQUIRE(authorization.find("us-east-1") != Text::npos);
    REQUIRE(authorization.find("s3/aws4_request") != Text::npos);
    REQUIRE(request.has("x-amz-date"));

    // Nothing of the egress proxy's: no credential label, no engine token
    REQUIRE(!request.has(egress::CredentialHeader));
    REQUIRE(!request.has(egress::EngineHeader));

    // Never an aws-chunked body: a checksum is a header or nothing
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
    const test::StandInProxy &provider,
    const std::function<bool(const test::StandInRequest &)> &match) {
    std::vector<test::StandInRequest> found;
    for (const auto &request : provider.requests())
        if (match(request)) found.push_back(request);
    return found;
}

// The TLS listener and the socket bound live in ../tls_standin.hpp, shared
// with the azure cases (R357): R333's untrusted listener is its Self form
using engine::test::boundIo;
using UntrustedTls = engine::test::TlsStandIn;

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
            "GET /photos HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n";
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

//-------------------------------------------------------------------------
/// @details
///		A reply with a status and no body, as a store answers a HEAD and as
///		one in front of a store answers anything it will not pass on
//-------------------------------------------------------------------------
test::StandInReply statusReply(int status) {
    return test::StandInReply{status};
}

//-------------------------------------------------------------------------
/// @details
///		Whether a request is a HeadBucket: HEAD on /<bucket>, with nothing
///		after the bucket but an optional "/"
//-------------------------------------------------------------------------
bool isHeadBucket(const test::StandInRequest &request) {
    if (request.method != "HEAD" || !request.path.starts_with("/"))
        return false;
    Text rest = request.path.substr(1);
    if (rest.ends_with("/")) rest.pop_back();
    return !rest.empty() && rest.find('/') == Text::npos;
}

//-------------------------------------------------------------------------
/// @details
///		Whether a request is a GetObject: GET on /<bucket>/<key>, a key
///		after the bucket
//-------------------------------------------------------------------------
bool isGetObject(const test::StandInRequest &request) {
    if (request.method != "GET" || !request.path.starts_with("/")) return false;
    const Text rest = request.path.substr(1);
    const auto slash = rest.find('/');
    return slash != Text::npos && slash > 0 && slash + 1 < rest.size();
}

//-------------------------------------------------------------------------
/// @details
///		S3's error as a GET's answer carries it: its code in the XML body's
///		<Code>, which the SDK reads into the error's type
//-------------------------------------------------------------------------
test::StandInReply s3Error(int status, TextView code) {
    return test::StandInReply{
        status,
        {{"Content-Type", "application/xml"}},
        _ts(R"(<?xml version="1.0" encoding="UTF-8"?><Error><Code>)", code,
            R"(</Code><Message>)", code, R"(</Message></Error>)")};
}

//-------------------------------------------------------------------------
/// @details
///		A store whose objects answer a HeadObject with a bare 404 (a HEAD's
///		answer has no body, so a missing object and a missing bucket answer
///		alike), a GetObject with getReply, and a HeadBucket 200. The
///		HeadBucket the node asked before R335 would call every such object
///		deleted, whatever the GET says
//-------------------------------------------------------------------------
test::StandInProxy::Handler storeReply(test::StandInReply getReply) {
    return [getReply](const test::StandInRequest &request) {
        if (isGetObject(request)) return getReply;
        if (isHeadBucket(request)) return statusReply(200);
        return statusReply(404);
    };
}

//-------------------------------------------------------------------------
/// @details
///		The GetObjects the stand-in received for an object (bucket/key)
//-------------------------------------------------------------------------
std::vector<test::StandInRequest> getObjects(const test::StandInProxy &provider,
                                             TextView object) {
    const Text path = _ts("/", object);
    return requestsWhere(provider, [&](const test::StandInRequest &request) {
        return isGetObject(request) && request.path == path;
    });
}

//-------------------------------------------------------------------------
/// @details
///		How many HeadBuckets the stand-in received, for any bucket
//-------------------------------------------------------------------------
size_t headBuckets(const test::StandInProxy &provider) {
    size_t count = 0;
    for (const auto &request : provider.requests())
        if (isHeadBucket(request)) ++count;
    return count;
}

}  // namespace objstoreTest

TEST_CASE("objstore: lists a bucket at the provider, path style") {
    using namespace objstoreTest;
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    auto job = jobFor(objstoreService("source"));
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

    // One ListObjectsV2, on the bucket as the path's first segment. Its
    // prefix is what proves the leading-slash MUST: the objstore service
    // kept a key's leading "/" before, so it listed prefix=/2024/ (a key's
    // empty path segment the SDK drops itself, so a GET never showed it)
    auto requests = provider.requests();
    REQUIRE(requests.size() == 1);
    requireProvider(requests[0]);
    REQUIRE(requests[0].method == "GET");
    REQUIRE((requests[0].path == "/photos" || requests[0].path == "/photos/"));
    auto params = requests[0].params();
    REQUIRE(params["list-type"] == "2");
    REQUIRE((params["prefix"] == "2024%2F" || params["prefix"] == "2024/"));
    REQUIRE(!hasChecksum(requests[0]));

    // The connection was asked for over the credentials channel, by type,
    // and the request named the node the server put in the config
    REQUIRE(served.asked().size() == 1);
    REQUIRE(served.asked()[0].type == ConnectionType);
    REQUIRE(served.asked()[0].node == TestNode.c_str());
}

TEST_CASE("objstore: the root lists the node's buckets, and no ListBuckets "
          "leaves") {
    using namespace objstoreTest;
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    auto job = jobFor(objstoreService("source"));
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
    REQUIRE(provider.requests().empty());
}

TEST_CASE("objstore: an include path outside its buckets is refused before "
          "anything leaves") {
    using namespace objstoreTest;
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    // An include path in a bucket buckets does not list
    auto outside = jobFor(
        objstoreService("source", R"({"include": ["private/*"]})"));
    auto refused = sourceEndpoint(outside);
    REQUIRE(refused.hasCcode());
    REQUIRE(refused.ccode().message().find(
                "The include path 'private/*' is in the bucket 'private', "
                "which is not in buckets") != Text::npos);

    // A pattern names no bucket
    auto pattern = jobFor(
        objstoreService("source", R"({"include": ["*/folder/*"]})"));
    refused = sourceEndpoint(pattern);
    REQUIRE(refused.hasCcode());
    REQUIRE(refused.ccode().message().find(
                "is in the bucket '*', which is not in buckets") !=
            Text::npos);

    // No buckets listed at all
    auto none = jobFor(
        objstoreService("source", R"({"buckets": [], "include": []})"));
    refused = sourceEndpoint(none);
    REQUIRE(refused.hasCcode());
    REQUIRE(refused.ccode().message().find("No bucket is listed in buckets") !=
            Text::npos);

    REQUIRE(provider.requests().empty());
}

TEST_CASE("objstore: HTTPS_PROXY and HTTP_PROXY in the environment are "
          "ignored") {
    using namespace objstoreTest;
    // THE NODE TALKS TO ITS STORE ITSELF, so a proxy variable in the
    // engine's environment must not take its traffic. The trap answers
    // everything with a 502 it could not have got from the store, and the
    // store's own stand-in answers properly: the scan succeeding, and the
    // trap seeing nothing, is the proof
    test::StandInProxy trap{[](const test::StandInRequest &) {
        return test::StandInReply{502, {}, "the environment's proxy"};
    }};
    REQUIRE(trap);
    test::EnvironmentProxy environment{trap.url()};

    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    auto job = jobFor(objstoreService("source"));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);

    engine::store::Path path{"photos/2024"};
    REQUIRE_NO_ERROR(
        (*endpoint)->scanObjects(path, [](Entry &) -> Error { return {}; }));

    REQUIRE_FALSE(provider.requests().empty());
    REQUIRE(trap.requests().empty());
}

TEST_CASE("objstore: a connection's CA and its verification switch are read, "
          "and what each means is said") {
    using namespace objstoreTest;
    // WHAT THIS PLATFORM DOES WITH A CA, asserted rather than assumed. On
    // Windows this SDK build ships only the WinHTTP client, where caFile
    // does nothing, so the node does not apply the connection's CA and
    // says so once - and does NOT refuse the connection, because one
    // shared with Linux engines may name a CA the Windows store trusts.
    // Elsewhere the CA is written beside the engine's roots and the
    // client is pointed at the file.
    //
    // A certificate that cannot be read is refused on both: the bundle is
    // built wherever caFile would be applied, and a text that merely looks
    // like a bundle must not pass a start and fail the first request
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);

    const auto certificate = test::TlsStandIn::unrelatedRootPem();
    REQUIRE(!certificate.empty());

    const auto open = [&](json::Value fields) {
        test::CredentialStandIn served{{{ConnectionType, _mv(fields)}}};
        auto job = jobFor(objstoreService("source"));
        auto endpoint = sourceEndpoint(job);
        if (endpoint.hasCcode()) return endpoint.ccode();
        engine::store::Path path{"photos/2024"};
        return (*endpoint)->scanObjects(path,
                                        [](Entry &) -> Error { return {}; });
    };

    SECTION("a CA that cannot be read is refused, wherever it would apply") {
        auto fields = s3Connection(provider.url());
        fields["caCertificate"] = "-----BEGIN CERTIFICATE-----\nAAAA\n"
                                  "-----END CERTIFICATE-----\n";
        const auto refused = open(_mv(fields));
        REQUIRE(refused);
        INFO(refused.message());
        REQUIRE(refused.message().find("no certificate that could be read") !=
                Text::npos);
        REQUIRE(provider.requests().empty());
    }

    SECTION("a CA that reads is taken, and the store is still reached") {
        auto fields = s3Connection(provider.url());
        fields["caCertificate"] = certificate;
        // The stand-in speaks plain HTTP, so the CA is never used for a
        // handshake here: what this asserts is that naming one does not
        // stop the node reaching its store, on either platform
        REQUIRE_NO_ERROR(open(_mv(fields)));
        REQUIRE_FALSE(provider.requests().empty());
    }

    SECTION("verification off is honoured, and a CA beside it is ignored") {
        provider.clear();
        auto fields = s3Connection(provider.url());
        fields["verifyCertificate"] = false;
        // A CA named beside the off switch is NOT parsed: the switch is
        // the stronger instruction, so a damaged certificate cannot fail
        // a start that the switch says should not care
        fields["caCertificate"] = "-----BEGIN CERTIFICATE-----\nAAAA\n"
                                  "-----END CERTIFICATE-----\n";
        REQUIRE_NO_ERROR(open(_mv(fields)));
        REQUIRE_FALSE(provider.requests().empty());
    }
}

TEST_CASE("objstore: the credential request names the binding when one is "
          "current, and is refused without one") {
    using namespace objstoreTest;
    // THE OTHER HALF OF THE CREDENTIAL CALL, in the ordinary suite: it
    // needs no store, because
    // the fetch happens before any request. A shared engine's server
    // cannot resolve a control from a fetch that names no binding and
    // answers no_binding; the stand-in behaves that way, so the engine's
    // half - sending the binding when one is current on the thread - is
    // what is proved here
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    engine::store::Path path{"photos/2024"};
    const auto noObject = [](Entry &) -> Error { return {}; };

    SECTION("with a binding current, the fetch is served and carries it") {
        test::CredentialStandIn served{
            {{ConnectionType, s3Connection(provider.url())}}};
        served.requireBinding(true);

        auto job = jobFor(objstoreService("source"));
        auto endpoint = sourceEndpoint(job);
        REQUIRE_NO_ERROR(endpoint);

        // As a run makes it current around a pipe's work
        engine::egress::BindingScope request{Text{"cid-objstore-1"}};
        REQUIRE_NO_ERROR((*endpoint)->scanObjects(path, noObject));

        REQUIRE_FALSE(served.asked().empty());
        REQUIRE(served.asked()[0].hasBinding);
        // THE ID ITSELF: the server resolves a control by the exact
        // value, so an engine sending another one must not pass
        REQUIRE(served.asked()[0].binding == "cid-objstore-1");
        REQUIRE(served.asked()[0].node == TestNode);
        REQUIRE(served.asked()[0].type == ConnectionType);
    }

    SECTION("with none, the fetch is refused and nothing leaves") {
        test::CredentialStandIn served{
            {{ConnectionType, s3Connection(provider.url())}}};
        served.requireBinding(true);

        auto job = jobFor(objstoreService("source"));
        auto endpoint = sourceEndpoint(job);
        REQUIRE_NO_ERROR(endpoint);

        const auto refused = (*endpoint)->scanObjects(path, noObject);
        REQUIRE(refused);
        INFO(refused.message());
        REQUIRE(refused.message().find("no_binding") != Text::npos);
        REQUIRE_FALSE(served.asked().empty());
        REQUIRE_FALSE(served.asked()[0].hasBinding);
        REQUIRE(provider.requests().empty());
    }
}

TEST_CASE("objstore: a credential the node cannot use fails the open, and "
          "nothing leaves") {
    using namespace objstoreTest;
    // THE NODE FAILS CLOSED on every answer it cannot build a client
    // from: a refusal, a reply in a shape it does not expect, and no
    // channel to ask over at all. The server is trusted to answer in its
    // own shape - that is not a reason for the node to read one it did
    // not get
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    engine::store::Path path{"photos/2024"};
    const auto noObject = [](Entry &) -> Error { return {}; };

    SECTION("the server refuses the fetch") {
        // The stand-in serves another type, so this node's own is
        // unavailable - the server's own code and sentence. This node
        // fetches when it first needs a client rather than at the open
        // (the azure node fetches at the open), so the refusal arrives on
        // the first operation
        test::CredentialStandIn served{
            {{"other", s3Connection(provider.url())}}};
        auto job = jobFor(objstoreService("source"));
        auto endpoint = sourceEndpoint(job);
        REQUIRE_NO_ERROR(endpoint);

        const auto scanned = (*endpoint)->scanObjects(path, noObject);
        REQUIRE(scanned);
        INFO(scanned.message());
        REQUIRE(scanned.message().find("not served") != Text::npos);
        REQUIRE(provider.requests().empty());
    }

    SECTION("a reply in a shape the node cannot read") {
        const std::vector<std::pair<const char *, test::CredentialStandIn::Shape>>
            shapes{
                {"no fields at all",
                 test::CredentialStandIn::Shape::NoFields},
                {"fields that are not an object",
                 test::CredentialStandIn::Shape::FieldsNotDict},
                {"fields that hold nothing",
                 test::CredentialStandIn::Shape::EmptyFields},
                {"every field of the wrong type",
                 test::CredentialStandIn::Shape::WrongTypes},
            };
        for (const auto &[what, shape] : shapes) {
            INFO(what);
            provider.clear();
            test::CredentialStandIn served{
                {{ConnectionType, s3Connection(provider.url())}}};
            served.shape(shape);

            auto job = jobFor(objstoreService("source"));
            auto endpoint = sourceEndpoint(job);

            // Either the open refuses it or the first request does; what
            // may NOT happen is a request leaving with no credential
            if (!endpoint.hasCcode()) {
                const auto scanned = (*endpoint)->scanObjects(path, noObject);
                REQUIRE(scanned);
                INFO(scanned.message());
            } else {
                INFO(endpoint.ccode().message());
            }
            REQUIRE(provider.requests().empty());
        }
    }

    SECTION("no channel to the server at all") {
        // No stand-in: nothing answers rocketlib's door, which is what a
        // node outside a run would find. The node fails where it asks,
        // and no request is built from no credential
        auto job = jobFor(objstoreService("source"));
        auto endpoint = sourceEndpoint(job);
        REQUIRE_NO_ERROR(endpoint);

        const auto scanned = (*endpoint)->scanObjects(path, noObject);
        REQUIRE(scanned);
        INFO(scanned.message());
        REQUIRE(provider.requests().empty());
    }
}

TEST_CASE("objstore: no refusal message carries the connection's key, "
          "secret or session token") {
    using namespace objstoreTest;
    // WHAT A PERSON READS MUST NAME FIELDS, NEVER VALUES. Every refusal
    // this suite can provoke is collected and searched for each of the
    // connection's own secrets
    test::StandInProxy provider{[](const test::StandInRequest &) {
        return test::StandInReply{403, {{"Content-Type", "application/xml"}},
                                  "<?xml version=\"1.0\"?><Error>"
                                  "<Code>SignatureDoesNotMatch</Code>"
                                  "<Message>refused</Message></Error>"};
    }};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url(), true)}}};

    auto job = jobFor(objstoreService("source"));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);

    std::vector<Text> said;
    engine::store::Path path{"photos/2024"};
    said.push_back((*endpoint)
                       ->scanObjects(path, [](Entry &) -> Error { return {}; })
                       .message());
    auto entry = objectEntry("photos/2024/a.txt");
    said.push_back((*pipe)->removeObject(entry).message());
    auto stat = (*pipe)->stat(entry);
    if (stat.hasCcode()) said.push_back(stat.ccode().message());
    auto outside = objectEntry("private/secrets.txt");
    said.push_back((*pipe)->removeObject(outside).message());

    for (const auto &message : said) {
        INFO(message);
        REQUIRE_FALSE(message.empty());
        REQUIRE(message.find(TestAccessKeyId) == Text::npos);
        REQUIRE(message.find(TestSecretAccessKey) == Text::npos);
        REQUIRE(message.find(TestSessionToken) == Text::npos);
    }
}

TEST_CASE("objstore: the endpoint's scheme decides whether traffic is "
          "encrypted, and its case does not") {
    using namespace objstoreTest;
    // AN ENDPOINT'S SCHEME IS READ WITHOUT CASE. It used to be a literal
    // "https://" prefix test, so an endpoint saved as "HTTPS://host" - which
    // the server's own check takes, because it parses the scheme rather than
    // matching text - ran in CLEAR, carrying the object data and the session
    // token header with it. The stand-in speaks plain HTTP, so an endpoint
    // the node reads as https cannot reach it: that failure IS the proof,
    // and the request count tells the two apart from a refusal
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);

    // The stand-in's own address, with the scheme written differently
    const Text plain = provider.url();
    REQUIRE(plain.startsWith("http://"));
    const Text host = plain.substr(_cast<size_t>(Text{"http://"}.size()));

    const struct {
        const char *what;
        Text endpoint;
        bool reaches;
    } forms[] = {
        {"http://, the form a local emulator takes", plain, true},
        {"HTTP://, the same scheme in capitals", _ts("HTTP://", host), true},
        {"HTTPS://, which used to run in clear", _ts("HTTPS://", host), false},
        {"https://, the ordinary form", _ts("https://", host), false},
    };

    for (const auto &form : forms) {
        INFO(form.what);
        provider.clear();
        test::CredentialStandIn served{
            {{ConnectionType, s3Connection(form.endpoint)}}};

        auto job = jobFor(objstoreService("source"));
        auto endpoint = sourceEndpoint(job);
        REQUIRE_NO_ERROR(endpoint);

        engine::store::Path path{"photos/2024"};
        const auto scanned = (*endpoint)->scanObjects(
            path, [](Entry &) -> Error { return {}; });

        if (form.reaches) {
            // Read as http: the plain stand-in answers it
            REQUIRE_NO_ERROR(scanned);
            REQUIRE_FALSE(provider.requests().empty());
        } else {
            // Read as https: the handshake has nothing to talk to, so
            // nothing arrives in clear at the listener
            REQUIRE(scanned);
            INFO(scanned.message());
            REQUIRE(provider.requests().empty());
        }
    }
}

TEST_CASE("objstore: an endpoint that names no host is refused, and so is a "
          "path that names no bucket") {
    using namespace objstoreTest;
    // TWO WAYS TO END UP WITH NOTHING, each of which used to become a
    // request. An endpoint that is only a scheme left the SDK with an
    // EMPTY override, which is its "no override" - so it resolved
    // Amazon's own endpoint and, for http, sent this connection's signed
    // requests and its session token there in clear. A path with no
    // segment named no bucket and was answered with success and an empty
    // one, which under path style is the SERVICE ROOT: the account's
    // bucket list, the one request this node never makes
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    engine::store::Path path{"photos/2024"};
    const auto noObject = [](Entry &) -> Error { return {}; };

    SECTION("every endpoint that names no host, whatever follows") {
        // EACH OF THESE USED TO BE SOMETHING. "http://" and its kin left
        // the SDK an EMPTY override, which is its "use the default
        // endpoint" - Amazon's own, in clear for http, with this
        // connection's keys and session token. The rest are the shapes a
        // person actually mistypes
        const std::vector<std::pair<const char *, const char *>> refusals{
            {"http://", "names no host"},
            {"https://", "names no host"},
            {"HTTP://", "names no host"},
            {"http:///", "names no host"},
            {"http://?x=1", "query or a fragment"},
            {"http://#f", "query or a fragment"},
            {"http://:9000", "only a port"},
            {"https://http://host", "more than one scheme"},
            {"http://user@host", "names a user"},
            {"http://[::1", "does not close it"},
            {"   ", "names no scheme"},
            {"host:9000", "names no scheme"},
            {"//host", "names no scheme"},
            {"host/a?b=x://y", "query or a fragment"},
            // BYTES, not shapes. An embedded NUL ends a C string, so a
            // URL handed on as one would be cut there and connect to the
            // first host; a "#" used to end the host before the "@" check
            // could see the rest; a control byte or a space can split a
            // URL in whatever parses it next
            {"http://host#@evil", "query or a fragment"},
            {"http://hostname", "cannot be in an address"},
            {"http://ho st", "cannot be in an address"},
            {"http://host/a?b=1", "query or a fragment"},
            {"http://h<st", "cannot be in one"},
            {"http://[::1x]", "not an IP address"},
            {"http://host/a path", "cannot be in an address"},
        };
        for (const auto &[where, says] : refusals) {
            INFO(where);
            provider.clear();
            test::CredentialStandIn served{
                {{ConnectionType, s3Connection(where)}}};

            auto job = jobFor(objstoreService("source"));
            auto endpoint = sourceEndpoint(job);
            REQUIRE_NO_ERROR(endpoint);

            const auto refused = (*endpoint)->scanObjects(path, noObject);
            REQUIRE(refused);
            INFO(refused.message());
            REQUIRE(refused.message().find(says) != Text::npos);
            REQUIRE(provider.requests().empty());
        }
    }

    SECTION("a byte that would mean something else further on") {
        // WRITTEN AS BYTES, not as escapes in a literal: a C++ literal
        // holding a NUL would be CUT there by anything that takes a
        // const char*, so the endpoint is built with the byte in it and
        // its length known. An embedded NUL is the dangerous one: a URL
        // handed on as a C string would end at it and connect to the
        // host before it - 169.254.169.254 is the cloud metadata address,
        // which is the reason to care
        const std::vector<std::pair<Text, const char *>> bytes{
            {Text{"http://169.254.169.254"} + Text(1, char{0}) +
                 Text{".example.com"},
             "cannot be in an address"},
            {Text{"http://host"} + Text(1, char{1}) + Text{"name"},
             "cannot be in an address"},
            {Text{"http://host"} + Text(1, char{9}) + Text{"name"},
             "cannot be in an address"},
            {Text{"http://host"} + Text(1, char{127}) + Text{"name"},
             "cannot be in an address"},
        };
        for (const auto &[where, says] : bytes) {
            INFO(where.size() << " bytes");
            provider.clear();
            test::CredentialStandIn served{
                {{ConnectionType, s3Connection(where)}}};

            auto job = jobFor(objstoreService("source"));
            auto endpoint = sourceEndpoint(job);
            REQUIRE_NO_ERROR(endpoint);

            const auto refused = (*endpoint)->scanObjects(path, noObject);
            REQUIRE(refused);
            INFO(refused.message());
            REQUIRE(refused.message().find(says) != Text::npos);
            REQUIRE(provider.requests().empty());
        }
    }

    SECTION("the shapes that are hosts, and reach the store") {
        // THE CONTROL for the list above: a leading space is trimmed
        // before the scheme is read, and a bracketed address with a port
        // is a host, not a name with a strange port. The stand-in is on
        // 127.0.0.1, so its own address with a space in front must still
        // reach it; the bracketed one only has to get past the parse,
        // which a refusal would not
        const Text plain = provider.url();
        provider.clear();
        {
            test::CredentialStandIn served{
                {{ConnectionType, s3Connection(_ts("  ", plain))}}};
            auto job = jobFor(objstoreService("source"));
            auto endpoint = sourceEndpoint(job);
            REQUIRE_NO_ERROR(endpoint);
            REQUIRE_NO_ERROR((*endpoint)->scanObjects(path, noObject));
            REQUIRE_FALSE(provider.requests().empty());
        }
        {
            // An IPv6 literal with a port: nothing listens there, so the
            // scan fails - but it must fail at the STORE, not at the parse
            test::CredentialStandIn served{
                {{ConnectionType, s3Connection("http://[::1]:9")}}};
            auto job = jobFor(objstoreService("source"));
            auto endpoint = sourceEndpoint(job);
            REQUIRE_NO_ERROR(endpoint);
            const auto failed = (*endpoint)->scanObjects(path, noObject);
            REQUIRE(failed);
            INFO(failed.message());
            REQUIRE(failed.message().find("names no") == Text::npos);
            REQUIRE(failed.message().find("could not be reached") !=
                    Text::npos);
        }
    }

    SECTION("a path with no bucket, on every operation that takes one") {
        test::CredentialStandIn served{
            {{ConnectionType, s3Connection(provider.url())}}};
        auto job = jobFor(objstoreService("source"));
        auto endpoint = sourceEndpoint(job);
        REQUIRE_NO_ERROR(endpoint);
        auto pipe = (*endpoint)->getPipe();
        REQUIRE_NO_ERROR(pipe);

        // An entry whose url has no path segment at all
        Url url;
        REQUIRE_NO_ERROR(
            Url::toUrl("objstore"_itv, engine::store::Path{""}, url));
        Entry empty{url};

        auto stat = (*pipe)->stat(empty);
        REQUIRE(stat.hasCcode());
        INFO(stat.ccode().message());
        REQUIRE(stat.ccode().message().find("names no bucket") != Text::npos);

        auto changed = (*pipe)->checkChanged(empty);
        REQUIRE(changed);
        REQUIRE(changed.message().find("names no bucket") != Text::npos);

        const auto removed = (*pipe)->removeObject(empty);
        REQUIRE(removed);
        REQUIRE(removed.message().find("names no bucket") != Text::npos);

        // NOTHING LEFT for any of them
        REQUIRE(provider.requests().empty());
    }
}

TEST_CASE("objstore: one mapping for every call, over status, body and a "
          "transport failure") {
    using namespace objstoreTest;
    // THE CODE COMES FROM THE STATUS, for every operation. It used to
    // start at RequestFailed and only ever become OutOfRange, so a 403
    // carrying the store's own AccessDenied - the normal form of a refusal
    // - read as "the request failed", the same code an unreachable store
    // gives, and a 400 or a 404 was never an Exception. Only the body-less
    // 403 was ever asserted.
    //
    // The table is (what the store answers) x (what the node was doing),
    // and the SAME code is required of each operation
    const struct {
        const char *what;
        int status;
        const char *body;
        Ec code;
    } answers[] = {
        {"403 with the store's own AccessDenied", 403,
         "<?xml version=\"1.0\"?><Error><Code>AccessDenied</Code>"
         "<Message>Access Denied</Message></Error>",
         Ec::NoPermissions},
        {"403 with no body at all", 403, "", Ec::NoPermissions},
        {"401 with the store's own code", 401,
         "<?xml version=\"1.0\"?><Error><Code>InvalidAccessKeyId</Code>"
         "<Message>No such key</Message></Error>",
         Ec::NoPermissions},
        {"400 with the store's own code", 400,
         "<?xml version=\"1.0\"?><Error><Code>InvalidRequest</Code>"
         "<Message>Bad request</Message></Error>",
         Ec::Exception},
        {"400 with no body at all", 400, "", Ec::Exception},
        {"500 with no body at all", 500, "", Ec::Exception},
    };

    for (const auto &answer : answers) {
        INFO(answer.what);
        const Text body{answer.body};
        test::StandInProxy provider{[&](const test::StandInRequest &) {
            return test::StandInReply{
                answer.status,
                {{"Content-Type", "application/xml"}},
                body};
        }};
        REQUIRE(provider);
        test::CredentialStandIn served{
            {{ConnectionType, s3Connection(provider.url())}}};

        auto job = jobFor(objstoreService("source"));
        auto endpoint = sourceEndpoint(job);
        REQUIRE_NO_ERROR(endpoint);
        auto pipe = (*endpoint)->getPipe();
        REQUIRE_NO_ERROR(pipe);
        auto entry = objectEntry("photos/2024/a.txt");

        // A LIST
        engine::store::Path path{"photos/2024"};
        const auto list = (*endpoint)->scanObjects(
            path, [](Entry &) -> Error { return {}; });
        REQUIRE(list);
        INFO(list.message());
        REQUIRE(list.code() == answer.code);

        // A DELETE
        const auto removed = (*pipe)->removeObject(entry);
        REQUIRE(removed);
        INFO(removed.message());
        REQUIRE(removed.code() == answer.code);

        // A CHANGE CHECK, which is a HEAD: the body-less shape of a
        // refusal arrives here whatever the table says
        const auto changed = (*pipe)->checkChanged(entry);
        REQUIRE(changed);
        INFO(changed.message());
        REQUIRE(changed.code() == answer.code);

        // A READ. Like the write, this node fails the ONE OBJECT on a
        // refused read (the entry's completion code, the call returning
        // success), and the code is what the mapping decides. It used to
        // build its own Ec::Error from the SDK's exception name, so a key
        // that could list but not read gave "an error" for the store's
        // 403 - and a store behind an untrusted CA gave the SDK's raw
        // text with no sentence naming the CA field
        {
            auto nullJob = jobFor(json::parse(R"({"type": "null",
                "mode": "target", "key": "null://Null", "name": "Null",
                "parameters": {}})")
                                      .value());
            auto nullTarget = IServiceEndpoint::getTargetEndpoint(
                {.jobConfig = nullJob,
                 .taskConfig = nullJob["config"],
                 .serviceConfig = nullJob["config"]["service"],
                 .openMode = OPEN_MODE::TARGET});
            REQUIRE_NO_ERROR(nullTarget);
            auto nullPipe = (*nullTarget)->getPipe();
            REQUIRE_NO_ERROR(nullPipe);

            auto read = objectEntry("photos/2024/a.txt");
            REQUIRE_NO_ERROR((*pipe)->renderObject(*nullPipe, read));
            REQUIRE(read.objectFailed());
            INFO(read.completionCode().message());
            REQUIRE(read.completionCode().code() == answer.code);
        }

        // THE PERMISSIONS READ, the other call that used to build its own
        // error: it fails one object too
        {
            auto acl = objectEntry("photos/2024/a.txt");
            REQUIRE_NO_ERROR((*pipe)->getPermissions(acl));
            REQUIRE(acl.objectFailed());
            INFO(acl.completionCode().message());
            REQUIRE(acl.completionCode().code() == answer.code);
        }

        // A WRITE. The object store node fails the ONE OBJECT rather
        // than the task on a refused request (store.cpp: the entry's
        // completion code, and the call returns success), which is its own
        // design and not this PR's; what this asserts is the CODE that
        // design carries, from the same mapping as every other call
        auto target = objstoreService(
            "target",
            R"({"parameters": {"storePath": "archive"},
                "buckets": ["archive"], "include": []})");
        auto targetJob = jobFor(target);
        auto targetEndpoint = IServiceEndpoint::getTargetEndpoint(
            {.jobConfig = targetJob,
             .taskConfig = targetJob["config"],
             .serviceConfig = targetJob["config"]["service"],
             .openMode = OPEN_MODE::TARGET});
        REQUIRE_NO_ERROR(targetEndpoint);
        auto targetPipe = (*targetEndpoint)->getPipe();
        REQUIRE_NO_ERROR(targetPipe);

        auto written = objectEntry("archive/docs/report.txt");
        REQUIRE_NO_ERROR((*targetPipe)->open(written));
        (void)(*targetPipe)->close();
        REQUIRE(written.objectFailed());
        INFO(written.completionCode().message());
        REQUIRE(written.completionCode().code() == answer.code);
    }
}

TEST_CASE("objstore: every operation that names a bucket refuses one the node "
          "does not list, and sends nothing") {
    using namespace objstoreTest;
    // THE CHECK IS PER OPERATION, not only on the paths that produce
    // entries. The scan and the include paths were already refused; a stat,
    // a read, a remove, a write and the permissions read act on an entry
    // they are HANDED, and the bucket in it is not theirs to trust. The
    // proxy used to refuse such a request however the entry was made, and
    // with the proxy gone this is that line: "no caller can do it today" is
    // a property of today's callers, not of the node.
    //
    // Every case here ends at the same assertion: the stand-in provider
    // recorded NO request
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    auto job = jobFor(objstoreService("source"));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);

    // A bucket that is not in buckets (which lists photos and docs)
    auto outside = objectEntry("private/secrets.txt");

    SECTION("stat") {
        auto refused = (*pipe)->stat(outside);
        REQUIRE(refused.hasCcode());
        INFO(refused.ccode().message());
        REQUIRE(refused.ccode().message().find("'private' is not in buckets") !=
                Text::npos);
    }

    SECTION("a read") {
        // Rendered into a target that keeps nothing: the read is refused
        // before the first byte is asked for
        auto nullJob = jobFor(json::parse(R"({"type": "null",
            "mode": "target", "key": "null://Null", "name": "Null",
            "parameters": {}})")
                                  .value());
        auto target = IServiceEndpoint::getTargetEndpoint(
            {.jobConfig = nullJob,
             .taskConfig = nullJob["config"],
             .serviceConfig = nullJob["config"]["service"],
             .openMode = OPEN_MODE::TARGET});
        REQUIRE_NO_ERROR(target);
        auto targetPipe = (*target)->getPipe();
        REQUIRE_NO_ERROR(targetPipe);

        const auto refused = (*pipe)->renderObject(*targetPipe, outside);
        REQUIRE(refused);
        INFO(refused.message());
        REQUIRE(refused.message().find("'private' is not in buckets") !=
                Text::npos);
    }

    SECTION("a remove") {
        const auto refused = (*pipe)->removeObject(outside);
        REQUIRE(refused);
        INFO(refused.message());
        REQUIRE(refused.message().find("'private' is not in buckets") !=
                Text::npos);
    }

    SECTION("a change check") {
        auto refused = (*pipe)->checkChanged(outside);
        REQUIRE(refused);
        INFO(refused.message());
        REQUIRE(refused.message().find("'private' is not in buckets") !=
                Text::npos);
    }

    SECTION("a scan") {
        engine::store::Path path{"private"};
        const auto refused =
            (*endpoint)->scanObjects(path, [](Entry &) -> Error { return {}; });
        REQUIRE(refused);
        INFO(refused.message());
        REQUIRE(refused.message().find("'private' is not in buckets") !=
                Text::npos);
    }

    // NOTHING LEFT, in every section
    REQUIRE(provider.requests().empty());
}

TEST_CASE(
    "objstore: a refused signature names the key and region, and a store "
    "nothing answers from names the CA field") {
    // The node signs with the connection's own values now,
    // so the store's SignatureDoesNotMatch names the access key, the secret
    // and the region the store checks a signature against. And a store that
    // answers nothing has no status to report, so what the error carries is
    // the one cause a person can act on: a private CA the engine does not
    // trust, named with the connection's own two fields.
    //
    // The proxy's own refusals (upstream_unreachable, upstream_timeout,
    // destination_refused, request_not_allowed) used to arrive here as
    // sentences of its own, read out of its JSON body; the node no longer
    // reads them (#3844) and there is no proxy to send them
    using namespace objstoreTest;
    test::StandInProxy provider{[](const test::StandInRequest &) {
        return test::StandInReply{
            403,
            {{"Content-Type", "application/xml"}},
            R"(<?xml version="1.0" encoding="UTF-8"?><Error>)"
            R"(<Code>SignatureDoesNotMatch</Code>)"
            R"(<Message>The request signature we calculated does not match)"
            R"(</Message></Error>)"};
    }};
    REQUIRE(provider);

    const auto noObject = [](Entry &) -> Error { return {}; };

    // The store's own refusal of the signature
    {
        test::CredentialStandIn served{
            {{ConnectionType, s3Connection(provider.url())}}};
        auto job = jobFor(objstoreService("source"));
        auto endpoint = sourceEndpoint(job);
        REQUIRE_NO_ERROR(endpoint);
        engine::store::Path path{"docs"};
        auto signature = (*endpoint)->scanObjects(path, noObject);
        REQUIRE(signature);
        REQUIRE(signature.message().find("SignatureDoesNotMatch") !=
                Text::npos);
        REQUIRE(signature.message().find("access key and secret") !=
                Text::npos);
        REQUIRE(signature.message().find("its region") != Text::npos);
        REQUIRE(signature.message().find("InvalidSecretKey") == Text::npos);
        REQUIRE(provider.requests().size() == 1);
    }

    // A store nothing answers from: the connection's endpoint is a port
    // nothing listens on, so the SDK makes no request and there is no
    // status. A second stand-in, because the endpoint a connection serves
    // is read once per client
    {
        test::CredentialStandIn silent{
            {{ConnectionType,
              s3Connection(_ts("http://127.0.0.1:", closedPort()))}}};
        auto deadJob = jobFor(objstoreService("source"));
        auto deadEndpoint = sourceEndpoint(deadJob);
        REQUIRE_NO_ERROR(deadEndpoint);
        engine::store::Path path{"docs"};
        auto unreachable = (*deadEndpoint)->scanObjects(path, noObject);
        REQUIRE(unreachable);
        INFO(unreachable.message());

        // THE CODE as well as the sentence: a store nothing answers from
        // is RequestFailed, which is not what a refusal gives
        REQUIRE(unreachable.code() == Ec::RequestFailed);
        REQUIRE(unreachable.message().find("The S3 store could not be "
                                           "reached") != Text::npos);
        REQUIRE(unreachable.message().find("For a store behind a private CA") !=
                Text::npos);
        REQUIRE(unreachable.message().find("Verify the store's certificate") !=
                Text::npos);
    }
}

TEST_CASE("objstore: gets an object from the provider, its session token "
          "signed in") {
    using namespace objstoreTest;
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    // This connection carries a session token, so the request must too:
    // temporary keys are useless without it
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url(), true)}}};

    auto job = jobFor(objstoreService("source"));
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

    // The key travels as written, under /<bucket>. (The leading-slash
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

    auto gets = requestsWhere(provider, [](const test::StandInRequest &r) {
        return r.method == "GET";
    });
    REQUIRE(gets.size() == 1);
    requireProvider(gets[0]);
    REQUIRE(gets[0].path == "/photos/2024/a.txt");
    REQUIRE(!hasChecksum(gets[0]));

    // The connection's session token rode with its keys
    REQUIRE(gets[0].header("x-amz-security-token") == TestSessionToken);
}

TEST_CASE("objstore: puts and tags an object at the provider") {
    using namespace objstoreTest;
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    // A target endpoint storing into the bucket archive
    auto service = objstoreService(
        "target",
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

    for (const auto &request : provider.requests()) requireProvider(request);

    // One PutObject: a plain body, exactly the object, with no checksum
    auto puts = requestsWhere(provider, [](const test::StandInRequest &r) {
        return r.method == "PUT" && !r.params().count("tagging");
    });
    REQUIRE(puts.size() == 1);
    REQUIRE(puts[0].path.starts_with("/archive/"));
    REQUIRE(puts[0].path.ends_with("report.txt"));
    REQUIRE(puts[0].body == body);
    REQUIRE(!hasChecksum(puts[0]));

    // Its tags read, then written. PutObjectTagging requires a checksum:
    // sent as a header over the plain XML body, never in a trailer
    auto tagReads = requestsWhere(provider, [](const test::StandInRequest &r) {
        return r.method == "GET" && r.params().count("tagging");
    });
    REQUIRE(tagReads.size() == 1);
    auto tagWrites = requestsWhere(provider, [](const test::StandInRequest &r) {
        return r.method == "PUT" && r.params().count("tagging");
    });
    REQUIRE(tagWrites.size() == 1);
    REQUIRE(tagWrites[0].path == puts[0].path);
    REQUIRE(tagWrites[0].body.find("<Tagging") != Text::npos);
    REQUIRE(hasChecksum(tagWrites[0]));
}

TEST_CASE("objstore: a multipart upload to the provider") {
    using namespace objstoreTest;
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    auto service = objstoreService(
        "target",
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

    for (const auto &request : provider.requests()) requireProvider(request);

    // Started, two parts, completed
    auto starts = requestsWhere(provider, [](const test::StandInRequest &r) {
        return r.method == "POST" && r.params().count("uploads");
    });
    REQUIRE(starts.size() == 1);
    REQUIRE(starts[0].path.starts_with("/archive/"));

    auto parts = requestsWhere(provider, [](const test::StandInRequest &r) {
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

    auto completes = requestsWhere(provider, [](const test::StandInRequest &r) {
        return r.method == "POST" && r.params().count("uploadId");
    });
    REQUIRE(completes.size() == 1);
    REQUIRE(completes[0].params()["uploadId"] == "upload-1");
    REQUIRE(completes[0].body.find("<PartNumber>1</PartNumber>") != Text::npos);
    REQUIRE(completes[0].body.find("<PartNumber>2</PartNumber>") != Text::npos);
    REQUIRE(completes[0].body.find("\"part-2\"") != Text::npos);
}

TEST_CASE("objstore: the store's TLS is verified") {
    using namespace objstoreTest;
    UntrustedTls tls;
    REQUIRE(tls);

    // The store over TLS, with a certificate nobody trusts, and a
    // connection that names no CA of its own and asks for verification (the
    // field's default)
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(tls.url())}}};
    auto job = jobFor(objstoreService("source"));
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
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    auto job = jobFor(objstoreService("source"));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = objectEntry("docs/a.txt");

    // There: not deleted
    auto result = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(result);
    REQUIRE(result.value() == false);

    // The store names each key missing: deleted. A HeadObject's 404 has no
    // body, so the node asks the same key again after each one (a GET of
    // its first byte), never trusting an earlier answer
    provider.reply(storeReply(s3Error(404, "NoSuchKey")));
    for (const auto &name : {"docs/a.txt", "docs/b.txt", "docs/c/d.txt"}) {
        auto gone = objectEntry(name);
        result = (*pipe)->stat(gone);
        REQUIRE_NO_ERROR(result);
        REQUIRE(result.value() == true);
        REQUIRE(getObjects(provider, name).size() == 1);
    }

    // The bucket is deleted mid-run: the next bare 404 in it is an error,
    // although the store named a key in it missing a moment ago
    provider.reply(storeReply(s3Error(404, "NoSuchBucket")));
    auto afterDelete = objectEntry("docs/e.txt");
    result = (*pipe)->stat(afterDelete);
    REQUIRE(result.hasCcode());
    REQUIRE(result.ccode().message().find("'docs' was not found") !=
            Text::npos);

    // The same bare 404 in a bucket that is gone: an error, never every
    // object in it deleted, asked for each object
    provider.clear();
    for (const auto &name : {"photos/a.txt", "photos/b.txt"}) {
        auto inMissing = objectEntry(name);
        result = (*pipe)->stat(inMissing);
        REQUIRE(result.hasCcode());
        REQUIRE(result.ccode().message().find("'photos' was not found") !=
                Text::npos);
        REQUIRE(getObjects(provider, name).size() == 1);
    }

    // No HeadBucket is asked: a bucket that answers says nothing about the
    // key (R335)
    REQUIRE(headBuckets(provider) == 0);

    // Anything else is an error, never a deletion: a bare 404 or 400 from
    // something in front of the store, an authorization failure, the
    // store's 5xx
    for (const auto status : {404, 400, 401, 403, 503}) {
        INFO(_ts("HTTP ", status).c_str());
        provider.reply([status](const test::StandInRequest &) {
            return statusReply(status);
        });
        result = (*pipe)->stat(entry);
        REQUIRE(result.hasCcode());
    }

    // The GET that follows a bare 404 fails (a 5xx): an error, not a
    // deletion
    provider.reply(storeReply(s3Error(503, "ServiceUnavailable")));
    result = (*pipe)->stat(entry);
    REQUIRE(result.hasCcode());
    (*endpoint)->putPipe(*pipe);

    // No response at all: an error too. The connection's endpoint is a
    // port nothing listens on, served by a stand-in of its own
    {
        test::CredentialStandIn silent{
            {{ConnectionType,
              s3Connection(_ts("http://127.0.0.1:", closedPort()))}}};
        auto deadJob = jobFor(objstoreService("source"));
        auto deadEndpoint = sourceEndpoint(deadJob);
        REQUIRE_NO_ERROR(deadEndpoint);
        auto deadPipe = (*deadEndpoint)->getPipe();
        REQUIRE_NO_ERROR(deadPipe);
        result = (*deadPipe)->stat(entry);
        REQUIRE(result.hasCcode());
        (*deadEndpoint)->putPipe(*deadPipe);
    }
}

TEST_CASE(
    "objstore: a stat's bare 404 is asked again of the same key, its first "
    "byte only (R335)") {
    // A HeadObject's 404 has no body, so it cannot say whether the key or
    // its bucket is missing. The GET that follows it decides, and each of
    // its answers is a case. Every HeadBucket here answers 200, as the
    // bucket check asked before R335 did: on it every one of these stats
    // was "deleted"
    using namespace objstoreTest;
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    auto job = jobFor(objstoreService("source"));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = objectEntry("docs/a.txt");

    // One GET of the same key at the provider, asking for its first byte
    // only, and no HeadBucket
    auto requireOneRangedGet = [&] {
        auto gets = getObjects(provider, "docs/a.txt");
        REQUIRE(gets.size() == 1);
        requireProvider(gets[0]);
        REQUIRE(gets[0].header("range") == "bytes=0-0");
        REQUIRE(headBuckets(provider) == 0);
    };

    SECTION("206, its first byte: there, not deleted") {
        provider.reply(storeReply(test::StandInReply{
            206,
            {{"Content-Type", "text/plain"},
             {"ETag", "\"e1\""},
             {"Content-Range", _ts("bytes 0-0/", ObjectBody.size())}},
            ObjectBody.substr(0, 1)}));
        auto result = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(result);
        REQUIRE(result.value() == false);
        requireOneRangedGet();
    }

    SECTION("416, an empty object: there, not deleted") {
        provider.reply(storeReply(s3Error(416, "InvalidRange")));
        auto result = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(result);
        REQUIRE(result.value() == false);
        requireOneRangedGet();
    }

    SECTION("NoSuchKey: deleted") {
        provider.reply(storeReply(s3Error(404, "NoSuchKey")));
        auto result = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(result);
        REQUIRE(result.value() == true);
        requireOneRangedGet();
    }

    SECTION("NoSuchBucket: an error, never a deletion") {
        provider.reply(storeReply(s3Error(404, "NoSuchBucket")));
        auto result = (*pipe)->stat(entry);
        REQUIRE(result.hasCcode());
        REQUIRE(result.ccode().message().find("'docs' was not found") !=
                Text::npos);
        requireOneRangedGet();
    }

    SECTION("another answer: an error, never a deletion") {
        // The store's own refusal, and a 404 that names nothing (no body,
        // so it comes from something in front of the store)
        for (const auto &reply :
             {s3Error(403, "AccessDenied"), statusReply(404)}) {
            INFO(_ts("HTTP ", reply.status, " ", reply.body).c_str());
            provider.clear();
            provider.reply(storeReply(reply));
            auto result = (*pipe)->stat(entry);
            REQUIRE(result.hasCcode());
            requireOneRangedGet();
        }
    }

    (*endpoint)->putPipe(*pipe);
}

TEST_CASE("objstore: a refused call, then the next call on the same pipe") {
    using namespace objstoreTest;
    test::StandInProxy provider{[](const test::StandInRequest &) {
        return s3Error(403, "AccessDenied");
    }};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    auto job = jobFor(objstoreService("source"));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = objectEntry("docs/a.txt");

    // A refused DeleteObject drops the pipe's client, with the STORE's own
    // words in the error - there is no proxy to refuse it now
    auto ccode = (*pipe)->removeObject(entry);
    REQUIRE(ccode);
    REQUIRE(ccode.message().find("AccessDenied") != Text::npos);

    // The next call makes its client again rather than use none
    provider.reply(s3Reply);
    auto result = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(result);
    REQUIRE(result.value() == false);
    (*endpoint)->putPipe(*pipe);
}

TEST_CASE("objstore: a target's store bucket must be in buckets") {
    // The node reaches only the buckets it lists, which are the ones its S3
    // connection was chosen for, so a store path outside them is named
    // before anything is sent
    using namespace objstoreTest;
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    for (const auto *buckets : {R"([])", R"(["other"])"}) {
        INFO("buckets " << buckets);
        auto service = objstoreService(
            "target",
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
    REQUIRE(provider.requests().empty());
}

TEST_CASE("objstore: an aws bucket's name is one Amazon S3 takes") {
    // The aws service refuses a character Amazon S3 never took in a bucket's
    // name, and takes every name it ever did, legacy us-east-1 names
    // included; an S3-compatible store (objstore) keeps its looser check
    // (R333)
    using namespace objstoreTest;
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    auto validate = [&](TextView type, TextView bucket) {
        auto job = jobFor(objstoreService(
            "source",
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
    REQUIRE(provider.requests().empty());
}

TEST_CASE(
    "objstore: a change check's failure drops the client, and its result is "
    "read once") {
    using namespace objstoreTest;
    test::StandInProxy provider{
        [](const test::StandInRequest &) { return statusReply(403); }};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    auto job = jobFor(objstoreService("source"));
    auto endpoint = sourceEndpoint(job);
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = objectEntry("docs/a.txt");

    // A refused HeadObject is an error that says something, and drops the
    // client. A HEAD's answer carries no body, so the store names
    // neither a code nor a reason in it: the status is all there is, and
    // the node turns it into the sentence the proxy's own refusal header
    // used to carry (#3844 deleted that reader). A refusal stays a refusal
    auto ccode = (*pipe)->checkChanged(entry);
    REQUIRE(ccode);
    INFO(ccode.message());
    REQUIRE(ccode.code() == Ec::NoPermissions);
    REQUIRE(ccode.message().find("refused this request (HTTP 403)") !=
            Text::npos);
    REQUIRE(ccode.message().find("permissions on this bucket") != Text::npos);

    // The next call makes its client again; an object of the same size and
    // time is unchanged. Its time is the response's own: a second
    // GetResultWithOwnership read what the first had moved out, so every
    // object looked changed
    provider.reply([](const test::StandInRequest &) {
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
// runs a hidden case too, and this one needs the rig.
//
// NOT CONVERTED with the rest of this file: it is driven by
// packages/ai/tests/ai/egress/test_e5_real_proxy.py, which writes the rig
// and puts the resolved credential in it, so its shape is that test's to
// change and not this one's. A node that asks for its connection over the
// credentials channel has no use for the relay the rig starts, so this case
// holds until the Python half is moved with it
TEST_CASE(
    "real egress proxy (objstore): an object is written, listed, "
    "read, removed and then seen deleted",
    "[.objstore-real-proxy]") {
    using namespace objstoreTest;
    // SKIPPED, NOT FAILED, until it retires with the proxy - as the azure
    // case beside it is, and for the same reason: this node asks the
    // server for its connection and signs with the connection's own key,
    // so the rig's relay has nothing left to prove about it, and the
    // Python half that names this tag is not this file's to change
    SKIP("the object store node no longer reaches its store through a "
         "proxy: this case retires with the proxy's own tests");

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
Text endpointKeyOf(TextView service, bool target,
                   const json::Value &stateKey) {
    auto config = objstoreService(
        target ? "target" : "source",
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
    test::StandInProxy provider{s3Reply};
    REQUIRE(provider);
    test::CredentialStandIn served{
        {{ConnectionType, s3Connection(provider.url())}}};

    size_t checked = 0;
    for (const auto &one : stateKeyCases()) {
        const auto service = one["service"].asString();
        if (service != "objstore" && service != "aws") continue;
        if (one["stateKey"].isNull() || one["oldDiffers"].asBool()) continue;
        INFO(one["name"].asString());
        const auto url = one["old"]["url"].asString();
        const auto accessKey = one["old"]["accessKey"].asString();

        REQUIRE(endpointKeyOf(service, false, one["stateKey"]) ==
                oldEndpointKey(SERVICE_MODE::SOURCE, url, accessKey, {}));
        REQUIRE(endpointKeyOf(service, true, one["stateKey"]) ==
                oldEndpointKey(SERVICE_MODE::TARGET, url, accessKey,
                               "archive/2024"));
        ++checked;
    }
    REQUIRE(checked >= 6);

    // A node never converted keys by its buckets, as before
    REQUIRE(endpointKeyOf("objstore", false, {}) == "s3/docs,photos");
    REQUIRE(provider.requests().empty());
}
