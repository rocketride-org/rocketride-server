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
// The azure node against a stand-in STORAGE ACCOUNT: the node asks
// the server for its connection over the credentials channel (a
// test::CredentialStandIn answers it), builds its own client from the
// connection's endpoint, account and key, and talks to the account itself -
// so every Blob request goes to the account's own paths, signed with the
// connection's key; a container the node does not list, and the account's own
// container list, never leave at all; the account's 401, 403 and 400 are not
// retried; and HTTPS_PROXY / HTTP_PROXY in the environment are ignored (a
// MUST: TransportOptions.HttpProxy is empty). The node library is loaded from
// dist/server/nodes/azure, as the engine loads it.
//
// test::StandInProxy plays the PROVIDER throughout: there is no egress proxy
// between this node and its account any more. The one exception is the hidden
// [.azure-real-proxy] case at the end, which is driven by - and belongs to -
// packages/ai/tests/ai/egress/test_e5_real_proxy.py.
//-----------------------------------------------------------------------------

#include "../test.h"
#include "../tls_standin.hpp"
#include "egress/credential_standin.hpp"
#include "egress/standin.hpp"

#include <fstream>
#include <optional>
#include <tuple>

// A named namespace, not an anonymous one: nodetest builds its tests as one
// unity source, where another test's helpers of the same name would collide
namespace azure_test {

/// The control the node's credential record names
const Text Control = "=control/0123456789abcdef0123456789abcdef";

/// The account label the node's paths start with
const Text Account = "acct";

/// The key the CONNECTION carries, which the node signs its own requests
/// with. Never a real one, and kept SHORT on purpose: base64 of "test-key",
/// which is all the SDK's shared-key credential needs to decode. A longer
/// made-up key reads to a secret scanner as a real one - gitleaks refused
/// an earlier version of this line - and a repository should not hold a
/// string a scanner cannot tell from the genuine article. The stand-in
/// checks no signature; test_e5_real_proxy.py's Blob stand-in does that
const Text AccountKey = "dGVzdC1rZXk=";

/// A blob's bytes as the stand-in serves them
const Text Body = "hello";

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
///		What the stand-in answers, as the Blob service itself would: a
///		listing, properties, a ranged read, the block upload calls,
///		metadata, a delete and a container's access policy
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
///		The storage account's own refusal of a request: a status with no
///		body, as a HEAD's answer has none anyway, and the error code Azure
///		names it with
///	@param[in]	status
///		401 or 403 (a refusal) or 400 (a request it cannot read)
///	@param[in]	code
///		Its x-ms-error-code, empty for none
//-------------------------------------------------------------------------
test::StandInProxy::Handler accountStatus(int status, TextView code) {
    return [status, code = Text{code}](const test::StandInRequest &) {
        auto headers = blobHeaders();
        if (!code.empty()) headers.emplace_back("x-ms-error-code", code);
        return test::StandInReply{status, headers, {}};
    };
}

//-------------------------------------------------------------------------
/// @details
///		The connection the SERVER serves for this node's azure_blob
///		credential: everything the node builds its client from, and nothing
///		of any proxy's
///	@param[in]	endpoint
///		The account's own address - the stand-in's, which plays it
//-------------------------------------------------------------------------
json::Value connection(TextView endpoint) {
    json::Value fields = json::ValueType::objectValue;
    fields["endpoint"] = Text{endpoint};
    fields["account"] = Account;
    fields["accountKey"] = AccountKey;
    return fields;
}

//-------------------------------------------------------------------------
/// @details
///		The stand-in STORAGE ACCOUNT and the server end of the credentials
///		channel that hands the node its address, for one test. No egress
///		section and no environment proxy: the node reaches the account
///		itself, so neither is in its way or in its path
//-------------------------------------------------------------------------
struct Rig {
    /// The stand-in HTTP server, playing the storage account
    test::StandInProxy provider{blobService};

    /// The server end of the credential door, answering credential.get.
    /// Optional only so a case can replace what is served (serve())
    std::optional<test::CredentialStandIn> served;

    //-----------------------------------------------------------------
    /// @details
    ///		Serve a connection naming the stand-in, or the fields given
    ///	@param[in]	fields
    ///		The connection to serve; null for the stand-in's own address
    //-----------------------------------------------------------------
    explicit Rig(json::Value fields = {}) {
        REQUIRE(provider);
        serve(fields.isObject() ? _mv(fields) : connection(provider.url()));
    }

    /// Serve this connection as the node's azure_blob one, in place of what
    /// was served
    void serve(json::Value fields) { serveType("azure_blob", _mv(fields)); }

    //-----------------------------------------------------------------
    /// @details
    ///		Serve one credential type ALONE: any other is refused, as the
    ///		server refuses a type the run holds no connection of
    ///	@param[in]	type
    ///		The only type served
    ///	@param[in]	fields
    ///		The connection to serve for it
    //-----------------------------------------------------------------
    void serveType(const char *type, json::Value fields) {
        // The old door goes first: each stand-in removes the channel when
        // it dies, so a new one installed before that would be the one
        // taken away
        served.reset();
        served.emplace(
            std::map<std::string, json::Value>{{type, _mv(fields)}});
    }

