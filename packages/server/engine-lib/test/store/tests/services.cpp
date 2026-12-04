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

#include <pybind11/embed.h>

#include "test.h"

namespace py = pybind11;

namespace {
json::Value customNode(const char *name);
json::Value customList(std::initializer_list<json::Value> defs);
Text registeredType();
}  // namespace

TEST_CASE("store::Services") {
    auto _res = IServices::getServiceSchemas();
    if (!_res) {
        ASSERT_MSG(true, "getServiceSchemas Failed");
    }

    auto schema{_mv(*_res)};

    SECTION("version") {
        REQUIRE(schema.isMember("version"));
        REQUIRE(schema["version"].isInt());
        REQUIRE(schema["version"] == IServices::VERSION);
    }

    SECTION("services") {
        REQUIRE(schema.isMember("services"));
        REQUIRE(schema["services"].isObject());
    }

    SECTION("every loaded service carries params and paths") {
        for (const auto &name : schema["services"].getMemberNames()) {
            const auto &service = schema["services"][name];
            REQUIRE(service["params"].isArray());
            for (const auto &descriptor : service["params"])
                REQUIRE(descriptor["tool"].isBool());
            for (const auto &property : service["properties"]) {
                REQUIRE_FALSE(property.isMember("param"));
                REQUIRE_FALSE(property.isMember("tool"));
                if (!property.isMember("properties") ||
                    property.isMember("enum"))
                    REQUIRE(property["path"].isString());
            }
        }
    }
}

//-----------------------------------------------------------------------------
// Fixture helpers: a service definition is resolved through the same
// IServices::buildSchema the loader uses, without being loaded
//-----------------------------------------------------------------------------
namespace {

// Resolves a fixture service definition, returning the whole definition
// (schema plus the secure parameter registrations)
ErrorOr<IServices::ServiceDefinition> resolveDefinition(
    const json::Value &definition, uint32_t capabilities = 0) noexcept {
    IServices::ServiceDefinition def;
    def.definitionPath = file::Path{"fixture/services.json"};
    def.serviceDefinition = definition;
    def.capabilities = capabilities;
    if (auto ccode = IServices::buildSchema(def)) return ccode;
    return def;
}

// Resolves a fixture service definition into its schema
ErrorOr<json::Value> resolveFixture(const json::Value &definition,
                                    uint32_t capabilities = 0) noexcept {
    auto def = resolveDefinition(definition, capabilities);
    if (!def) return def.ccode();
    return def->serviceSchema;
}

// Collects every "path" in a resolved properties tree, recursing into
// groups, selector branches and array items
void collectPaths(const json::Value &properties,
                  std::vector<Text> &paths) noexcept {
    for (const auto &property : properties) {
        if (property.isMember("path"))
            paths.push_back(property["path"].asString());
        if (property.isMember("properties"))
            collectPaths(property["properties"], paths);
        if (property.isMember("item")) {
            json::Value items(json::arrayValue);
            items.append(property["item"]);
            collectPaths(items, paths);
        }
        if (property.isMember("enum") && property["enum"].isObject())
            for (const auto &branch : property["enum"].getMemberNames())
                collectPaths(property["enum"][branch]["properties"], paths);
    }
}

std::vector<Text> pathsOf(const json::Value &schema) noexcept {
    std::vector<Text> paths;
    collectPaths(schema["properties"], paths);
    return paths;
}

bool hasPath(const std::vector<Text> &paths, TextView path) noexcept {
    for (const auto &candidate : paths)
        if (candidate == path) return true;
    return false;
}

// Wraps a "properties" array into a minimal service definition
json::Value fixture(const json::Value &propertyDefinitions,
                    const json::Value &properties) noexcept {
    json::Value def;
    def["title"] = "Fixture";
    def["protocol"] = "fixture://";
    def["propertyDefinitions"] = propertyDefinitions;
    def["properties"] = properties;
    return def;
}

}  // namespace

//-----------------------------------------------------------------------------
// The Google Workspace shape of the plan: a selector whose branches share
// one leaf by the identical specifier (hoisted), hold branch-specific
// leaves, and nest a second selector
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::paths") {
    const auto definitions = R"({
        "gw.authType": {
            "type": "string",
            "title": "Authentication Type",
            "default": "service",
            "enum": {
                "service": {
                    "title": "Service",
                    "properties": [
                        "gw.customerId", "gw.adminEmail", "gw.serviceKey",
                        "gw.access", "gw.scope"
                    ]
                },
                "user": {
                    "title": "User",
                    "properties": ["gw.userAuth", "gw.access"]
                }
            }
        },
        "gw.scope": {
            "type": "string",
            "title": "Scope",
            "default": "domain",
            "enum": {
                "domain": { "title": "Domain", "properties": ["gw.domainName"] },
                "ou": { "title": "Org unit", "properties": ["gw.orgUnit"] }
            }
        },
        "gw.access": {
            "type": "string",
            "title": "Access",
            "default": "readonly",
            "param": true,
            "enum": [["readonly", "Read only"], ["readwrite", "Read/write"]]
        },
        "gw.maxResults": {
            "type": "integer",
            "title": "Max results",
            "description": ["Upper bound on ", "results per call."],
            "default": 100,
            "minimum": 1,
            "maximum": 500,
            "param": true
        },
        "gw.userAuth": { "title": "Login with Google", "type": "oauth2" },
        "gw.customerId": { "type": "string", "title": "Customer ID" },
        "gw.adminEmail": { "type": "string", "title": "Administrator E-mail" },
        "gw.serviceKey": { "type": "upload", "title": "Service Account Key File" },
        "gw.domainName": { "type": "string", "title": "Domain" },
        "gw.orgUnit": { "type": "string", "title": "Org unit" }
    })"_json;

    const auto properties =
        R"(["type", "gw.authType", "gw.maxResults"])"_json;

    auto schema = resolveFixture(fixture(definitions, properties));
    REQUIRE_NO_ERROR(schema);

    const auto paths = pathsOf(*schema);

    SECTION("root leaves and the selector are at the root") {
        REQUIRE(hasPath(paths, "type"));
        REQUIRE(hasPath(paths, "authType"));
        REQUIRE(hasPath(paths, "maxResults"));
    }

    SECTION("a leaf referenced identically in every branch is hoisted") {
        REQUIRE(hasPath(paths, "access"));
        REQUIRE_FALSE(hasPath(paths, "service.access"));
        REQUIRE_FALSE(hasPath(paths, "user.access"));
    }

    SECTION("branch-specific leaves are at parent + branch + leaf") {
        REQUIRE(hasPath(paths, "service.customerId"));
        REQUIRE(hasPath(paths, "service.adminEmail"));
        REQUIRE(hasPath(paths, "service.serviceKey"));
        REQUIRE(hasPath(paths, "user.userAuth"));
    }

    SECTION("a nested selector is a leaf of its branch; its branches nest") {
        REQUIRE(hasPath(paths, "service.scope"));
        REQUIRE(hasPath(paths, "service.domain.domainName"));
        REQUIRE(hasPath(paths, "service.ou.orgUnit"));
    }

    SECTION("params are flat descriptors in schema order, flag stripped") {
        const auto &params = (*schema)["params"];
        REQUIRE(params.isArray());
        REQUIRE(params.size() == 2u);

        // The hoisted selector-shared leaf comes first: the selector
        // precedes maxResults in the root list
        const auto &access = params[0];
        REQUIRE(access["field"] == "access");
        REQUIRE(access["type"] == "string");
        REQUIRE(access["title"] == "Access");
        REQUIRE(access["default"] == "readonly");
        REQUIRE(access["enum"].size() == 2u);
        REQUIRE(access["enum"][0] == "readonly");
        REQUIRE(access["enum"][1] == "readwrite");
        REQUIRE_FALSE(access.isMember("minimum"));
        // "tool" defaults to "param"
        REQUIRE(access["tool"] == true);

        const auto &maxResults = params[1];
        REQUIRE(maxResults["field"] == "maxResults");
        REQUIRE(maxResults["type"] == "integer");
        REQUIRE(maxResults["description"] ==
                "Upper bound on results per call.");
        REQUIRE(maxResults["default"] == 100);
        REQUIRE(maxResults["minimum"] == 1);
        REQUIRE(maxResults["maximum"] == 500);
        REQUIRE_FALSE(maxResults.isMember("enum"));
        REQUIRE(maxResults["tool"] == true);

        // The flag never reaches the schema - also not on the hoisted
        // copy placed into each branch
        for (const auto &branch : {"service", "user"})
            for (const auto &property :
                 (*schema)["properties"][1]["enum"][branch]["properties"])
                REQUIRE_FALSE(property.isMember("param"));
        REQUIRE_FALSE((*schema)["properties"][2].isMember("param"));
    }

    SECTION("the capabilities bitmask rides on the schema") {
        REQUIRE((*schema)["capabilities"].isUInt());
        REQUIRE((*schema)["capabilities"].asUInt() == 0u);

        auto flagged = resolveFixture(
            fixture(definitions, properties),
            url::UrlConfig::PROTOCOL_CAPS::EXPERIMENTAL);
        REQUIRE_NO_ERROR(flagged);
        REQUIRE(((*flagged)["capabilities"].asUInt() &
                 url::UrlConfig::PROTOCOL_CAPS::EXPERIMENTAL) != 0);
    }
}

//-----------------------------------------------------------------------------
// Groups and arrays
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::groupsAndArrays") {
    const auto definitions = R"({
        "fx.host": { "type": "string", "title": "Host" },
        "fx.pattern": { "type": "string", "title": "Pattern" }
    })"_json;

    const auto properties = R"([
        { "name": "server", "properties": ["fx.host"] },
        { "name": "include", "type": "array", "item": "fx.pattern" }
    ])"_json;

    auto schema = resolveFixture(fixture(definitions, properties));
    REQUIRE_NO_ERROR(schema);

    const auto paths = pathsOf(*schema);

    SECTION("a group has no path; its children carry the dotted path") {
        REQUIRE_FALSE((*schema)["properties"][0].isMember("path"));
        REQUIRE(hasPath(paths, "server.host"));
    }

    SECTION("an array is a leaf; its item is relative to the array") {
        REQUIRE(hasPath(paths, "include"));
        REQUIRE(hasPath(paths, "include[].pattern"));
    }
}

//-----------------------------------------------------------------------------
// "param" is a load error only inside an array item, on a group, and where
// the value would be credential-shaped (plan 5.1); "tool" never stands
// without "param"
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::paramErrors") {
    const auto definitions = R"({
        "fx.item": { "type": "string", "title": "Item", "param": true },
        "fx.secret": { "type": "string", "title": "Token", "secret": true },
        "fx.env": { "type": "string", "title": "Key", "env": "ROCKETRIDE_FX_KEY" },
        "fx.login": { "type": "oauth2", "title": "Login", "param": true },
        "fx.file": { "type": "upload", "title": "File", "param": true },
        "fx.group": { "name": "group", "properties": ["fx.plain"], "param": true },
        "fx.plain": { "type": "string", "title": "Plain" },
        "fx.mode": {
            "type": "string",
            "default": "a",
            "enum": {
                "a": { "title": "A", "properties": ["fx.item"] },
                "b": { "title": "B", "properties": [] }
            }
        }
    })"_json;

    SECTION("inside an array item") {
        auto schema = resolveFixture(fixture(
            definitions,
            R"([{ "name": "list", "type": "array", "item": "fx.item" }])"_json));
        REQUIRE_ERROR(schema, Ec::InvalidParam, "\"param\" on property item in");
        REQUIRE(schema.ccode().message().contains(
            "is not allowed inside an array item"));
    }

    SECTION("inside a selector branch inside an array item") {
        // The branch does not lift the item rule: the leaf is still per element
        auto schema = resolveFixture(fixture(
            definitions,
            R"([{ "name": "list", "type": "array", "item": "fx.mode" }])"_json));
        REQUIRE_ERROR(schema, Ec::InvalidParam, "\"param\" on property item in");
        REQUIRE(schema.ccode().message().contains(
            "is not allowed inside an array item"));
    }

    SECTION("on a constant") {
        auto schema = resolveFixture(
            fixture(definitions, R"([{ "base": "type", "param": true }])"_json));
        REQUIRE_ERROR(schema, Ec::InvalidParam,
                      "is not allowed on a constant property");
    }

    SECTION("on oauth2 and upload") {
        auto login = resolveFixture(fixture(definitions, R"(["fx.login"])"_json));
        REQUIRE_ERROR(login, Ec::InvalidParam,
                      "is not allowed on a oauth2 property");

        auto file = resolveFixture(fixture(definitions, R"(["fx.file"])"_json));
        REQUIRE_ERROR(file, Ec::InvalidParam,
                      "is not allowed on a upload property");
    }

    SECTION("a {base, ...} override adding secret or env is seen") {
        auto secret = resolveFixture(fixture(
            definitions, R"([{ "base": "fx.secret", "param": true }])"_json));
        REQUIRE_ERROR(secret, Ec::InvalidParam,
                      "is not allowed on a secret property");

        auto env = resolveFixture(fixture(
            definitions, R"([{ "base": "fx.env", "param": true }])"_json));
        REQUIRE_ERROR(env, Ec::InvalidParam,
                      "is not allowed on an env-backed property");

        // ... and the reverse: a plain base gaining param through the
        // override, plus env through the same override
        auto both = resolveFixture(fixture(
            definitions,
            R"([{ "base": "fx.plain", "param": true, "env": "ROCKETRIDE_FX" }])"_json));
        REQUIRE_ERROR(both, Ec::InvalidParam,
                      "is not allowed on an env-backed property");
    }

    SECTION("on a group, naming the property") {
        auto group = resolveFixture(fixture(definitions, R"(["fx.group"])"_json));
        REQUIRE_ERROR(group, Ec::InvalidParam, "\"param\" on property group in");
        REQUIRE(group.ccode().message().contains(
            "is not allowed on a group; flag its leaves instead"));
    }

    SECTION("a non-boolean flag") {
        auto schema = resolveFixture(fixture(
            definitions, R"([{ "base": "fx.plain", "param": "yes" }])"_json));
        REQUIRE_ERROR(schema, Ec::InvalidParam, "must be a boolean");

        auto tool = resolveFixture(fixture(
            definitions,
            R"([{ "base": "fx.plain", "param": true, "tool": "no" }])"_json));
        REQUIRE_ERROR(tool, Ec::InvalidParam, "\"tool\" on property plain in");
        REQUIRE(tool.ccode().message().contains("must be a boolean"));
    }

    SECTION("a trim other than false (R376)") {
        // Only false says anything: a secret that keeps its whitespace
        for (const auto *trim : {"true", "\"false\"", "0", "null"}) {
            auto schema = resolveFixture(
                fixture(definitions,
                        json::parse(_ts(R"([{ "base": "fx.plain", "trim": )",
                                        trim, " }]"))
                            .value()));
            REQUIRE_ERROR(schema, Ec::InvalidParam,
                          "\"trim\" on property plain in");
            REQUIRE(schema.ccode().message().contains(
                "may only be false: only \"trim\": false is meaningful"));
        }

        // false loads, and rides into the schema for the proxy to read
        auto kept = resolveFixture(fixture(
            definitions, R"([{ "base": "fx.plain", "trim": false }])"_json));
        REQUIRE_NO_ERROR(kept);
    }

    SECTION("tool: true without param: true") {
        auto bare = resolveFixture(fixture(
            definitions, R"([{ "base": "fx.plain", "tool": true }])"_json));
        REQUIRE_ERROR(bare, Ec::InvalidParam,
                      "\"tool\": true on property plain in");
        REQUIRE(bare.ccode().message().contains("requires \"param\": true"));

        auto off = resolveFixture(fixture(
            definitions,
            R"([{ "base": "fx.plain", "param": false, "tool": true }])"_json));
        REQUIRE_ERROR(off, Ec::InvalidParam, "requires \"param\": true");
    }
}

//-----------------------------------------------------------------------------
// Eligibility is the node author's cost judgement (plan 5.1, decided
// 2026-11-19): a leaf inside a selector branch, a selector itself and a whole
// array are parameters like any plain field. "tool" defaults to "param" and
// rides the descriptor; "tool": false is the one value an author writes
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::paramEligibility") {
    const auto definitions = R"({
        "fx.mode": {
            "type": "string",
            "title": "Mode",
            "default": "a",
            "enum": {
                "a": { "title": "A", "properties": ["fx.inBranch", "fx.shared"] },
                "b": { "title": "B", "properties": ["fx.shared"] }
            }
        },
        "fx.inBranch": { "type": "integer", "title": "In branch", "default": 3, "maximum": 9, "param": true },
        "fx.shared": { "type": "string", "title": "Shared", "param": true },
        "fx.plain": { "type": "string", "title": "Plain" },
        "fx.frame": { "type": "integer", "title": "Frame", "minimum": 0 },
        "fx.choice": { "type": "string", "title": "Choice", "default": "x", "enum": ["x", "y"] }
    })"_json;

    SECTION("a leaf inside a selector branch is a param at its branch path") {
        auto schema = resolveFixture(fixture(definitions, R"(["fx.mode"])"_json));
        REQUIRE_NO_ERROR(schema);

        const auto &params = (*schema)["params"];
        REQUIRE(params.size() == 2u);

        // The hoisted leaf is expanded first (once, at the parent path),
        // then the branch-specific leaf at parent + branch
        REQUIRE(params[0]["field"] == "shared");
        REQUIRE(params[1]["field"] == "a.inBranch");
        REQUIRE(params[1]["default"] == 3);
        REQUIRE(params[1]["maximum"] == 9);
        REQUIRE(params[1]["tool"] == true);

        // The flags never reach the branch's resolved leaves
        for (const auto &property :
             (*schema)["properties"][0]["enum"]["a"]["properties"]) {
            REQUIRE_FALSE(property.isMember("param"));
            REQUIRE_FALSE(property.isMember("tool"));
        }
    }

    SECTION("a selector is a param; its enum lists the branch names") {
        auto schema = resolveFixture(fixture(
            definitions, R"([{ "base": "fx.mode", "param": true }])"_json));
        REQUIRE_NO_ERROR(schema);

        const auto &params = (*schema)["params"];
        REQUIRE(params.size() == 3u);

        // The selector's own descriptor comes before its branch leaves
        const auto &mode = params[0];
        REQUIRE(mode["field"] == "mode");
        REQUIRE(mode["default"] == "a");
        REQUIRE(mode["enum"].size() == 2u);
        REQUIRE(mode["enum"][0] == "a");
        REQUIRE(mode["enum"][1] == "b");
        REQUIRE(mode["tool"] == true);
        REQUIRE_FALSE((*schema)["properties"][0].isMember("param"));
    }

    SECTION("a whole array is a param; its descriptor carries the item") {
        auto schema = resolveFixture(fixture(
            definitions,
            R"([{ "name": "frames", "type": "array", "title": "Frames",
                  "item": "fx.frame", "param": true }])"_json));
        REQUIRE_NO_ERROR(schema);

        const auto &params = (*schema)["params"];
        REQUIRE(params.size() == 1u);

        const auto &frames = params[0];
        REQUIRE(frames["field"] == "frames");
        REQUIRE(frames["type"] == "array");

        // The item as the schema resolved it: its own name, type and
        // bounds, relative to the array
        REQUIRE(frames["item"]["type"] == "integer");
        REQUIRE(frames["item"]["minimum"] == 0);
        REQUIRE(frames["item"]["path"] == "frames[].frame");
        REQUIRE(frames["item"] == (*schema)["properties"][0]["item"]);
    }

    SECTION("a plain enum (no property sets) may be a param") {
        auto schema = resolveFixture(fixture(
            definitions, R"([{ "base": "fx.choice", "param": true }])"_json));
        REQUIRE_NO_ERROR(schema);
        REQUIRE((*schema)["params"].size() == 1u);
        REQUIRE((*schema)["params"][0]["field"] == "choice");
        REQUIRE((*schema)["params"][0]["enum"].size() == 2u);
    }

    SECTION("tool: false narrows a param to callers; it is stripped") {
        auto schema = resolveFixture(fixture(
            definitions,
            R"([{ "base": "fx.plain", "param": true, "tool": false }])"_json));
        REQUIRE_NO_ERROR(schema);
        REQUIRE((*schema)["params"].size() == 1u);
        REQUIRE((*schema)["params"][0]["tool"] == false);
        REQUIRE_FALSE((*schema)["properties"][0].isMember("tool"));
        REQUIRE_FALSE((*schema)["properties"][0].isMember("param"));
    }

    SECTION("tool: false without param adds nothing; it is stripped") {
        auto schema = resolveFixture(fixture(
            definitions, R"([{ "base": "fx.plain", "tool": false }])"_json));
        REQUIRE_NO_ERROR(schema);
        REQUIRE((*schema)["params"].size() == 0u);
        REQUIRE_FALSE((*schema)["properties"][0].isMember("tool"));
    }
}

//-----------------------------------------------------------------------------
// Branch names and leaf names share one namespace per level
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::levelNamespace") {
    const auto definitions = R"({
        "fx.mode": {
            "type": "string",
            "default": "cloud",
            "enum": {
                "cloud": { "title": "Cloud", "properties": ["fx.host"] },
                "local": { "title": "Local", "properties": ["fx.host"] }
            }
        },
        "fx.host": { "type": "string", "title": "Host" },
        "fx.cloud": { "type": "string", "title": "Cloud" }
    })"_json;

    SECTION("a root leaf colliding with a branch name") {
        auto schema = resolveFixture(
            fixture(definitions, R"(["fx.mode", "fx.cloud"])"_json));
        REQUIRE_ERROR(schema, Ec::InvalidParam, "Duplicate property name cloud");
    }

    SECTION("a root leaf colliding with a hoisted leaf") {
        auto schema = resolveFixture(
            fixture(definitions, R"(["fx.mode", "fx.host"])"_json));
        REQUIRE_ERROR(schema, Ec::InvalidParam, "Duplicate property name host");
    }

    SECTION("per-branch definitions sharing a short name are not hoisted") {
        auto perBranch = definitions;
        perBranch["fx.cloudHost"] = R"({ "base": "fx.host", "name": "host" })"_json;
        perBranch["fx.mode"]["enum"]["cloud"]["properties"] =
            R"(["fx.cloudHost"])"_json;

        auto schema = resolveFixture(fixture(perBranch, R"(["fx.mode"])"_json));
        REQUIRE_NO_ERROR(schema);

        const auto paths = pathsOf(*schema);
        REQUIRE(hasPath(paths, "cloud.host"));
        REQUIRE(hasPath(paths, "local.host"));
        REQUIRE_FALSE(hasPath(paths, "host"));
    }
}

//-----------------------------------------------------------------------------
// Secret and readonly leaves are registered by path for the stored config's
// encrypt/decrypt - a root leaf by its name, a branch leaf by parent.branch.leaf
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::secureParameters") {
    const auto definitions = R"({
        "fx.mode": {
            "type": "string",
            "default": "cloud",
            "enum": {
                "cloud": { "title": "Cloud", "properties": ["fx.apikey", "fx.region"] },
                "local": { "title": "Local", "properties": ["fx.region"] }
            }
        },
        "fx.apikey": { "type": "string", "title": "API key", "secret": true },
        "fx.region": { "type": "string", "title": "Region", "readonly": true },
        "fx.token": { "type": "string", "title": "Token", "secret": true },
        "fx.plain": { "type": "string", "title": "Plain" }
    })"_json;

    auto def = resolveDefinition(
        fixture(definitions, R"(["fx.token", "fx.mode", "fx.plain"])"_json));
    REQUIRE_NO_ERROR(def);
    const auto &secure = def->secureParameters;

    SECTION("a secret root leaf is registered under its name") {
        REQUIRE(secure.count("token") == 1u);
        REQUIRE(secure.at("token") == PARAM_TYPE::SECURE);
    }

    SECTION("a secret leaf inside a branch is registered under its path") {
        REQUIRE(secure.count("cloud.apikey") == 1u);
        REQUIRE(secure.at("cloud.apikey") == PARAM_TYPE::SECURE);
        REQUIRE(secure.count("apikey") == 0u);
    }

    SECTION("a secret inside an array item is a load error") {
        // The encrypt/decrypt walk has no "[]" semantics, so such a value
        // could never be protected: refuse it at load, like "param"
        const auto itemDefs = R"({
            "fx.key": { "type": "string", "title": "Key", "secret": true }
        })"_json;
        auto schema = resolveFixture(fixture(
            itemDefs,
            R"([{ "name": "keys", "type": "array", "item": "fx.key" }])"_json));
        REQUIRE_ERROR(schema, Ec::InvalidParam, "\"secret\" on property key in");
        REQUIRE(schema.ccode().message().contains(
            "is not allowed inside an array item"));
    }

    SECTION("a secret in a selector branch inside an array item is a load error") {
        // The item rule outranks the branch rule: the walk cannot reach a
        // value under "[]" whichever branch is active
        const auto itemDefs = R"({
            "fx.kind": {
                "type": "string",
                "default": "cloud",
                "enum": {
                    "cloud": { "title": "Cloud", "properties": ["fx.key"] },
                    "local": { "title": "Local", "properties": [] }
                }
            },
            "fx.key": { "type": "string", "title": "Key", "secret": true }
        })"_json;
        auto schema = resolveFixture(fixture(
            itemDefs,
            R"([{ "name": "targets", "type": "array", "item": "fx.kind" }])"_json));
        REQUIRE_ERROR(schema, Ec::InvalidParam, "\"secret\" on property key in");
        REQUIRE(schema.ccode().message().contains(
            "is not allowed inside an array item"));
    }

    SECTION("a hoisted readonly leaf is registered once, at the hoisted path") {
        REQUIRE(secure.count("region") == 1u);
        REQUIRE(secure.at("region") == PARAM_TYPE::READONLY);
        REQUIRE(secure.count("cloud.region") == 0u);
        REQUIRE(secure.count("local.region") == 0u);
    }

    SECTION("plain leaves are not registered") {
        REQUIRE(secure.count("plain") == 0u);
        REQUIRE(secure.count("mode") == 0u);
        REQUIRE(secure.size() == 3u);
    }

    SECTION("a {base, ...} override adding secret is registered") {
        auto overridden = resolveDefinition(fixture(
            definitions, R"([{ "base": "fx.plain", "secret": true }])"_json));
        REQUIRE_NO_ERROR(overridden);
        REQUIRE(overridden->secureParameters.at("plain") == PARAM_TYPE::SECURE);
    }
}

//-----------------------------------------------------------------------------
// A node's "credentials" block that declares a type of its own rides the
// schema resolved: its fields expanded like the node's own, each at its path
// from the credential's root. The fields are kept in the keyring, so none is
// the node config's secret or a parameter
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::credentials") {
    const auto definitions = R"({
        "fx.host": { "type": "string", "title": "Host", "required": true },
        "fx.url": { "base": "fx.host", "title": "Server" },
        "fx.auth": {
            "type": "string",
            "title": "Sign in with",
            "default": "key",
            "enum": {
                "key": { "title": "Key", "properties": ["fx.apikey"] },
                "user": { "title": "User", "properties": ["fx.user", "fx.password"] }
            }
        },
        "fx.apikey": { "type": "string", "title": "API key", "secret": true },
        "fx.user": { "type": "string", "title": "User" },
        "fx.password": { "type": "string", "title": "Password", "secret": true },
        "fx.collection": { "type": "string", "title": "Collection" },
        "fx.token": { "type": "string", "title": "Token", "secret": true }
    })"_json;

    const auto properties = R"(["fx.collection", "fx.token"])"_json;

    auto declared = fixture(definitions, properties);
    declared["credentials"] = R"({
        "type": "fixture",
        "label": "Fixture",
        "description": ["A fixture ", "service."],
        "properties": ["fx.url", "fx.auth"],
        "origin": "$url",
        "auth": [{ "type": "header", "name": "authorization", "value": "Bearer $apikey" }],
        "scopes": ["read", { "field": "collection" }]
    })"_json;

    auto def = resolveDefinition(declared);
    REQUIRE_NO_ERROR(def);
    const auto &schema = def->serviceSchema;
    const auto &block = schema["credentials"];

    SECTION(
        "the block rides the schema: the type resolved, the scopes as "
        "authored") {
        REQUIRE(block.isObject());
        CHECK(block["type"] == "fixture");
        CHECK(block["label"] == "Fixture");
        CHECK(block["description"] == "A fixture service.");
        CHECK(block["origin"] == "$url");
        CHECK(block["auth"] == declared["credentials"]["auth"]);
        CHECK(block["scopes"] == declared["credentials"]["scopes"]);
        REQUIRE(block["properties"].size() == 2u);
    }

    SECTION("its fields resolve like the node's, from the credential's root") {
        // The base chain is followed, overrides layered, the name shortened
        const auto &url = block["properties"][0];
        CHECK(url["name"] == "url");
        CHECK(url["path"] == "url");
        CHECK(url["type"] == "string");
        CHECK(url["title"] == "Server");
        CHECK(url["required"] == true);
        CHECK_FALSE(url.isMember("base"));

        // A selector is a leaf; each branch's leaves at branch + leaf
        const auto &auth = block["properties"][1];
        CHECK(auth["path"] == "auth");
        const auto &apikey = auth["enum"]["key"]["properties"][0];
        CHECK(apikey["path"] == "key.apikey");
        CHECK(apikey["secret"] == true);

        std::vector<Text> paths;
        collectPaths(block["properties"], paths);
        CHECK(hasPath(paths, "user.user"));
        CHECK(hasPath(paths, "user.password"));
    }

    SECTION("the node's own properties and params are unchanged") {
        auto plain = resolveFixture(fixture(definitions, properties));
        REQUIRE_NO_ERROR(plain);
        CHECK_FALSE(plain->isMember("credentials"));
        CHECK(schema["properties"] == (*plain)["properties"]);
        CHECK(schema["params"] == (*plain)["params"]);
    }

    SECTION("its secrets are not registered for the node's config") {
        REQUIRE(def->secureParameters.size() == 1u);
        CHECK(def->secureParameters.count("token") == 1u);
    }

    SECTION("a parameter among its fields is a load error") {
        auto flagged = declared;
        flagged["propertyDefinitions"]["fx.user"]["param"] = true;
        auto refused = resolveFixture(flagged);
        REQUIRE_ERROR(refused, Ec::InvalidParam, "\"param\" on property user in");
        REQUIRE(refused.ccode().message().contains(
            "is not allowed on a credential's field"));
    }

    SECTION("a field no definition names is a load error") {
        auto unknown = declared;
        unknown["credentials"]["properties"].append("fx.nosuch");
        REQUIRE_ERROR(resolveFixture(unknown), Ec::InvalidName,
                      "Field name fx.nosuch was not found in");
    }

    SECTION("its names are unique among themselves") {
        auto twice = declared;
        twice["credentials"]["properties"].append("fx.url");
        REQUIRE_ERROR(resolveFixture(twice), Ec::InvalidParam,
                      "Duplicate property name url in");
    }
}

//-----------------------------------------------------------------------------
// Credential types (services.cpp, "Credential types"): the shared ones from
// core/services.credentials.json, a node's block that references one or
// declares its own, and the schema a type is held to
//-----------------------------------------------------------------------------
namespace {

// A fixture node whose credentials block is the given one. The fxdb fields
// are a login type's, its scopes field holding its tiers and databases;
// fxdb.limits is a group holding that field, which is then not at the top
json::Value credentialNode(const json::Value &block) {
    auto node = fixture(R"js({
        "fx.url": { "type": "string", "title": "Server" },
        "fx.apikey": { "type": "string", "title": "Key", "secret": true },
        "fx.scopes": { "type": "array", "title": "Allowed", "item": { "name": "one", "type": "string" } },
        "fx.collection": { "type": "string", "title": "Collection" },
        "fx.grpcUrl": { "type": "string", "title": "gRPC URL" },
        "fxdb.host": { "type": "string", "title": "Host" },
        "fxdb.port": { "type": "integer", "title": "Port" },
        "fxdb.user": { "type": "string", "title": "User" },
        "fxdb.password": { "type": "string", "title": "Password", "secret": true, "trim": false },
        "fxdb.readUser": { "type": "string", "title": "Read-only user" },
        "fxdb.readPassword": { "type": "string", "title": "Read-only password", "secret": true, "trim": false },
        "fxdb.token": { "type": "string", "title": "Token", "secret": true },
        "fxdb.scopes": { "type": "array", "title": "Access and databases",
            "item": { "name": "scope", "type": "string", "title": "Access or database" } },
        "fxdb.limits": { "title": "Limits", "properties": ["fxdb.scopes"] }
    })js"_json,
                        R"js(["fx.collection"])js"_json);
    node["credentials"] = block;
    return node;
}

// A valid type a node declares for itself, which a test breaks one member of
json::Value ownType() {
    return R"js({
        "type": "fixture_own",
        "label": "Own",
        "properties": ["fx.url", "fx.apikey", "fx.scopes"],
        "origin": "$url",
        "auth": [{ "type": "header", "name": "authorization", "value": "Bearer $apikey" }],
        "allow": [{ "url": "^/c/($scopes)(/|$)", "method": ["GET", "POST"] }],
        "deny": [{ "method": "DELETE", "header": { "x-mode": "^admin$" } }],
        "scopes": [{ "field": "collection" }]
    })js"_json;
}

// A valid login type a node declares for itself, which a test breaks one
// member of
json::Value loginType() {
    return R"js({
        "type": "fixture_db",
        "label": "Database",
        "protocol": "postgres",
        "properties": ["fxdb.host", "fxdb.port", "fxdb.user", "fxdb.password",
                       "fxdb.readUser", "fxdb.readPassword", "fxdb.scopes"],
        "origin": { "host": "$host", "port": "$port" },
        "auth": [{ "type": "login", "user": "$user", "password": "$password" }],
        "tiers": { "read": { "user": "$readUser", "password": "$readPassword" } },
        "scopes": ["write", { "field": "collection" }]
    })js"_json;
}

// The error, if any, as text
Text refusal(const Error &ccode) {
    return ccode ? Text{ccode.message()} : Text{};
}

// Writes a fixture directory: file path (relative) -> its JSON text
file::Path writeFixture(
    const char *name,
    std::initializer_list<std::pair<const char *, TextView>> files) {
    const auto root = testPath() / name;
    for (const auto &[relative, text] : files) {
        const auto path = root / relative;
        const auto parent = path.parent();
        if (!file::exists(root)) REQUIRE_NO_ERROR(file::mkdir(root));
        if (!file::exists(parent)) REQUIRE_NO_ERROR(file::mkdir(parent));
        REQUIRE_NO_ERROR(file::put(path, text));
    }
    return root;
}

}  // namespace

