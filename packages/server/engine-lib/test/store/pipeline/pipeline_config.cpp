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
// A secureParameters block of the wrong SHAPE fails the config rather than
// being skipped. Nothing opens such a block any more, but a stored pipeline
// can still carry one, and a shape the engine cannot read is a config it
// cannot judge: it is refused, naming what is wrong, where a skip would let
// an unreadable block through as though it said nothing.
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::malformedBlockRefused") {
    struct Shape {
        const char *what;
        json::Value block;
        const char *says;
    };

    const std::vector<Shape> shapes = {
        {"the block is a string", R"("x")"_json,
         "'secureParameters' must be an object"},
        {"the block is an array", R"([1])"_json,
         "'secureParameters' must be an object"},
        {"secure is not an array", R"({"secure":"nope","token":"t"})"_json,
         "'secureParameters' must have a 'secure' array"},
        {"secure is missing", R"({"token":"t"})"_json,
         "'secureParameters' must have a 'secure' array"},
        {"token is not a string", R"({"secure":[],"token":{}})"_json,
         "'secureParameters' must have a 'token' string"},
        {"token is missing", R"({"secure":[]})"_json,
         "'secureParameters' must have a 'token' string"},
    };

    for (const auto &shape : shapes) {
        json::Value config = R"({})"_json;
        config["secureParameters"] = shape.block;

        INFO(shape.what);
        REQUIRE_ERROR(PipelineConfig::validateSecureParameters(config),
                      Ec::InvalidParam, shape.says);
    }
}

//-----------------------------------------------------------------------------
// A SETTING THAT EXISTS ONLY AS A SEALED VALUE CANNOT RUN.
//
// The engine no longer opens a sealed secret, so a stored pipeline whose
// setting was saved as one has nothing where its secret belongs. That is
// refused, naming the node and the setting, so the person is told to enter the
// value again or point the node at a connection - and refused at the config
// read AND at validate, through the one function, so they meet it when they
// save rather than first at a run.
//
// A block whose listed settings all still have a plain value beside them is
// NOT refused: nothing is missing, and the block is ignored.
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::secureParameters::sealedOnlyValueRefused") {
    SECTION("a listed setting with no value beside it: refused, named") {
        json::Value config =
            R"({"secureParameters":{"secure":["apikey"],"token":"t"}})"_json;

        auto ccode = PipelineConfig::refuseSealedOnlyValues(config, "llm_1");
        REQUIRE(ccode);
        REQUIRE(ccode == Ec::InvalidParam);
        // The node and the setting, and no value: there is none to leak, but
        // the sentence must still name where to look
        REQUIRE(ccode.message().find("llm_1") != Text::npos);
        REQUIRE(ccode.message().find("apikey") != Text::npos);
        REQUIRE(ccode.message().find("connection") != Text::npos);
    }

    SECTION("a nested listed setting, by its path") {
        json::Value config =
            R"({"secureParameters":{"secure":["cloud.apikey"],"token":"t"}})"_json;

        auto ccode = PipelineConfig::refuseSealedOnlyValues(config, "store_1");
        REQUIRE(ccode);
        REQUIRE(ccode.message().find("cloud.apikey") != Text::npos);
    }

    SECTION("a plain value beside it: not refused, the block ignored") {
        json::Value config =
            R"({"apikey":"k-1",
                "secureParameters":{"secure":["apikey"],"token":"t"}})"_json;

        REQUIRE_NO_ERROR(
            PipelineConfig::refuseSealedOnlyValues(config, "llm_1"));
        // The block is left exactly as it was: this function judges, it does
        // not rewrite
        REQUIRE(config.isMember("secureParameters"));
    }

    SECTION("a nested plain value beside it: not refused") {
        json::Value config =
            R"({"cloud":{"apikey":"k-1"},
                "secureParameters":{"secure":["cloud.apikey"],"token":"t"}})"_json;

        REQUIRE_NO_ERROR(
            PipelineConfig::refuseSealedOnlyValues(config, "store_1"));
    }

    SECTION("an empty secure list, and no block at all: nothing to refuse") {
        json::Value empty =
            R"({"secureParameters":{"secure":[],"token":"t"}})"_json;
        REQUIRE_NO_ERROR(PipelineConfig::refuseSealedOnlyValues(empty, "c1"));

        json::Value none = R"({"apikey":"k-1"})"_json;
        REQUIRE_NO_ERROR(PipelineConfig::refuseSealedOnlyValues(none, "c1"));
    }

    SECTION("a malformed block is left to validateSecureParameters") {
        // Two refusals of one block would say different things about the same
        // config, so this one stays silent on a shape it cannot read
        json::Value stringBlock = R"({"secureParameters":"x"})"_json;
        REQUIRE_NO_ERROR(
            PipelineConfig::refuseSealedOnlyValues(stringBlock, "c1"));
        REQUIRE(PipelineConfig::validateSecureParameters(stringBlock));
    }

    SECTION("the whole component config, through validate") {
        // The same refusal a config read makes, reached the way a person does
        PipelineConfig config(R"({
            "pipeline": {
                "source": "src_1",
                "components": [
                    {"id": "src_1", "provider": "webhook",
                     "config": {"type": "webhook"}},
                    {"id": "llm_1", "provider": "llm_openai",
                     "config": {"type": "llm_openai",
                                "secureParameters": {"secure": ["apikey"],
                                                     "token": "t"}}}
                ]
            }
        })"_json);

        auto ccode = config.validate();
        REQUIRE(ccode);
        REQUIRE(ccode.message().find("llm_1") != Text::npos);
        REQUIRE(ccode.message().find("apikey") != Text::npos);
    }
}