    /// The node's service config, as the server writes it for a run: the
    /// account label, the containers and the credential record, which the
    /// node reads nothing but the node name out of now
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
///		Every request reached the ACCOUNT ITSELF: at a path of the
///		account's own root rather than a relay's, signed with the
///		connection's key, and carrying nothing of a proxy's.
///
///		The Authorization's SCHEME and account are asserted and its
///		signature is not: the signature is the SDK's, and pinning it here
///		would test the SDK. That it is there at all is the point - the node
///		signs now, where the proxy used to
//-------------------------------------------------------------------------
void requireProvider(const std::vector<test::StandInRequest> &requests) {
    for (const auto &request : requests) {
        INFO(request.method << " " << request.target);
        REQUIRE(request.path.starts_with("/"));
        REQUIRE_FALSE(request.path.starts_with("/h/"));
        // The scheme and the account, decided outside the macro: the
        // string's own starts_with cannot take a Text without ambiguity,
        // and the library's startsWith is what the rest of the engine uses
        const Text scheme = _ts("SharedKey ", Account, ":");
        const bool signedByAccount =
            request.header("authorization").startsWith(scheme);
        REQUIRE(signedByAccount);
        REQUIRE(request.has("x-ms-version"));
        // The label and the engine's token are the proxy's, and there is no
        // proxy: neither may reach a provider
        REQUIRE_FALSE(request.has(egress::CredentialHeader));
        REQUIRE_FALSE(request.has(egress::EngineHeader));
        // Shared key in the Authorization, never a SAS in the query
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

TEST_CASE(
    "azure: a scan lists a listed container's blobs at the account itself") {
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

    auto requests = rig.provider.requests();
    REQUIRE(requests.size() == 1);
    REQUIRE(requests[0].method == "GET");
    REQUIRE(requests[0].path == "/alpha");
    auto params = requests[0].params();
    REQUIRE(params["restype"] == "container");
    REQUIRE(params["comp"] == "list");
    REQUIRE((params["prefix"] == "docs%2F" || params["prefix"] == "docs/"));
    requireProvider(requests);

    // The connection came over the credentials channel, asked for once, for
    // this node's own type and the node the server named in its config
    REQUIRE(rig.served->asked().size() == 1);
    REQUIRE(rig.served->asked()[0].type == "azure_blob");
    REQUIRE(rig.served->asked()[0].node == "azure_1");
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
    // The account's own container list (GET /?comp=list) is never asked for:
    // the node answers the root from what it lists, so a container the node
    // does not list is not even learned about
    REQUIRE(rig.provider.requests().empty());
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

    // EVERY OPERATION THAT NAMES A CONTAINER, not only the scan and the
    // include paths: a stat, a read, a change check and a delete act on an
    // entry they are HANDED, and the container in it is not theirs to
    // trust. The proxy used to refuse such a request however the entry was
    // made, and with the proxy gone this is that line. Each goes through
    // processPath, which is where a container name is read out of a path
    SECTION("a stat, a read, a change check and a delete of another container") {
        auto endpoint = rig.source();
        REQUIRE_NO_ERROR(endpoint);
        auto pipe = (*endpoint)->getPipe();
        REQUIRE_NO_ERROR(pipe);

        // gamma EXISTS as far as anyone here knows; it is simply not listed
        auto outside = blobEntry("gamma/docs/a.txt");

        auto stat = (*pipe)->stat(outside);
        REQUIRE(stat.hasCcode());
        REQUIRE(stat.ccode().message().find(
                    "The container is not one this node lists:") !=
                Text::npos);

        auto changed = (*pipe)->checkChanged(outside);
        REQUIRE(changed);
        REQUIRE(changed.message().find(
                    "The container is not one this node lists:") !=
                Text::npos);

        REQUIRE_ERROR((*pipe)->removeObject(outside), Ec::InvalidParam,
                      "The container is not one this node lists:");

        // The read, into a target that keeps nothing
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
        REQUIRE_ERROR((*pipe)->renderObject(*targetPipe, outside),
                      Ec::InvalidParam,
                      "The container is not one this node lists:");
    }

    REQUIRE(rig.provider.requests().empty());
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

    REQUIRE(rig.provider.requests().empty());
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
    "azure: a connection's CA certificate of several certificates is trusted "
    "whole, one that holds none refused") {
    // The CA is the CONNECTION's now, as certificate TEXT in its
    // caCertificate field, rather than a bundle file the egress section
    // named. Several certificates (a chain, or more than one root) are normal
    // and each is trusted; a text that holds no certificate that
    // could be READ would set no root at all, so the client would trust the
    // system's roots in place of the connection's CA, and is refused.
    //
    // Real certificates, because the connection's text now has to decode
    // rather than merely begin with a PEM line: a BEGIN line with rubbish
    // after it used to pass the build and surface as a TLS error on the
    // first provider call
    Rig rig;
    const auto open = [&](TextView certificate) {
        auto fields = connection(rig.provider.url());
        fields["caCertificate"] = Text{certificate};
        rig.serve(_mv(fields));
        return rig.source();
    };

    const auto first = test::TlsStandIn::unrelatedRootPem();
    const auto second = test::TlsStandIn::unrelatedRootPem();
    REQUIRE(!first.empty());
    REQUIRE(!second.empty());
    REQUIRE_NO_ERROR(open(_ts(first, second)));

    for (const auto &contents : std::vector<Text>{
             "-----BEGIN CERTIFICATE-----\n \n\t\n-----END CERTIFICATE-----\n",
             "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n",
             "no PEM here\n"}) {
        INFO("certificate " << contents);
        REQUIRE_ERROR(open(contents), Ec::InvalidParam,
                      "holds no certificate that could be read");
    }

    // A block cut short after a whole one is a damaged bundle, never the
    // first certificate alone, as a review of that change asked
    REQUIRE_ERROR(open(_ts(first, "-----BEGIN CERTIFICATE-----\nBBBB\n")),
                  Ec::InvalidParam, "is damaged after its first certificate");
    REQUIRE(rig.provider.requests().empty());
}

TEST_CASE("azure: the credential request names the binding when one is "
          "current, and is refused without one") {
    // THE OTHER HALF OF THE CREDENTIAL CALL, in the ordinary suite rather
    // than only in the live file: it needs no store, because the fetch
    // happens when the endpoint OPENS, before any request. A shared
    // engine's server cannot resolve a control from a fetch that names no
    // binding and answers no_binding; the stand-in behaves that way, so
    // what is proved here is the engine's half - that the node sends the
    // binding current on its thread, and the exact id
    Rig rig;
    rig.served->requireBinding(true);

    SECTION("with a binding current, the fetch is served and carries it") {
        // As a run makes it current around a pipe's work
        engine::egress::BindingScope request{Text{"cid-azure-1"}};

        auto endpoint = rig.source();
        REQUIRE_NO_ERROR(endpoint);

        REQUIRE(rig.served->asked().size() == 1);
        REQUIRE(rig.served->asked()[0].hasBinding);
        REQUIRE(rig.served->asked()[0].binding == "cid-azure-1");
        REQUIRE(rig.served->asked()[0].node == "azure_1");
        REQUIRE(rig.served->asked()[0].type == "azure_blob");
        REQUIRE(rig.provider.requests().empty());
    }

    SECTION("with none, the open is refused and nothing leaves") {
        auto endpoint = rig.source();
        REQUIRE(endpoint.hasCcode());
        INFO(endpoint.ccode().message());
        REQUIRE(endpoint.ccode().message().find("no_binding") != Text::npos);

        REQUIRE(rig.served->asked().size() == 1);
        REQUIRE_FALSE(rig.served->asked()[0].hasBinding);
        REQUIRE(rig.provider.requests().empty());
    }
}

TEST_CASE("azure: a credential the node cannot use fails the open, and "
          "nothing leaves") {
    // THE NODE FAILS CLOSED on every answer it cannot build a client
    // from. This node asks at the OPEN, so each of these refuses the open
    // itself - the object store node asks when it first needs a client,
    // and refuses there
    test::StandInProxy provider{blobService};
    REQUIRE(provider);

    const auto settings = [&] {
        json::Value node = json::ValueType::objectValue;
        node["type"] = "azure";
        node["name"] = "Azure";
        node["key"] = _ts("azure://", Account);
        node["mode"] = "source";
        node["parameters"]["account"] = Account;
        node["containers"].append("alpha");
        node["credential"]["control"] = Control;
        node["credential"]["node"] = "azure_1";
        node["include"].append("alpha/docs");
        return node;
    };
    const auto open = [&] {
        auto job = Rig::taskOf(settings());
        auto config = job["config"];
        auto service = config["service"];
        return IServiceEndpoint::getSourceEndpoint(
            {.jobConfig = job,
             .taskConfig = config,
             .serviceConfig = service,
             .openMode = OPEN_MODE::SOURCE});
    };

    SECTION("a reply in a shape the node cannot read") {
        const std::vector<
            std::pair<const char *, test::CredentialStandIn::Shape>>
            shapes{
                {"no fields at all", test::CredentialStandIn::Shape::NoFields},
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
                {{"azure_blob", connection(provider.url())}}};
            served.shape(shape);

            auto endpoint = open();
            if (endpoint.hasCcode()) {
                const Text said = endpoint.ccode().message();
                INFO(said);

                // It names WHAT IS WRONG with the reply - the fields it
                // got none of, or the ones it needs - and never a value
                const bool named =
                    said.find("carries no fields") != Text::npos ||
                    said.find("endpoint") != Text::npos;
                REQUIRE(named);
                REQUIRE(said.find(AccountKey) == Text::npos);
            } else {
                // FIELDS OF THE WRONG TYPE read as the text of their
                // value (a number 7 is "7"), so the open cannot tell them
                // from a connection naming a strange endpoint: it builds
                // a client that reaches nothing, and the first request is
                // where it fails. What must not happen either way is a
                // request arriving at the real endpoint
                engine::store::Path path{_ts(Account, "/alpha/docs")};
                const auto scanned = (*endpoint)->scanObjects(
                    path, [](Entry &) -> Error { return {}; });
                REQUIRE(scanned);
                INFO(scanned.message());
                const Text saidToo = scanned.message();
                REQUIRE(saidToo.find(AccountKey) == Text::npos);
            }
            REQUIRE(provider.requests().empty());
        }
    }

    SECTION("no channel to the server at all") {
        // No stand-in: nothing answers rocketlib's door, which is what a
        // node outside a run would find
        auto endpoint = open();
        REQUIRE(endpoint.hasCcode());
        INFO(endpoint.ccode().message());
        REQUIRE(provider.requests().empty());
    }
}

TEST_CASE("azure: no refusal message carries the connection's account key") {
    // WHAT A PERSON READS NAMES FIELDS, NEVER VALUES. Every refusal this
    // case can provoke is searched for the connection's own key
    Rig rig;
    rig.provider.reply(accountStatus(403, "AuthorizationFailure"));

    auto endpoint = rig.source();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = blobEntry("alpha/docs/a.txt");

    std::vector<Text> said;
    auto stat = (*pipe)->stat(entry);
    if (stat.hasCcode()) said.push_back(stat.ccode().message());
    said.push_back((*pipe)->removeObject(entry).message());
    engine::store::Path path{_ts(Account, "/alpha/docs")};
    said.push_back(
        (*endpoint)
            ->scanObjects(path, [](Entry &) -> Error { return {}; })
            .message());
    // A container the node does not list, which is refused before a
    // request: its message must name no value either
    auto outside = blobEntry("gamma/docs/a.txt");
    auto refused = (*pipe)->stat(outside);
    REQUIRE(refused.hasCcode());
    said.push_back(refused.ccode().message());

    for (const auto &message : said) {
        INFO(message);
        REQUIRE_FALSE(message.empty());
        REQUIRE(message.find(AccountKey) == Text::npos);
    }
}

TEST_CASE("azure: one mapping for every call, over status, body and a "
          "transport failure") {
    // ONE MAPPING, REACHED BY EVERY CALL. requestError used to be called
    // from a stat, a read and one upload only; a scan, a delete, a change
    // check and the rest went through callAndCatch, which answered every
    // exception with Ec::Exception - so the account's 403 on a list read as
    // an Exception, and a store behind a CA the engine does not trust gave
    // the SDK's raw text instead of the sentence naming the CA field.
    //
    // The table is (what the account does) x (what the node was doing), and
    // the SAME code is required of each operation: that is the property,
    // rather than each call site's own history
    const auto refused = Ec::NoPermissions;
    const struct {
        const char *what;
        int status;
        bool body;
        Ec code;
    } answers[] = {
        {"401 with a code in the body", 401, true, refused},
        {"401 with no body at all", 401, false, refused},
        {"403 with a code in the body", 403, true, refused},
        {"403 with no body at all", 403, false, refused},
        {"400 with a code in the body", 400, true, Ec::Exception},
        {"400 with no body at all", 400, false, Ec::Exception},
        {"500 with no body at all", 500, false, Ec::Exception},
    };

    for (const auto &answer : answers) {
        INFO(answer.what);
        Rig rig;
        rig.provider.reply([&](const test::StandInRequest &) {
            auto headers = blobHeaders();
            if (answer.body)
                headers.emplace_back("x-ms-error-code", "AccountIsDisabled");
            return test::StandInReply{answer.status, headers,
                                      answer.body ? "<Error/>" : ""};
        });

        auto endpoint = rig.source();
        REQUIRE_NO_ERROR(endpoint);
        auto pipe = (*endpoint)->getPipe();
        REQUIRE_NO_ERROR(pipe);
        auto entry = blobEntry("alpha/docs/a.txt");

        // A READ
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
        const auto read = (*pipe)->renderObject(*targetPipe, entry);
        REQUIRE(read);
        INFO(read.message());
        REQUIRE(read.code() == answer.code);

        // A LIST
        engine::store::Path path{_ts(Account, "/alpha/docs")};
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

        // A WRITE, through a target of this node's own
        auto writeService = rig.settings("target");
        writeService["parameters"]["storePath"] = "alpha";
        json::Value writeConfig = json::ValueType::objectValue;
        writeConfig["config"]["service"] = writeService;
        IFilterTest filter({}, writeConfig);
        const auto wrote = filter.writeTagData("src/a.txt", {"hello"_tv});
        REQUIRE(wrote);
        INFO(wrote.message());
        REQUIRE(wrote.code() == answer.code);
    }
}

TEST_CASE("azure: a transport failure says where to put the CA, whatever the "
          "node was doing") {
    // THE SENTENCE A PERSON CAN ACT ON. A store behind a CA the engine
    // does not trust answers nothing at all, and the one cause that can be
    // acted on is named - for a scan as much as for a stat, which is what
    // the single mapping is for. The port is closed, which is a transport
    // failure the same way: a port nothing listens on any more, as the
    // stat's own case above uses
    Rig rig;
    int closed = 0;
    {
        test::StandInProxy gone;
        closed = gone.port();
    }
    rig.serve(connection(_ts("http://127.0.0.1:", closed)));

    auto endpoint = rig.source();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = blobEntry("alpha/docs/a.txt");

    engine::store::Path path{_ts(Account, "/alpha/docs")};
    const std::vector<std::pair<const char *, Error>> failures{
        {"a stat", (*pipe)->stat(entry).hasCcode()
                       ? (*pipe)->stat(entry).ccode()
                       : Error{}},
        {"a list", (*endpoint)->scanObjects(
                       path, [](Entry &) -> Error { return {}; })},
        {"a delete", (*pipe)->removeObject(entry)},
    };

    for (const auto &[what, failure] : failures) {
        INFO(what);
        REQUIRE(failure);
        INFO(failure.message());
        REQUIRE(failure.code() == Ec::RequestFailed);
        REQUIRE(failure.message().find("could not be reached") != Text::npos);
        REQUIRE(failure.message().find("CA certificate (optional)") !=
                Text::npos);
        REQUIRE(failure.message().find(
                    "Verify the storage account's certificate") != Text::npos);
    }
}

TEST_CASE("azure: a client keeps the CA file it verifies against, through a "
          "rebuild and through a failed one") {
    // THE FILE'S LIFE IS THE CLIENT'S, not the endpoint slot's. The SDK
    // reads the CA file when a transfer needs it rather than at build, and
    // the bundle's destructor unlinks it: a bundle dropped when the
    // endpoint is reopened left every client already built from it - and,
    // when the rebuild then failed, the endpoint's own client - naming a
    // file that was gone. On Linux the next connection from such a client
    // fails to load its roots; on Windows the certificates are read into
    // memory at build, which is why only a FILE check means the same on
    // both. So that is what this counts
    const auto folder = config::paths().cache / "trust";
    const auto files = [&] {
        if (!file::exists(folder)) return size_t{0};
        auto count = file::count(folder);
        REQUIRE_NO_ERROR(count);
        return *count;
    };

    const auto certificate = test::TlsStandIn::unrelatedRootPem();
    REQUIRE(!certificate.empty());

    Rig rig;
    const auto withCa = [&](TextView ca) {
        auto fields = connection(rig.provider.url());
        fields["caCertificate"] = Text{ca};
        return fields;
    };

    const auto before = files();

    SECTION("each open's client owns its own file, and one does not take "
            "another's") {
        rig.serve(withCa(certificate));
        auto first = rig.source();
        REQUIRE_NO_ERROR(first);
        REQUIRE(files() == before + 1);

        // A second endpoint on the same connection: its own bundle, its
        // own file. Neither open touches the other's, which is what the
        // ownership is for - the bundle belongs to the client built from
        // it, not to a slot on the endpoint
        auto second = rig.source();
        REQUIRE_NO_ERROR(second);
        REQUIRE(files() == before + 2);
    }

    SECTION("a client handed out has its file while it is used") {
        rig.serve(withCa(certificate));
        auto endpoint = rig.source();
        REQUIRE_NO_ERROR(endpoint);

        // A pipe holds a container client built from this bundle, and uses
        // it: the file is there for the request, which is what the SDK
        // needs - it reads the CA file when a transfer needs it rather
        // than at build
        auto pipe = (*endpoint)->getPipe();
        REQUIRE_NO_ERROR(pipe);
        auto entry = blobEntry("alpha/docs/a.txt");
        (void)(*pipe)->stat(entry);
        REQUIRE(files() == before + 1);
        REQUIRE_NO_ERROR((*endpoint)->putPipe(*pipe));
    }

    // WHAT THIS SUITE CANNOT OBSERVE, said rather than left to look
    // covered: the fault this ownership fixes needs the SAME endpoint
    // object opened a second time, which is a rebuild only a run makes -
    // setConfig is protected, and an open without a fresh config refuses
    // itself on the include path the previous open already prefixed with
    // the account label. So the ordering (build the new bundle and client
    // before anything of the old one goes) is asserted by the shape of the
    // code, which is now the object store node's: the bundle is a handle
    // every client built from it keeps a copy of, and nothing is dropped
    // on the endpoint before the replacement exists
}

TEST_CASE(
    "azure: which roots this engine adds a connection's CA beside, and what "
    "an engine with none does") {
    // THE STATE THIS ENGINE IS ACTUALLY IN, observed rather than assumed,
    // with a REAL certificate so the roots choice is what decides: the text
    // decodes, so a refusal can only be about the roots.
    //
    //  - roots found (the engine ships cacert.pem, or a POSIX system
    //    bundle exists): the bundle is built and holds BOTH, the
    //    connection's certificate last
    //  - none, on Windows: the certificate is trusted ALONE rather than
    //    the connection being refused - the system trust is a store
    //    that cannot be read into a PEM, and this is what the SDK would
    //    have done with the certificate anyway
    //  - none, elsewhere: refused, because trusting it INSTEAD of the
    //    usual roots is not what the connection asked for
    const auto certificate = test::TlsStandIn::unrelatedRootPem();
    REQUIRE(!certificate.empty());

    file::Path roots;
    const bool haveRoots = egress::engineRootsFile(roots);
    // The path is turned into one type before the macro: a Path's gen() and
    // a Text have more than one common type, so a ternary of the two is
    // ambiguous
    const Text where = haveRoots ? Text{roots.gen()} : Text{"none"};
    INFO("engine roots: " << where);

    auto bundle = egress::TrustBundle::make(certificate);

    // The platform rule, each side asserted rather than skipped
#if ROCKETRIDE_PLAT_WIN
    const bool windows = true;
#else
    const bool windows = false;
#endif
    if (!haveRoots && !windows) {
        REQUIRE(bundle.hasCcode());
        INFO(bundle.ccode().message());
        REQUIRE(bundle.ccode().message().find("no CA bundle of its own") !=
                Text::npos);
        return;
    }

    REQUIRE_NO_ERROR(bundle);
    REQUIRE(bundle->path());
    auto written = file::fetchString(bundle->path());
    REQUIRE_NO_ERROR(written);

    // The connection's certificate is in it, and last
    REQUIRE(written->find(certificate) != Text::npos);
    REQUIRE(written->find(certificate) + certificate.size() >=
            written->size() - 1);

    // WITH roots, the engine's own come first and the file is longer than
    // the certificate; WITHOUT them it is the certificate alone
    if (haveRoots) {
        auto rootsText = file::fetchString(roots);
        REQUIRE_NO_ERROR(rootsText);
        REQUIRE(written->size() > certificate.size());
        REQUIRE(written->find(certificate) > 0);
    } else {
        REQUIRE(written->size() <= certificate.size() + 1);
    }
}

TEST_CASE(
    "azure: a TLS handshake with the account trusts the connection's CA "
    "whole, its second certificate included") {
    // Proved with a handshake: the ACCOUNT's certificate is
    // issued by the second certificate of the connection's CA text. WinHTTP
    // on Windows and curl on Linux must trust every certificate of the trust
    // bundle the node builds, so the request reaches the listener; a
    // connection without that issuer never gets there
    Rig rig;
    test::TlsStandIn tls{test::TlsStandIn::Issuer::OwnCa};
    REQUIRE(tls);

    const auto scanWith = [&](const Text &certificate) {
        // The TLS listener IS the account here, so it is what the connection
        // names as its endpoint
        auto fields = connection(tls.url());
        fields["caCertificate"] = certificate;
        rig.serve(_mv(fields));

        auto endpoint = rig.source();
        REQUIRE_NO_ERROR(endpoint);
        engine::store::Path path{_ts(Account, "/alpha/docs")};
        return (*endpoint)->scanObjects(path,
                                        [](Entry &) -> Error { return {}; });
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
}

TEST_CASE(
    "azure: a save or a validation opens the node with no credential and "
    "sends nothing") {
    // CONFIG mode: the config holds no credential record, as at a save or a
    // pipeline validation, so the node asks the server for nothing and
    // builds no client; the settings are still checked
    Rig rig;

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

    REQUIRE(rig.provider.requests().empty());
    // Nothing was even asked of the server: CONFIG mode asks nobody
    REQUIRE(rig.served->asked().empty());
}

TEST_CASE(
    "azure: with no credential record, or a credential call the server "
    "refuses, there is no client") {
    Rig rig;

    SECTION("no credential record in the config") {
        // Nothing to ask WITH: the record is how the node names itself to
        // the server, so the call is never made
        auto service = rig.settings("source");
        service.removeMember("credential");
        REQUIRE_ERROR(rig.source(service), Ec::InvalidParam,
                      "no credential record");
        REQUIRE(rig.served->asked().empty());
    }

    SECTION("the server refuses the credential call") {
        // The run holds no azure_blob connection for this node: the server's
        // own refusal, in its own words, is the node's error - it never goes
        // on to build a client without one
        rig.serveType("s3", connection(rig.provider.url()));
        REQUIRE_ERROR(rig.source(), Ec::InvalidParam,
                      "This node's credential was not served");
        REQUIRE(rig.served->asked().size() == 1);
        REQUIRE(rig.served->asked()[0].type == "azure_blob");
    }

    REQUIRE(rig.provider.requests().empty());
}

TEST_CASE(
    "azure: a blob is read at the account: properties, then a ranged "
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

        auto requests = rig.provider.requests();
        REQUIRE(requests.size() == 1);
        REQUIRE(requests[0].method == "HEAD");
        REQUIRE(requests[0].path == "/alpha/docs/a.txt");
        requireProvider(requests);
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

        auto requests = rig.provider.requests();
        REQUIRE(requests.size() == 2);
        REQUIRE(requests[0].method == "HEAD");
        REQUIRE(requests[1].method == "GET");
        REQUIRE(requests[1].path == "/alpha/docs/a.txt");
        REQUIRE(requests[1].header("x-ms-range") ==
                _ts("bytes=0-", Body.size() - 1));
        requireProvider(requests);
        REQUIRE_NO_ERROR((*target)->putPipe(*targetPipe));
    }

    SECTION("permissions read the container's access policy") {
        REQUIRE_NO_ERROR((*pipe)->getPermissions(entry));

        auto requests = rig.provider.requests();
        REQUIRE(requests.size() == 1);
        REQUIRE(requests[0].method == "GET");
        REQUIRE(requests[0].path == "/alpha");
        auto params = requests[0].params();
        REQUIRE(params["restype"] == "container");
        REQUIRE(params["comp"] == "acl");
        requireProvider(requests);
    }

    SECTION("remove") {
        REQUIRE_NO_ERROR((*pipe)->removeObject(entry));

        auto requests = rig.provider.requests();
        REQUIRE(requests.size() == 1);
        REQUIRE(requests[0].method == "DELETE");
        REQUIRE(requests[0].path == "/alpha/docs/a.txt");
        requireProvider(requests);
    }

    REQUIRE_NO_ERROR((*endpoint)->putPipe(*pipe));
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

    auto requests = rig.provider.requests();
    REQUIRE(requests.size() == 4);
    for (const auto &request : requests) {
        REQUIRE(request.method == "PUT");
        REQUIRE(request.path == "/alpha/src/a.txt");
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
    requireProvider(requests);
}

TEST_CASE(
    "azure: the account's refusal fails at once, never retried, never read as "
    "a deleted blob") {
    Rig rig;
    auto endpoint = rig.source();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = blobEntry("alpha/docs/a.txt");

    SECTION("the account's own 401, 403 and 400") {
        // THE ACCOUNT'S STATUSES, and only those: there is no proxy in front
        // of it to refuse anything of its own. A 401 or a 403 is a refusal
        // (NoPermissions); a 400 is the account unable to read the request,
        // which is an error of another kind and never a deletion. A 404 is
        // not here: it is the one status that can mean a deleted blob, and
        // the four sections below are what decide it
        std::vector<std::tuple<Text, test::StandInProxy::Handler, Ec>> refusals{
            {"401", accountStatus(401, "AuthenticationFailed"),
             Ec::NoPermissions},
            {"403", accountStatus(403, "AuthorizationFailure"),
             Ec::NoPermissions},
            {"400", accountStatus(400, "InvalidQueryParameterValue"),
             Ec::Exception}};
        for (const auto &[what, handler, code] : refusals) {
            INFO(what);
            rig.provider.clear();
            rig.provider.reply(handler);

            // An error, never "the blob is gone"
            REQUIRE_ERROR((*pipe)->stat(entry), code,
                          "Checking the Azure blob");

            // A DELETE IS MAPPED LIKE EVERY OTHER CALL now: the same code
            // the same status gives a stat, because both go through the
            // one mapping. It used to be Ec::Exception whatever the status
            // was, since a delete is made through callAndCatch and that
            // answered every exception alike
            REQUIRE_ERROR((*pipe)->removeObject(entry), code,
                          "Removing Azure object");

            // Each sent once
            auto requests = rig.provider.requests();
            REQUIRE(requests.size() == 2);
            requireProvider(requests);
        }
    }

    SECTION(
        "only the storage account's own 404 for the blob is a deleted blob") {
        // BlobNotFound in a container that is there
        rig.provider.reply([](const test::StandInRequest &) {
            auto headers = blobHeaders();
            headers.emplace_back("x-ms-error-code", "BlobNotFound");
            return test::StandInReply{404, headers, {}};
        });
        auto missing = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(missing);
        REQUIRE(missing.value());
        REQUIRE(rig.provider.requests().size() == 1);
    }

    SECTION("a missing container is an error, never its blobs deleted") {
        // ContainerNotFound: a deleted, renamed or mistyped container
        rig.provider.reply([](const test::StandInRequest &) {
            auto headers = blobHeaders();
            headers.emplace_back("x-ms-error-code", "ContainerNotFound");
            return test::StandInReply{404, headers, {}};
        });
        REQUIRE_ERROR((*pipe)->stat(entry), Ec::Exception,
                      "Checking the Azure blob");
        // Its code decides: the container is not asked about
        REQUIRE(rig.provider.requests().size() == 1);
    }

    SECTION("a 404 with no code is decided by the container, asked once") {
        // The container is gone too: an error
        rig.provider.reply([](const test::StandInRequest &) {
            return test::StandInReply{404, blobHeaders(), {}};
        });
        REQUIRE_ERROR((*pipe)->stat(entry), Ec::Exception,
                      "Checking the Azure blob");
        auto requests = rig.provider.requests();
        REQUIRE(requests.size() == 2);
        // The SDK asks a container's properties with GET ?restype=container
        REQUIRE(requests[1].method == "GET");
        REQUIRE(requests[1].path == "/alpha");
        REQUIRE(requests[1].params()["restype"] == "container");
        requireProvider(requests);

        // Known for the endpoint's life: the next 404 asks no more
        rig.provider.clear();
        REQUIRE_ERROR((*pipe)->stat(entry), Ec::Exception,
                      "Checking the Azure blob");
        REQUIRE(rig.provider.requests().size() == 1);
    }

    SECTION(
        "a 404 with no code in a container that is there is a deleted blob") {
        rig.provider.reply([](const test::StandInRequest &request) {
            if (request.params().count("restype"))
                return test::StandInReply{200, blobHeaders(), {}};
            return test::StandInReply{404, blobHeaders(), {}};
        });
        auto missing = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(missing);
        REQUIRE(missing.value());
        REQUIRE(rig.provider.requests().size() == 2);
    }

    SECTION("a server error is retried, then is an error") {
        // The retry policy in effect: a 503 three times more, a refusal never
        rig.provider.reply([](const test::StandInRequest &) {
            return test::StandInReply{503, blobHeaders(), {}};
        });
        REQUIRE_ERROR((*pipe)->stat(entry), Ec::Exception,
                      "Checking the Azure blob");
        REQUIRE(rig.provider.requests().size() == 4);
    }

    REQUIRE_NO_ERROR((*endpoint)->putPipe(*pipe));
}

TEST_CASE(
    "azure: a transport failure is an error, never a deleted blob, and says "
    "where the CA goes") {
    Rig rig;

    // A port nothing listens on any more: the connection names it as the
    // account's address, so nothing answers the node at all
    int closed = 0;
    {
        test::StandInProxy gone;
        closed = gone.port();
    }
    rig.serve(connection(_ts("http://127.0.0.1:", closed)));
    auto endpoint = rig.source();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = blobEntry("alpha/docs/a.txt");

    // A failure with NO answer at all is the account unreached - never a
    // status, so never a deletion - and the one cause a person can act on is
    // a certificate the engine does not trust, so the message names the two
    // connection fields that settle it
    auto failed = (*pipe)->stat(entry);
    REQUIRE(failed.hasCcode());
    REQUIRE(failed.ccode().code() == Ec::RequestFailed);
    const Text said = failed.ccode().message();
    REQUIRE(said.find("Checking the Azure blob") != Text::npos);
    REQUIRE(said.find("the storage account could not be reached") !=
            Text::npos);
    REQUIRE(said.find("CA certificate (optional)") != Text::npos);
    REQUIRE(said.find("Verify the storage account's certificate") !=
            Text::npos);

    REQUIRE_NO_ERROR((*endpoint)->putPipe(*pipe));
}

TEST_CASE("azure: HTTPS_PROXY and HTTP_PROXY in the environment are ignored") {
    // The node's own rule (TransportOptions.HttpProxy is set
    // empty): every proxy variable points at a trap before the client is
    // built and while it sends, and the request reaches the account directly.
    // The one case that still sets them, because they ARE its subject
    test::StandInProxy trap{[](const test::StandInRequest &) {
        return test::StandInReply{502, {}, "the environment's proxy"};
    }};
    REQUIRE(trap);
    test::EnvironmentProxy environment{trap.url()};
    Rig rig;
    REQUIRE(Text{std::getenv("HTTPS_PROXY")} == trap.url());

    auto endpoint = rig.source();
    REQUIRE_NO_ERROR(endpoint);
    auto pipe = (*endpoint)->getPipe();
    REQUIRE_NO_ERROR(pipe);
    auto entry = blobEntry("alpha/docs/a.txt");
    auto missing = (*pipe)->stat(entry);
    REQUIRE_NO_ERROR(missing);
    REQUIRE(!missing.value());

    REQUIRE(rig.provider.requests().size() == 1);
    REQUIRE(trap.requests().empty());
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

    // A scan of one goes to the account under its own name, as the SDK
    // writes it
    engine::store::Path path{_ts(Account, "/$web/site")};
    REQUIRE_NO_ERROR(
        (*endpoint)->scanObjects(path, [](Entry &) -> Error { return {}; }));
    auto requests = rig.provider.requests();
    REQUIRE(requests.size() == 1);
    REQUIRE((requests[0].path == "/$web" || requests[0].path == "/%24web"));
    REQUIRE(requests[0].params()["restype"] == "container");
    requireProvider(requests);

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

    REQUIRE(rig.provider.requests().empty());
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
///
///		NOT CONVERTED with the rest of this file, and the only proxy left
///		in it: the case belongs to test_e5_real_proxy.py, which starts the
///		proxy, writes this rig file and runs this case by its tag. It is
///		hidden ([.azure-real-proxy]), so no ordinary run reaches it, and a
///		node that talks to its provider directly has nothing left for it to
///		prove - but the case cannot go while that Python test still names
///		it, and that test is not this file's to change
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
    // SKIPPED, NOT FAILED, until it retires with the proxy. This node no
    // longer has a path through a relay at all: it asks the server for its
    // connection over the credentials channel and builds its own client,
    // so the rig's resolved credential and its listener prove nothing
    // about it - and without a channel installed the open cannot even
    // succeed. The Python half that names this tag
    // (packages/ai/tests/ai/egress/test_e5_real_proxy.py) is not this
    // file's to change, and the case goes with the proxy's own tests in
    // the cleanup that removes the engine's proxy surface. Skipping says
    // that plainly and keeps the harness that runs it honest, where
    // failing would report a fault that is not one
    SKIP("the azure node no longer reaches its account through a proxy: "
         "this case retires with the proxy's own tests");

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
    test::EnvironmentProxy environment{trap.url()};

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
    REQUIRE(rig.provider.requests().empty());
}

}  // namespace azure_test
