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
#include "../tls_standin.hpp"
#include "egress/standin.hpp"

#include <filesystem>
#include <fstream>
#include <optional>
#include <tuple>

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
            {"x-ms-has-immutability-policy", "false"},
            {"x-ms-has-legal-hold", "false"},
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
        REQUIRE_ERROR(
            (*endpoint)->scanObjects(path, [](Entry &) -> Error { return {}; }),
            Ec::InvalidParam, "The container is not one this node lists:");
    }

    SECTION("a path under another account label") {
        auto endpoint = rig.source();
        REQUIRE_NO_ERROR(endpoint);
        engine::store::Path path{"other/alpha/docs"};
        REQUIRE_ERROR(
            (*endpoint)->scanObjects(path, [](Entry &) -> Error { return {}; }),
            Ec::InvalidParam,
            "The path does not start with this node's account label");
    }

    SECTION("an include path outside the containers refuses the node") {
        auto service = rig.settings("source");
        service["include"].append("gamma/docs");
        REQUIRE_ERROR(rig.source(service), Ec::InvalidParam,
                      "which containers does not list");
    }

    SECTION("a container pattern refuses the node") {
        auto service = rig.settings("source");
        service["include"].append("*/docs");
        REQUIRE_ERROR(rig.source(service), Ec::InvalidParam,
                      "A path names its container, not a pattern:");
    }

    REQUIRE(rig.proxy.requests().empty());
    REQUIRE(rig.trap.requests().empty());
}

TEST_CASE(
    "azure: a container is a name Azure takes, and the account label a storage "
    "account's") {
    Rig rig;

    // Each listed container as the node starts: no dot segment, pattern,
    // escape, capital or path, by the check a save runs
    for (const auto &[container, message] : std::vector<std::pair<Text, Text>>{
             {"..", "Container name must be at least 3 characters"},
             {"...", "Container name must start and end with a lowercase"},
             {"a?bc", "Container name can only contain lowercase a-z"},
             {"a%2fb", "Container name can only contain lowercase a-z"},
             {"Alpha", "Container name must start and end with a lowercase"},
             {"al/pha", "Container name can only contain lowercase a-z"},
             {"al--pha", "Container name can only contain a hyphen followed"},
             {Text(64, 'a'), "Container name must be at most 63 characters"}}) {
        INFO("container " << container);
        auto service = rig.settings("source");
        service["containers"] = json::ValueType::arrayValue;
        service["containers"].append(container);
        REQUIRE_ERROR(rig.source(service), Ec::InvalidParam, message);
    }

    // The account label: 3 to 24 lowercase letters and digits
    for (const auto &[account, message] : std::vector<std::pair<Text, Text>>{
             {"ab", "The account label must be 3 to 24 characters"},
             {Text(25, 'a'), "The account label must be 3 to 24 characters"},
             {"Contoso", "The account label can only contain lowercase"},
             {"contoso-data", "The account label can only contain lowercase"},
             {"con/toso", "The account label can only contain lowercase"}}) {
        INFO("account " << account);
        auto service = rig.settings("source");
        service["parameters"]["account"] = account;
        REQUIRE_ERROR(rig.source(service), Ec::InvalidParam, message);
    }

    REQUIRE(rig.proxy.requests().empty());
}

TEST_CASE(
    "azure: the endpoint's key is the account label and the credential's "
    "node") {
    Rig rig;

    auto keyOf = [&](TextView node) {
        auto service = rig.settings("source");
        service["credential"]["node"] = Text{node};
        auto endpoint = rig.source(service);
        REQUIRE_NO_ERROR(endpoint);
        Text key;
        REQUIRE_NO_ERROR((*endpoint)->getConfigSubKey(key));
        return key;
    };

    // Two nodes on one label key two endpoints; the control, a new id for
    // every control, is not in it
    REQUIRE(keyOf("azure_1") == _ts(Account, "/azure_1"));
    REQUIRE(keyOf("azure_2") == _ts(Account, "/azure_2"));
}

