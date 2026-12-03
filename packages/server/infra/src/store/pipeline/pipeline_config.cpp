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

#include <infra.h>

#include <cmath>
#include <limits>

namespace rocketride::store::pipeline {

PipelineConfig::PipelineConfig(json::Value root) noexcept : m_root(std::move(root)) {}

/**
 * @brief Sets the root JSON value for the pipeline configuration.
 */
void PipelineConfig::setRoot(json::Value root) noexcept {
    m_root = std::move(root);
    m_sourcePos = 0;
    m_targetConfig = {};
}

/**
 * @brief Validates the structure and contents of a pipeline configuration JSON
 * object.
 *
 * This function ensures that a given JSON object describing a pipeline is
 * valid. It performs the following validation rules:
 *
 * Validation Rules:
 *   1. Root must be a JSON object.
 *   2. Must contain a "pipeline" object.
 *   3. "pipeline.source" must be a string.
 *   4. "pipeline.components" must be an array of objects.
 *   5. Each component must have a unique string "id".
 *   6. Each component must have a string "provider".
 *   7. Each component must have an object "config".
 *   8. If a component has a "config.profile", it must be a string, and
 *      the corresponding section under config must exist and be an object.
 *   9. If a component has an "input" array:
 *        - Each entry must be an object.
 *        - Must contain a string "lane".
 *        - Must contain a string "from" that matches a known component id.
 *  10. If a component has a "control" array:
 *        - Each entry must be an object.
 *        - Must contain a string "classType".
 *        - Must contain a string "from".
 *  11. The value of "pipeline.source" must reference a valid component id.
 *  12. The value of each "lane" in component inputs must match one of
 *      rocketride::store::Binder::MethodNames.
 *  13. "pipeline.schema" must be a number with an integer value of at
 *      least 2: 2 and 2.0 are the marker; 2.5, 1, "2" and true are not.
 *      The engine reads one
 *      pipeline shape and nothing converts an older one, so a pipeline
 *      saved without the marker is refused rather than run on a guess.
 *      A task carries no marker of its own: in a task file
 *      this member is at config.pipeline.schema.
 *
 * @return Error
 */
Error PipelineConfig::validate(bool sourceRequired) noexcept {
    // [Rule 1] Check that the root is a JSON object
    if (!m_root.isObject())
        return APERR(Ec::InvalidParam, "Pipeline config must be an object");

    // [Rule 2] Check that there is a 'pipeline' object
    if (!m_root.isMember("pipeline") || !m_root["pipeline"].isObject())
        return APERR(Ec::InvalidParam, "'pipeline' is missing or invalid");

    auto &pipeline = m_root["pipeline"];

    // [Rule 13] THE PIPELINE SAYS WHICH SHAPE IT IS IN, and there is only
    // one. `schema: 2` is a member of the PIPELINE object, at its root
    // beside `components`, so in a task file it is read at
    // config.pipeline.schema - never at the task's root, which carries no
    // marker of its own.
    //
    // Required because nothing converts an older shape any more: the engine
    // reads one format, so a pipeline that does not say it is in that
    // format cannot be run on a guess. The sentence says what to add.
    //
    // A NUMBER WITH AN INTEGER VALUE OF AT LEAST 2, TESTED BY ITS STORED
    // TYPE. A later format raises the number, and every format from 2 on is
    // read here. `2` and `2.0` are one JSON number: a reader in JavaScript
    // cannot tell them apart, while a reader in Python keeps 2.0 a float, so
    // one .pipe file sent from the two SDKs must be one pipeline here. The
    // reader stores a literal written with a fraction or an exponent (2.0,
    // 2e0) as a realValue and a plain integer literal as an intValue or a
    // uintValue (jsoncpp.cpp Reader::decodeNumber); an integer literal beyond
    // the uint64 range is decoded as a double too. Only the three NUMBER
    // types are admitted, a real when finite and whole. true (booleanValue),
    // "2" (stringValue) and null (nullValue) are refused by their type before
    // any accessor could read them as a number: an integer accessor reads
    // `true` as 1.
    //
    // AND THE VALUE IS COMPARED IN THE WIDEST TYPE, never through asInt().
    // asInt() asserts for a uintValue above the int range (jsoncpp.cpp
    // Value::asInt, "LargestUInt out of Int range"), so `"schema":
    // 4294967298` would have reached that assertion instead of a verdict.
    // Comparing as the largest integer of each signedness cannot wrap and
    // cannot assert, and 2 is representable in both
    //
    // AND THE MEMBER IS READ WITHOUT BEING CREATED. `pipeline` is a
    // non-const reference, so `pipeline["schema"]` took the non-const
    // operator[] - resolveReference, which INSERTS a null member when there
    // is none (jsoncpp_ext.ipp, jsoncpp.cpp). That wrote `"schema": null`
    // into a pipeline this function was asked only to CHECK, and it made
    // the isMember test that followed unreachable, since the member always
    // existed by the time it was asked.
    //
    // A const reference takes the other overload, which returns the null
    // singleton for a member that is not there and inserts nothing - so an
    // absent marker is a nullValue, which no branch below admits, and the
    // pipeline comes out of a refused validate exactly as it went in
    const json::Value &readOnly = pipeline;
    const json::Value &marker = readOnly["schema"];
    // The marker rule, in one place: a number with an integer value, at least 2
    const auto isFormatMarker = [](const json::Value &value) noexcept -> bool {
        switch (value.type()) {
            case json::intValue:
                return value.asLargestInt() >= 2;
            case json::uintValue:
                return value.asLargestUInt() >= 2;
            case json::realValue: {
                // 2.0 and 2e0 are stored as reals: whole and at least 2 is the
                // marker. The upper bound refuses an infinity (NaN fails the
                // first comparison), and floor() tells a fraction from a whole
                const double real = value.asDouble();
                return real >= 2.0 &&
                       real <= std::numeric_limits<double>::max() &&
                       std::floor(real) == real;
            }
            default:
                // bool, string, null, array, object: no number at all
                return false;
        }
    };
    const bool marked = isFormatMarker(marker);
    // THE SERVER'S OWN WORDS, copied from its source rather than written
    // again here: ai.modules.task.pipeline.FORMAT_MARKER_MISSING. The
    // server checks this first on every path it owns - both doors of
    // validate, a start, a restart, a publish, an app deploy, and the task
    // file it stamps - so this sentence is what an author meets only on the
    // paths the engine owns alone (a loader's beginLoad, a hand-made task
    // file). Two wordings for one refusal would have been a difference
    // without a distinction, read by the same person
    if (!marked)
        return APERR(Ec::InvalidParam,
                     "This pipeline was saved without its format marker: add \"schema\": 2 to the pipeline");

    // [Rule 14] Optional pipeline.avoidMocks must be a boolean (or null/absent)
    // so downstream stack hashing never sees unsupported values.
    const json::Value &avoidMocks = readOnly["avoidMocks"];
    if (!avoidMocks.isNull() && !avoidMocks.isBool())
        return APERR(Ec::InvalidParam, "'pipeline.avoidMocks' must be a boolean");

    // `pipeline.version` IS NO LONGER READ. It said which of several shapes
    // a pipeline was in, and the engine converted the older ones; nothing
    // converts now, so the member means nothing. A pipeline may still carry
    // one - plenty do, and rewriting them is not this change's business -
    // and it is ignored rather than refused

    // [Rule 4] Ensure 'pipeline.components' is an array of objects
    if (!pipeline.isMember("components") || !pipeline["components"].isArray())
        return APERR(Ec::InvalidParam,
                     "'pipeline.components' must be an array");

    // Component ids seen so far, mapped to their array position.
    std::unordered_map<Text, json::ArrayIndex> ids;

    // Validate structure of each component
    for (json::Value::ArrayIndex pos = 0; pos < components().size(); ++pos) {
        auto &component = components()[pos];

        // The component's own structure: see validateComponent
        if (auto ccode = validateComponent(component)) return ccode;

        // Each component id must be unique across the pipeline
        Text id = component["id"].asString();
        if (!ids.emplace(id, pos).second)
            return APERR(Ec::InvalidParam, "Duplicate component", id);
    }

    Text sourceId = pipeline.lookup<Text>("source");
    if (sourceRequired || sourceId) {
        // [Rule 3] Ensure 'pipeline.source' exists and is a non-empty string
        if (!hasSource())
            return APERR(Ec::InvalidParam,
                         "'pipeline.source' must be a non-empty string");

        // [Rule 11] Final validation: Ensure pipeline.source references a known
        // component
        if (auto it = ids.find(sourceId); it != ids.end())
            m_sourcePos = it->second;
        else
            return APERR(
                Ec::InvalidParam,
                "'pipeline.source' references unknown component id:", sourceId);
    }

    // [Rule 9–10, 12] Now reprocess components to validate 'input' and
    // 'control' arrays
    for (const auto &component : components()) {
        Text id = component["id"].asString();

        // [Rule 9] Validate 'input' connections if present
        if (component.isMember("input")) {
            const auto &inputs = component["input"];
            if (!inputs.isArray())
                return APERR(Ec::InvalidParam, "Component", id,
                             "input must be an array");

            for (const auto &input : inputs) {
                if (!input.isObject())
                    return APERR(Ec::InvalidParam, "Component", id,
                                 "input entries must be objects");

                Text lane = input.lookup<Text>("lane");
                if (!input.isMember("lane") || !input["lane"].isString() ||
                    !lane)
                    return APERR(Ec::InvalidParam, "Component", id,
                                 "input 'lane' must be a non-empty string");

                // [Rule 12] Ensure 'lane' is a valid method name
                if (std::find(Binder::MethodNames.begin(),
                              Binder::MethodNames.end(),
                              lane) == Binder::MethodNames.end())
                    return APERR(Ec::InvalidParam, "Component", id,
                                 "input has unknown lane", lane);

                Text from = input.lookup<Text>("from");
                if (!input.isMember("from") || !input["from"].isString() ||
                    !from)
                    return APERR(Ec::InvalidParam, "Component", id,
                                 "input 'from' must be a non-empty string");

                if (!ids.count(from))
                    return APERR(
                        Ec::InvalidParam, "Component", id,
                        "input references unknown component id:", from);
            }
        }

        // [Rule 10] Validate 'control' connections if present
        if (component.isMember("control")) {
            const auto &controls = component["control"];
            if (!controls.isArray())
                return APERR(Ec::InvalidParam, "Component", id,
                             "control must be an array");

            for (const auto &control : controls) {
                if (!control.isObject())
                    return APERR(Ec::InvalidParam, "Component", id,
                                 "control entries must be objects");

                if (!control.isMember("classType") ||
                    !control["classType"].isString() ||
                    !control["classType"].asString())
                    return APERR(
                        Ec::InvalidParam, "Component", id,
                        "control 'classType' must be a non-empty string");

                Text from = control.lookup<Text>("from");
                if (!control.isMember("from") || !control["from"].isString() ||
                    !from)
                    return APERR(Ec::InvalidParam, "Component", id,
                                 "control 'from' must be a non-empty string");

                if (!ids.count(from))
                    return APERR(
                        Ec::InvalidParam, "Component", id,
                        "control references unknown component id:", from);
            }
        }
    }

    if (!hasSource()) return {};

    // Sometimes these are missing if the user didn't configure the source.
    // A NULL counts as missing: validate itself used to write one (it read
    // the field with an accessor that inserts), so stored pipelines carry
    // them, and leaving a null in place would hand the node nothing where it
    // reads a type
    if (!sourceConfig().isMember("mode")) sourceConfig()["mode"] = "Source";
    if (!sourceConfig().isMember("type") || sourceConfig()["type"].isNull())
        sourceConfig()["type"] = source()["provider"];

    return {};
}

/**
 * @brief Validates the structure and contents of a pipeline component
 *        configuration JSON object.
 *
 * @details This function ensures that a given JSON object describing
 *          a pipeline component is valid. It performs the following validation
 * rules:
 *
 * 1. A component must have a string "id".
 * 2. A component must have a string "provider".
 * 3. A component must have an object "config".
 * 4. If a component has a "config.profile", it must be a string, and
 *    the branch block stored under that value, when present, must be an
 *    object (the config is path-addressed: a selector's branch block
 *    nests under the branch VALUE).
 * 5. If a component has a "config.type", it must be a string. Validate and
 *    the run path both WRITE this field when it is absent (the provider's
 *    name) and read it as text thereafter, so a stored one of another type
 *    is refused here rather than carried into every reader of it. A null
 *    counts as absent, because validate itself used to write one.
 *
 * @param component a pipeline component configuration JSON object.
 * @return Error
 */
Error PipelineConfig::validateComponent(const json::Value &component) noexcept {
    // [Rule 1-5] Validate basic structure of each component
    if (!component.isObject())
        return APERR(Ec::InvalidParam, "Component must be an object");

    // [Rule 1] Check that the component has a string "id"
    Text id = component.lookup<Text>("id");
    if (!component.isMember("id") || !component["id"].isString() || !id)
        return APERR(Ec::InvalidParam,
                     "Component 'id' must be a non-empty string");

    // [Rule 2] Check for "provider" string
    if (!component.isMember("provider") || !component["provider"].isString() ||
        !component["provider"].asString())
        return APERR(Ec::InvalidParam, "Component", id,
                     "'provider' must be a non-empty string");

    // [Rule 3] Check for "config" object
    if (!component.isMember("config") || !component["config"].isObject())
        return APERR(Ec::InvalidParam, "Component", id,
                     "missing 'config' object");

    const auto &config = component["config"];

    // [Rule 4] If a "profile" is specified, ensure it exists as a subsection
    if (config.isMember("profile")) {
        Text profileName = config.lookup<Text>("profile");
        if (!config["profile"].isString() || !profileName)
            return APERR(Ec::InvalidParam, "Component", id,
                         "config 'profile' must be a non-empty string");

        if (config.isMember(profileName) && !config[profileName].isObject())
            return APERR(Ec::InvalidParam, "Component", id,
                         "config missing profile object",
                         _ts("'", profileName, "'"));
    }

    // THE SEALED BLOCK IS NOT READ AT ALL ANY MORE, neither opened,
    // checked, refused nor warned about. Nothing in the engine seals a
    // value and nothing opens one, so a `secureParameters` block a stored
    // pipeline still carries means nothing here: it is left exactly where
    // it sits and ignored, and the node's own view drops it.
    //
    // Two refusals used to live here - the block's SHAPE (an object, with a
    // `secure` array and a `token` string) and a setting listed as sealed
    // with no plain value beside it. Both are gone with all six of their
    // call sites. A REQUIRED setting that has no value anywhere is
    // refused, but by the ordinary required-value check, which is not about
    // sealed blocks and never was; an optional one with no value resolves
    // to nothing, as it always did

    // [Rule 5] A "type" at the config root must be TEXT.
    //
    // Both forms of validate, and the run path, write this field when it is
    // absent - the provider's name - and every reader of it afterwards
    // reads it as text. A stored one of another type was carried straight
    // through instead: it reached a node's config as a list or an object
    // where a string was meant, and a reader using a type-safe accessor saw
    // an EMPTY type, which is the same as none and so behaves as though the
    // field had never been written. That is a pipeline that was accepted
    // and then quietly does the wrong thing, which is worse than one
    // refused where the person editing it can see why.
    //
    // AN EMPTY STRING, AND A NULL, are deliberately still accepted. Only a
    // wrong TYPE is refused here, because either of those is a value some
    // stored pipeline already carries, and refusing one would stop a
    // pipeline that loads today over a field nothing has complained about.
    // The profile rule above refuses its own empty string because a profile
    // names a block that must exist, and an empty name cannot.
    //
    // The NULL is not hypothetical, which is why it is named rather than
    // left to the isString() test. Until the validate fix that landed with
    // this rule's sibling, validate READ config["type"] with an accessor
    // that inserts what it does not find, so it wrote `"type": null` into
    // the converted pipeline that the documentation tells a caller to save.
    // Stored pipelines holding a null type therefore exist, and they start:
    // a null resolves wherever `type` is a schema leaf. A null is treated as
    // ABSENT below, and written as the provider's name, which is what an
    // absent one has always been given
    if (config.isMember("type") && !config["type"].isNull()
        && !config["type"].isString())
        return APERR(Ec::InvalidParam, "Component", id,
                     "config 'type' must be a string");

    return {};
}

/**
 * @brief Whether or not the source of the pipeline specified.
 */
bool PipelineConfig::hasSource() const noexcept {
    return m_root["pipeline"].isMember("source") &&
           m_root["pipeline"]["source"].isString() &&
           m_root["pipeline"]["source"].asString();
}

/**
 * @brief Provides the configuration of the target endpoint for the pipeline.
 */
json::Value &PipelineConfig::targetConfig() noexcept {
    if (m_targetConfig) return m_targetConfig;

    // Set the configuration for a null service
    m_targetConfig = R"(
        {
            "key": "rocketride.null://*",
            "name": "Null endpoint",
            "type": "rocketride.null",
            "mode": "target",
            "parameters": {},
            "pipeline": {}
        }
    )"_json;

