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
// The azure node (E5 T3) against the stand-in egress proxy: every Blob
// request goes to the proxy's /h/azure_blob prefix with the label and the
// engine's token, and no key, signature or Authorization ever leaves the
// node; a container the node does not list, and the account's own container
// list, never leave at all; a proxy refusal (400 or 403) is not retried; and
// HTTPS_PROXY / HTTP_PROXY in the environment are ignored (E5's MUST:
// TransportOptions.HttpProxy is empty). The node library is loaded from
// dist/server/nodes/azure, as the engine loads it.
//-----------------------------------------------------------------------------

#include "../test.h"
#include "egress/standin.hpp"

// A named namespace, not an anonymous one: nodetest builds its tests as one
// unity source, where another test's helpers of the same name would collide
namespace azure_test {

/// The control the label names, and the node
const Text Control = "=control/0123456789abcdef0123456789abcdef";
const Text Label = "0123456789abcdef0123456789abcdef~azure_1~";

/// The engine's token (never a real one)
const Text Token = "azure-node-test-token";

/// The account label the node's paths start with
const Text Account = "acct";

/// A blob's bytes as the stand-in serves them
const Text Body = "hello";

//-------------------------------------------------------------------------
/// @details
///		Sets HTTPS_PROXY, HTTP_PROXY and ALL_PROXY for its lifetime, as the
///		engine's environment has them (pointing at the CONNECT listener),
///		and puts back what was there
//-------------------------------------------------------------------------
class EnvironmentProxy {
public:
    explicit EnvironmentProxy(const Text &url) {
        for (const auto *name : Names) {
            const auto *was = std::getenv(name);
            m_saved.emplace_back(name, was ? std::optional<Text>{Text{was}}
                                           : std::optional<Text>{});
            set(name, url.c_str());
        }
    }

    ~EnvironmentProxy() {
        for (const auto &[name, value] : m_saved)
            set(name.c_str(), value ? value->c_str() : nullptr);
    }

private:
    static constexpr const char *Names[] = {
        "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy"};

    static void set(const char *name, const char *value) {
#if ROCKETRIDE_PLAT_WIN
        _putenv_s(name, value ? value : "");
#else
        if (value)
            ::setenv(name, value, 1);
        else
            ::unsetenv(name);
#endif
    }

