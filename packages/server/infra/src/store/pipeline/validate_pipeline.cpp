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

namespace rocketride::store::pipeline {

ErrorOr<json::Value> validatePipeline(json::Value root) noexcept;
ErrorOr<json::Value> validateComponent(json::Value root) noexcept;

namespace {

/**
 * @brief The stub job config validate opens endpoints with, under a new
 *        random task id (one is required).
 */
json::Value validateJobConfig() noexcept {
    json::Value jobConfig = R"({
        "type": "pipeline",
        "nodeId": "d24eca5f-apag-4029-aa90-75fd61fd856e",
        "config": {
            "keystore": "kvsfile://data/keystore.json",
            "service": {}
        }
    })"_json;
    jobConfig["taskId"] = _ts(Uuid::create());
    return jobConfig;
}

/**
 * @brief Clears the monitor's errors and warnings before a node is checked.
 */
void resetMonitor() noexcept {
    if (::rocketride::config::monitor()) MONITOR(reset);
}

/**
 * @brief Hands each error and warning the monitor collected to `add`.
 */
template <typename Add>
void collectMonitor(Add &&add) noexcept {
    if (!::rocketride::config::monitor()) return;
    for (auto &error : MONITOR(errors)) add(error);
    for (auto &warning : MONITOR(warnings)) add(warning);
}

/**
 * @brief Opens the rocketride.null target, in config mode and stackOnly, that
 *        a node's global is validated against.
 */
ErrorOr<ServiceEndpoint> openValidateTarget(
    const json::Value &jobConfig) noexcept {
    const json::Value nullConfig = R"({
        "key": "rocketride.null://Null",
        "name": "Null endpoint",
        "type": "rocketride.null",
        "mode": "target",
        "parameters": {}
    })"_json;
    return IServiceEndpoint::getTargetEndpoint(
        {.jobConfig = jobConfig,
         .taskConfig = jobConfig["config"],
         .serviceConfig = nullConfig,
         .openMode = OPEN_MODE::CONFIG,
         .stackOnly = true});
}

/**
 * @brief Validates one node as a filter: makes its global on `endpoint` and
 *        runs its IValidator.validateConfig.
 *
 * @details The node's own faults, from validateConfig and from the monitor,
 * go to `add`. Shared by validateComponent and validatePipeline, so a fix to
 * one path reaches the other.
 *
 * @return The error making the node's global; nothing was validated then.
 */
template <typename Add>
Error validateFilterNode(const IPipeType &pipeType, ServiceEndpoint &endpoint,
                         Add &&add) noexcept {
    resetMonitor();
    auto global =
        Factory::make<IServiceFilterGlobal>(_location, pipeType, endpoint);
    if (!global) return global.ccode();
    if (auto ccode = (*global)->validateConfig()) add(ccode);
    collectMonitor(add);
    return {};
}

/// The strings in a JSON list, in order, each once
std::vector<Text> wiringNames(const json::Value &list) noexcept {
    std::vector<Text> names;
    if (!list.isArray()) return names;
    for (const auto &item : list) {
        if (!item.isString()) continue;
        Text name = item.asString();
        if (!_anyOf(names, name)) names.push_back(std::move(name));
    }
    return names;
}

/// Whether a list of lanes holds the lane; a "*" in it matches any lane
bool wiringMatches(const std::vector<Text> &lanes, const Text &lane) noexcept {
    return _anyOf(
        lanes, [&](const Text &name) { return name == "*" || name == lane; });
}

/// A list of names for a message, or the given words when it is empty
Text wiringList(const std::vector<Text> &names, const char *none) noexcept {
    return names.empty() ? Text{none} : string::concat(names, ", ");
}

/// A service's "lanes" map: each lane it takes, with the lanes it produces
/// from it. Read through a const reference, so a missing map adds nothing
const json::Value &wiringLanes(
    const IServices::ServiceDefinition &def) noexcept {
    return def.serviceDefinition["lanes"];
}

/// The lanes a service takes: its map's keys, less the "_source" one
std::vector<Text> wiringTaken(const json::Value &lanes) noexcept {
    std::vector<Text> taken;
    if (!lanes.isObject()) return taken;
    for (const auto &key : lanes.getMemberNames())
        if (!key.empty() && key[0] != '_') taken.push_back(key);
    return taken;
}