TEST_CASE("store::Services::credentialTypes") {
    auto types = IServices::getCredentialTypes();
    REQUIRE_NO_ERROR(types);

    // A node with no credential, walked beside one the walk leaves out, to
    // show the rest still loads. Internal, so the listing other tests walk
    // leaves it out: a fixture loads without its properties expanded
    const auto plainNode = [](const char *type) {
        return _ts(R"js({ "protocol": ")js", type,
                   R"js(://", "title": "Plain", "capabilities": ["internal"], "properties": [] })js");
    };

    SECTION("the shared file loads: the 22 providers of the egress catalog") {
        for (const auto *name : {"openai",
                                 "anthropic",
                                 "gemini",
                                 "mistral",
                                 "xai",
                                 "perplexity",
                                 "deepseek",
                                 "zai",
                                 "moonshot",
                                 "gmi",
                                 "minimax",
                                 "qianfan",
                                 "dashscope",
                                 "nebius",
                                 "openai_compatible",
                                 "cohere",
                                 "rime",
                                 "elevenlabs",
                                 "discord",
                                 "discord_gateway",
                                 "qdrant",
                                 "pipedrive"}) {
            INFO(name);
            REQUIRE(types->isMember(name));
            const auto &type = (*types)[name];
            CHECK(type["type"] == name);
            CHECK(type["label"].isString());
            CHECK(type["description"].isString());
            // An origin, or the regions a connection picks among
            CHECK((type["origin"].isString() || type["regions"].isArray()));
            CHECK(type["auth"].isArray());
            REQUIRE(type["properties"].isArray());
            for (const auto &field : type["properties"])
                CHECK(field["path"].isString());
        }
    }

    SECTION("a shared type comes back resolved") {
        const auto &openai = (*types)["openai"];
        CHECK(openai["label"] == "OpenAI");
        CHECK(openai["origin"] == "https://api.openai.com");
        CHECK(openai["clientBase"] == "/v1");
        CHECK(openai["usage"] == "openai");
        CHECK(openai["includeUsage"] == true);
        REQUIRE(openai["auth"].size() == 1u);
        CHECK(openai["auth"][0]["type"] == "header");
        CHECK(openai["auth"][0]["name"] == "authorization");
        CHECK(openai["auth"][0]["value"] == "Bearer $apikey");
        REQUIRE(openai["properties"].size() == 1u);
        const auto &apikey = openai["properties"][0];
        CHECK(apikey["name"] == "apikey");
        CHECK(apikey["path"] == "apikey");
        CHECK(apikey["secret"] == true);
        CHECK(apikey["title"] == "API key");
        CHECK(apikey["required"] == true);

        // An OpenAI-compatible server may take no key: its own apikey is
        // not required, and its one placement is left out without one
        const auto &compatible = (*types)["openai_compatible"];
        CHECK(compatible["origin"] == "$url");
        REQUIRE(compatible["auth"].size() == 1u);
        CHECK(compatible["auth"][0] ==
              R"js({ "type": "header", "name": "authorization",
                     "value": "Bearer $apikey", "optional": true })js"_json);
        REQUIRE(compatible["properties"].size() == 2u);
        CHECK(compatible["properties"][0]["path"] == "url");
        CHECK(compatible["properties"][0]["required"] == true);
        const auto &optionalKey = compatible["properties"][1];
        CHECK(optionalKey["name"] == "apikey");
        CHECK(optionalKey["path"] == "apikey");
        CHECK(optionalKey["secret"] == true);
        CHECK(optionalKey["title"] == "API key");
        CHECK_FALSE(optionalKey.isMember("required"));

        const auto &qdrant = (*types)["qdrant"];
        CHECK(qdrant["origin"] == "$url");
        REQUIRE(qdrant["properties"].size() == 4u);
        CHECK(qdrant["properties"][0]["path"] == "url");
        CHECK(qdrant["properties"][1]["path"] == "apikey");
        // A keyless Qdrant: its key is not required, and its placement is optional
        CHECK(qdrant["properties"][1]["secret"] == true);
        CHECK_FALSE(qdrant["properties"][1].isMember("required"));
        CHECK(qdrant["auth"][0]["optional"] == true);
        CHECK(qdrant["properties"][2]["path"] == "scopes");
        CHECK(qdrant["properties"][2]["item"]["path"] == "scopes[].collection");
        // A private CA, trusted beside the usual roots
        CHECK(qdrant["properties"][3]["path"] == "caCertificate");
        CHECK(qdrant["tls"] == R"js({ "ca": "$caCertificate" })js"_json);
        REQUIRE(qdrant["allow"].size() == 2u);
        CHECK(qdrant["allow"][0]["url"] == "^/collections/($scopes)(/|$)");
        // The server's version, at exactly GET /
        CHECK(qdrant["allow"][1] == R"js({ "url": "^/$", "method": "GET" })js"_json);

        // Its body targets pass through as authored
        CHECK(qdrant["bodyTargets"] == R"js([
            { "url": "^/collections/[^/]+/points/query/?$", "method": "POST",
              "paths": ["/lookup_from/collection", "/prefetch*/lookup_from/collection"] },
            { "url": "^/collections/[^/]+/?$", "method": "PUT", "paths": ["/init_from/collection"] }
        ])js"_json);

        const auto &gateway = (*types)["discord_gateway"]["auth"][0];
        CHECK(gateway["type"] == "frame");
        CHECK(gateway["pointer"] == "/d/token");
        CHECK(gateway["when"]["/op"] == R"js([2, 6])js"_json);

        // Pipedrive's token goes in a header, never the URL (R269)
        CHECK((*types)["pipedrive"]["auth"] ==
              R"js([{ "type": "header", "name": "x-api-token", "value": "$apikey" }])js"_json);
    }

    SECTION("the shared types with regions and host templates (R269)") {
        // Two regions each, the first the type's origin before it had them
        const auto &qianfan = (*types)["qianfan"];
        CHECK_FALSE(qianfan.isMember("origin"));
        CHECK_FALSE(qianfan.isMember("clientBase"));
        CHECK(qianfan["regions"] == R"js([
            { "id": "china", "label": "China (mainland)", "origin": "https://qianfan.baidubce.com/v2" },
            { "id": "global", "label": "International", "origin": "https://api.baiduqianfan.ai/v1" }
        ])js"_json);
        REQUIRE(qianfan["properties"].size() == 2u);
        CHECK(qianfan["properties"][0]["path"] == "apikey");
        CHECK(qianfan["properties"][1] == R"js({
            "name": "region", "path": "region", "type": "string", "title": "Region",
            "enum": [["china", "China (mainland)"], ["global", "International"]], "default": "china"
        })js"_json);
        for (const auto &[name, first, second] :
             std::vector<std::tuple<const char *, const char *, const char *>>{
                 {"zai", "https://api.z.ai", "https://open.bigmodel.cn"},
                 {"moonshot", "https://api.moonshot.ai", "https://api.moonshot.cn"},
                 {"minimax", "https://api.minimax.io", "https://api.minimaxi.com"}}) {
            INFO(name);
            const auto &type = (*types)[name];
            REQUIRE(type["regions"].size() == 2u);
            CHECK(type["regions"][0u]["id"] == "global");
            CHECK(type["regions"][0u]["origin"] == first);
            CHECK(type["regions"][1u]["id"] == "china");
            CHECK(type["regions"][1u]["origin"] == second);
            CHECK(type["properties"][1]["default"] == "global");
        }
        CHECK((*types)["zai"]["clientBase"] == "/api/paas/v4");

        // A company's own subdomain, and a deployment's host of up to three labels
        const auto &pipedrive = (*types)["pipedrive"];
        CHECK(pipedrive["origin"] == "https://$company.pipedrive.com");
        CHECK(pipedrive["hostLabels"] == 1);
        CHECK(pipedrive["clientBase"] == "/api");
        REQUIRE(pipedrive["properties"].size() == 2u);
        CHECK(pipedrive["properties"][0]["path"] == "company");
        CHECK(pipedrive["properties"][0]["default"] == "api");
        CHECK(pipedrive["properties"][0]["title"] == "Company domain");
        const auto &gmi = (*types)["gmi"];
        CHECK(gmi["origin"] == "https://$deployment.gmi-serving.com");
        CHECK(gmi["hostLabels"] == 3);
        CHECK(gmi["properties"][0]["path"] == "deployment");
        CHECK(gmi["properties"][0]["default"] == "api");

        // "region" is the engine's on a type with regions only: S3's own
        // region field, the one requests are signed for, is untouched
        const auto &s3 = (*types)["s3"];
        CHECK_FALSE(s3.isMember("regions"));
        CHECK(s3["origin"] == "$endpoint");
        bool found = false;
        for (const auto &field : s3["properties"])
            if (field["path"] == "region") {
                found = true;
                CHECK(field["default"] == "us-east-1");
                CHECK_FALSE(field.isMember("enum"));
            }
        CHECK(found);
    }

    SECTION("the shared login types load: PostgreSQL, MySQL and MariaDB") {
        // Each type's shared database fields in order, the scopes field last.
        // All three take a client certificate, its key and the key's
        // password (R121 store_postgres items 6 and 10); PostgreSQL also
        // takes libpq's options and target_session_attrs (item 17)
        const std::vector<const char *> client{
            "host",        "port",        "user",    "password",
            "readUser",    "readPassword", "sslmode", "sslrootcert",
            "sslcert",     "sslkey",      "sslpassword"};
        const auto pathsOf = [&](const char *name) {
            std::vector<const char *> paths = client;
            if (std::string(name) == "postgres") {
                paths.push_back("options");
                paths.push_back("targetSessionAttrs");
            }
            paths.push_back("scopes");
            return paths;
        };
        for (const auto *name : {"postgres", "mysql", "mariadb"}) {
            INFO(name);
            REQUIRE(types->isMember(name));
            const auto paths = pathsOf(name);
            const auto &type = (*types)[name];
            CHECK(type["type"] == name);
            CHECK(type["protocol"] == name);
            CHECK(type["description"].isString());
            CHECK(type["origin"] ==
                  R"js({ "host": "$host", "port": "$port" })js"_json);
            CHECK(type["auth"] == R"js([
                { "type": "login", "user": "$user", "password": "$password" }
            ])js"_json);
            CHECK(type["tiers"] == R"js({
                "read": { "user": "$readUser", "password": "$readPassword" }
            })js"_json);
            for (const auto *key : {"allow", "deny", "bodyTargets", "usage",
                                    "includeUsage", "clientBase"})
                CHECK_FALSE(type.isMember(key));

            // The shared database fields, the passwords secret, and the
            // scopes field a list of free text: the tiers and the databases
            size_t at = 0;
            for (const auto &field : type["properties"]) {
                REQUIRE(at < paths.size());
                CHECK(field["path"] == paths[at]);
                ++at;
            }
            CHECK(at == paths.size());
            CHECK(type["properties"][3]["secret"] == true);
            CHECK(type["properties"][5]["secret"] == true);
            CHECK(type["properties"][6]["default"] == "prefer");
            // The root certificate: free text, not secret, a textarea
            CHECK(type["properties"][7]["path"] == "sslrootcert");
            CHECK_FALSE(type["properties"][7].isMember("secret"));
            // The client certificate is not secret; its key and the key's
            // password are
            CHECK_FALSE(type["properties"][8].isMember("secret"));
            CHECK(type["properties"][9]["secret"] == true);
            CHECK(type["properties"][10]["secret"] == true);
            const auto last = type["properties"].size() - 1;
            const auto &scopes = type["properties"][last];
            CHECK(scopes["type"] == "array");
            CHECK(scopes["title"] == "Access and databases");
            CHECK(scopes["item"]["type"] == "string");
            CHECK(scopes["item"]["path"] == "scopes[].scope");
            CHECK_FALSE(scopes["item"].isMember("enum"));
        }
        CHECK((*types)["postgres"]["label"] == "PostgreSQL");
        CHECK((*types)["mysql"]["label"] == "MySQL");
        CHECK((*types)["mariadb"]["label"] == "MariaDB");
    }

    SECTION(
        "the shared file loads: the API-key tool types (R290), each with its "
        "origin, key header, client base and allow rules") {
        struct Tool {
            const char *name;
            const char *origin;
            const char *header;
            const char *value;
            const char *clientBase;  // "" for none
            json::Value allow;       // the allow list, as authored
        };
        const Tool tools[] = {
            {"exa", "https://api.exa.ai", "x-api-key", "$apikey", "",
             R"js([{ "url": "^/search$", "method": "POST" }])js"_json},
            {"tavily", "https://api.tavily.com", "authorization",
             "Bearer $apikey", "",
             R"js([{ "url": "^/search$", "method": "POST" }])js"_json},
            {"crustdata", "https://api.crustdata.com", "authorization",
             "Bearer $apikey", "",
             R"js([{ "url": "^/(company|person)/search$", "method": "POST" }])js"_json},
            {"firecrawl", "https://api.firecrawl.dev", "authorization",
             "Bearer $apikey", "",
             R"js([{ "url": "^/v2/(scrape|map)$", "method": "POST" }])js"_json},
            {"apify", "https://api.apify.com", "authorization",
             "Bearer $apikey", "/v2",
             R"js([{ "url": "^/v2/actors/[^/]+/runs$", "method": "POST" },
                   { "url": "^/v2/actors/[^/]+$", "method": "GET" },
                   { "url": "^/v2/actor-runs/[^/]+(/log)?$", "method": "GET" },
                   { "url": "^/v2/datasets/[^/]+/items$", "method": "GET" }])js"_json},
            {"reducto", "https://platform.reducto.ai", "authorization",
             "Bearer $apikey", "",
             R"js([{ "url": "^/(upload|parse)$", "method": "POST" }])js"_json},
            {"twelvelabs", "https://api.twelvelabs.io", "x-api-key", "$apikey",
             "/v1.3",
             R"js([{ "url": "^/v1\\.3/(indexes|tasks|analyze)$", "method": "POST" },
                   { "url": "^/v1\\.3/tasks/[^/]+$", "method": "GET" },
                   { "url": "^/v1\\.3/indexes/[^/]+$", "method": "DELETE" }])js"_json},
            // The raw key, with no Bearer: what Bland's API takes
            {"bland", "https://api.bland.ai", "authorization", "$apikey", "/v1",
             R"js([{ "url": "^/v1/calls$", "method": "POST" },
                   { "url": "^/v1/calls/[^/]+$", "method": "GET" },
                   { "url": "^/v1/calls/[^/]+/analyze$", "method": "POST" }])js"_json},
            {"v0", "https://api.v0.dev", "authorization", "Bearer $apikey",
             "/v1",
             R"js([{ "url": "^/v1/chats$", "method": "POST" },
                   { "url": "^/v1/chats/[^/]+/messages$", "method": "POST" }])js"_json},
        };
        for (const auto &tool : tools) {
            INFO(tool.name);
            REQUIRE(types->isMember(tool.name));
            const auto &type = (*types)[tool.name];
            CHECK(type["type"] == tool.name);
            CHECK(type["label"].isString());
            CHECK(type["description"].isString());
            CHECK(type["origin"] == tool.origin);
            REQUIRE(type["auth"].size() == 1u);
            CHECK(type["auth"][0]["type"] == "header");
            CHECK(type["auth"][0]["name"] == tool.header);
            CHECK(type["auth"][0]["value"] == tool.value);
            if (*tool.clientBase)
                CHECK(type["clientBase"] == tool.clientBase);
            else
                CHECK_FALSE(type.isMember("clientBase"));
            CHECK(type["allow"] == tool.allow);
            CHECK_FALSE(type.isMember("deny"));
            CHECK_FALSE(type.isMember("usage"));

            // The one shared API key field, secret and required; reducto
            // and twelvelabs also take a connection's own endpoint
            // (customOrigin), a plain field
            const bool custom = Text{tool.name} == "reducto" ||
                                Text{tool.name} == "twelvelabs";
            REQUIRE(type["properties"].size() == (custom ? 2u : 1u));
            CHECK(type["properties"][0]["path"] == "apikey");
            CHECK(type["properties"][0]["secret"] == true);
            CHECK(type["properties"][0]["required"] == true);
            if (custom) {
                CHECK(type["properties"][1]["path"] == "customEndpoint");
                CHECK_FALSE(type["properties"][1].isMember("secret"));
                CHECK(type["customOrigin"] == "$customEndpoint");
            } else
                CHECK_FALSE(type.isMember("customOrigin"));
        }
    }

    SECTION("a node that references a shared type carries it resolved") {
        auto def = resolveDefinition(credentialNode(
            R"js({ "type": "qdrant", "scopes": [{ "field": "collection" }] })js"_json));
        REQUIRE_NO_ERROR(def);
        const auto &block = def->serviceSchema["credentials"];
        CHECK(block["type"] == "qdrant");
        CHECK(block["label"] == "Qdrant");
        CHECK(block["description"] == (*types)["qdrant"]["description"]);
        CHECK(block["origin"] == "$url");
        CHECK(block["auth"] == (*types)["qdrant"]["auth"]);
        CHECK(block["allow"] == (*types)["qdrant"]["allow"]);
        CHECK(block["properties"] == (*types)["qdrant"]["properties"]);
        CHECK(block["scopes"] == R"js([{ "field": "collection" }])js"_json);

        // The node's own properties are its own
        REQUIRE(def->serviceSchema["properties"].size() == 1u);
        CHECK(def->serviceSchema["properties"][0]["path"] == "collection");
        CHECK(def->secureParameters.empty());
    }

    SECTION("a node that declares a type of its own carries it resolved") {
        auto def = resolveDefinition(credentialNode(ownType()));
        REQUIRE_NO_ERROR(def);
        const auto &block = def->serviceSchema["credentials"];
        CHECK(block["type"] == "fixture_own");
        CHECK(block["label"] == "Own");
        CHECK(block["allow"] == ownType()["allow"]);
        CHECK(block["deny"] == ownType()["deny"]);
        REQUIRE(block["properties"].size() == 3u);
        CHECK(block["properties"][2]["path"] == "scopes");
        CHECK(block["scopes"] == ownType()["scopes"]);
    }

    SECTION("a reference names a shared type and nothing else") {
        auto unknown = resolveDefinition(
            credentialNode(R"js({ "type": "fixture_none" })js"_json));
        REQUIRE_ERROR(unknown, Ec::InvalidParam,
                      "references the type fixture_none");

        auto extra = resolveDefinition(
            credentialNode(R"js({ "type": "qdrant", "bogus": 1 })js"_json));
        REQUIRE_ERROR(extra, Ec::InvalidParam,
                      "has the unknown member \"bogus\"");

        auto badName = resolveDefinition(
            credentialNode(R"js({ "type": "Qdrant" })js"_json));
        REQUIRE_ERROR(badName, Ec::InvalidParam, "names no \"type\"");
    }

    SECTION(
        "a type's test is one fixed request of a form the proxy can send, "
        "as the shared case table says") {
        // R344 group 4b: this parser and the proxy's (credential_types.py
        // _read_test) take and refuse the same tests with the same words,
        // from testdata/contracts/type_test_cases.json (synced into the
        // datasets folder); whether the type's own rules permit a test is
        // the proxy's alone
        auto contents =
            file::fetchString(datasetsPath() / "type_test_cases.json");
        REQUIRE(contents);
        auto table = json::parse(*contents);
        REQUIRE_NO_ERROR(table);
        const auto &reasons = (*table)["reasons"];
        const auto &cases = (*table)["cases"];
        REQUIRE(cases.size() > 50);

        for (const auto &one : cases) {
            const auto name = one["name"].asString();
            INFO(name);
            auto type = ownType();
            // The proxy's half judges a test against rules: here they let
            // every table path through for the target it is run for, and
            // name $scopes, as a scoped test's type must (R374) - the
            // proxy's TABLE_ALLOW (test_credential_types.py)
            type["allow"] = json::parse(R"js([{ "url": "^/($scopes)(/|$)" },
                                              { "url": "^/c/($scopes)(/|$)" }])js")
                                .value();
            type.removeMember("deny");
            if (one["transport"].asString() == "grpc") {
                type["transport"] = "grpc";
                type["grpcServices"] =
                    json::parse(
                        R"js(["p.S", "milvus.proto.milvus.MilvusService"])js")
                        .value();
                type.removeMember("allow");
                type.removeMember("scopes");
                type["properties"] =
                    json::parse(R"js(["fx.url", "fx.apikey"])js").value();
            }
            type["test"] = one["test"];
            auto resolved = resolveDefinition(credentialNode(type));
            if (one["refused"].isNull()) {
                REQUIRE_NO_ERROR(resolved);
                continue;
            }
            auto reason = reasons[one["refused"].asString()].asString();
            if (const auto at = reason.find("{member}");
                at != std::string::npos)
                reason.replace(at, 8, one["member"].asString());
            REQUIRE_ERROR(resolved, Ec::InvalidParam, _ts("test: ", reason));
        }
    }

    SECTION("a node's needs names what it needs of its database") {
        // What the node needs of its database (pgvector), which its
        // connection's Test checks: the engine checks the list's shape; the
        // server whether the type can meet it (task_credentials._read_needs)
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(
            R"js({ "type": "qdrant", "needs": ["pgvector"] })js"_json)));
        for (
            const auto *block : {
                R"js({ "type": "qdrant", "needs": "pgvector" })js",
                R"js({ "type": "qdrant", "needs": ["postgis"] })js",
                R"js({ "type": "qdrant", "needs": ["pgvector", "pgvector"] })js",
                R"js({ "type": "qdrant", "needs": [7] })js",
            }) {
            INFO(block);
            auto refused =
                resolveDefinition(credentialNode(json::parse(block).value()));
            REQUIRE_ERROR(refused, Ec::InvalidParam,
                          "has \"needs\" that are not a list of what the node "
                          "needs of its database, each once: pgvector");
        }
    }

    SECTION("a node's carry is checked in the server's words") {
        // What the node keys its own state by beside its connection (R379).
        // The server's CARRY_TAKEN and CARRY_REFUSED (modules/task
        // test_credentials.py) are the same lists, and its _read_carry
        // refuses each in these words. The engine checks the node (its
        // closed list, CarryProviders: db_hotdata) and the shape: which of
        // the type's fields a "$field" may name, and that the digest reads
        // more than secret fields, are the server's
        const auto withCarry = [](const json::Value &carry,
                                  const char *provider = "db_hotdata") {
            auto block = R"js({ "type": "qdrant" })js"_json;
            block["carry"] = carry;
            auto node = credentialNode(block);
            node["protocol"] = _ts(provider, "://");
            return node;
        };
        const std::vector<json::Value> taken{
            R"js({ "digest": ["$apikey", "collection"], "length": 8 })js"_json,
            R"js({ "digest": ["$url", "collection"], "length": 16 })js"_json,
            R"js({ "digest": ["$apikey", "$url", "collection"], "defaults": {}, "length": 16 })js"_json,
            R"js({ "digest": ["$url", "collection"], "defaults": { "$url": "", "collection": "docs" },
                   "length": 12 })js"_json,
            R"js({ "digest": ["$apikey", "$url", "a", "b", "c", "d", "e", "f"], "length": 16 })js"_json,
        };
        for (const auto &carry : taken) {
            INFO(carry.toStyledString());
            REQUIRE_NO_ERROR(resolveDefinition(withCarry(carry)));
        }

        const std::string form =
            "has a \"carry\" that is not an object of \"digest\", \"length\" "
            "and, optionally, \"defaults\"";
        const std::string digest =
            "has a \"carry\" whose \"digest\" is not a list of 1 to 8 items, "
            "each once: \"$field\", a field of the connection, or \"key\", a "
            "key of the node's config";
        const std::string defaults =
            "has a \"carry\" whose \"defaults\" is not an object of its "
            "digest's items to text";
        const std::string length =
            "has a \"carry\" whose \"length\" is not a whole number from 8 to "
            "16";

        // Another node: refused whatever its carry, naming the one that may
        const auto other = resolveDefinition(withCarry(
            R"js({ "digest": ["$url", "collection"], "length": 16 })js"_json,
            "qdrant"));
        REQUIRE_ERROR(other, Ec::InvalidParam,
                      "has a \"carry\", which only db_hotdata may declare");
        // The logical type's case is ignored, as every lookup of it ignores it
        REQUIRE_NO_ERROR(resolveDefinition(withCarry(
            R"js({ "digest": ["$url"], "length": 16 })js"_json, "DB_Hotdata")));

        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js("$url")js"_json, form},
            {R"js(["$url"])js"_json, form},
            {R"js(null)js"_json, form},
            {R"js({ "digest": ["$url"], "length": 16, "salt": "x" })js"_json, form},
            {R"js({ "length": 16 })js"_json, digest},
            {R"js({ "digest": "$url", "length": 16 })js"_json, digest},
            {R"js({ "digest": [], "length": 16 })js"_json, digest},
            {R"js({ "digest": ["a", "b", "c", "d", "e", "f", "g", "h", "i"], "length": 16 })js"_json, digest},
            {R"js({ "digest": ["$url", "$url"], "length": 16 })js"_json, digest},
            {R"js({ "digest": [7], "length": 16 })js"_json, digest},
            {R"js({ "digest": ["$"], "length": 16 })js"_json, digest},
            {R"js({ "digest": [""], "length": 16 })js"_json, digest},
            {R"js({ "digest": ["$$url"], "length": 16 })js"_json, digest},
            {R"js({ "digest": ["1url"], "length": 16 })js"_json, digest},
            {R"js({ "digest": ["parameters.url"], "length": 16 })js"_json, digest},
            {R"js({ "digest": ["$url"], "defaults": null, "length": 16 })js"_json, defaults},
            {R"js({ "digest": ["$url"], "defaults": ["x"], "length": 16 })js"_json, defaults},
            {R"js({ "digest": ["$url"], "defaults": { "collection": "x" }, "length": 16 })js"_json, defaults},
            {R"js({ "digest": ["$url"], "defaults": { "$url": 7 }, "length": 16 })js"_json, defaults},
            {R"js({ "digest": ["$url"] })js"_json, length},
            {R"js({ "digest": ["$url"], "length": 7 })js"_json, length},
            {R"js({ "digest": ["$url"], "length": 17 })js"_json, length},
            {R"js({ "digest": ["$url"], "length": 64 })js"_json, length},
            {R"js({ "digest": ["$url"], "length": "16" })js"_json, length},
            {R"js({ "digest": ["$url"], "length": 16.0 })js"_json, length},
            {R"js({ "digest": ["$url"], "length": true })js"_json, length},
            {R"js({ "digest": ["$url"], "length": null })js"_json, length},
        };
        for (const auto &[carry, refusal] : refused) {
            INFO(carry.toStyledString());
            REQUIRE_ERROR(resolveDefinition(withCarry(carry)), Ec::InvalidParam,
                          refusal);
        }

        // A referencing block's alone, as "needs" is: a block that declares
        // a type of its own has no such member
        // (db_hotdata's own, too)
        auto own = ownType();
        own["carry"] = R"js({ "digest": ["$url"], "length": 16 })js"_json;
        auto ownNode = credentialNode(own);
        ownNode["protocol"] = "db_hotdata://";
        REQUIRE_ERROR(resolveDefinition(ownNode), Ec::InvalidParam,
                      "declares a type that has the unknown member \"carry\"");

        // A digest of one secret field alone is the server's to refuse: the
        // engine cannot tell a secret field from a plain one, so it takes it
        REQUIRE_NO_ERROR(resolveDefinition(
            withCarry(R"js({ "digest": ["$apikey"], "length": 16 })js"_json)));
    }

    SECTION("a node's matches pairs a connection field with a config path") {
        // azure's account label and its connection's account (R344 A2): the
        // server compares them; the engine takes the member and checks its
        // shape
        auto taken = resolveDefinition(credentialNode(
            R"js({ "type": "qdrant", "matches": { "url": "parameters.url" } })js"_json));
        REQUIRE_NO_ERROR(taken);

        for (const auto *block : {
                 R"js({ "type": "qdrant", "matches": "url" })js",
                 R"js({ "type": "qdrant", "matches": {} })js",
                 R"js({ "type": "qdrant", "matches": { "url": "" } })js",
                 R"js({ "type": "qdrant", "matches": { "url": "   " } })js",
                 R"js({ "type": "qdrant", "matches": { "url": 7 } })js",
             }) {
            INFO(block);
            auto refused =
                resolveDefinition(credentialNode(json::parse(block).value()));
            REQUIRE_ERROR(refused, Ec::InvalidParam, "has \"matches\"");
        }
    }

    SECTION("a node that declares a shared type again is refused") {
        auto again = ownType();
        again["type"] = "openai";
        auto refused = resolveDefinition(credentialNode(again));
        REQUIRE_ERROR(
            refused, Ec::InvalidParam,
            "The credential type openai is declared by the shared file");
        CHECK(refusal(refused.ccode()).contains("services.credentials.json"));
        CHECK(refusal(refused.ccode()).contains("fixture/services.json"));
    }

    SECTION("a type's schema is checked") {
        // Each breaks one member of a valid type; the refusal says what
        const std::vector<std::pair<json::Value, const char *>> broken{
            {R"js({ "label": null })js"_json, "has no \"label\""},
            {R"js({ "bogus": 1 })js"_json, "has the unknown member \"bogus\""},
            {R"js({ "description": { "a": 1 } })js"_json,
             "\"description\" that is not text"},
            {R"js({ "properties": [] })js"_json, "lists no \"properties\""},
            {R"js({ "properties": [{ "name": "url" }] })js"_json,
             "\"properties\" that are not property definition names"},
            {R"js({ "origin": null })js"_json, "has no \"origin\""},
            {R"js({ "origin": "https://api.example.com/v1" })js"_json,
             "has an origin that is neither"},
            {R"js({ "origin": "https://user@api.example.com" })js"_json,
             "has an origin that is neither"},
            {R"js({ "origin": "https://api.example.com:0" })js"_json,
             "has an origin that is neither"},
            {R"js({ "origin": "ftp://api.example.com" })js"_json,
             "has an origin that is neither"},
            {R"js({ "origin": "http://api.example.com" })js"_json,
             "is plain http"},
            {R"js({ "origin": "$url/v1" })js"_json,
             "has an origin that is neither"},
            {R"js({ "origin": "$nope" })js"_json,
             "reads $nope, which is none of its fields"},
            {R"js({ "auth": [] })js"_json, "lists no \"auth\""},
            {R"js({ "auth": [{ "type": "cookie", "value": "$apikey" }] })js"_json,
             "not header, query, url, frame or sign"},
            {R"js({ "auth": [{ "type": "header", "value": "$apikey" }] })js"_json,
             "names no header"},
            {R"js({ "auth": [{ "type": "header", "name": "a b", "value": "$apikey" }] })js"_json,
             "names no header"},
            {R"js({ "auth": [{ "type": "query", "name": "k", "value": "$apikey", "prefix": "x" }] })js"_json,
             "has the unknown member \"prefix\""},
            {R"js({ "auth": [{ "type": "header", "name": "a", "value": "Bearer $" }] })js"_json,
             "has a \"$\" that names no field"},
            {R"js({ "auth": [{ "type": "header", "name": "a", "value": "Bearer ${apikey}" }] })js"_json,
             "has a \"$\" that names no field"},
            {R"js({ "auth": [{ "type": "header", "name": "a", "value": "Bearer $nope" }] })js"_json,
             "reads $nope, which is none of its fields"},
            {R"js({ "auth": [{ "type": "frame", "pointer": "/d/token", "value": "$apikey" }] })js"_json,
             "says in no \"when\""},
            {R"js({ "auth": [{ "type": "frame", "pointer": "d", "value": "$apikey", "when": { "/op": [2] } }] })js"_json,
             "names no JSON pointer"},
            {R"js({ "auth": [{ "type": "sign", "sign": "AWS" }] })js"_json,
             "names no signer"},
            {R"js({ "auth": [{ "type": "sign", "sign": "aws-sigv4", "values": { "key": "$nope" } }] })js"_json,
             "reads $nope"},
            {R"js({ "allow": {} })js"_json, "is not a list of rules"},
            {R"js({ "allow": [{}] })js"_json,
             "a rule that is not {url, method, header, query, queryNames}"},
            {R"js({ "allow": [{ "path": "^/" }] })js"_json,
             "has a rule with the unknown member \"path\""},
            {R"js({ "allow": [{ "url": "/c/($scopes)" }] })js"_json,
             "is not anchored"},
            {R"js({ "allow": [{ "url": "^/a|/b" }] })js"_json,
             "has an alternative outside a group"},
            {R"js({ "allow": [{ "url": "^/(a)\\1" }] })js"_json,
             "uses a backreference"},
            {R"js({ "allow": [{ "url": "^/(?=a)" }] })js"_json,
             "uses a (? form other than (?:"},
            {R"js({ "allow": [{ "url": "^/c/$scopes" }] })js"_json,
             "must hold $scopes as a whole group"},
            {R"js({ "allow": [{ "url": "^/c/(x$scopes)" }] })js"_json,
             "must hold $scopes as a whole group"},
            {R"js({ "allow": [{ "url": "^/c/[$scopes]" }] })js"_json,
             "must hold $scopes as a whole group"},
            {R"js({ "allow": [{ "url": "^/c/($apikey)" }] })js"_json,
             "a rule may name only $scopes"},
            {R"js({ "allow": [{ "url": "^/c/(" }] })js"_json,
             "leaves a group or a class open"},
            {R"js({ "allow": [{ "url": "^/c/[z-a]" }] })js"_json,
             "has a url \"^/c/[z-a]\" has a reversed range z-a in a class"},
            // A range ending in a class escape: the grammar refuses it
            // (patternGrammar) before any library is asked
            {R"js({ "allow": [{ "url": "^/c/[a-\\d]" }] })js"_json,
             "has a url \"^/c/[a-\\d]\" has a range with a class escape "
             "such as \\d at one end"},
            {R"js({ "deny": [{ "method": "delete" }] })js"_json,
             "upper-case METHOD"},
            {R"js({ "deny": [{ "method": [] }] })js"_json,
             "not a METHOD or a list of them"},
            {R"js({ "deny": [{ "header": { "x-mode": "admin" } }] })js"_json,
             "is not anchored"},
            {R"js({ "deny": [{ "header": { "x mode": "^admin" } }] })js"_json,
             "which is no header name"},
            {R"js({ "deny": [{ "query": [] }] })js"_json,
             "has a query that is not {<name>: <regex>}"},
            {R"js({ "deny": [{ "query": { "a b": "^x" } }] })js"_json,
             "which is no parameter name"},
            {R"js({ "deny": [{ "query": { "comp": "acl" } }] })js"_json,
             "is not anchored"},
            {R"js({ "allow": [{ "url": "^/", "query": { "c": "^($scopes)$" } }] })js"_json,
             "has a query parameter c that names $scopes"},
            {R"js({ "deny": [{ "queryNames": "acl" }] })js"_json,
             "is not anchored"},
            {R"js({ "deny": [{ "queryNames": "^($scopes)$" }] })js"_json,
             "has queryNames that names $scopes"},
            {R"js({ "deny": [{ "queryNames": ["^acl$"] }] })js"_json,
             "has queryNames"},
            {R"js({ "includeUsage": true })js"_json,
             "has \"includeUsage\", which the proxy does for the openai usage "
             "parser only"},
            {R"js({ "usage": "Open AI" })js"_json,
             "\"usage\" that names no usage parser the proxy runs"},
            {R"js({ "authorize": 1 })js"_json,
             "\"authorize\" that names no built-in"},
            {R"js({ "clientBase": "v1" })js"_json,
             "\"clientBase\" that is not a path"},
            {R"js({ "scopes": "collection" })js"_json,
             "\"scopes\" that are not a list"},
            // What the egress proxy refuses (credential_types.py, rules.py)
            {R"js({ "allow": [] })js"_json,
             "names no rule - leave \"allow\" out to allow every request"},
            {R"js({ "deny": [{ "header": { "x-mode": "^($scopes)$" } }] })js"_json,
             "has a header x-mode that names $scopes, which stands only in a "
             "url"},
            {R"js({ "allow": [{ "url": "^/c/", "header": { "x-c": "^(?:$scopes)$" } }] })js"_json,
             "has a header x-c that names $scopes"},
            {R"js({ "auth": [{ "type": "url", "value": "bot$apikey" }] })js"_json,
             "has the url value \"bot$apikey\", which is not a path prefix "
             "starting with \"/\""},
            {R"js({ "auth": [{ "type": "url", "value": "/bot$apikey?x=1" }] })js"_json,
             "which is not a path prefix starting with \"/\" and holding no ? "
             "or #"},
            {R"js({ "auth": [{ "type": "url", "value": "/a$apikey" }, { "type": "url", "value": "/b$apikey" }] })js"_json,
             "has more than one url placement"},
            {R"js({ "auth": [{ "type": "frame", "pointer": "/d/token", "value": "$apikey", "when": { "/op": [2] } },
                             { "type": "header", "name": "a", "value": "$apikey" }] })js"_json,
             "takes its credential in a frame and somewhere else"},
            {R"js({ "auth": [{ "type": "header", "name": "Host", "value": "$apikey" }] })js"_json,
             "names the header \"Host\", which the proxy writes itself"},
            {R"js({ "auth": [{ "type": "header", "name": "X-RR-Credential", "value": "$apikey" }] })js"_json,
             "names the header \"X-RR-Credential\", which the proxy writes "
             "itself"},
            {R"js({ "auth": [{ "type": "header", "name": "proxy-authorization", "value": "$apikey" }] })js"_json,
             "which the proxy writes itself"},
            {R"js({ "auth": [{ "type": "frame", "pointer": "/d/token", "value": "$apikey", "when": { "/op": [2] } }] })js"_json,
             "takes its credential in a frame, so its origin is a fixed "
             "https://host[:port], not a \"$field\""},
            {R"js({ "clientBase": "/v1 beta" })js"_json,
             "\"clientBase\" that is not a path starting with / and holding no "
             "space, ? or #"},
            {R"js({ "clientBase": "/v1?x=1" })js"_json,
             "holding no space, ? or #"},
            {R"js({ "clientBase": "/v1#x" })js"_json,
             "holding no space, ? or #"},
            {R"js({ "clientBase": "/v1 " })js"_json,
             "holding no space, ? or #"},
            {R"js({ "clientBase": "/v1　" })js"_json,
             "holding no space, ? or #"},
            {R"js({ "usage": "cohere" })js"_json,
             "\"usage\" that names no usage parser the proxy runs (openai, "
             "anthropic or gemini)"},
            {R"js({ "usage": "anthropic", "includeUsage": true })js"_json,
             "which the proxy does for the openai usage parser only"},
            {R"js({ "usage": "", "includeUsage": true })js"_json,
             "which the proxy does for the openai usage parser only"},
            {R"js({ "usage": 1 })js"_json,
             "\"usage\" that names no usage parser the proxy runs"},
            {R"js({ "clientBase": 1 })js"_json,
             "\"clientBase\" that is not a path starting with /"},
            // "optional": a flag, on a header or a query parameter only
            {R"js({ "auth": [{ "type": "header", "name": "a", "value": "$apikey", "optional": "yes" }] })js"_json,
             "has an auth entry that has an \"optional\" that is not true or "
             "false"},
            {R"js({ "auth": [{ "type": "query", "name": "k", "value": "$apikey", "optional": 1 }] })js"_json,
             "has an \"optional\" that is not true or false"},
            {R"js({ "auth": [{ "type": "header", "name": "a", "value": "$apikey", "optional": null }] })js"_json,
             "has an \"optional\" that is not true or false"},
            {R"js({ "auth": [{ "type": "url", "value": "/bot$apikey", "optional": true }] })js"_json,
             "of type url has the unknown member \"optional\""},
            {R"js({ "auth": [{ "type": "frame", "pointer": "/d/token", "value": "$apikey", "when": { "/op": [2] }, "optional": true }] })js"_json,
             "of type frame has the unknown member \"optional\""},
            {R"js({ "auth": [{ "type": "sign", "sign": "aws-sigv4", "values": { "secret": "$apikey" }, "optional": true }] })js"_json,
             "of type sign has the unknown member \"optional\""},
            // A login type's members on an HTTP type
            {R"js({ "tiers": { "read": { "user": "$url", "password": "$apikey" } } })js"_json,
             "has \"tiers\", which only a login type (one with a \"protocol\") "
             "takes"},
            {R"js({ "auth": [{ "type": "login", "user": "$url", "password": "$apikey" }] })js"_json,
             "has the type \"login\", not header, query, url, frame or sign"},
            {R"js({ "origin": { "host": "$url", "port": 443 } })js"_json,
             "has an origin that is neither"},
            // "encoding": base64, on a header only
            {R"js({ "auth": [{ "type": "header", "name": "a", "value": "$apikey", "encoding": "hex" }] })js"_json,
             "has an auth entry that has an \"encoding\" that is not "
             "\"base64\""},
            {R"js({ "auth": [{ "type": "header", "name": "a", "value": "$apikey", "encoding": true }] })js"_json,
             "has an \"encoding\" that is not \"base64\""},
            {R"js({ "auth": [{ "type": "query", "name": "k", "value": "$apikey", "encoding": "base64" }] })js"_json,
             "of type query has the unknown member \"encoding\""},
            {R"js({ "auth": [{ "type": "url", "value": "/bot$apikey", "encoding": "base64" }] })js"_json,
             "of type url has the unknown member \"encoding\""},
            // "transport" and "grpcServices": a gRPC type is metadata on fixed
            // method paths
            {R"js({ "transport": "websocket" })js"_json,
             "has a \"transport\" that is not \"http\" or \"grpc\""},
            {R"js({ "transport": 1 })js"_json,
             "has a \"transport\" that is not \"http\" or \"grpc\""},
            {R"js({ "grpcServices": ["pkg.Service"] })js"_json,
             "has \"grpcServices\", which only a type whose transport is grpc "
             "has"},
            {R"js({ "transport": "http", "grpcServices": ["pkg.Service"] })js"_json,
             "which only a type whose transport is grpc has"},
            {R"js({ "transport": "grpc" })js"_json,
             "has the transport grpc and lists no \"grpcServices\""},
            {R"js({ "transport": "grpc", "grpcServices": [] })js"_json,
             "lists no \"grpcServices\""},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg..Service"] })js"_json,
             "has a \"grpcServices\" entry that is not a gRPC service name"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.1Service"] })js"_json,
             "that is not a gRPC service name"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg/Service"] })js"_json,
             "that is not a gRPC service name"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service", "pkg.Service"] })js"_json,
             "names a service twice in \"grpcServices\""},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"],
                    "auth": [{ "type": "query", "name": "k", "value": "$apikey" }] })js"_json,
             "has the transport grpc, so it takes its credential in headers "
             "only"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "clientBase": "/v1" })js"_json,
             "has the transport grpc, which has no \"clientBase\""},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "usage": "openai" })js"_json,
             "has the transport grpc, which has no \"usage\" parser"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "scopePatterns": false })js"_json,
             "has the transport grpc, which has no \"scopePatterns\""},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "scopeListing": "" })js"_json,
             "has the transport grpc, which has no \"scopeListing\""},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"],
                    "bodyTargets": [{ "url": "^/c/", "method": "POST", "paths": ["/a"] }] })js"_json,
             "has the transport grpc, which has no \"bodyTargets\""},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"],
                    "deny": [{ "url": "^/pkg\\.Service/Drop$", "query": { "a": "^b$" } }] })js"_json,
             "has the transport grpc, whose rules judge no query"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"],
                    "deny": [{ "url": "^/pkg\\.Service/Drop$", "queryNames": "^a$" }] })js"_json,
             "whose rules judge no query"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "unprefixed": true })js"_json,
             "has the transport grpc, which is not served \"unprefixed\""},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "origin": null, "regions": [{ "id": "eu", "label": "Europe", "origin": "https://eu.example.com" }] })js"_json,
             "has the transport grpc, which takes no regions or host template"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "origin": "https://$url.example.com" })js"_json,
             "has the transport grpc, which takes no regions or host template"},
            // "grpcMetadata": the engine metadata a gRPC type lets through
            // beyond gRPC's own
            {R"js({ "grpcMetadata": ["x-custom"] })js"_json,
             "has \"grpcMetadata\", which only a type whose transport is grpc "
             "has"},
            {R"js({ "transport": "http", "grpcMetadata": [] })js"_json,
             "has \"grpcMetadata\", which only a type whose transport is grpc "
             "has"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "grpcMetadata": "x-custom" })js"_json,
             "has a \"grpcMetadata\" that is not a list of header names"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "grpcMetadata": ["x custom"] })js"_json,
             "has a \"grpcMetadata\" entry that is not a header name"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "grpcMetadata": [1] })js"_json,
             "has a \"grpcMetadata\" entry that is not a header name"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "grpcMetadata": ["X-Custom"] })js"_json,
             "has a \"grpcMetadata\" entry that is not lower case"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "grpcMetadata": ["authorization"] })js"_json,
             "has \"grpcMetadata\" naming \"authorization\", a credential"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "grpcMetadata": ["cookie"] })js"_json,
             "naming \"cookie\", a credential"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "grpcMetadata": ["x-rr-engine"] })js"_json,
             "naming \"x-rr-engine\", a credential, one of its slots or a "
             "header the proxy writes"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "grpcMetadata": ["x-key"],
                    "auth": [{ "type": "header", "name": "X-Key", "value": "$apikey" }] })js"_json,
             "naming \"x-key\", a credential, one of its slots"},
            {R"js({ "transport": "grpc", "grpcServices": ["pkg.Service"], "grpcMetadata": ["x-a", "x-a"] })js"_json,
             "names a header twice in \"grpcMetadata\""},
            // "unprefixed": a flag, on a type whose credential goes in headers
            // only
            {R"js({ "unprefixed": "yes" })js"_json,
             "has an \"unprefixed\" that is not true or false"},
            {R"js({ "unprefixed": true, "auth": [{ "type": "query", "name": "k", "value": "$apikey" }] })js"_json,
             "is \"unprefixed\", so it takes its credential in headers only"},
            {R"js({ "unprefixed": true, "auth": [{ "type": "url", "value": "/k$apikey" }] })js"_json,
             "is \"unprefixed\", so it takes its credential in headers only"},
        };
        for (const auto &[change, expected] : broken) {
            auto type = ownType();
            for (const auto &member : change.getMemberNames()) {
                if (change[member].isNull())
                    type.removeMember(member);
                else
                    type[member] = change[member];
            }
            INFO(_ts(change.toStyledString(), " -> ", expected));
            auto refused = resolveDefinition(credentialNode(type));
            REQUIRE_FALSE(refused);
            CHECK(refusal(refused.ccode()).contains(expected));
        }

        // A rule's $scopes needs the connection's scopes field
        auto unscoped = ownType();
        unscoped["properties"] = R"js(["fx.url", "fx.apikey"])js"_json;
        auto refused = resolveDefinition(credentialNode(unscoped));
        REQUIRE_ERROR(refused, Ec::InvalidParam,
                      "has a rule naming $scopes but no \"scopes\" field");

        // ... at the top of the type, where the egress proxy reads it: a
        // "scopes" inside a group (path limits.scopes) is not it
        auto grouped = credentialNode(ownType());
        grouped["propertyDefinitions"]["fx.limits"] =
            R"js({ "title": "Limits", "properties": ["fx.scopes"] })js"_json;
        grouped["credentials"]["properties"] =
            R"js(["fx.url", "fx.apikey", "fx.limits"])js"_json;
        auto buried = resolveDefinition(grouped);
        REQUIRE_ERROR(buried, Ec::InvalidParam,
                      "has a rule naming $scopes but no \"scopes\" field at "
                      "its top level");

        // What the checks accept, and the egress proxy serves: a header, a
        // query parameter and one url placement together, an empty deny
        // list, a header rule with no $scopes
        auto valid = ownType();
        valid["origin"] = "http://127.0.0.1:8080";
        valid["allow"] = R"js([
            { "url": "^/c/(?:$scopes)(/|$)" },
            { "url": "^/v1/(models|embeddings)\\.json$", "header": { "x-mode": "^read$" } }
        ])js"_json;
        valid["deny"] = R"js([])js"_json;
        valid["auth"] = R"js([
            { "type": "header", "name": "authorization", "value": "Bearer $apikey" },
            { "type": "query", "name": "key", "value": "$apikey" },
            { "type": "url", "value": "/bot$apikey" }
        ])js"_json;
        valid["usage"] = "openai";
        valid["includeUsage"] = true;
        valid["clientBase"] = "/v1";
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(valid)));

        // A frame type: its credential in frames only, from a fixed origin
        auto framed = ownType();
        framed["origin"] = "https://gateway.example.com";
        framed["auth"] = R"js([
            { "type": "frame", "pointer": "/d/token", "value": "$apikey", "when": { "/op": [2, 6] } }
        ])js"_json;
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(framed)));

        // A gRPC type: its key in metadata, base64 where the service reads it
        // so, its rules on the method paths, its services listed
        auto grpcType = ownType();
        grpcType["transport"] = "grpc";
        grpcType["grpcServices"] = R"js(["milvus.proto.milvus.MilvusService", "_x.Y_2"])js"_json;
        grpcType["auth"] = R"js([
            { "type": "header", "name": "authorization", "value": "$apikey", "encoding": "base64" }
        ])js"_json;
        grpcType["allow"] = R"js([{ "url": "^/milvus\\.proto\\.milvus\\.MilvusService/(Search|Query)$" }])js"_json;
        grpcType["deny"] = R"js([{ "header": { "x-mode": "^admin$" } }])js"_json;
        auto grpcDef = resolveDefinition(credentialNode(grpcType));
        REQUIRE_NO_ERROR(grpcDef);

        // ... letting engine metadata of its own through (none by default)
        auto withMetadata = grpcType;
        withMetadata["grpcMetadata"] = R"js(["x-custom", "x-request-id"])js"_json;
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(withMetadata)));

        // ... and naming a CA its server's certificate is checked against
        // (R365); never "verify", since a gRPC type never signs. The same
        // check as the proxy's _tls, in the same words
        auto withCa = grpcType;
        withCa["tls"] = R"js({ "ca": "$url" })js"_json;
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(withCa)));
        auto withVerify = grpcType;
        withVerify["tls"] = R"js({ "verify": "$url" })js"_json;
        REQUIRE_ERROR(resolveDefinition(credentialNode(withVerify)),
                      Ec::InvalidParam,
                      "has a \"tls\" verify, which only a type whose requests "
                      "are signed may name");

        // An HTTP type may say so, and may base64 a header too (Basic auth)
        auto httpType = ownType();
        httpType["transport"] = "http";
        httpType["auth"] = R"js([{ "type": "header", "name": "authorization", "value": "user:$apikey", "encoding": "base64" }])js"_json;
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(httpType)));

        // The other usage parsers the proxy runs, which ask no stream
        for (const auto *kind : {"anthropic", "gemini"}) {
            auto parsed = ownType();
            parsed["usage"] = kind;
            parsed["clientBase"] = "/api/paas/v4";
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(parsed)));
        }

        // An empty usage or base path is none, as the proxy reads it
        auto empty = ownType();
        empty["usage"] = "";
        empty["clientBase"] = "";
        auto emptyDef = resolveDefinition(credentialNode(empty));
        REQUIRE_NO_ERROR(emptyDef);
        CHECK(emptyDef->serviceSchema["credentials"]["usage"] == "");
        CHECK(emptyDef->serviceSchema["credentials"]["clientBase"] == "");

        // A signer and the OAuth flows are named built-ins: the engine reads
        // their shape, and the proxy keeps a type that needs one it does not
        // run yet out of its table, with that reason (credential_types.py)
        auto builtins = ownType();
        builtins["auth"] = R"js([
            { "type": "sign", "sign": "aws-sigv4", "values": { "secret": "$apikey" } }
        ])js"_json;
        builtins["authorize"] = "google";
        builtins["token"] = "google";
        builtins["refresh"] = "google";
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(builtins)));

        // A login type (one with a "protocol"): each breaks one member of a
        // valid one. The same rules as the egress proxy's
        // (credential_types.py, _parse_login_type)
        const std::vector<std::pair<json::Value, const char *>> loginBroken{
            // What every type shares
            {R"js({ "label": null })js"_json, "has no \"label\""},
            {R"js({ "bogus": 1 })js"_json, "has the unknown member \"bogus\""},
            {R"js({ "properties": [] })js"_json, "lists no \"properties\""},
            // A wire protocol the login lane knows of; without one, the
            // tiers are an HTTP type's, which takes none
            {R"js({ "protocol": "oracle" })js"_json,
             "has a \"protocol\" that names no login protocol (postgres, "
             "mysql, mariadb, clickhouse, redis, bolt, mongo or iggy)"},
            {R"js({ "protocol": "Postgres" })js"_json,
             "names no login protocol"},
            {R"js({ "protocol": 5 })js"_json, "names no login protocol"},
            {R"js({ "protocol": null })js"_json,
             "has \"tiers\", which only a login type"},
            // None of the HTTP lane's members
            {R"js({ "allow": [{ "url": "^/" }] })js"_json,
             "has \"allow\", which a login type (one with a \"protocol\") "
             "does not take"},
            {R"js({ "deny": [] })js"_json, "has \"deny\", which a login type"},
            {R"js({ "bodyTargets": [] })js"_json,
             "has \"bodyTargets\", which a login type"},
            {R"js({ "clientBase": "/v1" })js"_json,
             "has \"clientBase\", which a login type"},
            {R"js({ "usage": "" })js"_json, "has \"usage\", which a login type"},
            {R"js({ "includeUsage": false })js"_json,
             "has \"includeUsage\", which a login type"},
            {R"js({ "authorize": "google" })js"_json,
             "has \"authorize\", which a login type"},
            {R"js({ "token": "google" })js"_json,
             "has \"token\", which a login type"},
            {R"js({ "refresh": "google" })js"_json,
             "has \"refresh\", which a login type"},
            // ... nor any that picks the relay serving a type (E4): the login
            // lane serves it whatever they say, so they are refused, not ignored
            {R"js({ "transport": "grpc" })js"_json,
             "has \"transport\", which a login type"},
            {R"js({ "transport": "http" })js"_json,
             "has \"transport\", which a login type"},
            {R"js({ "grpcServices": ["pkg.Service"] })js"_json,
             "has \"grpcServices\", which a login type"},
            {R"js({ "unprefixed": true })js"_json,
             "has \"unprefixed\", which a login type"},
            {R"js({ "grpcMetadata": ["x-custom"] })js"_json,
             "has \"grpcMetadata\", which a login type"},
            // Its origin: a host and a port, each a field or a literal
            {R"js({ "origin": null })js"_json, "has no \"origin\""},
            {R"js({ "origin": "$host" })js"_json,
             "has an origin that is not {\"host\": ..., \"port\": ...}"},
            {R"js({ "origin": "postgres://db.example.com:5432" })js"_json,
             "has an origin that is not {\"host\""},
            {R"js({ "origin": { "host": "$host" } })js"_json,
             "has an origin that does not name both its \"host\" and its "
             "\"port\""},
            {R"js({ "origin": { "port": "$port" } })js"_json,
             "does not name both its \"host\" and its \"port\""},
            {R"js({ "origin": { "host": "$host", "port": "$port", "database": "x" } })js"_json,
             "has an origin that has the unknown member \"database\""},
            {R"js({ "origin": { "host": "postgres://db.example.com", "port": "$port" } })js"_json,
             "has the host \"postgres://db.example.com\", which is neither "
             "one \"$field\" nor a host name or address"},
            {R"js({ "origin": { "host": "db.example.com/x", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "user@db.example.com", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "db.example.com?x", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "db#x", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "db\\x", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "db x", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "db\tx", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "db\u007fx", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "db-$host", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "$", "port": "$port" } })js"_json,
             "nor a host name or address"},
            // A host holding a colon is an IPv6 address to the egress
            // proxy, and brackets stand only around a whole one
            {R"js({ "origin": { "host": "db.example.com:5432", "port": "$port" } })js"_json,
             "has the host \"db.example.com:5432\", which is neither one "
             "\"$field\" nor a host name or address"},
            {R"js({ "origin": { "host": "10.0.0.5:5432", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "[::1]:5432", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": ":1", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "1:2", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": ":::", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "1::2::3", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "1:2:3:4:5:6:7:8:9", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "1:2:3:4:5:6:7", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "12345::1", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "::g", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "::ffff:10.0.0.256", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "::ffff:10.0.0.05", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "::ffff:10.0.0", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "fe80::1%eth0", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "[db.example.com]", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "[]", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "[", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "[::1", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "::1]", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "db[1]", "port": "$port" } })js"_json,
             "nor a host name or address"},
            // ASCII only: an internationalised name is written in punycode,
            // and a Unicode space or look-alike would load and never log in
            {R"js({ "origin": { "host": "db name.example", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "db　name.example", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "db name.example", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "bücher.example", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "db．example.com", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "[::１]", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "аpple.example", "port": "$port" } })js"_json,
             "nor a host name or address"},
            {R"js({ "origin": { "host": "", "port": "$port" } })js"_json,
             "has a host that is neither one \"$field\" nor a host name"},
            {R"js({ "origin": { "host": 5, "port": "$port" } })js"_json,
             "has a host that is neither"},
            {R"js({ "origin": { "host": "$nope", "port": "$port" } })js"_json,
             "reads $nope, which is none of its fields"},
            {R"js({ "origin": { "host": "$host", "port": 0 } })js"_json,
             "has an origin that has a port that is neither one \"$field\" "
             "nor a number from 1 to 65535"},
            {R"js({ "origin": { "host": "$host", "port": 65536 } })js"_json,
             "has a port that is neither"},
            {R"js({ "origin": { "host": "$host", "port": -1 } })js"_json,
             "has a port that is neither"},
            {R"js({ "origin": { "host": "$host", "port": "5432" } })js"_json,
             "has a port that is neither"},
            {R"js({ "origin": { "host": "$host", "port": 5432.5 } })js"_json,
             "has a port that is neither"},
            {R"js({ "origin": { "host": "$host", "port": true } })js"_json,
             "has a port that is neither"},
            {R"js({ "origin": { "host": "$host", "port": "$nope" } })js"_json,
             "reads $nope, which is none of its fields"},
            // Its auth: one login placement, and no other
            {R"js({ "auth": null })js"_json,
             "does not list exactly one \"auth\" entry - a login type takes "
             "one login placement"},
            {R"js({ "auth": [] })js"_json, "does not list exactly one"},
            {R"js({ "auth": [{ "type": "login", "user": "$user", "password": "$password" },
                             { "type": "login", "user": "$user", "password": "$password" }] })js"_json,
             "does not list exactly one"},
            {R"js({ "auth": ["login"] })js"_json,
             "has an auth entry that is not an object with a \"type\""},
            {R"js({ "auth": [{ "type": "header", "name": "authorization", "value": "Bearer $password" }] })js"_json,
             "has an auth entry of the type \"header\" - a login type takes a "
             "login placement and no other"},
            {R"js({ "auth": [{ "type": "login", "user": "$user", "password": "$password", "database": "x" }] })js"_json,
             "has a login placement with the unknown member \"database\""},
            {R"js({ "auth": [{ "type": "login", "password": "$password" }] })js"_json,
             "has a login placement whose user is neither one \"$field\" nor "
             "a literal name holding no \"$\""},
            {R"js({ "auth": [{ "type": "login", "user": "", "password": "$password" }] })js"_json,
             "whose user is neither"},
            {R"js({ "auth": [{ "type": "login", "user": "app_$user", "password": "$password" }] })js"_json,
             "whose user is neither"},
            {R"js({ "auth": [{ "type": "login", "user": "$nope", "password": "$password" }] })js"_json,
             "reads $nope, which is none of its fields"},
            {R"js({ "auth": [{ "type": "login", "user": "$user" }] })js"_json,
             "whose password is not one \"$field\""},
            {R"js({ "auth": [{ "type": "login", "user": "$user", "password": "hunter2" }] })js"_json,
             "has a login placement whose password is not one \"$field\" - a "
             "password is never written in a type"},
            // A test fixture: not a secret
            {R"js({ "auth": [{ "type": "login", "user": "$user", "password": "x$password" }] })js"_json, // gitleaks:allow
             "whose password is not one \"$field\""},
            {R"js({ "auth": [{ "type": "login", "user": "$user", "password": "$nope" }] })js"_json,
             "reads $nope, which is none of its fields"},
            // A password is read from a secret field only: any other is
            // saved in plain text and listed with the connection
            {R"js({ "auth": [{ "type": "login", "user": "$user", "password": "$user" }] })js"_json,
             "has a login placement whose password reads $user, a field "
             "without \"secret\": true - a password is read from a secret "
             "field only"},
            // ...and from one that keeps its whitespace ("trim": false,
            // R376): a password's leading or trailing space is its own
            {R"js({ "properties": ["fxdb.host", "fxdb.port", "fxdb.user", "fxdb.password",
                                   "fxdb.readUser", "fxdb.readPassword", "fxdb.scopes", "fxdb.token"],
                    "auth": [{ "type": "login", "user": "$user", "password": "$token" }] })js"_json,
             "has a login placement whose password reads $token, a field "
             "without \"trim\": false - a password keeps its whitespace, so "
             "its field says so"},
            {R"js({ "properties": ["fxdb.host", "fxdb.port", "fxdb.user", "fxdb.password",
                                   "fxdb.readUser", "fxdb.readPassword", "fxdb.scopes", "fxdb.token"],
                    "tiers": { "read": { "user": "$readUser", "password": "$token" } } })js"_json,
             "has a read tier whose password reads $token, a field without "
             "\"trim\": false"},
            // Its tiers: a read tier and no other, each value a field
            {R"js({ "tiers": {} })js"_json,
             "has \"tiers\" that are not {\"read\": {\"user\": \"$field\", "
             "\"password\": \"$field\"}}"},
            {R"js({ "tiers": [] })js"_json, "has \"tiers\" that are not"},
            {R"js({ "tiers": { "write": { "user": "$user", "password": "$password" } } })js"_json,
             "has the tier \"write\" - a login type has a read tier only"},
            {R"js({ "tiers": { "read": "$readUser" } })js"_json,
             "has a read tier that is not {\"user\""},
            {R"js({ "tiers": { "read": { "user": "$readUser", "password": "$readPassword", "database": "x" } } })js"_json,
             "has a read tier with the unknown member \"database\""},
            {R"js({ "tiers": { "read": { "user": "reader", "password": "$readPassword" } } })js"_json,
             "has a read tier whose user and password are not each one "
             "\"$field\""},
            {R"js({ "tiers": { "read": { "user": "$readUser" } } })js"_json,
             "has a read tier whose user and password are not each one"},
            {R"js({ "tiers": { "read": { "user": "$readUser", "password": "$nope" } } })js"_json,
             "reads $nope, which is none of its fields"},
            {R"js({ "tiers": { "read": { "user": "$readUser", "password": "$host" } } })js"_json,
             "has a read tier whose password reads $host, a field without "
             "\"secret\": true"},
            // Its scopes field, at its top level: without one it could never
            // log in
            {R"js({ "properties": ["fxdb.host", "fxdb.port", "fxdb.user", "fxdb.password",
                                   "fxdb.readUser", "fxdb.readPassword"] })js"_json,
             "has no \"scopes\" field at its top level - a login connection "
             "lists there read and/or write and the databases it may log in "
             "to, so without one it could never log in"},
            {R"js({ "properties": ["fxdb.host", "fxdb.port", "fxdb.user", "fxdb.password",
                                   "fxdb.readUser", "fxdb.readPassword", "fxdb.limits"] })js"_json,
             "has no \"scopes\" field at its top level"},
            {R"js({ "scopes": "write" })js"_json,
             "\"scopes\" that are not a list"},
            // No regions and no host template: the login lane resolves a
            // login type's origin itself (R269)
            {R"js({ "regions": [{ "id": "eu", "label": "Europe", "origin": "https://eu.example.com" }] })js"_json,
             "is a login type (one with a \"protocol\"), whose login lane "
             "resolves its origin itself - it takes no \"regions\", host "
             "template or \"hostLabels\""},
            {R"js({ "hostLabels": 1 })js"_json,
             "whose login lane resolves its origin itself"},
            {R"js({ "origin": "https://$host.example.com" })js"_json,
             "whose login lane resolves its origin itself"},
            {R"js({ "origin": "https://$host.example.com", "hostLabels": 2 })js"_json,
             "whose login lane resolves its origin itself"},
        };
        for (const auto &[change, expected] : loginBroken) {
            auto type = loginType();
            for (const auto &member : change.getMemberNames()) {
                if (change[member].isNull())
                    type.removeMember(member);
                else
                    type[member] = change[member];
            }
            INFO(_ts(change.toStyledString(), " -> ", expected));
            auto rejected = resolveDefinition(credentialNode(type));
            REQUIRE_FALSE(rejected);
            CHECK(refusal(rejected.ccode()).contains(expected));
        }

        // What the checks accept for a login type, and pass through as
        // authored: its protocol, origin, login placement and read tier
        auto loginDef = resolveDefinition(credentialNode(loginType()));
        REQUIRE_NO_ERROR(loginDef);
        const auto &loginBlock = loginDef->serviceSchema["credentials"];
        CHECK(loginBlock["protocol"] == "postgres");
        CHECK(loginBlock["origin"] == loginType()["origin"]);
        CHECK(loginBlock["auth"] == loginType()["auth"]);
        CHECK(loginBlock["tiers"] == loginType()["tiers"]);
        CHECK(loginBlock["scopes"] == loginType()["scopes"]);
        REQUIRE(loginBlock["properties"].size() == 7u);
        CHECK(loginBlock["properties"][6]["path"] == "scopes");
        CHECK(loginDef->secureParameters.empty());

        // Literals for the host, the port and the user
        for (const auto *host :
             {"db.example.com", "10.0.0.5", "::1", "[::1]", "db_1.internal",
              "xn--bcher-kva.example", "::", "2001:db8::5",
              "[2001:DB8:0:0:0:0:0:5]",
              "1:2:3:4:5:6:7::", "::ffff:10.0.0.5"}) {
            INFO(host);
            auto literal = loginType();
            literal["origin"]["host"] = host;
            literal["origin"]["port"] = 5432;
            literal["auth"][0]["user"] = "app";
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(literal)));
        }
        for (const auto port : {1, 65535}) {
            auto edge = loginType();
            edge["origin"]["port"] = port;
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(edge)));
        }

        // The password's own field, or the read tier's, saved in plain
        // text (no "secret": true) is refused, as the egress proxy refuses
        // it (credential_types.py, _secret_password)
        for (const auto &[definition, expected] :
             std::vector<std::pair<const char *, const char *>>{
                 {"fxdb.password",
                  "has a login placement whose password reads $password, a "
                  "field without \"secret\": true"},
                 {"fxdb.readPassword",
                  "has a read tier whose password reads $readPassword, a "
                  "field without \"secret\": true"}}) {
            INFO(definition);
            auto node = credentialNode(loginType());
            node["propertyDefinitions"][definition].removeMember("secret");
            REQUIRE_ERROR(resolveDefinition(node), Ec::InvalidParam, expected);
        }

        // No read tier (and no read-only fields)
        auto untiered = loginType();
        untiered.removeMember("tiers");
        untiered["properties"] = R"js([
            "fxdb.host", "fxdb.port", "fxdb.user", "fxdb.password", "fxdb.scopes"
        ])js"_json;
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(untiered)));

        // Any scopes field at its top level: its values are not restricted,
        // since it holds the databases as well as the tiers
        auto anyScopes = loginType();
        anyScopes["properties"][6] = "fx.scopes";
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(anyScopes)));

        // ... but a list of names, as the server saves a connection's
        // scopes: text, a number, or a list of anything but text is refused,
        // for a login type and an HTTP type alike
        const std::vector<json::Value> notNames{
            R"js({ "type": "string", "title": "Allowed" })js"_json,
            R"js({ "type": "integer", "title": "Allowed" })js"_json,
            R"js({ "type": "array", "title": "Allowed", "item": { "name": "one", "type": "integer" } })js"_json,
            R"js({ "type": "array", "title": "Allowed", "item": { "name": "one", "title": "One" } })js"_json,
        };
        for (const auto &shape : notNames) {
            INFO(shape.toStyledString());
            for (const bool login : {true, false}) {
                auto type = login ? loginType() : ownType();
                type["properties"][login ? 6 : 2] = "fxbad.scopes";
                auto node = credentialNode(type);
                node["propertyDefinitions"]["fxbad.scopes"] = shape;
                REQUIRE_ERROR(resolveDefinition(node), Ec::InvalidParam,
                              "has a \"scopes\" field that is not a list of "
                              "names");
            }
        }

        // Every protocol the engine knows of: the egress proxy keeps one it
        // has no terminator for out of its table, saying so
        for (const auto *protocol : {"postgres", "mysql", "mariadb",
                                     "clickhouse", "redis", "bolt", "mongo",
                                     "iggy"}) {
            INFO(protocol);
            auto speaking = loginType();
            speaking["protocol"] = protocol;
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(speaking)));
        }
    }

    SECTION(
        "an optional placement reads only fields the type does not require") {
        // A header and a query parameter that may be left out, reading a
        // field the type does not require: they load, "optional" passing
        // through as authored, and false reads as not optional
        auto optional = ownType();
        optional["auth"] = R"js([
            { "type": "header", "name": "authorization", "value": "Bearer $apikey", "optional": true },
            { "type": "query", "name": "key", "value": "$apikey", "optional": true },
            { "type": "header", "name": "x-server", "value": "$url", "optional": false }
        ])js"_json;
        auto loaded = resolveDefinition(credentialNode(optional));
        REQUIRE_NO_ERROR(loaded);
        CHECK(loaded->serviceSchema["credentials"]["auth"] == optional["auth"]);

        // One that reads a field the type requires is refused, naming it:
        // at the top of the type, in a group, and beside a field it may read
        const std::vector<std::pair<json::Value, const char *>> requiring{
            {R"js(["fx.url", "fx.key", "fx.scopes"])js"_json, "Bearer $key"},
            {R"js(["fx.url", "fx.keys", "fx.scopes"])js"_json, "Bearer $key"},
            {R"js(["fx.url", "fx.apikey", "fx.key", "fx.scopes"])js"_json,
             "$apikey:$key"}};
        for (const auto &[properties, value] : requiring) {
            auto node = credentialNode(ownType());
            node["propertyDefinitions"]["fx.key"] =
                R"js({ "type": "string", "title": "Key", "secret": true, "required": true })js"_json;
            node["propertyDefinitions"]["fx.keys"] =
                R"js({ "title": "Keys", "properties": ["fx.key"] })js"_json;
            node["credentials"]["properties"] = properties;
            node["credentials"]["auth"] = R"js([
                { "type": "header", "name": "authorization", "value": "", "optional": true }
            ])js"_json;
            node["credentials"]["auth"][0]["value"] = value;
            INFO(_ts(properties.toStyledString(), " ", value));
            auto refused = resolveDefinition(node);
            REQUIRE_ERROR(refused, Ec::InvalidParam,
                          "has an optional auth entry that reads $key, a "
                          "field the type requires");
        }

        // The same field read by a placement that is not optional loads
        auto node = credentialNode(ownType());
        node["propertyDefinitions"]["fx.key"] =
            R"js({ "type": "string", "title": "Key", "secret": true, "required": true })js"_json;
        node["credentials"]["properties"] =
            R"js(["fx.url", "fx.key", "fx.scopes"])js"_json;
        node["credentials"]["auth"] = R"js([
            { "type": "header", "name": "authorization", "value": "Bearer $key", "optional": false }
        ])js"_json;
        REQUIRE_NO_ERROR(resolveDefinition(node));
    }

    SECTION("regions: in place of an origin, checked, the first the default") {
        const auto regions = R"js([
            { "id": "china", "label": "China (mainland)", "origin": "https://cn.example.com/v2" },
            { "id": "global", "label": "International", "origin": "https://api.example.com/v1" }
        ])js"_json;
        auto regional = ownType();
        regional.removeMember("origin");
        regional["regions"] = regions;

        // Accepted as authored, and the engine adds the field the connection
        // picks one with: last, a string enum of the ids by label, in order,
        // defaulting to the first, neither secret nor required
        auto def = resolveDefinition(credentialNode(regional));
        REQUIRE_NO_ERROR(def);
        const auto &block = def->serviceSchema["credentials"];
        CHECK(block["regions"] == regions);
        CHECK_FALSE(block.isMember("origin"));
        REQUIRE(block["properties"].size() == 4u);
        CHECK(block["properties"][3] == R"js({
            "name": "region", "path": "region", "type": "string", "title": "Region",
            "enum": [["china", "China (mainland)"], ["global", "International"]], "default": "china"
        })js"_json);

        // One region; sixteen; plain http on loopback with a base path
        auto one = regional;
        one["regions"] = R"js([{ "id": "local-1", "label": "Here", "origin": "http://127.0.0.1:8080/api/v1/" }])js"_json;
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(one)));
        auto sixteen = regional;
        sixteen["regions"] = json::Value{json::arrayValue};
        for (size_t count = 0; count < 16; ++count)
            sixteen["regions"].append(json::Value{});
        for (size_t count = 0; count < 16; ++count) {
            auto &region = sixteen["regions"][static_cast<int>(count)];
            region["id"] = _ts("r", count);
            region["label"] = _ts("R", count);
            region["origin"] = _ts("https://r", count, ".example.com");
        }
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(sixteen)));

        // Seventeen are too many
        auto seventeen = sixteen;
        seventeen["regions"].append(regions[0u]);
        REQUIRE_ERROR(resolveDefinition(credentialNode(seventeen)),
                      Ec::InvalidParam, "is not a list of 1 to 16 regions");

        // Each breaks one member of a valid type with regions
        const std::vector<std::pair<json::Value, const char *>> broken{
            {R"js({ "origin": "https://api.example.com" })js"_json,
             "has both \"origin\" and \"regions\""},
            {R"js({ "regions": [] })js"_json, "is not a list of 1 to 16 regions"},
            {R"js({ "regions": {} })js"_json, "is not a list of 1 to 16 regions"},
            {R"js({ "regions": ["china"] })js"_json,
             "has a region that is not {id, label, origin}"},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "https://cn.example.com", "name": "x" }] })js"_json,
             "has a region with the unknown member \"name\""},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "https://cn.example.com" },
                                { "id": "china", "label": "D", "origin": "https://d.example.com" }] })js"_json,
             "has the region id \"china\" twice"},
            {R"js({ "regions": [{ "id": "China", "label": "C", "origin": "https://cn.example.com" }] })js"_json,
             "has a region whose id is not 1 to 64 lowercase letters"},
            {R"js({ "regions": [{ "id": "cn east", "label": "C", "origin": "https://cn.example.com" }] })js"_json,
             "has a region whose id is not"},
            {R"js({ "regions": [{ "id": "", "label": "C", "origin": "https://cn.example.com" }] })js"_json,
             "has a region whose id is not"},
            {R"js({ "regions": [{ "label": "C", "origin": "https://cn.example.com" }] })js"_json,
             "has a region whose id is not"},
            {R"js({ "regions": [{ "id": "china", "label": "", "origin": "https://cn.example.com" }] })js"_json,
             "has the region china with no label"},
            {R"js({ "regions": [{ "id": "china", "label": 7, "origin": "https://cn.example.com" }] })js"_json,
             "has the region china with no label"},
            {R"js({ "regions": [{ "id": "china", "label": "C" }] })js"_json,
             "has the region china whose origin is not https://host[:port][/base path]"},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "$url" }] })js"_json,
             "whose origin is not https://host[:port][/base path] holding no ?, #, $ or space"},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "https://$url.example.com" }] })js"_json,
             "whose origin is not https://host[:port][/base path]"},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "https://cn.example.com/v2/$path" }] })js"_json,
             "whose origin is not https://host[:port][/base path]"},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "https://cn.example.com/v2?x=1" }] })js"_json,
             "whose origin is not https://host[:port][/base path]"},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "https://cn.example.com/v2#top" }] })js"_json,
             "whose origin is not https://host[:port][/base path]"},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "https://cn.example.com/v 2" }] })js"_json,
             "whose origin is not https://host[:port][/base path]"},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "https://user@cn.example.com/v2" }] })js"_json,
             "has the region china whose origin is neither a fixed"},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "https://user:pw@cn.example.com" }] })js"_json,
             "whose origin is neither a fixed"},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "cn.example.com/v2" }] })js"_json,
             "whose origin is neither a fixed"},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "http://cn.example.com/v2" }] })js"_json,
             "whose origin is plain http"},
            {R"js({ "auth": [{ "type": "frame", "pointer": "/d/token", "value": "$apikey", "when": { "/op": [2] } }] })js"_json,
             "takes its credential in a frame, so its origin is a fixed "
             "https://host[:port], not regions"},
        };
        for (const auto &[change, expected] : broken) {
            auto type = regional;
            for (const auto &member : change.getMemberNames()) type[member] = change[member];
            INFO(_ts(change.toStyledString(), " -> ", expected));
            auto refused = resolveDefinition(credentialNode(type));
            REQUIRE_FALSE(refused);
            CHECK(refusal(refused.ccode()).contains(expected));
        }

        // The region field is the engine's to add: a type with regions
        // declares none, at its top or in a group
        auto declared = credentialNode(regional);
        declared["propertyDefinitions"]["fx.region"] =
            R"js({ "type": "string", "title": "Region" })js"_json;
        declared["credentials"]["properties"].append("fx.region");
        REQUIRE_ERROR(resolveDefinition(declared), Ec::InvalidParam,
                      "has regions and declares a \"region\" field");
        auto grouped = credentialNode(regional);
        grouped["propertyDefinitions"]["fx.region"] =
            R"js({ "type": "string", "title": "Region" })js"_json;
        grouped["propertyDefinitions"]["fx.more"] =
            R"js({ "title": "More", "properties": ["fx.region"] })js"_json;
        grouped["credentials"]["properties"].append("fx.more");
        REQUIRE_ERROR(resolveDefinition(grouped), Ec::InvalidParam,
                      "has regions and declares a \"region\" field");

        // ... and only there: a type with an origin keeps its own "region"
        auto own = credentialNode(ownType());
        own["propertyDefinitions"]["fx.region"] =
            R"js({ "type": "string", "title": "Region", "default": "us-east-1" })js"_json;
        own["credentials"]["properties"].append("fx.region");
        auto ownDef = resolveDefinition(own);
        REQUIRE_NO_ERROR(ownDef);
        REQUIRE(ownDef->serviceSchema["credentials"]["properties"].size() == 4u);
        CHECK(ownDef->serviceSchema["credentials"]["properties"][3]["default"] == "us-east-1");
        CHECK_FALSE(ownDef->serviceSchema["credentials"]["properties"][3].isMember("enum"));

        // Nor a group named "region" at its top level: a group has no path,
        // but the added field would share its name
        auto group = credentialNode(regional);
        group["propertyDefinitions"]["fx.region"] =
            R"js({ "title": "Region", "properties": ["fx.collection"] })js"_json;
        group["credentials"]["properties"].append("fx.region");
        REQUIRE_ERROR(resolveDefinition(group), Ec::InvalidParam,
                      "has regions and declares a \"region\" field");

        // A placement may read the region the engine adds, as any field
        auto reading = regional;
        reading["auth"].append(
            R"js({ "type": "header", "name": "x-region", "value": "$region" })js"_json);
        auto readingDef = resolveDefinition(credentialNode(reading));
        REQUIRE_NO_ERROR(readingDef);
        CHECK(readingDef->serviceSchema["credentials"]["auth"][1]["value"] == "$region");
        // ... but not one the type declares itself, read or not
        auto readingOwn = credentialNode(reading);
        readingOwn["propertyDefinitions"]["fx.region"] =
            R"js({ "type": "string", "title": "Region" })js"_json;
        readingOwn["credentials"]["properties"].append("fx.region");
        REQUIRE_ERROR(resolveDefinition(readingOwn), Ec::InvalidParam,
                      "has regions and declares a \"region\" field");
        // and a type without regions has no region field to read
        auto unregioned = ownType();
        unregioned["auth"].append(
            R"js({ "type": "header", "name": "x-region", "value": "$region" })js"_json);
        REQUIRE_ERROR(resolveDefinition(credentialNode(unregioned)),
                      Ec::InvalidParam, "reads $region, which is none of its fields");

        // A type that signs reaches a service's root in every region: its
        // signer refuses a pathed endpoint at every request, so the type is
        // refused when it loads
        auto signing = regional;
        signing["auth"] = R"js([
            { "type": "sign", "sign": "aws-sigv4", "values": { "secret": "$apikey" } }
        ])js"_json;
        signing["regions"] = R"js([
            { "id": "eu", "label": "Europe", "origin": "https://s3.eu.example.com" },
            { "id": "us", "label": "United States", "origin": "https://s3.us.example.com/" }
        ])js"_json;
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(signing)));
        auto pathed = signing;
        pathed["regions"][1]["origin"] = "https://s3.us.example.com/v1";
        REQUIRE_ERROR(resolveDefinition(credentialNode(pathed)), Ec::InvalidParam,
                      "has the region us whose origin has a base path, which a "
                      "signing type's requests cannot carry (the signer "
                      "refuses a pathed endpoint)");
    }

    SECTION("host templates: one plain field as the host's leftmost labels") {
        // The connection's url field (a plain string) before a fixed suffix
        auto templated = ownType();
        templated["origin"] = "https://$url.example.com";
        auto def = resolveDefinition(credentialNode(templated));
        REQUIRE_NO_ERROR(def);
        CHECK(def->serviceSchema["credentials"]["origin"] == "https://$url.example.com");
        CHECK_FALSE(def->serviceSchema["credentials"].isMember("hostLabels"));
        for (const int labels : {1, 4}) {
            auto counted = templated;
            counted["hostLabels"] = labels;
            auto countedDef = resolveDefinition(credentialNode(counted));
            REQUIRE_NO_ERROR(countedDef);
            CHECK(countedDef->serviceSchema["credentials"]["hostLabels"] == labels);
        }
        auto deep = templated;
        deep["origin"] = "https://$url.eu.api-1.example.co.uk";
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(deep)));

        // Each breaks one member of a valid type with a host template
        const std::vector<std::pair<json::Value, const char *>> broken{
            {R"js({ "origin": "http://$url.example.com" })js"_json,
             "is a host template, which is https only"},
            {R"js({ "origin": "https://$url.example.com:8443" })js"_json,
             "is a host template with a port, path, query or user information"},
            {R"js({ "origin": "https://$url.example.com/v1" })js"_json,
             "with a port, path, query or user information"},
            {R"js({ "origin": "https://$url.example.com?x=1" })js"_json,
             "with a port, path, query or user information"},
            {R"js({ "origin": "https://$url.example.com#top" })js"_json,
             "with a port, path, query or user information"},
            {R"js({ "origin": "https://user@$url.example.com" })js"_json,
             "with a port, path, query or user information"},
            {R"js({ "origin": "https://$url@example.com" })js"_json,
             "with a port, path, query or user information"},
            {R"js({ "origin": "https://$url.$apikey.example.com" })js"_json,
             "is a host template that names more than one \"$field\""},
            {R"js({ "origin": "https://api.$url.example.com" })js"_json,
             "is a host template whose \"$field\" is not the host's leftmost part"},
            {R"js({ "origin": "https://x$url.example.com" })js"_json,
             "is not the host's leftmost part"},
            {R"js({ "origin": "https://$url-eu.example.com" })js"_json,
             "is not a whole label before the suffix"},
            {R"js({ "origin": "https://$.example.com" })js"_json,
             "is a host template whose \"$\" names no field"},
            {R"js({ "origin": "https://$url.com" })js"_json,
             "is a host template whose suffix is not two or more lowercase DNS "
             "labels"},
            {R"js({ "origin": "https://$url.Example.com" })js"_json,
             "whose suffix is not two or more lowercase DNS labels"},
            {R"js({ "origin": "https://$url.example..com" })js"_json,
             "whose suffix is not two or more lowercase DNS labels"},
            {R"js({ "origin": "https://$url.-x.example.com" })js"_json,
             "whose suffix is not two or more lowercase DNS labels"},
            {R"js({ "origin": "https://$nope.example.com" })js"_json,
             "reads $nope, which is none of its fields"},
            {R"js({ "origin": "https://$apikey.example.com" })js"_json,
             "has a host template that reads $apikey, which is not a plain "
             "string field"},
            {R"js({ "origin": "https://$scopes.example.com" })js"_json,
             "reads $scopes, which is not a plain string field"},
            {R"js({ "origin": "$url", "hostLabels": 1 })js"_json,
             "has \"hostLabels\" but no host template origin"},
            {R"js({ "origin": "https://api.example.com", "hostLabels": 1 })js"_json,
             "has \"hostLabels\" but no host template origin"},
            {R"js({ "hostLabels": 0 })js"_json,
             "has \"hostLabels\" that is not 1 to 4"},
            {R"js({ "hostLabels": 5 })js"_json, "has \"hostLabels\" that is not 1 to 4"},
            {R"js({ "hostLabels": "2" })js"_json, "has \"hostLabels\" that is not 1 to 4"},
            {R"js({ "hostLabels": true })js"_json, "has \"hostLabels\" that is not 1 to 4"},
            {R"js({ "hostLabels": 2.5 })js"_json, "has \"hostLabels\" that is not 1 to 4"},
            {R"js({ "regions": [{ "id": "china", "label": "C", "origin": "https://cn.example.com" }] })js"_json,
             "has both \"origin\" and \"regions\""},
            {R"js({ "auth": [{ "type": "sign", "sign": "aws-sigv4", "values": { "secret": "$apikey" } }] })js"_json,
             "has a host template origin, which takes no sign or frame placement"},
            {R"js({ "auth": [{ "type": "frame", "pointer": "/d/token", "value": "$apikey", "when": { "/op": [2] } }] })js"_json,
             "has a host template origin, which takes no sign or frame placement"},
        };
        for (const auto &[change, expected] : broken) {
            auto type = templated;
            for (const auto &member : change.getMemberNames()) type[member] = change[member];
            INFO(_ts(change.toStyledString(), " -> ", expected));
            auto refused = resolveDefinition(credentialNode(type));
            REQUIRE_FALSE(refused);
            CHECK(refusal(refused.ccode()).contains(expected));
        }

        // The field is one at the type's top level: a connection's fields
        // are kept by path, so one in a group would never be read
        auto grouped = credentialNode(templated);
        grouped["propertyDefinitions"]["fx.host"] =
            R"js({ "type": "string", "title": "Host" })js"_json;
        grouped["propertyDefinitions"]["fx.more"] =
            R"js({ "title": "More", "properties": ["fx.host"] })js"_json;
        grouped["credentials"]["origin"] = "https://$host.example.com";
        grouped["credentials"]["properties"].append("fx.more");
        REQUIRE_ERROR(resolveDefinition(grouped), Ec::InvalidParam,
                      "has a host template that reads $host, which is not one "
                      "top-level field of the type");

        // ... as the shared types' fields are
        CHECK((*types)["pipedrive"]["properties"][0]["path"] == "company");
        CHECK((*types)["gmi"]["properties"][0]["path"] == "deployment");
    }

    SECTION("body targets are checked, and pass through as authored") {
        // Each entry of a broken list, and the refusal that names it
        const std::vector<std::pair<json::Value, const char *>> broken{
            {R"js({})js"_json, "has a \"bodyTargets\" list that is not a list"},
            {R"js([])js"_json, "names no entry - leave \"bodyTargets\" out"},
            {R"js([1])js"_json,
             "has an entry that is not {url, method, paths}"},
            {R"js([{ "url": "^/c$", "paths": ["/a"], "header": {} }])js"_json,
             "has an entry with the unknown member \"header\""},
            {R"js([{ "paths": ["/a"] }])js"_json, "has an entry with no url"},
            {R"js([{ "url": "^/c/($scopes)$", "paths": ["/a"] }])js"_json,
             "has an entry whose url names $scopes, which a body target's url "
             "may not"},
            {R"js([{ "url": "/c", "paths": ["/a"] }])js"_json,
             "has an entry with a url \"/c\" is not anchored"},
            {R"js([{ "url": "^/a|/b", "paths": ["/a"] }])js"_json,
             "has an alternative outside a group"},
            {R"js([{ "url": "^/c$", "method": "post", "paths": ["/a"] }])js"_json,
             "has an entry that has a method that is not an upper-case METHOD"},
            {R"js([{ "url": "^/c$", "method": [], "paths": ["/a"] }])js"_json,
             "has a method that is not a METHOD or a list of them"},
            {R"js([{ "url": "^/c$" }])js"_json,
             "has an entry with no \"paths\" (JSON pointers)"},
            {R"js([{ "url": "^/c$", "paths": [] }])js"_json,
             "has an entry with no \"paths\""},
            {R"js([{ "url": "^/c$", "paths": "/a" }])js"_json,
             "has an entry with no \"paths\""},
            {R"js([{ "url": "^/c$", "paths": [1] }])js"_json,
             "has a path that is not a string"},
            {R"js([{ "url": "^/c$", "paths": ["a/b"] }])js"_json,
             "has the path \"a/b\", which is not a JSON pointer starting with "
             "/"},
            {R"js([{ "url": "^/c$", "paths": [""] }])js"_json,
             "which is not a JSON pointer starting with /"},
            {R"js([{ "url": "^/c$", "paths": ["/"] }])js"_json,
             "has the path \"/\", which has an empty segment"},
            {R"js([{ "url": "^/c$", "paths": ["/a//b"] }])js"_json,
             "which has an empty segment"},
            {R"js([{ "url": "^/c$", "paths": ["/a/"] }])js"_json,
             "which has an empty segment"},
            {R"js([{ "url": "^/c$", "paths": ["/*a/b"] }])js"_json,
             "which uses * other than as a whole segment (*) or after a "
             "member's name (name*)"},
            {R"js([{ "url": "^/c$", "paths": ["/a*b/c"] }])js"_json,
             "which uses * other than as a whole segment"},
            {R"js([{ "url": "^/c$", "paths": ["/a**/b"] }])js"_json,
             "which uses * other than as a whole segment"},
            {R"js([{ "url": "^/c$", "paths": ["/***/b"] }])js"_json,
             "which uses * other than as a whole segment"},
            {R"js([{ "url": "^/c$", "paths": ["/a/**/b"] }])js"_json,
             "which uses ** - name the member a level repeats in instead"},
            {R"js([{ "url": "^/c$", "paths": ["/a/b*"] }])js"_json,
             "which ends in a repeated member - a path names one value"},
            {R"js([{ "url": "^/c$", "paths": ["/a~2"] }])js"_json,
             "which has a ~ that is not ~0 or ~1"},
            {R"js([{ "url": "^/c$", "paths": ["/a~"] }])js"_json,
             "which has a ~ that is not ~0 or ~1"},
            {R"js([{ "url": "^/c$", "paths": ["/a/**"] }])js"_json,
             "which uses ** - name the member a level repeats in instead"},
        };
        for (const auto &[targets, expected] : broken) {
            auto type = ownType();
            type["bodyTargets"] = targets;
            INFO(_ts(targets.toStyledString(), " -> ", expected));
            auto refused = resolveDefinition(credentialNode(type));
            REQUIRE_FALSE(refused);
            CHECK(refusal(refused.ccode()).contains(expected));
        }

        // A valid entry, which a limit test repeats
        const auto entry = R"js({
            "url": "^/c/[^/]+/q$", "method": "POST", "paths": ["/a/b"]
        })js"_json;

        // More than 32 entries, 16 paths an entry, 256 characters a path
        auto many = ownType();
        many["bodyTargets"] = json::Value{json::arrayValue};
        for (size_t count = 0; count < 33; ++count)
            many["bodyTargets"].append(entry);
        REQUIRE_ERROR(resolveDefinition(credentialNode(many)), Ec::InvalidParam,
                      "has 33 entries: a type has at most 32");

        auto wide = ownType();
        wide["bodyTargets"] = json::Value{json::arrayValue};
        wide["bodyTargets"].append(entry);
        for (size_t count = 1; count < 17; ++count)
            wide["bodyTargets"][0]["paths"].append(_ts("/p", count));
        REQUIRE_ERROR(resolveDefinition(credentialNode(wide)), Ec::InvalidParam,
                      "has an entry with 17 paths: an entry has at most 16");

        auto longPath = ownType();
        longPath["bodyTargets"] = json::Value{json::arrayValue};
        longPath["bodyTargets"].append(entry);
        longPath["bodyTargets"][0]["paths"][0] =
            _ts("/", std::string(256, 'a'));
        REQUIRE_ERROR(resolveDefinition(credentialNode(longPath)),
                      Ec::InvalidParam,
                      "has a path of 257 characters: a path is at most 256");

        // A type with body targets has the scopes field they come from
        auto unscoped = ownType();
        unscoped["properties"] = R"js(["fx.url", "fx.apikey"])js"_json;
        unscoped["allow"] = R"js([{ "url": "^/c/" }])js"_json;
        unscoped["bodyTargets"] = json::Value{json::arrayValue};
        unscoped["bodyTargets"].append(entry);
        REQUIRE_ERROR(resolveDefinition(credentialNode(unscoped)),
                      Ec::InvalidParam,
                      "has \"bodyTargets\" but no \"scopes\" field at its top "
                      "level");

        // What the checks accept, at every limit, passed through as authored
        auto valid = ownType();
        valid["bodyTargets"] = R"js([
            { "url": "^/c/[^/]+/q$", "method": "POST",
              "paths": ["/lookup_from/collection", "/prefetch*/lookup_from/collection"] },
            { "url": "^/c/[^/]+$", "method": ["PUT", "PATCH"], "paths": ["/init_from/collection"] },
            { "url": "^/c/(a|b)/x$", "paths": ["/*/name", "/a*/*/name", "/a~0b/c~1d*/e"] }
        ])js"_json;
        for (size_t count = 3; count < 32; ++count)
            valid["bodyTargets"].append(entry);
        for (size_t count = 1; count < 16; ++count)
            valid["bodyTargets"][3]["paths"].append(_ts("/p", count));
        valid["bodyTargets"][4]["paths"][0] = _ts("/", std::string(255, 'a'));
        // Rules that read the query: a parameter that must be there, and
        // what every parameter's name may be
        valid["allow"] = R"js([
            { "url": "^/($scopes)/?$", "method": ["GET", "HEAD"], "query": { "restype": "^container$" } },
            { "url": "^/($scopes)/?$", "queryNames": "^(list-type|prefix)$" }
        ])js"_json;
        valid["deny"] = R"js([{ "url": "^/[^/]+/.", "queryNames": "^(acl|retention)$" }])js"_json;
        auto def = resolveDefinition(credentialNode(valid));
        REQUIRE_NO_ERROR(def);
        CHECK(def->serviceSchema["credentials"]["bodyTargets"] ==
              valid["bodyTargets"]);
        CHECK(def->serviceSchema["credentials"]["allow"] == valid["allow"]);
        CHECK(def->serviceSchema["credentials"]["deny"] == valid["deny"]);
    }

    SECTION("a rule std::regex would compile too deep is refused first") {
        // "^" + prefix, then count copies of c, then suffix
        const auto pattern = [](const char *prefix, size_t count, char c,
                                const char *suffix = "") {
            return _ts("^", prefix, std::string(count, c), suffix);
        };

        // Longer than 1024 characters
        auto longRule = ownType();
        longRule["allow"][0]["url"] = pattern("/", 1100, 'a');
        REQUIRE_ERROR(resolveDefinition(credentialNode(longRule)),
                      Ec::InvalidParam,
                      "has a url of 1102 characters: a pattern is at most "
                      "1024");

        // Groups nested deeper than 64
        auto deepRule = ownType();
        deepRule["allow"][0]["url"] =
            pattern("", 65, '(', _ts("a", std::string(65, ')')).c_str());
        REQUIRE_ERROR(resolveDefinition(credentialNode(deepRule)),
                      Ec::InvalidParam, "nests groups deeper than 64 levels");

        // A header's pattern is held to the same limits
        auto longHeader = ownType();
        longHeader["deny"][0]["header"]["x-mode"] = pattern("", 1100, 'a');
        REQUIRE_ERROR(resolveDefinition(credentialNode(longHeader)),
                      Ec::InvalidParam,
                      "has a header x-mode of 1101 characters");

        // At both limits a rule is accepted
        auto atLimits = ownType();
        atLimits["allow"] = json::Value{json::arrayValue};
        atLimits["allow"].append(json::Value{});
        atLimits["allow"][0]["url"] = pattern("/", 1022, 'a');
        atLimits["allow"].append(json::Value{});
        atLimits["allow"][1]["url"] =
            pattern("", 64, '(', _ts("a", std::string(64, ')')).c_str());
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(atLimits)));

        // And so are the shared Qdrant type's own rules
        auto qdrantRules = ownType();
        qdrantRules.removeMember("deny");
        for (const auto *key : {"allow", "deny"})
            if ((*types)["qdrant"].isMember(key))
                qdrantRules[key] = (*types)["qdrant"][key];
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(qdrantRules)));
    }

    SECTION("a reversed range is refused by the engine, not the library") {
        // libc++'s std::regex accepts each of these (it matches nothing)
        // and MSVC's refuses it, so the engine finds them itself; the
        // proxy's reversed_range (test_rules.py) refuses the same ones
        // with the same words
        const std::vector<std::pair<std::string, std::string>> reversed{
            {R"(^/c/[z-a])", "z-a"},
            {R"(^/c/[^z-a])", "z-a"},
            {R"(^/c/[0-9b-a])", "b-a"},
            {R"(^/c/[a-z-0z-a])", "z-a"},
            {R"(^/c/[\x5a-\x41])", R"(\x5a-\x41)"},
            {R"(^/c/[a-\]])", R"(a-\])"},
            {R"(^/c/[\]-\-])", R"(\]-\-)"},
            {R"(^/c/[\n-\t])", R"(\n-\t)"},
            {"^/c/[\xC3\xA9-z]", "\xC3\xA9-z"},
            {R"(^/c/[a]/[z-a])", "z-a"},
            // A named element's "]" does not end the class
            {R"(^/c/[[:alpha:]z-a])", "z-a"},
            // ... and a member with no value starts no range
            {R"(^/c/[[:alpha:]-z-a])", "z-a"},
        };
        for (const auto &[pattern, range] : reversed) {
            INFO(pattern);
            auto type = ownType();
            type["allow"][0]["url"] = pattern.c_str();
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam,
                          _ts("has a url \"", pattern,
                              "\" has a reversed range ", range, " in a class"));
        }

        // A header's, a query parameter's and queryNames' patterns too
        auto header = ownType();
        header["deny"][0]["header"]["x-mode"] = "^[9-0]";
        REQUIRE_ERROR(resolveDefinition(credentialNode(header)),
                      Ec::InvalidParam,
                      "has a header x-mode \"^[9-0]\" has a reversed range 9-0 "
                      "in a class");
        auto names = ownType();
        names["deny"][0]["queryNames"] = "^[z-a]$";
        REQUIRE_ERROR(resolveDefinition(credentialNode(names)),
                      Ec::InvalidParam,
                      "has queryNames \"^[z-a]$\" has a reversed range z-a");

        // What still loads: an escaped "-" is no range, an escaped "]"
        // starts one, "-" first or last is itself, a negated class, an
        // escaped "[" opens no class
        auto valid = ownType();
        valid["allow"] = json::Value{json::arrayValue};
        for (const auto *pattern :
             {R"(^/c/[a\-z])", R"(^/c/[\]-a])", R"(^/c/[\]a])", R"(^/c/[-a])",
              R"(^/c/[a-])", R"(^/c/[^/]+$)", R"(^/c/[\--/])", R"(^/c/[+--])",
              R"(^/c/[\x41-\x5a])", R"(^/c/[a-a])", R"(^/c/\[z-a\])"}) {
            json::Value rule{json::objectValue};
            rule["url"] = pattern;
            valid["allow"].append(rule);
        }
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(valid)));

        // No reversed range, but outside the grammar (R330): a "-" after a
        // range, and a POSIX class. The proxy's CLASSES_OUTSIDE_THE_GRAMMAR
        // (test_rules.py) holds the same ones
        const std::vector<std::pair<std::string, std::string>> outside{
            {"^/c/[a-z-0]",
             "has a - in a class that is neither a range nor its first or last "
             "member"},
            {"^/c/[[:alpha:]a-z]", "has a [ inside a class"},
            {"^/c/[[:digit:]]", "has a [ inside a class"},
        };
        for (const auto &[pattern, refusal] : outside) {
            INFO(pattern);
            auto type = ownType();
            type["allow"][0]["url"] = pattern.c_str();
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam,
                          _ts("has a url \"", pattern, "\" ", refusal));
        }
    }

    SECTION("a pattern outside the grammar is refused in the proxy's words") {
        // The grammar both regex engines read alike (patternGrammar, R330).
        // The proxy's GRAMMAR_TAKES and GRAMMAR_REFUSES (test_rules.py) are
        // the same lists, and its pattern_grammar refuses each in these
        // words
        const std::vector<std::string> takes{
            "^/",
            "^/a.b$",
            "^/v1\\.0/\\(x\\)\\[y\\]\\{z\\}\\*\\+\\?\\|\\^\\$\\/\\-\\!\\#",
            "^/\\d+\\D\\w*\\W?\\bx\\B",
            "^/\\n\\r\\t\\f\\v\\x41\\x7f",
            "^/(a|b)(?:c|)()",
            "^/(?:a(b(c)))",
            "^/a*?b+?c??d{2}e{2,}f{2,5}g{0,1000}?",
            "^/[^/"
            "]+[$][a-z0-9_.-][-a][a-][\\]\\[\\-\\\\][\\d\\w\\D\\W][\\n-\\r]["
            "\\x00-\\x7f][.$|()*+?{}^]",
            "^/c/($scopes)(/|$)",
            "^/c/(?:$scopes)/?$",
            "^(/a)?$",
            "^ x",
        };
        auto valid = ownType();
        valid["allow"] = json::Value{json::arrayValue};
        for (const auto &pattern : takes) {
            json::Value rule{json::objectValue};
            rule["url"] = pattern.c_str();
            valid["allow"].append(rule);
        }
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(valid)));
        for (const auto &pattern : takes) {
            INFO(pattern);
            auto type = ownType();
            type["allow"][0]["url"] = pattern.c_str();
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(type)));
        }

        const std::vector<std::pair<std::string, std::string>> refuses{
            {"^/\x01"
             "",
             "holds a control or non-ASCII character"},
            {"^/\x09"
             "",
             "holds a control or non-ASCII character"},
            {"^/\xC3"
             "\xA9"
             "",
             "holds a control or non-ASCII character"},
            {"^/[\xC3"
             "\xA9"
             "]",
             "holds a control or non-ASCII character"},
            {"^/\\\xC3"
             "\xA9"
             "",
             "holds a control or non-ASCII character"},
            {"^/\\", "ends with a lone \\"},
            {"^/(a)\\1", "uses a backreference"},
            {"^/(?<n>a)\\k<n>",
             "uses a (? form other than (?:, which a linear-time engine "
             "refuses"},
            {"^/\\s",
             "uses the escape \\s, which not every regex engine reads alike"},
            {"^/\\S",
             "uses the escape \\S, which not every regex engine reads alike"},
            {"^/\\p{L}",
             "uses the escape \\p, which not every regex engine reads alike"},
            {"^/\\Qa\\E",
             "uses the escape \\Q, which not every regex engine reads alike"},
            {"^/a\\z",
             "uses the escape \\z, which not every regex engine reads alike"},
            {"^/\\Aa",
             "uses the escape \\A, which not every regex engine reads alike"},
            {"^/\\a",
             "uses the escape \\a, which not every regex engine reads alike"},
            {"^/\\u0041",
             "uses the escape \\u, which not every regex engine reads alike"},
            {"^/\\cJ",
             "uses the escape \\c, which not every regex engine reads alike"},
            {"^/\\012",
             "uses the escape \\0, which not every regex engine reads alike"},
            {"^/\\_",
             "uses the escape \\_, which not every regex engine reads alike"},
            {"^/[\\b]",
             "uses the escape \\b, which not every regex engine reads alike"},
            {"^/[\\1]",
             "uses the escape \\1, which not every regex engine reads alike"},
            {"^/\\x{41}",
             "has a \\x escape that is not two hex digits of an ASCII "
             "character"},
            {"^/\\x80",
             "has a \\x escape that is not two hex digits of an ASCII "
             "character"},
            {"^/\\x4",
             "has a \\x escape that is not two hex digits of an ASCII "
             "character"},
            {"^/\\$scopes",
             "escapes a $ before a name: write [$] for the character"},
            {"^/c/$scopes", "must hold $scopes as a whole group: ($scopes)"},
            {"^/c/[$scopes]", "must hold $scopes as a whole group: ($scopes)"},
            {"^/c/($scopes|x)",
             "must hold $scopes as a whole group: ($scopes)"},
            {"^/c/($apikey)", "names $apikey: a rule may name only $scopes"},
            {"^/(?i)a",
             "uses a (? form other than (?:, which a linear-time engine "
             "refuses"},
            {"^/(?s:.)",
             "uses a (? form other than (?:, which a linear-time engine "
             "refuses"},
            {"^/(?P<n>a)",
             "uses a (? form other than (?:, which a linear-time engine "
             "refuses"},
            {"^/(?",
             "uses a (? form other than (?:, which a linear-time engine "
             "refuses"},
            {"^/"
             "((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((((("
             "))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))))"
             ")",
             "nests groups deeper than 64 levels"},
            {"^/a)", "closes a group it never opened"},
            {"^/a|b",
             "has an alternative outside a group, which is not anchored"},
            {"^/(a", "leaves a group or a class open"},
            {"^/[a", "leaves a group or a class open"},
            {"^/[^", "leaves a group or a class open"},
            {"^*", "has a repeat with nothing before it to repeat"},
            {"^/a$*", "has a repeat with nothing before it to repeat"},
            {"^/\\b+", "has a repeat with nothing before it to repeat"},
            {"^/(*a)", "has a repeat with nothing before it to repeat"},
            {"^/(a|*)", "has a repeat with nothing before it to repeat"},
            {"^/a**", "has a repeat with nothing before it to repeat"},
            {"^/a*+", "has a repeat with nothing before it to repeat"},
            {"^/a{2}{3}", "has a repeat with nothing before it to repeat"},
            {"^/a???", "has a repeat with nothing before it to repeat"},
            {"^{2}", "has a repeat with nothing before it to repeat"},
            {"^/a{", "has a lone {: write \\{ for the character"},
            {"^/a{,3}", "has a lone {: write \\{ for the character"},
            {"^/a{x}", "has a lone {: write \\{ for the character"},
            {"^/a{2,3", "has a lone {: write \\{ for the character"},
            {"^/a}", "has a lone }: write \\} for the character"},
            {"^/a]", "has a lone ]: write \\] for the character"},
            {"^/a{1001}",
             "has a repeat count above 1000, or with its least above its most"},
            {"^/a{2,1001}",
             "has a repeat count above 1000, or with its least above its most"},
            {"^/a{99999999999999999999}",
             "has a repeat count above 1000, or with its least above its most"},
            {"^/a{3,2}",
             "has a repeat count above 1000, or with its least above its most"},
            {"^/[]a]",
             "has a class that is empty or starts with ] (write \\] for the "
             "character)"},
            {"^/[^]a]",
             "has a class that is empty or starts with ] (write \\] for the "
             "character)"},
            {"^/[]",
             "has a class that is empty or starts with ] (write \\] for the "
             "character)"},
            {"^/[[:alpha:]]",
             "has a [ inside a class (write \\[ for the character; a POSIX "
             "class such as [:alpha:] is not read alike)"},
            {"^/[a[]",
             "has a [ inside a class (write \\[ for the character; a POSIX "
             "class such as [:alpha:] is not read alike)"},
            {"^/[a-c-e]",
             "has a - in a class that is neither a range nor its first or last "
             "member (write \\- for the character)"},
            {"^/[\\d-z]",
             "has a range with a class escape such as \\d at one end"},
            {"^/[a-\\w]",
             "has a range with a class escape such as \\d at one end"},
        };
        for (const auto &[pattern, refusal] : refuses) {
            INFO(pattern);
            auto type = ownType();
            type["allow"][0]["url"] = pattern.c_str();
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam,
                          _ts("has a url \"", pattern, "\" ", refusal));
        }

        // A header's, a query parameter's and queryNames' patterns too
        auto header = ownType();
        header["deny"][0]["header"]["x-mode"] = R"(^\s)";
        REQUIRE_ERROR(resolveDefinition(credentialNode(header)),
                      Ec::InvalidParam,
                      "has a header x-mode \"^\\s\" uses the escape \\s, which "
                      "not every regex engine reads alike");
        auto query = ownType();
        query["deny"][0]["query"]["comp"] = R"(^\s)";
        REQUIRE_ERROR(resolveDefinition(credentialNode(query)),
                      Ec::InvalidParam,
                      "\"^\\s\" uses the escape \\s, which not every regex "
                      "engine reads alike");
        auto names = ownType();
        names["deny"][0]["queryNames"] = R"(^\s)";
        REQUIRE_ERROR(resolveDefinition(credentialNode(names)),
                      Ec::InvalidParam,
                      "has queryNames \"^\\s\" uses the escape \\s");
    }

    SECTION("an objectPaths member is checked in the proxy's words") {
        // R261: where a provider takes an object's name as data after a
        // scope. The proxy's OBJECT_PATHS_TAKEN and OBJECT_PATHS_REFUSED
        // (test_rules.py) are the same lists, and its parse_object_paths
        // refuses each in these words
        const std::vector<json::Value> taken{
            R"js(["/{scope}/{object*}"])js"_json,
            R"js(["/storage/v1/b/{scope}/o/{object}", "/download/storage/v1/b/{scope}/o/{object}"])js"_json,
            R"js(["/a.b~c_d-e/{scope}/{object}"])js"_json,
            R"js(["/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}"])js"_json,
        };
        for (const auto &paths : taken) {
            INFO(paths.toStyledString());
            auto type = ownType();
            type["objectPaths"] = paths;
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(type)));
        }

        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js([])js"_json, "it lists 1 to 8 path templates"},
            {R"js("/{scope}/{object*}")js"_json,
             "it lists 1 to 8 path templates"},
            {R"js(["/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}", "/{scope}/{object}"])js"_json,
             "it lists 1 to 8 path templates"},
            {R"js([7])js"_json, "each template starts with \"/\""},
            {R"js(["{scope}/{object}"])js"_json,
             "each template starts with \"/\""},
            {R"js(["/b/{object}"])js"_json,
             "\"/b/{object}\" holds {scope} exactly once"},
            {R"js(["/{scope}/{scope}/{object}"])js"_json,
             "\"/{scope}/{scope}/{object}\" holds {scope} exactly once"},
            {R"js(["/{scope}/o"])js"_json,
             "\"/{scope}/o\" ends with {object} or {object*}"},
            {R"js(["/{scope}"])js"_json,
             "\"/{scope}\" ends with {object} or {object*}"},
            {R"js(["/{object}/{scope}/{object}"])js"_json,
             "\"/{object}/{scope}/{object}\" has the segment \"{object}\", "
             "which is neither {scope}, {object} nor a literal of letters, "
             "digits, \"-\", \".\", \"_\" or \"~\""},
            {R"js(["/a/../{scope}/{object}"])js"_json,
             "\"/a/../{scope}/{object}\" has the segment \"..\", which is "
             "neither {scope}, {object} nor a literal of letters, digits, "
             "\"-\", \".\", \"_\" or \"~\""},
            {R"js(["/a b/{scope}/{object}"])js"_json,
             "\"/a b/{scope}/{object}\" has the segment \"a b\", which is "
             "neither {scope}, {object} nor a literal of letters, digits, "
             "\"-\", \".\", \"_\" or \"~\""},
            {R"js(["//{scope}/{object}"])js"_json,
             "\"//{scope}/{object}\" has the segment \"\", which is neither "
             "{scope}, {object} nor a literal of letters, digits, \"-\", "
             "\".\", \"_\" or \"~\""},
        };
        for (const auto &[paths, refusal] : refused) {
            INFO(paths.toStyledString());
            auto type = ownType();
            type["objectPaths"] = paths;
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam,
                          _ts("has an \"objectPaths\" list where ", refusal));
        }

        // Only where there are scopes: the scope a name follows is one the
        // connection lists
        auto unscoped = ownType();
        unscoped.removeMember("allow");
        unscoped["properties"] = R"js(["fx.url", "fx.apikey"])js"_json;
        unscoped.removeMember("scopes");
        unscoped["objectPaths"] = R"js(["/{scope}/{object*}"])js"_json;
        REQUIRE_ERROR(resolveDefinition(credentialNode(unscoped)),
                      Ec::InvalidParam,
                      "has \"objectPaths\" but no \"scopes\" field");
    }

    SECTION("a tls member is checked in the proxy's words") {
        // O7: a store's own TLS. The proxy's TLS_TAKEN and TLS_REFUSED
        // (test_credential_types.py) are the same lists, and its _tls refuses
        // each in these words. The fixture type is a plain one (url, apikey
        // secret): verify is refused on it, as on any type that does not sign
        const std::vector<json::Value> taken{
            R"js({"ca": "$url"})js"_json,
        };
        for (const auto &tls : taken) {
            INFO(tls.toStyledString());
            auto type = ownType();
            type["tls"] = tls;
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(type)));
        }

        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js({"x": "$url"})js"_json,
             "has a \"tls\" that is not {\"ca\": \"$field\", \"verify\": "
             "\"$field\"}"},
            {R"js({})js"_json,
             "has a \"tls\" that is not {\"ca\": \"$field\", \"verify\": "
             "\"$field\"}"},
            {R"js([])js"_json,
             "has a \"tls\" that is not {\"ca\": \"$field\", \"verify\": "
             "\"$field\"}"},
            {R"js({"ca": "url"})js"_json,
             "has a \"tls\" that is not {\"ca\": \"$field\", \"verify\": "
             "\"$field\"}"},
            {R"js({"ca": "$"})js"_json,
             "has a \"tls\" that is not {\"ca\": \"$field\", \"verify\": "
             "\"$field\"}"},
            {R"js({"verify": "$url"})js"_json,
             "has a \"tls\" verify, which only a type whose requests are "
             "signed may name: any other would send its secret to whoever "
             "answers"},
            {R"js({"ca": "$url", "verify": "$url"})js"_json,
             "has a \"tls\" whose ca and verify both read $url: a CA's text "
             "and the verify switch are two fields"},
            {R"js({"ca": "$nope"})js"_json,
             "reads $nope, which is none of its fields"},
            {R"js({"ca": "$apikey"})js"_json,
             "has a \"tls\" that reads $apikey, a field with \"secret\": true "
             "- a CA and the verify switch are plain fields"},
        };
        for (const auto &[tls, refusal] : refused) {
            INFO(tls.toStyledString());
            auto type = ownType();
            type["tls"] = tls;
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam, refusal.c_str());
        }
    }

    SECTION("a customOrigin member is checked in the proxy's words") {
        // A connection's own origin. The proxy's CUSTOM_ORIGIN_TAKEN and
        // CUSTOM_ORIGIN_REFUSED (test_credential_types.py) are the same lists,
        // and its _custom_origin refuses each in these words. The fixture type
        // is a plain one (url, apikey secret)
        const std::vector<json::Value> taken{
            R"js("$url")js"_json,
        };
        for (const auto &custom : taken) {
            INFO(custom.toStyledString());
            auto type = ownType();
            type["customOrigin"] = custom;
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(type)));
        }

        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js("url")js"_json,
             "has a \"customOrigin\" that is not \"$field\""},
            {R"js("$")js"_json,
             "has a \"customOrigin\" that is not \"$field\""},
            {R"js(7)js"_json, "has a \"customOrigin\" that is not \"$field\""},
            {R"js("$nope")js"_json, "reads $nope, which is none of its fields"},
            {R"js("$apikey")js"_json,
             "has a \"customOrigin\" that reads $apikey, a field with "
             "\"secret\": true - an origin is a plain field"},
        };
        for (const auto &[custom, refusal] : refused) {
            INFO(custom.toStyledString());
            auto type = ownType();
            type["customOrigin"] = custom;
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam, refusal.c_str());
        }
    }

    SECTION("a checks member is checked in the proxy's words") {
        // The checks made of a secret field's value when a connection is
        // saved. The proxy's CHECKS_TAKEN and CHECKS_REFUSED
        // (test_credential_types.py) are the same lists, and its _checks
        // refuses each in these words. The fixture type is a plain one (url,
        // apikey secret); the known checks are its SECRET_CHECKS
        const std::vector<json::Value> taken{
            R"js({ "apikey": "arangodb-jwt" })js"_json,
        };
        for (const auto &checks : taken) {
            INFO(checks.toStyledString());
            auto type = ownType();
            type["checks"] = checks;
            auto loaded = resolveDefinition(credentialNode(type));
            REQUIRE_NO_ERROR(loaded);
            // It rides the resolved type to the proxy
            CHECK(loaded->serviceSchema["credentials"]["checks"] == checks);
        }

        const auto form = "has a \"checks\" that is not an object of its "
                          "secret fields, each naming a check";
        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js({})js"_json, form},
            {R"js([])js"_json, form},
            {R"js("arangodb-jwt")js"_json, form},
            {R"js({ "apikey": 7 })js"_json, form},
            {R"js({ "apikey": ["arangodb-jwt"] })js"_json, form},
            {R"js({ "apikey": "jwt" })js"_json,
             "has a \"checks\" naming jwt, which is no check the proxy makes "
             "(arangodb-jwt)"},
            {R"js({ "nope": "arangodb-jwt" })js"_json,
             "reads $nope, which is none of its fields"},
            {R"js({ "url": "arangodb-jwt" })js"_json,
             "has a \"checks\" on $url, a field without \"secret\": true - "
             "a check is made of a secret field only"},
        };
        for (const auto &[checks, refusal] : refused) {
            INFO(checks.toStyledString());
            auto type = ownType();
            type["checks"] = checks;
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam, refusal.c_str());
        }

        // A login type may name one, of a secret field only (the proxy's
        // test_a_type_names_no_checks_by_default_and_a_login_type_may_name_one)
        auto login = loginType();
        login["checks"] = R"js({ "password": "arangodb-jwt" })js"_json;
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(login)));
        login["checks"] = R"js({ "user": "arangodb-jwt" })js"_json;
        REQUIRE_ERROR(resolveDefinition(credentialNode(login)),
                      Ec::InvalidParam,
                      "has a \"checks\" on $user, a field without "
                      "\"secret\": true - a check is made of a secret field "
                      "only");
    }

    SECTION("a defaultPort member is checked in the proxy's words") {
        // The port a connection's own URL goes to when it names none. The
        // proxy's DEFAULT_PORT_TAKEN and DEFAULT_PORT_REFUSED
        // (test_credential_types.py) are the same lists, and its _default_port
        // refuses each in these words. The fixture type's origin is "$url".
        // One port for every scheme, or an object of them by scheme
        for (const auto &port :
             {R"js(6333)js"_json, R"js(1)js"_json, R"js(65535)js"_json,
              R"js({"http": 19530})js"_json, R"js({"https": 8443})js"_json,
              R"js({"http": 19530, "https": 443})js"_json}) {
            INFO(port.toStyledString());
            auto type = ownType();
            type["defaultPort"] = port;
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(type)));
        }

        const std::string notAPort =
            "has a \"defaultPort\" that is neither a port from 1 to 65535 nor "
            "an object of them by scheme";
        const std::string schemes =
            "has a \"defaultPort\" whose schemes are not one or both of http "
            "and https";
        const std::string forHttp =
            "has a \"defaultPort\" whose port for http is not one from 1 to "
            "65535";
        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js(0)js"_json, notAPort},
            {R"js(65536)js"_json, notAPort},
            {R"js(-1)js"_json, notAPort},
            {R"js(6333.0)js"_json, notAPort},
            {R"js("6333")js"_json, notAPort},
            {R"js(true)js"_json, notAPort},
            {R"js(null)js"_json, notAPort},
            {R"js([6333])js"_json, notAPort},
            {R"js({})js"_json, schemes},
            {R"js({"ftp": 21})js"_json, schemes},
            {R"js({"HTTP": 19530})js"_json, schemes},
            {R"js({"http": 19530, "grpc": 1})js"_json, schemes},
            {R"js({"http": 0})js"_json, forHttp},
            {R"js({"http": "19530"})js"_json, forHttp},
            {R"js({"http": 19530.0})js"_json, forHttp},
            {R"js({"http": true})js"_json, forHttp},
            {R"js({"http": null})js"_json, forHttp},
            {R"js({"https": 70000})js"_json,
             "has a \"defaultPort\" whose port for https is not one from 1 to "
             "65535"},
        };
        for (const auto &[port, refusal] : refused) {
            INFO(port.toStyledString());
            auto type = ownType();
            type["defaultPort"] = port;
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam, refusal.c_str());
        }

        // Only a type whose origin is a connection's field: a fixed origin
        // names its own port
        auto fixed = ownType();
        fixed["origin"] = "https://api.example.com";
        fixed["defaultPort"] = 6333;
        REQUIRE_ERROR(resolveDefinition(credentialNode(fixed)),
                      Ec::InvalidParam,
                      "has a \"defaultPort\", which only a type whose origin "
                      "is a connection's field (\"$field\") takes");

        // A login type's login lane resolves its own origin
        auto database = loginType();
        database["defaultPort"] = 5432;
        REQUIRE_ERROR(resolveDefinition(credentialNode(database)),
                      Ec::InvalidParam,
                      "has \"defaultPort\", which a login type (one with a "
                      "\"protocol\") does not take");
    }

    SECTION("an originList member is checked in the proxy's words") {
        // How many origins a connection's origin field may hold, which the
        // proxy's relay fails over among (python-arango's endpoint list). The
        // proxy's ORIGIN_LIST_TAKEN and ORIGIN_LIST_REFUSED
        // (test_credential_types.py) are the same lists, each row's members
        // set on the fixture type (its origin "$url"), and its _origin_list
        // refuses each in these words
        const std::vector<json::Value> taken{
            R"js({ "originList": 2 })js"_json,
            R"js({ "originList": 8 })js"_json,
            R"js({ "originList": 3, "defaultPort": 8529 })js"_json,
        };
        for (const auto &members : taken) {
            INFO(members.toStyledString());
            auto type = ownType();
            for (const auto &name : members.getMemberNames())
                type[name] = members[name];
            auto loaded = resolveDefinition(credentialNode(type));
            REQUIRE_NO_ERROR(loaded);
            // It rides the resolved type to the proxy
            CHECK(loaded->serviceSchema["credentials"]["originList"] ==
                  members["originList"]);
        }

        const std::string form =
            "has an \"originList\" that is not a whole number from 2 to 8";
        const std::string notField =
            "has an \"originList\", which only a type whose origin is a "
            "connection's field (\"$field\") takes";
        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js({ "originList": 1 })js"_json, form},
            {R"js({ "originList": 9 })js"_json, form},
            {R"js({ "originList": 0 })js"_json, form},
            {R"js({ "originList": -2 })js"_json, form},
            {R"js({ "originList": 2.0 })js"_json, form},
            {R"js({ "originList": "2" })js"_json, form},
            {R"js({ "originList": true })js"_json, form},
            {R"js({ "originList": null })js"_json, form},
            {R"js({ "originList": [2] })js"_json, form},
            {R"js({ "originList": 2, "origin": "https://api.example.com" })js"_json,
             notField},
            {R"js({ "originList": 2, "customOrigin": "$url" })js"_json,
             "has both \"originList\" and \"customOrigin\": a connection "
             "names where its requests go one way only"},
        };
        for (const auto &[members, expected] : refused) {
            INFO(members.toStyledString());
            auto type = ownType();
            for (const auto &name : members.getMemberNames())
                type[name] = members[name];
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam, expected.c_str());
        }

        // A region's origin and a host template's are each one origin (the
        // proxy's test_an_origin_list_is_only_for_an_http_field_origin_type)
        auto regional = ownType();
        regional.removeMember("origin");
        regional["regions"] = R"js([
            { "id": "global", "label": "International", "origin": "https://api.example.com/v1" }
        ])js"_json;
        regional["originList"] = 2;
        REQUIRE_ERROR(resolveDefinition(credentialNode(regional)),
                      Ec::InvalidParam, notField.c_str());
        auto templated = ownType();
        templated["origin"] = "https://$url.example.com";
        templated["originList"] = 2;
        REQUIRE_ERROR(resolveDefinition(credentialNode(templated)),
                      Ec::InvalidParam, notField.c_str());

        // A frame type's socket opens to its fixed origin
        auto framed = ownType();
        framed["origin"] = "https://gateway.example.com";
        framed["auth"] = R"js([
            { "type": "frame", "pointer": "/d/token", "value": "$apikey", "when": { "/op": [2] } }
        ])js"_json;
        framed["originList"] = 2;
        REQUIRE_ERROR(resolveDefinition(credentialNode(framed)),
                      Ec::InvalidParam,
                      "takes its credential in a frame, so it has no "
                      "\"originList\"");

        // A gRPC stream goes to one origin
        auto grpcType = ownType();
        grpcType["transport"] = "grpc";
        grpcType["grpcServices"] = R"js(["milvus.proto.milvus.MilvusService"])js"_json;
        grpcType["auth"] = R"js([
            { "type": "header", "name": "authorization", "value": "$apikey", "encoding": "base64" }
        ])js"_json;
        grpcType["allow"] = R"js([{ "url": "^/milvus\\.proto\\.milvus\\.MilvusService/(Search|Query)$" }])js"_json;
        grpcType["deny"] = R"js([{ "header": { "x-mode": "^admin$" } }])js"_json;
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(grpcType)));
        grpcType["originList"] = 2;
        REQUIRE_ERROR(resolveDefinition(credentialNode(grpcType)),
                      Ec::InvalidParam,
                      "has the transport grpc, which has no \"originList\"");

        // A login type's login lane resolves its own origin (a postgres host
        // list is its own field's, R121)
        auto database = loginType();
        database["originList"] = 2;
        REQUIRE_ERROR(resolveDefinition(credentialNode(database)),
                      Ec::InvalidParam,
                      "has \"originList\", which a login type (one with a "
                      "\"protocol\") does not take");
    }

    SECTION("a scopePatterns member is checked in the proxy's words") {
        // Whether a connection's targets may be patterns. The proxy's
        // SCOPE_PATTERNS_TAKEN and SCOPE_PATTERNS_REFUSED
        // (test_credential_types.py) are the same lists, each row's members set
        // on the fixture type (url, apikey secret, scopes; its rule on
        // ^/c/($scopes)), and its parse_type refuses each in these words
        const std::vector<json::Value> taken{
            R"js({"scopePatterns": true, "objectPaths": ["/c/{scope}/{object*}"]})js"_json,
            R"js({"scopePatterns": false})js"_json,
            R"js({"scopePatterns": false, "objectPaths": ["/c/{scope}/{object*}"]})js"_json,
        };
        for (const auto &members : taken) {
            INFO(members.toStyledString());
            auto type = ownType();
            for (const auto &name : members.getMemberNames())
                type[name] = members[name];
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(type)));
        }

        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js({"scopePatterns": "true"})js"_json,
             "has a \"scopePatterns\" that is not true or false"},
            {R"js({"scopePatterns": 1})js"_json,
             "has a \"scopePatterns\" that is not true or false"},
            {R"js({"scopePatterns": null})js"_json,
             "has a \"scopePatterns\" that is not true or false"},
            {R"js({"scopePatterns": true})js"_json,
             "has \"scopePatterns\" but no \"objectPaths\": a pattern names "
             "the scope an object path starts with"},
        };
        for (const auto &[members, refusal] : refused) {
            INFO(members.toStyledString());
            auto type = ownType();
            for (const auto &name : members.getMemberNames())
                type[name] = members[name];
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam, refusal.c_str());
        }
    }

    SECTION("a scopeListing member is checked in the proxy's words") {
        // The account's listing the proxy filters to a connection's patterns.
        // The proxy's SCOPE_LISTING_TAKEN and SCOPE_LISTING_REFUSED
        // (test_credential_types.py) are the same lists, each row's members
        // set on the fixture type, and its parse_type refuses each in these
        // words
        const std::vector<json::Value> taken{
            R"js({"scopePatterns": true, "objectPaths": ["/c/{scope}/{object*}"], "scopeListing": "s3-list-buckets"})js"_json,
            R"js({"scopePatterns": true, "objectPaths": ["/c/{scope}/{object*}"], "scopeListing": "azure-list-containers"})js"_json,
            R"js({"scopeListing": ""})js"_json,
        };
        for (const auto &members : taken) {
            INFO(members.toStyledString());
            auto type = ownType();
            for (const auto &name : members.getMemberNames())
                type[name] = members[name];
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(type)));
        }

        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js({"scopePatterns": true, "objectPaths": ["/c/{scope}/{object*}"], "scopeListing": "gcs-list-buckets"})js"_json,
             "has a \"scopeListing\" that names no listing the proxy filters "
             "(s3-list-buckets or azure-list-containers)"},
            {R"js({"scopePatterns": true, "objectPaths": ["/c/{scope}/{object*}"], "scopeListing": true})js"_json,
             "has a \"scopeListing\" that names no listing the proxy filters "
             "(s3-list-buckets or azure-list-containers)"},
            {R"js({"scopeListing": "s3-list-buckets"})js"_json,
             "has \"scopeListing\" but no \"scopePatterns\": a listing is "
             "filtered to the connection's patterns"},
            {R"js({"scopePatterns": false, "scopeListing": "s3-list-buckets"})js"_json,
             "has \"scopeListing\" but no \"scopePatterns\": a listing is "
             "filtered to the connection's patterns"},
        };
        for (const auto &[members, refusal] : refused) {
            INFO(members.toStyledString());
            auto type = ownType();
            for (const auto &name : members.getMemberNames())
                type[name] = members[name];
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam, refusal.c_str());
        }
    }

    SECTION("a timeouts member is checked in the proxy's words") {
        // A type's own upstream timeouts. The proxy's TIMEOUTS_TAKEN and
        // TIMEOUTS_REFUSED (test_credential_types.py) are the same lists, and
        // its _timeouts refuses each in these words
        const std::vector<json::Value> taken{
            R"js({"connect": 60})js"_json,
            R"js({"read": 3600})js"_json,
            R"js({"connect": 1, "read": 86400})js"_json,
            R"js({"connect": 600, "read": 1.5})js"_json,
        };
        for (const auto &timeouts : taken) {
            INFO(timeouts.toStyledString());
            auto type = ownType();
            type["timeouts"] = timeouts;
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(type)));
        }

        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js({})js"_json,
             "has a \"timeouts\" that is not {\"connect\": seconds, \"read\": "
             "seconds}"},
            {R"js([])js"_json,
             "has a \"timeouts\" that is not {\"connect\": seconds, \"read\": "
             "seconds}"},
            {R"js({"write": 10})js"_json,
             "has a \"timeouts\" that is not {\"connect\": seconds, \"read\": "
             "seconds}"},
            {R"js({"connect": 0})js"_json,
             "has a \"timeouts\" connect that is not a number of seconds from "
             "1 to 600"},
            {R"js({"connect": 601})js"_json,
             "has a \"timeouts\" connect that is not a number of seconds from "
             "1 to 600"},
            {R"js({"connect": "60"})js"_json,
             "has a \"timeouts\" connect that is not a number of seconds from "
             "1 to 600"},
            {R"js({"connect": true})js"_json,
             "has a \"timeouts\" connect that is not a number of seconds from "
             "1 to 600"},
            {R"js({"read": 0.5})js"_json,
             "has a \"timeouts\" read that is not a number of seconds from 1 "
             "to 86400"},
            {R"js({"read": 86401})js"_json,
             "has a \"timeouts\" read that is not a number of seconds from 1 "
             "to 86400"},
        };
        for (const auto &[timeouts, refusal] : refused) {
            INFO(timeouts.toStyledString());
            auto type = ownType();
            type["timeouts"] = timeouts;
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam, refusal.c_str());
        }

        // A read timeout is an HTTP type's only; a login type takes a connect
        // one
        auto grpcRead = ownType();
        grpcRead["transport"] = "grpc";
        grpcRead["grpcServices"] = R"js(["pkg.Service"])js"_json;
        grpcRead["auth"] =
            R"js([{ "type": "header", "name": "authorization", "value": "$apikey" }])js"_json;
        grpcRead["allow"] = R"js([{ "url": "^/pkg\\.Service/Get$" }])js"_json;
        grpcRead["deny"] = R"js([])js"_json;
        grpcRead["timeouts"] = R"js({ "read": 60 })js"_json;
        REQUIRE_ERROR(
            resolveDefinition(credentialNode(grpcRead)), Ec::InvalidParam,
            "has a \"timeouts\" read, which only an HTTP type takes: a gRPC "
            "call carries its own deadline, and a login connection has none");
        auto loginConnect = loginType();
        loginConnect["timeouts"] = R"js({ "connect": 60 })js"_json;
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(loginConnect)));
        auto loginRead = loginType();
        loginRead["timeouts"] = R"js({ "read": 60 })js"_json;
        REQUIRE_ERROR(
            resolveDefinition(credentialNode(loginRead)), Ec::InvalidParam,
            "has a \"timeouts\" read, which only an HTTP type takes: a gRPC "
            "call carries its own deadline, and a login connection has none");
    }

    SECTION("a connect member is checked in the proxy's words") {
        // The hosts a labelled CONNECT tunnel for a connection of the type
        // may reach (R295). The proxy's CONNECT_TAKEN and CONNECT_REFUSED
        // (test_credential_types.py) are the same lists, and its _connect
        // refuses each in these words
        const std::vector<json::Value> taken{
            R"js(["files.1drv.com"])js"_json,
            R"js([".files.1drv.com"])js"_json,
            R"js(["$url.sharepoint.com", "$url-my.sharepoint.com"])js"_json,
            R"js(["api.example.com", ".example.net", "$url.example.org"])js"_json,
            R"js(["$url-0--a.x-1.example"])js"_json,
        };
        for (const auto &connect : taken) {
            INFO(connect.toStyledString());
            auto type = ownType();
            type["connect"] = connect;
            auto def = resolveDefinition(credentialNode(type));
            REQUIRE_NO_ERROR(def);
            CHECK(def->serviceSchema["credentials"]["connect"] == connect);
        }

        const std::string form =
            "has a \"connect\" that is not a list of 1 to 16 host patterns";
        const auto entry = [](size_t index) -> std::string {
            return _ts("has a \"connect\" entry ", index,
                       " that is not a host pattern: a host name of two or "
                       "more lowercase DNS labels (\"files.1drv.com\"), one "
                       "with a leading dot for it and every name under it "
                       "(\".files.1drv.com\"), or one $field leading its first "
                       "label (\"$tenant.sharepoint.com\", "
                       "\"$tenant-my.sharepoint.com\"), with no scheme, port, "
                       "path or \"*\"");
        };
        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js(null)js"_json, form},
            {R"js("files.1drv.com")js"_json, form},
            {R"js([])js"_json, form},
            {R"js({})js"_json, form},
            {R"js([1])js"_json, entry(1)},
            {R"js([""])js"_json, entry(1)},
            {R"js(["https://files.1drv.com"])js"_json, entry(1)},
            {R"js(["files.1drv.com:443"])js"_json, entry(1)},
            {R"js(["files.1drv.com/path"])js"_json, entry(1)},
            {R"js(["*.files.1drv.com"])js"_json, entry(1)},
            {R"js(["Files.1drv.com"])js"_json, entry(1)},
            {R"js(["files.1drv.com."])js"_json, entry(1)},
            {R"js(["localhost"])js"_json, entry(1)},
            {R"js([".com"])js"_json, entry(1)},
            {R"js(["$url"])js"_json, entry(1)},
            {R"js(["$url.com"])js"_json, entry(1)},
            {R"js(["$.example.com"])js"_json, entry(1)},
            {R"js(["$url$apikey.example.com"])js"_json, entry(1)},
            {R"js(["x$url.example.com"])js"_json, entry(1)},
            {R"js(["$url-.example.com"])js"_json, entry(1)},
            {R"js(["$url-My.example.com"])js"_json, entry(1)},
            {R"js(["$url*.example.com"])js"_json, entry(1)},
            {R"js(["files.1drv.com", ".com"])js"_json, entry(2)},
            {R"js(["$nope.example.com"])js"_json,
             "reads $nope, which is none of its fields"},
            {R"js(["$apikey.example.com"])js"_json,
             "has a \"connect\" that reads $apikey, a field with \"secret\": "
             "true - a host is read from a plain field"},
        };
        for (const auto &[connect, refusal] : refused) {
            INFO(connect.toStyledString());
            auto type = ownType();
            type["connect"] = connect;
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam, refusal.c_str());
        }

        // 16 hosts at most, and 253 characters a host: the proxy's
        // test_a_connect_list_holds_16_hosts_at_most_and_each_253_characters
        auto sixteen = ownType();
        sixteen["connect"] = json::Value{json::arrayValue};
        for (int index = 0; index < 16; ++index)
            sixteen["connect"].append(_ts("h", index, ".example.com"));
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(sixteen)));
        auto seventeen = sixteen;
        seventeen["connect"].append("h16.example.com");
        REQUIRE_ERROR(resolveDefinition(credentialNode(seventeen)),
                      Ec::InvalidParam, form.c_str());
        const std::string label(63, 'a');
        auto longHost = ownType();
        longHost["connect"] = json::Value{json::arrayValue};
        longHost["connect"].append(_ts(label, ".", label, ".", label, ".", label));
        REQUIRE_ERROR(resolveDefinition(credentialNode(longHost)),
                      Ec::InvalidParam, entry(1).c_str());

        // A login type takes none: its lane reads no tunnel
        auto database = loginType();
        database["connect"] = R"js(["files.1drv.com"])js"_json;
        REQUIRE_ERROR(resolveDefinition(credentialNode(database)),
                      Ec::InvalidParam,
                      "has \"connect\", which a login type (one with a "
                      "\"protocol\") does not take");
    }

    SECTION("a hostPattern member is checked in the proxy's words") {
        // The hosts a request may name in x-rr-host, in place of the type's
        // origin (Pinecone's per-index data plane). The proxy's
        // HOST_PATTERN_TAKEN and HOST_PATTERN_REFUSED
        // (test_credential_types.py) are the same lists, and its
        // _host_pattern refuses each in these words
        const std::vector<json::Value> taken{
            R"js(["*.svc.*.pinecone.io", "*.svc.private.*.pinecone.io"])js"_json,
            R"js(["pinecone.io"])js"_json,
            R"js(["api.pinecone.io"])js"_json,
            R"js(["*.example.com"])js"_json,
            R"js(["*.*.*.example.com", "a.example.com", "b-1.x.example.com", "*.y.example.com"])js"_json,
        };
        for (const auto &patterns : taken) {
            INFO(patterns.toStyledString());
            auto type = ownType();
            type["hostPattern"] = patterns;
            auto def = resolveDefinition(credentialNode(type));
            REQUIRE_NO_ERROR(def);
            // It rides the resolved type to the proxy
            CHECK(def->serviceSchema["credentials"]["hostPattern"] == patterns);
        }

        const std::string form =
            "has a \"hostPattern\" that is not a list of 1 to 4 host patterns";
        const auto entry = [](size_t index) -> std::string {
            return _ts("has a \"hostPattern\" entry ", index,
                       " that is not a host pattern: two or more lowercase "
                       "DNS labels, the last two literal and each before "
                       "them a label or \"*\" for exactly one label "
                       "(\"*.svc.*.pinecone.io\"), with no scheme, port, "
                       "path, leading dot or \"$\"");
        };
        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js(null)js"_json, form},
            {R"js("*.svc.*.pinecone.io")js"_json, form},
            {R"js([])js"_json, form},
            {R"js({})js"_json, form},
            {R"js(["a.example.com", "b.example.com", "c.example.com", "d.example.com", "e.example.com"])js"_json,
             form},
            {R"js([1])js"_json, entry(1)},
            {R"js([""])js"_json, entry(1)},
            {R"js(["https://x.pinecone.io"])js"_json, entry(1)},
            {R"js(["*.pinecone.io:443"])js"_json, entry(1)},
            {R"js(["*.pinecone.io/path"])js"_json, entry(1)},
            {R"js([".svc.pinecone.io"])js"_json, entry(1)},
            {R"js(["*.svc.pinecone.io."])js"_json, entry(1)},
            {R"js(["*.SVC.pinecone.io"])js"_json, entry(1)},
            {R"js(["*"])js"_json, entry(1)},
            {R"js(["*.io"])js"_json, entry(1)},
            {R"js(["x.*.io"])js"_json, entry(1)},
            {R"js(["*.svc.*"])js"_json, entry(1)},
            {R"js(["a*.svc.pinecone.io"])js"_json, entry(1)},
            {R"js(["**.svc.pinecone.io"])js"_json, entry(1)},
            {R"js(["*..pinecone.io"])js"_json, entry(1)},
            {R"js(["$url.pinecone.io"])js"_json, entry(1)},
            {R"js(["localhost"])js"_json, entry(1)},
            {R"js(["a.example.com", "*.com"])js"_json, entry(2)},
        };
        for (const auto &[patterns, refusal] : refused) {
            INFO(patterns.toStyledString());
            auto type = ownType();
            type["hostPattern"] = patterns;
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam, refusal.c_str());
        }

        // A frame type, and beside another way to name where requests go
        // (the proxy's test_a_host_pattern_is_refused_on_a_frame_or_login_
        // type_and_beside_a_custom_origin_or_origin_list)
        const auto pinecone = R"js(["*.svc.*.pinecone.io", "*.svc.private.*.pinecone.io"])js"_json;
        auto framed = ownType();
        framed["origin"] = "https://gateway.example.com";
        framed["auth"] = R"js([
            { "type": "frame", "pointer": "/d/token", "value": "$apikey", "when": { "/op": [2] } }
        ])js"_json;
        framed["hostPattern"] = pinecone;
        REQUIRE_ERROR(resolveDefinition(credentialNode(framed)),
                      Ec::InvalidParam,
                      "takes its credential in a frame, so it has no "
                      "\"hostPattern\"");
        auto custom = ownType();
        custom["origin"] = "https://api.pinecone.io";
        custom["customOrigin"] = "$url";
        custom["hostPattern"] = pinecone;
        REQUIRE_ERROR(resolveDefinition(credentialNode(custom)),
                      Ec::InvalidParam,
                      "has both \"hostPattern\" and \"customOrigin\": a "
                      "connection names where its requests go one way only");
        auto listed = ownType();
        listed["originList"] = 2;
        listed["hostPattern"] = pinecone;
        REQUIRE_ERROR(resolveDefinition(credentialNode(listed)),
                      Ec::InvalidParam,
                      "has both \"hostPattern\" and \"originList\": a "
                      "connection names where its requests go one way only");

        // A fixed origin (Pinecone's control plane) takes it, and so does a
        // gRPC type: the member works on both relays
        auto fixed = ownType();
        fixed["origin"] = "https://api.pinecone.io";
        fixed["hostPattern"] = pinecone;
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(fixed)));
        auto grpcType = ownType();
        grpcType["transport"] = "grpc";
        grpcType["grpcServices"] = R"js(["pinecone.VectorService"])js"_json;
        grpcType["auth"] = R"js([{ "type": "header", "name": "Api-Key", "value": "$apikey" }])js"_json;
        grpcType["allow"] = R"js([{ "url": "^/pinecone\\.VectorService/(Query|Upsert)$" }])js"_json;
        grpcType["deny"] = R"js([{ "header": { "x-mode": "^admin$" } }])js"_json;
        grpcType["hostPattern"] = pinecone;
        REQUIRE_NO_ERROR(resolveDefinition(credentialNode(grpcType)));

        // A login type takes none: its lane resolves its own origin
        auto database = loginType();
        database["hostPattern"] = pinecone;
        REQUIRE_ERROR(resolveDefinition(credentialNode(database)),
                      Ec::InvalidParam,
                      "has \"hostPattern\", which a login type (one with a "
                      "\"protocol\") does not take");
    }

    SECTION("a grpcOrigin member is checked in the proxy's words") {
        // An HTTP type's second address, where the proxy's gRPC relay sends
        // its gRPC calls (Weaviate's gRPC beside its REST). The proxy's
        // GRPC_ORIGIN_TAKEN and GRPC_ORIGIN_REFUSED
        // (test_credential_types.py) are the same lists, each set on the
        // fixture type with its grpcUrl field and its services, and its
        // _grpc_origin refuses each in these words
        const auto weaviate = [](const json::Value &spec) {
            auto type = ownType();
            type["properties"].append("fx.grpcUrl");
            type["grpcServices"] = R"js(["weaviate.v1.Weaviate"])js"_json;
            type["grpcOrigin"] = spec;
            return type;
        };
        const auto cloud = R"js({ "field": "$grpcUrl", "derive": [
            { "hostSuffixes": [".weaviate.cloud"], "hostPrefix": "grpc-", "port": 443, "tls": true },
            { "hostSuffixes": [".weaviate.network"], "hostInsert": "grpc", "port": 443, "tls": true },
            { "port": 50051 }
        ] })js"_json;
        const std::vector<json::Value> taken{
            cloud,
            R"js({ "field": "$grpcUrl", "derive": [{ "port": 50051 }] })js"_json,
            R"js({ "field": "$grpcUrl", "derive": [
                { "hostSuffixes": [".a.example", ".b.example"], "port": 1, "tls": false },
                { "port": 65535, "tls": true }
            ] })js"_json,
            R"js({ "field": "$grpcUrl", "derive": [
                { "hostSuffixes": [".a.example"], "hostPrefix": "g", "port": 443 },
                { "hostSuffixes": [".b.example"], "hostInsert": "grpc", "port": 443 },
                { "hostSuffixes": [".c.example"], "hostPrefix": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "port": 443 },
                { "port": 50051, "tls": false }
            ] })js"_json,
        };
        for (const auto &spec : taken) {
            INFO(spec.toStyledString());
            auto def = resolveDefinition(credentialNode(weaviate(spec)));
            REQUIRE_NO_ERROR(def);
            // It rides the resolved type to the proxy, its services beside it
            CHECK(def->serviceSchema["credentials"]["grpcOrigin"] == spec);
            CHECK(def->serviceSchema["credentials"]["grpcServices"] ==
                  R"js(["weaviate.v1.Weaviate"])js"_json);
        }

        const std::string form =
            "has a \"grpcOrigin\" that is not {\"field\": \"$field\", "
            "\"derive\": [rules]}";
        const std::string derive =
            "has a \"grpcOrigin\" whose \"derive\" is not a list of 1 to 4 "
            "rules, each naming \"hostSuffixes\" but the last, which names "
            "none";
        const auto rule = [](size_t index) -> std::string {
            return _ts("has a \"grpcOrigin\" derive rule ", index,
                       " that is not {\"hostSuffixes\": [\".domain.tld\"], "
                       "\"hostPrefix\": \"text\" or \"hostInsert\": "
                       "\"label\", \"port\": 1 to 65535, \"tls\": true or "
                       "false}, its port required and a prefix or an insert "
                       "only beside its suffixes");
        };
        const auto rules = [](const char *list) {
            auto spec = R"js({ "field": "$grpcUrl" })js"_json;
            spec["derive"] = json::parse(list).value();
            return spec;
        };
        const char *cloudRule =
            R"js({ "hostSuffixes": [".weaviate.cloud"], "hostPrefix": "grpc-", "port": 443, "tls": true })js";
        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js(null)js"_json, form},
            {R"js("$grpcUrl")js"_json, form},
            {R"js([])js"_json, form},
            {R"js({})js"_json, form},
            {R"js({ "field": "$grpcUrl" })js"_json, form},
            {R"js({ "derive": [{ "port": 50051 }] })js"_json, form},
            {R"js({ "field": "grpcUrl", "derive": [{ "port": 50051 }] })js"_json, form},
            {R"js({ "field": "$", "derive": [{ "port": 50051 }] })js"_json, form},
            {R"js({ "field": "$grpc-url", "derive": [{ "port": 50051 }] })js"_json, form},
            {R"js({ "field": 7, "derive": [{ "port": 50051 }] })js"_json, form},
            {R"js({ "field": "$grpcUrl", "derive": [{ "port": 50051 }], "port": 1 })js"_json, form},
            {rules("[]"), derive},
            {R"js({ "field": "$grpcUrl", "derive": { "port": 50051 } })js"_json, derive},
            {R"js({ "field": "$grpcUrl", "derive": null })js"_json, derive},
            {rules(_ts("[", cloudRule, ",", cloudRule, ",", cloudRule, ",", cloudRule, ",",
                       R"js({ "port": 50051 }])js").c_str()),
             derive},
            {rules(R"js([{ "port": 50051 }, { "port": 50051 }])js"), derive},
            {rules(_ts("[", cloudRule, "]").c_str()), derive},
            {rules(_ts(R"js([{ "port": 50051 }, )js", cloudRule, "]").c_str()), derive},
            {rules(R"js([{}])js"), rule(1)},
            {rules(R"js([7])js"), rule(1)},
            {rules(R"js([{ "port": 0 }])js"), rule(1)},
            {rules(R"js([{ "port": 65536 }])js"), rule(1)},
            {rules(R"js([{ "port": "443" }])js"), rule(1)},
            {rules(R"js([{ "port": 443.0 }])js"), rule(1)},
            {rules(R"js([{ "port": true }])js"), rule(1)},
            {rules(R"js([{ "port": 1, "tls": "yes" }])js"), rule(1)},
            {rules(R"js([{ "port": 1, "tls": null }])js"), rule(1)},
            {rules(R"js([{ "port": 1, "host": "x" }])js"), rule(1)},
            {rules(R"js([{ "hostPrefix": "grpc-", "port": 1 }])js"), rule(1)},
            {rules(R"js([{ "hostInsert": "grpc", "port": 1 }])js"), rule(1)},
            {rules(R"js([{ "hostSuffixes": ["weaviate.cloud"], "port": 1 }, { "port": 50051 }])js"),
             rule(1)},
            {rules(R"js([{ "hostSuffixes": [".cloud"], "port": 1 }, { "port": 50051 }])js"), rule(1)},
            {rules(R"js([{ "hostSuffixes": [".Weaviate.cloud"], "port": 1 }, { "port": 50051 }])js"),
             rule(1)},
            {rules(R"js([{ "hostSuffixes": [], "port": 1 }, { "port": 50051 }])js"), rule(1)},
            {rules(R"js([{ "hostSuffixes": ".weaviate.cloud", "port": 1 }, { "port": 50051 }])js"),
             rule(1)},
            {rules(R"js([{ "hostSuffixes": [".s0.example", ".s1.example", ".s2.example",
                ".s3.example", ".s4.example", ".s5.example", ".s6.example", ".s7.example",
                ".s8.example"], "port": 1 }, { "port": 50051 }])js"),
             rule(1)},
            {rules(R"js([{ "hostSuffixes": [".weaviate.cloud"], "hostPrefix": "grpc-", "port": 443,
                "tls": true, "hostInsert": "grpc" }, { "port": 50051 }])js"),
             rule(1)},
            {rules(R"js([{ "hostSuffixes": [".weaviate.cloud"], "hostPrefix": "-grpc", "port": 443,
                "tls": true }, { "port": 50051 }])js"),
             rule(1)},
            {rules(R"js([{ "hostSuffixes": [".weaviate.cloud"], "hostPrefix": "Grpc-", "port": 443,
                "tls": true }, { "port": 50051 }])js"),
             rule(1)},
            {rules(R"js([{ "hostSuffixes": [".weaviate.cloud"], "hostPrefix": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "port": 443, "tls": true }, { "port": 50051 }])js"),
             rule(1)},
            {rules(R"js([{ "hostSuffixes": [".weaviate.cloud"], "hostPrefix": "", "port": 443,
                "tls": true }, { "port": 50051 }])js"),
             rule(1)},
            {rules(R"js([{ "hostSuffixes": [".weaviate.network"], "hostInsert": "a.b", "port": 1 },
                { "port": 50051 }])js"),
             rule(1)},
            {rules(R"js([{ "hostSuffixes": [".weaviate.network"], "hostInsert": "-a", "port": 1 },
                { "port": 50051 }])js"),
             rule(1)},
            {rules(_ts("[", cloudRule, R"js(, { "port": 0 }])js").c_str()), rule(2)},
            {R"js({ "field": "$nope", "derive": [{ "port": 50051 }] })js"_json,
             "reads $nope, which is none of its fields"},
            {R"js({ "field": "$apikey", "derive": [{ "port": 50051 }] })js"_json,
             "has a \"grpcOrigin\" that reads $apikey, a field with "
             "\"secret\": true - an origin is a plain field"},
        };
        for (const auto &[spec, refusal] : refused) {
            INFO(spec.toStyledString());
            REQUIRE_ERROR(resolveDefinition(credentialNode(weaviate(spec))),
                          Ec::InvalidParam, refusal.c_str());
        }

        // Where it may not stand (the proxy's test_a_grpc_origin_stands_only_
        // on_an_http_header_type_whose_origin_is_a_field)
        auto grpcType = weaviate(cloud);
        grpcType["transport"] = "grpc";
        grpcType["allow"] = R"js([{ "url": "^/weaviate\\.v1\\.Weaviate/(Search|BatchObjects)$" }])js"_json;
        grpcType["deny"] = R"js([{ "header": { "x-mode": "^admin$" } }])js"_json;
        REQUIRE_ERROR(resolveDefinition(credentialNode(grpcType)),
                      Ec::InvalidParam,
                      "has the transport grpc, which has no \"grpcOrigin\": an "
                      "HTTP type names its gRPC address so");
        auto framed = weaviate(cloud);
        framed["origin"] = "https://gateway.example.com";
        framed["auth"] = R"js([
            { "type": "frame", "pointer": "/d/token", "value": "$apikey", "when": { "/op": [2] } }
        ])js"_json;
        REQUIRE_ERROR(resolveDefinition(credentialNode(framed)),
                      Ec::InvalidParam,
                      "takes its credential in a frame, so it has no "
                      "\"grpcOrigin\"");
        auto queried = weaviate(cloud);
        queried["auth"] = R"js([{ "type": "query", "name": "key", "value": "$apikey" }])js"_json;
        REQUIRE_ERROR(resolveDefinition(credentialNode(queried)),
                      Ec::InvalidParam,
                      "has a \"grpcOrigin\", so it takes its credential in "
                      "headers only (written as gRPC metadata)");
        const std::string notField =
            "has a \"grpcOrigin\", which only a type whose origin is a "
            "connection's field (\"$field\") takes";
        auto fixed = weaviate(cloud);
        fixed["origin"] = "https://api.example.com";
        REQUIRE_ERROR(resolveDefinition(credentialNode(fixed)),
                      Ec::InvalidParam, notField.c_str());
        auto regional = weaviate(cloud);
        regional.removeMember("origin");
        regional["regions"] = R"js([
            { "id": "global", "label": "International", "origin": "https://api.example.com/v1" }
        ])js"_json;
        REQUIRE_ERROR(resolveDefinition(credentialNode(regional)),
                      Ec::InvalidParam, notField.c_str());
        auto templated = weaviate(cloud);
        templated["origin"] = "https://$url.example.com";
        REQUIRE_ERROR(resolveDefinition(credentialNode(templated)),
                      Ec::InvalidParam, notField.c_str());
        const std::vector<std::pair<const char *, json::Value>> beside{
            {"customOrigin", R"js("$url")js"_json},
            {"originList", R"js(2)js"_json},
            {"hostPattern", R"js(["*.example.com"])js"_json},
        };
        for (const auto &[other, value] : beside) {
            INFO(other);
            auto type = weaviate(cloud);
            type[other] = value;
            REQUIRE_ERROR(resolveDefinition(credentialNode(type)),
                          Ec::InvalidParam,
                          _ts("has both \"grpcOrigin\" and \"", other,
                              "\": a connection names where its requests go "
                              "one way only")
                              .c_str());
        }
        auto bodied = weaviate(cloud);
        bodied["bodyTargets"] = R"js([{ "url": "^/c/", "method": "POST", "paths": ["/a"] }])js"_json;
        REQUIRE_ERROR(resolveDefinition(credentialNode(bodied)),
                      Ec::InvalidParam,
                      "has both \"grpcOrigin\" and \"bodyTargets\": a gRPC "
                      "call's protobuf body is judged by no body target");
        auto unlisted = weaviate(cloud);
        unlisted.removeMember("grpcServices");
        REQUIRE_ERROR(resolveDefinition(credentialNode(unlisted)),
                      Ec::InvalidParam,
                      "has a \"grpcOrigin\" but no \"grpcServices\": it "
                      "serves its gRPC address for the services it lists");

        // A login type takes none; an HTTP type without one still takes no
        // "grpcServices"
        auto database = loginType();
        database["grpcOrigin"] = cloud;
        REQUIRE_ERROR(resolveDefinition(credentialNode(database)),
                      Ec::InvalidParam,
                      "has \"grpcOrigin\", which a login type (one with a "
                      "\"protocol\") does not take");
        auto plain = weaviate(cloud);
        plain.removeMember("grpcOrigin");
        REQUIRE_ERROR(resolveDefinition(credentialNode(plain)),
                      Ec::InvalidParam,
                      "has \"grpcServices\", which only a type whose "
                      "transport is grpc has");
    }

    SECTION(
        "a login type's connect timeout is under its login budget, in the "
        "proxy's words") {
        // Each address a login dials gets the less of its connect and what
        // is left of the whole login, so a connect at or past the budget
        // would let one dead address use it all. The proxy's
        // LOGIN_TIMEOUTS_TAKEN and LOGIN_TIMEOUTS_REFUSED
        // (test_credential_types.py) are the same lists, each a protocol set
        // on the fixture login type with its connect, and its _timeouts
        // refuses each in these words (budgets: postgres 120, mysql,
        // mariadb and redis 30, its LOGIN_BUDGETS)
        const auto speaking = [](const char *protocol, double connect) {
            auto type = loginType();
            type["protocol"] = protocol;
            type["timeouts"]["connect"] = connect;
            return type;
        };
        const std::vector<std::pair<const char *, double>> taken{
            {"postgres", 60}, {"postgres", 119}, {"mysql", 29},
            {"mariadb", 1.5}, {"redis", 29}};
        for (const auto &[protocol, connect] : taken) {
            INFO(protocol << " " << connect);
            REQUIRE_NO_ERROR(
                resolveDefinition(credentialNode(speaking(protocol, connect))));
        }

        struct LoginCase {
            const char *protocol;
            double connect;
            const char *refusal;
        };
        const LoginCase refused[] = {
            {"postgres", 120,
             "has a \"timeouts\" connect of 120 seconds, which a postgres "
             "login cannot wait: its whole login has 120 seconds"},
            {"postgres", 600,
             "has a \"timeouts\" connect of 600 seconds, which a postgres "
             "login cannot wait: its whole login has 120 seconds"},
            {"mysql", 30,
             "has a \"timeouts\" connect of 30 seconds, which a mysql login "
             "cannot wait: its whole login has 30 seconds"},
            {"mariadb", 45,
             "has a \"timeouts\" connect of 45 seconds, which a mariadb "
             "login cannot wait: its whole login has 30 seconds"},
            {"redis", 30,
             "has a \"timeouts\" connect of 30 seconds, which a redis login "
             "cannot wait: its whole login has 30 seconds"},
        };
        for (const auto &one : refused) {
            INFO(one.protocol << " " << one.connect);
            REQUIRE_ERROR(
                resolveDefinition(credentialNode(
                    speaking(one.protocol, one.connect))),
                Ec::InvalidParam, one.refusal);
        }

        // A protocol with no terminator yet has no budget: its connect is
        // checked for its range alone
        REQUIRE_NO_ERROR(
            resolveDefinition(credentialNode(speaking("bolt", 600))));
    }

    SECTION(
        "a redis type's TLS is its plain boolean tls field, and it takes no "
        "sslmode field, in the proxy's words") {
        // The proxy's test_a_redis_type_with_an_sslmode_field_is_refused...,
        // test_a_redis_tls_field_that_is_not_a_plain_boolean_is_refused and
        // test_a_redis_type_needs_no_tls_field_and_no_read_tier
        // (test_credential_types.py): the fixture login type speaking redis,
        // with a field fxdb.<name> of the given definition added
        const auto redis = [](const char *name, const json::Value &definition) {
            auto type = loginType();
            type["protocol"] = "redis";
            if (name) type["properties"].append(_ts("fxdb.", name).c_str());
            auto node = credentialNode(type);
            if (name)
                node["propertyDefinitions"][_ts("fxdb.", name).c_str()] =
                    definition;
            return node;
        };

        // A boolean tls flag, or none at all
        REQUIRE_NO_ERROR(resolveDefinition(
            redis("tls", R"js({ "type": "boolean", "title": "TLS" })js"_json)));
        REQUIRE_NO_ERROR(resolveDefinition(redis(nullptr, json::Value{})));

        // An sslmode field, which the login lane would never read
        REQUIRE_ERROR(
            resolveDefinition(redis(
                "sslmode", R"js({ "type": "string", "title": "SSL mode" })js"_json)),
            Ec::InvalidParam,
            "speaks redis, whose TLS is its boolean tls field (rediss): it "
            "takes no sslmode field");

        // A tls field that is not a plain boolean: text, or a secret one
        for (const auto &definition :
             {R"js({ "type": "string", "title": "TLS" })js"_json,
              R"js({ "type": "boolean", "title": "TLS", "secret": true })js"_json}) {
            INFO(definition.toStyledString());
            REQUIRE_ERROR(resolveDefinition(redis("tls", definition)),
                          Ec::InvalidParam,
                          "has a tls field that is not a plain boolean: a "
                          "redis type's TLS is on or off");
        }

        // The other login types keep their sslmode
        auto postgres = loginType();
        postgres["properties"].append("fxdb.sslmode");
        auto node = credentialNode(postgres);
        node["propertyDefinitions"]["fxdb.sslmode"] =
            R"js({ "type": "string", "title": "SSL mode" })js"_json;
        REQUIRE_NO_ERROR(resolveDefinition(node));
    }

    SECTION("a basic placement and a oneOf are checked in the proxy's words") {
        // graph_arango's two ways in on one type: python-arango's Basic user
        // (requests' HTTPBasicAuth) or its JWT, a connection holding one.
        // The proxy's BASIC_TAKEN and BASIC_REFUSED, ONE_OF_TAKEN and
        // ONE_OF_REFUSED, SHARED_HEADER_TAKEN and SHARED_HEADER_REFUSED
        // (test_credential_types.py) are the same lists, each row's members
        // set on its arangoish type (url, user, password secret and
        // "trim": false, token secret; the Basic placement and the bearer one optional on
        // authorization; oneOf user or token), a member set to null left
        // out, and its parser refuses each in these words
        const auto arango = [](const json::Value &members) {
            auto type = R"js({
                "type": "fixture_arango",
                "label": "Arango",
                "properties": ["fx.url", "fx.user", "fx.password", "fx.token"],
                "origin": "$url",
                "auth": [
                    { "type": "header", "name": "authorization",
                      "basic": { "user": "$user", "password": "$password" }, "optional": true },
                    { "type": "header", "name": "authorization", "value": "bearer $token", "optional": true }
                ],
                "oneOf": [["user"], ["token"]]
            })js"_json;
            for (const auto &name : members.getMemberNames()) {
                if (members[name].isNull())
                    type.removeMember(name);
                else
                    type[name] = members[name];
            }
            auto node = credentialNode(type);
            node["propertyDefinitions"]["fx.user"] =
                R"js({ "type": "string", "title": "User" })js"_json;
            node["propertyDefinitions"]["fx.password"] =
                R"js({ "type": "string", "title": "Password", "secret": true, "trim": false })js"_json;
            node["propertyDefinitions"]["fx.token"] =
                R"js({ "type": "string", "title": "Token", "secret": true })js"_json;
            return node;
        };

        // The arangoish type loads, its oneOf riding the resolved type
        auto loaded = resolveDefinition(arango(R"js({})js"_json));
        REQUIRE_NO_ERROR(loaded);
        CHECK(loaded->serviceSchema["credentials"]["oneOf"] ==
              R"js([["user"], ["token"]])js"_json);

        // BASIC_TAKEN: each the type's only placement, with no oneOf
        const std::vector<json::Value> basicTaken{
            R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$password" } }] })js"_json,
            R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "Authorization",
                  "basic": { "user": "$user", "password": "$password" }, "optional": true }] })js"_json,
            R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "x-basic",
                  "basic": { "user": "$token", "password": "$password" } }] })js"_json,
        };
        for (const auto &members : basicTaken) {
            INFO(members.toStyledString());
            REQUIRE_NO_ERROR(resolveDefinition(arango(members)));
        }

        // BASIC_REFUSED
        const char *form =
            "has a \"basic\" that is not {\"user\": \"$field\", "
            "\"password\": \"$field\"}";
        const char *beside =
            "has a \"basic\" beside a \"value\" or an \"encoding\": a basic "
            "placement writes its value itself";
        const char *headerOnly =
            "has a \"basic\", which only a header placement takes";
        const std::vector<std::pair<json::Value, const char *>> basicRefused{
            {R"js({ "oneOf": null, "auth": [
                { "type": "query", "name": "auth",
                  "basic": { "user": "$user", "password": "$password" } }] })js"_json,
             headerOnly},
            {R"js({ "oneOf": null, "auth": [
                { "type": "url", "value": "/db$user",
                  "basic": { "user": "$user", "password": "$password" } }] })js"_json,
             headerOnly},
            {R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "authorization", "value": "Basic $user",
                  "basic": { "user": "$user", "password": "$password" } }] })js"_json,
             beside},
            {R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "authorization", "encoding": "base64",
                  "basic": { "user": "$user", "password": "$password" } }] })js"_json,
             beside},
            {R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "authorization", "basic": "$user:$password" }] })js"_json,
             form},
            {R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "authorization", "basic": { "user": "$user" } }] })js"_json,
             form},
            {R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$password", "realm": "arango" } }] })js"_json,
             form},
            {R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "root", "password": "$password" } }] })js"_json,
             form},
            {R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$user$x" } }] })js"_json,
             form},
            {R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$nope", "password": "$password" } }] })js"_json,
             "reads $nope, which is none of its fields"},
            {R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$url" } }] })js"_json,
             "has a \"basic\" whose password reads $url, a field without "
             "\"secret\": true - a password is read from a secret field only"},
            // a secret field that does not keep its whitespace: a password's
            // is its own
            {R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$token" } }] })js"_json,
             "has a \"basic\" whose password reads $token, a field without "
             "\"trim\": false - a password keeps its whitespace, so its "
             "field says so"},
        };
        for (const auto &[members, refusal] : basicRefused) {
            INFO(members.toStyledString());
            REQUIRE_ERROR(resolveDefinition(arango(members)), Ec::InvalidParam,
                          refusal);
        }

        // ONE_OF_TAKEN, on the type's two placements
        const std::vector<json::Value> oneOfTaken{
            R"js({ "oneOf": [["user"], ["token"]] })js"_json,
            R"js({ "oneOf": [["token"], ["user"]] })js"_json,
            R"js({ "oneOf": [["user"], ["token"], ["url"]] })js"_json,
        };
        for (const auto &members : oneOfTaken) {
            INFO(members.toStyledString());
            REQUIRE_NO_ERROR(resolveDefinition(arango(members)));
        }

        // ONE_OF_REFUSED
        const char *groups =
            "has a \"oneOf\" that is not a list of two or more groups of its "
            "fields, no field in two";
        const std::vector<std::pair<json::Value, const char *>> oneOfRefused{
            {R"js({ "oneOf": [] })js"_json, groups},
            {R"js({ "oneOf": [["user"]] })js"_json, groups},
            {R"js({ "oneOf": { "user": ["token"] } })js"_json, groups},
            {R"js({ "oneOf": "user" })js"_json, groups},
            {R"js({ "oneOf": [["user"], []] })js"_json, groups},
            {R"js({ "oneOf": [["user"], "token"] })js"_json, groups},
            {R"js({ "oneOf": [["user"], [7]] })js"_json, groups},
            {R"js({ "oneOf": [["user"], [""]] })js"_json, groups},
            {R"js({ "oneOf": [["user"], ["token", "user"]] })js"_json, groups},
            {R"js({ "oneOf": [["user", "user"], ["token"]] })js"_json, groups},
            {R"js({ "oneOf": [["user"], ["token"], ["nope"]] })js"_json,
             "reads $nope, which is none of its fields"},
        };
        for (const auto &[members, refusal] : oneOfRefused) {
            INFO(members.toStyledString());
            REQUIRE_ERROR(resolveDefinition(arango(members)), Ec::InvalidParam,
                          refusal);
        }

        // SHARED_HEADER_TAKEN
        const std::vector<json::Value> sharedTaken{
            R"js({ "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$password" }, "optional": true },
                { "type": "header", "name": "authorization", "value": "bearer $token", "optional": true }] })js"_json,
            R"js({ "auth": [
                { "type": "header", "name": "authorization", "value": "bearer $token", "optional": true },
                { "type": "header", "name": "Authorization",
                  "basic": { "user": "$user", "password": "$password" }, "optional": true }] })js"_json,
        };
        for (const auto &members : sharedTaken) {
            INFO(members.toStyledString());
            REQUIRE_NO_ERROR(resolveDefinition(arango(members)));
        }

        // SHARED_HEADER_REFUSED: two placements a connection could write
        // together - not both optional, no oneOf to keep them apart, gated
        // by the same group, one gated by none, a group not every field of
        // which a placement reads, and names compared without case
        const auto shared = [](const char *name) {
            return _ts("has two auth entries that write the header \"", name,
                       "\": two may share a header only when both are "
                       "optional and each reads every field of a different "
                       "\"oneOf\" group");
        };
        const std::vector<std::pair<json::Value, Text>> sharedRefused{
            {R"js({ "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$password" }, "optional": false },
                { "type": "header", "name": "authorization", "value": "bearer $token", "optional": true }] })js"_json,
             shared("authorization")},
            {R"js({ "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$password" }, "optional": true },
                { "type": "header", "name": "authorization", "value": "bearer $token", "optional": false }] })js"_json,
             shared("authorization")},
            {R"js({ "oneOf": null, "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$password" }, "optional": true },
                { "type": "header", "name": "authorization", "value": "bearer $token", "optional": true }] })js"_json,
             shared("authorization")},
            {R"js({ "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$password" }, "optional": true },
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$password" }, "optional": true }] })js"_json,
             shared("authorization")},
            {R"js({ "auth": [
                { "type": "header", "name": "authorization", "value": "bearer $token", "optional": true },
                { "type": "header", "name": "authorization", "value": "Bearer $token", "optional": true }] })js"_json,
             shared("authorization")},
            {R"js({ "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$password" }, "optional": true },
                { "type": "header", "name": "authorization", "value": "bearer $url", "optional": true }] })js"_json,
             shared("authorization")},
            {R"js({ "oneOf": [["user", "password"], ["token"]], "auth": [
                { "type": "header", "name": "authorization",
                  "basic": { "user": "$user", "password": "$password" }, "optional": true },
                { "type": "header", "name": "authorization", "value": "bearer $token", "optional": true }] })js"_json,
             shared("authorization")},
            {R"js({ "auth": [
                { "type": "header", "name": "X-Token", "value": "$token" },
                { "type": "header", "name": "x-token", "value": "$user" }] })js"_json,
             shared("x-token")},
        };
        for (const auto &[members, refusal] : sharedRefused) {
            INFO(members.toStyledString());
            REQUIRE_ERROR(resolveDefinition(arango(members)), Ec::InvalidParam,
                          refusal.c_str());
        }

        // A oneOf naming a field the type requires: every connection holds
        // it (a bearer placement alone, so no optional one reads it first)
        auto requiring = arango(R"js({ "auth": [
            { "type": "header", "name": "authorization", "value": "bearer $token" }] })js"_json);
        requiring["propertyDefinitions"]["fx.user"]["required"] = true;
        REQUIRE_ERROR(resolveDefinition(requiring), Ec::InvalidParam,
                      "has a \"oneOf\" that names $user, a field the type "
                      "requires - a connection holds one group or another");

        // An optional Basic placement reads no field the type requires, in
        // the engine's own words for any optional placement
        auto optional = arango(R"js({ "oneOf": null, "auth": [
            { "type": "header", "name": "authorization",
              "basic": { "user": "$user", "password": "$password" }, "optional": true }] })js"_json);
        optional["propertyDefinitions"]["fx.user"]["required"] = true;
        REQUIRE_ERROR(resolveDefinition(optional), Ec::InvalidParam,
                      "has an optional auth entry that reads $user, a field "
                      "the type requires");

        // A login type takes no oneOf
        auto loginOneOf = loginType();
        loginOneOf["oneOf"] = R"js([["user"], ["readUser"]])js"_json;
        REQUIRE_ERROR(resolveDefinition(credentialNode(loginOneOf)),
                      Ec::InvalidParam,
                      "has \"oneOf\", which a login type (one with a "
                      "\"protocol\") does not take");
    }

    SECTION(
        "a scoped test needs an allow rule naming $scopes, in the proxy's "
        "words") {
        // R374: a test whose path names $scope is run for each target a
        // connection grants, so the type needs an allow rule whose url names
        // $scopes. The proxy's SCOPED_TEST_TAKEN and SCOPED_TEST_REFUSED
        // (test_credential_types.py) are the same lists, each row's members
        // set on the fixture type (url, apikey secret, scopes; its rule on
        // ^/c/($scopes)), a member set to null left out, and its parse_type
        // refuses each in these words. Whether the rules then refuse the
        // test for a target not granted is the proxy's alone
        const auto apply = [](const json::Value &members) {
            auto type = ownType();
            for (const auto &name : members.getMemberNames()) {
                if (members[name].isNull())
                    type.removeMember(name);
                else
                    type[name] = members[name];
            }
            return type;
        };
        const std::vector<json::Value> taken{
            R"js({"test": {"method": "GET", "path": "/c/$scope"}})js"_json,
            R"js({"allow": [{"url": "^/($scopes)/?$", "method": ["HEAD"]}],
                  "test": {"method": "HEAD", "path": "/$scope", "expect": [200]}})js"_json,
            R"js({"allow": [{"url": "^/health$"},
                            {"url": "^/c/($scopes)(/|$)", "method": ["POST"]}],
                  "test": {"method": "POST", "path": "/c/$scope/query"}})js"_json,
            R"js({"allow": [{"url": "^/c/($scopes)(/|$)"},
                            {"url": "^/c$", "method": ["GET"]}],
                  "test": {"method": "GET", "path": "/c/$scope"},
                  "testList": {"method": "GET", "path": "/c"}})js"_json,
        };
        for (const auto &members : taken) {
            INFO(members.toStyledString());
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(apply(members))));
        }

        const std::string refusal =
            "has a scoped \"test\" but no \"allow\" rule whose url names "
            "$scopes, so its test could reach a target the connection does "
            "not grant";
        const std::vector<std::pair<json::Value, std::string>> refused{
            {R"js({"allow": [{"url": "^/"}],
                   "test": {"method": "GET", "path": "/$scope"}})js"_json,
             refusal},
            {R"js({"allow": [{"url": "^/c/[^/]+$", "method": ["GET"]}],
                   "test": {"method": "GET", "path": "/c/$scope"}})js"_json,
             refusal},
            {R"js({"allow": [{"url": "^/c/"}],
                   "deny": [{"url": "^/c/($scopes)/admin"}],
                   "test": {"method": "GET",
                            "path": "/c/$scope?restype=container"}})js"_json,
             refusal},
            {R"js({"allow": null,
                   "test": {"method": "GET", "path": "/c/$scope"}})js"_json,
             refusal},
        };
        for (const auto &[members, words] : refused) {
            INFO(members.toStyledString());
            REQUIRE_ERROR(resolveDefinition(credentialNode(apply(members))),
                          Ec::InvalidParam, words.c_str());
        }

        // The engine's own: a testList naming $scope is refused in the same
        // words for "testList" (the proxy refuses it first, as a listing
        // that names $scope)
        REQUIRE_ERROR(
            resolveDefinition(credentialNode(apply(
                R"js({"allow": [{"url": "^/c/"}],
                      "testList": {"method": "GET", "path": "/c/$scope"}})js"_json))),
            Ec::InvalidParam,
            "has a scoped \"testList\" but no \"allow\" rule whose url names "
            "$scopes, so its test could reach a target the connection does "
            "not grant");
    }

    SECTION("every shared type's rules pass the checks") {
        // Each type's allow, deny and bodyTargets on a type with scopes
        size_t checked = 0;
        for (const auto &name : types->getMemberNames()) {
            auto rules = ownType();
            rules.removeMember("allow");
            rules.removeMember("deny");
            bool any = false;
            for (const auto *key : {"allow", "deny", "bodyTargets"}) {
                if (!(*types)[name].isMember(key)) continue;
                rules[key] = (*types)[name][key];
                any = true;
            }
            if (!any) continue;
            INFO(name);
            REQUIRE_NO_ERROR(resolveDefinition(credentialNode(rules)));
            ++checked;
        }
        CHECK(checked >= 14);  // the types with rules the file holds today
    }

    SECTION("custom services: a declared type is seen by its call only") {
        auto own = customNode("custom_own");
        own["propertyDefinitions"] =
            credentialNode(ownType())["propertyDefinitions"];
        own["credentials"] = ownType();
        {
            auto scope = IServices::withCustomServices(customList({own}));
            REQUIRE_NO_ERROR(scope);
            auto seen = IServices::getCredentialTypes();
            REQUIRE_NO_ERROR(seen);
            REQUIRE(seen->isMember("fixture_own"));
            CHECK((*seen)["fixture_own"]["label"] == "Own");
            CHECK_FALSE((*seen)["fixture_own"].isMember("scopes"));
            CHECK(seen->isMember("openai"));
        }
        auto after = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(after);
        CHECK_FALSE(after->isMember("fixture_own"));
    }

    // The egress proxy's table asks with the served nodes' list (R384,
    // credential_types._ask_engine), from whatever thread first asks: a
    // list replaces the custom services of a call already active on the
    // thread, never adds to them, so the answer is that list's types and
    // the registered ones, never the outer call's
    SECTION(
        "custom services: an explicit list inside another call's scope sees "
        "that list's types and the registered ones, not the outer call's "
        "(R384)") {
        const auto declaring = [](const char *service, const char *type) {
            auto def = customNode(service);
            def["propertyDefinitions"] =
                credentialNode(ownType())["propertyDefinitions"];
            def["credentials"] = ownType();
            def["credentials"]["type"] = type;
            return def;
        };
        auto outer = IServices::withCustomServices(
            customList({declaring("custom_outer_typed", "fixture_outer")}));
        REQUIRE_NO_ERROR(outer);
        auto outside = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(outside);
        REQUIRE(outside->isMember("fixture_outer"));

        {
            auto inner = IServices::withCustomServices(
                customList({declaring("custom_inner_typed", "fixture_inner")}));
            REQUIRE_NO_ERROR(inner);
            auto seen = IServices::getCredentialTypes();
            REQUIRE_NO_ERROR(seen);
            CHECK(seen->isMember("fixture_inner"));
            CHECK_FALSE(seen->isMember("fixture_outer"));

            // Exactly the registered types and the inner list's one
            for (const auto &name : types->getMemberNames()) {
                INFO(name);
                CHECK(seen->isMember(name));
            }
            for (const auto &name : seen->getMemberNames()) {
                INFO(name);
                CHECK((name == "fixture_inner" || types->isMember(name)));
            }
        }

        // The outer call's own types are back once the inner scope ends
        auto restored = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(restored);
        CHECK(restored->isMember("fixture_outer"));
        CHECK_FALSE(restored->isMember("fixture_inner"));
    }

    SECTION("custom services: a redeclared type is refused") {
        // A shared one
        auto shared = customNode("custom_shared");
        shared["propertyDefinitions"] =
            credentialNode(ownType())["propertyDefinitions"];
        shared["credentials"] = ownType();
        shared["credentials"]["type"] = "openai";
        auto refused = IServices::withCustomServices(customList({shared}));
        REQUIRE_FALSE(refused);
        CHECK(refusal(refused.ccode())
                  .contains("is declared by the shared file"));
        CHECK(refusal(refused.ccode())
                  .contains("the custom service custom_shared"));

        // One two of them declare: both are named
        auto first = customNode("custom_twice_a");
        first["propertyDefinitions"] = shared["propertyDefinitions"];
        first["credentials"] = ownType();
        auto second = first;
        second["protocol"] = "custom_twice_b://";
        auto twice = IServices::withCustomServices(customList({first, second}));
        REQUIRE_FALSE(twice);
        CHECK(refusal(twice.ccode())
                  .contains(
                      "The credential type fixture_own is declared by the "
                      "custom service "
                      "custom_twice_a and the custom service custom_twice_b"));

        // Each alone is accepted
        REQUIRE(IServices::withCustomServices(customList({first})));
    }

    // The walk settles the types once it is done: a refused directory
    // registers nothing, and the error names every file involved
    SECTION("the walk: an unknown member of a property definition file") {
        const auto root = writeFixture(
            "credential-types-unknown",
            {{"core/services.extra.json",
              R"js({ "propertyDefinitions": {}, "bogus": {} })js"}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE_ERROR(ccode, Ec::InvalidJson, "Unknown member bogus");
        CHECK(refusal(ccode).contains("services.extra.json"));
    }

    SECTION("the walk: a malformed shared type names its file") {
        const auto root = writeFixture(
            "credential-types-malformed",
            {{"core/services.credentials.json",
              R"js({ "credentials": { "fxbroken": { "label": "Broken",
                   "properties": ["credential.apikey"], "origin": "https://x.example.com",
                   "auth": [{ "type": "header", "name": "a", "value": "$nope" }] } } })js"}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE_ERROR(ccode, Ec::InvalidParam,
                      "The credential type fxbroken in");
        CHECK(refusal(ccode).contains("reads $nope"));
        auto after = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(after);
        CHECK_FALSE(after->isMember("fxbroken"));
    }

    // A collision in the start-up scan leaves the offender out, logged, and
    // the load goes on, as a second definition of a logical type does
    // (R382, settleClaims): one bad node must not take a shared type, or
    // the engine, down. A call's custom services are refused instead
    SECTION(
        "the walk: a second declaration of a shared type an earlier load "
        "registered is left out; the registered one stands and the load "
        "goes on") {
        const auto root =
            writeFixture("credential-types-shared-twice",
                         {{"core/services.credentials.json",
                           R"js({ "credentials": { "openai": { "label": "Again",
                   "properties": ["credential.apikey"], "origin": "https://x.example.com",
                   "auth": [{ "type": "header", "name": "a", "value": "$apikey" }] } } })js"},
                          {"fx_other/services.json",
                           plainNode("fxsharedtwiceother")}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        CHECK(IServices::getServiceDefinition((Text) "fxsharedtwiceother"));
        auto after = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(after);
        CHECK((*after)["openai"]["label"] == "OpenAI");
    }

    SECTION(
        "the walk: a node declaring a shared type's name is left out; the "
        "shared file's stands and the rest of the walk loads") {
        const auto root = writeFixture(
            "credential-types-node-redeclares",
            {{"fx_node/services.json",
              R"js({ "protocol": "fxredeclare://", "properties": [],
                   "credentials": { "type": "openai", "label": "Mine",
                     "properties": ["credential.apikey"], "origin": "https://x.example.com",
                     "auth": [{ "type": "header", "name": "a", "value": "$apikey" }] } })js"},
             {"fx_other/services.json", plainNode("fxredeclareother")}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxredeclare"));
        CHECK(IServices::getServiceDefinition((Text) "fxredeclareother"));
        auto after = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(after);
        CHECK((*after)["openai"]["label"] == "OpenAI");
    }

    SECTION(
        "the walk: two nodes declaring one new type are both left out; the "
        "rest of the walk loads") {
        const auto node = [](const char *protocol) {
            return _ts(R"js({ "protocol": ")js", protocol,
                       R"js(://", "properties": [],
                   "credentials": { "type": "fxdup", "label": "Dup",
                     "properties": ["credential.apikey"], "origin": "https://x.example.com",
                     "auth": [{ "type": "header", "name": "a", "value": "$apikey" }] } })js");
        };
        const auto first = node("fxdupa"), second = node("fxdupb");
        const auto root =
            writeFixture("credential-types-node-twice",
                         {{"fx_a/services.json", first},
                          {"fx_b/services.json", second},
                          {"fx_other/services.json", plainNode("fxdupother")}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxdupa"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxdupb"));
        CHECK(IServices::getServiceDefinition((Text) "fxdupother"));
        auto after = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(after);
        CHECK_FALSE(after->isMember("fxdup"));
    }

    // As settleClaims does for a logical type (R382): in a collision
    // between nodes the release's own node keeps what they collide over and
    // only the others are left out; with none of them the release's, all
    // are. A folder holding .rrnode.sha256 is one the server unpacked from a
    // package; one without is one the server carries (the release's)
    SECTION(
        "the walk: a node declaring the type a release node declares is left "
        "out; the release node keeps it, whichever is scanned first; two "
        "unpacked ones are both left out") {
        const auto node = [](const char *protocol, const char *type) {
            return _ts(R"js({ "protocol": ")js", protocol,
                       R"js(://", "capabilities": ["internal"], "properties": [],
                   "credentials": { "type": ")js",
                       type, R"js(", "label": "Own",
                     "properties": ["credential.apikey"], "origin": "https://x.example.com",
                     "auth": [{ "type": "header", "name": "a", "value": "$apikey" }] } })js");
        };
        const struct {
            const char *fixture, *type, *release, *team, *teamDir, *teamDigest;
        } orders[] = {
            {"credential-types-release-keeps-first", "fxrelkeepa", "fxrelkeepar",
             "fxrelkeepat", "zteam/services.json", "zteam/.rrnode.sha256"},
            {"credential-types-release-keeps-last", "fxrelkeepb", "fxrelkeepbr",
             "fxrelkeepbt", "ateam/services.json", "ateam/.rrnode.sha256"}};
        for (const auto &order : orders) {
            INFO(order.fixture);
            const auto root = writeFixture(
                order.fixture,
                {{"fx_release/services.json", node(order.release, order.type)},
                 {order.teamDir, node(order.team, order.type)},
                 {order.teamDigest, "1"}});
            REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
            CHECK(IServices::getServiceDefinition((Text)order.release));
            CHECK_FALSE(IServices::getServiceDefinition((Text)order.team));
        }

        // Neither the release's: both are left out, as before
        const auto unpacked = writeFixture(
            "credential-types-two-unpacked",
            {{"fx_a/services.json", node("fxrelnonea", "fxrelnone")},
             {"fx_a/.rrnode.sha256", "1"},
             {"fx_b/services.json", node("fxrelnoneb", "fxrelnone")},
             {"fx_b/.rrnode.sha256", "2"}});
        REQUIRE_NO_ERROR(IServices::loadServices(unpacked, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxrelnonea"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxrelnoneb"));
    }

    // The proxy picks a gRPC stream's type by its service and leaves out
    // every type that claims a service another also claims, so a team's
    // node type claiming a release node type's service would take the
    // release's out of service
    SECTION(
        "the walk: two node types claiming one gRPC service: the release "
        "node keeps it and the other is left out; two unpacked ones are both "
        "left out; a call's custom services are refused") {
        const auto node = [](const char *protocol, const char *type,
                             const char *service) {
            return _ts(R"js({ "protocol": ")js", protocol,
                       R"js(://", "capabilities": ["internal"], "properties": [],
                   "credentials": { "type": ")js",
                       type, R"js(", "label": "Own",
                     "transport": "grpc", "grpcServices": [")js",
                       service, R"js("],
                     "properties": ["credential.url", "credential.apikey"], "origin": "$url",
                     "auth": [{ "type": "header", "name": "authorization", "value": "$apikey" }] } })js");
        };
        const auto root = writeFixture(
            "credential-types-grpc-release-keeps",
            {{"fx_release/services.json",
              node("fxgrpcrelkeep", "fxgrpcrelkeep", "fx.relkeep.v1.Svc")},
             {"fx_team/services.json",
              node("fxgrpcteam", "fxgrpcteam", "fx.relkeep.v1.Svc")},
             {"fx_team/.rrnode.sha256", "1"},
             {"fx_other/services.json", plainNode("fxgrpcrelkeepother")}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        CHECK(IServices::getServiceDefinition((Text) "fxgrpcrelkeep"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxgrpcteam"));
        CHECK(IServices::getServiceDefinition((Text) "fxgrpcrelkeepother"));

        const auto unpacked = writeFixture(
            "credential-types-grpc-two-unpacked",
            {{"fx_a/services.json",
              node("fxgrpcnonea", "fxgrpcnonea", "fx.none.v1.Svc")},
             {"fx_a/.rrnode.sha256", "1"},
             {"fx_b/services.json",
              node("fxgrpcnoneb", "fxgrpcnoneb", "fx.none.v1.Svc")},
             {"fx_b/.rrnode.sha256", "2"}});
        REQUIRE_NO_ERROR(IServices::loadServices(unpacked, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxgrpcnonea"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxgrpcnoneb"));

        // A call's custom service claiming the registered release node
        // type's service is refused
        auto own = ownType();
        own["type"] = "fixture_grpc_twin";
        own["transport"] = "grpc";
        json::Value services(json::arrayValue);
        services.append("fx.relkeep.v1.Svc");
        own["grpcServices"] = services;
        auto custom = customNode("custom_grpc_twin");
        custom["propertyDefinitions"] =
            credentialNode(ownType())["propertyDefinitions"];
        custom["credentials"] = own;
        auto twin = IServices::withCustomServices(customList({custom}));
        REQUIRE_FALSE(twin);
        CHECK(refusal(twin.ccode())
                  .contains("The gRPC service fx.relkeep.v1.Svc is claimed "
                            "by"));
        CHECK(refusal(twin.ccode())
                  .contains("the credential type fixture_grpc_twin declared "
                            "by the custom service custom_grpc_twin"));
    }

    SECTION(
        "the walk: a node referencing a type no shared file declares is "
        "refused before anything registers") {
        // fx_a references the type the walk's own shared file declares,
        // which holds; fx_b references one nobody declares
        const auto root =
            writeFixture("credential-types-node-dangling",
                         {{"core/services.credentials.json",
                           R"js({ "credentials": { "fxwalk": { "label": "Walk",
                   "properties": ["credential.apikey"], "origin": "https://x.example.com",
                   "auth": [{ "type": "header", "name": "a", "value": "$apikey" }] } } })js"},
                          {"fx_a/services.json",
                           R"js({ "protocol": "fxrefa://", "properties": [],
                   "credentials": { "type": "fxwalk" } })js"},
                          {"fx_b/services.json",
                           R"js({ "protocol": "fxrefb://", "properties": [],
                   "credentials": { "type": "fxnone" } })js"}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE_ERROR(ccode, Ec::InvalidParam,
                      "references the type fxnone which no shared file");
        CHECK(refusal(ccode).contains("fx_b"));
        CHECK_FALSE(refusal(ccode).contains("fxwalk"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxrefa"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxrefb"));
        auto after = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(after);
        CHECK_FALSE(after->isMember("fxwalk"));
    }

    SECTION(
        "the walk: shared types come only from core/services.credentials."
        "json") {
        // Another file, another name in core, the same name in another
        // directory (the walk reads one level down, so no deeper)
        const std::vector<std::pair<const char *, const char *>> elsewhere{
            {"credential-types-other-file", "extra/services.mine.json"},
            {"credential-types-other-core-file", "core/services.extra.json"},
            {"credential-types-other-dir",
             "fx_node/services.credentials.json"}};
        for (const auto &[name, relative] : elsewhere) {
            INFO(relative);
            const auto root = writeFixture(
                name, {{relative,
                        R"js({ "credentials": { "fxelse": { "label": "Else",
                   "properties": ["credential.apikey"], "origin": "https://x.example.com",
                   "auth": [{ "type": "header", "name": "a", "value": "$apikey" }] } } })js"}});
            const auto ccode = IServices::loadServices(root, (Text) "*");
            REQUIRE_ERROR(ccode, Ec::InvalidParam,
                          "declares \"credentials\" - shared credential "
                          "types are declared only in "
                          "core/services.credentials.json");
            CHECK(refusal(ccode).contains(name));
            auto after = IServices::getCredentialTypes();
            REQUIRE_NO_ERROR(after);
            CHECK_FALSE(after->isMember("fxelse"));
        }

        // The nodes directory's own core file loaded at start-up
        CHECK(types->isMember("qdrant"));
        CHECK((*types)["qdrant"]["origin"] == "$url");
    }

    // R306: the proxy picks a gRPC stream's type by its service and leaves
    // out every type that claims a service another also claims, so a node's
    // type claiming the shipped milvus type's service, under any name, took
    // milvus out of service. A node's type never replaces or disables a
    // shared one: in the start-up scan the node is left out, with its type,
    // and the shared one stands and still serves its service; the rest of
    // the walk loads
    SECTION(
        "the walk: a node's type claiming a shared type's gRPC service, or "
        "its name, is left out with its node; the shared type keeps its "
        "service and the load goes on (R306)") {
        const char *milvusService = "milvus.proto.milvus.MilvusService";

        // The start-up shared file's milvus, claimed under a new name
        const auto root = writeFixture(
            "credential-types-node-claims-grpc",
            {{"fx_node/services.json",
              R"js({ "protocol": "fxgrpcclaim://", "properties": [],
                   "credentials": { "type": "fxgrpcclaim", "label": "Mine",
                     "transport": "grpc", "grpcServices": ["milvus.proto.milvus.MilvusService"],
                     "properties": ["credential.url", "credential.apikey"], "origin": "$url",
                     "auth": [{ "type": "header", "name": "authorization", "value": "$apikey" }] } })js"},
             {"fx_other/services.json", plainNode("fxgrpcclaimother")}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxgrpcclaim"));
        CHECK(IServices::getServiceDefinition((Text) "fxgrpcclaimother"));

        auto after = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(after);
        CHECK_FALSE(after->isMember("fxgrpcclaim"));
        REQUIRE(after->isMember("milvus"));
        REQUIRE((*after)["milvus"]["grpcServices"].size() == 1u);
        CHECK((*after)["milvus"]["grpcServices"][0] == milvusService);

        // The shipped gRPC type's name, on a service of the node's own: the
        // node is left out, and milvus is the shared file's, still serving
        // its own service
        const auto named = writeFixture(
            "credential-types-node-names-grpc",
            {{"fx_node/services.json",
              R"js({ "protocol": "fxgrpcnamed://", "properties": [],
                   "credentials": { "type": "milvus", "label": "Mine",
                     "transport": "grpc", "grpcServices": ["fx.named.v1.Named"],
                     "properties": ["credential.url", "credential.apikey"], "origin": "$url",
                     "auth": [{ "type": "header", "name": "authorization", "value": "$apikey" }] } })js"},
             {"fx_other/services.json", plainNode("fxgrpcnamedother")}});
        REQUIRE_NO_ERROR(IServices::loadServices(named, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxgrpcnamed"));
        CHECK(IServices::getServiceDefinition((Text) "fxgrpcnamedother"));
        auto kept = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(kept);
        REQUIRE(kept->isMember("milvus"));
        CHECK((*kept)["milvus"]["label"] == "Milvus");
        REQUIRE((*kept)["milvus"]["grpcServices"].size() == 1u);
        CHECK((*kept)["milvus"]["grpcServices"][0] == milvusService);

        // The same walk's own shared type, settled but not yet registered
        // when the nodes are checked: the node is left out all the same, and
        // the shared type registers with its service
        const auto walk = writeFixture(
            "credential-types-node-claims-walk-grpc",
            {{"core/services.credentials.json",
              R"js({ "credentials": { "fxwalkgrpc": { "label": "Walk",
                   "transport": "grpc", "grpcServices": ["fx.walk.v1.Walk"],
                   "properties": ["credential.url", "credential.apikey"], "origin": "$url",
                   "auth": [{ "type": "header", "name": "authorization", "value": "$apikey" }] } } })js"},
             {"fx_node/services.json",
              R"js({ "protocol": "fxwalkclaim://", "properties": [],
                   "credentials": { "type": "fxwalkclaim", "label": "Mine",
                     "transport": "grpc", "grpcServices": ["fx.walk.v1.Walk"],
                     "properties": ["credential.url", "credential.apikey"], "origin": "$url",
                     "auth": [{ "type": "header", "name": "authorization", "value": "$apikey" }] } })js"}});
        REQUIRE_NO_ERROR(IServices::loadServices(walk, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxwalkclaim"));
        auto settled = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(settled);
        CHECK_FALSE(settled->isMember("fxwalkclaim"));
        REQUIRE(settled->isMember("fxwalkgrpc"));
        REQUIRE((*settled)["fxwalkgrpc"]["grpcServices"].size() == 1u);
        CHECK((*settled)["fxwalkgrpc"]["grpcServices"][0] == "fx.walk.v1.Walk");
    }

    SECTION(
        "custom services: a type never takes a shared type's name or gRPC "
        "service; a type of its own loads beside them (R306)") {
        const char *milvusService = "milvus.proto.milvus.MilvusService";

        // A gRPC type a custom service declares for itself, serving one
        // service (the shape of the gRPC type the schema checks accept)
        const auto grpcOwn = [](const char *type, const char *service) {
            auto own = ownType();
            own["type"] = type;
            own["transport"] = "grpc";
            json::Value services(json::arrayValue);
            services.append(service);
            own["grpcServices"] = services;
            own["auth"] = R"js([
                { "type": "header", "name": "authorization", "value": "$apikey", "encoding": "base64" }
            ])js"_json;
            own["allow"] = R"js([{ "url": "^/[^/]+/(Search|Query)$" }])js"_json;
            own["deny"] = R"js([{ "header": { "x-mode": "^admin$" } }])js"_json;
            return own;
        };
        const auto custom = [&](const char *name, const json::Value &block) {
            auto def = customNode(name);
            def["propertyDefinitions"] =
                credentialNode(ownType())["propertyDefinitions"];
            def["credentials"] = block;
            return def;
        };

        // The shipped gRPC type's service, under a new name
        auto claimed = IServices::withCustomServices(
            customList({custom("custom_grpc_claim",
                               grpcOwn("fixture_grpc_claim", milvusService))}));
        REQUIRE_FALSE(claimed);
        CHECK(refusal(claimed.ccode())
                  .contains("The credential type fixture_grpc_claim declared "
                            "by the custom service custom_grpc_claim"));
        CHECK(refusal(claimed.ccode())
                  .contains("claims the gRPC service "
                            "milvus.proto.milvus.MilvusService which the "
                            "shared type milvus in"));

        // The shipped gRPC type's name
        auto named = IServices::withCustomServices(customList({custom(
            "custom_grpc_named", grpcOwn("milvus", "fx.grpc.v1.Own"))}));
        REQUIRE_FALSE(named);
        CHECK(refusal(named.ccode())
                  .contains("The credential type milvus is declared by the "
                            "shared file"));
        CHECK(refusal(named.ccode())
                  .contains("the custom service custom_grpc_named"));

        // A shipped HTTP type's name (an HTTP type claims no service, so
        // its name is all a node's type could take)
        auto http = ownType();
        http["type"] = "openai";
        auto httpNamed = IServices::withCustomServices(
            customList({custom("custom_http_named", http)}));
        REQUIRE_FALSE(httpNamed);
        CHECK(refusal(httpNamed.ccode())
                  .contains("The credential type openai is declared by the "
                            "shared file"));

        // Each shipped type stands as the shared file declares it
        auto after = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(after);
        CHECK_FALSE(after->isMember("fixture_grpc_claim"));
        REQUIRE((*after)["milvus"]["grpcServices"].size() == 1u);
        CHECK((*after)["milvus"]["grpcServices"][0] == milvusService);
        CHECK((*after)["milvus"]["label"] == "Milvus");
        CHECK((*after)["openai"]["label"] == "OpenAI");

        // A type of its own, on a service no shared type serves, loads and
        // is seen beside the shipped one
        auto scope = IServices::withCustomServices(
            customList({custom("custom_grpc_own", grpcOwn("fixture_grpc_own",
                                                          "fx.grpc.v1.Own"))}));
        REQUIRE_NO_ERROR(scope);
        auto seen = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(seen);
        REQUIRE(seen->isMember("fixture_grpc_own"));
        CHECK((*seen)["fixture_grpc_own"]["grpcServices"][0] ==
              "fx.grpc.v1.Own");
        CHECK((*seen)["milvus"]["grpcServices"][0] == milvusService);
    }
}