TEST_CASE(
    "azure: a CA bundle of several certificates is trusted whole, an empty one "
    "refused") {
    // Under k8s the hop is TLS with the proxy's CA bundle. Several
    // certificates (a chain, or more than one root) are normal and each is
    // trusted, through the platform's transport (R344 A11); a bundle with no
    // certificate, or an empty block, would set no root at all, so the
    // client would trust the system's roots in place of the proxy's CA
    Rig rig;
    const auto open = [&](TextView contents) {
        const auto bundle = std::filesystem::temp_directory_path() /
                            _ts("azure-nodetest-ca-", ::rand(), ".pem").c_str();
        {
            std::ofstream file{bundle};
            file << contents;
        }

        egress::uninstall();
        json::Value section = json::ValueType::objectValue;
        section["egress"]["runtime"] = "k8s";
        section["egress"]["host"] = "127.0.0.1";
        section["egress"]["ports"]["http"] = rig.proxy.port();
        section["egress"]["token"] = Token;
        section["egress"]["ca"] = Text{bundle.string()};
        REQUIRE_NO_ERROR(egress::install(section));

        auto opened = rig.source();
        std::filesystem::remove(bundle);
        return opened;
    };

    REQUIRE_NO_ERROR(
        open("-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
             "-----BEGIN CERTIFICATE-----\nBBBB\n-----END CERTIFICATE-----\n"));

    for (const auto *contents :
         {"-----BEGIN CERTIFICATE-----\n \n\t\n-----END CERTIFICATE-----\n",
          "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
          "-----BEGIN CERTIFICATE-----\n\n-----END CERTIFICATE-----\n",
          "no PEM here\n"}) {
        INFO("bundle " << contents);
        REQUIRE_ERROR(open(contents), Ec::InvalidParam, "holds no certificate");
    }
    // A block cut short after a whole one is a damaged bundle, never the
    // first certificate alone (CodeRabbit on #3705)
    REQUIRE_ERROR(
        open("-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
             "-----BEGIN CERTIFICATE-----\nBBBB\n"),
        Ec::InvalidParam, "with no END CERTIFICATE line");
    REQUIRE(rig.proxy.requests().empty());
}

TEST_CASE(
    "azure: under k8s a TLS handshake trusts the bundle's second "
    "certificate, through the platform's transport") {
    // R344 A11, proved with a handshake (R357): the proxy's certificate is
    // issued by the bundle's SECOND root. WinHTTP on Windows and curl on
    // Linux must trust every certificate of the bundle, so the request
    // reaches the listener; a bundle without that root never gets there
    Rig rig;
    test::TlsStandIn tls{test::TlsStandIn::Issuer::OwnCa};
    REQUIRE(tls);

    const auto scanWith = [&](const Text &contents) {
        const auto bundle = std::filesystem::temp_directory_path() /
                            _ts("azure-nodetest-ca-", ::rand(), ".pem").c_str();
        {
            std::ofstream file{bundle};
            file << contents;
        }

        egress::uninstall();
        json::Value section = json::ValueType::objectValue;
        section["egress"]["runtime"] = "k8s";
        section["egress"]["host"] = "127.0.0.1";
        section["egress"]["ports"]["http"] = tls.port();
        section["egress"]["token"] = Token;
        section["egress"]["ca"] = Text{bundle.string()};
        REQUIRE_NO_ERROR(egress::install(section));

        auto service = rig.settings("source");
        service["credential"]["url"] = tls.url("/h/azure_blob");
        auto endpoint = rig.source(service);
        REQUIRE_NO_ERROR(endpoint);
        engine::store::Path path{_ts(Account, "/alpha/docs")};
        auto scanned =
            (*endpoint)->scanObjects(path, [](Entry &) -> Error { return {}; });
        egress::uninstall();
        std::filesystem::remove(bundle);
        return scanned;
    };

    // The issuer second: trusted, so the request reaches the listener (its
    // empty 200 is no blob listing, so the scan's own result is not judged)
    const auto issuer = tls.issuerPem();
    REQUIRE(!issuer.empty());
    scanWith(_ts(test::TlsStandIn::unrelatedRootPem(), issuer));
    REQUIRE(tls.requests() >= 1);

    // Only the unrelated root: the handshake fails, nothing is sent
    const auto reached = tls.requests();
    REQUIRE(scanWith(test::TlsStandIn::unrelatedRootPem()));
    REQUIRE(tls.requests() == reached);
    REQUIRE(rig.trap.requests().empty());
}