/// The lanes a service produces: every lane its map lists as an output
std::vector<Text> wiringProduced(const json::Value &lanes) noexcept {
    std::vector<Text> produced;
    if (!lanes.isObject()) return produced;
    for (const auto &outputs : lanes)
        for (auto &lane : wiringNames(outputs))
            if (!_anyOf(produced, lane)) produced.push_back(std::move(lane));
    return produced;
}

/// A component's provider, and its service when it has one
struct WiringNode {
    Text provider;
    IServices::ServiceDefinitionPtr def = nullptr;
};

/// Each component's node, by component id
using WiringNodes = std::unordered_map<Text, WiringNode>;

//-----------------------------------------------------------------------------
// THE GATE THESE THREE RELY ON, stated because it is not visible from here.
//
// checkProviders, checkControls and checkInputs read a component's id and
// provider, and each control and input entry's fields, WITHOUT asking their
// type. That is safe only because validateWiring runs on a pipeline that
// PipelineConfig::validate has already accepted, and validate enforces every
// shape they read: each component is an object with a non-empty string id and
// provider and an object config, and `input` and `control` are arrays of
// objects whose lane and from are non-empty strings.
//
// A caller that reaches these without that gate hands them arbitrary JSON,
// and a wrong-typed read throws inside a noexcept function - which is
// std::terminate, not an error. If validateWiring ever gains a second caller,
// it needs the gate or these three need their own checks.
//-----------------------------------------------------------------------------

/// The components the three rules judge: every one but a note
/// (PipelineConfig::isNote), which names no service and is wired to nothing.
/// The one place a note is passed over, so no rule excepts it by itself
std::vector<const json::Value *> wiringComponents(
    PipelineConfig &pipeline) noexcept {
    std::vector<const json::Value *> judged;
    for (const auto &component : pipeline.components())
        if (!PipelineConfig::isNote(component)) judged.push_back(&component);
    return judged;
}

/// Rule 1: each provider is a service on this engine
WiringNodes checkProviders(PipelineConfig &pipeline) noexcept {
    WiringNodes nodes;
    for (const auto *entry : wiringComponents(pipeline)) {
        const auto &component = *entry;
        Text id = component["id"].asString();
        Text provider = component["provider"].asString();
        auto def = IServices::getServiceDefinition(provider);
        if (!def)
            pipeline.addError(
                APERR(Ec::InvalidParam,
                      _ts("Component ", id, " names provider ", provider,
                          ", which is not a service on this engine; use a "
                          "provider from the service catalog")),
                id);
        nodes[id] = {provider, def ? *def : nullptr};
    }
    return nodes;
}

/// Rule 2: each control entry sits on the node being called, so its
/// classType is one of that node's classes
void checkControls(PipelineConfig &pipeline, WiringNodes &nodes) noexcept {
    for (const auto *entry : wiringComponents(pipeline)) {
        const auto &component = *entry;
        if (!component.isMember("control")) continue;
        Text id = component["id"].asString();
        const auto &node = nodes[id];
        if (!node.def) continue;

        auto classes = wiringNames(node.def->classType);
        for (const auto &control : component["control"]) {
            Text classType = control["classType"].asString();
            if (_anyOf(classes, classType)) continue;
            pipeline.addError(
                APERR(Ec::InvalidParam,
                      _ts("Component ", id, " control from ",
                          control["from"].asString(), " has classType ",
                          classType, ", which is not a class of ",
                          node.provider, " (", wiringList(classes, "none"),
                          "); a control entry goes on the node being called, "
                          "with from naming the node that calls it")),
                id);
        }
    }
}

/// Rule 3: each input's lane is one its upstream node produces and its own
/// node takes. A node with no lanes takes any lane, since tools connect
/// through control. A "*" in a node's lanes matches any lane, and so will a
/// "*" wire once the shape check accepts one
void checkInputs(PipelineConfig &pipeline, WiringNodes &nodes) noexcept {
    for (const auto *entry : wiringComponents(pipeline)) {
        const auto &component = *entry;
        if (!component.isMember("input")) continue;
        Text id = component["id"].asString();
        const auto &node = nodes[id];

        for (const auto &input : component["input"]) {
            Text lane = input["lane"].asString();
            Text from = input["from"].asString();
            if (lane == "*") continue;

            const auto &source = nodes[from];
            if (source.def) {
                auto produced = wiringProduced(wiringLanes(*source.def));
                if (!wiringMatches(produced, lane))
                    pipeline.addError(
                        APERR(Ec::InvalidParam,
                              _ts("Component ", id, " input from ", from,
                                  " is on lane ", lane, ", which ",
                                  source.provider,
                                  " does not produce; it produces ",
                                  wiringList(produced, "no lanes"))),
                        id);
            }

            if (!node.def || wiringLanes(*node.def).empty()) continue;
            auto taken = wiringTaken(wiringLanes(*node.def));
            if (!wiringMatches(taken, lane))
                pipeline.addError(
                    APERR(Ec::InvalidParam,
                          _ts("Component ", id, " input from ", from,
                              " is on lane ", lane, ", which ", node.provider,
                              " does not take; it takes ",
                              wiringList(taken, "no lanes"))),
                    id);
        }
    }
}

