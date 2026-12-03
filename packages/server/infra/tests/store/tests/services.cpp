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

#include <atomic>
#include <thread>

#include "test.h"

namespace rocketride::store {

namespace py = pybind11;

namespace {
json::Value customNode(const char *name);
json::Value customList(std::initializer_list<json::Value> defs);
json::Value customForm(const char *name, const char *title, const char *block);
Text typedForm(const char *form, const char *type);
Text registeredType();
}  // namespace

TEST_CASE("store::Services") {
    auto _res = IServices::getServiceSchemas();
    if (!_res) {
        ASSERT_MSG(true, "getServiceSchemas Failed");
    }

    auto schema{std::move(*_res)};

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
// Secret and readonly leaves are registered by path as the definition's own
// flags - a root leaf by its name, a branch leaf by parent.branch.leaf.
//
// Named for the flags, like the map itself: it was called after the
// `secureParameters` section it used to feed, and that section's
// encrypt/decrypt is gone - nothing seals a value and nothing opens one.
// What the node DECLARES is still read, by the inventory of every secret a
// shipped node asks for, so this is what the case is about.
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::flaggedPaths") {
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
    const auto &secure = def->flaggedPaths;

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
        REQUIRE(overridden->flaggedPaths.at("plain") == PARAM_TYPE::SECURE);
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
        "properties": ["fx.url", "fx.apikey", "fx.user", "fx.password"],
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
        CHECK(block["scopes"] == declared["credentials"]["scopes"]);
        REQUIRE(block["properties"].size() == 4u);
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

        // Each field at its own name, its secret flag kept
        const auto &apikey = block["properties"][1];
        CHECK(apikey["path"] == "apikey");
        CHECK(apikey["secret"] == true);
        CHECK(block["properties"][2]["path"] == "user");
        CHECK(block["properties"][3]["path"] == "password");
        CHECK(block["properties"][3]["secret"] == true);
    }

    SECTION("a group, or a selector other than credentialMode whose branches hold fields, among its fields is a load error") {
        // The node reads each field by its short name and the server reads
        // the form's top level and its credentialMode selector's modes only:
        // a field anywhere else would be one neither saw
        auto selector = declared;
        selector["credentials"]["properties"] = R"(["fx.url", "fx.auth"])"_json;
        REQUIRE_ERROR(resolveFixture(selector), Ec::InvalidParam,
                      "has the selector auth, whose branches hold fields: only "
                      "the selector named credentialMode holds fields");

        auto group = declared;
        group["credentials"]["properties"] = R"js(["fx.url",
            { "name": "login", "properties": ["fx.user", "fx.password"] }])js"_json;
        REQUIRE_ERROR(resolveFixture(group), Ec::InvalidParam,
                      "has the group login among its fields: a form holds no group");
    }

    SECTION("an entry that is neither a field name nor an object is refused, never read") {
        // A number in a form's list: refused naming the node, not a throw
        auto number = declared;
        number["credentials"]["properties"] = R"([5])"_json;
        REQUIRE_ERROR(resolveFixture(number), Ec::InvalidParam,
                      "has a \"properties\" entry that is neither a field "
                      "name nor an object");

        // The same in the node's own properties list
        for (const auto *entries : {"[5]", "[true]", "[[\"fx.url\"]]"}) {
            INFO(entries);
            REQUIRE_ERROR(resolveFixture(fixture(definitions, json::parse(entries).value())),
                          Ec::InvalidParam,
                          "A property entry is neither a field name nor an object");
        }
    }

    SECTION("the node's own properties and params are unchanged") {
        auto plain = resolveFixture(fixture(definitions, properties));
        REQUIRE_NO_ERROR(plain);
        CHECK_FALSE(plain->isMember("credentials"));
        CHECK(schema["properties"] == (*plain)["properties"]);
        CHECK(schema["params"] == (*plain)["params"]);
    }

    SECTION("its secrets are not registered for the node's config") {
        REQUIRE(def->flaggedPaths.size() == 1u);
        CHECK(def->flaggedPaths.count("token") == 1u);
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
// Credential types (services.cpp, "Credential types"): a node's own
// connection form, the forms that name one type merged, and a call's custom
// services settling a type as a walk of the same nodes would
//-----------------------------------------------------------------------------
namespace {

// The error, if any, as text
Text refusal(const Error &ccode) {
    return ccode ? Text{ccode.message()} : Text{};
}

// Writes a fixture directory: file path (relative) -> its JSON text
file::Path writeFixture(
    const char *name,
    std::initializer_list<std::pair<const char *, TextView>> files) {
    const auto root = test::testPath() / name;
    for (const auto &[relative, text] : files) {
        const auto path = root / relative;
        const auto parent = path.parent();
        if (!file::exists(root)) REQUIRE_NO_ERROR(file::mkdir(root));
        if (!file::exists(parent)) REQUIRE_NO_ERROR(file::mkdir(parent));
        REQUIRE_NO_ERROR(file::put(path, text));
    }
    return root;
}

// A node's services.json whose credentials block is the given JSON text,
// with the fixture fields fxf.url (required), fxf.key and fxf.region
Text formNode(const char *protocol, const char *title, const char *block) {
    return _ts(R"js({ "protocol": ")js", protocol, R"js(://", "title": ")js",
               title, R"js(", "properties": [],
        "propertyDefinitions": {
            "fxf.url": { "type": "string", "title": "URL", "required": true },
            "fxf.key": { "type": "string", "title": "Key" },
            "fxf.region": { "type": "string", "title": "Region" }
        },
        "credentials": )js",
               block, " }");
}

// Builds the schema of every registered definition that has none yet, so a
// definition a case registered is never left raw for another case
// (store::Services checks every loaded service's params)
void buildLoadedSchemas() {
    auto schemas = IServices::getServiceSchemas(true);
    REQUIRE_NO_ERROR(schemas);
    for (const auto &name : (*schemas)["services"].getMemberNames()) {
        auto def = IServices::getServiceDefinition((Text) name);
        REQUIRE(def);
        if (!(*def)->serviceSchema.isMember("params"))
            REQUIRE_NO_ERROR(IServices::buildSchema(**def));
    }
}

// Loads a fixture directory as a load of the nodes tree does: what it
// registers has its schema built
void loadFixture(const file::Path &root) {
    REQUIRE_NO_ERROR(IServices::loadServices(root, (Text) "*"));
    buildLoadedSchemas();
}

// The registered types, as the server reads them
json::Value credentialTypes() {
    auto types = IServices::getCredentialTypes();
    REQUIRE_NO_ERROR(types);
    return *types;
}

}  // namespace

