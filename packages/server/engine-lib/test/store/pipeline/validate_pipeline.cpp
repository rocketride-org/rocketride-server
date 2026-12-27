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

namespace validate_pipeline_test {

// The errors validate reports, each as "<id>: <message>"
std::vector<Text> reported(json::Value root);

// A node of the caller's own, of class text, with the lanes given
json::Value fixture(const char *name, json::Value lanes);

}  // namespace validate_pipeline_test

using namespace validate_pipeline_test;

// The pipeline-wide checks against the services: a provider is a service, a
// control entry sits on the node being called, and a wire's lane is one its
// two nodes declare. Only validate runs them; a run checks the shape alone.
TEST_CASE("store::validatePipeline") {
    // A pipeline the canvas could draw: webhook -> parse -> extract_data, which
    // calls llm_openai -> chunker -> response
    json::Value root = R"({
        "pipeline": { "schema": 2,
            "source": "webhook_1",
            "version": 1,
            "components": [
                {"id": "webhook_1", "provider": "rocketride.webhook", "config": {}},
                {"id": "parse_1", "provider": "rocketride.parse", "config": {},
                 "input": [{"lane": "tags", "from": "webhook_1"}]},
                {"id": "extract_data_1", "provider": "rocketride.extract_data",
                 "config": {},
                 "input": [{"lane": "text", "from": "parse_1"}]},
                {"id": "llm_openai_1", "provider": "rocketride.llm_openai", "config": {},
                 "control": [{"classType": "llm", "from": "extract_data_1"}]},
                {"id": "chunker_1", "provider": "rocketride.chunker", "config": {},
                 "input": [{"lane": "documents", "from": "extract_data_1"}]},
                {"id": "response_1", "provider": "rocketride.response", "config": {},
                 "input": [{"lane": "answers", "from": "extract_data_1"},
                           {"lane": "documents", "from": "chunker_1"}]}
            ]
        }
    })"_json;
    auto &components = root["pipeline"]["components"];
    auto &parse = components[1];
    auto &extract = components[2];
    auto &llm = components[3];
    auto &chunker = components[4];

    // Every broken pipeline below is one a run still starts: the run's own
    // check, PipelineConfig::validate, is unchanged
    const auto runAccepts = [&] {
        PipelineConfig config(root);
        REQUIRE_NO_ERROR(config.validate());
    };

    SECTION("valid") { REQUIRE(reported(root).empty()); }

    // A sticky note the canvas keeps in the components: it is no node, so
    // no rule judges it, and the run's own check accepts it as before
    SECTION("note") {
        components.append(R"({"id": "annotation_1", "provider": "annotation",
            "config": {"content": "why this pipeline exists"},
            "ui": {"nodeType": "annotation"}})"_json);

        runAccepts();
        REQUIRE(reported(root).empty());
    }

    // A note is told by its provider alone: any other unknown provider is
    // still reported, whatever its ui says
    SECTION("note:only the provider tells") {
        components.append(R"({"id": "odd_1", "provider": "anotation",
            "config": {}, "ui": {"nodeType": "annotation"}})"_json);

        runAccepts();
        auto errors = reported(root);
        REQUIRE(errors.size() == 1);
        CHECK(errors[0].startsWith("odd_1: "));
    }

    // A typo in the provider
    SECTION("provider:unknown") {
        llm["provider"] = "llm_opnai";

        runAccepts();
        REQUIRE(reported(root) ==
                std::vector<Text>{
                    "llm_openai_1: Component llm_openai_1 names provider "
                    "llm_opnai, which is not a service on this engine; use a "
                    "provider from the service catalog"});
    }

    // An unknown provider reports once; its wires are not checked against it
    SECTION("provider:unknown, wired") {
        llm["provider"] = "llm_opnai";
        llm["input"] = R"([{"lane": "text", "from": "parse_1"}])"_json;
        components[5]["input"].append(
            R"({"lane": "answers", "from": "llm_openai_1"})"_json);

        runAccepts();
        auto errors = reported(root);
        REQUIRE(errors.size() == 1);
        CHECK(errors[0].startsWith("llm_openai_1: "));
    }

    // The control entry on the node that calls the LLM, not on the LLM, so
    // the run fails with "No control listeners registered for llm"
    SECTION("control:backwards") {
        llm.removeMember("control");
        extract["control"] =
            R"([{"classType": "llm", "from": "llm_openai_1"}])"_json;

        runAccepts();
        REQUIRE(reported(root) ==
                std::vector<Text>{
                    "extract_data_1: Component extract_data_1 control from "
                    "llm_openai_1 has classType llm, which is not a class of "
                    "rocketride.extract_data (text); a control entry goes on "
                    "the node being called, with from naming the node that "
                    "calls it"});
    }

    // The chunker fed documents by a node that never writes them
    SECTION("lane:not produced") {
        chunker["input"][0]["from"] = "parse_1";

        runAccepts();
        REQUIRE(reported(root) ==
                std::vector<Text>{
                    "chunker_1: Component chunker_1 input from parse_1 is on "
                    "lane documents, which rocketride.parse does not "
                    "produce; it produces text, table, image, video, audio"});
    }

    // A lane the node never reads
    SECTION("lane:not taken") {
        llm["input"] = R"([{"lane": "text", "from": "parse_1"}])"_json;

        runAccepts();
        REQUIRE(reported(root) ==
                std::vector<Text>{
                    "llm_openai_1: Component llm_openai_1 input from parse_1 "
                    "is on lane text, which rocketride.llm_openai does not "
                    "take; it takes questions"});
    }

    // All the faults come back together, not one per call
    SECTION("all at once") {
        llm["provider"] = "llm_opnai";
        chunker["input"][0]["from"] = "parse_1";
        llm.removeMember("control");
        extract["control"] =
            R"([{"classType": "llm", "from": "llm_openai_1"}])"_json;

        runAccepts();
        auto errors = reported(root);
        REQUIRE(errors.size() == 3);
        CHECK(errors[0].startsWith("llm_openai_1: "));
        CHECK(errors[1].startsWith("extract_data_1: "));
        CHECK(errors[2].startsWith("chunker_1: "));
    }

    // A pipeline the structure check refuses is not checked further
    SECTION("shape first") {
        llm["provider"] = "llm_opnai";
        parse["input"][0]["lane"] = "unknown_lane";

        auto errors = reported(root);
        REQUIRE(errors.size() == 1);
        CHECK(errors[0].contains("input has unknown lane unknown_lane"));
    }

    // Lanes and classes come from the definitions a call brings with it too
    SECTION("custom nodes") {
        auto scope = IServices::withCustomServices([] {
            json::Value list = json::arrayValue;
            list.append(fixture("fx_forward", R"({"*": ["*"]})"_json));
            list.append(fixture("fx_sink", R"({"*": []})"_json));
            list.append(fixture("fx_tool", R"({})"_json));
            list.append(fixture("fx_text", R"({"text": ["text"]})"_json));
            return list;
        }());
        REQUIRE_NO_ERROR(scope);

        const auto add = [&](const char *id, const char *provider,
                             const char *lane, const char *from) {
            json::Value component;
            component["id"] = id;
            component["provider"] = provider;
            component["config"] = json::Value(json::objectValue);
            json::Value input;
            input["lane"] = lane;
            input["from"] = from;
            component["input"].append(input);
            components.append(component);
        };

        // A "*" lane takes and forwards any lane
        SECTION("any lane") {
            add("forward_1", "fx_forward", "table", "parse_1");
            add("text_1", "fx_text", "text", "forward_1");
            add("sink_1", "fx_sink", "video", "parse_1");

            REQUIRE(reported(root).empty());
        }

        // A node with no lanes, such as a tool, is not checked for what it
        // takes; what it produces still is
        SECTION("no lanes") {
            add("tool_1", "fx_tool", "text", "parse_1");
            add("text_1", "fx_text", "text", "tool_1");

            runAccepts();
            REQUIRE(reported(root) ==
                    std::vector<Text>{
                        "text_1: Component text_1 input from tool_1 is on "
                        "lane text, which fx_tool does not produce; it "
                        "produces no lanes"});
        }
    }
}