/**
 * @brief Checks a pipeline against the services it names.
 *
 * @details PipelineConfig::validate checks the pipeline's shape. It also runs
 * before every run, so it leaves these checks out. This pass runs only for
 * validate: it adds errors and never stops a run. It reports every fault, each
 * on the component at fault, by the canvas's own rules.
 *
 * @param pipeline A pipeline that passed PipelineConfig::validate.
 */
void validateWiring(PipelineConfig &pipeline) noexcept {
    auto nodes = checkProviders(pipeline);
    checkControls(pipeline, nodes);
    checkInputs(pipeline, nodes);
}

/**
 * @brief Runs each reachable non-custom component's IValidator.validateConfig
 *        under OPEN_MODE::CONFIG, collecting errors and warnings.
 *
 * Uses a single rocketride.null target endpoint with stackOnly=true so source
 * endpoints (Python or C++) are never opened live during validation.
 *
 * Unlike validateComponent, a source is checked here only as a filter global,
 * and skipped when its provider has none. That is on purpose: this pass opens
 * no source endpoint at all, only the one shared null target, so validating a
 * pipeline never starts a source's own endpoint code. A source's endpoint
 * config is checked when the component is validated alone
 * (validateComponent).
 */
void validatePipelineComponents(PipelineConfig &pipeline, bool sourceHadMode,
                                bool sourceHadType) noexcept {
    if (!pipeline.hasSource()) return;

    const auto sourceId = pipeline.source()["id"].asString();
    auto stack =
        store::computePipelineStack(pipeline.root()["pipeline"], sourceId);
    if (!stack) return;

    std::unordered_set<std::string> reached;
    reached.reserve(stack->components.size());
    for (const auto &entry : stack->components) reached.insert(entry.id);

    const auto components = wiringComponents(pipeline);
    if (components.empty()) return;

    const auto jobConfig = validateJobConfig();

    ServiceEndpoint endpoint;
    util::Guard endEp{[] {}, [&] {
        if (endpoint) endpoint->endEndpoint();
    }};

    for (const auto *component : components) {
        const auto id = (*component)["id"].asString();
        if (!reached.count(id)) continue;

        const auto provider = (*component)["provider"].asString();

        auto defVal = IServices::getServiceDefinition(provider);
        if (!defVal) continue;
        if (IServices::isCustomService(provider)) continue;
        if (!Factory::findFactory(IServiceFilterGlobal::FactoryType, provider))
            continue;

        if (!endpoint) {
            auto opened = openValidateTarget(jobConfig);
            if (!opened) {
                pipeline.addError(opened.ccode());
                return;
            }
            endpoint = std::move(*opened);
        }

        // Copy config so IPipeType / IValidator cannot mutate pipeline.root(),
        // and strip source "mode"/"type" when PipelineConfig::validate
        // synthesized them (including on repeated validation of a returned
        // pipeline whose source carries synthesized "mode": "Source").
        json::Value config = component->isMember("config")
                                 ? (*component)["config"]
                                 : json::Value{json::objectValue};
        if (id == sourceId) {
            if (!sourceHadMode ||
                (config.isMember("mode") && config["mode"].isString() &&
                 iText{config["mode"].asString()} == "source"))
                config.removeMember("mode");
            if (!sourceHadType) config.removeMember("type");
        }
        auto pipeType =
            IPipeType{id, (*defVal)->capabilities, provider, provider, config};

        if (auto ccode = validateFilterNode(
                pipeType, endpoint,
                [&](const Error &error) { pipeline.addError(error, id); }))
            pipeline.addError(ccode, id);
    }
}

}  // namespace

