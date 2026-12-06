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

#include "test.h"

using namespace engine::store::pipeline;

//-----------------------------------------------------------------------------
// Publish-time encryption is keyed by the leaf PATH the service definition
// registers and walks the component config itself as the root of the stored
// tree (plan section 5.6.2): a root secret (a fixture's "apikey") sits
// directly under config, a branch secret (the other fixture's "cloud.apikey",
// flagged secret and referenced only in the cloud branch) under its branch
// block. A secret under the UNSELECTED branch block is kept in the file, so
// it is a stored secret and is lifted too.
//
// Both secrets are fixture services', seen by this test's calls only: the
// shipped nodes that held one (chroma and weaviate under a branch, tool_deepl
// at the root) move their keys to a connection as they convert (R121, R290),
// after which no shipped node is left holding the secret to lift
//-----------------------------------------------------------------------------
namespace {
const auto BRANCH_SECRET_SERVICES = R"([{
    "title": "fixture_branch_secret",
    "protocol": "fixture_branch_secret://",
    "path": "nodes.fixture_branch_secret",
    "prefix": "fixture_branch_secret",
    "register": "filter", "node": "python", "classType": ["text"],
    "capabilities": [], "lanes": {"text": ["text"]},
    "icon": "data:image/svg+xml;base64,PHN2Zy8+",
    "propertyDefinitions": {
        "fixture_branch_secret.cloud.host": { "type": "string", "title": "Host" },
        "fixture_branch_secret.local.host": { "type": "string", "title": "Host", "default": "localhost" },
        "fixture_branch_secret.apikey": { "type": "string", "title": "API key", "secret": true }
    },
    "properties": [
        {
            "name": "profile",
            "title": "Host type",
            "type": "string",
            "default": "local",
            "enum": {
                "local": { "title": "Local", "properties": ["fixture_branch_secret.local.host"] },
                "cloud": {
                    "title": "Cloud",
                    "properties": ["fixture_branch_secret.cloud.host", "fixture_branch_secret.apikey"]
                }
            }
        }
    ]
}, {
    "title": "fixture_root_secret",
    "protocol": "fixture_root_secret://",
    "path": "nodes.fixture_root_secret",
    "prefix": "fixture_root_secret",
    "register": "filter", "node": "python", "classType": ["text"],
    "capabilities": [], "lanes": {"text": ["text"]},
    "icon": "data:image/svg+xml;base64,PHN2Zy8+",
    "propertyDefinitions": {
        "fixture_root_secret.apikey": { "type": "string", "title": "API key", "secret": true },
        "fixture_root_secret.targetLang": { "type": "string", "title": "Target language" },
        "fixture_root_secret.vars": { "type": "string", "title": "Variables", "secret": true }
    },
    "properties": ["fixture_root_secret.apikey", "fixture_root_secret.targetLang", "fixture_root_secret.vars"]
}])"_json;

const auto SECURE_PIPELINE = R"({
    "pipeline": {
        "source": "branch_1",
        "version": 1,
        "components": [
            {
                "id": "branch_1",
                "provider": "fixture_branch_secret",
                "config": {
                    "profile": "cloud",
                    "cloud": { "host": "cloud.example.com", "apikey": "k-cloud" },
                    "local": { "host": "localhost" }
                }
            },
            {
                "id": "branch_2",
                "provider": "fixture_branch_secret",
                "config": {
                    "profile": "local",
                    "local": { "host": "localhost" },
                    "cloud": { "host": "cloud.example.com", "apikey": "k-unsel" }
                }
            },
            {
                "id": "root_1",
                "provider": "fixture_root_secret",
                "config": { "apikey": "k-root", "targetLang": "DE" }
            }
        ]
    }
})"_json;
}  // namespace

TEST_CASE("PipelineConfig::secureParameters") {
    // The fixture service, for this test's calls; both nodes must be loaded
    // for the registrations to exist
    auto scope = IServices::withCustomServices(BRANCH_SECRET_SERVICES);
    REQUIRE_NO_ERROR(scope);
    REQUIRE_NO_ERROR(IServices::getServiceDefinition("fixture_branch_secret"));
    REQUIRE_NO_ERROR(IServices::getServiceDefinition("fixture_root_secret"));

    PipelineConfig config(SECURE_PIPELINE);

    REQUIRE_NO_ERROR(config.encrypt());

    auto &branch = config.components()[0]["config"];
    auto &unselected = config.components()[1]["config"];
    auto &root = config.components()[2]["config"];

    SECTION("a branch secret is lifted from its nested position") {
        REQUIRE_FALSE(branch["cloud"].isMember("apikey"));
        REQUIRE(branch["cloud"]["host"] == "cloud.example.com");
        REQUIRE(branch["local"]["host"] == "localhost");
        REQUIRE(branch["secureParameters"]["secure"].size() == 1u);
        REQUIRE(branch["secureParameters"]["secure"][0] == "cloud.apikey");
        REQUIRE(branch["secureParameters"]["token"].isString());
    }

    SECTION("a secret under the unselected branch block is lifted too") {
        REQUIRE(unselected["profile"] == "local");
        REQUIRE_FALSE(unselected["cloud"].isMember("apikey"));
        REQUIRE(unselected["secureParameters"]["secure"][0] == "cloud.apikey");
    }

    SECTION("a root secret is lifted from directly under config") {
        REQUIRE_FALSE(root.isMember("apikey"));
        REQUIRE(root["targetLang"] == "DE");
        REQUIRE(root["secureParameters"]["secure"][0] == "apikey");
    }

    SECTION("no plaintext secret remains anywhere in the tree") {
        Text text = config.root().stringify();
        REQUIRE_FALSE(text.contains("k-cloud"));
        REQUIRE_FALSE(text.contains("k-unsel"));
        REQUIRE_FALSE(text.contains("k-root"));
    }

    SECTION("the encrypted tree passes structural validation") {
        REQUIRE_NO_ERROR(config.validate());
    }

    SECTION("decrypt restores every secret at its position") {
        REQUIRE_NO_ERROR(config.decrypt());
        REQUIRE(branch["cloud"]["apikey"] == "k-cloud");
        REQUIRE(unselected["cloud"]["apikey"] == "k-unsel");
        REQUIRE(root["apikey"] == "k-root");
    }

    SECTION("decrypt does not overwrite an updated value unless asked") {
        branch["cloud"]["apikey"] = "rotated";
        REQUIRE_NO_ERROR(config.decrypt());
        REQUIRE(branch["cloud"]["apikey"] == "rotated");
        REQUIRE_NO_ERROR(config.decrypt(true));
        REQUIRE(branch["cloud"]["apikey"] == "k-cloud");
    }

    SECTION("a malformed secure section is a validation error at the root") {
        branch["secureParameters"].removeMember("token");
        REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                      "Component branch_1 config: 'secureParameters' must "
                      "have a 'token' string");
    }
}

//-----------------------------------------------------------------------------
// The validate round trip (validate -> decrypt -> encrypt) is what the
// rrext_validate command returns to the editor: the response must carry no
// plaintext secret, and the stored form it returns decrypts back
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::validateRoundTrip") {
    auto scope = IServices::withCustomServices(BRANCH_SECRET_SERVICES);
    REQUIRE_NO_ERROR(scope);
    REQUIRE_NO_ERROR(IServices::getServiceDefinition("fixture_branch_secret"));
    REQUIRE_NO_ERROR(IServices::getServiceDefinition("fixture_root_secret"));

    auto response = validatePipelineOrComponent(SECURE_PIPELINE);
    REQUIRE_NO_ERROR(response);
    REQUIRE_FALSE(response->isMember("errors"));

    SECTION("the response carries no plaintext secret") {
        Text text = response->stringify();
        REQUIRE_FALSE(text.contains("k-cloud"));
        REQUIRE_FALSE(text.contains("k-unsel"));
        REQUIRE_FALSE(text.contains("k-root"));

        const auto &components = (*response)["pipeline"]["components"];
        REQUIRE(components[0]["config"]["secureParameters"]["secure"][0] ==
                "cloud.apikey");
        REQUIRE(components[1]["config"]["secureParameters"]["secure"][0] ==
                "cloud.apikey");
        REQUIRE(components[2]["config"]["secureParameters"]["secure"][0] ==
                "apikey");
    }

    SECTION("an already encrypted pipeline round-trips unchanged in shape") {
        auto again = validatePipelineOrComponent(*response);
        REQUIRE_NO_ERROR(again);
        REQUIRE_FALSE(again->isMember("errors"));
        REQUIRE_FALSE(again->stringify().contains("k-cloud"));

        PipelineConfig config(*again);
        REQUIRE_NO_ERROR(config.decrypt());
        REQUIRE(config.components()[0]["config"]["cloud"]["apikey"] ==
                "k-cloud");
        REQUIRE(config.components()[1]["config"]["cloud"]["apikey"] ==
                "k-unsel");
        REQUIRE(config.components()[2]["config"]["apikey"] == "k-root");
    }
}