namespace validate_pipeline_test {

std::vector<Text> reported(json::Value root) {
    auto result = validatePipelineOrComponent(_mv(root));
    REQUIRE_NO_ERROR(result);

    std::vector<Text> errors;
    const json::Value &validated = *result;
    if (!validated.isMember("errors")) return errors;
    for (const auto &error : validated["errors"])
        errors.push_back(
            _ts(error["id"].asString(), ": ", error["message"].asString()));
    return errors;
}

json::Value fixture(const char *name, json::Value lanes) {
    json::Value def = R"({
        "register": "filter", "node": "python", "classType": ["text"],
        "capabilities": [], "propertyDefinitions": {}, "properties": [],
        "icon": "data:image/svg+xml;base64,PHN2Zy8+"
    })"_json;
    def["title"] = name;
    def["protocol"] = _ts(name, "://");
    def["path"] = _ts("nodes.", name);
    def["prefix"] = name;
    def["lanes"] = _mv(lanes);
    return def;
}

}  // namespace validate_pipeline_test

//-----------------------------------------------------------------------------
// A WRONG-TYPED FIELD IS A REFUSAL, NEVER A CRASH.
//
// Every read below used to end the process. json::Value asserts the type it
// needs and this build compiles jsoncpp with exceptions, so asString() on an
// array, operator[] on a string and even isMember() on a non-object THROW -
// and these validators are noexcept, where a throw is std::terminate rather
// than an error. The request is reachable by any signed-in user, and validate
// runs inside the task server process whose task engines are its --autoterm
// children, so one malformed request took the server and every running task
// with it.
//
// Each section is one trigger the QA report or the review named. They assert
// a refusal arrives; that the process survives is the point, and a case that
// aborts proves it by failing the run rather than by an assertion.
//-----------------------------------------------------------------------------
TEST_CASE("store::validatePipeline::wrongTypedFieldIsRefused") {
    SECTION("a request that is not an object") {
        // isMember() is the FIRST read a request meets, and it throws on a
        // non-object: resolving through json::Value::find asserts
        // objectValue or nullValue
        for (const auto &body : {R"("just text")"_json, R"([1,2])"_json,
                                 R"(7)"_json, R"(null)"_json}) {
            auto answer = validatePipelineOrComponent(body);
            REQUIRE(answer.hasCcode());
            REQUIRE(answer.ccode() == Ec::InvalidParam);
        }
    }

    SECTION("a list where a component's id belongs") {
        auto answer = validatePipelineOrComponent(R"({
            "pipeline": { "schema": 2,"source": "a", "components": [
                {"id": ["a"], "provider": "rocketride.webhook", "config": {}}
            ]}
        })"_json);
        REQUIRE_NO_ERROR(answer);
        const auto said = reported(*answer);
        REQUIRE_FALSE(said.empty());
    }

    SECTION("a list where a provider belongs") {
        auto answer = validatePipelineOrComponent(R"({
            "pipeline": { "schema": 2,"source": "a", "components": [
                {"id": "a", "provider": ["webhook"], "config": {}}
            ]}
        })"_json);
        REQUIRE_NO_ERROR(answer);
        REQUIRE_FALSE(reported(*answer).empty());
    }

    SECTION("text where a config belongs") {
        // This one reached the encrypt walk, where config["type"] on a
        // string threw
        auto answer = validatePipelineOrComponent(R"({
            "pipeline": { "schema": 2,"source": "a", "components": [
                {"id": "a", "provider": "rocketride.webhook", "config": "text"}
            ]}
        })"_json);
        REQUIRE_NO_ERROR(answer);
        REQUIRE_FALSE(reported(*answer).empty());
    }

    SECTION("a component entry that is not an object at all") {
        auto answer = validatePipelineOrComponent(R"({
            "pipeline": { "schema": 2,"source": "a", "components": ["not a component"]}
        })"_json);
        REQUIRE_NO_ERROR(answer);
        REQUIRE_FALSE(reported(*answer).empty());
    }

    SECTION("a malformed component through the single-component form") {
        // The same door, with the error collected and the component then
        // walked: validateComponent rejected it and decryptComponent read it
        // anyway
        for (const auto &component :
             {R"({"id": ["a"], "provider": "rocketride.webhook", "config": {}})"_json,
              R"({"id": "a", "provider": ["webhook"], "config": {}})"_json,
              R"({"id": "a", "provider": "rocketride.webhook", "config": "text"})"_json,
              R"("not a component")"_json}) {
            json::Value root(json::objectValue);
            root["component"] = component;

            auto answer = validatePipelineOrComponent(root);
            // Either a refusal or a collected error: never a crash, and
            // never a success with nothing said
            const bool refused = answer.hasCcode();
            REQUIRE((refused || !reported(*answer).empty()));
        }
    }

    SECTION("a caller's own errors of the wrong type are replaced, not appended to") {
        // append() on a value that is not an array throws. The caller's
        // diagnostics are the validator's to write
        json::Value root = R"({
            "errors": "mine",
            "warnings": 7,
            "pipeline": { "schema": 2,"source": "a", "components": [
                {"id": "a", "provider": "no_such_provider", "config": {}}
            ]}
        })"_json;

        auto answer = validatePipelineOrComponent(root);
        REQUIRE_NO_ERROR(answer);
        REQUIRE((*answer)["errors"].isArray());
    }

    SECTION("a `version` member is ignored, and nothing reads parameters") {
        // THIS SECTION USED TO PIN A CRASH. upgradeComponent asked
        // `parameters` for a member to decide how to convert an older
        // pipeline, and isMember on a string throws - which validate
        // reached at every start.
        //
        // Nothing converts now: upgradeComponent is gone and `version` is
        // not read. So the shape that used to crash simply loads, which is
        // the behaviour worth pinning in its place. The pipeline still
        // carries its version, because a stored one may and it is ignored
        // rather than refused
        auto answer = validatePipelineOrComponent(R"({
            "pipeline": { "schema": 2, "version": 0, "source": "a",
                          "components": [
                {"id": "a", "provider": "gmail",
                 "config": {"type": "gmail", "parameters": "text"}}
            ]}
        })"_json);
        REQUIRE_NO_ERROR(answer);

        // IT RETURNS, which is the whole of it: reaching this line at all is
        // the crash not happening. What it SAYS is another rule's business -
        // a `parameters` that is a string is a wrongly typed field, and this
        // case takes no view on how that is reported. The one thing it does
        // ask is that nothing is said about the version or a conversion,
        // because neither is read any more
        for (const auto &line : reported(*answer)) {
            INFO(line);
            REQUIRE(line.find("version") == Text::npos);
        }

        // And the version it carried is still there, untouched: the engine
        // no longer stamps it either
        REQUIRE((*answer)["pipeline"]["version"].asInt() == 0);
    }

    SECTION("non-boolean avoidMocks returns validation diagnostics instead of aborting") {
        for (const auto &raw : {
                 R"({"pipeline": {"schema": 2, "source": "a", "avoidMocks": 4294967298,
                     "components": [{"id": "a", "provider": "rocketride.webhook", "config": {}}]}})",
                 R"({"pipeline": {"schema": 2, "source": "a", "avoidMocks": -4294967298,
                     "components": [{"id": "a", "provider": "rocketride.webhook", "config": {}}]}})",
                 R"({"pipeline": {"schema": 2, "source": "a", "avoidMocks": "yes",
                     "components": [{"id": "a", "provider": "rocketride.webhook", "config": {}}]}})",
             }) {
            INFO(raw);
            auto parsed = json::parseData(TextView{raw});
            REQUIRE_NO_ERROR(parsed);
            const auto said = reported(_mv(*parsed));
            REQUIRE(said.size() == 1);
            REQUIRE(said[0].contains("avoidMocks"));
        }

        for (const auto &raw : {
                 R"({"pipeline": {"schema": 2, "source": "a", "avoidMocks": true,
                     "components": [{"id": "a", "provider": "rocketride.webhook", "config": {}}]}})",
                 R"({"pipeline": {"schema": 2, "source": "a", "avoidMocks": false,
                     "components": [{"id": "a", "provider": "rocketride.webhook", "config": {}}]}})",
                 R"({"pipeline": {"schema": 2, "source": "a", "avoidMocks": null,
                     "components": [{"id": "a", "provider": "rocketride.webhook", "config": {}}]}})",
             }) {
            INFO(raw);
            auto parsed = json::parseData(TextView{raw});
            REQUIRE_NO_ERROR(parsed);
            REQUIRE(reported(_mv(*parsed)).empty());
        }
    }
}