/**
 * @brief Validates and encrypts a pipeline or component configuration.
 *
 * @details This function can validate either an entire pipeline
 * or a single component configuration. Validation includes the following steps:
 * 1. Validation of the pipeline or component configuration structure.
 * 2. If the configuration structure is valid, the source endpoint and
 *    the global filters are created and validated using self-implemented
 *    validateConfig methods.
 *
 * Nothing is decrypted or re-encrypted: the engine no longer seals a
 * pipeline's secrets, so a config is validated as stored and echoed as sent.
 *
 * @param root The root JSON value of the pipeline or component configuration.
 * @example Pipeline configuration
 * ```json
 * {
 *   "pipeline": {
 *     "source": "source_1",
 *     "components": [
 *       {
 *         "id": "source_1",
 *         "provider": "rocketride.aws",
 *         "config": {
 *           ...
 *         },
 *         ...
 *       },
 *       {
 *         "id": "chat_t",
 *         "provider": "rocketride.llm_openai",
 *         "config": {
 *           ...
 *         },
 *         ...
 *        },
 *        ...
 *     ]
 *   }
 * }
 * ```
 * @example Component configuration
 * ```json
 * {
 *   "component": {
 *     {
 *       "id": "chat_t",
 *       "provider": "rocketride.llm_openai",
 *       "config": {
 *         ...
 *       },
 *       ...
 *     }
 *   }
 * }
 * ```
 * @return ErrorOr<json::Value>
 */
ErrorOr<json::Value> validatePipelineOrComponent(json::Value root) noexcept {
    // THE REQUEST'S OWN SHAPE FIRST. isMember() is not a safe question to ask
    // of an arbitrary value: it resolves through json::Value::find, which
    // asserts objectValue or nullValue, and this build compiles jsoncpp with
    // exceptions, so asking it of a string or a list THROWS. A throw inside
    // noexcept is std::terminate, and this function is the first thing a
    // validate request reaches - so a request body that is not an object
    // used to kill the process serving it, and every task hosted there
    if (!root.isObject())
        return APERR(Ec::InvalidParam,
                     "The request must be an object holding a 'pipeline' or a "
                     "'component'");

    return root.isMember("component") ? validateComponent(std::move(root))
                                      : validatePipeline(std::move(root));
}

/**
 * @brief Validates a pipeline configuration.
 *
 * @param root
 * @return ErrorOr<json::Value>
 */
ErrorOr<json::Value> validatePipeline(json::Value root) noexcept {
    // Snapshot whether the source originally carried "mode" / "type" before
    // PipelineConfig::validate(false) synthesizes them onto sourceConfig()
    bool sourceHadMode = false;
    bool sourceHadType = false;
    if (root.isObject() && root.isMember("pipeline") &&
        root["pipeline"].isObject() && root["pipeline"].isMember("components") &&
        root["pipeline"]["components"].isArray()) {
        const auto &pipeObj = root["pipeline"];
        const std::string explicitSource =
            pipeObj.isMember("source") && pipeObj["source"].isString()
                ? pipeObj["source"].asString()
                : std::string{};
        for (const auto &comp : pipeObj["components"]) {
            if (!comp.isObject() || !comp.isMember("id") ||
                !comp["id"].isString() || !comp.isMember("config") ||
                !comp["config"].isObject())
                continue;
            const auto &cfg = comp["config"];
            const bool isSource =
                !explicitSource.empty()
                    ? comp["id"].asString() == explicitSource
                    : (cfg.isMember("mode") && cfg["mode"].isString() &&
                       iText{cfg["mode"].asString()} == "source");
            if (isSource) {
                sourceHadMode = cfg.isMember("mode");
                sourceHadType =
                    cfg.isMember("type") && !cfg["type"].isNull();
                break;
            }
        }
    }

    // Wrap the root JSON in a PipelineConfig object
    store::pipeline::PipelineConfig pipeline(std::move(root));

    // Validate pipeline configuration, collect the error if any. Only a
    // pipeline of the right shape is checked against its services
    //
    // A FAILED VALIDATE STOPS HERE. It used to be collected and the walks
    // below ran anyway, on components validate had just rejected: a list
    // where an id or a provider belongs, or text where a config belongs,
    // then threw inside a noexcept function and took the process down. The
    // run path has always returned on this error (task/pipe/pipeline.cpp:203
    // returns before its own decrypt), which is why use() refuses the same
    // input safely and only validate crashed
    if (auto ccode = pipeline.validate(false)) {
        pipeline.addError(ccode);
        return pipeline.root();
    }

    validateWiring(pipeline);
    validatePipelineComponents(pipeline, sourceHadMode, sourceHadType);

    // NOTHING IS SEALED OR OPENED HERE ANY MORE. This reply used to carry the
    // pipeline with its secrets sealed into a token: the engine decrypted the
    // stored block and encrypted it again on the way out. No host ever stored
    // that reply, so the sealing protected nothing it was meant to - and a
    // secret that should not sit in a pipeline belongs in a connection.
    // The engine neither seals a value nor opens one anywhere now, so there
    // is nothing here to refuse about one either: a block a stored pipeline
    // still carries is left where it sits and ignored
    //
    // Return the root JSON of the pipeline configuration, as it stands
    return pipeline.root();
}

