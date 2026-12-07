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
        "fixture_root_secret.targetLang": { "type": "string", "title": "Target language" }
    },
    "properties": ["fixture_root_secret.apikey", "fixture_root_secret.targetLang"]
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

//-----------------------------------------------------------------------------
// A component that validate reports and the encrypt cannot take leaves the
// components after it encrypted, whether their secrets came in plain text or
// sealed by an earlier validate: the response carries no plaintext secret
// (#3713)
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::malformedNeighbour") {
    auto scope = IServices::withCustomServices(BRANCH_SECRET_SERVICES);
    REQUIRE_NO_ERROR(scope);

    struct Case {
        const char *what;
        json::Value first;
        std::vector<Text> errors;
    };

    const std::vector<Case> cases = {
        {"a number", json::Value(5), {"Component must be an object"}},
        {"no provider",
         R"({"id": "c0", "config": {}})"_json,
         {"Component c0 'provider' must be a non-empty string",
          "Component c0 must have a 'type' or 'provider' specified"}},
        {"a provider that is an object",
         R"({"id": "c0", "provider": {}, "config": {}})"_json,
         {"Component c0 'provider' must be a non-empty string",
          "Component c0 must have a 'type' or 'provider' specified"}},
    };

    auto stored = validatePipelineOrComponent(SECURE_PIPELINE);
    REQUIRE_NO_ERROR(stored);
    const std::vector<std::pair<const char *, json::Value>> forms = {
        {"as sent", SECURE_PIPELINE}, {"as stored", *stored}};

    for (const auto &item : cases) {
        for (const auto &[form, pipeline] : forms) {
            INFO(item.what << ", " << form);
            json::Value root = pipeline;
            json::Value components(json::arrayValue);
            components.append(item.first);
            for (const auto &component : root["pipeline"]["components"])
                components.append(component);
            root["pipeline"]["components"] = components;

            auto response = validatePipelineOrComponent(root);
            REQUIRE_NO_ERROR(response);

            std::vector<Text> errors;
            for (const auto &error : (*response)["errors"])
                errors.push_back(error["message"].asString());
            REQUIRE(errors == item.errors);

            Text text = response->stringify();
            REQUIRE_FALSE(text.contains("k-cloud"));
            REQUIRE_FALSE(text.contains("k-unsel"));
            REQUIRE_FALSE(text.contains("k-root"));
        }
    }
}