//-----------------------------------------------------------------------------
// VALIDATE DOES NOT ALTER WHAT IT ECHOES BACK.
//
// The non-const operator[] inserts what it does not find, so reading
// config["type"] on a config without one ADDED "type": null - and the reply's
// `converted` pipeline carried it. Saving that pipeline gave a config holding
// a key no node accepts, and most node types then refused to start from it.
//-----------------------------------------------------------------------------
TEST_CASE("store::validatePipeline::echoesTheConfigUnchanged") {
    json::Value root = R"({
        "pipeline": { "schema": 2,"source": "a", "components": [
            {"id": "a", "provider": "rocketride.webhook", "config": {}}
        ]}
    })"_json;

    auto answer = validatePipelineOrComponent(root);
    REQUIRE_NO_ERROR(answer);

    const auto &config =
        (*answer)["pipeline"]["components"][json::ArrayIndex(0)]["config"];

    // A "type" IS added here, deliberately and always has been: validate
    // writes the source's provider into its config so the stack can be built
    // from the config alone. What must never appear is a NULL one, which is
    // what the fault produced - the encrypt walk READ config["type"] with the
    // non-const accessor, which inserts what it does not find, and the reply
    // carried "type": null into a pipeline a person could save
    REQUIRE(config["type"].isString());
    REQUIRE(config["type"].asString() == "rocketride.webhook");
}