/**
 * @brief Validates a single component configuration.
 *
 * @param root
 * @return ErrorOr<json::Value>
 */
ErrorOr<json::Value> validateComponent(json::Value root) noexcept {
    // The root is an object: its caller checked, and operator[] below would
    // throw on anything else
    if (!root.isObject())
        return APERR(Ec::InvalidParam,
                     "The request must be an object holding a 'component'");

    // Get the component from the root JSON
    auto &component = root["component"];
    if (!component.isObject())
        return APERR(Ec::InvalidParam, "Component must be an object");

    // A FAILED VALIDATE STOPS HERE, and does not go on to be walked. The
    // error used to be collected and the component walked anyway, its fields
    // read as though they had been checked - a wrong-typed one threw inside
    // noexcept and took down the process and every task in it.
    //
    // THIS RETURN IS LOAD-BEARING for everything below it: the walks that
    // follow read a component's fields as though their shapes had been
    // checked, which is true only because a failed check stops here.
    //
    // The gate carried one more refusal until the sealed block stopped
    // being read at all: a setting that existed ONLY as a sealed value. It
    // is gone with the rest of that reading, and no refusal replaces it
    // here - a stored block is ignored, and a setting with no value
    // anywhere is refused where every required setting is
    if (auto ccode = PipelineConfig::validateComponent(component)) {
        PipelineConfig::addError(root, ccode);
        return root;
    }

    // Get the component info
    auto id = component["id"].asString();
    auto provider = component["provider"].asString();
    auto &config = component["config"];
    auto defVal = IServices::getServiceDefinition(provider);
    // If the definition is failed, we cannot continue
    if (!defVal) return defVal.ccode();
    auto &def = *defVal.value();

    // A caller's own node has no factory on this engine: as in the pipeline
    // form, only the schema checks and the encryption apply
    if (IServices::isCustomService(provider)) return root;

    // A stub job config, still needed to create the endpoint: validate opens
    // one in config mode to run the node's own validateConfig
    const auto jobConfig = validateJobConfig();

    // The node's faults, from its validateConfig and from the monitor
    const auto add = [&](const Error &error) {
        PipelineConfig::addError(root, error, id);
    };

    // Check if the component is a source endpoint
    if (config.lookup<Text>("mode").lowerCase() == "source" ||
        def.classType.isArray() && _anyOf(def.classType, "source")) {
        // Sometimes these are missing if the user didn't configure the
        // source. A NULL counts as missing here too: validate used to write
        // one itself, so stored pipelines carry them (see the type rule in
        // pipeline_config.cpp)
        if (!config.isMember("mode")) config["mode"] = "Source";
        if (!config.isMember("type") || config["type"].isNull())
            config["type"] = provider;

        // Reset errors and warnings from the monitor
        resetMonitor();

        // Create and open in the config mode the source endpoint
        auto endpoint = IServiceEndpoint::getSourceEndpoint(
            {.jobConfig = jobConfig,
             .taskConfig = jobConfig["config"],
             .serviceConfig = config,
             .openMode = OPEN_MODE::CONFIG,
             .stackOnly = true});
        // If it fails, we cannot continue
        if (!endpoint) return endpoint.ccode();

        // Validate the source endpoint configuration and collect the error
        if (auto ccode = endpoint->validateConfig(false)) add(ccode);

        // Collect errors and warnings sent to the monitor during the check
        collectMonitor(add);

    } else {
        // Gather all the context info to the factory arguments
        auto pipeType =
            IPipeType{id, def.capabilities, provider, provider, config};

        // Create and open in the config mode the target endpoint
        auto endpoint = openValidateTarget(jobConfig);
        // If it fails, we cannot continue
        if (!endpoint) return endpoint.ccode();

        // Make the node's global and validate its configuration, the same
        // check validatePipeline runs on each component
        if (auto ccode = validateFilterNode(pipeType, *endpoint, add))
            return ccode;
    }

    return root;
}

}  // namespace rocketride::store::pipeline