    std::vector<std::pair<Text, std::optional<Text>>> m_saved;
};

//-------------------------------------------------------------------------
/// @details
///		The headers a Blob service reply carries that the SDK reads
//-------------------------------------------------------------------------
std::vector<std::pair<Text, Text>> blobHeaders() {
    return {{"Date", "Wed, 02 Dec 2026 10:00:00 GMT"},
            {"ETag", "\"0x8DD00000000001\""},
            {"Last-Modified", "Wed, 02 Dec 2026 10:00:00 GMT"},
            {"x-ms-creation-time", "Wed, 02 Dec 2026 09:00:00 GMT"},
            {"x-ms-blob-type", "BlockBlob"},
            {"x-ms-access-tier", "Hot"},
            {"x-ms-server-encrypted", "true"},
            {"x-ms-request-server-encrypted", "true"},
            {"x-ms-lease-state", "available"},
            {"x-ms-lease-status", "unlocked"},
            {"x-ms-request-id", "00000000-0000-0000-0000-000000000001"},
            {"x-ms-version", "2026-06-06"}};
}

//-------------------------------------------------------------------------
/// @details
///		What the stand-in answers, as the Blob service would through the
///		proxy: a listing, properties, a ranged read, the block upload
///		calls, metadata, a delete and a container's access policy
//-------------------------------------------------------------------------
test::StandInReply blobService(const test::StandInRequest &request) {
    auto params = request.params();
    auto comp = params.count("comp") ? params["comp"] : Text{};
    auto headers = blobHeaders();

    if (request.method == "GET" && comp == "list") {
        headers.emplace_back("Content-Type", "application/xml");
        return {
            200, headers,
            R"(<?xml version="1.0" encoding="utf-8"?>)"
            R"(<EnumerationResults ServiceEndpoint="http://127.0.0.1/" ContainerName="alpha">)"
            R"(<Prefix>docs/</Prefix><Delimiter>/</Delimiter><Blobs>)"
            R"(<Blob><Name>docs/a.txt</Name><Properties>)"
            R"(<Creation-Time>Wed, 02 Dec 2026 09:00:00 GMT</Creation-Time>)"
            R"(<Last-Modified>Wed, 02 Dec 2026 10:00:00 GMT</Last-Modified>)"
            R"(<Etag>0x8DD00000000001</Etag><Content-Length>5</Content-Length>)"
            R"(<BlobType>BlockBlob</BlobType><AccessTier>Hot</AccessTier>)"
            R"(</Properties></Blob>)"
            R"(<BlobPrefix><Name>docs/sub/</Name></BlobPrefix>)"
            R"(</Blobs><NextMarker /></EnumerationResults>)"};
    }
    if (request.method == "GET" && comp == "acl") {
        headers.emplace_back("Content-Type", "application/xml");
        return {
            200, headers,
            R"(<?xml version="1.0" encoding="utf-8"?><SignedIdentifiers>)"
            R"(<SignedIdentifier><Id>owner</Id><AccessPolicy>)"
            R"(<Permission>racwdl</Permission></AccessPolicy></SignedIdentifier>)"
            R"(</SignedIdentifiers>)"};
    }
    if (request.method == "HEAD") {
        headers.emplace_back("Content-Length", _ts(Body.size()));
        headers.emplace_back("Content-Type", "text/plain");
        return {200, headers, {}};
    }
    if (request.method == "GET") {
        headers.emplace_back("Content-Type", "text/plain");
        headers.emplace_back("Content-Range", _ts("bytes 0-", Body.size() - 1,
                                                  "/", Body.size()));
        return {206, headers, Body};
    }
    if (request.method == "PUT" && (comp == "block" || comp == "blocklist"))
        return {201, headers, {}};
    if (request.method == "PUT" && comp == "metadata")
        return {200, headers, {}};
    if (request.method == "DELETE") return {202, headers, {}};
    return {404, headers, {}};
}

//-------------------------------------------------------------------------
/// @details
///		The proxy's refusal of a request its rules do not allow
///	@param[in]	status
///		403 (not granted) or 400 (a request it cannot read)
//-------------------------------------------------------------------------
test::StandInProxy::Handler refusal(int status) {
    return [status](const test::StandInRequest &) {
        return test::StandInReply{
            status,
            {{"Content-Type", "application/json"}, {"x-rr-proxy", "refused"}},
            R"({"error": "request_not_allowed"})"};
    };
}

//-------------------------------------------------------------------------
/// @details
///		The stand-in proxy, a trap the environment's proxy points at, and
///		this process's egress section naming the stand-in, for one test
//-------------------------------------------------------------------------
struct Rig {
    test::StandInProxy proxy{blobService};
    test::StandInProxy trap{[](const test::StandInRequest &) {
        return test::StandInReply{502, {}, "the environment's proxy"};
    }};
    EnvironmentProxy environment{trap.url()};

    Rig() {
        REQUIRE(proxy);
        REQUIRE(trap);

        egress::uninstall();
        auto section = json::parse(
            _ts(R"({"egress": {"runtime": "spawn", "host": "127.0.0.1",
                               "ports": {"http": )",
                proxy.port(), "}}}"));
        REQUIRE_NO_ERROR(section);
        (*section)["egress"]["token"] = Token;
        REQUIRE_NO_ERROR(egress::install(*section));
    }

    ~Rig() { egress::uninstall(); }

    /// The node's service config, as the server writes it for a run: the
    /// account label, the containers and the credential's resolved value
    json::Value settings(TextView mode) const {
        json::Value node = json::ValueType::objectValue;
        node["type"] = "azure";
        node["name"] = "Azure";
        node["key"] = _ts("azure://", Account);
        node["mode"] = Text{mode};
        node["parameters"]["account"] = Account;
        node["containers"].append("alpha");
        node["containers"].append("beta");
        node["credential"]["control"] = Control;
        node["credential"]["node"] = "azure_1";
        node["credential"]["url"] = proxy.url("/h/azure_blob");
        return node;
    }