//-----------------------------------------------------------------------------
// A TYPE THAT IS NOT A STRING, ON AN OTHERWISE VALID PIPELINE.
//
// These need no prior validation error: a component can hold a string id, a
// string provider and an object config, pass every rule, and still carry a
// `type` that is an array or an object. The encrypt walk read it with
// config["type"].asString(), which throws on either - so a pipeline that
// validate ACCEPTED aborted the process. Read with lookup now, which answers
// "no string here" instead of throwing.
//
// AND SUCH A PIPELINE IS NOW REFUSED, not merely survived. Both forms of
// validate, and the run path, WRITE this field when it is absent and read it
// as text thereafter, so a wrong-typed one reached a node's config as a list
// where a string was meant and every type-safe reader saw an empty type -
// the same as none, so the node behaved as though the field had never been
// written. Accepted and then quietly wrong is worse than refused where the
// person editing it can see why, so the shape gate both forms share refuses
// it (Rule 6). The assertion that this RETURNS rather than aborting still
// holds and is still the first thing each section says
//-----------------------------------------------------------------------------
TEST_CASE("store::validatePipeline::aNonStringTypeIsNotACrash") {
    const auto pipelineWith = [](TextView typeJson) {
        return _ts(R"({"pipeline": { "schema": 2,"source": "a", "components": [
            {"id": "a", "provider": "rocketride.webhook",
             "config": {"type": )",
                   typeJson, R"(}}
        ]}})");
    };

    // reported() VALIDATES what it is handed. So a section that COUNTS the
    // errors must hand it the pipeline, never an answer: validating an answer
    // runs the pass twice, and the second appends its errors to the array the
    // first already wrote - two entries for one fault. That is exactly how the
    // first version of these sections failed (2 == 1).
    //
    // Sections elsewhere in this file do pass an answer, and they are not
    // wrong: they assert only that the list is NOT EMPTY, which double
    // reporting cannot break. It does hide it, which is why the count belongs
    // here, where the rule being pinned is that the fault is reported ONCE.
    //
    // Handing it the pipeline still asserts the call RETURNS, this case's
    // first duty: reported()'s own REQUIRE_NO_ERROR covers it, and a call
    // that aborted the process would never reach the count

    SECTION("config.type is an array, whole-pipeline form") {
        // The pipeline is REFUSED, with the error reported rather than
        // thrown, ONCE, and the message names the field - "must be a string"
        // alone would leave a person hunting through a config for which of
        // its keys is meant
        const auto said =
            reported(*json::parseData(pipelineWith(R"(["webhook"])"_tv)));
        REQUIRE(said.size() == 1);
        REQUIRE(said[0].contains("'type'"));
    }

    SECTION("config.type is an object, whole-pipeline form") {
        const auto said =
            reported(*json::parseData(pipelineWith(R"({"name": "webhook"})"_tv)));
        REQUIRE(said.size() == 1);
        REQUIRE(said[0].contains("'type'"));
    }

    SECTION("config.type is an EMPTY string: still accepted") {
        // The line is drawn at the wrong TYPE, not at an unhelpful value. A
        // stored "" is a value some pipeline may already carry, and
        // refusing it would stop a pipeline that loads today over a field
        // nothing has complained about. Without this section the rule could
        // be tightened to "non-empty" by anyone reading only the ones above
        REQUIRE(reported(*json::parseData(pipelineWith(R"("")"_tv))).empty());
    }

    SECTION("config.type is NULL: accepted, and written as the provider") {
        // A null is not a string, so the rule above would refuse it - and
        // that would refuse pipelines that START TODAY. This is not a
        // hypothetical: until the validate fix this rule ships beside,
        // validate READ config["type"] with an accessor that inserts what it
        // does not find, and wrote `"type": null` into the converted pipeline
        // the documentation tells a caller to save. Measured on an engine
        // without this rule: such a component validates with no error and
        // its null comes back untouched, and a null resolves wherever `type`
        // is a schema leaf - so those pipelines run.
        //
        // So a null counts as ABSENT and is given the provider's name, which
        // is what an absent type has always been given. Both halves are
        // asserted: no error, AND the null replaced - leaving it in place
        // would hand the node nothing where it reads a type, which is the
        // silent version of the fault this rule exists to make loud
        auto answer =
            validatePipelineOrComponent(*json::parseData(pipelineWith(R"(null)"_tv)));
        REQUIRE_NO_ERROR(answer);
        REQUIRE(reported(*json::parseData(pipelineWith(R"(null)"_tv))).empty());

        const auto &config =
            (*answer)["pipeline"]["components"][json::ArrayIndex(0)]["config"];
        REQUIRE(config["type"].isString());
        REQUIRE(config["type"].asString() == "rocketride.webhook");
    }

    SECTION("config.type is an array, single-component form") {
        json::Value root(json::objectValue);
        root["component"] =
            R"({"id": "a", "provider": "rocketride.webhook",
                "config": {"type": ["webhook"]}})"_json;

        // reported() takes the ROOT, not the answer, per the note above.
        // validatePipelineOrComponent takes its argument by value, so root is
        // untouched and is validated once by each. The tolerant shape stays:
        // this form may refuse with a ccode instead of a reported error, and
        // which of the two it does is not what this section is about
        auto answer = validatePipelineOrComponent(root);
        REQUIRE((answer.hasCcode() || !reported(root).empty()));
    }

    SECTION("config.type is an object, single-component form") {
        json::Value root(json::objectValue);
        root["component"] =
            R"({"id": "a", "provider": "rocketride.webhook",
                "config": {"type": {"name": "webhook"}}})"_json;

        auto answer = validatePipelineOrComponent(root);
        REQUIRE((answer.hasCcode() || !reported(root).empty()));
    }

    SECTION("provider is an object") {
        // The other half of the same read: when there is no string type, the
        // walk fell back to component["provider"].asString()
        auto answer = validatePipelineOrComponent(R"({
            "pipeline": { "schema": 2,"source": "a", "components": [
                {"id": "a", "provider": {"name": "webhook"}, "config": {}}
            ]}
        })"_json);
        REQUIRE((answer.hasCcode() || !reported(*answer).empty()));
    }
}