TEST_CASE("store::Services::credentialTypes") {
    SECTION("a type answers its form's members only") {
        // qdrant at start-up: the form store_qdrant declares, with no proxy member
        const auto types = credentialTypes();
        REQUIRE(types.isMember("qdrant"));
        const auto &qdrant = types["qdrant"];
        CHECK(qdrant["type"] == "qdrant");
        CHECK(qdrant["label"].isString());
        CHECK(qdrant["properties"].isArray());
        for (const auto *gone : {"origin", "auth", "allow", "deny", "tls",
                                 "clientBase", "usage", "protocol", "tiers"})
            CHECK_FALSE(qdrant.isMember(gone));
    }

    SECTION(
        "a node's own form: specifiers with base, the label from the node's "
        "title") {
        const auto root = writeFixture(
            "credential-forms-own",
            {{"fx_own/services.json",
              formNode("fxownnode", "Fx Own",
                       R"js({ "type": "fxown", "properties": ["fxf.url",
                           { "base": "fxf.key", "secret": true, "trim": false }] })js")}});
        loadFixture(root);
        const auto types = credentialTypes();
        REQUIRE(types.isMember("fxown"));
        const auto &own = types["fxown"];
        CHECK(own["label"] == "Fx Own");
        REQUIRE(own["properties"].size() == 2u);
        CHECK(own["properties"][0]["path"] == "url");
        CHECK(own["properties"][0]["required"] == true);
        CHECK(own["properties"][1]["path"] == "key");
        CHECK(own["properties"][1]["secret"] == true);
        CHECK(own["properties"][1]["trim"] == false);
        CHECK_FALSE(own.isMember("origin"));
    }

    SECTION("two nodes declaring the same form of one type register it once, and each node's schema carries it") {
        const auto form = R"js({ "type": "fxsame", "label": "Fx Same", "description": "Shared.",
            "properties": ["fxf.url", { "base": "fxf.key", "secret": true }] })js";
        const auto root = writeFixture(
            "credential-forms-same",
            {{"fx_a/services.json", formNode("fxsamea", "Fx A", form)},
             {"fx_b/services.json", formNode("fxsameb", "Fx B", form)}});
        loadFixture(root);
        const auto same = credentialTypes()["fxsame"];
        CHECK(same["label"] == "Fx Same");
        CHECK(same["description"] == "Shared.");
        REQUIRE(same["properties"].size() == 2u);
        for (const auto *service : {"fxsamea", "fxsameb"}) {
            INFO(service);
            auto def = IServices::getServiceDefinition((Text) service);
            REQUIRE(def);
            auto carried = (*def)->serviceSchema["credentials"];
            carried.removeMember("scopes");
            CHECK(carried == same);
        }
    }

    SECTION("two nodes' forms of one type that differ in any way are refused, naming both and how, and nothing registers") {
        // Nothing is merged: a field one form has and the other lacks, the
        // same fields in another order, another label, another description,
        // a credential mode defined another way
        struct Case {
            const char *name;
            const char *a;
            const char *b;
            const char *how;
            // For a field one form lacks: the folder of the node that has it, named after "is only in"
            const char *holder;
        };
        const std::vector<Case> cases{
            {"field-one-only", R"js({ "type": "fxdiff", "label": "L", "properties": ["fxf.url", "fxf.key"] })js",
             R"js({ "type": "fxdiff", "label": "L", "properties": ["fxf.url", "fxf.region"] })js",
             "the field \"key\" is only in ", "fx_da"},
            {"field-added", R"js({ "type": "fxdiff", "label": "L", "properties": ["fxf.url"] })js",
             R"js({ "type": "fxdiff", "label": "L", "properties": ["fxf.url", "fxf.key"] })js",
             "the field \"key\" is only in ", "fx_db"},
            {"order", R"js({ "type": "fxdiff", "label": "L", "properties": ["fxf.url", "fxf.key"] })js",
             R"js({ "type": "fxdiff", "label": "L", "properties": ["fxf.key", "fxf.url"] })js",
             "its fields are listed in another order", nullptr},
            {"label", R"js({ "type": "fxdiff", "label": "L", "properties": ["fxf.url"] })js",
             R"js({ "type": "fxdiff", "label": "M", "properties": ["fxf.url"] })js", "its label differs", nullptr},
            // No label written: each takes its node's title, and the titles differ
            {"label-from-title", R"js({ "type": "fxdiff", "properties": ["fxf.url"] })js",
             R"js({ "type": "fxdiff", "properties": ["fxf.url"] })js", "its label differs", nullptr},
            {"description", R"js({ "type": "fxdiff", "label": "L", "description": "D", "properties": ["fxf.url"] })js",
             R"js({ "type": "fxdiff", "label": "L", "properties": ["fxf.url"] })js", "its description differs", nullptr},
            // A credential mode holding another field: the selector is defined differently
            {"mode-field",
             R"js({ "type": "fxdiff", "label": "L", "properties": [{ "name": "credentialMode", "type": "string",
                 "title": "Sign in with", "default": "token", "enum": {
                     "token": { "title": "Token", "properties": ["fxf.key"] },
                     "place": { "title": "Place", "properties": ["fxf.region"] } } }] })js",
             R"js({ "type": "fxdiff", "label": "L", "properties": [{ "name": "credentialMode", "type": "string",
                 "title": "Sign in with", "default": "token", "enum": {
                     "token": { "title": "Token", "properties": ["fxf.key"] },
                     "place": { "title": "Place", "properties": ["fxf.url"] } } }] })js",
             "it defines the field \"credentialMode\" differently", nullptr},
            // A credential mode with another title: the selector is defined differently
            {"mode-title",
             R"js({ "type": "fxdiff", "label": "L", "properties": [{ "name": "credentialMode", "type": "string",
                 "title": "Sign in with", "default": "token", "enum": {
                     "token": { "title": "Token", "properties": ["fxf.key"] },
                     "place": { "title": "Place", "properties": ["fxf.region"] } } }] })js",
             R"js({ "type": "fxdiff", "label": "L", "properties": [{ "name": "credentialMode", "type": "string",
                 "title": "Sign in with", "default": "token", "enum": {
                     "token": { "title": "Token", "properties": ["fxf.key"] },
                     "place": { "title": "Region", "properties": ["fxf.region"] } } }] })js",
             "it defines the field \"credentialMode\" differently", nullptr}};
        for (const auto &one : cases) {
            INFO(one.name);
            const auto root = writeFixture(
                _ts("credential-forms-differ-", one.name).c_str(),
                {{"fx_da/services.json", formNode("fxdiffa", "Fx DA", one.a)},
                 {"fx_db/services.json", formNode("fxdiffb", "Fx DB", one.b)}});
            const auto ccode = IServices::loadServices(root, (Text) "*");
            REQUIRE_ERROR(ccode, Ec::InvalidParam, "The credential type fxdiff is declared one way in");
            CHECK(refusal(ccode).contains(one.how));
            if (one.holder) {
                // The node named after "is only in" is the one that has the field, not the other
                const auto text = refusal(ccode);
                const auto at = text.find(one.how);
                REQUIRE(at != Text::npos);
                // Up to the closing parenthesis: the holder's path alone
                const Text named{text.substr(at + std::strlen(one.how), text.find(')', at) - at - std::strlen(one.how))};
                CHECK(named.contains(one.holder));
                CHECK_FALSE(named.contains(Text{one.holder} == "fx_da" ? "fx_db" : "fx_da"));
            }
            CHECK(refusal(ccode).contains("fx_da"));
            CHECK(refusal(ccode).contains("fx_db"));
            CHECK(refusal(ccode).contains("every node of a type declares the same form"));
            CHECK_FALSE(IServices::getServiceDefinition((Text) "fxdiffa"));
            CHECK_FALSE(credentialTypes().isMember("fxdiff"));
        }
    }

    SECTION(
        "a field two forms define differently is refused, naming both, and "
        "nothing registers") {
        const auto root = writeFixture(
            "credential-forms-conflict",
            {{"fx_a/services.json",
              formNode("fxconfa", "Fx A",
                       R"js({ "type": "fxconflict", "properties": ["fxf.url"] })js")},
             {"fx_b/services.json",
              formNode("fxconfb", "Fx B",
                       R"js({ "type": "fxconflict",
                           "properties": [{ "base": "fxf.url", "title": "Address" }] })js")}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE_ERROR(ccode, Ec::InvalidParam,
                      "The credential type fxconflict is declared one way in");
        CHECK(refusal(ccode).contains("it defines the field \"url\" differently"));
        CHECK(refusal(ccode).contains("fx_a"));
        CHECK(refusal(ccode).contains("fx_b"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxconfa"));
        CHECK_FALSE(credentialTypes().isMember("fxconflict"));
    }

    SECTION("two forms whose credential mode lists the same fields in another order are refused") {
        // A mode's fields are part of how the selector is defined, compared in order
        const auto root = writeFixture(
            "credential-forms-mode-order",
            {{"fx_a/services.json",
              formNode("fxmodeordera", "Fx A",
                       R"js({ "type": "fxmodeorder", "label": "Fx Mode Order", "properties": ["fxf.url",
                           { "name": "credentialMode", "type": "string", "title": "Sign in with", "default": "pair",
                             "enum": { "pair": { "title": "Key pair", "properties": ["fxf.key", "fxf.region"] },
                                       "open": { "title": "Open", "properties": [] } } }] })js")},
             {"fx_b/services.json",
              formNode("fxmodeorderb", "Fx B",
                       R"js({ "type": "fxmodeorder", "label": "Fx Mode Order", "properties": ["fxf.url",
                           { "name": "credentialMode", "type": "string", "title": "Sign in with", "default": "pair",
                             "enum": { "pair": { "title": "Key pair", "properties": ["fxf.region", "fxf.key"] },
                                       "open": { "title": "Open", "properties": [] } } }] })js")}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "The credential type fxmodeorder is declared one way in");
        CHECK(refusal(ccode).contains("it defines the field \"credentialMode\" differently"));
        CHECK_FALSE(credentialTypes().isMember("fxmodeorder"));
    }

    SECTION("a form's own rules") {
        struct Case {
            const char *name;
            const char *block;
            const char *refused;
        };
        const std::vector<Case> cases{
            {"proxy-member",
             R"js({ "type": "fxbad", "properties": ["fxf.url"], "origin": "$url" })js",
             "has the unknown member \"origin\""},
            {"no-properties", R"js({ "type": "fxbad", "label": "Bad" })js",
             "has no \"properties\""},
            {"label-not-text",
             R"js({ "type": "fxbad", "label": 5, "properties": ["fxf.url"] })js",
             "has a \"label\" that is not non-empty text"},
            // "oneOf" is gone: a connection that logs in more than one way states it in its credentialMode
            {"oneof-unknown-member",
             R"js({ "type": "fxbad", "properties": ["fxf.key", "fxf.region"],
                  "oneOf": [["key"], ["region"]] })js",
             "has the unknown member \"oneOf\""},
            // A mode names its fields as any list does: one no definition names is refused
            {"mode-unknown-field",
             R"js({ "type": "fxbad", "properties": [{ "name": "credentialMode", "type": "string", "title": "Mode",
                  "default": "a", "enum": { "a": { "title": "A", "properties": ["fxf.key"] },
                                            "b": { "title": "B", "properties": ["fxf.nosuch"] } } }] })js",
             "Field name fxf.nosuch was not found in"},
            // Only the selector named credentialMode holds fields in its branches
            {"other-selector",
             R"js({ "type": "fxbad", "properties": ["fxf.url", { "name": "auth", "type": "string", "title": "Auth",
                  "default": "a", "enum": { "a": { "title": "A", "properties": ["fxf.key"] },
                                            "b": { "title": "B", "properties": ["fxf.region"] } } }] })js",
             "has the selector auth, whose branches hold fields: only the selector named credentialMode holds fields"},
            // A field named credentialMode is the selector of the type's modes, never a plain field or a plain list
            {"mode-not-a-selector",
             R"js({ "type": "fxbad", "properties": ["fxf.url",
                  { "name": "credentialMode", "type": "string", "title": "Mode" }] })js",
             "has a credentialMode field that is not a selector: its values are the type's credential modes, each "
             "with its fields"},
            {"mode-plain-enum",
             R"js({ "type": "fxbad", "properties": ["fxf.url", { "name": "credentialMode", "type": "string",
                  "title": "Mode", "default": "a", "enum": [["a", "A"], ["b", "B"]] }] })js",
             "has a credentialMode field that is not a selector"},
            // No group, at the top level or in a mode, and no field-holding selector in a mode
            {"group",
             R"js({ "type": "fxbad", "properties": ["fxf.url",
                  { "name": "login", "properties": ["fxf.key", "fxf.region"] }] })js",
             "has the group login among its fields: a form holds no group"},
            {"group-in-mode",
             R"js({ "type": "fxbad", "properties": ["fxf.url", { "name": "credentialMode", "type": "string",
                  "title": "Mode", "default": "a", "enum": {
                      "a": { "title": "A", "properties": [{ "name": "login", "properties": ["fxf.key"] }] },
                      "b": { "title": "B", "properties": ["fxf.region"] } } }] })js",
             "has the field login in its credential mode a, which is a group or a selector holding fields: a mode "
             "holds plain fields only"},
            {"selector-in-mode",
             R"js({ "type": "fxbad", "properties": ["fxf.url", { "name": "credentialMode", "type": "string",
                  "title": "Mode", "default": "a", "enum": {
                      "a": { "title": "A", "properties": [{ "name": "zone", "type": "string", "title": "Zone",
                          "default": "x", "enum": { "x": { "title": "X", "properties": ["fxf.key"] },
                                                    "y": { "title": "Y", "properties": ["fxf.region"] } } }] },
                      "b": { "title": "B", "properties": ["fxf.region"] } } }] })js",
             "has the field zone in its credential mode a, which is a group or a selector holding fields: a mode "
             "holds plain fields only"},
            // The node reads a mode's field and a shared one by their short names: no two share one
            {"mode-field-shares-a-name",
             R"js({ "type": "fxbad", "properties": ["fxf.url", "fxf.key", { "name": "credentialMode", "type": "string",
                  "title": "Mode", "default": "a", "enum": { "a": { "title": "A", "properties": ["fxf.key"] },
                                                             "b": { "title": "B", "properties": ["fxf.region"] } } }] })js",
             "has the field key in its credential mode a and among the fields every mode shares: a node reads each "
             "by its short name"},
            {"scopes-not-a-list",
             R"js({ "type": "fxbad", "properties": [{ "name": "scopes", "type": "string", "title": "S" }] })js",
             "has a \"scopes\" field that is not a list of names"}};
        for (const auto &one : cases) {
            INFO(one.name);
            const auto root = writeFixture(
                _ts("credential-forms-rule-", one.name).c_str(),
                {{"fx_bad/services.json", formNode("fxbadnode", "Fx Bad", one.block)}});
            const auto ccode = IServices::loadServices(root, (Text) "*");
            REQUIRE(ccode);
            CHECK(refusal(ccode).contains(one.refused));
            CHECK_FALSE(IServices::getServiceDefinition((Text) "fxbadnode"));
        }
    }

    SECTION("a node's local definition is laid over the global one, not in place of it") {
        // The node overrides only fxg.host's title: the global type and required flag stay
        const auto root = writeFixture(
            "credential-forms-overlay",
            {{"core/services.fields.json",
              R"js({ "propertyDefinitions": {
                   "fxg.host": { "type": "string", "title": "Host", "required": true } } })js"},
             {"fx_o/services.json",
              R"js({ "protocol": "fxoverlay://", "title": "Fx Overlay", "properties": [],
                   "propertyDefinitions": { "fxg.host": { "title": "Server" } },
                   "credentials": { "type": "fxoverlay", "properties": ["fxg.host"] } })js"}});
        loadFixture(root);
        const auto types = credentialTypes();
        const auto &host = types["fxoverlay"]["properties"][0];
        CHECK(host["title"] == "Server");
        CHECK(host["type"] == "string");
        CHECK(host["required"] == true);
    }

    SECTION("two forms that differ only in a field's secret flag are refused, naming both") {
        const auto root = writeFixture(
            "credential-forms-secret-conflict",
            {{"fx_sa/services.json",
              formNode("fxsca", "Fx A",
                       R"js({ "type": "fxsecretconflict", "properties": ["fxf.url", "fxf.key"] })js")},
             {"fx_sb/services.json",
              formNode("fxscb", "Fx B",
                       R"js({ "type": "fxsecretconflict",
                           "properties": ["fxf.url", { "base": "fxf.key", "secret": true }] })js")}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE(ccode);
        CHECK(refusal(ccode).contains("fxsecretconflict"));
        CHECK(refusal(ccode).contains("fx_sa"));
        CHECK(refusal(ccode).contains("fx_sb"));
        CHECK_FALSE(credentialTypes().isMember("fxsecretconflict"));
    }

    SECTION("a form entry that is neither a field name nor an object fails the load, naming the node") {
        // A number in the list: a refusal, never a throw out of loadServices
        const auto root = writeFixture(
            "credential-forms-number",
            {{"fx_n/services.json",
              formNode("fxnumber", "Fx N", R"js({ "type": "fxnumber", "properties": [5] })js")}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        // Refused as the file is parsed, naming the node by its protocol
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "The credentials block of fxnumber://");
        CHECK(refusal(ccode).contains("neither a field name nor an object"));
    }

    SECTION("a selector branch that is not an object fails the load, never throws") {
        // A label or a number where a branch's object belongs: isMember would throw on it
        for (const auto *branch : {R"js("Label")js", "5"}) {
            const auto root = writeFixture(
                "credential-forms-branch",
                {{"fx_br/services.json",
                  formNode("fxbranch", "Fx Br",
                           _ts(R"js({ "type": "fxbranch", "properties": [{ "base": "fxf.region", "enum": { "a": )js",
                               branch, " } }] }")
                               .c_str())}});
            const auto ccode = IServices::loadServices(root, (Text) "*");
            REQUIRE(ccode);
            CHECK(refusal(ccode).contains("The selector branch a is not an object"));
            CHECK_FALSE(credentialTypes().isMember("fxbranch"));
        }
    }

    SECTION("two forms that differ in one mode field's required flag are refused: a field one requires in its mode") {
        const auto root = writeFixture(
            "credential-forms-mode-required",
            {{"fx_a/services.json",
              formNode("fxmra", "Fx A",
                       R"js({ "type": "fxmoderequired", "properties": [{ "name": "credentialMode", "type": "string",
                           "title": "Sign in with", "default": "token", "enum": {
                               "token": { "title": "Token", "properties": ["fxf.key"] },
                               "place": { "title": "Place", "properties": ["fxf.region"] } } }] })js")},
             {"fx_b/services.json",
              formNode("fxmrb", "Fx B",
                       R"js({ "type": "fxmoderequired", "properties": [{ "name": "credentialMode", "type": "string",
                           "title": "Sign in with", "default": "token", "enum": {
                               "token": { "title": "Token", "properties": ["fxf.key"] },
                               "place": { "title": "Place",
                                          "properties": [{ "base": "fxf.region", "required": true }] } } }] })js")}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE(ccode);
        // The place mode's region differs between the two forms: refused
        CHECK(refusal(ccode).contains("fxmoderequired"));
        CHECK(refusal(ccode).contains("it defines the field \"credentialMode\" differently"));
        CHECK(refusal(ccode).contains("fx_a"));
        CHECK(refusal(ccode).contains("fx_b"));
        CHECK_FALSE(credentialTypes().isMember("fxmoderequired"));
    }

    SECTION("a form's credentialMode selector loads: each mode's own fields at <mode>.<name>, a field every mode lists at its name") {
        // The url every mode shares beside the selector; the token mode's
        // key and the pair mode's two keys are each the mode's own; the
        // region both list identically is hoisted, and taken
        const auto root = writeFixture(
            "credential-forms-modes",
            {{"fx_md/services.json",
              formNode("fxmodesnode", "Fx Modes",
                       R"js({ "type": "fxmodes", "label": "Fx Modes", "properties": ["fxf.url",
                           { "name": "credentialMode", "type": "string", "title": "Sign in with", "default": "token",
                             "enum": {
                                 "token": { "title": "Token",
                                            "properties": [{ "base": "fxf.key", "secret": true }, "fxf.region"] },
                                 "pair": { "title": "Key pair",
                                           "properties": [{ "base": "fxf.key", "name": "keyId" },
                                                          { "base": "fxf.key", "name": "privateKey", "secret": true },
                                                          "fxf.region"] } } }] })js")}});
        loadFixture(root);
        const auto types = credentialTypes();
        REQUIRE(types.isMember("fxmodes"));
        const auto &formFields = types["fxmodes"]["properties"];
        REQUIRE(formFields.size() == 2u);
        CHECK(formFields[0]["path"] == "url");

        // The selector, with each mode's fields under it
        const auto &modeSelector = formFields[1];
        CHECK(modeSelector["name"] == "credentialMode");
        CHECK(modeSelector["path"] == "credentialMode");
        REQUIRE(modeSelector["enum"].isObject());
        const auto &tokenFields = modeSelector["enum"]["token"]["properties"];
        REQUIRE(tokenFields.size() == 2u);
        CHECK(tokenFields[0]["path"] == "token.key");
        CHECK(tokenFields[0]["secret"] == true);
        CHECK(tokenFields[1]["path"] == "region");
        const auto &pairFields = modeSelector["enum"]["pair"]["properties"];
        REQUIRE(pairFields.size() == 3u);
        CHECK(pairFields[0]["path"] == "pair.keyId");
        CHECK(pairFields[1]["path"] == "pair.privateKey");
        CHECK(pairFields[1]["secret"] == true);
        CHECK(pairFields[2]["path"] == "region");
    }

    SECTION("two nodes of one type that declare the identical form and take different credential modes both load") {
        // credentialModes is the node's own member, never part of the form
        const auto root = writeFixture(
            "credential-forms-mode-subsets",
            {{"fx_mta/services.json",
              formNode("fxmodetakea", "Fx Take",
                       R"js({ "type": "fxmodetake", "label": "Fx Take", "credentialModes": ["token"],
                           "properties": ["fxf.url", { "name": "credentialMode", "type": "string",
                               "title": "Sign in with", "default": "token", "enum": {
                                   "token": { "title": "Token", "properties": ["fxf.key"] },
                                   "place": { "title": "Place", "properties": ["fxf.region"] } } }] })js")},
             {"fx_mtb/services.json",
              formNode("fxmodetakeb", "Fx Take B",
                       R"js({ "type": "fxmodetake", "label": "Fx Take", "credentialModes": ["place", "token"],
                           "properties": ["fxf.url", { "name": "credentialMode", "type": "string",
                               "title": "Sign in with", "default": "token", "enum": {
                                   "token": { "title": "Token", "properties": ["fxf.key"] },
                                   "place": { "title": "Place", "properties": ["fxf.region"] } } }] })js")}});
        loadFixture(root);
        CHECK(IServices::getServiceDefinition((Text) "fxmodetakea"));
        CHECK(IServices::getServiceDefinition((Text) "fxmodetakeb"));
        const auto types = credentialTypes();
        REQUIRE(types.isMember("fxmodetake"));
        REQUIRE(types["fxmodetake"]["properties"].size() == 2u);
        CHECK(types["fxmodetake"]["properties"][1]["path"] == "credentialMode");
    }

    SECTION("a leftover shared types file is ignored, whatever it holds, and the types are the nodes' own") {
        // An install upgraded in place may keep the file that held the shared
        // types; it holds an entry no form takes, and a type a node declares
        const auto root = writeFixture(
            "credential-forms-leftover",
            {{"core/services.credentials.json",
              R"js({ "propertyDefinitions": {
                    "fxs.apikey": { "type": "string", "title": "API key", "secret": true } },
                  "credentials": {
                    "fxtext": "not an object",
                    "fxleftonly": { "label": "Left", "properties": ["fxs.apikey"],
                        "regions": [{ "id": "one", "label": "One" }] },
                    "fxleftnode": { "label": "Old", "properties": ["fxs.apikey"] } } })js"},
             {"fx_left/services.json",
              formNode("fxleftn", "Fx Left Node", R"js({ "type": "fxleftnode", "properties": ["fxf.url"] })js")}});
        loadFixture(root);
        const auto types = credentialTypes();
        CHECK_FALSE(types.isMember("fxtext"));
        CHECK_FALSE(types.isMember("fxleftonly"));
        REQUIRE(types.isMember("fxleftnode"));
        CHECK(types["fxleftnode"]["label"] == "Fx Left Node");
        REQUIRE(types["fxleftnode"]["properties"].size() == 1u);
        CHECK(types["fxleftnode"]["properties"][0]["path"] == "url");
    }

    SECTION(
        "the walk: a node referencing a type no node declares is refused "
        "before anything registers") {
        const auto root = writeFixture(
            "credential-forms-dangling",
            {{"fx_a/services.json",
              formNode("fxrefa", "Fx A",
                       R"js({ "type": "fxdeclared", "properties": ["fxf.url"] })js")},
             {"fx_b/services.json",
              R"js({ "protocol": "fxrefb://", "properties": [],
                   "credentials": { "type": "fxnone" } })js"}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE_ERROR(ccode, Ec::InvalidParam,
                      "references the type fxnone which no node declares");
        CHECK(refusal(ccode).contains("fx_b"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxrefa"));
        CHECK_FALSE(credentialTypes().isMember("fxdeclared"));
    }

    SECTION("the walk: an unknown member of a property definition file") {
        const auto root = writeFixture(
            "credential-types-unknown",
            {{"core/services.extra.json",
              R"js({ "propertyDefinitions": {}, "bogus": {} })js"}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE_ERROR(ccode, Ec::InvalidJson, "Unknown member bogus");
        CHECK(refusal(ccode).contains("services.extra.json"));
    }

    SECTION("the walk: a property definition file declares no credential types") {
        const auto root = writeFixture(
            "credential-types-other-file",
            {{"extra/services.mine.json",
              R"js({ "credentials": { "fxelse": { "label": "Else",
                   "properties": ["credential.apikey"] } } })js"}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE_ERROR(ccode, Ec::InvalidJson, "Unknown member credentials");
        CHECK_FALSE(credentialTypes().isMember("fxelse"));
    }

    SECTION("a call's custom service may declare a new type, for the call alone") {
        auto own = customNode("custom_form_own");
        own["propertyDefinitions"] = R"({
            "cf.url": { "type": "string", "title": "Server" } })"_json;
        own["credentials"] = R"({ "type": "fxcustomform", "properties": ["cf.url"] })"_json;
        {
            auto scope = IServices::withCustomServices(customList({own}));
            REQUIRE_NO_ERROR(scope);
            const auto types = credentialTypes();
            REQUIRE(types.isMember("fxcustomform"));
            CHECK(types["fxcustomform"]["label"] == "custom_form_own");
            CHECK(types["fxcustomform"]["properties"][0]["path"] == "url");
        }
        CHECK_FALSE(credentialTypes().isMember("fxcustomform"));
    }

    // A production install walks only the nodes it carries (the C++ ones);
    // every node of its build's index reaches the engine as a call's custom
    // service. A type must resolve the same either way: the forms below are
    // compared whole, once the type's name is set alike
    const auto renamed = [](json::Value type, const char *name) {
        type["type"] = name;
        return type;
    };

    SECTION("a call's custom services settle a type exactly as a walk of the same nodes does") {
        const auto a = R"js({ "type": "%s", "label": "Fx Cmp", "description": "Shared.",
            "properties": ["fxf.url", { "base": "fxf.key", "secret": true }] })js";
        const auto b = R"js({ "type": "%s", "label": "Fx Cmp", "properties": ["fxf.url", "fxf.region"] })js";
        const auto block = [](const char *form, const char *type) {
            return typedForm(form, type);
        };
        const auto root = writeFixture(
            "credential-forms-walked",
            {{"fx_wa/services.json", formNode("fxcmpa", "Fx Cmp", block(a, "fxwalked").c_str())},
             {"fx_wb/services.json", formNode("fxcmpb", "Fx Cmp B", block(a, "fxwalked").c_str())}});
        loadFixture(root);
        const auto walked = credentialTypes()["fxwalked"];
        REQUIRE(walked["properties"].size() == 2u);

        {
            auto first = customForm("fxcalla", "Fx Cmp", block(a, "fxcalled").c_str());
            auto second = customForm("fxcallb", "Fx Cmp B", block(a, "fxcalled").c_str());
            auto scope = IServices::withCustomServices(customList({second, first}));
            REQUIRE_NO_ERROR(scope);
            const auto called = credentialTypes()["fxcalled"];
            CHECK(renamed(called, "fxwalked") == walked);

            // Each service of the type carries the type as the call settled it
            for (const auto *service : {"fxcalla", "fxcallb"}) {
                INFO(service);
                auto def = IServices::getServiceDefinition((Text) service);
                REQUIRE(def);
                auto carried = (*def)->serviceSchema["credentials"];
                carried.removeMember("scopes");
                CHECK(carried == called);
            }
        }

        // Two forms that differ are refused by a call as a walk refuses them, in words alike
        const auto walkedApart = writeFixture(
            "credential-forms-walked-apart",
            {{"fx_wpa/services.json", formNode("fxapa", "Fx Cmp", block(a, "fxapart").c_str())},
             {"fx_wpb/services.json", formNode("fxapb", "Fx Cmp B", block(b, "fxapart").c_str())}});
        const auto walk = IServices::loadServices(walkedApart, (Text) "*");
        REQUIRE(walk);
        auto call = IServices::withCustomServices(
            customList({customForm("fxcalla", "Fx Cmp", block(a, "fxcalledapart").c_str()),
                        customForm("fxcallb", "Fx Cmp B", block(b, "fxcalledapart").c_str())}));
        REQUIRE_FALSE(call);
        for (const auto *how : {"the field \"key\" is only in ", "every node of a type declares the same form"}) {
            INFO(how);
            CHECK(refusal(walk).contains(how));
            CHECK(refusal(call.ccode()).contains(how));
        }
        CHECK_FALSE(credentialTypes().isMember("fxcalledapart"));
    }

    SECTION("a call's custom services keep the form the engine's own nodes declare for their type") {
        // Registered: a node the engine carries (an installed server's C++
        // node, or a folder of this release unpacked and walked)
        const auto key = R"js({ "type": "%s", "label": "Fx Mix", "properties": ["fxf.url", { "base": "fxf.key", "secret": true }] })js";
        const auto region = R"js({ "type": "%s", "label": "Fx Mix", "properties": ["fxf.url", "fxf.region"] })js";
        const auto carried = writeFixture(
            "credential-forms-mixed",
            {{"fx_mixb/services.json", formNode("fxmixb", "Fx Mix B", typedForm(key, "fxmixed").c_str())}});
        loadFixture(carried);
        const auto registered = credentialTypes()["fxmixed"];

        // A served node of the type with the same form, sorting first: the
        // type is the registered one, and so is every node's schema of it,
        // the registered node's included
        {
            auto scope = IServices::withCustomServices(
                customList({customForm("fxmixa", "Fx Mix A", typedForm(key, "fxmixed").c_str())}));
            REQUIRE_NO_ERROR(scope);
            CHECK(credentialTypes()["fxmixed"] == registered);
            for (const auto *service : {"fxmixa", "fxmixb"}) {
                INFO(service);
                auto def = IServices::getServiceDefinition((Text) service);
                REQUIRE(def);
                auto carriedForm = (*def)->serviceSchema["credentials"];
                carriedForm.removeMember("scopes");
                CHECK(carriedForm == registered);
            }
        }

        // One whose fields differ from the registered node's form is refused,
        // naming the field: whether it adds one or lacks one (a form that
        // only leaves a field out was taken before: one form per type now)
        auto added = IServices::withCustomServices(
            customList({customForm("fxmixa", "Fx Mix A", typedForm(region, "fxmixed").c_str())}));
        REQUIRE_FALSE(added);
        CHECK(refusal(added.ccode()).contains("the field \"key\" is only in "));
        CHECK(refusal(added.ccode()).contains("fxmixa"));
        CHECK(refusal(added.ccode()).contains("fx_mixb"));
        auto lacking = IServices::withCustomServices(customList({customForm(
            "fxmixa", "Fx Mix A", R"js({ "type": "fxmixed", "label": "Fx Mix", "properties": ["fxf.url"] })js")}));
        REQUIRE_FALSE(lacking);
        CHECK(refusal(lacking.ccode()).contains("the field \"key\" is only in "));

        // So is one with another label, or the same fields in another order
        auto relabelled = IServices::withCustomServices(customList({customForm(
            "fxmixa", "Fx Mix A",
            R"js({ "type": "fxmixed", "label": "Other", "properties": ["fxf.url", { "base": "fxf.key", "secret": true }] })js")}));
        REQUIRE_FALSE(relabelled);
        CHECK(refusal(relabelled.ccode()).contains("its label differs"));
        auto reordered = IServices::withCustomServices(customList({customForm(
            "fxmixa", "Fx Mix A",
            R"js({ "type": "fxmixed", "label": "Fx Mix", "properties": [{ "base": "fxf.key", "secret": true }, "fxf.url"] })js")}));
        REQUIRE_FALSE(reordered);
        CHECK(refusal(reordered.ccode()).contains("its fields are listed in another order"));

        // The registered type is as it was
        CHECK(credentialTypes()["fxmixed"] == registered);
    }

    SECTION("a call's form that differs from the registered one only in its description or a mode's title is refused; an equal call right after is taken") {
        const auto form = R"js({ "type": "fxdsc", "label": "Fx Dsc", "properties": ["fxf.url",
            { "name": "credentialMode", "type": "string", "title": "Sign in with", "default": "token", "enum": {
                "token": { "title": "Token", "properties": ["fxf.key"] },
                "place": { "title": "Place", "properties": ["fxf.region"] } } }] })js";
        const auto carried =
            writeFixture("credential-forms-dsc", {{"fx_dsc/services.json", formNode("fxdscreg", "Fx Dsc", form)}});
        loadFixture(carried);
        const auto registered = credentialTypes()["fxdsc"];

        // Only the description differs
        auto described = IServices::withCustomServices(customList({customForm(
            "fxdsccall", "Fx Dsc Call",
            R"js({ "type": "fxdsc", "label": "Fx Dsc", "description": "Another.", "properties": ["fxf.url",
                { "name": "credentialMode", "type": "string", "title": "Sign in with", "default": "token", "enum": {
                    "token": { "title": "Token", "properties": ["fxf.key"] },
                    "place": { "title": "Place", "properties": ["fxf.region"] } } }] })js")}));
        REQUIRE_FALSE(described);
        CHECK(refusal(described.ccode()).contains("its description differs"));

        // Only a mode's title differs
        auto retitled = IServices::withCustomServices(customList({customForm(
            "fxdsccall", "Fx Dsc Call",
            R"js({ "type": "fxdsc", "label": "Fx Dsc", "properties": ["fxf.url",
                { "name": "credentialMode", "type": "string", "title": "Sign in with", "default": "token", "enum": {
                    "token": { "title": "Token", "properties": ["fxf.key"] },
                    "place": { "title": "Region", "properties": ["fxf.region"] } } }] })js")}));
        REQUIRE_FALSE(retitled);
        CHECK(refusal(retitled.ccode()).contains("it defines the field \"credentialMode\" differently"));

        // A refused call leaves nothing behind: the equal form right after is taken, and the type is the registered one
        {
            auto equal = IServices::withCustomServices(customList({customForm("fxdsccall", "Fx Dsc Call", form)}));
            REQUIRE_NO_ERROR(equal);
            CHECK(credentialTypes()["fxdsc"] == registered);
        }
        CHECK(credentialTypes()["fxdsc"] == registered);
    }

    SECTION("a field two declarers define differently refuses the call, naming it") {
        const auto root = writeFixture(
            "credential-forms-conflict-call",
            {{"fx_ccr/services.json",
              formNode("fxccreg", "Fx CC", R"js({ "type": "fxccall", "properties": ["fxf.url",
                  { "base": "fxf.key", "secret": true }] })js")}});
        loadFixture(root);

        // With a registered declarer: the key is not secret here
        auto plain = IServices::withCustomServices(customList(
            {customForm("fxccplain", "Fx CC", R"js({ "type": "fxccall", "properties": ["fxf.url", "fxf.key"] })js")}));
        REQUIRE_FALSE(plain);
        CHECK(refusal(plain.ccode()).contains("defines the field \"key\""));

        // Between two of the call's own, for a type no node registered
        auto both = IServices::withCustomServices(customList(
            {customForm("fxccone", "Fx CC One",
                        R"js({ "type": "fxccnew", "properties": [{ "base": "fxf.key", "secret": true }] })js"),
             customForm("fxcctwo", "Fx CC Two", R"js({ "type": "fxccnew", "properties": ["fxf.key"] })js")}));
        REQUIRE_FALSE(both);
        CHECK(refusal(both.ccode()).contains("defines the field \"key\""));
        CHECK_FALSE(credentialTypes().isMember("fxccnew"));
    }

    SECTION("a call's types live only while its scope does, on one thread after another and on two threads at once") {
        const auto form = [](const char *service, const char *type) {
            return customForm(service, "Fx Life",
                              typedForm(R"js({ "type": "%s", "properties": ["fxf.url"] })js", type).c_str());
        };

        // One thread, one call after another
        {
            auto scope = IServices::withCustomServices(customList({form("fxlifea", "fxlifetypea")}));
            REQUIRE_NO_ERROR(scope);
            CHECK(credentialTypes().isMember("fxlifetypea"));
        }
        {
            auto scope = IServices::withCustomServices(customList({form("fxlifeb", "fxlifetypeb")}));
            REQUIRE_NO_ERROR(scope);
            CHECK(credentialTypes().isMember("fxlifetypeb"));
            CHECK_FALSE(credentialTypes().isMember("fxlifetypea"));
        }
        CHECK_FALSE(credentialTypes().isMember("fxlifetypeb"));

        // Two threads whose calls overlap: each sees its own type, never the other's
        std::atomic<int> opened{0}, checked{0};
        struct Seen {
            bool scoped = false, own = false, other = false, after = false;
        };
        const auto run = [&](const char *service, const char *type, const char *other, Seen &seen) {
            {
                auto scope = IServices::withCustomServices(customList({form(service, type)}));
                seen.scoped = static_cast<bool>(scope);
                ++opened;
                while (opened.load() < 2) std::this_thread::yield();
                auto types = IServices::getCredentialTypes();
                seen.own = types && (*types).isMember(type);
                seen.other = types && (*types).isMember(other);
                ++checked;
                while (checked.load() < 2) std::this_thread::yield();
            }
            auto types = IServices::getCredentialTypes();
            seen.after = types && (*types).isMember(type);
        };
        Seen x, y;
        std::thread one([&] { run("fxthreadx", "fxthreadtypex", "fxthreadtypey", x); });
        std::thread two([&] { run("fxthready", "fxthreadtypey", "fxthreadtypex", y); });
        one.join();
        two.join();
        for (const auto *seen : {&x, &y}) {
            CHECK(seen->scoped);
            CHECK(seen->own);
            CHECK_FALSE(seen->other);
            CHECK_FALSE(seen->after);
        }
    }

    SECTION("a load of named folders walks the core and those folders, and no other folder beside them") {
        const auto node = [](const char *protocol, const char *block) {
            return formNode(protocol, "Fx Named", block);
        };
        const auto secret = R"js({ "type": "fxnamed", "label": "Fx Named", "properties": ["fxf.url", { "base": "fxf.key", "secret": true }] })js";
        const auto root = writeFixture(
            "named-folders",
            {{"fx_mine/services.json", node("fxnamedmine", secret)},
             // Another run's folder: its key is not secret, which would refuse the walk were it read
             {"fx_other/services.json",
              node("fxnamedother", R"js({ "type": "fxnamed", "properties": ["fxf.url", "fxf.key"] })js")},
             // And one whose definition is not JSON at all
             {"fx_broken/services.json", "{ not json"}});

        // The folder named, one that is not there, and none of the others
        REQUIRE_NO_ERROR(IServices::loadNodeFolders(root, {(Text) "fx_mine", (Text) "fx_absent"}));
        buildLoadedSchemas();
        CHECK(IServices::getServiceDefinition((Text) "fxnamedmine"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxnamedother"));
        CHECK(credentialTypes()["fxnamed"]["properties"][1]["secret"] == true);

        // No folder named: nothing of the directory is read but its core
        const auto none = writeFixture(
            "named-folders-none",
            {{"fx_unnamed/services.json", node("fxnamedunnamed", secret)}});
        REQUIRE_NO_ERROR(IServices::loadNodeFolders(none, {}));
        buildLoadedSchemas();
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxnamedunnamed"));

        // A name is a folder name, never a path out of the directory
        for (const auto *name : {"../fx_mine", "a/b", "a\\b", "..", ".", ""}) {
            INFO(name);
            REQUIRE_ERROR(IServices::loadNodeFolders(root, {(Text)name}), Ec::InvalidParam,
                          "Not a node folder name");
        }
    }

    SECTION("a leftover shared types file is ignored by its name, even truncated or in an older format") {
        const char *leftovers[] = {R"js({ "credentials": { "x": )js", R"js({ "fields": { "x": {} } })js", ""};
        int at = 0;
        for (const auto *leftover : leftovers) {
            INFO(leftover);
            const auto node = _ts("fxleftover", at);
            const auto root = writeFixture(
                _ts("credential-forms-leftover-", at++).c_str(),
                {{"core/services.credentials.json", leftover},
                 {"fx_lo/services.json",
                  formNode(node.c_str(), "Fx Lo", R"js({ "type": "fxlotype", "properties": ["fxf.url"] })js")}});
            loadFixture(root);
            CHECK(IServices::getServiceDefinition((Text) node));
        }
    }

    SECTION("leftover retired 3.6 core files are ignored by name in loadServices and loadNodeFolders") {
        const char *retired[] = {"core/services.all.json",
                                 "core/services.common.remote.json"};
        const char *payloads[] = {R"js({ "fields": { "x": {} } })js",
                                  R"js({ truncated)js"};
        int at = 0;
        for (const auto *file : retired) {
            for (const auto *payload : payloads) {
                INFO(file);
                INFO(payload);
                const auto node = _ts("fxretired", at);
                const auto root = writeFixture(
                    _ts("retired-core-leftover-", at++).c_str(),
                    {{file, payload},
                     {"fx_ret/services.json",
                      formNode(node.c_str(), "Fx Ret",
                               R"js({ "type": "fxrettype", "properties": ["fxf.url"] })js")}});
                loadFixture(root);
                CHECK(IServices::getServiceDefinition((Text) node));
                REQUIRE_NO_ERROR(IServices::loadNodeFolders(root, {}));
            }
        }
    }

    SECTION("a property definition that is not an object is refused, naming it, never read") {
        // In a form, through a walk: the walk is refused, the engine does not stop
        const auto root = writeFixture(
            "credential-forms-not-object",
            {{"fx_no/services.json",
              R"js({ "protocol": "fxnotobject://", "title": "Fx No", "properties": [],
                   "propertyDefinitions": { "fxn.k": 5 },
                   "credentials": { "type": "fxnotobject", "properties": ["fxn.k"] } })js"}});
        REQUIRE_ERROR(IServices::loadServices(root, (Text) "*"), Ec::InvalidParam,
                      "The property definition fxn.k is not an object");
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxnotobject"));

        // In a service's own properties, by name and as a base
        for (const auto *properties : {R"js(["fxn.k"])js", R"js([{ "base": "fxn.k" }])js"}) {
            INFO(properties);
            for (const auto *definition : {R"js({ "fxn.k": 5 })js", R"js({ "fxn.k": "text" })js",
                                           R"js({ "fxn.k": [1] })js"}) {
                INFO(definition);
                REQUIRE_ERROR(resolveFixture(fixture(json::parse(definition).value(),
                                                     json::parse(properties).value())),
                              Ec::InvalidParam, "is not an object");
            }
        }
    }

    SECTION("one declarer of a type, walked or in a call, settles it as the full set does when their forms are the same") {
        // A task engine walks only the nodes placed so far: one declarer of a
        // type the server's call settles over all of them
        const auto form = R"js({ "type": "%s", "label": "Fx One", "properties": ["fxf.url", { "base": "fxf.key", "secret": true }] })js";
        const auto block = [&](const char *type) { return typedForm(form, type); };
        const auto one = writeFixture(
            "credential-forms-one",
            {{"fx_one/services.json", formNode("fxonea", "Fx One", block("fxone").c_str())}});
        loadFixture(one);
        const auto all = writeFixture(
            "credential-forms-all",
            {{"fx_alla/services.json", formNode("fxalla", "Fx One", block("fxall").c_str())},
             {"fx_allb/services.json", formNode("fxallb", "Fx One B", block("fxall").c_str())},
             {"fx_allc/services.json", formNode("fxallc", "Fx One C", block("fxall").c_str())}});
        loadFixture(all);
        const auto full = credentialTypes()["fxall"];
        CHECK(renamed(credentialTypes()["fxone"], "fxall") == full);

        auto scope = IServices::withCustomServices(
            customList({customForm("fxonecall", "Fx One", block("fxonetype").c_str())}));
        REQUIRE_NO_ERROR(scope);
        CHECK(renamed(credentialTypes()["fxonetype"], "fxall") == full);
    }

    SECTION("the server's own nodes still refuse the start: a conflict between them, or a form entry that is not text") {
        const auto conflict = writeFixture(
            "credential-forms-own-conflict",
            {{"fx_oca/services.json",
              formNode("fxownca", "Fx OCA", R"js({ "type": "fxownconf", "properties": [
                  { "base": "fxf.key", "secret": true }] })js")},
             {"fx_ocb/services.json",
              formNode("fxowncb", "Fx OCB", R"js({ "type": "fxownconf", "properties": ["fxf.key"] })js")}});
        REQUIRE_ERROR(IServices::loadServices(conflict, (Text) "*"), Ec::InvalidParam,
                      "defines the field \"key\"");
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxownca"));

        const auto entry = writeFixture(
            "credential-forms-own-entry",
            {{"fx_oe/services.json",
              formNode("fxownentry", "Fx OE", R"js({ "type": "fxownentry", "properties": [5] })js")}});
        const auto refused = IServices::loadServices(entry, (Text) "*");
        CHECK(static_cast<bool>(refused));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxownentry"));
    }
}

//-----------------------------------------------------------------------------
// Alias chains resolve; alias cycles are a load error naming the alias
//-----------------------------------------------------------------------------
//-----------------------------------------------------------------------------
// A node's "credentials" block names a type and carries the node's own
// members: the engine checks their shape, the server what they mean
// (ai.modules.task.task_credentials). "qdrant" is a type a node declares
//-----------------------------------------------------------------------------
namespace {
json::Value blockNode(const char *block) {
    auto node = fixture(R"({ "fx.collection": { "type": "string", "title": "Collection" } })"_json,
                        R"(["fx.collection"])"_json);
    node["credentials"] = json::parse(block).value();
    return node;
}
}  // namespace

TEST_CASE("store::Services::credentialBlocks") {
    // The blocks below reference qdrant, a type a node declares. Building a
    // schema does not load the nodes; reading the registry does, so this case
    // passes whether or not an earlier one has read it
    REQUIRE(credentialTypes().isMember("qdrant"));

    SECTION("a block names a type of 1 to 64 lowercase letters, digits or _") {
        for (const auto *block : {R"js({ "scopes": [] })js", R"js({ "type": "Qdrant" })js",
                                  R"js({ "type": 7 })js", R"js({ "type": "" })js"}) {
            INFO(block);
            REQUIRE_ERROR(resolveFixture(blockNode(block)), Ec::InvalidParam,
                          "names no \"type\" of 1 to 64 lowercase letters, digits or _");
        }
        REQUIRE_ERROR(resolveFixture(blockNode(R"js({ "type": "qdrant", "bogus": 1 })js")),
                      Ec::InvalidParam, "has the unknown member \"bogus\"");
        REQUIRE_ERROR(resolveFixture(blockNode(R"js({ "type": "fixture_none" })js")),
                      Ec::InvalidParam, "references the type fixture_none");
    }

    SECTION("a node's needs names what it needs of its database") {
        REQUIRE_NO_ERROR(resolveFixture(blockNode(R"js({ "type": "qdrant", "needs": ["pgvector"] })js")));
        for (const auto *block : {
                 R"js({ "type": "qdrant", "needs": "pgvector" })js",
                 R"js({ "type": "qdrant", "needs": ["postgis"] })js",
                 R"js({ "type": "qdrant", "needs": ["pgvector", "pgvector"] })js",
                 R"js({ "type": "qdrant", "needs": [7] })js",
             }) {
            INFO(block);
            REQUIRE_ERROR(resolveFixture(blockNode(block)), Ec::InvalidParam,
                          "has \"needs\" that are not a list of what the node needs of its "
                          "database, each once: pgvector");
        }
    }

    SECTION("a node's matches pairs a connection field with a config path") {
        REQUIRE_NO_ERROR(resolveFixture(
            blockNode(R"js({ "type": "qdrant", "matches": { "url": "parameters.url" } })js")));
        for (const auto *block : {
                 R"js({ "type": "qdrant", "matches": "url" })js",
                 R"js({ "type": "qdrant", "matches": {} })js",
                 R"js({ "type": "qdrant", "matches": { "url": "" } })js",
                 R"js({ "type": "qdrant", "matches": { "url": "   " } })js",
                 R"js({ "type": "qdrant", "matches": { "url": 7 } })js",
             }) {
            INFO(block);
            REQUIRE_ERROR(resolveFixture(blockNode(block)), Ec::InvalidParam, "has \"matches\"");
        }
    }

    SECTION("a node's when names the root settings its declaration applies for") {
        for (const auto *block : {
                 R"js({ "type": "qdrant", "when": { "collection": ["docs", "notes"] } })js",
                 R"js({ "type": "qdrant", "when": { "collection": [null] } })js",
                 R"js({ "type": "qdrant", "when": { "collection": ["docs", null] } })js",
             }) {
            INFO(block);
            REQUIRE_NO_ERROR(resolveFixture(blockNode(block)));
        }
        for (const auto *block : {
                 R"js({ "type": "qdrant", "when": "collection" })js",
                 R"js({ "type": "qdrant", "when": ["collection"] })js",
                 R"js({ "type": "qdrant", "when": {} })js",
             }) {
            INFO(block);
            REQUIRE_ERROR(resolveFixture(blockNode(block)), Ec::InvalidParam,
                          "has \"when\" that is not an object of root setting to values");
        }
        REQUIRE_ERROR(resolveFixture(blockNode(R"js({ "type": "qdrant", "when": { "": ["docs"] } })js")),
                      Ec::InvalidParam, "has \"when\" naming a setting with no name");
        for (const auto *block : {
                 R"js({ "type": "qdrant", "when": { "collection": "docs" } })js",
                 R"js({ "type": "qdrant", "when": { "collection": [] } })js",
                 R"js({ "type": "qdrant", "when": { "collection": [""] } })js",
                 R"js({ "type": "qdrant", "when": { "collection": [7] } })js",
                 R"js({ "type": "qdrant", "when": { "collection": ["docs", "docs"] } })js",
                 R"js({ "type": "qdrant", "when": { "collection": [null, null] } })js",
                 R"js({ "type": "qdrant", "when": { "collection": [false] } })js",
             }) {
            INFO(block);
            REQUIRE_ERROR(resolveFixture(blockNode(block)), Ec::InvalidParam,
                          "has \"when\" whose \"collection\" is not a list of values, each "
                          "non-empty text or null, and each once");
        }
    }

    SECTION("a when keyed by a setting named description survives the description pass") {
        // resolveDescriptions joins a "description" list into text: a when
        // keyed by a root setting of that name keeps its list of values
        auto node = blockNode(R"js({ "type": "qdrant", "when": { "description": ["a", "b"] } })js");
        node["propertyDefinitions"]["fx.description"] = R"({ "type": "string", "title": "Mode" })"_json;
        auto resolved = resolveFixture(node);
        REQUIRE_NO_ERROR(resolved);
        CHECK((*resolved)["credentials"].isObject());
        CHECK(node["credentials"]["when"]["description"] == R"(["a", "b"])"_json);
    }

    SECTION("a node's scopes are a list") {
        REQUIRE_ERROR(resolveFixture(blockNode(R"js({ "type": "qdrant", "scopes": "collection" })js")),
                      Ec::InvalidParam, "has \"scopes\" that are not a list");
    }

    SECTION("a node's credentialModes names the credential modes it takes, each once") {
        // Whether each is a mode of the type is the server's check: the
        // engine checks only the shape
        for (const auto *block : {
                 R"js({ "type": "qdrant", "credentialModes": ["apiKey"] })js",
                 R"js({ "type": "qdrant", "credentialModes": ["user", "serviceAccount"] })js",
             }) {
            INFO(block);
            REQUIRE_NO_ERROR(resolveFixture(blockNode(block)));
        }
        for (const auto *block : {
                 R"js({ "type": "qdrant", "credentialModes": [] })js",
                 R"js({ "type": "qdrant", "credentialModes": "apiKey" })js",
                 R"js({ "type": "qdrant", "credentialModes": { "apiKey": true } })js",
                 R"js({ "type": "qdrant", "credentialModes": [7] })js",
                 R"js({ "type": "qdrant", "credentialModes": ["apiKey", null] })js",
                 R"js({ "type": "qdrant", "credentialModes": [""] })js",
                 R"js({ "type": "qdrant", "credentialModes": ["apiKey", "apiKey"] })js",
             }) {
            INFO(block);
            REQUIRE_ERROR(resolveFixture(blockNode(block)), Ec::InvalidParam,
                          "has \"credentialModes\" that are not a list of credential mode names, each once");
        }
    }
}

//-----------------------------------------------------------------------------
// One services file per node type: the walk never lets a second file stand in
// for the first by walk order
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::oneFilePerType") {
    // A node with no connection, of the given protocol and title
    const auto plainNode = [](const char *protocol, const char *title) {
        return _ts(R"js({ "protocol": ")js", protocol, R"js(://", "title": ")js", title,
                   R"js(", "properties": [] })js");
    };

    SECTION("two files defining one type stop the load, naming both, and nothing registers") {
        const auto root = writeFixture("one-file-per-type-twice",
                                       {{"fx_first/services.json", plainNode("fxtwice", "Fx First")},
                                        {"fx_other/services.json", plainNode("fxtwiceother", "Fx Other")},
                                        {"fx_second/services.json", plainNode("fxtwice", "Fx Second")}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "The node type fxtwice is defined in");
        CHECK(refusal(ccode).contains("fx_first"));
        CHECK(refusal(ccode).contains("fx_second"));
        CHECK(refusal(ccode).contains("one services file defines each node type"));
        // A refused directory registers nothing: neither claimant, nor the type beside them
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxtwice"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxtwiceother"));
    }

    SECTION("a type is one type in any letter case") {
        const auto root = writeFixture("one-file-per-type-case",
                                       {{"fx_lower/services.json", plainNode("fxcased", "Fx Lower")},
                                        {"fx_upper/services.json", plainNode("FxCased", "Fx Upper")}});
        const auto ccode = IServices::loadServices(root, (Text) "*");
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "is defined in");
        CHECK(refusal(ccode).contains("fx_lower"));
        CHECK(refusal(ccode).contains("fx_upper"));
        CHECK_FALSE(IServices::getServiceDefinition((Text) "fxcased"));
    }

    SECTION("one file per type loads as before") {
        const auto root = writeFixture("one-file-per-type-once",
                                       {{"fx_a/services.json", plainNode("fxoncea", "Fx A")},
                                        {"fx_b/services.json", plainNode("fxonceb", "Fx B")}});
        loadFixture(root);
        CHECK(IServices::getServiceDefinition((Text) "fxoncea"));
        CHECK(IServices::getServiceDefinition((Text) "fxonceb"));
    }
}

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

    SECTION("leftover fields alongside properties is rejected") {
        const auto ccode = IServices::requireNewFormat(
            R"({ "protocol": "fx://", "properties": [], "fields": {} })"_json,
            path);
        REQUIRE_ERROR(ccode, Ec::InvalidJson,
                      "Old-format \"fields\" is not supported");
        REQUIRE(ccode.message().contains("propertyDefinitions"));
        REQUIRE(ccode.message().contains("services.json"));
    }

    SECTION("leftover shape alongside properties is rejected") {
        const auto ccode = IServices::requireNewFormat(
            R"({ "protocol": "fx://", "properties": [], "shape": [] })"_json,
            path);
        REQUIRE_ERROR(ccode, Ec::InvalidJson,
                      "Old-format \"shape\" is not supported");
        REQUIRE(ccode.message().contains("services.json"));
    }

    SECTION("leftover preconfig alongside properties is rejected") {
        const auto ccode = IServices::requireNewFormat(
            R"({ "protocol": "fx://", "properties": [], "preconfig": {} })"_json,
            path);
        REQUIRE_ERROR(ccode, Ec::InvalidJson,
                      "Old-format \"preconfig\" is not supported");
        REQUIRE(ccode.message().contains("services.json"));
    }

    SECTION("leftover fields alongside propertyDefinitions is rejected") {
        const auto ccode = IServices::requireNewFormat(
            R"({ "propertyDefinitions": {}, "fields": {} })"_json, path);
        REQUIRE_ERROR(ccode, Ec::InvalidJson,
                      "Old-format \"fields\" is not supported");
        REQUIRE(ccode.message().contains("propertyDefinitions"));
    }

    SECTION("preconfig enum reference is rejected during schema expansion") {
        json::Value defs = R"([{
            "title": "Preconfig Enum Node",
            "protocol": "precfg_enum://",
            "classType": ["text"],
            "capabilities": [],
            "register": "filter",
            "node": "python",
            "path": "nodes.precfg_enum",
            "prefix": "precfg_enum",
            "lanes": {"text": ["text"]},
            "propertyDefinitions": {
                "precfg_enum.profile": {
                    "type": "string",
                    "title": "Profile",
                    "enum": ["*>preconfig.profiles.*.title"]
                }
            },
            "properties": ["precfg_enum.profile"]
        }])"_json;
        auto scope = IServices::withCustomServices(defs);
        REQUIRE(!scope);
        REQUIRE_ERROR(scope.ccode(), Ec::InvalidJson,
                      "Old-format preconfig enum reference");
        REQUIRE(scope.ccode().message().contains("*>preconfig.profiles.*.title"));
    }
}

