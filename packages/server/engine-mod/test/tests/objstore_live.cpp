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
// The object store node against a REAL S3-compatible store, with its
// credential answered over the engine's own door.
//
// Every other case in objstore.cpp drives the node against a stand-in and
// reads what it sent. This file is the other side of that change: no proxy,
// the node asks the server for its connection with credentialFields, builds
// its own S3Client from the connection's own keys, and talks to a store that
// answers like S3. What it proves is the part no stand-in can - that the
// direct client, the SDK's own signing and the node's bucket restriction work
// against something that behaves like the real thing.
//
// S3-COMPATIBLE, not Amazon: the store is named for what it
// is. What a local store cannot show is said rather than faked - it does not
// check signatures, so a wrong secret proves nothing here (the converted
// suite's signature case covers the node's half, and the store's own 403 is
// what the refusal cases use).
//
// NO TLS CASE HERE, and the reason is the node's: on Windows this SDK build
// ships only the WinHTTP client, where caFile does nothing, so the node never
// applies a connection's CA. A TLS case on this platform would assert
// the Windows certificate store rather than anything this PR changed. The
// trust bundle itself is proved by azure-live, which can be handed one, and
// by the engine's own roots cases.
//
// OPT IN, because it needs a container engine:
//
//     docker run -d --name rr_moto -p 127.0.0.1:11001:5000 motoserver/moto
//     cd dist/server
//     ./engine.exe -I ../../nodes/test/live/seed_moto.py http://127.0.0.1:11001
//     RR_LIVE_OBJSTORE=http://127.0.0.1:11001 ./nodetest.exe "objstore-live*"
//
// With RR_LIVE_OBJSTORE unset every case here passes doing nothing, so the
// ordinary gate is unaffected. nodes/test/live/README.md has the rest.
//-----------------------------------------------------------------------------

#include "egress/credential_standin.hpp"