TEST_CASE(
    "azure: a save or a validation opens the node with no credential and "
    "sends nothing") {
    // CONFIG mode: the server resolved no credential and the engine has no
    // proxy, as at a pipeline validation; the settings are still checked
    Rig rig;
    egress::uninstall();

    auto service = rig.settings("source");
    service.removeMember("credential");
    service["include"].append("alpha/docs");
    auto job = Rig::taskOf(service);
    auto config = job["config"];
    auto node = config["service"];
    auto endpoint =
        IServiceEndpoint::getSourceEndpoint({.jobConfig = job,
                                             .taskConfig = config,
                                             .serviceConfig = node,
                                             .openMode = OPEN_MODE::CONFIG});
    REQUIRE_NO_ERROR(endpoint);
    REQUIRE_NO_ERROR((*endpoint)->validateConfig(false));

    // A setting that is wrong is still refused there
    service["parameters"]["account"] = "Not-An-Account";
    auto badJob = Rig::taskOf(service);
    auto badConfig = badJob["config"];
    auto badNode = badConfig["service"];
    REQUIRE_ERROR(
        IServiceEndpoint::getSourceEndpoint({.jobConfig = badJob,
                                             .taskConfig = badConfig,
                                             .serviceConfig = badNode,
                                             .openMode = OPEN_MODE::CONFIG}),
        Ec::InvalidParam, "The account label can only contain lowercase");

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

TEST_CASE(
    "azure: a refusal fails at once, never retried, never read as a deleted "
    "blob") {
    Rig rig;
    auto endpoint = rig.source();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = blobEntry("alpha/docs/a.txt");

    SECTION("the proxy's 401, 403, 404 and 400, and the account's own 401") {
        std::vector<std::pair<Text, test::StandInProxy::Handler>> refusals{
            {"proxy 401", refusal(401)},
            {"proxy 403", refusal(403)},
            {"proxy 404", refusal(404)},
            {"proxy 400", refusal(400)},
            {"account 401", [](const test::StandInRequest &) {
                 return test::StandInReply{401, blobHeaders(), {}};
             }}};
        for (const auto &[what, handler] : refusals) {
            INFO(what);
            rig.proxy.clear();
            rig.proxy.reply(handler);

            // An error, never "the blob is gone"
            REQUIRE_ERROR((*pipe)->stat(entry), Ec::NoPermissions,
                          "Checking the Azure blob");

            // A refused delete is the object's error, not a crash
            REQUIRE_ERROR((*pipe)->removeObject(entry), Ec::Exception,
                          "Removing Azure object");

            // Each sent once
            auto requests = rig.proxy.requests();
            REQUIRE(requests.size() == 2);
            requireEgress(requests);
        }
    }

    SECTION("the proxy's reason for a refused blob name is the node's") {
        // R261: a name that climbs above its container is refused naming
        // why, and the node shows that sentence, not the SDK's status line
        rig.proxy.reply([](const test::StandInRequest &) {
            return test::StandInReply{
                403,
                {{"Content-Type", "application/json"},
                 {"x-rr-proxy", "refused"},
                 // A stat is a HEAD: its answer has no body, so the proxy
                 // names the reason in this header too
                 {"x-rr-proxy-error",
                  "object_name_refused: The object name climbs above its "
                  "bucket with '..'; such a name cannot be sent safely: the "
                  "azure_blob credential is not used for it"}},
                R"({"error": "object_name_refused", "message": "The object name climbs above its bucket with '..'; such a name cannot be sent safely: the azure_blob credential is not used for it"})"};
        });
        REQUIRE_ERROR((*pipe)->stat(entry), Ec::NoPermissions,
                      "refused by the egress proxy: The object name climbs "
                      "above its bucket with '..'");
    }

    SECTION("an account the proxy could not reach is said so, with its cause") {
        // O16: a 502 or 504 of the proxy's was never a refusal; a failed TLS
        // check names the connection's two fields that settle it (O7)
        const auto unreachable = [](int status, TextView message) {
            return [status,
                    message = Text{message}](const test::StandInRequest &) {
                return test::StandInReply{
                    status,
                    {{"Content-Type", "application/json"},
                     {"x-rr-proxy", "refused"},
                     {"x-rr-proxy-error",
                      _ts(status == 502 ? "upstream_unreachable: "
                                        : "upstream_timeout: ",
                          message)}},
                    {}};
            };
        };
        rig.proxy.reply(unreachable(
            502,
            "azure_blob could not be reached: the TLS check of its "
            "certificate failed: its certificate is self-signed and no CA "
            "given for it trusts it"));
        auto tls = (*pipe)->stat(entry);
        REQUIRE(tls.hasCcode());
        REQUIRE(tls.ccode().code() == Ec::RequestFailed);
        const Text said = tls.ccode().message();
        REQUIRE(said.find("could not be reached through the egress proxy") !=
                Text::npos);
        REQUIRE(said.find("its certificate is self-signed") != Text::npos);
        REQUIRE(said.find("CA certificate (optional)") != Text::npos);
        REQUIRE(said.find("refused by the egress proxy") == Text::npos);

        rig.proxy.reply(unreachable(504, "azure_blob did not answer in time"));
        auto slow = (*pipe)->stat(entry);
        REQUIRE(slow.hasCcode());
        REQUIRE(slow.ccode().message().find(
                    "could not be reached through the egress proxy: "
                    "azure_blob did not answer in time") != Text::npos);
        REQUIRE(slow.ccode().message().find("CA certificate") == Text::npos);
    }

    SECTION(
        "only the storage account's own 404 for the blob is a deleted blob") {
        // BlobNotFound in a container that is there
        rig.proxy.reply([](const test::StandInRequest &) {
            auto headers = blobHeaders();
            headers.emplace_back("x-ms-error-code", "BlobNotFound");
            return test::StandInReply{404, headers, {}};
        });
        auto missing = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(missing);
        REQUIRE(missing.value());
        REQUIRE(rig.proxy.requests().size() == 1);
    }

    SECTION("a missing container is an error, never its blobs deleted") {
        // ContainerNotFound: a deleted, renamed or mistyped container
        rig.proxy.reply([](const test::StandInRequest &) {
            auto headers = blobHeaders();
            headers.emplace_back("x-ms-error-code", "ContainerNotFound");
            return test::StandInReply{404, headers, {}};
        });
        REQUIRE_ERROR((*pipe)->stat(entry), Ec::Exception,
                      "Checking the Azure blob");
        // Its code decides: the container is not asked about
        REQUIRE(rig.proxy.requests().size() == 1);
    }

    SECTION("a 404 with no code is decided by the container, asked once") {
        // The container is gone too: an error
        rig.proxy.reply([](const test::StandInRequest &) {
            return test::StandInReply{404, blobHeaders(), {}};
        });
        REQUIRE_ERROR((*pipe)->stat(entry), Ec::Exception,
                      "Checking the Azure blob");
        auto requests = rig.proxy.requests();
        REQUIRE(requests.size() == 2);
        // The SDK asks a container's properties with GET ?restype=container
        REQUIRE(requests[1].method == "GET");
        REQUIRE(requests[1].path == "/h/azure_blob/alpha");
        REQUIRE(requests[1].params()["restype"] == "container");
        requireEgress(requests);

        // Known for the endpoint's life: the next 404 asks no more
        rig.proxy.clear();
        REQUIRE_ERROR((*pipe)->stat(entry), Ec::Exception,
                      "Checking the Azure blob");
        REQUIRE(rig.proxy.requests().size() == 1);
    }

    SECTION(
        "a 404 with no code in a container that is there is a deleted blob") {
        rig.proxy.reply([](const test::StandInRequest &request) {
            if (request.params().count("restype"))
                return test::StandInReply{200, blobHeaders(), {}};
            return test::StandInReply{404, blobHeaders(), {}};
        });
        auto missing = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(missing);
        REQUIRE(missing.value());
        REQUIRE(rig.proxy.requests().size() == 2);
    }

    SECTION("a server error is retried, then is an error") {
        // The retry policy in effect: a 503 three times more, a refusal never
        rig.proxy.reply([](const test::StandInRequest &) {
            return test::StandInReply{503, blobHeaders(), {}};
        });
        REQUIRE_ERROR((*pipe)->stat(entry), Ec::Exception,
                      "Checking the Azure blob");
        REQUIRE(rig.proxy.requests().size() == 4);
    }

    REQUIRE_NO_ERROR((*endpoint)->putPipe(*pipe));
    REQUIRE(rig.trap.requests().empty());
}

TEST_CASE("azure: a transport failure is an error, never a deleted blob") {
    Rig rig;

    // A port nothing listens on any more
    int closed = 0;
    {
        test::StandInProxy gone;
        closed = gone.port();
    }
    auto service = rig.settings("source");
    service["credential"]["url"] =
        _ts("http://127.0.0.1:", closed, "/h/azure_blob");
    auto endpoint = rig.source(service);
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = blobEntry("alpha/docs/a.txt");

    REQUIRE_ERROR((*pipe)->stat(entry), Ec::Exception,
                  "Checking the Azure blob");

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

TEST_CASE(
    "azure: the account's system containers are read and written like any "
    "other") {
    // R344 group 6: the node read $root, $web and $logs before E5; a
    // connection allows them by name, so a converted pipe keeps them
    // (R334 had refused them)
    Rig rig;
    auto service = rig.settings("source");
    service["containers"] = json::ValueType::arrayValue;
    for (const auto *container : {"$root", "$web", "$logs"})
        service["containers"].append(container);
    service["include"].append("$web/site");
    auto endpoint = rig.source(service);
    REQUIRE_NO_ERROR(endpoint);

    // The root lists them, as it lists any listed container
    std::vector<Text> containers;
    engine::store::Path root{Account};
    REQUIRE_NO_ERROR((*endpoint)->scanObjects(root, [&](Entry &entry) -> Error {
        containers.push_back(entry.name());
        return {};
    }));
    REQUIRE(containers == std::vector<Text>{"$root", "$web", "$logs"});

    // A scan of one goes to the proxy under its own name, as the SDK writes it
    engine::store::Path path{_ts(Account, "/$web/site")};
    REQUIRE_NO_ERROR(
        (*endpoint)->scanObjects(path, [](Entry &) -> Error { return {}; }));
    auto requests = rig.proxy.requests();
    REQUIRE(requests.size() == 1);
    REQUIRE((requests[0].path == "/h/azure_blob/$web" ||
             requests[0].path == "/h/azure_blob/%24web"));
    REQUIRE(requests[0].params()["restype"] == "container");
    requireEgress(requests);
    REQUIRE(rig.trap.requests().empty());

    // A target writes into one; a name that only looks like one is refused
    auto target = rig.settings("target");
    target["containers"] = json::ValueType::arrayValue;
    target["containers"].append("$web");
    target["parameters"]["storePath"] = "$web/out";
    auto job = Rig::taskOf(target);
    auto config = job["config"];
    auto node = config["service"];
    REQUIRE_NO_ERROR(IServiceEndpoint::getTargetEndpoint(
        {.jobConfig = job,
         .taskConfig = config,
         .serviceConfig = node,
         .openMode = OPEN_MODE::TARGET}));
    auto lookalike = rig.settings("source");
    lookalike["containers"].append("$web2");
    REQUIRE_ERROR(rig.source(lookalike), Ec::InvalidParam,
                  "Container name must start and end with a lowercase letter "
                  "or number");
}

TEST_CASE("azure: a target with no containers is named, with what to do") {
    // R334: a converted pipe that wrote with no include paths is told why
    // it cannot start and what to change, never a generic name rule
    Rig rig;

    SECTION("a target with no containers names its store path's container") {
        auto service = rig.settings("target");
        service["containers"] = json::ValueType::arrayValue;
        service["parameters"]["storePath"] = "alpha/out";
        auto job = Rig::taskOf(service);
        auto config = job["config"];
        auto node = config["service"];
        REQUIRE_ERROR(
            IServiceEndpoint::getTargetEndpoint(
                {.jobConfig = job,
                 .taskConfig = config,
                 .serviceConfig = node,
                 .openMode = OPEN_MODE::TARGET}),
            Ec::InvalidParam,
            "The store path writes into the container 'alpha', which "
            "containers does not list: list it there, and in the node's Azure "
            "Blob Storage connection");
    }

    REQUIRE(rig.proxy.requests().empty());
}

//-------------------------------------------------------------------------
/// @details
///		The real egress proxy (R329): the rig file RR_TEST_EGRESS_RIG names,
///		written by packages/ai/tests/ai/egress/test_e5_real_proxy.py, which
///		runs the Python proxy with a stand-in Blob service behind it:
///		{"egress": <the task file's egress section>, "credential": <the
///		node's resolved credential>, "account": <the account label>,
///		"container": <the granted container>, "expect": "served" or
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

// Named apart from the "azure: " cases: a name wildcard ("azure:*") runs a
// hidden case too, and this one needs the rig
TEST_CASE(
    "real egress proxy (azure): a blob is written, listed, read, "
    "removed and then seen deleted",
    "[.azure-real-proxy]") {
    const auto rig = realProxyRig();
    const auto account = rig.lookup<Text>("account");
    const auto container = rig.lookup<Text>("container");
    const bool served = rig.lookup<Text>("expect") == "served";
    // The blob's name: a.txt, or one holding "%" and a literal "%2F" (R344,
    // O12a/c and A8a/c: names that worked before E5 reach the store as written)
    const Text name =
        rig.isMember("name") ? rig.lookup<Text>("name") : Text{"a.txt"};

    // The environment's proxy is a trap: every request must go to the
    // egress proxy the credential names, never through HTTPS_PROXY
    test::StandInProxy trap{[](const test::StandInRequest &) {
        return test::StandInReply{502, {}, "the environment's proxy"};
    }};
    REQUIRE(trap);
    EnvironmentProxy environment{trap.url()};

    egress::uninstall();
    json::Value section = json::ValueType::objectValue;
    section["egress"] = rig["egress"];
    REQUIRE_NO_ERROR(egress::install(section));

    auto settings = [&](TextView mode) {
        json::Value node = json::ValueType::objectValue;
        node["type"] = "azure";
        node["name"] = "Azure";
        node["key"] = _ts("azure://", account);
        node["mode"] = Text{mode};
        node["parameters"]["account"] = account;
        node["containers"].append(container);
        node["credential"] = rig["credential"];
        return node;
    };

    Url url;
    REQUIRE_NO_ERROR(Url::toUrl(
        "azure"_itv,
        engine::store::Path{_ts(account, "/", container, "/src/", name)}, url));
    Entry entry(url);
    entry.objectId("obj1");
    entry.version(1);
    entry.size(11);

    auto job = Rig::taskOf([&] {
        auto node = settings("source");
        node["include"].append(_ts(container, "/src"));
        return node;
    }());
    auto config = job["config"];
    auto service = config["service"];
    auto endpoint =
        IServiceEndpoint::getSourceEndpoint({.jobConfig = job,
                                             .taskConfig = config,
                                             .serviceConfig = service,
                                             .openMode = OPEN_MODE::SOURCE});
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);

    if (!served) {
        // A grant whose key the account does not take: the account's own
        // 403 is an error, never a blob that is gone
        REQUIRE_ERROR((*pipe)->stat(entry), Ec::NoPermissions,
                      "Checking the Azure blob");
        REQUIRE_NO_ERROR((*endpoint)->putPipe(*pipe));
        egress::uninstall();
        REQUIRE(trap.requests().empty());
        return;
    }

    // Written as a target: two blocks, the block list, then the metadata
    {
        auto target = settings("target");
        target["parameters"]["storePath"] = container;
        json::Value targetConfig = json::ValueType::objectValue;
        targetConfig["config"]["service"] = target;
        IFilterTest filter({}, targetConfig);
        REQUIRE_NO_ERROR(
            filter.writeTagData(_ts("src/", name), {"hello "_tv, "world"_tv}));
    }

    // Listed
    std::vector<std::tuple<Text, bool, uint64_t>> found;
    engine::store::Path folder{_ts(account, "/", container, "/src")};
    REQUIRE_NO_ERROR(
        (*endpoint)->scanObjects(folder, [&](Entry &listed) -> Error {
            found.emplace_back(listed.name(), listed.isContainer(),
                               listed.isContainer() ? 0 : listed.size());
            return {};
        }));
    REQUIRE(found.size() == 1);
    REQUIRE(std::get<0>(found[0]) == name);
    REQUIRE(!std::get<1>(found[0]));
    REQUIRE(std::get<2>(found[0]) == 11);

    // There, read whole, and its container's access policy read
    auto missing = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(missing);
    REQUIRE(!missing.value());

    auto nullTask =
        Rig::taskOf(json::parse(R"({"type": "null", "mode": "target",
            "key": "null://Null", "name": "Null endpoint", "parameters": {}})")
                        .value());
    auto nullConfig = nullTask["config"];
    auto nullService = nullConfig["service"];
    auto nullTarget =
        IServiceEndpoint::getTargetEndpoint({.jobConfig = nullTask,
                                             .taskConfig = nullConfig,
                                             .serviceConfig = nullService,
                                             .openMode = OPEN_MODE::TARGET});
    REQUIRE_NO_ERROR(nullTarget);
    auto nullPipe = (*nullTarget)->getPipe();
    REQUIRE_NO_ERROR(nullPipe);
    REQUIRE_NO_ERROR((*nullPipe)->open(entry));
    REQUIRE_NO_ERROR((*pipe)->renderObject(*nullPipe, entry));
    REQUIRE_NO_ERROR((*nullPipe)->close());
    REQUIRE(!entry.objectFailed());
    REQUIRE_NO_ERROR((*nullTarget)->putPipe(*nullPipe));

    REQUIRE_NO_ERROR((*pipe)->getPermissions(entry));

    // Removed, and then the account's own BlobNotFound, passed on by the
    // proxy, is a deleted blob
    REQUIRE_NO_ERROR((*pipe)->removeObject(entry));
    missing = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(missing);
    REQUIRE(missing.value());

    REQUIRE_NO_ERROR((*endpoint)->putPipe(*pipe));
    egress::uninstall();
    REQUIRE(trap.requests().empty());
}