    /// A task holding a service
    static json::Value taskOf(const json::Value &node) {
        json::Value job = json::ValueType::objectValue;
        job["config"]["service"] = node;
        job["taskId"] = "5de21787-1b81-44da-a5e5-eb64e9a49831";
        job["nodeId"] = "fa880af7-0299-471a-aa92-dca1062f1f7e";
        return job;
    }

    /// The node opened as a source
    ErrorOr<ServiceEndpoint> source(json::Value node) const {
        if (!node.isMember("include")) node["include"].append("alpha/docs");
        auto job = taskOf(node);
        auto config = job["config"];
        auto service = config["service"];
        return IServiceEndpoint::getSourceEndpoint(
            {.jobConfig = job,
             .taskConfig = config,
             .serviceConfig = service,
             .openMode = OPEN_MODE::SOURCE});
    }

    ErrorOr<ServiceEndpoint> source() const {
        return source(settings("source"));
    }
};

//-------------------------------------------------------------------------
/// @details
///		Every request reached the stand-in through its prefix with the
///		label and the token, and none carried a key, a signature or an
///		Authorization
//-------------------------------------------------------------------------
void requireEgress(const std::vector<test::StandInRequest> &requests) {
    for (const auto &request : requests) {
        INFO(request.method << " " << request.target);
        REQUIRE(request.path.starts_with("/h/azure_blob/"));
        REQUIRE(request.header(egress::CredentialHeader) == Label);
        REQUIRE(request.header(egress::EngineHeader) == Token);
        REQUIRE(!request.has("authorization"));
        REQUIRE(request.has("x-ms-version"));
        for (const auto &[name, value] : request.headers)
            REQUIRE(value.find("SharedKey") == Text::npos);
        REQUIRE(request.query.find("sig=") == Text::npos);
    }
}

/// An entry for a blob path under the account label
Entry blobEntry(TextView path) {
    Url url;
    if (auto ccode = Url::toUrl(
            "azure"_itv, engine::store::Path{_ts(Account, "/", path)}, url))
        throw ccode;
    Entry entry(url);
    entry.objectId("obj1");
    entry.version(1);
    entry.size(Body.size());
    return entry;
}

// The test cases sit in the namespace too, so its names need no qualifier

TEST_CASE("azure: a scan lists a listed container's blobs through the proxy") {
    Rig rig;
    auto endpoint = rig.source();
    REQUIRE_NO_ERROR(endpoint);

    // What the scan reports of each entry: its name, whether a container,
    // its size
    std::vector<std::tuple<Text, bool, uint64_t>> found;
    engine::store::Path path{_ts(Account, "/alpha/docs")};
    REQUIRE_NO_ERROR((*endpoint)->scanObjects(path, [&](Entry &entry) -> Error {
        found.emplace_back(entry.name(), entry.isContainer(),
                           entry.isContainer() ? 0 : entry.size());
        return {};
    }));

    REQUIRE(found.size() == 2);
    REQUIRE(std::get<0>(found[0]) == "a.txt");
    REQUIRE(!std::get<1>(found[0]));
    REQUIRE(std::get<2>(found[0]) == Body.size());
    REQUIRE(std::get<0>(found[1]) == "sub");
    REQUIRE(std::get<1>(found[1]));

    auto requests = rig.proxy.requests();
    REQUIRE(requests.size() == 1);
    REQUIRE(requests[0].method == "GET");
    REQUIRE(requests[0].path == "/h/azure_blob/alpha");
    auto params = requests[0].params();
    REQUIRE(params["restype"] == "container");
    REQUIRE(params["comp"] == "list");
    REQUIRE((params["prefix"] == "docs%2F" || params["prefix"] == "docs/"));
    requireEgress(requests);
    REQUIRE(rig.trap.requests().empty());
}

TEST_CASE(
    "azure: the account root scans the listed containers, never the account's "
    "list") {
    Rig rig;
    auto endpoint = rig.source();
    REQUIRE_NO_ERROR(endpoint);

    std::vector<Text> containers;
    engine::store::Path path{Account};
    REQUIRE_NO_ERROR((*endpoint)->scanObjects(path, [&](Entry &entry) -> Error {
        REQUIRE(entry.isContainer());
        containers.push_back(entry.name());
        return {};
    }));

    REQUIRE(containers == std::vector<Text>{"alpha", "beta"});
    // GET /?comp=list is the proxy's refusal: it is never asked for
    REQUIRE(rig.proxy.requests().empty());
}

TEST_CASE("azure: a container the node does not list never leaves") {
    Rig rig;

    SECTION("a scan of another container") {
        auto endpoint = rig.source();
        REQUIRE_NO_ERROR(endpoint);
        engine::store::Path path{_ts(Account, "/gamma/docs")};
        REQUIRE((*endpoint)->scanObjects(path,
                                         [](Entry &) -> Error { return {}; }));
    }

    SECTION("a path under another account label") {
        auto endpoint = rig.source();
        REQUIRE_NO_ERROR(endpoint);
        engine::store::Path path{"other/alpha/docs"};
        REQUIRE((*endpoint)->scanObjects(path,
                                         [](Entry &) -> Error { return {}; }));
    }

    SECTION("an include path outside the containers refuses the node") {
        auto service = rig.settings("source");
        service["include"].append("gamma/docs");
        REQUIRE(!rig.source(service));
    }

    SECTION("a container pattern refuses the node") {
        auto service = rig.settings("source");
        service["include"].append("*/docs");
        REQUIRE(!rig.source(service));
    }

    REQUIRE(rig.proxy.requests().empty());
    REQUIRE(rig.trap.requests().empty());
}

TEST_CASE("azure: with no credential or no proxy there is no client") {
    Rig rig;

    SECTION("no credential in the config") {
        auto service = rig.settings("source");
        service.removeMember("credential");
        REQUIRE_ERROR(rig.source(service), Ec::InvalidParam,
                      "no egress credential");
    }

    SECTION("no egress proxy in the task file") {
        egress::uninstall();
        REQUIRE_ERROR(rig.source(), Ec::InvalidParam, "no egress proxy");
    }

    REQUIRE(rig.proxy.requests().empty());
    REQUIRE(rig.trap.requests().empty());
}

TEST_CASE(
    "azure: a blob is read through the proxy: properties, then a ranged "
    "download") {
    Rig rig;
    auto endpoint = rig.source();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);