namespace {
// Resolve a one-component pipeline whose secure token (base64) is `tokenB64`,
// lifting the names already in `root`'s secure array; returns the resolved
// component config. Shared by the no-expansion cases below.
json::Value resolveSecureToken(json::Value root, const Text &tokenB64) {
    root["pipeline"]["components"][0]["config"]["secureParameters"]["token"] =
        tokenB64;
    PipelineConfig config(_mv(root));
    REQUIRE_NO_ERROR(config.resolveSecureParameters());
    return config.components()[0]["config"];
}

// Sets an env var for the life of the scope, then restores it (so a failed
// REQUIRE still restores, unlike a plain pair of setEnv calls).
struct EnvScope {
    Text key;
    Text saved;
    EnvScope(TextView k, TextView v) noexcept : key(k), saved(plat::env(k)) {
        plat::setEnv(k, v);
    }
    ~EnvScope() { plat::setEnv(key, saved); }
};

// A one-component pipeline with a secure section lifting the given names; its
// token is filled in per case. The provider is the root-secret fixture, which
// declares both names secret: a decrypt restores only a declared name (F26)
const auto SECURE_APIKEY = R"({"pipeline":{"version":1,"components":[{"id":"c1",
    "provider":"fixture_root_secret","config":{"secureParameters":{
    "secure":["apikey"],"token":""}}}]}})"_json;
const auto SECURE_VARS = R"({"pipeline":{"version":1,"components":[{"id":"c1",
    "provider":"fixture_root_secret","config":{"secureParameters":{
    "secure":["vars"],"token":""}}}]}})"_json;

// A stored block sealing a declared key and one the node no longer declares
// (its key moved to a connection, or the setting dropped), as a pipe saved
// before the node's conversion holds it
const auto DROPPED_PLAINTEXT =
    R"({"apikey":"k-declared","old_key":"k-dropped-PLAINTEXT"})"_tv;

// The base64 token of `plaintext`, in the original format
Text sealed(TextView plaintext) {
    auto token = crypto::paramTokenEncrypt(plaintext, {});
    REQUIRE_NO_ERROR(token);
    return crypto::base64Encode(InputData{*token});
}

// One fixture_root_secret component whose block lists `apikey` and `old_key`
json::Value droppedComponent(TextView provider = "fixture_root_secret") {
    json::Value component = R"({"id":"c1","config":{"targetLang":"DE",
        "secureParameters":{"secure":["apikey","old_key"],"token":""}}})"_json;
    component["provider"] = Text{provider};
    component["config"]["secureParameters"]["token"] =
        sealed(DROPPED_PLAINTEXT);
    return component;
}
}  // namespace

//-----------------------------------------------------------------------------
// F26: a decrypt puts back only the names the node still declares secret. The
// encrypt lifts only declared names, so a listed name the node had dropped,
// once restored, came back from validate in plain text (and failed the start
// as an unknown key). The converter drops such a name at the doors (#3761);
// these are the paths it cannot reach: a single component validated alone, a
// pipe whose conversion was refused, and the launch's resolve
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::onlyDeclaredNamesRestored") {
    auto scope = IServices::withCustomServices(BRANCH_SECRET_SERVICES);
    REQUIRE_NO_ERROR(scope);
    REQUIRE_NO_ERROR(IServices::getServiceDefinition("fixture_root_secret"));

    SECTION("decrypt restores the declared name and never the dropped one") {
        auto component = droppedComponent();
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
        const auto &config = component["config"];
        REQUIRE(config["apikey"] == "k-declared");
        REQUIRE_FALSE(config.isMember("old_key"));
        REQUIRE_FALSE(config.stringify().contains("k-dropped-PLAINTEXT"));
    }

    SECTION("the launch's resolve carries no dropped name") {
        json::Value root =
            R"({"pipeline":{"source":"c1","version":1,"components":[]}})"_json;
        root["pipeline"]["components"].append(droppedComponent());
        PipelineConfig config(_mv(root));
        REQUIRE_NO_ERROR(config.resolveSecureParameters());
        const auto &resolved = config.components()[0]["config"];
        REQUIRE(resolved["apikey"] == "k-declared");
        REQUIRE_FALSE(resolved.isMember("old_key"));
        REQUIRE_FALSE(resolved.isMember("secureParameters"));
    }

    SECTION("a single component validated alone never echoes the dropped key") {
        json::Value root(json::objectValue);
        root["component"] = droppedComponent();
        auto response = validatePipelineOrComponent(_mv(root));
        REQUIRE_NO_ERROR(response);
        Text text = response->stringify();
        REQUIRE_FALSE(text.contains("k-dropped-PLAINTEXT"));
        REQUIRE_FALSE(text.contains("k-declared"));
        REQUIRE_FALSE((*response)["component"]["config"].isMember("old_key"));
    }

    SECTION("a pipeline validated unconverted never echoes the dropped key") {
        json::Value root =
            R"({"pipeline":{"source":"c1","version":1,"components":[]}})"_json;
        root["pipeline"]["components"].append(droppedComponent());
        auto response = validatePipelineOrComponent(_mv(root));
        REQUIRE_NO_ERROR(response);
        Text text = response->stringify();
        REQUIRE_FALSE(text.contains("k-dropped-PLAINTEXT"));
        REQUIRE_FALSE(text.contains("k-declared"));
        const auto &config =
            (*response)["pipeline"]["components"][0]["config"];
        REQUIRE_FALSE(config.isMember("old_key"));
        // The declared key is sealed again; the dropped one is not listed
        REQUIRE(config["secureParameters"]["secure"].size() == 1);
        REQUIRE(config["secureParameters"]["secure"][0] == "apikey");
    }

    SECTION("a type the engine does not know restores nothing") {
        auto component = droppedComponent("no_such_provider");
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
        REQUIRE_FALSE(component["config"].isMember("apikey"));
        REQUIRE_FALSE(component["config"].isMember("old_key"));
    }
}

namespace {
// A node whose declarations and a saved pipe's listed names disagree about
// where the object boundary sits, in the three shapes a conversion leaves
// behind (#3764, and #3761's no-longer-secret setting):
//   auth       - once one secret object leaf, now a group: auth.user is
//                declared secret and auth.password is dropped
//   creds      - a declared secret OBJECT leaf, which takes any member: a
//                pipe may list a member of it by path
//   oldsecret  - still declared, no longer marked secret: the value is
//                still needed, so it must come back (#3761)
const auto SHAPE_SECRET_SERVICES = R"([{
    "title": "fixture_shape_secret",
    "protocol": "fixture_shape_secret://",
    "path": "nodes.fixture_shape_secret",
    "prefix": "fixture_shape_secret",
    "register": "filter", "node": "python", "classType": ["text"],
    "capabilities": [], "lanes": {"text": ["text"]},
    "icon": "data:image/svg+xml;base64,PHN2Zy8+",
    "propertyDefinitions": {
        "fixture_shape_secret.user": { "type": "string", "title": "User", "secret": true },
        "fixture_shape_secret.creds": { "type": "object", "title": "Credentials", "secret": true },
        "fixture_shape_secret.oldsecret": { "type": "string", "title": "Former secret" },
        "fixture_shape_secret.host": { "type": "string", "title": "Host" }
    },
    "properties": [
        "fixture_shape_secret.creds",
        "fixture_shape_secret.oldsecret",
        "fixture_shape_secret.host",
        {
            "name": "mode",
            "type": "string",
            "title": "Mode",
            "default": "auth",
            "enum": {
                "auth": { "title": "Auth", "properties": ["fixture_shape_secret.user"] },
                "none": { "title": "None", "properties": [] }
            }
        }
    ],
    "legacy": { "dropped": ["auth.password"] }
}])"_json;

