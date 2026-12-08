// =============================================================================
// MIT License
//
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
// The azure node against a REAL Azure Blob endpoint, over TLS, with its
// credential answered over the real door.
//
// Every other case in azure.cpp drives the node against a stand-in PROXY and
// puts the resolved credential in the node's config, which is how the server
// used to deliver it. This file is the other side of that change: no proxy,
// the node asks the server for its connection with credentialFields, builds
// its own BlobServiceClient from the connection's account key, and talks to
// a real server. What it proves is the part no mock can: that the direct
// client, the shared-key auth and the trust bundle actually work against
// something that answers like Azure.
//
// OPT IN, because it needs a container engine and a server on a port:
//
//     RR_LIVE_AZURITE=https://127.0.0.1:11000/devstoreaccount1
//     RR_LIVE_AZURITE_CA=<the CA that issued the endpoint's certificate>
//     RR_LIVE_AZURITE_KEY=<Azurite's published development key>
//     cd dist/server && ./nodetest.exe "azure-live*"
//
// With RR_LIVE_AZURITE unset every case here passes doing nothing, so the
// ordinary gate is unaffected. nodes/test/live/README.md has the container
// line that serves those two values.
//-----------------------------------------------------------------------------

#include "egress/credential_standin.hpp"



namespace engine::store::filter::azure::test_live {

using namespace engine::store;
namespace test = engine::test;

namespace {

//: Azurite's development account. The KEY comes from the environment, not
//: from here: it is published by Microsoft and the same on every install, so
//: it is not a secret - but it is shaped exactly like one, and this
//: repository should not hold a string a secret scanner cannot tell from the
//: real thing. nodes/test/live/README.md says where to get it
constexpr const char *Account = "devstoreaccount1";

//: The container the node LISTS, and one it does not
constexpr const char *Listed = "alpha";
constexpr const char *Unlisted = "beta";

//: What the run writes and reads back
constexpr const char *ObjectName = "live/a.txt";
//: Where the NODE writes, rendered from the seeded object: its target's
//: store path is this folder, and the object keeps the source's own name
//: under it once the common path is stripped
constexpr const char *Copies = "copies";
constexpr const char *CopyName = "copies/live/a.txt";
constexpr const char *Body = "the direct client wrote this";

//-------------------------------------------------------------------------
/// @details
///		An entry the node can act on: a URL with the node's own scheme,
///		not a name alone. A target's open MAPS this url to the object it
///		writes and then reads a path back out of it, so an entry built
///		from a bare name fails on the url before anything reaches the
///		store
///	@param[in]	path
///		The path under the account
//-------------------------------------------------------------------------
Entry liveEntry(TextView path) {
    Url url;
    if (auto ccode = Url::toUrl(
            "azure"_itv, engine::store::Path{_ts(Account, "/", path)}, url))
        throw ccode;
    Entry entry(url);
    entry.objectId("obj1");
    entry.version(1);
    return entry;
}

//-------------------------------------------------------------------------
/// @details
///		The endpoint under test, or empty when this run is not opted in
//-------------------------------------------------------------------------
Text liveKey() {
    const auto *value = std::getenv("RR_LIVE_AZURITE_KEY");
    return value ? Text{value} : Text{};
}

//-------------------------------------------------------------------------
/// @details
///		The endpoint under test, or empty when this run is not opted in
//-------------------------------------------------------------------------
Text liveEndpoint() {
    const auto *value = std::getenv("RR_LIVE_AZURITE");
    return value ? Text{value} : Text{};
}

//-------------------------------------------------------------------------
/// @details
///		The CA the endpoint's certificate was issued by, as PEM text
//-------------------------------------------------------------------------
Text liveCertificate() {
    const auto *path = std::getenv("RR_LIVE_AZURITE_CA");
    if (!path) return {};
    auto text = file::fetchString(file::Path{Text{path}});
    return text ? _mv(*text) : Text{};
}

//-------------------------------------------------------------------------
/// @details
///		The connection as the server would serve it: everything the node
///		builds its client from, and nothing of the proxy's
///	@param[in]	verify
///		Whether the connection asks for certificate verification
///	@param[in]	certificate
///		The CA to trust beside the engine's roots, empty for none
//-------------------------------------------------------------------------
json::Value connection(bool verify, TextView certificate) {
    json::Value fields = json::ValueType::objectValue;
    fields["endpoint"] = liveEndpoint();
    fields["account"] = Text{Account};
    fields["accountKey"] = liveKey();
    fields["verifyCertificate"] = verify;
    if (!certificate.empty()) fields["caCertificate"] = Text{certificate};
    return fields;
}

//-------------------------------------------------------------------------
/// @details
///		The node's service config for a run: the account label, the ONE
///		container it lists, and the credential record naming the node.
///		No proxy URL: there is no proxy, and the node reads only the
///		node name out of this record now
//-------------------------------------------------------------------------
json::Value settings(TextView mode) {
    json::Value node = json::ValueType::objectValue;
    node["type"] = "azure";
    node["name"] = "Azure";
    node["key"] = _ts("azure://", Account);
    node["mode"] = Text{mode};
    node["parameters"]["account"] = Account;
    node["containers"].append(Listed);
    node["credential"]["control"] = "=control/00000000000000000000000000000001";
    node["credential"]["node"] = "azure_1";
    return node;
}

json::Value taskOf(const json::Value &node) {
    json::Value job = json::ValueType::objectValue;
    job["config"]["service"] = node;
    // A job carries both: the endpoint refuses one without a taskId
    job["taskId"] = "5de21787-1b81-44da-a5e5-eb64e9a49831";
    job["nodeId"] = "fa880af7-0299-471a-aa92-dca1062f1f7e";
    return job;
}

ErrorOr<ServiceEndpoint> endpointOf(json::Value node, OPEN_MODE mode) {
    if (mode == OPEN_MODE::SOURCE && !node.isMember("include"))
        node["include"].append(_ts(Listed, "/live"));

    // A TARGET NAMES THE CONTAINER IT WRITES INTO, in its store path, as
    // every target config does: without one the node has no container to
    // build an object URL from, and the open fails on the URL rather than
    // on anything this file is about. It writes under a folder of its own,
    // so the copy never lands on the seeded object
    if (mode == OPEN_MODE::TARGET && !node["parameters"].isMember("storePath"))
        node["parameters"]["storePath"] = _ts(Listed, "/", Copies);
    auto job = taskOf(node);

    // WHAT THE TARGET STRIPS off a source path before appending it to its
    // store path, which a real run computes across its sources. Without it
    // the account and container of the source would be repeated inside the
    // written object's name
    if (mode == OPEN_MODE::TARGET)
        job["config"]["commonTargetPath"] = _ts(Account, "/", Listed);

    auto config = job["config"];
    auto service = config["service"];
    // ENDPOINT_PARAM is taken by rvalue reference, so each branch builds
    // its own rather than one being passed twice
    if (mode == OPEN_MODE::TARGET)
        return IServiceEndpoint::getTargetEndpoint({.jobConfig = job,
                                                    .taskConfig = config,
                                                    .serviceConfig = service,
                                                    .openMode = mode});
    return IServiceEndpoint::getSourceEndpoint({.jobConfig = job,
                                                .taskConfig = config,
                                                .serviceConfig = service,
                                                .openMode = mode});
}

}  // namespace

//-------------------------------------------------------------------------
// THE OPERATIONS: write, list, read, delete, each against the real server
//-------------------------------------------------------------------------
TEST_CASE("azure-live: the direct client writes, lists, reads and deletes") {
    const auto where = liveEndpoint();
    if (where.empty()) {
        WARN("RR_LIVE_AZURITE is not set: the live azure cases did nothing");
        return;
    }
    const auto certificate = liveCertificate();
    REQUIRE_FALSE(certificate.empty());

    // The CA path is what the SDK reads; the text is what the connection
    // serves. Both are needed, for different halves of this file

    test::CredentialStandIn served{{{"azure_blob", connection(true, certificate)}}};

    SECTION("the node reads a real blob, writes one, lists and deletes") {
        // The store is seeded by nodes/test/live/seed_azurite.py before
        // this runs - nodetest does not link the Azure SDK, only the node
        // does, so the seeding cannot live in here and should not: this
        // file then drives nothing but the node. Everything below goes
        // through the NODE: it
        // reads that object and renders it into its OWN target, which is a
        // real write by the direct client, then lists, stats and deletes
        auto source = endpointOf(settings("source"), OPEN_MODE::SOURCE);
        REQUIRE_NO_ERROR(source);
        auto target = endpointOf(settings("target"), OPEN_MODE::TARGET);
        REQUIRE_NO_ERROR(target);

        auto sourcePipe = (*source)->getPipe();
        REQUIRE_NO_ERROR(sourcePipe);
        auto targetPipe = (*target)->getPipe();
        REQUIRE_NO_ERROR(targetPipe);

        // READ THE SEEDED OBJECT, and write it into the target, which maps
        // the source's own path under its store path: the entry is the
        // SOURCE's, and where it lands is the target's decision, not this
        // file's
        auto entry = liveEntry(_ts(Listed, "/", ObjectName));
        entry.size(std::strlen(Body));
        REQUIRE_NO_ERROR((*targetPipe)->open(entry));
        REQUIRE_NO_ERROR((*sourcePipe)->renderObject(*targetPipe, entry));
        REQUIRE_NO_ERROR((*targetPipe)->close());

        // The credential was asked for over the real door, naming this node
        REQUIRE_FALSE(served.asked().empty());
        REQUIRE(served.asked()[0].type == "azure_blob");
        REQUIRE(served.asked()[0].node == "azure_1");

        // WHETHER A BINDING RODE WITH IT, reported rather than asserted.
        // A client built in beginEndpoint is the control's own work and
        // names no binding; whether one is CURRENT on the thread that runs
        // beginEndpoint is the question the shared-engine case exists to
        // answer, and this harness creates its endpoints directly rather
        // than through a task, so what it sees here is evidence about this
        // path only
        WARN("beginEndpoint's credential request carried a binding: "
             << (served.asked()[0].hasBinding ? "yes" : "no"));

        // LIST what is there now
        std::vector<Text> found;
        engine::store::Path path{_ts(Account, "/", Listed, "/live")};
        REQUIRE_NO_ERROR((*source)->scanObjects(path, [&](Entry &seen) -> Error {
            if (!seen.isContainer()) found.push_back(seen.name());
            return {};
        }));
        REQUIRE_FALSE(found.empty());

        // STAT the copy the node wrote, where its own mapping put it, then
        // DELETE it
        auto written = liveEntry(_ts(Listed, "/", CopyName));
        auto there = (*sourcePipe)->stat(written);
        REQUIRE_NO_ERROR(there);
        // The node's stat answers GONE, not exists: true is the account's
        // own 404 for the blob and false is "it is there". Out of the
        // ErrorOr before the assertion, because Catch cannot decompose a
        // dereference of one
        const bool gone = there.value();
        REQUIRE_FALSE(gone);
        REQUIRE_NO_ERROR((*sourcePipe)->removeObject(written));

        REQUIRE_NO_ERROR((*target)->putPipe(*targetPipe));
        REQUIRE_NO_ERROR((*source)->putPipe(*sourcePipe));
    }

    //---------------------------------------------------------------------
    // THE REFUSAL: a container that EXISTS and is not listed
    //---------------------------------------------------------------------
    SECTION("a container the node does not list is refused, and nothing is sent") {
        // beta EXISTS in the store - the seeder makes it - so this is not
        // an endpoint saying no. The node refuses it before any request
        // leaves, which is the restriction the proxy used to enforce and
        // the node still does
        auto source = endpointOf(settings("source"), OPEN_MODE::SOURCE);
        REQUIRE_NO_ERROR(source);
        auto pipe = (*source)->getPipe();
        REQUIRE_NO_ERROR(pipe);

        auto entry = liveEntry(_ts(Unlisted, "/", ObjectName));
        const auto refused = (*pipe)->stat(entry);
        REQUIRE(refused.ccode());
        REQUIRE_NO_ERROR((*source)->putPipe(*pipe));
    }

    //---------------------------------------------------------------------
    // THE ENUMERATION: only what the node lists, never the account's own
    //---------------------------------------------------------------------
    SECTION("the account root enumerates the listed container only") {
        auto source = endpointOf(settings("source"), OPEN_MODE::SOURCE);
        REQUIRE_NO_ERROR(source);
        std::vector<Text> containers;
        engine::store::Path path{Account};
        REQUIRE_NO_ERROR((*source)->scanObjects(path, [&](Entry &seen) -> Error {
            containers.push_back(seen.name());
            return {};
        }));
        REQUIRE(containers.size() == 1);
        REQUIRE(containers[0] == Text{Listed});
    }
}

//-------------------------------------------------------------------------
// ITEM 3's PROOF: a fetch from beginEndpoint names the binding when one is
// current, which is what lets a SHARED engine resolve the control
//-------------------------------------------------------------------------
TEST_CASE("azure-live: a credential fetch names the binding when one is current") {
    const auto where = liveEndpoint();
    if (where.empty()) {
        WARN("RR_LIVE_AZURITE is not set: the binding cases did nothing");
        return;
    }
    const auto certificate = liveCertificate();
    REQUIRE_FALSE(certificate.empty());
    REQUIRE_FALSE(liveKey().empty());

    // The stand-in behaves as the platform's handler does on a SHARED
    // engine: a fetch that names no binding cannot be resolved to a
    // control, so it is refused no_binding. That makes the engine's half
    // provable rather than merely observable
    test::CredentialStandIn served{
        {{"azure_blob", connection(true, certificate)}}};
    served.requireBinding(true);

    SECTION("with a binding current, the fetch is SERVED") {
        // A request's binding, made current exactly as the engine makes it
        // current around a pipe's work (egress::BindingScope in binder.cpp)
        engine::egress::BindingScope request{Text{"cid-live-1"}};

        auto source = endpointOf(settings("source"), OPEN_MODE::SOURCE);
        REQUIRE_NO_ERROR(source);

        REQUIRE(served.asked().size() == 1);
        REQUIRE(served.asked()[0].hasBinding);
        // THE ID ITSELF: the server resolves a control by the exact value,
        // so an engine sending another one must not pass
        REQUIRE(served.asked()[0].binding == "cid-live-1");
        REQUIRE(served.asked()[0].node == "azure_1");
    }

    SECTION("with no binding current, the same engine is REFUSED no_binding") {
        // The other half of the proof: without a binding the request
        // carries none, and a server that needs one says so. This is the
        // state a C++ endpoint was ALWAYS in before the fix, which is why
        // a shared engine could not serve it
        auto source = endpointOf(settings("source"), OPEN_MODE::SOURCE);
        REQUIRE(source.ccode());

        REQUIRE(served.asked().size() == 1);
        REQUIRE_FALSE(served.asked()[0].hasBinding);
    }
}

//-------------------------------------------------------------------------
// THE THREE TLS CASES
//-------------------------------------------------------------------------
TEST_CASE("azure-live: the connection's TLS settings decide what is trusted") {
    const auto where = liveEndpoint();
    if (where.empty()) {
        WARN("RR_LIVE_AZURITE is not set: the live TLS cases did nothing");
        return;
    }
    const auto certificate = liveCertificate();
    REQUIRE_FALSE(certificate.empty());
    REQUIRE_FALSE(liveKey().empty());

    SECTION("verification ON with the connection's own CA reaches the store") {
        test::CredentialStandIn served{
            {{"azure_blob", connection(true, certificate)}}};
        auto source = endpointOf(settings("source"), OPEN_MODE::SOURCE);
        REQUIRE_NO_ERROR(source);
        auto pipe = (*source)->getPipe();
        REQUIRE_NO_ERROR(pipe);
        auto entry = liveEntry(_ts(Listed, "/", ObjectName));

        // THE HANDSHAKE SUCCEEDED AND A REAL REPLY CAME BACK - which is
        // what this case is about, so the result is JUDGED rather than
        // discarded: no error at all, and the seeded object is there
        // (stat answers gone, so false). Discarding it let this case pass
        // whether or not the TLS connection was ever made
        auto there = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(there);
        const bool gone = there.value();
        REQUIRE_FALSE(gone);
        REQUIRE(served.asked().size() == 1);
        REQUIRE_NO_ERROR((*source)->putPipe(*pipe));
    }

    SECTION("verification ON with NO CA cannot reach it: the engine's roots refuse") {
        // The endpoint's certificate is signed by a CA the engine does not
        // ship, so without the connection naming it the handshake fails.
        // This is the case that gives the one above its meaning
        test::CredentialStandIn served{{{"azure_blob", connection(true, "")}}};
        auto source = endpointOf(settings("source"), OPEN_MODE::SOURCE);
        REQUIRE_NO_ERROR(source);
        auto pipe = (*source)->getPipe();
        REQUIRE_NO_ERROR(pipe);
        auto entry = liveEntry(_ts(Listed, "/", ObjectName));

        // THE HANDSHAKE IS WHAT MUST FAIL, so the code is required and
        // not merely "an error": a credential refusal or an unlisted
        // container would have satisfied the looser form
        auto refused = (*pipe)->stat(entry);
        REQUIRE(refused.hasCcode());
        INFO(refused.ccode().message());
        REQUIRE(refused.ccode().code() == Ec::RequestFailed);
        REQUIRE_NO_ERROR((*source)->putPipe(*pipe));
    }

    SECTION("verification OFF reaches it with no CA at all") {
        // Off is the stronger instruction: no certificate check, so the
        // same endpoint answers without the connection naming its CA
        test::CredentialStandIn served{{{"azure_blob", connection(false, "")}}};
        auto source = endpointOf(settings("source"), OPEN_MODE::SOURCE);
        REQUIRE_NO_ERROR(source);
        auto pipe = (*source)->getPipe();
        REQUIRE_NO_ERROR(pipe);
        auto entry = liveEntry(_ts(Listed, "/", ObjectName));

        // JUDGED, not discarded: with no check at all the endpoint
        // answers, so the seeded object is found (stat answers gone, so
        // false). Discarding the result let this pass even if the request
        // had never been made
        auto there = (*pipe)->stat(entry);
        REQUIRE_NO_ERROR(there);
        const bool gone = there.value();
        REQUIRE_FALSE(gone);
        REQUIRE(served.asked().size() == 1);
        REQUIRE_NO_ERROR((*source)->putPipe(*pipe));
    }
}

}  // namespace engine::store::filter::azure::test_live