//-----------------------------------------------------------------------------
// An empty secret holds nothing secret: the encrypt leaves it in the tree,
// unlisted. Listed, the server (which never decrypts) would read the setting
// as holding a value while the node reads it empty: a Slack pipe saved with
// "webhookUrl": "" read as webhook mode on the server and bot mode in the
// node. A pipe saved that way before is unlisted by its next save (the
// validate round trip), and a block the decrypt cannot open is kept
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::emptySecrets") {
    auto scope = IServices::withCustomServices(BRANCH_SECRET_SERVICES);
    REQUIRE_NO_ERROR(scope);
    REQUIRE_NO_ERROR(IServices::getServiceDefinition("fixture_root_secret"));

    const auto pipelineWith = [](const json::Value &config) {
        auto root = R"({"pipeline":{"version":1,"source":"root_1","components":[
            {"id":"root_1","provider":"fixture_root_secret","config":{}}]}})"_json;
        root["pipeline"]["components"][0]["config"] = config;
        return root;
    };

    SECTION("an empty, blank or null secret stays in the tree, unlisted") {
        for (const auto &empty :
             {json::Value(""), json::Value("  \t"), json::Value()}) {
            json::Value config(json::objectValue);
            config["apikey"] = empty;
            config["targetLang"] = "DE";
            PipelineConfig pipeline(pipelineWith(config));
            REQUIRE_NO_ERROR(pipeline.encrypt());
            const auto &stored = pipeline.components()[0]["config"];
            REQUIRE_FALSE(stored.isMember("secureParameters"));
            REQUIRE(stored.isMember("apikey"));
            REQUIRE(stored["apikey"] == empty);
        }
    }

    SECTION("a secret of Unicode whitespace only stays unlisted") {
        // The server reads a text as Python's str.strip() does: a no-break
        // space (U+00A0) or an ideographic space (U+3000) is whitespace
        for (const auto &blank :
             {json::Value("\xC2\xA0"), json::Value("\xE3\x80\x80"),
              json::Value(" \xC2\xA0\t\xE3\x80\x80")}) {
            json::Value config(json::objectValue);
            config["apikey"] = blank;
            config["targetLang"] = "DE";
            PipelineConfig pipeline(pipelineWith(config));
            REQUIRE_NO_ERROR(pipeline.encrypt());
            const auto &stored = pipeline.components()[0]["config"];
            REQUIRE_FALSE(stored.isMember("secureParameters"));
            REQUIRE(stored["apikey"] == blank);
        }
    }

    SECTION("a secret with a non-space between Unicode spaces is lifted") {
        json::Value config(json::objectValue);
        config["apikey"] = json::Value("\xC2\xA0" "k" "\xE3\x80\x80");
        config["targetLang"] = "DE";
        PipelineConfig pipeline(pipelineWith(config));
        REQUIRE_NO_ERROR(pipeline.encrypt());
        const auto &stored = pipeline.components()[0]["config"];
        REQUIRE_FALSE(stored.isMember("apikey"));
        REQUIRE(stored["secureParameters"]["secure"][0] == "apikey");
    }

    SECTION("a set secret is still lifted") {
        PipelineConfig pipeline(
            pipelineWith(R"({"apikey":"k-root","targetLang":"DE"})"_json));
        REQUIRE_NO_ERROR(pipeline.encrypt());
        const auto &stored = pipeline.components()[0]["config"];
        REQUIRE_FALSE(stored.isMember("apikey"));
        REQUIRE(stored["secureParameters"]["secure"][0] == "apikey");
    }

    SECTION("a pipe saved with an empty secret listed is unlisted by a save") {
        auto sealed = crypto::paramTokenEncrypt(R"({"apikey":""})");
        REQUIRE_NO_ERROR(sealed);
        json::Value config(json::objectValue);
        config["targetLang"] = "DE";
        config["secureParameters"]["secure"] = json::Value(json::arrayValue);
        config["secureParameters"]["secure"].append("apikey");
        config["secureParameters"]["token"] =
            crypto::base64Encode(InputData{*sealed});

        auto response = validatePipelineOrComponent(pipelineWith(config));
        REQUIRE_NO_ERROR(response);
        REQUIRE_FALSE(response->isMember("errors"));
        const auto &stored =
            (*response)["pipeline"]["components"][0]["config"];
        REQUIRE_FALSE(stored.isMember("secureParameters"));
        REQUIRE(stored["apikey"] == "");
    }

    SECTION("a block the decrypt cannot open is kept, never dropped") {
        // A token sealed with another deployment's secret: the decrypt
        // fails, restores nothing, and the encrypt has nothing to lift
        auto sealed = crypto::paramTokenEncrypt(R"({"apikey":"k-other"})",
                                                "another-deployment-secret");
        REQUIRE_NO_ERROR(sealed);
        json::Value config(json::objectValue);
        config["targetLang"] = "DE";
        config["secureParameters"]["secure"] = json::Value(json::arrayValue);
        config["secureParameters"]["secure"].append("apikey");
        config["secureParameters"]["token"] =
            crypto::base64Encode(InputData{*sealed});
        const auto token = config["secureParameters"]["token"];

        PipelineConfig pipeline(pipelineWith(config));
        REQUIRE(pipeline.decrypt());
        REQUIRE_NO_ERROR(pipeline.encrypt());
        const auto &stored = pipeline.components()[0]["config"];
        REQUIRE(stored["secureParameters"]["secure"][0] == "apikey");
        REQUIRE(stored["secureParameters"]["token"] == token);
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
// token is filled in per case. The provider is unregistered on purpose:
// validateComponent checks structure only, so no service fixture is needed.
const auto SECURE_APIKEY = R"({"pipeline":{"version":1,"components":[{"id":"c1",
    "provider":"any_provider","config":{"secureParameters":{
    "secure":["apikey"],"token":""}}}]}})"_json;
const auto SECURE_VARS = R"({"pipeline":{"version":1,"components":[{"id":"c1",
    "provider":"any_provider","config":{"secureParameters":{
    "secure":["vars"],"token":""}}}]}})"_json;
}  // namespace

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

//-----------------------------------------------------------------------------
// A secureParameters block of the wrong shape fails the config. json::Value
// reads a member only from an object and a string only from a string, so each
// shape is checked where it is read, and the decoded content is checked before
// it is read by name. validateSecureParameters checks the block's own shapes,
// but it is not the only entry to a decrypt, so the checks live here as well.
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::malformedBlockRefused") {
    struct Shape {
        const char *what;
        json::Value block;
        const char *says;
    };

    // A token in the original format holding the given content
    const auto sealing = [](TextView content) {
        auto token = crypto::paramTokenEncrypt(content, {});
        REQUIRE_NO_ERROR(token);
        return crypto::base64Encode(InputData{*token});
    };

    std::vector<Shape> shapes = {
        {"the block is a string", R"("x")"_json,
         "'secureParameters' must be an object"},
        {"the block is an array", R"([1])"_json,
         "'secureParameters' must be an object"},
        {"secure is not an array", R"({"secure":"nope","token":"t"})"_json,
         "'secureParameters.secure' must be an array"},
        {"token is not a string", R"({"secure":[],"token":{}})"_json,
         "'secureParameters.token' must be a string"},
    };

    // A well-formed block whose decoded content is not an object: it is read
    // by member name, so it has to be one
    json::Value contentNotObject = R"({"secure":["apikey"],"token":""})"_json;
    contentNotObject["token"] = sealing(R"([1])"_tv);
    shapes.push_back({"the decoded content is not an object",
                      _mv(contentNotObject),
                      "'secureParameters.token' must hold an object"});

    for (const auto &shape : shapes) {
        // The provider is unregistered on purpose: the shape is refused
        // before anything needs a definition
        json::Value component =
            R"({"id":"c1","provider":"any_provider","config":{}})"_json;
        component["config"]["secureParameters"] = shape.block;

        INFO(shape.what);
        REQUIRE_ERROR(PipelineConfig::decryptComponent(component),
                      Ec::InvalidParam, shape.says);
    }
}