    auto entry = blobEntry("alpha/docs/a.txt");

    SECTION("stat") {
        auto missing = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(missing);
        REQUIRE(!missing.value());

        auto requests = rig.proxy.requests();
        REQUIRE(requests.size() == 1);
        REQUIRE(requests[0].method == "HEAD");
        REQUIRE(requests[0].path == "/h/azure_blob/alpha/docs/a.txt");
        requireEgress(requests);
    }

    SECTION("render") {
        auto nullTask =
            Rig::taskOf(json::parse(R"({"type": "null", "mode": "target",
            "key": "null://Null", "name": "Null endpoint", "parameters": {}})")
                            .value());
        auto nullConfig = nullTask["config"];
        auto nullService = nullConfig["service"];
        auto target = IServiceEndpoint::getTargetEndpoint(
            {.jobConfig = nullTask,
             .taskConfig = nullConfig,
             .serviceConfig = nullService,
             .openMode = OPEN_MODE::TARGET});
        REQUIRE_NO_ERROR(target);
        auto targetPipe = (*target)->getPipe();
        REQUIRE_NO_ERROR(targetPipe);

        REQUIRE_NO_ERROR((*targetPipe)->open(entry));
        REQUIRE_NO_ERROR((*pipe)->renderObject(*targetPipe, entry));
        REQUIRE_NO_ERROR((*targetPipe)->close());
        REQUIRE(!entry.objectFailed());