// VALIDATE DOES NOT HAND BACK A STORED SECRET IN PLAIN TEXT.
//
// It used to. The reply was built by unsealing the stored block and then
// re-sealing only the paths the node's definition registers as secret - so a
// block moved under a node that registers NONE was unsealed and never sealed
// again, and its values rode out in the answer. Move an encrypted block under
// response_text, webhook or chunker and validate returned the password.
//
// Nothing unseals a stored block now, in either form of validate, so there is
// no plain value to hand back.
//
// AND NOTHING IS REFUSED FOR IT EITHER. The refusal these sections used to
// pin - a setting listed as sealed with no plain value beside it - was
// `refuseSealedOnlyValues`, which goes with the rest of the sealed block's
// readers. `webhook` declares no `password` setting at all, so there is
// nothing missing for the ordinary required-key check to refuse: the config
// loads, the block rides along untouched, and the one thing that must stay
// true is the one these sections were really written for - the value never
// comes back in the open, because nothing ever opened it.
//-----------------------------------------------------------------------------
TEST_CASE("store::validatePipeline::noStoredSecretIsHandedBack") {
    // A block listing a setting, with nothing in the open: the shape the
    // report moved under a node with no secret field of its own
    const auto sealedOnly = []() {
        json::Value config = json::objectValue;
        config["type"] = "rocketride.webhook";
        config["secureParameters"]["secure"].append("password");
        config["secureParameters"]["token"] = "an-opaque-stored-token";
        return config;
    };

    SECTION("the whole-pipeline form loads it, and returns no plain value") {
        json::Value root = R"({"pipeline": { "schema": 2,"source": "a",
            "components": [{"id": "a", "provider": "rocketride.webhook",
                            "config": {}}]}})"_json;
        root["pipeline"]["components"][json::ArrayIndex(0)]["config"] =
            sealedOnly();

        auto answer = validatePipelineOrComponent(root);
        REQUIRE_NO_ERROR(answer);

        // Nothing is said about it at all: the block is not the engine's
        // business and `password` is not a setting this node declares
        const auto said = reported(root);
        for (const auto &line : said) {
            INFO(line);
            REQUIRE(line.find("password") == Text::npos);
        }

        // AND THE POINT OF THE CASE: the setting does not come back in the
        // open, because nothing unsealed it
        const auto &config = (*answer)["pipeline"]["components"]
                                      [json::ArrayIndex(0)]["config"];
        REQUIRE_FALSE(config.isMember("password"));
    }

    SECTION("the single-component form loads it, and returns no plain value") {
        json::Value root(json::objectValue);
        json::Value component =
            R"({"id": "a", "provider": "rocketride.webhook"})"_json;
        component["config"] = sealedOnly();
        root["component"] = component;

        auto answer = validatePipelineOrComponent(root);
        REQUIRE_NO_ERROR(answer);
        REQUIRE_FALSE((*answer)["component"]["config"].isMember("password"));
        // The block itself is returned where it sat
        REQUIRE((*answer)["component"]["config"].isMember("secureParameters"));
    }

    SECTION("a listed setting WITH a value beside it is returned as it was sent") {
        // Not refused - nothing is missing - and not altered: the block is
        // ignored, and the value that was in the open stays in the open,
        // exactly as the caller sent it. Validate neither seals nor unseals
        json::Value root(json::objectValue);
        json::Value component =
            R"({"id": "a", "provider": "rocketride.webhook"})"_json;
        auto config = sealedOnly();
        config["password"] = "k-in-the-open";
        component["config"] = config;
        root["component"] = component;

        auto answer = validatePipelineOrComponent(root);
        REQUIRE_NO_ERROR(answer);

        const auto &returned = (*answer)["component"]["config"];
        REQUIRE(returned["password"].asString() == "k-in-the-open");
        // The block is still there, untouched: this validate does not rewrite
        // a stored config
        REQUIRE(returned.isMember("secureParameters"));
        REQUIRE(returned["secureParameters"]["token"].asString()
                == "an-opaque-stored-token");
    }
}