// The sealed block of a pipe saved before those declarations changed: the
// container by its own name (holding a kept and a dropped member), a member
// of the declared object leaf by path, and the setting that is no longer
// marked secret
const auto SHAPE_PLAINTEXT =
    R"({"auth":{"user":"u-declared","password":"p-dropped-PLAINTEXT"},
        "creds.password":"p-creds","oldsecret":"v-still-needed"})"_tv;

// One fixture_shape_secret component listing exactly `names`. The token
// holds all three values whatever is listed, as a saved pipe's does; each
// case lists one shape so it meets that shape's own outcome
json::Value shapeComponent(json::Value names) {
    json::Value component = R"({"id":"c1","provider":"fixture_shape_secret",
        "config":{"host":"h.example.com","secureParameters":{"token":""}}})"_json;
    component["config"]["secureParameters"]["secure"] = _mv(names);
    component["config"]["secureParameters"]["token"] = sealed(SHAPE_PLAINTEXT);
    return component;
}
}  // namespace

//-----------------------------------------------------------------------------
// A listed name whose shape no longer matches the node's declarations must
// follow the DECLARATION, and must never vanish in silence: the next save
// rebuilds the block from the config alone (encryptSection lifts only
// declared secrets it can find there and then replaces the block), so a value
// the decrypt does not put back is erased by that save, with the token the
// only copy that held it.
//
// These cases pin the intended end state for the three shapes. They are
// written before the engine implements them, so a failure here reports what
// the decrypt does today
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::shapeMismatch") {
    auto scope = IServices::withCustomServices(SHAPE_SECRET_SERVICES);
    REQUIRE_NO_ERROR(scope);
    REQUIRE_NO_ERROR(IServices::getServiceDefinition("fixture_shape_secret"));

    SECTION("a listed container the node now declares members of is refused") {
        auto component = shapeComponent(R"(["auth"])"_json);
        auto ccode = PipelineConfig::decryptComponent(component);
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "now declares members of");

        // The refusal names the declared member it found, and says what to
        // do. It must never tell a user merely to save: encryptSection
        // rebuilds the block from the config alone, so a save without the
        // value drops the token that still holds it
        REQUIRE(ccode.message().contains("auth.user"));
        REQUIRE(ccode.message().contains("Enter the value again"));

        // Nothing of the sealed block reached the config
        REQUIRE_FALSE(
            component["config"].stringify().contains("p-dropped-PLAINTEXT"));
        REQUIRE_FALSE(component["config"].isMember("auth"));
    }

    SECTION("a listed member of a declared object leaf is refused") {
        auto component = shapeComponent(R"(["creds.password"])"_json);
        auto ccode = PipelineConfig::decryptComponent(component);
        REQUIRE_ERROR(ccode, Ec::InvalidParam,
                      "now declares as part of one setting");
        REQUIRE(ccode.message().contains("creds"));
        REQUIRE(ccode.message().contains("Enter the value again"));
    }

    SECTION("a listed name the node declares but no longer marks secret is restored") {
        auto component = shapeComponent(R"(["oldsecret"])"_json);
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
        REQUIRE(component["config"]["oldsecret"] == "v-still-needed");
    }

    SECTION("a listed name the node does not declare at all is still dropped in silence") {
        // A dropped key is not an error: the conversion took it away on
        // purpose, and nothing reads it any more (F26's own case)
        auto component = shapeComponent(R"(["auth.password"])"_json);
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
        REQUIRE_FALSE(
            component["config"].stringify().contains("p-dropped-PLAINTEXT"));
    }
}

namespace {
// A selector over a leaf: the selector's path, the branch the leaf needs, the
// branch an absent selector stands for, and the branch block's path prefix
struct SweepStep {
    Text selector;
    Text branch;
    Text fallback;
    Text block;
};

// A leaf of a resolved schema: the selectors over it, and its type
struct SweepLeaf {
    std::vector<SweepStep> steps;
    Text type;
};

// A loaded node with a secret path: its secret paths as the engine registers
// them, and every leaf of its resolved schema
struct SweepService {
    Text type;
    IServices::ServiceDefinitionPtr def = nullptr;
    std::vector<Text> secrets;
    std::map<Text, SweepLeaf> leaves;
};

// Walks a resolved schema level, recording each leaf with the selectors over
// it. A branch block sits beside its selector; a leaf listed in every branch
// is hoisted to the selector's level and appears in each branch with that
// path, so a branch counts only for a leaf inside its block
void sweepLeaves(const json::Value &properties, std::vector<SweepStep> &chain,
                 std::map<Text, SweepLeaf> &leaves) {
    if (!properties.isArray()) return;
    for (const auto &field : properties) {
        if (!field.isObject()) continue;
        Text path =
            field["path"].isString() ? field["path"].asString() : Text{};
        if (path && !leaves.count(path)) {
            SweepLeaf leaf;
            leaf.type =
                field["type"].isString() ? field["type"].asString() : Text{};
            for (const auto &step : chain)
                if (path.startsWith(step.block)) leaf.steps.push_back(step);
            leaves[path] = _mv(leaf);
        }

        if (field["properties"].isArray() && !field.isMember("enum")) {
            sweepLeaves(field["properties"], chain, leaves);
            continue;
        }

        const auto &branches = field["enum"];
        if (!branches.isObject() || !path) continue;
        auto dot = path.find_last_of('.');
        Text parent = dot == Text::npos ? Text{} : path.substr(0, dot + 1);
        Text fallback =
            field["default"].isString() ? field["default"].asString() : Text{};
        for (const auto &branch : branches.getMemberNames()) {
            chain.push_back(
                {path, Text{branch}, fallback, _ts(parent, Text{branch}, ".")});
            sweepLeaves(branches[branch]["properties"], chain, leaves);
            chain.pop_back();
        }
    }
}

// Every loaded node that registers a secret path, from the logical types the
// engine lists (getServiceSchemas) and each one's own definition
std::vector<SweepService> secretServices() {
    std::vector<SweepService> services;
    auto schemas = IServices::getServiceSchemas(true);
    REQUIRE_NO_ERROR(schemas);

    // getServiceSchemas answers an ENVELOPE: ["services"] holds the per-type
    // map and ["version"] the contract version (services.cpp:6215-6220). The
    // service types are the members of ["services"], never of the answer
    // itself -- iterating the answer yields "services" and "version", and the
    // first of those fails the definition lookup before a single service is
    // swept, so the sweep tested nothing at all
    const auto &byType = (*schemas)["services"];
    REQUIRE(byType.isObject());
    for (const auto &type : byType.getMemberNames()) {
        auto def = IServices::getServiceDefinition(Text{type});
        REQUIRE_NO_ERROR(def);

        SweepService service;
        service.type = Text{type};
        service.def = *def;
        for (const auto &[path, kind] : service.def->secureParameters)
            if (kind == PARAM_TYPE::SECURE) service.secrets.push_back(path);
        if (service.secrets.empty()) continue;

        std::vector<SweepStep> chain;
        const auto &schema = service.def->serviceSchema;
        sweepLeaves(schema["properties"], chain, service.leaves);
        services.push_back(_mv(service));
    }
    return services;
}

// A JSON string
json::Value jsonText(const Text &text) {
    json::Value value;
    value = text;
    return value;
}

// A distinct value for a secret leaf of the given type: an object or array
// leaf holds its marker inside, so a leaf of either comes back whole
json::Value sweepValue(const Text &type, const Text &marker) {
    if (type == "array") {
        json::Value value(json::arrayValue);
        value.append(jsonText(marker));
        return value;
    }
    if (type == "object") {
        json::Value value(json::objectValue);
        value["value"] = marker;
        return value;
    }
    return jsonText(marker);
}

// Whether a config selects every branch over a leaf; an absent selector
// stands for its default
bool sweepSelected(const json::Value &config, const SweepLeaf &leaf) {
    for (const auto &step : leaf.steps) {
        const auto *value = engine::store::findNested(config, step.selector);
        Text chosen = value && value->isString() ? Text{value->asString()}
                                                 : step.fallback;
        if (chosen != step.branch) return false;
    }
    return true;
}

// The listed names of a component's secure block
std::set<Text> listedNames(const json::Value &component) {
    std::set<Text> names;
    for (const auto &name : component["config"]["secureParameters"]["secure"])
        names.insert(Text{name.asString()});
    return names;
}
}  // namespace

