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

#include <limits>

namespace rocketride::store {

using namespace rocketride::store::pipeline;


TEST_CASE("PipelineConfig") {
    PipelineConfig config(R"({
        "pipeline": { "schema": 2,
            "source": "source_1",
            "version": 1,
            "components": [
                {
                    "id": "source_1",
                    "provider": "rocketride.filesys",
                    "config": {}
                },
                {
                    "id": "parse_1",
                    "provider": "rocketride.parse",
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
                    "provider": "rocketride.summarization",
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
                    "provider": "rocketride.llm_perplexity",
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

    // `pipeline.version` HAS NO SECTION HERE ANY MORE, and neither do the
    // renames or the removed providers. Five sections used to pin them: the
    // version stamp, the two `'pipeline.version'` refusals, the
    // tool_falkordb/db_neo4j renames and the Outlook sentence. Every one
    // described work this change removes - nothing converts a pipeline now -
    // so they are gone with it rather than kept as a record of behaviour the
    // engine no longer has.
    //
    // What replaces them: "an old provider name is not renamed any more",
    // which asserts the person's actual experience of the removal - an
    // unknown provider, with no sentence of its own - and the marker's own
    // sections below, which are what a pipeline must now carry instead of a
    // version the engine read. A version member a stored pipeline still
    // carries is IGNORED, which the valid input of this case proves by
    // carrying one.

    SECTION("source:missing:optional") {
        pipeline.removeMember("source");

        SECTION("single") {
            // pass
        }

        SECTION("multiple") {
            pipeline["components"].append(R"({
                "id": "source_2",
                "provider": "rocketride.filesys",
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
                "provider": "rocketride.filesys",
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
// THE PIPELINE MUST SAY WHICH SHAPE IT IS IN
//
// `schema: 2` is a member of the PIPELINE object, at its root beside
// `components`, so in a task file it is read at config.pipeline.schema - the
// same member the server writes and the same one the server's own rule reads.
// A task carries no marker of its own.
//
// Required because nothing converts an older shape any more: the engine reads
// one format, so a pipeline that does not say it is in that format cannot be
// run on a guess.
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::a pipeline must carry schema 2") {
    // PARSED, not handed over as text. PipelineConfig's constructor takes a
    // json::Value, so a Text argument builds a json STRING - whose root is
    // not an object, and every one of these sections was then answered by
    // Rule 1 ("Pipeline config must be an object") instead of the marker
    // rule it was written for. A case that refuses for the wrong reason
    // reads as a pass, which is exactly what happened before this ran
    const auto pipelineWith = [](TextView marker) {
        json::Value root;
        REQUIRE_NO_ERROR(root.parse(
            _ts(R"({"pipeline": {)", marker,
                R"("source": "s",
            "components": [{"id": "s", "provider": "rocketride.webhook", "config": {}}]}})")));
        REQUIRE(root.isObject());
        return root;
    };

    SECTION("the marker, in the server's own words") {
        PipelineConfig config(pipelineWith(""));
        auto ccode = config.validate(false);
        REQUIRE_ERROR(ccode, Ec::InvalidParam, "schema");

        // THE WHOLE SENTENCE, and the server's, so the two halves of the
        // product cannot drift into two refusals for one fault. It is
        // ai.modules.task.pipeline.FORMAT_MARKER_MISSING, and a change to
        // either side fails here rather than reaching a person as two
        // different messages for the same mistake
        REQUIRE(ccode.message().find(
                    "This pipeline was saved without its format marker: add \"schema\": 2 to the pipeline")
                != Text::npos);
    }

    SECTION("below 2, a fraction, or no number at all: refused") {
        for (auto marker : {
                 R"("schema": 1,)",
                 R"("schema": 1.0,)",
                 R"("schema": 0,)",
                 R"("schema": -2,)",
                 R"("schema": 1.9,)",
                 R"("schema": 2.5,)",
                 R"("schema": "2",)",
                 R"("schema": null,)",
                 R"("schema": false,)",
             }) {
            INFO(marker);
            PipelineConfig config(pipelineWith(marker));
            REQUIRE_ERROR(config.validate(false), Ec::InvalidParam, "schema");
        }
    }

    SECTION("a BOOL is refused, which an int test alone would accept") {
        // `true` reads as 1 through an integer accessor on this json, so
        // without an explicit type test a pipeline could be marked by
        // accident
        PipelineConfig config(pipelineWith(R"("schema": true,)"));
        REQUIRE_ERROR(config.validate(false), Ec::InvalidParam, "schema");
    }

    SECTION("an integer of at least 2: accepted") {
        for (auto marker : {
                 R"("schema": 2,)",
                 R"("schema": 3,)",
                 R"("schema": 10,)",
                 // Above the signed int range, stored as a uintValue: read
                 // through asInt() it would reach that accessor's assertion,
                 // which is why the comparison is made in the widest type
                 R"("schema": 4294967298,)",
             }) {
            INFO(marker);
            PipelineConfig config(pipelineWith(marker));
            REQUIRE_NO_ERROR(config.validate(false));
        }
    }

    SECTION("2.0 is the same JSON number as 2: a whole real accepted") {
        // A .pipe read by the Python SDK keeps 2.0 a float and sends it as
        // 2.0; the TypeScript SDK reads the same file as 2. One file is one
        // pipeline, so the engine takes both. Parsed as a REAL here, which
        // the integer branches alone do not admit
        for (auto marker : {
                 R"("schema": 2.0,)",
                 R"("schema": 2e0,)",
                 R"("schema": 20e-1,)",
                 R"("schema": 3.0,)",
             }) {
            INFO(marker);
            auto root = pipelineWith(marker);
            REQUIRE(root["pipeline"]["schema"].type() == json::realValue);

            PipelineConfig config(root);
            REQUIRE_NO_ERROR(config.validate(false));
        }
    }

    SECTION("NaN and an infinity are no marker, though one compares above 2") {
        // Set on the value, not parsed: this reader takes no NaN or Infinity
        // literal, and a value built in code can still carry one
        for (double real : {std::numeric_limits<double>::infinity(),
                            -std::numeric_limits<double>::infinity(),
                            std::numeric_limits<double>::quiet_NaN()}) {
            INFO(real);
            auto root = pipelineWith(R"("schema": 2.0,)");
            root["pipeline"]["schema"] = real;
            PipelineConfig config(root);
            REQUIRE_ERROR(config.validate(false), Ec::InvalidParam, "schema");
        }
    }

    SECTION("a REFUSED validate leaves the pipeline byte for byte as it was") {
        // A CHECK MUST NOT WRITE. Reading the marker through the non-const
        // operator[] created it: `pipeline["schema"]` resolves a reference
        // and INSERTS a null member when there is none, so a pipeline that
        // arrived without a marker came back out of validate carrying
        // `"schema": null` - a member its author never wrote, added by the
        // function that refused it.
        //
        // Byte-equal, not member-wise: the whole root serialised before and
        // after, so this notices anything written anywhere in it and not
        // only the member the fault was about
        PipelineConfig config(pipelineWith(""));
        const std::string before = config.root().toStyledString();

        REQUIRE_ERROR(config.validate(false), Ec::InvalidParam, "schema");

        REQUIRE(config.root().toStyledString() == before);
        // And said plainly, for the reader who wants the one fact
        REQUIRE_FALSE(config.root()["pipeline"].isMember("schema"));
    }
}

//-----------------------------------------------------------------------------
// AN OLD PROVIDER NAME IS LEFT ALONE: NOT RENAMED, AND NOT JUDGED HERE.
//
// upgradeComponent renamed a few providers as a pipeline ran - tool_falkordb
// to graph_falkordb and db_neo4j to graph_neo4j, when those nodes moved onto
// the graph base class - and refused the three removed Outlook services by
// name. Both are gone with it, and what this function does with such a name
// now is NOTHING: it passes it through untouched.
//
// THIS CASE SAID THE WRONG THING FIRST, and the correction is the point of
// the comment. It asserted that an old name is "refused as any unknown
// provider is", and the first build of it showed that assertion failing on
// tool_falkordb - which does not exist as a node here, only graph_falkordb
// does. The reason is that `PipelineConfig::validate` NEVER looked a
// provider up: its Rule 2 asks only that `provider` is a non-empty string
// (pipeline_config.cpp), and the resolution against the catalogue happens
// where a component is actually built. The refusal an old name used to meet
// AT THIS CALL came from upgradeComponent itself, which this change
// removes - so removing it does not move that refusal elsewhere, it takes
// it away from this function, and a name's existence is judged by whoever
// resolves it.
//
// So the assertions are what is true: the name is unchanged, and this form
// of validate accepts it. Whoever reads a failure of this case should
// suspect a rename coming back, not an unknown provider going unnoticed.
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::an old provider name is not renamed any more") {
    // Parsed, for the reason the marker case gives: the constructor takes a
    // json::Value, and text would make a json string whose root is not an
    // object
    const auto pipelineNaming = [](TextView provider) {
        json::Value root;
        REQUIRE_NO_ERROR(root.parse(
            _ts(R"({"pipeline": {"schema": 2, "source": "s",
            "components": [{"id": "s", "provider": ")",
                provider, R"(", "config": {}}]}})")));
        REQUIRE(root.isObject());
        return root;
    };

    // THE RENAME IS GONE: this is not turned into graph_falkordb, which is
    // the whole of what this function's removal changed about the name
    PipelineConfig renamed(pipelineNaming("tool_falkordb"));
    REQUIRE_NO_ERROR(renamed.validate(false));
    REQUIRE(renamed.root()["pipeline"]["components"][0u]["provider"].asString()
            == "tool_falkordb");

    // db_neo4j the same, and it is worth naming both: they were the two
    // renames, and a single case over one of them would not notice the
    // other coming back
    PipelineConfig alsoRenamed(pipelineNaming("db_neo4j"));
    REQUIRE_NO_ERROR(alsoRenamed.validate(false));
    REQUIRE(alsoRenamed.root()["pipeline"]["components"][0u]["provider"]
                .asString()
            == "db_neo4j");

    // AND A REMOVED SERVICE NO LONGER HAS A SENTENCE OF ITS OWN HERE. It
    // used to be refused by this call, by name, with an explanation; that
    // refusal lived in upgradeComponent and went with it. The name passes
    // through, and the component's existence is somebody else's question
    PipelineConfig removed(pipelineNaming("outlook-personal"));
    REQUIRE_NO_ERROR(removed.validate(false));
    REQUIRE(removed.root()["pipeline"]["components"][0u]["provider"].asString()
            == "outlook-personal");

    // The control: a provider the engine really has validates the same way,
    // so the three above are not passing because validate stopped working
    PipelineConfig known(pipelineNaming("rocketride.webhook"));
    REQUIRE_NO_ERROR(known.validate(false));
}

//-----------------------------------------------------------------------------
// A SEALED BLOCK IS NOT READ AT ALL: NOT OPENED, NOT CHECKED, NOT REFUSED.
//
// Two refusals used to live here and both are gone with the conversion work:
// the block's SHAPE (an object, with a `secure` array and a `token` string),
// and a setting listed as sealed with no plain value beside it. Nothing in
// the engine seals a value and nothing opens one, so the block means nothing
// to it: a stored pipeline keeps whatever it carries, and the engine ignores
// it.
//
// These sections are the NEW SILENCE, in place of the cases that pinned
// those refusals. They are deliberately the shapes that used to be refused -
// a malformed block, and a setting listed with no value beside it - because
// those are the pipelines whose behaviour changed, and they must now load.
//-----------------------------------------------------------------------------
TEST_CASE("PipelineConfig::a sealed block is ignored, whatever shape it is in") {
    // A pipeline that is otherwise valid, so the only thing under test is
    // what the block does to it
    // Parsed, for the reason the marker case gives
    const auto pipelineWith = [](TextView block) {
        json::Value root;
        REQUIRE_NO_ERROR(root.parse(
            _ts(R"({"pipeline": {"schema": 2, "source": "s",
            "components": [{"id": "s", "provider": "rocketride.webhook",
                            "config": {"secureParameters": )",
                block, R"(}}]}})")));
        REQUIRE(root.isObject());
        return root;
    };

    SECTION("a MALFORMED block no longer fails the config") {
        // Every shape the old rule refused, one at a time. Each of these
        // used to be an error naming what was wrong with the block
        for (auto block : {
                 R"("a string")",
                 R"([1])",
                 R"({"secure": "not an array", "token": "t"})",
                 R"({"token": "t"})",
                 R"({"secure": [], "token": {}})",
                 R"({"secure": []})",
             }) {
            INFO(block);
            PipelineConfig config(pipelineWith(block));
            REQUIRE_NO_ERROR(config.validate(false));
        }
    }

    SECTION("a setting listed as sealed with NO value beside it loads") {
        // This is the one that used to be refused with "enter the value
        // again, or point the node at a connection". The engine no longer
        // has an opinion: the pipeline loads, and a setting that genuinely
        // has no value anywhere is the required-key check's business, which
        // is not about sealed blocks and never was
        PipelineConfig config(
            pipelineWith(R"({"secure": ["apikey"], "token": "t"})"));
        REQUIRE_NO_ERROR(config.validate(false));
    }

    SECTION("and the block is left exactly where it sits") {
        // Ignored, not stripped: validate does not rewrite a stored
        // pipeline to suit itself
        PipelineConfig config(
            pipelineWith(R"({"secure": ["apikey"], "token": "t"})"));
        REQUIRE_NO_ERROR(config.validate(false));

        auto &stored = config.root()["pipeline"]["components"][0u]["config"];
        REQUIRE(stored.isMember("secureParameters"));
        REQUIRE(stored["secureParameters"]["token"].asString() == "t");
    }
}

}  // namespace rocketride::store