//-------------------------------------------------------------------------
/// @details
///		The OLD node's endpoint key, copied as written from blob.cpp:102-109
///		@ a4a7e1e2c2 (getConfigSubKey), over the inputs it read: the account
///		name, the endpoint suffix (its default when unset) and a target's
///		store path
//-------------------------------------------------------------------------
Text oldBlobEndpointKey(SERVICE_MODE serviceMode, TextView accountName,
                        TextView endpointSuffix, TextView storePath) {
    Text key;
    if (serviceMode == SERVICE_MODE::SOURCE) {
        key = _ts(accountName, "/", endpointSuffix);
    } else {
        key = _ts(accountName, "/", endpointSuffix, "/", storePath);
    }
    return key;
}

TEST_CASE(
    "azure: a converted node makes the old node's endpoint key, byte for "
    "byte, as a source and as a target") {
    // A9: the endpoint key is the authority of every object URL, so a
    // converted node keyed by the stateKey the server passed makes exactly the
    // key the old node made from the same pipe (the shared cases in
    // testdata/contracts/state_key_cases.json; the Python half checks the
    // conversion gives each case's stateKey); a node with none keys as before
    Rig rig;
    auto contents = file::fetchString(application::execDir() / "datasets" /
                                      "state_key_cases.json");
    REQUIRE(contents);
    auto table = json::parse(*contents);
    REQUIRE_NO_ERROR(table);

    auto keyOf = [&](bool target, const json::Value &stateKey) {
        auto node = rig.settings(target ? "target" : "source");
        if (!stateKey.isNull()) node["stateKey"] = stateKey;
        if (target) node["parameters"]["storePath"] = "alpha/exports";
        if (!target) node["include"].append("alpha/docs");
        auto job = Rig::taskOf(node);
        auto config = job["config"];
        auto service = config["service"];
        auto endpoint =
            target ? IServiceEndpoint::getTargetEndpoint(
                         {.jobConfig = job,
                          .taskConfig = config,
                          .serviceConfig = service,
                          .openMode = OPEN_MODE::TARGET})
                   : IServiceEndpoint::getSourceEndpoint(
                         {.jobConfig = job,
                          .taskConfig = config,
                          .serviceConfig = service,
                          .openMode = OPEN_MODE::SOURCE});
        REQUIRE_NO_ERROR(endpoint);
        Text key;
        REQUIRE_NO_ERROR((*endpoint)->getConfigSubKey(key));
        return key;
    };

    size_t checked = 0;
    for (const auto &one : (*table)["cases"]) {
        if (one["service"].asString() != "azure" || one["stateKey"].isNull())
            continue;
        INFO(one["name"].asString());
        const auto accountName = one["old"]["accountName"].asString();
        const auto suffix = one["old"]["endpointSuffix"].asString();

        REQUIRE(keyOf(false, one["stateKey"]) ==
                oldBlobEndpointKey(SERVICE_MODE::SOURCE, accountName, suffix,
                                   {}));
        REQUIRE(keyOf(true, one["stateKey"]) ==
                oldBlobEndpointKey(SERVICE_MODE::TARGET, accountName, suffix,
                                   "alpha/exports"));
        ++checked;
    }
    REQUIRE(checked >= 2);

    // A node never converted keys by its account label and node, as before
    REQUIRE(keyOf(false, {}) == _ts(Account, "/azure_1"));
    REQUIRE(rig.proxy.requests().empty());
}

}  // namespace azure_test