//-----------------------------------------------------------------------------
// F26 sweep over the shipped nodes. A decrypt restores only a name the node's
// definition declares secret, so a definition that misjudged what a node
// declares would leave a real pipe without its key. Every loaded node with a
// secret path goes through the engine's own validate (decrypt -> validate ->
// encrypt, as rrext_validate runs it), then the launch's resolve and its
// decrypt: no value may come back in plain text, and every value must come
// back at its path. One component per secret path, every secret path holding
// its own value, the selectors over that path choosing its branch. The
// passes are the ways a component names its node: by its provider, with
// config.type as well, with a config.type that names no service, and with
// its provider in another case
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::shippedNodesSweep") {
    const auto services = secretServices();
    size_t paths = 0;
    for (const auto &service : services) paths += service.secrets.size();
    WARN(_ts("F26 sweep: ", services.size(), " services with a secret path, ",
             paths, " secret paths"));

    // About 30 shipped nodes still keep a live secret: a sweep that loaded
    // none of them must fail, not pass empty
    REQUIRE(services.size() >= 30);

    Text naming;
    SECTION("named by its provider") { naming = "provider"; }
    SECTION("named by config.type too") { naming = "type"; }
    SECTION("with a config.type that names no service") {
        naming = "unknownType";
    }
    SECTION("with its provider in another case") { naming = "case"; }

    json::Value root = R"({"pipeline":{"components":[]}})"_json;
    root["pipeline"]["version"] = IServices::VERSION;

    // The components, and each one's values by path
    std::vector<std::map<Text, json::Value>> expected;
    std::vector<Text> markers;
    for (const auto &service : services) {
        for (const auto &target : service.secrets) {
            json::Value config(json::objectValue);
            std::map<Text, json::Value> values;
            for (const auto &secret : service.secrets) {
                Text marker = _ts("f26-sweep-", markers.size(), "-");
                markers.push_back(marker);
                auto leaf = service.leaves.find(secret);
                auto value = sweepValue(
                    leaf == service.leaves.end() ? Text{} : leaf->second.type,
                    marker);
                engine::store::setNested(config, secret, value);
                values[secret] = value;
            }

            // The selectors over this path choose its branch
            auto leaf = service.leaves.find(target);
            REQUIRE((leaf != service.leaves.end()));
            for (const auto &step : leaf->second.steps)
                engine::store::setNested(config, step.selector,
                                         jsonText(step.branch));

            if (naming == "type") config["type"] = service.type;
            if (naming == "unknownType") config["type"] = "f26_no_such_service";

            json::Value component(json::objectValue);
            component["id"] = _ts("c", expected.size());
            component["provider"] = naming == "case"
                                        ? Text{Text{service.type}.upperCase()}
                                        : service.type;
            component["config"] = config;
            root["pipeline"]["components"].append(component);
            expected.push_back(_mv(values));
        }
    }

    // The engine's own validate
    auto response = validatePipelineOrComponent(root);
    REQUIRE_NO_ERROR(response);
    const json::Value &answer = *response;
    INFO(answer["errors"].stringify());
    REQUIRE_FALSE(answer.isMember("errors"));

    // Nothing comes back in plain text
    Text text = response->stringify();
    for (const auto &marker : markers) {
        INFO(marker);
        CHECK_FALSE(text.contains(marker));
    }

    // Every value is sealed again, listed by its path
    auto &validated = (*response)["pipeline"]["components"];
    REQUIRE(validated.size() == expected.size());
    for (json::ArrayIndex index = 0; index < expected.size(); ++index) {
        INFO(validated[index]["provider"].asString());
        auto listed = listedNames(validated[index]);
        CHECK(listed.size() == expected[index].size());
        for (const auto &[path, value] : expected[index]) {
            INFO(path);
            CHECK(listed.count(path) == 1u);
        }
    }

    // The launch's resolve and its decrypt put every value back at its path
    PipelineConfig resolved(*response);
    REQUIRE_NO_ERROR(resolved.resolveSecureParameters());
    PipelineConfig decrypted(*response);
    REQUIRE_NO_ERROR(decrypted.decrypt());
    for (json::ArrayIndex index = 0; index < expected.size(); ++index) {
        auto &resolvedConfig = resolved.components()[index]["config"];
        auto &decryptedConfig = decrypted.components()[index]["config"];
        INFO(validated[index]["provider"].asString());
        CHECK_FALSE(resolvedConfig.isMember("secureParameters"));
        for (const auto &[path, value] : expected[index]) {
            INFO(path);
            const auto *fromResolve =
                engine::store::findNested(resolvedConfig, path);
            const auto *fromDecrypt =
                engine::store::findNested(decryptedConfig, path);
            CHECK((fromResolve && *fromResolve == value));
            CHECK((fromDecrypt && *fromDecrypt == value));
        }
    }
}

//-----------------------------------------------------------------------------
// A pipe saved by the engine before the path-addressed stored tree (plan
// 5.6.2, the shipped engine) kept a node's secrets in its profile block,
// listed by the field's short name; the converter lifts that block to the
// config root unchanged, so the name reaches the decrypt bare ("password")
// while the node now declares the secret at a branch or group path
// ("userpass.password"). Before F26 the decrypt put the bare name back at the
// root, an unknown key that failed the node's start (and that validate
// answered in plain text); with only declared names restored it was not put
// back at all, a key silently lost. A bare name now comes back at the secret
// path it stands for: the one of that name, or the one on the branches the
// config selects. This runs every shipped node's dotted secret path through
// that shape
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::shippedBareNames") {
    const auto services = secretServices();
    REQUIRE(services.size() >= 30);

    size_t checked = 0, restored = 0;
    for (const auto &service : services) {
        const json::Value &definition = service.def->serviceDefinition;
        const auto &legacy = definition["legacy"];
        for (const auto &target : service.secrets) {
            auto dot = target.find_last_of('.');
            if (dot == Text::npos) continue;
            Text bare = target.substr(dot + 1);

            // A name the node declares itself, or drops or moves to a
            // connection, stands for no other path
            if (service.leaves.count(bare)) continue;
            if (legacy["credential"].isObject() &&
                legacy["credential"].isMember(bare))
                continue;
            bool dropped = false;
            if (legacy["dropped"].isArray())
                for (const auto &name : legacy["dropped"])
                    if (name.isString() && name.asString() == bare)
                        dropped = true;
            if (dropped) continue;
            ++checked;

            // The config selects the target's branches; another secret path
            // of the same name, selected too, leaves the name standing for
            // neither
            json::Value config(json::objectValue);
            const auto &leaf = service.leaves.at(target);
            for (const auto &step : leaf.steps)
                engine::store::setNested(config, step.selector,
                                         jsonText(step.branch));
            bool ambiguous = false;
            for (const auto &secret : service.secrets) {
                auto other = secret.find_last_of('.');
                if (secret == target || other == Text::npos ||
                    secret.substr(other + 1) != bare)
                    continue;
                if (sweepSelected(config, service.leaves.at(secret)))
                    ambiguous = true;
            }

            // The block as the converter lifts it: the bare name, sealed
            Text marker = _ts("f26-bare-", checked, "-");
            json::Value values(json::objectValue);
            values[bare] = marker;
            config["secureParameters"]["secure"] =
                json::Value(json::arrayValue);
            config["secureParameters"]["secure"].append(jsonText(bare));
            config["secureParameters"]["token"] = sealed(values.stringify());
            json::Value component(json::objectValue);
            component["id"] = "c1";
            component["provider"] = service.type;
            component["config"] = config;

            INFO(_ts(service.type, ": ", bare, " -> ", target));
            auto decrypted = component;
            REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(decrypted));
            const auto &out = decrypted["config"];
            const auto *atRoot = engine::store::findNested(out, bare);
            CHECK_FALSE(
                (atRoot && atRoot->isString() && atRoot->asString() == marker));
            const auto *found = engine::store::findNested(out, target);
            if (ambiguous) {
                CHECK_FALSE((found && found->isString() &&
                             found->asString() == marker));
                continue;
            }
            ++restored;
            CHECK((found && found->isString() && found->asString() == marker));

            // Validate seals it again under its path, in no plain text
            json::Value root =
                R"({"pipeline":{"version":1,"components":[]}})"_json;
            root["pipeline"]["components"].append(component);
            auto response = validatePipelineOrComponent(_mv(root));
            REQUIRE_NO_ERROR(response);
            CHECK_FALSE(response->stringify().contains(marker));
            auto listed = listedNames((*response)["pipeline"]["components"][0]);
            CHECK(listed == std::set<Text>{target});
        }
    }
    WARN(_ts("F26 bare names: ", checked, " dotted secret paths checked, ",
             restored, " restored from a bare name"));
}