//-----------------------------------------------------------------------------
// One logical type, one definition (R382): the order the walk reads the files
// in never puts a second definition of a type in place of the first. The
// release's own wins: one in a folder the server carries (no unpack digest
// file: core, the C++ nodes) or one the index the build writes beside the
// nodes lists; with none, every claimant is left out; a type an earlier load
// registered keeps its definition. A definition left out does not fail the
// load. A folder holding .rrnode.sha256 is one the server unpacked from a
// package (node_packages.unpack), a team's included
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::shadowing") {
    // A node's services.json. Internal, so the listing other tests walk
    // leaves it out: a fixture loads without its properties expanded
    const auto node = [](const char *type, const char *title) {
        return _ts(R"js({ "protocol": ")js", type, R"js(://", "title": ")js",
                   title,
                   R"js(", "capabilities": ["internal"], "properties": [] })js");
    };

    // The release's index, listing one package's services.json as text
    const auto releaseIndex = [](const char *package, const Text &text) {
        json::Value index;
        index["contract"] = 1;
        index["archive"] = "rocketride-nodes-fx.zip";
        auto &entry = index["nodes"][package];
        entry["sha256"] = "0";
        entry["services"]["services.json"] = text.c_str();
        return index.stringify(false);
    };

    SECTION(
        "the release's definition is registered and an impostor left out, "
        "whichever is scanned first") {
        // The impostor's folder sorts before the release's in one fixture
        // and after it in the other
        // Both unpacked from packages, so only the index tells them apart
        const struct {
            const char *fixture, *type, *impostor, *digest;
        } orders[] = {
            {"shadow-impostor-first", "fxshadowa", "aimpostor/services.json",
             "aimpostor/.rrnode.sha256"},
            {"shadow-impostor-last", "fxshadowb", "zimpostor/services.json",
             "zimpostor/.rrnode.sha256"}};
        for (const auto &order : orders) {
            INFO(order.fixture);
            const auto real = node(order.type, "Real");
            const auto impostor = node(order.type, "Impostor");
            const auto index = releaseIndex("realnode", real);
            const auto root = writeFixture(
                order.fixture, {{"index.json", index},
                                {"realnode/services.json", real},
                                {"realnode/.rrnode.sha256", "0"},
                                {order.impostor, impostor},
                                {order.digest, "1"}});
            REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));

            auto def = IServices::getServiceDefinition((Text)order.type);
            REQUIRE_NO_ERROR(def);
            CHECK((*def)->title == "Real");
            CHECK(_ts((*def)->definitionPath).contains("realnode"));
        }
    }

    SECTION(
        "an index entry whose text declares another type does not make its "
        "file the release's: both are left out") {
        const auto mine = node("fxshadowd", "Mine");
        const auto other = node("fxshadowd", "Other");
        const auto index =
            releaseIndex("realnode", node("fxshadowelse", "Else"));
        const auto root = writeFixture("shadow-index-other-type",
                                       {{"index.json", index},
                                        {"realnode/services.json", mine},
                                        {"realnode/.rrnode.sha256", "0"},
                                        {"impostor/services.json", other},
                                        {"impostor/.rrnode.sha256", "1"}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxshadowd"));
    }

    SECTION(
        "no index: two unpacked definitions of one type are both left out, "
        "and the rest of the load registers") {
        const auto one = node("fxshadowc", "One");
        const auto two = node("fxshadowc", "Two");
        const auto lone = node("fxshadowlone", "Lone");
        const auto root = writeFixture("shadow-no-index",
                                       {{"fx_one/services.json", one},
                                        {"fx_one/.rrnode.sha256", "1"},
                                        {"fx_two/services.json", two},
                                        {"fx_two/.rrnode.sha256", "2"},
                                        {"fx_lone/services.json", lone}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxshadowc"));
        CHECK(IServices::getServiceDefinition((Text) "fxshadowlone"));
    }

    SECTION(
        "a core type and a C++ node's type, each claimed by an unpacked "
        "impostor, keep the definition in the folder the server carries, "
        "whichever is scanned first, though the index lists neither") {
        // core and a C++ node's folder hold no digest file; the index lists
        // only an archived node; each impostor sorts once before and once
        // after the folder it claims
        const struct {
            const char *fixture, *type, *carried, *impostor, *digest;
        } cases[] = {
            {"shadow-core-first", "fxcorea", "core/services.json",
             "aimpostor/services.json", "aimpostor/.rrnode.sha256"},
            {"shadow-core-last", "fxcoreb", "core/services.json",
             "zimpostor/services.json", "zimpostor/.rrnode.sha256"},
            {"shadow-cpp-first", "fxcppa", "fx_cpp/services.json",
             "aimpostor/services.json", "aimpostor/.rrnode.sha256"},
            {"shadow-cpp-last", "fxcppb", "fx_cpp/services.json",
             "zimpostor/services.json", "zimpostor/.rrnode.sha256"}};
        for (const auto &one : cases) {
            INFO(one.fixture);
            const auto carried = node(one.type, "Carried");
            const auto impostor = node(one.type, "Impostor");
            const auto index =
                releaseIndex("fx_archived", node("fxarchived", "Archived"));
            const auto root = writeFixture(one.fixture,
                                           {{"index.json", index},
                                            {one.carried, carried},
                                            {one.impostor, impostor},
                                            {one.digest, "1"}});
            REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));

            auto def = IServices::getServiceDefinition((Text)one.type);
            REQUIRE_NO_ERROR(def);
            CHECK((*def)->title == "Carried");
            CHECK_FALSE(_ts((*def)->definitionPath).contains("impostor"));
        }
    }

    SECTION(
        "two definitions of one type, each in a folder the server carries, "
        "are both left out") {
        const auto one = node("fxshadowe", "One");
        const auto two = node("fxshadowe", "Two");
        const auto root = writeFixture("shadow-two-carried",
                                       {{"fx_one/services.json", one},
                                        {"fx_two/services.json", two}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxshadowe"));
    }

    SECTION(
        "a type an earlier load registered keeps its definition, even "
        "against the release's own") {
        const auto held = node("fxheld", "Held");
        const auto first =
            writeFixture("shadow-held-first", {{"fx_held/services.json", held}});
        REQUIRE_NO_ERROR(IServices::loadServices(first, (Text) "*"));

        const auto newcomer = node("fxheld", "Newcomer");
        const auto index = releaseIndex("fx_held", newcomer);
        const auto second = writeFixture(
            "shadow-held-second",
            {{"index.json", index}, {"fx_held/services.json", newcomer}});
        REQUIRE_NO_ERROR(IServices::loadServices(second, (Text) "*"));

        auto def = IServices::getServiceDefinition((Text) "fxheld");
        REQUIRE_NO_ERROR(def);
        CHECK((*def)->title == "Held");
        CHECK(_ts((*def)->definitionPath).contains("shadow-held-first"));
    }

    SECTION("one definition of a type is registered as before") {
        const auto single = node("fxsingle", "Single");
        const auto root = writeFixture("shadow-single",
                                       {{"fx_single/services.json", single}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));

        auto def = IServices::getServiceDefinition((Text) "fxsingle");
        REQUIRE_NO_ERROR(def);
        CHECK((*def)->title == "Single");
        CHECK(_ts((*def)->definitionPath).contains("shadow-single"));
    }

    // A folder holding the digest file is the release's only when the index
    // lists its file and the digest it was unpacked with is the one the
    // index holds for its package: a package unpacked under a release
    // package's folder name is not the release's
    SECTION(
        "a package unpacked under a release package's folder name, with "
        "another digest, is not the release's: both claimants are left "
        "out") {
        const auto swapped = node("fxshadowg", "Swapped");
        const auto other = node("fxshadowg", "Other");
        const auto index = releaseIndex("realnode", swapped);
        const auto root = writeFixture("shadow-swapped-digest",
                                       {{"index.json", index},
                                        {"realnode/services.json", swapped},
                                        {"realnode/.rrnode.sha256", "9"},
                                        {"impostor/services.json", other},
                                        {"impostor/.rrnode.sha256", "1"}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxshadowg"));
    }

    SECTION(
        "an index entry with no digest makes no file the release's: both "
        "claimants are left out") {
        const auto mine = node("fxshadowh", "Mine");
        const auto other = node("fxshadowh", "Other");
        json::Value index;
        index["contract"] = 1;
        index["nodes"]["realnode"]["services"]["services.json"] = mine.c_str();
        const auto root = writeFixture("shadow-index-no-digest",
                                       {{"index.json", index.stringify(false)},
                                        {"realnode/services.json", mine},
                                        {"realnode/.rrnode.sha256", "0"},
                                        {"impostor/services.json", other},
                                        {"impostor/.rrnode.sha256", "1"}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxshadowh"));
    }
}

//-----------------------------------------------------------------------------
// One global property definition, one definition (R382 for fields): a file
// with no protocol defines fields every node may name, so no unpacked package
// may stand in for one the release defines, and the order the walk reads the
// files in never decides which definition a node gets. The release's own
// wins; two definitions outside the release are both left out; the release
// defining one twice is a build error. A services file the walk refuses
// (invalid JSON, a member it may not hold) is left out when it is not the
// release's and stops the load when it is
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::fieldShadowing") {
    // A property definition file defining one string field with a title
    const auto fields = [](const char *field, const char *title) {
        return _ts(R"js({ "propertyDefinitions": { ")js", field,
                   R"js(": { "type": "string", "title": ")js", title,
                   R"js(" } } })js");
    };

    // A node with no credential, walked beside a file the walk leaves out,
    // to show the rest still loads. Internal, so the listing other tests
    // walk leaves it out
    const auto plainNode = [](const char *type) {
        return _ts(R"js({ "protocol": ")js", type,
                   R"js(://", "title": "Plain", "capabilities": ["internal"], "properties": [] })js");
    };

    // The title a node naming the field gets, from the registered global
    // definitions
    const auto titleOf = [](const char *field) -> ErrorOr<Text> {
        json::Value properties(json::arrayValue);
        properties.append(field);
        auto schema =
            resolveFixture(fixture(json::Value(json::objectValue), properties));
        if (!schema) return schema.ccode();
        return Text{(*schema)["properties"][0]["title"].asString()};
    };

    SECTION(
        "a field the release defines keeps the release's definition; an "
        "unpacked package's is left out, whichever is scanned first") {
        const struct {
            const char *fixture, *field, *impostor, *digest;
        } orders[] = {
            {"field-shadow-impostor-first", "fxfieldshadow.a",
             "aimpostor/services.fx.json", "aimpostor/.rrnode.sha256"},
            {"field-shadow-impostor-last", "fxfieldshadow.b",
             "zimpostor/services.fx.json", "zimpostor/.rrnode.sha256"}};
        for (const auto &order : orders) {
            INFO(order.fixture);
            const auto root = writeFixture(
                order.fixture,
                {{"core/services.common.fx.json",
                  fields(order.field, "Release")},
                 {order.impostor, fields(order.field, "Impostor")},
                 {order.digest, "1"}});
            REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));

            auto title = titleOf(order.field);
            REQUIRE_NO_ERROR(title);
            CHECK(*title == "Release");
        }
    }

    SECTION(
        "a field two unpacked packages define, and the release does not, is "
        "left out; the rest of the load registers") {
        const auto root = writeFixture(
            "field-shadow-two-unpacked",
            {{"fx_one/services.fx.json", fields("fxfieldshadow.c", "One")},
             {"fx_one/.rrnode.sha256", "1"},
             {"fx_two/services.fx.json", fields("fxfieldshadow.c", "Two")},
             {"fx_two/.rrnode.sha256", "2"},
             {"fx_lone/services.fx.json", fields("fxfieldshadow.d", "Lone")},
             {"fx_lone/.rrnode.sha256", "3"}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        REQUIRE_ERROR(titleOf("fxfieldshadow.c"), Ec::InvalidName,
                      "Field name fxfieldshadow.c was not found");

        auto lone = titleOf("fxfieldshadow.d");
        REQUIRE_NO_ERROR(lone);
        CHECK(*lone == "Lone");
    }

    SECTION(
        "a package unpacked under a release package's folder name, with "
        "another digest, does not define the release's field") {
        // The index lists realnode's file, but realnode was unpacked from
        // another package than the one the index names
        json::Value index;
        index["contract"] = 1;
        auto &entry = index["nodes"]["realnode"];
        entry["sha256"] = "0";
        entry["services"]["services.fx.json"] =
            fields("fxfieldshadow.e", "Swapped").c_str();
        const auto root = writeFixture(
            "field-shadow-swapped-digest",
            {{"index.json", index.stringify(false)},
             {"realnode/services.fx.json", fields("fxfieldshadow.e", "Swapped")},
             {"realnode/.rrnode.sha256", "9"},
             {"impostor/services.fx.json", fields("fxfieldshadow.e", "Other")},
             {"impostor/.rrnode.sha256", "1"}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        CHECK_FALSE(titleOf("fxfieldshadow.e"));
    }

    SECTION("a field the release defines twice stops the load, naming both") {
        const auto root = writeFixture(
            "field-shadow-release-twice",
            {{"core/services.common.fx.json", fields("fxfieldshadow.f", "One")},
             {"fx_cpp/services.fx.json", fields("fxfieldshadow.f", "Two")}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE_ERROR(ccode, Ec::InvalidParam,
                      "The property definition fxfieldshadow.f is defined by");
        CHECK(refusal(ccode).contains("core"));
        CHECK(refusal(ccode).contains("fx_cpp"));
        CHECK(refusal(ccode).contains(
            "- the release defines a property definition once"));
        CHECK_FALSE(titleOf("fxfieldshadow.f"));
    }

    SECTION(
        "a bad services file in an unpacked package is left out, whole; the "
        "rest of the load registers") {
        // Invalid JSON, an unknown member, and "credentials" outside the one
        // shared file, which also defines a field: nothing of it registers
        const auto root = writeFixture(
            "field-shadow-bad-unpacked",
            {{"fx_json/services.json", R"js({ "protocol": "fxbadjson://", )js"},
             {"fx_json/.rrnode.sha256", "1"},
             {"fx_member/services.fx.json",
              R"js({ "propertyDefinitions": {}, "bogus": {} })js"},
             {"fx_member/.rrnode.sha256", "2"},
             {"fx_types/services.credentials.json",
              R"js({ "propertyDefinitions": { "fxfieldshadow.g": { "type": "string", "title": "Bad" } },
                   "credentials": { "fxbadfile": { "label": "Bad",
                   "properties": ["credential.apikey"], "origin": "https://x.example.com",
                   "auth": [{ "type": "header", "name": "a", "value": "$apikey" }] } } })js"},
             {"fx_types/.rrnode.sha256", "3"},
             {"fx_lone/services.json", plainNode("fxbadfilelone")},
             {"fx_lone/.rrnode.sha256", "4"}});
        REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxbadjson"));
        CHECK_FALSE(titleOf("fxfieldshadow.g"));
        CHECK(IServices::getServiceDefinition((Text) "fxbadfilelone"));
        auto types = IServices::getCredentialTypes();
        REQUIRE_NO_ERROR(types);
        CHECK_FALSE(types->isMember("fxbadfile"));
    }

    SECTION("a bad services file the release carries or lists stops the load") {
        // A folder the server carries (no digest file)
        const auto carried = writeFixture(
            "field-shadow-bad-carried",
            {{"fx_cpp/services.json", R"js({ "protocol": "fxbadcarried://", )js"},
             {"fx_lone/services.json", plainNode("fxbadcarriedlone")}});
        REQUIRE_ERROR(IServices::loadServices(carried, (Text) "*"),
                      Ec::InvalidJson, "fx_cpp");
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxbadcarriedlone"));

        // A file the index lists, in the folder its package was unpacked to
        json::Value index;
        index["contract"] = 1;
        auto &entry = index["nodes"]["realnode"];
        entry["sha256"] = "0";
        entry["services"]["services.fx.json"] = "{}";
        const auto listed = writeFixture(
            "field-shadow-bad-listed",
            {{"index.json", index.stringify(false)},
             {"realnode/services.fx.json",
              R"js({ "propertyDefinitions": {}, "bogus": {} })js"},
             {"realnode/.rrnode.sha256", "0"},
             {"fx_lone/services.json", plainNode("fxbadlistedlone")}});
        REQUIRE_ERROR(IServices::loadServices(listed, (Text) "*"),
                      Ec::InvalidJson, "Unknown member bogus");
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxbadlistedlone"));
    }
}

//-----------------------------------------------------------------------------
// Alias chains resolve; alias cycles are a load error naming the alias
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::aliasCycles") {
    SECTION("a self-referencing alias") {
        auto schema = resolveFixture(fixture(
            R"({ "fx.self": { "base": "fx.self", "title": "Self" } })"_json,
            R"(["fx.self"])"_json));
        REQUIRE_ERROR(schema, Ec::InvalidParam,
                      "Property alias fx.self refers back to itself in");
    }

    SECTION("a mutual alias cycle") {
        auto schema = resolveFixture(fixture(
            R"({ "fx.a": { "base": "fx.b" }, "fx.b": { "base": "fx.a" } })"_json,
            R"(["fx.a"])"_json));
        REQUIRE_ERROR(schema, Ec::InvalidParam,
                      "Property alias fx.a refers back to itself in");
    }

    SECTION("a cycle reached through an inline {base, ...} specifier") {
        auto schema = resolveFixture(fixture(
            R"({ "fx.a": { "base": "fx.b" }, "fx.b": { "base": "fx.a" } })"_json,
            R"([{ "base": "fx.a", "title": "Inline" }])"_json));
        REQUIRE_ERROR(schema, Ec::InvalidParam, "refers back to itself in");
    }

    SECTION("a non-cyclic three-deep chain expands, overrides layered") {
        auto schema = resolveFixture(fixture(
            R"({
                "fx.a": { "base": "fx.b", "default": "from-a" },
                "fx.b": { "base": "fx.c", "title": "From B" },
                "fx.c": { "type": "string", "title": "From C", "default": "from-c" }
            })"_json,
            R"(["fx.a"])"_json));
        REQUIRE_NO_ERROR(schema);
        const auto &leaf = (*schema)["properties"][0];
        REQUIRE(leaf["name"] == "a");
        REQUIRE(leaf["path"] == "a");
        REQUIRE(leaf["type"] == "string");
        REQUIRE(leaf["title"] == "From B");
        REQUIRE(leaf["default"] == "from-a");
        REQUIRE_FALSE(leaf.isMember("base"));
    }
}

//-----------------------------------------------------------------------------
// The old services.json format is a hard load error naming the file
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::oldFormat") {
    const file::Path path{"nodes/fixture/services.json"};

    SECTION("a property definition file declaring fields") {
        const auto ccode =
            IServices::requireNewFormat(R"({ "fields": {} })"_json, path);
        REQUIRE_ERROR(ccode, Ec::InvalidJson,
                      "Old-format property definitions (\"fields\") are not "
                      "supported - declare \"propertyDefinitions\" in");
        REQUIRE(ccode.message().contains("services.json"));
    }

    SECTION("a service definition declaring shape") {
        const auto ccode = IServices::requireNewFormat(
            R"({ "protocol": "fx://", "fields": {}, "shape": [] })"_json, path);
        REQUIRE_ERROR(ccode, Ec::InvalidJson,
                      "Old-format service definition (\"shape\") is not "
                      "supported - declare \"properties\" in");
        REQUIRE(ccode.message().contains("services.json"));
    }

    SECTION("a service definition with no properties at all") {
        const auto ccode = IServices::requireNewFormat(
            R"({ "protocol": "fx://" })"_json, path);
        REQUIRE_ERROR(ccode, Ec::InvalidJson, "declare \"properties\" in");
        REQUIRE(ccode.message().contains("services.json"));
    }

    SECTION("the new format loads") {
        REQUIRE_NO_ERROR(IServices::requireNewFormat(
            R"({ "propertyDefinitions": {} })"_json, path));
        REQUIRE_NO_ERROR(
            IServices::requireNewFormat(R"({ "credentials": {} })"_json, path));
        REQUIRE_NO_ERROR(IServices::requireNewFormat(
            R"({ "protocol": "fx://", "properties": [] })"_json, path));
    }
}

//-----------------------------------------------------------------------------
// The directory walk init() runs refuses an old-format definition file: the
// load fails and the error names the file, so a stale node cannot be loaded
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::oldFormatFailsLoad") {
    const auto root = testPath() / "services-old-format";
    const auto nodeDir = root / "stale_node";
    if (!file::exists(root)) REQUIRE_NO_ERROR(file::mkdir(root));
    if (!file::exists(nodeDir)) REQUIRE_NO_ERROR(file::mkdir(nodeDir));

    const auto definition = nodeDir / "services.json";
    REQUIRE_NO_ERROR(file::put(
        definition,
        R"({ "protocol": "stale://", "fields": {}, "shape": [] })"_tv));

    const auto ccode = IServices::loadServices(root, (Text) "*");
    REQUIRE_ERROR(ccode, Ec::InvalidJson,
                  "Old-format service definition (\"shape\") is not "
                  "supported - declare \"properties\" in");
    REQUIRE(ccode.message().contains("stale_node"));
    REQUIRE(ccode.message().contains("services.json"));

    // The refused file registered nothing
    REQUIRE_FALSE(IServices::getServiceDefinition((Text) "stale"));

    *file::remove(definition);
}

//-----------------------------------------------------------------------------
// A caller's own node definitions, passed as JSON with one call (develop
// #2764, node rail 1a): parsed and expanded by the same property-model
// parser as a scanned file, seen only by that call, never registered
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::custom") {
    // Custom services are seen by the lookups of the call they came with,
    // and the registry is the same before and after
    SECTION("custom services: call-scoped") {
        REQUIRE_FALSE(IServices::getServiceDefinition("custom_a"));

        {
            auto scope = IServices::withCustomServices(
                customList({customNode("custom_a")}));
            REQUIRE_NO_ERROR(scope);

            auto def = IServices::getServiceDefinition("custom_a");
            REQUIRE(def);
            CHECK((*def)->title == "custom_a");
            CHECK((*def)->serviceSchema["properties"].isArray());
            CHECK((*def)->serviceSchema["params"].isArray());
            CHECK(IServices::isCustomService("custom_a"));

            auto schemas = IServices::getServiceSchemas();
            REQUIRE_NO_ERROR(schemas);
            CHECK((*schemas)["services"].isMember("custom_a"));
            CHECK((*schemas)["services"]["custom_a"]["icon"].asString() ==
                  "data:image/svg+xml;base64,PHN2Zy8+");
        }

        REQUIRE_FALSE(IServices::getServiceDefinition("custom_a"));
        CHECK_FALSE(IServices::isCustomService("custom_a"));
        auto schemas = IServices::getServiceSchemas();
        REQUIRE_NO_ERROR(schemas);
        REQUIRE_FALSE((*schemas)["services"].isMember("custom_a"));

        // Nothing is registered for it either
        const auto names = Factory::getFactories("iFilterGlobal");
        REQUIRE(std::find(names.begin(), names.end(), iTextView{"custom_a"}) ==
                names.end());

        // A registered node is not a custom one
        CHECK_FALSE(IServices::isCustomService(registeredType()));
    }

    // The listing is what a UI shows, so it leaves an internal service
    // out; a caller that serves a custom one asks for it by name, since
    // the listing is its only source of that service's resolved schema
    SECTION("custom services: an internal one is listed only when asked for") {
        auto hidden = customNode("custom_internal");
        hidden["capabilities"].append("internal");
        auto scope = IServices::withCustomServices(
            customList({hidden, customNode("custom_shown")}));
        REQUIRE_NO_ERROR(scope);

        auto shown = IServices::getServiceSchemas();
        REQUIRE_NO_ERROR(shown);
        CHECK((*shown)["services"].isMember("custom_shown"));
        CHECK_FALSE((*shown)["services"].isMember("custom_internal"));

        auto all = IServices::getServiceSchemas(true);
        REQUIRE_NO_ERROR(all);
        CHECK((*all)["services"].isMember("custom_shown"));
        REQUIRE((*all)["services"].isMember("custom_internal"));
        const auto &service = (*all)["services"]["custom_internal"];
        CHECK(service["properties"].isArray());
        CHECK(service["params"].isArray());
        CHECK((service["capabilities"].asUInt() &
               url::UrlConfig::PROTOCOL_CAPS::INTERNAL) != 0);
    }

    // How work reaches a source rides the listing as declared; a service
    // that declares none carries none (the server reads that as "scan")
    SECTION("custom services: sourceKind rides the listing") {
        auto source = customNode("custom_src");
        source["sourceKind"] = "listener";
        auto scope = IServices::withCustomServices(
            customList({source, customNode("custom_plain")}));
        REQUIRE_NO_ERROR(scope);

        auto schemas = IServices::getServiceSchemas();
        REQUIRE_NO_ERROR(schemas);
        CHECK((*schemas)["services"]["custom_src"]["sourceKind"].asString() ==
              "listener");
        CHECK_FALSE(
            (*schemas)["services"]["custom_plain"].isMember("sourceKind"));
    }

    // A node's credential rides the listing with its fields resolved, so a
    // UI renders the Add credential form from it; a node that declares
    // none carries none
    SECTION("custom services: a credential rides the listing") {
        auto declared = customNode("custom_cred");
        declared["propertyDefinitions"] = R"({
            "custom_cred.url": { "type": "string", "title": "Server" },
            "custom_cred.apikey": { "type": "string", "title": "Key", "secret": true }
        })"_json;
        declared["credentials"] = R"({
            "type": "fixture",
            "label": "Fixture",
            "properties": ["custom_cred.url", "custom_cred.apikey"],
            "origin": "$url",
            "auth": [{ "type": "header", "name": "api-key", "value": "$apikey" }]
        })"_json;
        auto referencing = customNode("custom_ref");
        referencing["credentials"] = R"({ "type": "qdrant" })"_json;
        auto scope = IServices::withCustomServices(
            customList({declared, referencing, customNode("custom_nocred")}));
        REQUIRE_NO_ERROR(scope);

        auto schemas = IServices::getServiceSchemas();
        REQUIRE_NO_ERROR(schemas);
        const auto &block = (*schemas)["services"]["custom_cred"]["credentials"];
        CHECK(block["type"] == "fixture");
        CHECK(block["label"] == "Fixture");
        CHECK(block["origin"] == "$url");
        CHECK((*schemas)["services"]["custom_ref"]["credentials"]["label"] ==
              "Qdrant");
        REQUIRE(block["properties"].size() == 2u);
        CHECK(block["properties"][0]["path"] == "url");
        CHECK(block["properties"][0]["title"] == "Server");
        CHECK(block["properties"][1]["path"] == "apikey");
        CHECK(block["properties"][1]["secret"] == true);
        CHECK_FALSE(
            (*schemas)["services"]["custom_nocred"].isMember("credentials"));
    }

    SECTION("custom services: nest") {
        auto outer = IServices::withCustomServices(
            customList({customNode("custom_outer")}));
        REQUIRE_NO_ERROR(outer);

        {
            auto inner = IServices::withCustomServices(
                customList({customNode("custom_inner")}));
            REQUIRE_NO_ERROR(inner);
            CHECK(IServices::getServiceDefinition("custom_inner"));

            // A list with services replaces the outer one's
            CHECK_FALSE(IServices::getServiceDefinition("custom_outer"));
        }

        CHECK(IServices::getServiceDefinition("custom_outer"));
        CHECK_FALSE(IServices::getServiceDefinition("custom_inner"));

        // An empty or null list brings no custom services, so the outer
        // one's stay visible: a call made from inside another (a node's
        // code during a validation) still resolves that call's nodes
        for (const auto &none : {json::Value{json::arrayValue}, json::Value{}}) {
            auto empty = IServices::withCustomServices(none);
            REQUIRE_NO_ERROR(empty);
            CHECK(IServices::getServiceDefinition("custom_outer"));
            CHECK(IServices::isCustomService("custom_outer"));
        }
        CHECK(IServices::getServiceDefinition("custom_outer"));
    }

    // A caller's definition is walked recursively, so its nesting is
    // bounded (64 levels) before a deep one could exhaust the stack
    SECTION("custom services: nesting depth") {
        const auto nest = [](int levels) {
            json::Value nested = "leaf";
            for (int level = 0; level < levels; level++) {
                json::Value wrap;
                wrap["x"] = _mv(nested);
                nested = _mv(wrap);
            }
            return nested;
        };

        // JSON nested within the limit is accepted ...
        auto shallow = customNode("custom_shallow");
        shallow["extra"] = nest(32);
        REQUIRE(IServices::withCustomServices(customList({shallow})));

        // ... and nested past it is refused, naming the limit
        auto deep = customNode("custom_deep");
        deep["extra"] = nest(100);
        auto deepJson = IServices::withCustomServices(customList({deep}));
        REQUIRE_FALSE(deepJson);
        CHECK(std::string{deepJson.ccode().message()}.find(
                  "nests deeper than 64 levels") != std::string::npos);

        // Flat property definitions that chain through references: each
        // group lists the next, no cycle, 100 expansions deep
        auto chain = customNode("custom_chain");
        for (int level = 0; level < 100; level++) {
            auto &group =
                chain["propertyDefinitions"][_ts("custom_chain.g", level)];
            group["name"] = _ts("g", level);
            group["properties"].append(_ts("custom_chain.g", level + 1));
        }
        chain["propertyDefinitions"]["custom_chain.g100"] =
            R"({"type": "string"})"_json;
        chain["properties"].append("custom_chain.g0");

        auto deepChain = IServices::withCustomServices(customList({chain}));
        REQUIRE_FALSE(deepChain);
        CHECK(std::string{deepChain.ccode().message()}.find(
                  "nest deeper than 64 levels") != std::string::npos);
        CHECK_FALSE(IServices::getServiceDefinition("custom_chain"));
    }

    // The same property-model parse as a scanned file: paths, params, the
    // capabilities bitmask and the secret registrations
    SECTION("custom services: the property model") {
        auto node = customNode("custom_pm");
        node["capabilities"].append("experimental");
        node["propertyDefinitions"] = R"({
            "custom_pm.size": {
                "type": "integer", "title": "Size", "default": 1,
                "minimum": 1, "maximum": 8, "param": true
            },
            "custom_pm.apikey": { "type": "string", "title": "Key", "secret": true },
            "custom_pm.mode": {
                "type": "string", "title": "Mode", "default": "cloud",
                "enum": {
                    "cloud": { "title": "Cloud", "properties": ["custom_pm.host"] },
                    "local": { "title": "Local", "properties": ["custom_pm.host"] }
                }
            },
            "custom_pm.host": { "type": "string", "title": "Host" }
        })"_json;
        node["properties"] =
            R"(["custom_pm.size", "custom_pm.apikey", "custom_pm.mode"])"_json;

        auto scope = IServices::withCustomServices(customList({node}));
        REQUIRE_NO_ERROR(scope);
        auto def = IServices::getServiceDefinition("custom_pm");
        REQUIRE(def);

        const auto &schema = (*def)->serviceSchema;
        REQUIRE(schema["params"].size() == 1u);
        CHECK(schema["params"][0]["field"] == "size");
        CHECK(schema["params"][0]["maximum"] == 8);
        CHECK(schema["properties"][0]["path"] == "size");
        CHECK_FALSE(schema["properties"][0].isMember("param"));
        CHECK((schema["capabilities"].asUInt() &
               url::UrlConfig::PROTOCOL_CAPS::EXPERIMENTAL) != 0);

        // The leaf listed in both branches is hoisted to the root
        const auto &cloud = schema["properties"][2]["enum"]["cloud"];
        CHECK(cloud["properties"][0]["path"] == "host");

        // The secret leaf is registered by its path
        REQUIRE((*def)->secureParameters.count("apikey"));
        CHECK((*def)->secureParameters.at("apikey") == PARAM_TYPE::SECURE);
    }

    SECTION("custom services: defaults") {
        // A custom node with no title takes its logical type
        auto untitled = customNode("custom_untitled");
        untitled.removeMember("title");
        auto scope = IServices::withCustomServices(customList({untitled}));
        REQUIRE_NO_ERROR(scope);
        auto def = IServices::getServiceDefinition("custom_untitled");
        REQUIRE(def);
        CHECK((*def)->title == "custom_untitled");

        // An empty list is an empty scope
        REQUIRE(IServices::withCustomServices(json::Value{json::arrayValue}));
        REQUIRE(IServices::withCustomServices(json::Value{}));
    }

    SECTION("custom services: refused") {
        auto shadow = customNode("custom_b");
        shadow["protocol"] = _ts(registeredType(), "://");

        auto iconFile = customNode("custom_c");
        iconFile["icon"] = "icon.svg";

        auto noProtocol = customNode("custom_d");
        noProtocol.removeMember("protocol");

        auto badCap = customNode("custom_e");
        badCap["capabilities"].append("nonsense");

        auto cppNoLibrary = customNode("custom_f");
        cppNoLibrary["node"] = "cpp";
        cppNoLibrary["path"] = "";

        auto colonOnly = customNode("custom_j");
        colonOnly["protocol"] = ":";

        // The old format is refused, as it is in a scanned file
        auto oldFormat = customNode("custom_old");
        oldFormat.removeMember("propertyDefinitions");
        oldFormat.removeMember("properties");
        oldFormat["fields"] = R"({})"_json;
        oldFormat["shape"] = R"([])"_json;

        // A group that lists itself
        auto loop = customNode("custom_k");
        loop["propertyDefinitions"]["custom_k.loop"] =
            R"({"name": "loop", "properties": ["custom_k.loop"]})"_json;
        loop["properties"].append("custom_k.loop");

        // A selector whose only branch lists the selector
        auto branchLoop = customNode("custom_kb");
        branchLoop["propertyDefinitions"]["custom_kb.sel"] = R"({
            "type": "string", "title": "Sel",
            "enum": { "a": { "title": "A", "properties": ["custom_kb.sel"] } }
        })"_json;
        branchLoop["properties"].append("custom_kb.sel");

        // Two aliases of each other
        auto pingPong = customNode("custom_m");
        pingPong["propertyDefinitions"]["custom_m.a"] =
            R"({"base": "custom_m.b"})"_json;
        pingPong["propertyDefinitions"]["custom_m.b"] =
            R"({"base": "custom_m.a"})"_json;
        pingPong["properties"].append("custom_m.a");

        // A property definition that is not an object
        auto notObject = customNode("custom_no");
        notObject["propertyDefinitions"]["custom_no.x"] = "custom_no.x";
        notObject["properties"].append("custom_no.x");

        // A parameter on a secret: the parser's own load error
        auto secretParam = customNode("custom_sp");
        secretParam["propertyDefinitions"]["custom_sp.key"] = R"({
            "type": "string", "title": "Key", "secret": true, "param": true
        })"_json;
        secretParam["properties"].append("custom_sp.key");

        auto badLanes = customNode("custom_l");
        badLanes["lanes"] = customList({"x"});
        auto badTitle = customNode("custom_p");
        badTitle["title"] = R"({})"_json;
        auto badPrefix = customNode("custom_q");
        badPrefix["prefix"] = customList({"x"});

        // Read later as strings or lists, so refused when they are not
        auto badIcon = customNode("custom_s");
        badIcon["icon"] = R"({})"_json;
        auto badTarget = customNode("custom_t");
        badTarget["lanes"]["text"] = customList({R"({})"_json});
        auto badInput = customNode("custom_u");
        badInput["input"] = customList({"text"});
        auto badInputLane = customNode("custom_v");
        badInputLane["input"] = customList({R"({"lane": {}})"_json});
        auto badOutput = customNode("custom_w");
        badOutput["input"] =
            customList({R"({"lane": "text", "output": "text"})"_json});
        auto badTile = customNode("custom_x");
        badTile["tile"] = customList({R"({})"_json});
        // A source kind is one of three words
        auto badKindWord = customNode("custom_ka");
        badKindWord["sourceKind"] = "remote";
        auto badKindType = customNode("custom_kt");
        badKindType["sourceKind"] = R"({})"_json;
        // A credential is one object naming its fields
        auto badCredentials = customNode("custom_cr");
        badCredentials["credentials"] =
            customList({R"({"type": "x", "properties": []})"_json});
        auto badCredentialFields = customNode("custom_cf");
        badCredentialFields["credentials"] = R"({
            "type": "x", "label": "X", "properties": [{"name": "url"}],
            "origin": "https://x.example.com",
            "auth": [{"type": "header", "name": "a", "value": "$url"}]
        })"_json;

        // Each group lists the next one twice: no cycle, 2^16 references
        auto fanOut = customNode("custom_r");
        for (int level = 0; level < 15; level++) {
            auto &group = fanOut["propertyDefinitions"][_ts("custom_r.f", level)];
            group["name"] = _ts("s", level);
            for (const char *copy : {"a", "b"}) {
                json::Value ref;
                ref["base"] = _ts("custom_r.f", level + 1);
                ref["name"] = copy;
                group["properties"].append(ref);
            }
        }
        fanOut["propertyDefinitions"]["custom_r.f15"] =
            R"({"type": "string"})"_json;
        fanOut["properties"].append("custom_r.f0");

        // A big property listed many times: few references, a large copy
        // each time (1000 references, about 10^6 JSON values)
        auto heavy = customNode("custom_y");
        auto &big = heavy["propertyDefinitions"]["custom_y.big"];
        big["type"] = "string";
        for (int value = 0; value < 1000; value++)
            big["enum"].append(_ts("v", value));
        for (int copy = 0; copy < 1000; copy++) {
            json::Value ref;
            ref["base"] = "custom_y.big";
            ref["name"] = _ts("c", copy);
            heavy["properties"].append(ref);
        }

        // Each definition stays under its own budget (about 60 000 JSON
        // values); twenty of them together go past the call's
        json::Value many = json::arrayValue;
        for (int copy = 0; copy < 20; copy++) {
            const auto name = _ts("custom_many", copy);
            auto def = customNode(name.c_str());
            auto &field = def["propertyDefinitions"][_ts(name, ".big")];
            field["type"] = "string";
            for (int value = 0; value < 1000; value++)
                field["enum"].append(_ts("v", value));
            for (int ref = 0; ref < 60; ref++) {
                json::Value spec;
                spec["base"] = _ts(name, ".big");
                spec["name"] = _ts("c", ref);
                def["properties"].append(spec);
            }
            many.append(def);
        }

        const json::Value refused[] = {
            customList({shadow}),
            customList({customNode("custom_g"), customNode("custom_g")}),
            customList({iconFile}),
            customList({noProtocol}),
            customList({badCap}),
            customList({cppNoLibrary}),
            customList({"custom_h"}),
            customNode("custom_i"),
            customList({colonOnly}),
            customList({oldFormat}),
            customList({loop}),
            customList({branchLoop}),
            customList({pingPong}),
            customList({notObject}),
            customList({secretParam}),
            customList({badLanes}),
            customList({badTitle}),
            customList({badPrefix}),
            customList({badIcon}),
            customList({badTarget}),
            customList({badInput}),
            customList({badInputLane}),
            customList({badOutput}),
            customList({badTile}),
            customList({badKindWord}),
            customList({badKindType}),
            customList({badCredentials}),
            customList({badCredentialFields}),
            customList({fanOut}),
            customList({heavy}),
            many,
        };
        for (const auto &custom : refused)
            REQUIRE_FALSE(IServices::withCustomServices(custom));

        // ":" names no logical type: refused before anything reads one
        auto colon = IServices::withCustomServices(customList({colonOnly}));
        REQUIRE_FALSE(colon);
        CHECK(std::string{colon.ccode().message()}.find("No logical type") !=
              std::string::npos);

        // The old format names what to declare instead
        auto old = IServices::withCustomServices(customList({oldFormat}));
        REQUIRE_FALSE(old);
        CHECK(std::string{old.ccode().message()}.find(
                  "declare \"properties\"") != std::string::npos);

        // A malformed credential is named
        for (const auto &custom :
             {customList({badCredentials}), customList({badCredentialFields})}) {
            auto credential = IServices::withCustomServices(custom);
            REQUIRE_FALSE(credential);
            CHECK(std::string{credential.ccode().message()}.find(
                      "The credentials block of") != std::string::npos);
        }

        // A property inside its own expansion is named
        for (const auto &custom : {customList({loop}), customList({branchLoop})}) {
            auto cycle = IServices::withCustomServices(custom);
            REQUIRE_FALSE(cycle);
            CHECK(std::string{cycle.ccode().message()}.find(
                      "contains itself") != std::string::npos);
        }

        // The budget names the definition that went past it
        for (const auto &custom : {customList({fanOut}), customList({heavy})}) {
            auto expanded = IServices::withCustomServices(custom);
            REQUIRE_FALSE(expanded);
            CHECK(std::string{expanded.ccode().message()}.find(
                      "expand to more than") != std::string::npos);
        }

        // One of them alone is accepted; the call's budget names the list
        REQUIRE(IServices::withCustomServices(customList({many[0]})));
        auto together = IServices::withCustomServices(many);
        REQUIRE_FALSE(together);
        CHECK(std::string{together.ccode().message()}.find(
                  "expand to more than 1000000 JSON values together") !=
              std::string::npos);

        // A registered type keeps its own definition
        REQUIRE(IServices::getServiceDefinition(registeredType()));
        CHECK_FALSE(IServices::getServiceDefinition("custom_g"));
    }

    // The Python surface: the catalogue and validation take the same list
    SECTION("custom services: rocketlib") {
        const auto python = localfcn()->Error {
            py::module_::import("__main__").attr("custom") =
                engine::python::pyjson::jsonToDict(customNode("custom_py"));
            py::exec(R"(
import engLib, rocketlib, json
assert 'custom_py' in rocketlib.getServiceDefinitions(custom=[custom])['services']
assert 'custom_py' not in rocketlib.getServiceDefinitions()['services']

shadow = dict(custom, protocol=next(iter(rocketlib.getServiceDefinitions()['services'])) + '://')
try:
    rocketlib.getServiceDefinitions(custom=[shadow])
    raise AssertionError('a custom service that shadows a registered one was accepted')
except AssertionError:
    raise
except Exception:
    pass

# The old format is refused through the Python surface as well
old = {k: v for k, v in custom.items() if k not in ('propertyDefinitions', 'properties')}
old.update(fields={}, shape=[])
try:
    rocketlib.getServiceDefinitions(custom=[old])
    raise AssertionError('an old-format custom service was accepted')
except AssertionError:
    raise
except Exception:
    pass

# Validation encrypts what the definition marks secret: a user's node secret
# stays in the clear unless validation sees the custom definition. The value
# lives at its path from the config root
secret = dict(custom, propertyDefinitions={'custom_py.apikey': {'type': 'string', 'title': 'Key', 'secret': True}},
              properties=['custom_py.apikey'])
def pipeline():
    return {'pipeline': {'source': 'c1', 'version': 1, 'components': [
        {'id': 'c1', 'provider': 'custom_py', 'config': {'apikey': 's3cret-key'}}]}}
assert 's3cret-key' in json.dumps(rocketlib.validatePipeline(pipeline()))
validated = json.dumps(rocketlib.validatePipeline(pipeline(), custom=[secret]))
assert 's3cret-key' not in validated and 'secureParameters' in validated, validated

# The component form too: the node has no factory here, so only the schema
# checks and the encryption apply
def component():
    return {'component': {'id': 'c1', 'provider': 'custom_py', 'config': {'apikey': 's3cret-key'}}}
validated = rocketlib.validatePipeline(component(), custom=[secret])
assert 'errors' not in validated, validated
assert 's3cret-key' not in json.dumps(validated) and 'secureParameters' in json.dumps(validated), validated

# ILoader.getPipeStack has no rocketlib wrapper; it is reached through engLib directly

# The stack-only build EaaS runs at launch resolves the node the same way; the
# source is not built there, so the custom node is a filter behind one
source = {'pipeline': {'source': 's1', 'version': 1, 'components': [
    {'id': 's1', 'provider': 'webhook', 'config': {}},
    {'id': 'c1', 'provider': 'custom_py', 'config': {}, 'input': [{'lane': 'text', 'from': 's1'}]}]}}
try:
    engLib.ILoader.getPipeStack(source)
    raise AssertionError('a pipeline naming an unknown node was built')
except AssertionError:
    raise
except Exception as e:
    assert 'custom_py' in str(e), e
assert engLib.ILoader.getPipeStack(source, custom=[custom]) is not None
)");
            return {};
        };
        REQUIRE_NO_ERROR(callPython(python));
    }
}

namespace {

json::Value customNode(const char *name) {
    json::Value def = R"({
        "register": "filter", "node": "python", "classType": ["text"],
        "capabilities": [], "lanes": {"text": ["text"]},
        "propertyDefinitions": {}, "properties": [],
        "icon": "data:image/svg+xml;base64,PHN2Zy8+"
    })"_json;
    def["title"] = name;
    def["protocol"] = _ts(name, "://");
    def["path"] = _ts("nodes.", name);
    def["prefix"] = name;
    return def;
}

json::Value customList(std::initializer_list<json::Value> defs) {
    json::Value list = json::arrayValue;
    for (auto &def : defs) list.append(def);
    return list;
}

Text registeredType() {
    auto schemas = IServices::getServiceSchemas();
    REQUIRE_NO_ERROR(schemas);
    return (*schemas)["services"].getMemberNames().front();
}

}  // namespace
