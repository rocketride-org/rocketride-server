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