//-----------------------------------------------------------------------------
// A pipe saved before a provider was renamed (version 1: tool_falkordb is
// graph_falkordb now, db_neo4j graph_neo4j). The launch upgrades a component
// before it decrypts; the server's resolve (RR_PARAM_TOKEN_SECRET set) did
// not, so with only declared names restored it found no definition for the
// old name and dropped the block with every key in it. It now looks the
// definition up by the upgraded name, and keeps the provider as written
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::upgradedProvider") {
    const std::vector<std::pair<Text, Text>> renames = {
        {"tool_falkordb", "graph_falkordb"}, {"db_neo4j", "graph_neo4j"}};

    Text version;
    SECTION("version 1") { version = "1"; }
    SECTION("no version (0)") { version = "0"; }

    for (const auto &[old, current] : renames) {
        INFO(_ts(old, " -> ", current, ", version ", version));
        auto def = IServices::getServiceDefinition(current);
        REQUIRE_NO_ERROR(def);

        // The node's secret paths and the leaves they sit on
        std::vector<Text> secrets;
        for (const auto &[path, kind] : (*def)->secureParameters)
            if (kind == PARAM_TYPE::SECURE) secrets.push_back(path);
        if (secrets.empty()) {
            WARN(_ts(current, " keeps no secret now: nothing to check"));
            continue;
        }
        std::map<Text, SweepLeaf> leaves;
        std::vector<SweepStep> chain;
        const auto &schema = (*def)->serviceSchema;
        sweepLeaves(schema["properties"], chain, leaves);

        // The component as the pipe saved it: the old provider, every secret
        // path sealed, the first one's branch selected
        json::Value config(json::objectValue);
        for (const auto &step : leaves[secrets.front()].steps)
            engine::store::setNested(config, step.selector,
                                     jsonText(step.branch));
        json::Value values(json::objectValue);
        config["secureParameters"]["secure"] = json::Value(json::arrayValue);
        for (const auto &secret : secrets) {
            values[secret] = _ts("f26-upgraded-", secret, "-");
            config["secureParameters"]["secure"].append(jsonText(secret));
        }
        config["secureParameters"]["token"] = sealed(values.stringify());
        json::Value root = R"({"pipeline":{"components":[]}})"_json;
        if (version == "1") root["pipeline"]["version"] = 1;
        json::Value component(json::objectValue);
        component["id"] = "c1";
        component["provider"] = old;
        component["config"] = config;
        root["pipeline"]["components"].append(component);

        // The server's resolve before a task file is written
        PipelineConfig resolved(root);
        REQUIRE_NO_ERROR(resolved.resolveSecureParameters());
        auto &out = resolved.components()[0];
        CHECK(out["provider"].asString() == old);
        CHECK_FALSE(out["config"].isMember("secureParameters"));
        for (const auto &secret : secrets) {
            INFO(secret);
            const auto *found =
                engine::store::findNested(out["config"], secret);
            CHECK((found && *found == values[secret]));
        }

        // The engine's validate upgrades it first, and answers no key
        auto response = validatePipelineOrComponent(root);
        REQUIRE_NO_ERROR(response);
        const auto &validated = (*response)["pipeline"]["components"][0];
        CHECK(validated["provider"].asString() == current);
        for (const auto &secret : secrets) {
            INFO(secret);
            CHECK_FALSE(response->stringify().contains(
                _ts("f26-upgraded-", secret, "-")));
        }
        CHECK(listedNames(validated).size() == secrets.size());
    }
}

namespace {
// A served node (a custom service) whose secrets sit under a selector's
// branches and a group: password and an object secret under userpass, token
// under both bearer and jwt (one name, two paths), a plain setting that an
// older node may have sealed, and a group secret whose bare name the node
// lists as dropped
const auto BARE_NAME_SERVICES = R"([{
    "title": "fixture_bare_secret",
    "protocol": "fixture_bare_secret://",
    "path": "nodes.fixture_bare_secret",
    "prefix": "fixture_bare_secret",
    "register": "filter", "node": "python", "classType": ["text"],
    "capabilities": [], "lanes": {"text": ["text"]},
    "icon": "data:image/svg+xml;base64,PHN2Zy8+",
    "propertyDefinitions": {
        "fixture_bare_secret.host": { "type": "string", "title": "Host" },
        "fixture_bare_secret.plainkey": { "type": "string", "title": "Plain key" },
        "fixture_bare_secret.user": { "type": "string", "title": "User" },
        "fixture_bare_secret.password": { "type": "string", "title": "Password", "secret": true },
        "fixture_bare_secret.headers": { "type": "object", "title": "Headers", "secret": true },
        "fixture_bare_secret.token": { "type": "string", "title": "Token", "secret": true },
        "fixture_bare_secret.oldkey": { "type": "string", "title": "Old key", "secret": true }
    },
    "properties": [
        "fixture_bare_secret.host",
        "fixture_bare_secret.plainkey",
        {
            "name": "auth",
            "title": "Authentication",
            "type": "string",
            "default": "userpass",
            "enum": {
                "userpass": {
                    "title": "User and password",
                    "properties": ["fixture_bare_secret.user", "fixture_bare_secret.password", "fixture_bare_secret.headers"]
                },
                "bearer": { "title": "Bearer", "properties": ["fixture_bare_secret.token"] },
                "jwt": { "title": "JWT", "properties": ["fixture_bare_secret.token"] },
                "none": { "title": "None" }
            }
        },
        { "name": "vault", "title": "Vault", "properties": ["fixture_bare_secret.oldkey"] }
    ],
    "legacy": { "selector": "profile", "default": "default", "profiles": { "default": {} }, "dropped": ["oldkey"] }
}])"_json;

// A fixture_bare_secret component with the given config, whose block lists
// and seals `values` by their names
json::Value bareComponent(json::Value config, const json::Value &values) {
    json::Value component(json::objectValue);
    component["id"] = "c1";
    component["provider"] = "fixture_bare_secret";
    auto &secure = config["secureParameters"];
    secure["secure"] = json::Value(json::arrayValue);
    for (const auto &name : values.getMemberNames())
        secure["secure"].append(jsonText(Text{name}));
    secure["token"] = sealed(values.stringify());
    component["config"] = _mv(config);
    return component;
}

// The text at a path of a component's config, or empty
Text textAt(const json::Value &component, TextView path) {
    const auto *value = engine::store::findNested(component["config"], path);
    return value && value->isString() ? Text{value->asString()} : Text{};
}
}  // namespace