        auto requests = rig.proxy.requests();
        REQUIRE(requests.size() == 2);
        REQUIRE(requests[0].method == "HEAD");
        REQUIRE(requests[1].method == "GET");
        REQUIRE(requests[1].path == "/h/azure_blob/alpha/docs/a.txt");
        REQUIRE(requests[1].header("x-ms-range") ==
                _ts("bytes=0-", Body.size() - 1));
        requireEgress(requests);
        REQUIRE_NO_ERROR((*target)->putPipe(*targetPipe));
    }

    SECTION("permissions read the container's access policy") {
        REQUIRE_NO_ERROR((*pipe)->getPermissions(entry));

        auto requests = rig.proxy.requests();
        REQUIRE(requests.size() == 1);
        REQUIRE(requests[0].method == "GET");
        REQUIRE(requests[0].path == "/h/azure_blob/alpha");
        auto params = requests[0].params();
        REQUIRE(params["restype"] == "container");
        REQUIRE(params["comp"] == "acl");
        requireEgress(requests);
    }

    SECTION("remove") {
        REQUIRE_NO_ERROR((*pipe)->removeObject(entry));

        auto requests = rig.proxy.requests();
        REQUIRE(requests.size() == 1);
        REQUIRE(requests[0].method == "DELETE");
        REQUIRE(requests[0].path == "/h/azure_blob/alpha/docs/a.txt");
        requireEgress(requests);
    }

    REQUIRE_NO_ERROR((*endpoint)->putPipe(*pipe));
    REQUIRE(rig.trap.requests().empty());
}

TEST_CASE(
    "azure: a block blob is written in blocks, committed, and its metadata "
    "set") {
    Rig rig;

    // The node as a target writing into alpha
    auto service = rig.settings("target");
    service["parameters"]["storePath"] = "alpha";
    json::Value config = json::ValueType::objectValue;
    config["config"]["service"] = service;
    IFilterTest filter({}, config);

    // Two stream data tags: two blocks
    REQUIRE_NO_ERROR(
        filter.writeTagData("src/a.txt", {"hello "_tv, "world"_tv}));

    auto requests = rig.proxy.requests();
    REQUIRE(requests.size() == 4);
    for (const auto &request : requests) {
        REQUIRE(request.method == "PUT");
        REQUIRE(request.path == "/h/azure_blob/alpha/src/a.txt");
    }

    // Each block staged with its own id, then the list of both committed
    auto first = requests[0].params(), second = requests[1].params();
    REQUIRE(first["comp"] == "block");
    REQUIRE(second["comp"] == "block");
    REQUIRE(first["blockid"] != second["blockid"]);
    REQUIRE(requests[0].body == "hello ");
    REQUIRE(requests[1].body == "world");
    REQUIRE(requests[2].params()["comp"] == "blocklist");
    REQUIRE(requests[2].body.find("<BlockList>") != Text::npos);
    REQUIRE(requests[3].params()["comp"] == "metadata");
    REQUIRE(requests[3].has("x-ms-meta-_originalmetadata"));
    requireEgress(requests);
    REQUIRE(rig.trap.requests().empty());
}

TEST_CASE("azure: a proxy refusal fails at once, never retried") {
    Rig rig;
    auto endpoint = rig.source();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = blobEntry("alpha/docs/a.txt");

    for (int status : {403, 400}) {
        INFO("status " << status);
        rig.proxy.clear();
        rig.proxy.reply(refusal(status));

        // stat reads a failed HEAD as a blob gone
        auto missing = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(missing);
        REQUIRE(missing.value());

        // A delete the proxy refuses is the object's error, not a crash
        REQUIRE((*pipe)->removeObject(entry));

        auto requests = rig.proxy.requests();
        REQUIRE(requests.size() == 2);
        requireEgress(requests);
    }

    // A server error is retried, so the retry policy is the one in effect
    rig.proxy.clear();
    rig.proxy.reply([](const test::StandInRequest &) {
        return test::StandInReply{503, blobHeaders(), {}};
    });
    auto missing = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(missing);
    REQUIRE(rig.proxy.requests().size() == 4);

    REQUIRE_NO_ERROR((*endpoint)->putPipe(*pipe));
    REQUIRE(rig.trap.requests().empty());
}

TEST_CASE("azure: HTTPS_PROXY and HTTP_PROXY in the environment are ignored") {
    // The rig points every proxy variable at a trap before the client is
    // built and while it sends; the request reaches the stand-in directly
    Rig rig;
    REQUIRE(Text{std::getenv("HTTPS_PROXY")} == rig.trap.url());

    auto endpoint = rig.source();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = blobEntry("alpha/docs/a.txt");
    auto missing = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(missing);
    REQUIRE(!missing.value());

    REQUIRE(rig.proxy.requests().size() == 1);
    REQUIRE(rig.trap.requests().empty());
    REQUIRE_NO_ERROR((*endpoint)->putPipe(*pipe));
}

}  // namespace azure_test