namespace engine::store::filter::objstore::test_live {

using namespace engine::store;
namespace test = engine::test;

namespace {

//: The credential type the node asks for (base.hpp's CredentialType)
constexpr const char *ConnectionType = "s3";

//: The bucket the node LISTS, and one it does not
constexpr const char *Listed = "alpha";
constexpr const char *Unlisted = "beta";

//: What the seeder wrote and the node reads
constexpr const char *ObjectName = "live/a.txt";
//: Where the NODE writes: its target's store path is this folder, and the
//: object keeps the source's own name under it once the common path is
//: stripped
constexpr const char *Copies = "copies";
constexpr const char *CopyName = "copies/live/a.txt";
constexpr const char *Body = "the direct client wrote this";

//: The keys the connection carries. Deliberately NOT shaped like Amazon's
//: own: the store under test checks no signature, nothing here is a secret,
//: and no line of this file should read like one to a scanner
const Text LiveAccessKeyId = "objstore-live-key-id";
const Text LiveSecretAccessKey = "objstore-live-secret";

//: The node and the control its credential record names
const Text LiveControl = "0123456789abcdef0123456789abcdef";
const Text LiveNode = "objstore_1";

//-------------------------------------------------------------------------
/// @details
///		The store under test, or empty when this run is not opted in
//-------------------------------------------------------------------------
Text liveEndpoint() {
    const auto *value = std::getenv("RR_LIVE_OBJSTORE");
    return value ? Text{value} : Text{};
}

//-------------------------------------------------------------------------
/// @details
///		One of the TLS harness's values, or empty when it is not set.
///		THE NAMES ARE THE HARNESS'S OWN: a test that invents them proves
///		nothing, so each is read as the harness exports it
///	@param[in]	name
///		The variable
//-------------------------------------------------------------------------
Text harness(const char *name) {
    const auto *value = std::getenv(name);
    return value ? Text{value} : Text{};
}

//-------------------------------------------------------------------------
/// @details
///		The CA the TLS harness's certificates were issued by, as PEM text
//-------------------------------------------------------------------------
Text harnessCertificate() {
    const auto path = harness("RR_LIVE_S3_CA");
    if (path.empty()) return {};
    auto text = file::fetchString(file::Path{path});
    return text ? _mv(*text) : Text{};
}

//-------------------------------------------------------------------------
/// @details
///		An entry the node can act on: a URL with the node's own scheme,
///		not a name alone. A target's open MAPS this url to the object it
///		writes and then reads a path back out of it, so an entry built
///		from a bare name fails on the url before anything reaches the
///		store
///	@param[in]	path
///		The bucket and key
//-------------------------------------------------------------------------
Entry liveEntry(TextView path) {
    Url url;
    if (auto ccode =
            Url::toUrl("objstore"_itv, engine::store::Path{path}, url))
        throw ccode;
    Entry entry(url);
    entry.objectId("obj1");
    entry.version(1);
    return entry;
}

//-------------------------------------------------------------------------
/// @details
///		The connection as the server would serve it: everything the node
///		builds its client from, and nothing of the proxy's. The region is
///		fixed so the signature names one store's region rather than
///		whatever the machine running this would default to
//-------------------------------------------------------------------------
json::Value connection() {
    json::Value fields = json::ValueType::objectValue;
    fields["endpoint"] = liveEndpoint();
    fields["region"] = "us-east-1";
    fields["accessKeyId"] = LiveAccessKeyId;
    fields["secretAccessKey"] = LiveSecretAccessKey;
    return fields;
}

//-------------------------------------------------------------------------
/// @details
///		The node's service config for a run: the ONE bucket it lists and
///		the credential record naming the node. No proxy URL, no label and
///		no token: there is no proxy, and the node reads only the node
///		name out of this record now
///	@param[in]	mode
///		"source" or "target"
//-------------------------------------------------------------------------
json::Value settings(TextView mode) {
    json::Value node = json::ValueType::objectValue;
    node["type"] = "objstore";
    node["name"] = "S3";
    node["mode"] = Text{mode};
    node["parameters"] = json::ValueType::objectValue;
    node["buckets"].append(Listed);
    node["credential"]["control"] = _ts("=control/", LiveControl);
    node["credential"]["node"] = LiveNode;
    return node;
}

//-------------------------------------------------------------------------
/// @details
///		A source or target endpoint for the config, as a run builds one
///	@param[in]	node
///		The service config
///	@param[in]	mode
///		Which endpoint to open
//-------------------------------------------------------------------------
ErrorOr<ServiceEndpoint> endpointOf(json::Value node, OPEN_MODE mode) {
    if (mode == OPEN_MODE::SOURCE && !node.isMember("include"))
        node["include"].append(_ts(Listed, "/live/*"));

    // A TARGET NAMES THE BUCKET IT WRITES INTO, in its store path: without
    // one the node has no bucket to build an object URL from. It writes
    // under a folder of its own, so the copy never lands on the seeded
    // object
    if (mode == OPEN_MODE::TARGET && !node["parameters"].isMember("storePath"))
        node["parameters"]["storePath"] = _ts(Listed, "/", Copies);

    json::Value job;
    job["taskId"] = "5de21787-1b81-44da-a5e5-eb64e9a49830";
    job["nodeId"] = "fa880af7-0299-471a-aa92-dca1062f1f7d";
    job["config"]["service"] = node;

    // WHAT THE TARGET STRIPS off a source path before appending it to its
    // store path, which a real run computes across its sources. Without it
    // the source's own bucket would be repeated inside the written name
    if (mode == OPEN_MODE::TARGET) job["config"]["commonTargetPath"] = Listed;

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
// THE OPERATIONS: read, write, list, stat, delete, each against the store
//-------------------------------------------------------------------------
TEST_CASE("objstore-live: the direct client reads, writes, lists and deletes") {
    if (liveEndpoint().empty())
        SKIP("RR_LIVE_OBJSTORE is not set: this case needs a real store, "
             "and a pass without one would mean nothing");

    test::CredentialStandIn served{{{ConnectionType, connection()}}};

    SECTION("the node reads a seeded object, writes it, lists and deletes") {
        auto source = endpointOf(settings("source"), OPEN_MODE::SOURCE);
        REQUIRE_NO_ERROR(source);
        auto target = endpointOf(settings("target"), OPEN_MODE::TARGET);
        REQUIRE_NO_ERROR(target);

        auto sourcePipe = (*source)->getPipe();
        REQUIRE_NO_ERROR(sourcePipe);
        auto targetPipe = (*target)->getPipe();
        REQUIRE_NO_ERROR(targetPipe);

        // READ THE SEEDED OBJECT and write it into the target, which maps
        // the source's own path under its store path: the entry is the
        // SOURCE's, and where it lands is the target's decision
        auto entry = liveEntry(_ts(Listed, "/", ObjectName));
        entry.size(std::strlen(Body));
        REQUIRE_NO_ERROR((*targetPipe)->open(entry));
        REQUIRE_NO_ERROR((*sourcePipe)->renderObject(*targetPipe, entry));
        REQUIRE_NO_ERROR((*targetPipe)->close());

        // The credential was asked for over the real door, naming this node
        REQUIRE_FALSE(served.asked().empty());
        REQUIRE(served.asked()[0].type == ConnectionType);
        REQUIRE(served.asked()[0].node == LiveNode);

        // WHETHER A BINDING RODE WITH IT, reported rather than asserted: a
        // client built in beginEndpoint is the control's own work, and this
        // harness opens its endpoints directly rather than through a task,
        // so what it sees is evidence about this path only
        WARN("beginEndpoint's credential request carried a binding: "
             << (served.asked()[0].hasBinding ? "yes" : "no"));

        // LIST what is there now, at the store
        std::vector<Text> found;
        engine::store::Path path{_ts(Listed, "/live")};
        REQUIRE_NO_ERROR(
            (*source)->scanObjects(path, [&](Entry &seen) -> Error {
                if (!seen.isContainer()) found.push_back(seen.name());
                return {};
            }));
        REQUIRE_FALSE(found.empty());

        // STAT the copy the node wrote, where its own mapping put it, then
        // DELETE it. The node's stat answers GONE, not exists: true is the
        // store's own 404 for the key and false is "it is there"
        auto written = liveEntry(_ts(Listed, "/", CopyName));
        auto there = (*sourcePipe)->stat(written);
        REQUIRE_NO_ERROR(there);
        const bool gone = there.value();
        REQUIRE_FALSE(gone);
        REQUIRE_NO_ERROR((*sourcePipe)->removeObject(written));

        REQUIRE_NO_ERROR((*target)->putPipe(*targetPipe));
        REQUIRE_NO_ERROR((*source)->putPipe(*sourcePipe));
    }
}

//-------------------------------------------------------------------------
// THE RESTRICTION: a bucket that EXISTS and is not listed
//-------------------------------------------------------------------------
TEST_CASE("objstore-live: a bucket the node does not list never leaves") {
    if (liveEndpoint().empty())
        SKIP("RR_LIVE_OBJSTORE is not set: this case needs a real store, "
             "and a pass without one would mean nothing");

    // beta EXISTS in the store - the seeder makes it - so this is not the
    // store saying no. The node refuses it before any request leaves, which
    // is the restriction the proxy used to enforce and the node still does
    // on the paths that produce entries: the SCAN refuses an unlisted
    // bucket, a target's store path is checked against buckets when the
    // config is read, and every include path is too. A stat is NOT one of
    // those paths - it acts on the entry it is handed, and the bucket in
    // that entry came from one of the restricted paths
    test::CredentialStandIn served{{{ConnectionType, connection()}}};

    auto source = endpointOf(settings("source"), OPEN_MODE::SOURCE);
    REQUIRE_NO_ERROR(source);
    auto pipe = (*source)->getPipe();
    REQUIRE_NO_ERROR(pipe);

    // THE SCAN is where the node refuses it, and it refuses before any
    // request leaves. Measured, at the store's own access log: a scan of
    // the unlisted bucket puts no line in it, and the listed one does
    engine::store::Path unlisted{_ts(Unlisted, "/live")};
    const auto refused = (*source)->scanObjects(
        unlisted, [](Entry &) -> Error { return {}; });
    REQUIRE(refused);
    INFO(refused.message());
    REQUIRE(refused.message().find(Unlisted) != Text::npos);
    REQUIRE(refused.message().find("buckets") != Text::npos);

    // The listed bucket, on the same endpoint, is scanned: the refusal is
    // about the bucket and not about the store being unreachable
    size_t seen = 0;
    engine::store::Path listed{_ts(Listed, "/live")};
    REQUIRE_NO_ERROR((*source)->scanObjects(listed, [&](Entry &) -> Error {
        ++seen;
        return {};
    }));
    REQUIRE(seen > 0);

    REQUIRE_NO_ERROR((*source)->putPipe(*pipe));
}

//-------------------------------------------------------------------------
// THE CONNECTION'S OWN CA, over TLS: the one claim no other case reaches
//-------------------------------------------------------------------------
TEST_CASE("objstore-live: the connection's TLS settings decide what is "
          "trusted") {
    // WHY THIS CASE EXISTS, and why it is the only one of its kind here.
    // A connection may name its own CA, trusted BESIDE the engine's roots,
    // and the node applies it by pointing the SDK's caFile at a bundle it
    // writes. Nothing else proves that for THIS node: the other two
    // objstore live cases run against a plain-HTTP store, and the azure
    // cases prove the bundle only for the Azure SDK.
    //
    // ON WINDOWS IT CANNOT BE PROVED AT ALL: this SDK build ships only the
    // WinHTTP client, which verifies against the Windows certificate store
    // and ignores caFile, so the node deliberately does not apply the
    // field there. The case SKIPS rather than passing while proving
    // nothing - a hosted or on-premises engine is Linux, and a
    // private-CA S3-compatible store is exactly the on-premises case.
    //
    // IT HAS NOT RUN ANYWHERE YET as this is written: it is written to
    // compile on both platforms and to skip on this one. Its first real
    // run is on the Linux harness, and what it finds there is a finding
    // about the node, not about the test, unless the test is what is
    // wrong.
#if ROCKETRIDE_PLAT_WIN
    const bool windows = true;
#else
    const bool windows = false;
#endif
    if (windows)
        SKIP("this SDK build's S3 client verifies against the Windows "
             "certificate store and ignores a connection's CA file, so the "
             "node does not apply the field here: the case proves nothing "
             "on Windows and runs on Linux");

    const auto endpoint = harness("RR_LIVE_S3");
    if (endpoint.empty())
        SKIP("RR_LIVE_S3 is not set: this case needs the TLS harness's own "
             "store, and a pass without it would mean nothing");
    const auto certificate = harnessCertificate();
    REQUIRE_FALSE(certificate.empty());
    const auto key = harness("RR_LIVE_S3_KEY");
    const auto secret = harness("RR_LIVE_S3_SECRET");
    REQUIRE_FALSE(key.empty());
    REQUIRE_FALSE(secret.empty());

    //-----------------------------------------------------------------
    /// The connection as the server serves it, over the harness's TLS
    /// endpoint: its keys, and the CA and switch under test
    //-----------------------------------------------------------------
    const auto tlsConnection = [&](TextView where, TextView ca, bool verify) {
        json::Value fields = json::ValueType::objectValue;
        fields["endpoint"] = Text{where};
        fields["region"] = "us-east-1";
        fields["accessKeyId"] = key;
        fields["secretAccessKey"] = secret;
        fields["verifyCertificate"] = verify;
        if (!ca.empty()) fields["caCertificate"] = Text{ca};
        return fields;
    };

    // What the node is asked to do each time: read the seeded object, by
    // the path the plain-HTTP cases use. The ANSWER is what differs
    const auto read = [&](json::Value fields) {
        test::CredentialStandIn served{{{ConnectionType, _mv(fields)}}};
        auto source = endpointOf(settings("source"), OPEN_MODE::SOURCE);
        if (source.hasCcode()) return source.ccode();
        auto pipe = (*source)->getPipe();
        if (pipe.hasCcode()) return pipe.ccode();

        auto entry = liveEntry(_ts(Listed, "/", ObjectName));
        auto there = (*pipe)->stat(entry);
        if (there.hasCcode()) return there.ccode();

        // Served, and the object is where the seeder put it: stat answers
        // GONE, so false is "it is there"
        REQUIRE_FALSE(there.value());
        return Error{};
    };

    SECTION("the connection's CA, verification on: the store is reached") {
        // THE PROOF that caFile is applied: the engine's roots alone do
        // not know this issuer, and the handshake succeeds only because
        // the connection's certificate was added beside them
        REQUIRE_NO_ERROR(read(tlsConnection(endpoint, certificate, true)));
    }

    SECTION("no CA, verification on: refused, and the field is named") {
        const auto refused = read(tlsConnection(endpoint, "", true));
        REQUIRE(refused);
        INFO(refused.message());
        REQUIRE(refused.code() == Ec::RequestFailed);
        REQUIRE(refused.message().find("could not be reached") != Text::npos);
        REQUIRE(refused.message().find("private CA") != Text::npos);
    }

    SECTION("verification off, no CA: the store is reached") {
        // Off is the stronger instruction: no certificate check at all, so
        // the same endpoint answers without the connection naming its CA
        REQUIRE_NO_ERROR(read(tlsConnection(endpoint, "", false)));
    }

    SECTION("an expired certificate is refused, CA or no CA") {
        const auto expired = harness("RR_LIVE_S3_EXPIRED");
        if (expired.empty())
            SKIP("RR_LIVE_S3_EXPIRED is not set: without that endpoint "
                 "there is nothing to refuse");

        // The CA that issued it IS trusted, and the certificate is still
        // refused: the dates are checked too
        const auto refused = read(tlsConnection(expired, certificate, true));
        REQUIRE(refused);
        INFO(refused.message());
        REQUIRE(refused.code() == Ec::RequestFailed);

        // THE CONTROL, in the same section, because a transport failure
        // reads the same whether the certificate was refused or the port
        // was dead: the SAME endpoint with verification OFF is REACHED.
        // The SDK's certificate-error text is not available portably
        // here - what comes back is "could not be reached" either way -
        // so this pair is what tells them apart.
        //
        // REACHED, not "reads the seeded object": what the store answers
        // is its own business and the harness's. Its broken-TLS endpoints
        // are separate instances with their own state and no bucket of
        // ours, so the answer there is "no such bucket" - which IS an
        // answer, over TLS, from the store. A dead port cannot give one:
        // it gives the reachability failure above. So the control rules
        // out that class rather than requiring a successful read
        const auto reached = read(tlsConnection(expired, "", false));
        INFO(reached.message());
        REQUIRE(reached.code() != Ec::RequestFailed);
        REQUIRE(reached.message().find("could not be reached") ==
                Text::npos);
    }

    SECTION("a certificate naming another host is refused") {
        const auto wrong = harness("RR_LIVE_S3_WRONGHOST");
        if (wrong.empty())
            SKIP("RR_LIVE_S3_WRONGHOST is not set: without that endpoint "
                 "there is nothing to refuse");

        // Again the issuer is trusted: what fails is the NAME, which is
        // the check a connection's CA must not be able to turn off
        const auto refused = read(tlsConnection(wrong, certificate, true));
        REQUIRE(refused);
        INFO(refused.message());
        REQUIRE(refused.code() == Ec::RequestFailed);

        // THE SAME CONTROL, read the same way: with verification off the
        // store ANSWERS, so the refusal above was the certificate's name
        // and not a dead port. Any answer will do, "no such bucket"
        // included; what may not happen is the reachability failure
        const auto reached = read(tlsConnection(wrong, "", false));
        INFO(reached.message());
        REQUIRE(reached.code() != Ec::RequestFailed);
        REQUIRE(reached.message().find("could not be reached") ==
                Text::npos);
    }
}

}  // namespace engine::store::filter::objstore::test_live