//-----------------------------------------------------------------------------
// A bare name (a pipe from before the path-addressed stored tree) comes back
// at the secret path it stands for, on a served node as on a shipped one, and
// only there: never at the root, never at a plain setting or a dropped key's
// other path, never where two paths of that name are both or neither
// selected
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::bareNames") {
    auto scope = IServices::withCustomServices(BARE_NAME_SERVICES);
    REQUIRE_NO_ERROR(scope);
    REQUIRE_NO_ERROR(IServices::getServiceDefinition("fixture_bare_secret"));

    const auto PASSWORD = R"({"password":"k-pass"})"_json;  // gitleaks:allow

    SECTION("a bare name comes back at the one secret path of that name") {
        auto component = bareComponent(json::objectValue, PASSWORD);
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
        REQUIRE(textAt(component, "userpass.password") == "k-pass");
        REQUIRE_FALSE(component["config"].isMember("password"));
    }

    SECTION("an object secret comes back whole") {
        auto component = bareComponent(
            json::objectValue, R"({"headers":{"X-Key":"k-head"}})"_json);
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
        REQUIRE(textAt(component, "userpass.headers.X-Key") == "k-head");
        REQUIRE_FALSE(component["config"].isMember("headers"));
    }

    SECTION("a name of two paths comes back on the branch selected") {
        const auto token = R"({"token":"k-token"})"_json;  // gitleaks:allow
        auto bearer = bareComponent(R"({"auth":"bearer"})"_json, token);
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(bearer));
        REQUIRE(textAt(bearer, "bearer.token") == "k-token");
        REQUIRE_FALSE(bearer["config"].isMember("jwt"));

        auto jwt = bareComponent(R"({"auth":"jwt"})"_json, token);
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(jwt));
        REQUIRE(textAt(jwt, "jwt.token") == "k-token");
        REQUIRE_FALSE(jwt["config"].isMember("bearer"));
    }

    SECTION("a name of two paths, neither selected, comes back nowhere") {
        const auto token = R"({"token":"k-token"})"_json;  // gitleaks:allow
        // The default branch (userpass) and an explicit one with no token
        for (const auto &config :
             {json::Value(json::objectValue), R"({"auth":"none"})"_json}) {
            auto component = bareComponent(config, token);
            REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
            REQUIRE_FALSE(component["config"].stringify().contains("k-token"));
        }
    }

    SECTION("a name the node keeps as a plain setting is restored") {
        // The node's own declaration says this setting is not a secret, so
        // the next encrypt (which lifts only secrets) leaves the value in
        // plain text. That is the intended outcome and not a leak: losing a
        // value the node still needs is worse, and the engine cannot tell
        // "was secret, now plain" from "never secret" — both are a declared
        // non-secret leaf (#3761). What stays unrestored is a name the node
        // does not declare AT ALL, the case below
        auto component =
            bareComponent(json::objectValue, R"({"plainkey":"k-plain"})"_json);
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
        REQUIRE(component["config"]["plainkey"] == "k-plain");
    }

    SECTION("a name the node dropped is never restored at another path") {
        auto component =
            bareComponent(json::objectValue, R"({"oldkey":"k-old"})"_json);
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
        REQUIRE_FALSE(component["config"].stringify().contains("k-old"));
    }

    SECTION("a name listed at its own path wins over a bare one") {
        auto component = bareComponent(
            json::objectValue,
            R"({"password":"k-bare","userpass.password":"k-exact"})"_json);
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component, true));
        REQUIRE(textAt(component, "userpass.password") == "k-exact");
    }

    SECTION("a value already set is kept unless asked to overwrite") {
        auto component = bareComponent(
            R"({"userpass":{"password":"typed"}})"_json, PASSWORD);
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component));
        REQUIRE(textAt(component, "userpass.password") == "typed");
        REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(component, true));
        REQUIRE(textAt(component, "userpass.password") == "k-pass");
    }

    SECTION("validate seals it again under its path") {
        json::Value root = R"({"pipeline":{"version":1,"components":[]}})"_json;
        root["pipeline"]["components"].append(
            bareComponent(json::objectValue, PASSWORD));
        auto response = validatePipelineOrComponent(_mv(root));
        REQUIRE_NO_ERROR(response);
        REQUIRE_FALSE(response->stringify().contains("k-pass"));
        REQUIRE(listedNames((*response)["pipeline"]["components"][0]) ==
                std::set<Text>{"userpass.password"});

        PipelineConfig config(*response);
        REQUIRE_NO_ERROR(config.decrypt());
        REQUIRE(textAt(config.components()[0], "userpass.password") ==
                "k-pass");
    }

    SECTION("the launch's resolve, with the served node") {
        json::Value root = R"({"pipeline":{"version":1,"components":[]}})"_json;
        root["pipeline"]["components"].append(
            bareComponent(json::objectValue, PASSWORD));
        PipelineConfig config(_mv(root));
        REQUIRE_NO_ERROR(config.resolveSecureParameters());
        REQUIRE(textAt(config.components()[0], "userpass.password") ==
                "k-pass");
        REQUIRE_FALSE(
            config.components()[0]["config"].isMember("secureParameters"));
    }
}

//-----------------------------------------------------------------------------
// A served node the call does not bring has no definition here, so nothing of
// its block comes back: the server passes its served nodes to the resolve
// (task_engine.resolve_parameter_tokens), as it does to every validation
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::bareNames::servedNodeNeeded") {
    json::Value root = R"({"pipeline":{"version":1,"components":[]}})"_json;
    root["pipeline"]["components"].append(bareComponent(
        json::objectValue, R"({"password":"k-pass"})"_json));  // gitleaks:allow
    PipelineConfig config(_mv(root));
    REQUIRE_NO_ERROR(config.resolveSecureParameters());
    REQUIRE_FALSE(config.root().stringify().contains("k-pass"));
}

namespace {
// How many times `inner` occurs in `text`
size_t occurrences(const Text &text, const Text &inner) {
    size_t count = 0;
    for (auto at = text.find(inner); at != Text::npos;
         at = text.find(inner, at + inner.size()))
        ++count;
    return count;
}

// A shipped node's component as the converter's lift hands it over (D28): the
// converted config, with the block develop's encrypt sealed in the profile
// block (or the parameters group) moved UNCHANGED to the config root: the
// same bare-name "secure" list, the same token. `values` are the sealed
// values by bare name
json::Value liftedComponent(TextView provider, json::Value config,
                            const json::Value &values) {
    config["secureParameters"]["token"] = sealed(values.stringify());
    json::Value component(json::objectValue);
    component["id"] = "c1";
    component["provider"] = Text{provider};
    component["config"] = _mv(config);
    return component;
}

// Every value of a lifted component is at its declared path (bare name ->
// path in `keys`) and nowhere else: once in the config, never at its bare
// name
void checkPlaced(const json::Value &config,
                 const std::vector<std::pair<Text, Text>> &keys,
                 const json::Value &values) {
    Text text = config.stringify();
    for (const auto &[bare, path] : keys) {
        INFO(_ts(bare, " -> ", path));
        Text marker = values[bare].asString();
        const auto *found = engine::store::findNested(config, path);
        CHECK((found && found->isString() && found->asString() == marker));
        CHECK(occurrences(text, marker) == 1u);
        CHECK_FALSE(config.isMember(bare));
    }
}

// The lifted component through the engine's three doors: decryptComponent,
// the launch's resolveSecureParameters and validate (decrypt -> validate ->
// encrypt), whose reply carries no value and lists each by its declared
// path, and whose sealed form decrypts back
void checkLifted(const json::Value &component,
                 const std::vector<std::pair<Text, Text>> &keys,
                 const json::Value &values) {
    auto decrypted = component;
    REQUIRE_NO_ERROR(PipelineConfig::decryptComponent(decrypted));
    checkPlaced(decrypted["config"], keys, values);

    json::Value root = R"({"pipeline":{"components":[]}})"_json;
    root["pipeline"]["version"] = IServices::VERSION;
    root["pipeline"]["components"].append(component);

    PipelineConfig resolved(root);
    REQUIRE_NO_ERROR(resolved.resolveSecureParameters());
    auto &resolvedConfig = resolved.components()[0]["config"];
    checkPlaced(resolvedConfig, keys, values);
    CHECK_FALSE(resolvedConfig.isMember("secureParameters"));

    auto response = validatePipelineOrComponent(root);
    REQUIRE_NO_ERROR(response);
    const json::Value &answer = *response;
    INFO(answer["errors"].stringify());
    REQUIRE_FALSE(answer.isMember("errors"));
    Text reply = answer.stringify();
    std::set<Text> declared;
    for (const auto &[bare, path] : keys) {
        INFO(bare);
        CHECK_FALSE(reply.contains(values[bare].asString()));
        declared.insert(path);
    }
    CHECK(listedNames(answer["pipeline"]["components"][0]) == declared);

    PipelineConfig again(answer);
    REQUIRE_NO_ERROR(again.decrypt());
    checkPlaced(again.components()[0]["config"], keys, values);
}
}  // namespace