//-----------------------------------------------------------------------------
// The directory walk init() runs refuses an old-format definition file: the
// load fails and the error names the file, so a stale node cannot be loaded
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::oldFormatFailsLoad") {
    const auto root = test::testPath() / "services-old-format";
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

TEST_CASE("store::Services::retiredMultitenantCapability") {
    const auto root = test::testPath() / "services-retired-multitenant";
    const auto nodeDir = root / "mt_node";
    if (!file::exists(root)) REQUIRE_NO_ERROR(file::mkdir(root));
    if (!file::exists(nodeDir)) REQUIRE_NO_ERROR(file::mkdir(nodeDir));

    const auto definition = nodeDir / "services.json";
    REQUIRE_NO_ERROR(file::put(
        definition,
        R"({
            "title": "MT Node",
            "protocol": "mt_node://",
            "classType": ["text"],
            "capabilities": ["network", "multitenant"],
            "register": "filter",
            "node": "python",
            "path": "nodes.mt_node",
            "prefix": "mt_node",
            "lanes": {"text": ["text"]},
            "propertyDefinitions": {},
            "properties": []
        })"_tv));

    const auto ccode = IServices::loadServices(root, (Text) "*");
    REQUIRE_ERROR(ccode, Ec::InvalidParam,
                  "The \"multitenant\" capability is retired");
    REQUIRE(ccode.message().contains("share by shape"));
    REQUIRE(ccode.message().contains("mt_node"));
    REQUIRE(ccode.message().contains("services.json"));
    REQUIRE_FALSE(IServices::getServiceDefinition((Text) "mt_node"));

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
            "properties": ["custom_cred.url", "custom_cred.apikey"]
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
                wrap["x"] = std::move(nested);
                nested = std::move(wrap);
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
        REQUIRE((*def)->flaggedPaths.count("apikey"));
        CHECK((*def)->flaggedPaths.at("apikey") == PARAM_TYPE::SECURE);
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

        // The forms a call settles count toward the same budget: twelve
        // services each declaring a form of about 60 000 JSON values; their
        // schemas alone stay under the call's budget, the settlement's
        // expansions of their forms take it past
        json::Value forms = json::arrayValue;
        for (int copy = 0; copy < 12; copy++) {
            const auto name = _ts("custom_form_many", copy);
            auto def = customNode(name.c_str());
            auto &field = def["propertyDefinitions"][_ts(name, ".big")];
            field["type"] = "string";
            for (int value = 0; value < 1000; value++)
                field["enum"].append(_ts("v", value));
            json::Value block;
            block["type"] = _ts("fxformmany", copy);
            for (int ref = 0; ref < 60; ref++) {
                json::Value spec;
                spec["base"] = _ts(name, ".big");
                spec["name"] = _ts("c", ref);
                block["properties"].append(spec);
            }
            def["credentials"] = block;
            forms.append(def);
        }
        REQUIRE(IServices::withCustomServices(customList({forms[0]})));
        auto formsTogether = IServices::withCustomServices(forms);
        REQUIRE_FALSE(formsTogether);
        CHECK(std::string{formsTogether.ccode().message()}.find(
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
                python::pyjson::jsonToDict(customNode("custom_py"));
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

# VALIDATION NO LONGER MOVES A SECRET OUT OF A CONFIG. It used to lift a
# value the definition marks secret into an encrypted secureParameters block;
# nothing opens such a block any more, so nothing writes one either and the
# value is kept exactly as it was saved. The secret marking therefore changes
# nothing about what validate echoes back, which is the whole point of the
# removal being visible here: a definition that marks the field and one that
# does not now give the same answer
secret = dict(custom, propertyDefinitions={'custom_py.apikey': {'type': 'string', 'title': 'Key', 'secret': True}},
              properties=['custom_py.apikey'])
def pipeline():
    return {'pipeline': {'schema': 2, 'source': 'c1', 'version': 1, 'components': [
        {'id': 'c1', 'provider': 'custom_py', 'config': {'apikey': 's3cret-key'}}]}}
assert 's3cret-key' in json.dumps(rocketlib.validatePipeline(pipeline()))
validated = json.dumps(rocketlib.validatePipeline(pipeline(), custom=[secret]))
assert 's3cret-key' in validated, validated
assert 'secureParameters' not in validated, validated

# The component form too: the node has no factory here, so only the schema
# checks apply
def component():
    return {'component': {'id': 'c1', 'provider': 'custom_py', 'config': {'apikey': 's3cret-key'}}}
validated = rocketlib.validatePipeline(component(), custom=[secret])
assert 'errors' not in validated, validated
dumped = json.dumps(validated)
assert 's3cret-key' in dumped, dumped
assert 'secureParameters' not in dumped, dumped

# ILoader.getPipeStack has no rocketlib wrapper; it is reached through engLib directly

# The stack-only build EaaS runs at launch resolves the node the same way; the
# source is not built there, so the custom node is a filter behind one
source = {'pipeline': {'schema': 2, 'source': 's1', 'version': 1, 'components': [
    {'id': 's1', 'provider': 'rocketride.webhook', 'config': {}},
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

// A call's custom service with a credentials block (the JSON text given)
// over the fixture fields formNode's nodes define: fxf.url (required),
// fxf.key and fxf.region
json::Value customForm(const char *name, const char *title, const char *block) {
    auto def = customNode(name);
    def["title"] = title;
    def["propertyDefinitions"] = R"({
        "fxf.url": { "type": "string", "title": "URL", "required": true },
        "fxf.key": { "type": "string", "title": "Key" },
        "fxf.region": { "type": "string", "title": "Region" } })"_json;
    def["credentials"] = json::parse(block).value();
    return def;
}

// A credentials block's JSON text with its type's name put in for %s
Text typedForm(const char *form, const char *type) {
    Text text{form};
    const auto at = text.find("%s");
    if (at != Text::npos) text.replace(at, 2, Text{type});
    return text;
}

json::Value customList(std::initializer_list<json::Value> defs) {
    json::Value list = json::arrayValue;
    for (auto &def : defs) list.append(def);
    return list;
}

Text registeredType() {
    auto schemas = IServices::getServiceSchemas();
    REQUIRE_NO_ERROR(schemas);
    const auto names = (*schemas)["services"].getMemberNames();
    REQUIRE_FALSE(names.empty());
    return names.front();
}

//-----------------------------------------------------------------------------
// EVERY SECRET FIELD A SHIPPED NODE DECLARES AMONG ITS OWN SETTINGS.
//
// Nothing moves a declared secret out of a config: a secret setting is saved
// as it is, echoed by validate and written to the task file in plain text. So
// a node reads its secrets from its connection, and its own settings declare
// none.
//
// The case asserts that the registered secret paths are EXACTLY the ones
// listed, in both directions, and the list is empty: a node that declares a
// secret setting fails it.
//
// It walks the REGISTERED map (def->flaggedPaths, SECURE entries) rather
// than the service FILES, which matters: a walk of the files misses a secret
// declared in a differently-named file (services.sharepoint.json) and one
// inherited through a base definition (llm_bedrock's aws.*), and both are
// registered here all the same.
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::secretFieldsRemaining") {
    auto schemas = IServices::getServiceSchemas(true);
    REQUIRE_NO_ERROR(schemas);

    // getServiceSchemas answers an ENVELOPE: the service types are the members
    // of ["services"], never of the answer itself
    const auto &byType = (*schemas)["services"];
    REQUIRE(byType.isObject());

    // A registry that listed nothing would let every assertion below pass
    // while measuring nothing at all, so it must list a real number of
    // services: at least 36, well below what ships
    const auto types = byType.getMemberNames();
    INFO("services listed: " << types.size());
    REQUIRE(types.size() >= 36);

    std::vector<Text> found, unreadable;
    for (const auto &type : types) {
        auto def = IServices::getServiceDefinition(Text{type});
        if (!def) {
            // A listed service whose definition does not load would hide its
            // secret paths from this list entirely: a service that cannot be
            // read is not a service with no secrets
            unreadable.push_back(Text{type});
            continue;
        }
        for (const auto &[path, kind] : (*def)->flaggedPaths)
            if (kind == PARAM_TYPE::SECURE)
                found.push_back(_ts(Text{type}, " ", path));
    }
    std::sort(found.begin(), found.end());

    // The remaining list, readable off a run
    for (const auto &row : found) WARN(row);

    // Named rather than counted, so a failure says which
    for (const auto &type : unreadable)
        WARN(_ts("definition did not load: ", type));
    INFO("services whose definition did not load: " << unreadable.size());
    REQUIRE(unreadable.empty());

    // No shipped node declares a secret field among its own settings: a node
    // reads a secret from its connection. Each row is `<logical type> <registered
    // path>`, the spelling the engine registers; the list holds none
    const std::vector<Text> allowed = {};

    // The list is EXACT, not a ceiling: it fails in both directions, so it
    // cannot drift out of step with the nodes in either
    std::vector<Text> unlisted, stale;
    for (const auto &row : found)
        if (std::find(allowed.begin(), allowed.end(), row) == allowed.end())
            unlisted.push_back(row);
    for (const auto &row : allowed)
        if (std::find(found.begin(), found.end(), row) == found.end())
            stale.push_back(row);

    INFO("secret fields declared: " << found.size() << ", not on the list: "
                                    << unlisted.size() << ", listed but gone: "
                                    << stale.size());

    // A node declares a secret field this list does not name. Nothing moves a
    // declared secret out of a config: it is saved, echoed by validate and
    // written to the task file as it is. The secret belongs in the node's
    // connection instead
    CHECK(unlisted.empty());

    // A field on the list is not declared by any node: the list no longer
    // describes the nodes, and the row goes
    CHECK(stale.empty());
}

}  // namespace

//-----------------------------------------------------------------------------
// The installed nodes an engine scans (IServices::installedNodesRoot): the
// nodes folder beside the executable, in a packaged engine and in a dev
// build alike. A dev build no longer scans its source tree by itself: the
// node sources are the folder the engine is started with (--nodes=<folder>,
// app::nodesSourceDir), scanned first
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::installedNodesRoot") {
    const auto root = test::testPath() / "services-nodes-root";
    const auto execDir = root / "packaged" / "bin";
    const auto devExecDir = root / "server" / "dist" / "server";

    CHECK(IServices::installedNodesRoot(execDir) == execDir / "nodes");
    CHECK(IServices::installedNodesRoot(devExecDir) == devExecDir / "nodes");
}

//-----------------------------------------------------------------------------
// The scan of a second root adds to the registry and never replaces: a node
// type the first root registered keeps its definition (the node sources win
// over an installed copy), and a type only the second root holds is added
//-----------------------------------------------------------------------------
TEST_CASE("store::Services::loadServices keeps what is registered") {
    // The two roots, written the way the credential-form fixtures are
    const auto sources = writeFixture(
        "two-roots-sources",
        {{"fx_tworoots/services.json",
          R"js({ "title": "From the sources", "protocol": "fxtworoots://", "properties": [] })js"}});
    const auto installed = writeFixture(
        "two-roots-installed",
        {{"fx_tworoots/services.json",
          R"js({ "title": "Installed", "protocol": "fxtworoots://", "properties": [] })js"},
         {"fx_tworoots_only/services.json",
          R"js({ "title": "Only installed", "protocol": "fxtworootsonly://", "properties": [] })js"}});

    REQUIRE_NO_ERROR(IServices::loadServices(sources, (Text) "*"));
    REQUIRE_NO_ERROR(IServices::loadServices(installed, (Text) "*", true));
    // Registered here after the registry's schemas were built: build theirs
    // too, or a later case that reads every service finds two without params
    buildLoadedSchemas();

    auto kept = IServices::getServiceDefinition((Text) "fxtworoots");
    REQUIRE(kept);
    CHECK((*kept)->serviceDefinition["title"].asString() ==
          "From the sources");
    auto added = IServices::getServiceDefinition((Text) "fxtworootsonly");
    REQUIRE(added);
    CHECK((*added)->serviceDefinition["title"].asString() == "Only installed");
}

}  // namespace rocketride::store