    // Find the remote
    auto remoteComponent = std::find_if(
        components().begin(), components().end(),
        localfcn(const json::Value &component) {
            return component.lookup<Text>("provider") == "remote";
        });

    if (remoteComponent != components().end()) {
        // Pre-process the pipeline configuration with remote component
        json::Value remotePipeline;

        auto python = localfcn {
            // Get pyhton function that processes the pipeline configuration
            // with the simplified remote pipeline configuration
            // to a full specified pipeline configuration to process by the
            // local and remote hosts.
            py::module remoteModule = py::module::import("nodes.remote.client");
            py::function preparePipeline = remoteModule.attr("preparePipeline");

            py::dict pyPipeline =
                python::pyjson::jsonToDict(root()["pipeline"]);

            // Get a full specified pipeline configuration
            py::dict pyRemotePipeline = preparePipeline(pyPipeline);

            // Put this prepared remoted pipeline configuration into the service
            // entry
            remotePipeline = std::move(python::pyjson::dictToJson(pyRemotePipeline));
        };
        if (auto ccode = callPython(python))
            // Skip error for now
            // return ccode;
            LOG(Always, ccode);

        // Update the pipeline configuration
        m_targetConfig["pipeline"] = remotePipeline;

    } else {
        // Put the pipeline configuration into the service entry
        m_targetConfig["pipeline"] = root()["pipeline"];
    }
    return m_targetConfig;
}

/**
 * @brief Adds the error or the warning to the specified configuration root.
 */
void PipelineConfig::addError(json::Value &root, const Error &ccode,
                              TextView id) noexcept {
    // The root is where the caller's own JSON is: it may hold anything under
    // these names, and append() on a value that is not an array throws -
    // inside a noexcept function, so it ended the process. A caller's
    // `errors` or `warnings` of the wrong type is REPLACED by the list this
    // function needs: the diagnostics are the validator's to write, and a
    // caller that sent something else sent nothing worth keeping
    if (!root.isObject()) return;

    TextView memberName = ccode == Ec::Warning ? "warnings" : "errors";
    if (!root.isMember(memberName) || !root[memberName].isArray())
        root[memberName] = json::Value(json::ValueType::arrayValue);

    json::Value err;
    if (id) err["id"] = id;
    err["ccode"] = ccode.plat();
    err["message"] = ccode.message();

    root[memberName].append(err);
}

/**
 * @brief Adds the error or the warning to the pipeline configuration root.
 */
void PipelineConfig::addError(const Error &ccode, TextView id) noexcept {
    addError(m_root, ccode, id);
}

}  // namespace rocketride::store::pipeline