//-----------------------------------------------------------------------------
// D28, end to end on three of the shipped nodes a develop-saved key reaches
// by its bare name. Each component is a real develop-shaped pipe as the
// converter hands it over once it lifts the sealed block (Egres builds that
// lift): the rest of the config exactly as the converter converts it, and
// develop's block moved unchanged to the config root. The develop shapes are
// origin/develop's services files (69abf1c763; last changed in ca6f264ff3)
// and develop's encryptComponent, which sealed only the profile block and the
// parameters group, listing each secret by its short name
//-----------------------------------------------------------------------------

// discord at develop: a source whose settings sit in the "parameters" group
// (nodes/test/discord/live/engine_min.pipe), so its encrypt sealed
// parameters.secureParameters {secure: ["botToken"]} (a source's endpoint
// encrypt adds "readonly": [], carried unchanged). The node declares the
// secret at parameters.botToken now
TEST_CASE("PipelineConfig::secureParameters::liftedDevelop::discord") {
    const auto values =
        R"({"botToken":"f26-lifted-discord-bot-"})"_json;  // gitleaks:allow
    const auto lifted = R"({
        "type": "discord",
        "parameters": { "guildIds": ["g1"], "channelIds": ["c1"] },
        "secureParameters": { "readonly": [], "secure": ["botToken"] }
    })"_json;
    auto component = liftedComponent("discord", lifted, values);
    checkLifted(component, {{"botToken", "parameters.botToken"}}, values);
}

// weaviate at develop: its "cloud" profile object held the fields, so its
// encrypt sealed cloud.secureParameters {secure: ["apikey"]} (vector.apikey,
// short name apikey). The node declares the secret at cloud.apikey, under
// its profile selector's cloud branch
TEST_CASE("PipelineConfig::secureParameters::liftedDevelop::weaviate") {
    const auto values =
        R"({"apikey":"f26-lifted-weaviate-key-"})"_json;  // gitleaks:allow
    const auto lifted = R"({
        "profile": "cloud",
        "cloud": { "host": "w.example.com" },
        "local": { "port": 443 },
        "secureParameters": { "secure": ["apikey"] }
    })"_json;
    auto component = liftedComponent("weaviate", lifted, values);
    checkLifted(component, {{"apikey", "cloud.apikey"}}, values);
}

// tool_github at develop, in its profile-block form ({profile: "default",
// default: {...}}, which develop's getNodeConfig reads): its encrypt sealed
// default.secureParameters {secure: ["privateKey", "token"]} (its map's
// order). The node declares pat.token and app.privateKey now, one under each
// branch of its authType selector: each comes back at its path whether its
// branch is the selected one or not
TEST_CASE("PipelineConfig::secureParameters::liftedDevelop::tool_github") {
    const auto values = R"({"privateKey":"f26-lifted-github-pem-",
        "token":"f26-lifted-github-pat-"})"_json;  // gitleaks:allow
    const std::vector<std::pair<Text, Text>> keys = {
        {"token", "pat.token"}, {"privateKey", "app.privateKey"}};

    SECTION("pat selected (the default): app.privateKey is unselected") {
        const auto lifted = R"({
            "app": { "appId": "1", "installationId": "2" },
            "secureParameters": { "secure": ["privateKey", "token"] }
        })"_json;
        checkLifted(liftedComponent("tool_github", lifted, values), keys,
                    values);
    }

    SECTION("app selected: pat.token is unselected") {
        const auto lifted = R"({
            "authType": "app",
            "app": { "appId": "1", "installationId": "2" },
            "secureParameters": { "secure": ["privateKey", "token"] }
        })"_json;
        checkLifted(liftedComponent("tool_github", lifted, values), keys,
                    values);
    }
}

//-----------------------------------------------------------------------------
// Decrypted secure-parameter content is parsed as plain DATA (json::parseData),
// so a stored value comes back exactly as written. Parsed with the
// vars-bootstrapping json::parse, that content was instead expanded against
// this process's own environment, which parameter content must never reach.
//
// These cases are the regression guard. A deployment secret is set so both
// token formats are exercised, and a marker variable is set so that an
// expansion, if one ever came back, would surface in the resolved config: each
// case asserts it does not, and that the value survives byte for byte. The twin
// decode site (endpoint.config.cpp decryptParameters) parses the same way.
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::noEnvExpansion") {
    // The fixture declaring apikey and vars secret: only a declared name is
    // restored (F26)
    auto scope = IServices::withCustomServices(BRANCH_SECRET_SERVICES);
    REQUIRE_NO_ERROR(scope);
    REQUIRE_NO_ERROR(IServices::getServiceDefinition("fixture_root_secret"));
    EnvScope secret(crypto::ParamTokenSecretEnv, "deployment-secret-value");
    EnvScope marker("MARKER_PROBE", "server-only-ABC123");

    const auto plaintext =
        R"({"vars":{"leak":"$ENV[MARKER_PROBE]"},"apikey":"%leak%"})"_tv;

    SECTION("an original-format token does not expand") {
        auto token = crypto::paramTokenEncrypt(plaintext, {});
        REQUIRE_NO_ERROR(token);
        REQUIRE_FALSE(crypto::isVersionedParamToken(*token));

        auto cfg = resolveSecureToken(SECURE_APIKEY,
                                      crypto::base64Encode(InputData{*token}));
        // Byte for byte: the macro is not substituted, the env is not read
        REQUIRE(cfg["apikey"] == "%leak%");
        REQUIRE_FALSE(cfg.stringify().contains("server-only-ABC123"));
        REQUIRE_FALSE(cfg.isMember("secureParameters"));
    }

    SECTION("a versioned token does not expand either") {
        auto token =
            crypto::paramTokenEncrypt(plaintext, "deployment-secret-value");
        REQUIRE_NO_ERROR(token);
        REQUIRE(crypto::isVersionedParamToken(*token));

        auto cfg = resolveSecureToken(SECURE_APIKEY,
                                      crypto::base64Encode(InputData{*token}));
        REQUIRE(cfg["apikey"] == "%leak%");
        REQUIRE_FALSE(cfg.stringify().contains("server-only-ABC123"));
    }

    SECTION("a vars object in the token is lifted as data, not bootstrapped") {
        auto token = crypto::paramTokenEncrypt(
            R"({"vars":{"leak":"$ENV[MARKER_PROBE]"}})"_tv, {});
        REQUIRE_NO_ERROR(token);

        auto cfg = resolveSecureToken(SECURE_VARS,
                                      crypto::base64Encode(InputData{*token}));
        REQUIRE(cfg["vars"]["leak"] == "$ENV[MARKER_PROBE]");
        REQUIRE_FALSE(cfg.stringify().contains("server-only-ABC123"));
    }
}