TEST_CASE("store::validatePipeline::invokesIValidator") {
    SECTION("reports IValidator ConfigError attributed to component id") {
        json::Value root = R"({
            "pipeline": {
                "schema": 2,
                "source": "webhook_1",
                "version": 1,
                "components": [
                    {"id": "webhook_1", "provider": "rocketride.webhook", "config": {}},
                    {"id": "parse_1", "provider": "rocketride.parse", "config": {},
                     "input": [{"lane": "tags", "from": "webhook_1"}]},
                    {"id": "extract_data_1", "provider": "rocketride.extract_data",
                     "config": {},
                     "input": [{"lane": "text", "from": "parse_1"}]},
                    {"id": "chunker_1", "provider": "rocketride.chunker",
                     "config": {"strategy": "sentence",
                                "sentence": {"chunk_size": 100, "chunk_overlap": 200}},
                     "input": [{"lane": "documents", "from": "extract_data_1"}]},
                    {"id": "response_1", "provider": "rocketride.response", "config": {},
                     "input": [{"lane": "documents", "from": "chunker_1"}]}
                ]
            }
        })"_json;

        auto answer = validatePipelineOrComponent(root);
        REQUIRE_NO_ERROR(answer);
        REQUIRE((*answer)["errors"].isArray());
        REQUIRE((*answer)["errors"].size() == 1);
        const auto &err = (*answer)["errors"][json::ArrayIndex(0)];
        REQUIRE(err["id"].asString() == "chunker_1");
        REQUIRE(Text{err["message"].asString()}.contains("chunk_overlap"));

        // Input config is echoed unchanged
        const auto &cfg = (*answer)["pipeline"]["components"]
                                   [json::ArrayIndex(3)]["config"];
        REQUIRE(cfg["sentence"]["chunk_size"].asInt() == 100);
        REQUIRE(cfg["sentence"]["chunk_overlap"].asInt() == 200);
    }

    SECTION("collects IValidator warnings under warnings[] with component id") {
        json::Value req = R"({
            "pipeline": {
                "schema": 2,
                "source": "webhook_1",
                "version": 1,
                "components": [
                    {"id": "webhook_1", "provider": "rocketride.webhook", "config": {}},
                    {"id": "fs_1", "provider": "rocketride.db_firestore", "config": {},
                     "control": [{"classType": "database", "from": "webhook_1"}]}
                ]
            }
        })"_json;

        auto answer = validatePipelineOrComponent(req);
        REQUIRE_NO_ERROR(answer);
        REQUIRE((!(*answer).isMember("errors") || (*answer)["errors"].empty()));
        REQUIRE((*answer)["warnings"].isArray());
        bool foundWarning = false;
        for (const auto &warn : (*answer)["warnings"]) {
            if (warn["id"].asString() == "fs_1" &&
                Text{warn["message"].asString()}.contains(
                    "collection is recommended")) {
                foundWarning = true;
            }
        }
        REQUIRE(foundWarning);
    }

    SECTION("skips IValidator for components unreachable from source") {
        json::Value root = R"({
            "pipeline": {
                "schema": 2,
                "source": "webhook_1",
                "version": 1,
                "components": [
                    {"id": "webhook_1", "provider": "rocketride.webhook", "config": {}},
                    {"id": "response_1", "provider": "rocketride.response", "config": {},
                     "input": [{"lane": "text", "from": "webhook_1"}]},
                    {"id": "orphan_chunker", "provider": "rocketride.chunker",
                     "config": {"strategy": "sentence",
                                "sentence": {"chunk_size": 100, "chunk_overlap": 200}}}
                ]
            }
        })"_json;

        auto answer = validatePipelineOrComponent(root);
        REQUIRE_NO_ERROR(answer);
        REQUIRE((!(*answer).isMember("errors") || (*answer)["errors"].empty()));
    }

    SECTION("repeated validation is idempotent for sources without source.mode") {
        json::Value root = R"({
            "pipeline": {
                "schema": 2,
                "source": "discord_1",
                "version": 1,
                "components": [
                    {"id": "discord_1", "provider": "rocketride.discord", "config": {}}
                ]
            }
        })"_json;

        auto first = validatePipelineOrComponent(root);
        REQUIRE_NO_ERROR(first);
        REQUIRE((!(*first).isMember("errors") || (*first)["errors"].empty()));
        REQUIRE((*first)["pipeline"]["components"][json::ArrayIndex(0)]["config"]
                       ["mode"]
                           .asString() == "Source");

        // Re-validating the returned pipeline carries synthesized "mode": "Source"
        // and must still validate cleanly without an unknown-key error.
        auto second = validatePipelineOrComponent(*first);
        REQUIRE_NO_ERROR(second);
        REQUIRE((!(*second).isMember("errors") || (*second)["errors"].empty()));

        // A non-synthesized invalid "mode" value is still rejected.
        json::Value bogus = root;
        bogus["pipeline"]["components"][json::ArrayIndex(0)]["config"]["mode"] =
            "bogus";
        auto bad = validatePipelineOrComponent(bogus);
        REQUIRE_NO_ERROR(bad);
        REQUIRE((*bad)["errors"].isArray());
        REQUIRE_FALSE((*bad)["errors"].empty());
    }
}