TEST_CASE("PipelineConfig") {
    PipelineConfig config(R"({
        "pipeline": {
            "source": "source_1",
            "version": 1,
            "components": [
                {
                    "id": "source_1",
                    "provider": "filesys",
                    "config": {}
                },
                {
                    "id": "parse_1",
                    "provider": "parse",
                    "config": {
                        "profile": "default"
                    },
                    "input": [
                        {
                            "lane": "tags",
                            "from": "source_1"
                        }
                    ]
                },
                {
                    "id": "summarization_1",
                    "provider": "summarization",
                    "config": {},
                    "input": [
                        {
                            "from": "parse_1",
                            "lane": "text"
                        }
                    ]
                },
                {
                    "id": "llm_perplexity_1",
                    "provider": "llm_perplexity",
                    "config": {},
                    "control": [
                        {
                            "classType": "llm",
                            "from": "summarization_1"
                        }
                    ]
                },
                {
                    "id": "annotation_1",
                    "provider": "annotation",
                    "config": {}
                }
            ]
        }
    })"_json);

    SECTION("valid") { REQUIRE_NO_ERROR(config.validate()); }

    SECTION("root:invalid") {
        config.setRoot(json::Value{42});
        REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                      "Pipeline config must be an object");
    }

    SECTION("pipeline") {
        SECTION("missing") { config.root().removeMember("pipeline"); }

        SECTION("invalid") { config.root()["pipeline"] = 42; }

        REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                      "'pipeline' is missing or invalid");
    }

    if (!config.root().isObject() || !config.root().isMember("pipeline"))
        return;

    auto &pipeline = config.root()["pipeline"];

    SECTION("version:missing") {
        pipeline.removeMember("version");

        REQUIRE_NO_ERROR(config.validate());
        REQUIRE(pipeline.isMember("version"));
        REQUIRE(pipeline["version"] == IServices::VERSION);
    }

    SECTION("version:invalid") {
        pipeline["version"] = "one";

        REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                      "'pipeline.version' must be a number");
    }

    SECTION("version:unsupported") {
        SECTION("below") { pipeline["version"] = 0; }

        SECTION("avove") { pipeline["version"] = IServices::VERSION + 1; }

        REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                      "'pipeline.version' is unsupported");
    }

    SECTION("version:upgrade:graph") {
        auto &component = pipeline["components"][4];

        SECTION("falkordb") {
            component["provider"] = "tool_falkordb";
            component["config"]["type"] = "tool_falkordb";

            REQUIRE_NO_ERROR(config.validate());
            REQUIRE(component["provider"] == "graph_falkordb");
            REQUIRE(component["config"]["type"] == "graph_falkordb");
        }

        SECTION("neo4j") {
            component["provider"] = "db_neo4j";

            REQUIRE_NO_ERROR(config.validate());
            REQUIRE(component["provider"] == "graph_neo4j");
            REQUIRE_FALSE(component["config"].isMember("type"));
        }

        REQUIRE(pipeline["version"] == IServices::VERSION);
    }

    SECTION("provider:removed:outlook") {
        // The two test-only Outlook services were removed: a pipeline
        // naming one, or "outlook" (which a version 0 pipeline upgraded
        // to one), is refused in words that say so
        auto &component = pipeline["components"][4];
        const Text id = component["id"].asString();
        for (const auto *provider :
             {"outlook-enterprise", "outlook-personal", "outlook",
              "Outlook-Enterprise", "OUTLOOK"}) {
            INFO(provider);
            component["provider"] = provider;
            REQUIRE_ERROR(
                config.validate(), Ec::InvalidParam,
                _ts("Component ", id, " names provider ", provider,
                    ": the Outlook Enterprise and Outlook Personal sources "
                    "were removed; remove the component from the pipeline")
                    .c_str());
        }
    }

    SECTION("source:missing:optional") {
        pipeline.removeMember("source");

        SECTION("single") {
            // pass
        }

        SECTION("multiple") {
            pipeline["components"].append(R"({
                "id": "source_2",
                "provider": "filesys",
                "config": {}
            })"_json);

            pipeline["components"][1]["input"].append(R"({
                "lane": "tags",
                "from": "source_2"
            })"_json);
        }

        REQUIRE_NO_ERROR(config.validate(false));
        REQUIRE_FALSE(pipeline.isMember("source"));
    }

    SECTION("source") {
        SECTION("missing:required") { pipeline.removeMember("source"); }

        SECTION("invalid") { pipeline["source"] = 42; }

        SECTION("empty") { pipeline["source"] = ""; }

        REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                      "'pipeline.source' must be a non-empty string");
    }

    SECTION("source:unknown") {
        pipeline["source"] = "unknown_source";

        REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                      "'pipeline.source' references unknown component id: "
                      "unknown_source");
    }

    SECTION("components") {
        SECTION("missing") { pipeline.removeMember("components"); }

        SECTION("invalid") { pipeline["components"] = 42; }

        REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                      "'pipeline.components' must be an array");
    }

    SECTION("component") {
        auto &comp = pipeline["components"][1];

        SECTION("invalid") {
            comp = 42;

            REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                          "Component must be an object");
        }

        SECTION("id") {
            SECTION("missing") { comp.removeMember("id"); }

            SECTION("invalid") { comp["id"] = 42; }

            SECTION("empty") { comp["id"] = ""; }

            REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                          "Component 'id' must be a non-empty string");
        }

        SECTION("provider") {
            SECTION("missing") { comp.removeMember("provider"); }

            SECTION("invalid") { comp["provider"] = 42; }

            SECTION("empty") { comp["provider"] = ""; }

            REQUIRE_ERROR(
                config.validate(), Ec::InvalidParam,
                "Component parse_1 'provider' must be a non-empty string");
        }

        SECTION("config") {
            SECTION("missing") { comp.removeMember("config"); }

            SECTION("invalid") { comp["config"] = 42; }

            REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                          "Component parse_1 missing 'config' object");
        }

        SECTION("profile") {
            SECTION("missing") { comp["config"].removeMember("profile"); }

            REQUIRE_NO_ERROR(config.validate());
        }

        SECTION("profile") {
            SECTION("invalid") { comp["config"]["profile"] = 42; }

            SECTION("empty") { comp["config"]["profile"] = ""; }

            REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                          "Component parse_1 config 'profile' must be a "
                          "non-empty string");
        }

        SECTION("id:duplicate") {
            pipeline["components"].append(R"({
                "id": "source_1",
                "provider": "filesys",
                "config": {}
            })"_json);

            REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                          "Duplicate component source_1");
        }

        SECTION("input") {
            SECTION("missing") {
                comp.removeMember("input");

                REQUIRE_NO_ERROR(config.validate());
            }

            SECTION("invalid") {
                comp["input"] = 42;

                REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                              "Component parse_1 input must be an array");
            }
        }

        SECTION("input") {
            auto &input = comp["input"][0];

            SECTION("invalid") {
                input = 42;

                REQUIRE_ERROR(
                    config.validate(), Ec::InvalidParam,
                    "Component parse_1 input entries must be objects");
            }

            SECTION("lane") {
                SECTION("missing") { input.removeMember("lane"); }

                SECTION("invalid") { input["lane"] = 42; }

                SECTION("empty") { input["lane"] = ""; }

                REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                              "Component parse_1 input 'lane' must be a "
                              "non-empty string");
            }

            SECTION("lane:unknown") {
                input["lane"] = "unknown_lane";

                REQUIRE_ERROR(
                    config.validate(), Ec::InvalidParam,
                    "Component parse_1 input has unknown lane unknown_lane");
            }

            SECTION("from") {
                SECTION("missing") { input.removeMember("from"); }

                SECTION("invalid") { input["from"] = 42; }

                SECTION("empty") { input["from"] = ""; }

                REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                              "Component parse_1 input 'from' must be a "
                              "non-empty string");
            }

            SECTION("from:unknown") {
                input["from"] = "unknown_source";

                REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                              "Component parse_1 input references unknown "
                              "component id: unknown_source");
            }
        }

        SECTION("control") {
            auto &comp = pipeline["components"][3];

            SECTION("missing") {
                comp.removeMember("control");

                REQUIRE_NO_ERROR(config.validate());
            }

            SECTION("invalid") {
                comp["control"] = 42;

                REQUIRE_ERROR(
                    config.validate(), Ec::InvalidParam,
                    "Component llm_perplexity_1 control must be an array");
            }
        }

        SECTION("control") {
            auto &comp = pipeline["components"][3];
            auto &control = comp["control"][0];

            SECTION("invalid") {
                control = 42;

                REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                              "Component llm_perplexity_1 control entries must "
                              "be objects");
            }

            SECTION("classType") {
                SECTION("missing") { control.removeMember("classType"); }

                SECTION("invalid") { control["classType"] = 42; }

                SECTION("empty") { control["classType"] = ""; }

                REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                              "Component llm_perplexity_1 control 'classType' "
                              "must be a non-empty string");
            }

            SECTION("from") {
                SECTION("missing") { control.removeMember("from"); }

                SECTION("invalid") { control["from"] = 42; }

                SECTION("empty") { control["from"] = ""; }

                REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                              "Component llm_perplexity_1 control 'from' must "
                              "be a non-empty string");
            }

            SECTION("from:unknown") {
                control["from"] = "unknown_source";

                REQUIRE_ERROR(config.validate(), Ec::InvalidParam,
                              "Component llm_perplexity_1 control references "
                              "unknown component id: unknown_source");
            }
        }
    }
}
