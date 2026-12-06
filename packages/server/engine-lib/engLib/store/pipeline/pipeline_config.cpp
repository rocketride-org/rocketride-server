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

#include <engLib/eng.h>

namespace engine::store::pipeline {

namespace {

/**
 * @brief The definition a component's secure block is sealed and opened by.
 *
 * Its config.type when that names a service, else its provider. The encrypt
 * and the decrypt look it up the same way: a name restored by one definition
 * and not lifted by the other would come back in plain text (F26). A
 * config.type that names no service (a node's own "type" setting, a stale
 * value) no longer leaves the component with no definition at all.
 *
 * @param component A pipeline component.
 * @return The definition, or null when neither names a service.
 */
IServices::ServiceDefinitionPtr componentDefinition(
    const json::Value &component) noexcept {
    const auto &config = component["config"];
    for (const auto *value : {&config["type"], &component["provider"]}) {
        if (!value->isString() || !value->asString()) continue;
        if (auto def = IServices::getServiceDefinition(value->asString()))
            return *def;
    }
    return nullptr;
}

/**
 * @brief One selector a leaf sits under: the selector's path, the branch the
 * leaf needs, and the branch an absent selector stands for (its default).
 */
struct BranchStep {
    Text selector;
    Text branch;
    Text fallback;
};

/**
 * @brief Finds a leaf path among a resolved schema's properties, with the
 * selectors it sits under.
 *
 * A branch block sits beside its selector (the selector's parent path plus
 * the branch name). A leaf listed in every branch is hoisted to the
 * selector's own level and appears in each branch with that path, so a
 * branch counts only for a leaf whose path lies inside its block.
 *
 * @param properties The resolved "properties" array of a level.
 * @param path The leaf's dotted path.
 * @param steps Filled with the selectors the leaf sits under.
 * @return Whether the leaf was found.
 */
bool findLeafSteps(const json::Value &properties, const Text &path,
                   std::vector<BranchStep> &steps) noexcept {
    if (!properties.isArray()) return false;
    for (const auto &field : properties) {
        if (!field.isObject()) continue;
        if (field["path"].isString() && field["path"].asString() == path)
            return true;

        // A grouped subsection: its children carry their own paths
        if (field["properties"].isArray() && !field.isMember("enum")) {
            if (findLeafSteps(field["properties"], path, steps)) return true;
            continue;
        }

        // A selector: each branch's properties, under the branch block
        const auto &branches = field["enum"];
        if (!branches.isObject() || !field["path"].isString()) continue;
        Text selector = field["path"].asString();
        auto dot = selector.find_last_of('.');
        Text parent = dot == Text::npos ? Text{} : selector.substr(0, dot + 1);
        Text fallback =
            field["default"].isString() ? field["default"].asString() : Text{};
        for (const auto &branch : branches.getMemberNames()) {
            auto depth = steps.size();
            if (path.startsWith(_ts(parent, Text{branch}, ".")))
                steps.push_back({selector, Text{branch}, fallback});
            if (findLeafSteps(branches[branch]["properties"], path, steps))
                return true;
            steps.resize(depth);
        }
    }
    return false;
}

/**
 * @brief Whether a node's config selects every branch a secret path sits
 * under; an absent selector stands for its default branch.
 */
bool onSelectedBranch(IServices::ServiceDefinitionPtr def,
                      const json::Value &section, const Text &path) noexcept {
    std::vector<BranchStep> steps;
    const auto &schema = def->serviceSchema;
    if (!findLeafSteps(schema["properties"], path, steps)) return false;
    for (const auto &step : steps) {
        const auto *value = findNested(section, step.selector);
        Text chosen = value && value->isString() ? Text{value->asString()}
                                                 : step.fallback;
        if (chosen != step.branch) return false;
    }
    return true;
}

/**
 * @brief The secret path a bare listed name stands for, in a pipe saved
 * before the path-addressed stored tree (plan 5.6.2).
 *
 * The engine before it kept a node's secrets in its profile block, listed by
 * the field's short name ("password"); the converter lifts that block to the
 * config root unchanged (task_convert.py OWNED_KEYS), so the name reaches the
 * decrypt bare while the node now declares the secret at a branch or group
 * path ("userpass.password"). The name stands for the one secret path whose
 * last segment it is; when several are, for the one on the branches the
 * config selects. A name the node declares as a plain setting, or drops or
 * moves to a connection (its legacy block), stands for none: restoring it
 * would hand the node an unknown key or echo it in plain text.
 *
 * @param def The node's service definition.
 * @param section The component config, the root of the stored tree.
 * @param name The listed name, undotted.
 * @return The path, or empty when the name stands for none.
 */
/**
 * @brief How a listed name's shape disagrees with the node's declarations,
 * empty when it does not.
 *
 * Two shapes, mirror images of one another, both left behind when a node's
 * settings are regrouped after a pipe was saved (#3764):
 *   - the node declares secret leaves UNDER this path, so the pipe sealed one
 *     object where the node now reads members of it;
 *   - the node declares a secret object leaf ABOVE this path, so the pipe
 *     sealed a member where the node now reads the object.
 * Restoring either means following the declaration into the sealed value,
 * member by member, which is F47's work. Until then a decrypt refuses such a
 * name instead of dropping it: the value is still wanted, and the next save
 * rebuilds the block from the config alone, erasing the token that holds it.
 *
 * @param def The node's service definition.
 * @param name The listed name.
 * @return A phrase naming the disagreement, for the refusal; empty if none.
 */
Text mismatchedShape(IServices::ServiceDefinitionPtr def,
                     const Text &name) noexcept {
    const auto below = _ts(name, ".");
    for (const auto &[declared, type] : def->secureParameters) {
        if (type != PARAM_TYPE::SECURE) continue;
        if (declared.startsWith(below))
            return _ts("which this node now declares members of, such as '",
                       declared, "',");
        if (name.startsWith(_ts(declared, ".")))
            return _ts("which this node now declares as part of one setting, '",
                       declared, "',");
    }
    return {};
}

Text bareNamePath(IServices::ServiceDefinitionPtr def,
                  const json::Value &section, const Text &name) noexcept {
    // A plain setting of that path is the node's own, never a secret's
    std::vector<BranchStep> steps;
    const auto &schema = def->serviceSchema;
    if (findLeafSteps(schema["properties"], name, steps)) return {};

    // A key the node dropped, or moved to a connection, stays sealed
    const auto &definition = def->serviceDefinition;
    const auto &legacy = definition["legacy"];
    if (legacy["credential"].isObject() && legacy["credential"].isMember(name))
        return {};
    if (legacy["dropped"].isArray())
        for (const auto &dropped : legacy["dropped"])
            if (dropped.isString() && dropped.asString() == name) return {};

    // The secret paths it is the last segment of
    std::vector<Text> candidates;
    for (const auto &[path, type] : def->secureParameters) {
        if (type != PARAM_TYPE::SECURE) continue;
        auto dot = path.find_last_of('.');
        if (dot == Text::npos || path.substr(dot + 1) != name) continue;
        candidates.push_back(path);
    }

    // Several: the one on the branches the config selects
    if (candidates.size() > 1) {
        std::vector<Text> selected;
        for (const auto &path : candidates)
            if (onSelectedBranch(def, section, path)) selected.push_back(path);
        candidates = _mv(selected);
    }
    return candidates.size() == 1 ? candidates.front() : Text{};
}

/**
 * @brief Decrypts a component's secure block with the given definition,
 * naming the component in an error.
 */
Error decryptWith(json::Value &component, IServices::ServiceDefinitionPtr def,
                  bool overwrite) noexcept {
    Text id = component["id"].asString();
    auto &config = component["config"];

    // The config object is the root of the stored tree (path-addressed:
    // a root leaf sits directly under it, a branch leaf under its branch
    // block), so the encrypted section lives there and every secure path
    // resolves from there
    if (auto ccode = PipelineConfig::decryptSection(def, config, overwrite))
        return APERR(ccode, "Component", id, "config:", ccode.message());

    return {};
}

}  // namespace

PipelineConfig::PipelineConfig(json::Value root) noexcept : m_root(_mv(root)) {}

/**
 * @brief Sets the root JSON value for the pipeline configuration.
 */
void PipelineConfig::setRoot(json::Value root) noexcept {
    m_root = _mv(root);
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
 *      engine::store::Binder::MethodNames.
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

    // Get the pipeline version
    int version = 0;
    if (pipeline.isMember("version")) {
        if (!pipeline["version"].isInt())
            return APERR(Ec::InvalidParam,
                         "'pipeline.version' must be a number");

        version = pipeline["version"].asInt();

        if (!(1 <= version && version <= IServices::VERSION))
            return APERR(Ec::InvalidParam, "'pipeline.version' is unsupported");
    }

    // [Rule 4] Ensure 'pipeline.components' is an array of objects
    if (!pipeline.isMember("components") || !pipeline["components"].isArray())
        return APERR(Ec::InvalidParam,
                     "'pipeline.components' must be an array");

    // Component ids seen so far, mapped to their array position.
    std::unordered_map<Text, json::ArrayIndex> ids;

    // Validate structure of each component
    for (json::Value::ArrayIndex pos = 0; pos < components().size(); ++pos) {
        auto &component = components()[pos];

        // [Rule 5–7] Validate basic structure of each component
        if (auto ccode = validateComponent(component)) return ccode;

        // Upgrade component if needed
        if (auto ccode = upgradeComponent(component, version)) return ccode;

        // [Rule 5] Check that the component's "id" is unique
        Text id = component["id"].asString();
        if (!ids.emplace(id, pos).second)
            return APERR(Ec::InvalidParam, "Duplicate component", id);
    }

    // Update the pipeline version to the latest once all components are
    // upgraded
    pipeline["version"] = IServices::VERSION;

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

    // Sometimes these are missing if the user didn't configure the source
    if (!sourceConfig().isMember("mode")) sourceConfig()["mode"] = "Source";
    if (!sourceConfig().isMember("type"))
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
 * 5. If a component has a "config.secureParameters", it must be an object
 *    with a "secure" array and a "token" string. The config object itself
 *    is the root of the stored tree, so the encrypted section lives there.
 *
 * @param component a pipeline component configuration JSON object.
 * @return Error
 */
Error PipelineConfig::validateComponent(const json::Value &component) noexcept {
    // [Rule 1–5] Validate basic structure of each component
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

    // [Rule 5] Check for the "secureParameters" object at the config root
    if (auto ccode = validateSecureParameters(config))
        return APERR(ccode, "Component", id, "config:", ccode.message());

    return {};
}

/**
 * @brief Validates the structure of the secure parameters if the section
 * contains them.
 *
 * @details This function ensures that a given JSON section has the valid secure
 * parameters. It performs the following validation rules:
 *
 * 5. If a section has a "secureParameters", it must be an object
 *    with a "secure" array and a "token" string.
 *
 * @param section a pipeline component config JSON object.
 * @return Error
 */

Error PipelineConfig::validateSecureParameters(
    const json::Value &section) noexcept {
    if (!section.isMember("secureParameters")) return {};

    // [Rule 5] Check for "secureParameters" object
    const auto &secureParams = section["secureParameters"];
    if (!secureParams.isObject())
        return APERR(Ec::InvalidParam, "'secureParameters' must be an object");

    if (!secureParams.isMember("secure") || !secureParams["secure"].isArray())
        return APERR(Ec::InvalidParam,
                     "'secureParameters' must have a 'secure' array");

    if (!secureParams.isMember("token") || !secureParams["token"].isString())
        return APERR(Ec::InvalidParam,
                     "'secureParameters' must have a 'token' string");

    return {};
}

/**
 * @brief Upgrades the component configuration to the latest version if needed.
 *
 * @details This function checks the version of the component configuration
 *          and performs necessary upgrades to ensure compatibility with
 *          the latest expected structure.
 *
 * @param component a pipeline component configuration JSON object.
 * @param version the pipeline services version for upgrade checks.
 * @return Error
 */
Error PipelineConfig::upgradeComponent(json::Value &component,
                                       int version) noexcept {
    Text id = component["id"].asString();
    Text provider = component["provider"].asString();
    auto &config = component["config"];
    const auto *params =
        config.isMember("parameters") ? &config["parameters"] : nullptr;

    // The two test-only Outlook services were removed (and "outlook", the
    // provider a version 0 pipeline upgraded to one of them): a pipeline that
    // still names one is refused here, in words that say so, rather than
    // as a provider this engine never had. A service type is found without
    // regard to case, so the refusal is too ("Outlook-Enterprise")
    if (provider == iTextView("outlook") ||
        provider == iTextView("outlook-enterprise") ||
        provider == iTextView("outlook-personal"))
        return APERR(Ec::InvalidParam,
                     _ts("Component ", id, " names provider ", provider,
                         ": the Outlook Enterprise and Outlook Personal "
                         "sources were removed; remove the component "
                         "from the pipeline"));

    // Upgrade the component configuration based on its version
    if (version < 1) {
        if (params &&
            (provider == "gmail" || provider == "google-drive" ||
             provider == "ms-onedrive" ||
             provider == "slack" || provider == "llm_vertex") &&
            params->isMember("authType")) {
            auto authType = params->lookup<Text>("authType");

            if (authType == "service" || authType == "enterprise")
                provider += "-enterprise";
            else if (authType == "user" || authType == "personal")
                provider += "-personal";

            component["provider"] = provider;
            if (config.isMember("type")) config["type"] = provider;
        }
    }

    // Graph nodes were renamed when they moved onto the graph base class, so
    // pipelines saved with the old provider still resolve to the new service.
    if (version < 2) {
        if (provider == "tool_falkordb") {
            component["provider"] = "graph_falkordb";
            if (config.isMember("type")) config["type"] = "graph_falkordb";
        } else if (provider == "db_neo4j") {
            component["provider"] = "graph_neo4j";
            if (config.isMember("type")) config["type"] = "graph_neo4j";
        }
    }

    return {};
}

/**
 * @brief Decrypts secure parameters in the pipeline configuration.
 *
 * This function iterates through all components in the pipeline configuration,
 * decrypts secure parameters if they exist, and restores them into the
 * component config tree at their registered paths.
 *
 * @param overwrite If true, existing parameters will be overwritten with
 *                  the decrypted secure values.
 * @return An Error object.
 */
Error PipelineConfig::decrypt(bool overwrite /*= false*/) noexcept {
    for (auto &component : components()) {
        if (auto ccode = decryptComponent(component, overwrite)) return ccode;
    }
    return {};
}

/**
 * @brief Decrypts secure parameters in a specific component of the pipeline
 * configuration.
 *
 * @param component A reference to a JSON object representing the component
 * configuration.
 * @param overwrite If true, existing parameters will be overwritten with
 *                  the decrypted secure values.
 * @return An Error object.
 */
Error PipelineConfig::decryptComponent(json::Value &component,
                                       bool overwrite) noexcept {
    // The node's definition says which listed names may come back: only a
    // path it still declares secret (F26), looked up as encryptComponent
    // looks it up. A type the engine does not know restores none
    return decryptWith(component, componentDefinition(component), overwrite);
}

/**
 * @brief Decrypts secure parameters in a specific component of the pipeline
 * configuration.
 *
 * Only a listed name the node's definition still declares secret is put
 * back (F26). A name the node no longer declares (its key moved to a
 * connection, or the setting was dropped) stays sealed in the token: it is
 * never restored into the config, so a later encrypt, which lifts only the
 * declared names, can never hand it back in plain text, and the node's own
 * resolve never meets an unknown key.
 *
 * A bare name from a pipe saved before the path-addressed stored tree
 * ("password", now declared at "userpass.password") is put back at the
 * secret path it stands for (bareNamePath), so such a pipe keeps its key; a
 * later encrypt lists it by that path. A name listed at its own path is put
 * back first, so it wins over a bare one standing for the same path.
 *
 * @param def The node's service definition; null restores nothing.
 * @param section A reference to the component config object, the root of
 * the path-addressed stored tree.
 * @param overwrite If true, existing parameters will be overwritten with
 *                  the decrypted secure values.
 * @return An Error object.
 */
/**
 * @brief Why a sealed name cannot be put back where the node reads it.
 *
 * Empty for a name the restore places (one the node declares secret at that
 * path) and for a name the node does not declare at all: a key its conversion
 * dropped is ignored on purpose, and saying so would turn every converted pipe
 * into an error. What is left is a name the node DOES declare something about
 * and the restore cannot place, which neither decrypt site may skip in
 * silence: the next save rebuilds the block from the config alone, so the
 * token holding the only copy of the value is erased by it.
 *
 * @param def The node's service definition; null places nothing.
 * @param name The sealed name.
 * @return A phrase for the refusal, or empty.
 */
Text PipelineConfig::unplaceableSecureName(IServices::ServiceDefinitionPtr def,
                                           const Text &name) noexcept {
    if (!def) return {};

    // The ordinary case: declared secret at its own path, so it is placed
    auto declared = def->secureParameters.find(name);
    if (declared != def->secureParameters.end() &&
        declared->second == PARAM_TYPE::SECURE)
        return {};

    // The object boundary moved under the pipe's feet (F47)
    if (auto shape = mismatchedShape(def, name)) return shape;

    // Still a setting of this node, no longer marked secret
    std::vector<BranchStep> steps;
    if (declared != def->secureParameters.end() ||
        findLeafSteps(def->serviceSchema["properties"], name, steps))
        return _ts("which this node declares but no longer marks secret");

    // Not declared at all: dropped, and ignored on purpose
    return {};
}

Error PipelineConfig::decryptSection(IServices::ServiceDefinitionPtr def,
                                     json::Value &section,
                                     bool overwrite) noexcept {
    if (!section.isMember("secureParameters")) return {};

    const auto &secureParams = section["secureParameters"];
    const auto &secureNames = secureParams["secure"];
    Text token = secureParams["token"].asString();

    // Decode and decrypt the secure parameters
    auto encryptedValues = crypto::base64Decode(token);
    if (!encryptedValues) return encryptedValues.ccode();

    auto decryptedValues = crypto::paramTokenDecrypt(*encryptedValues);
    if (!decryptedValues) return decryptedValues.ccode();

    // Plain DATA, never the vars subsystem: a secure value is returned exactly
    // as stored. Parsed with the vars-bootstrapping parse(), the decrypted
    // content's %name% / $ENV[...] was expanded against this process's own
    // environment, which parameter content must never reach. A secret that
    // literally contains those sequences now comes back byte for byte.
    auto secureValues = json::parseData(decryptedValues->toTextView());
    if (!secureValues) return secureValues.ccode();

    // Where each listed value goes back: (listed name, path). A name the
    // node declares secret at that path first, then a bare one at the path
    // it stands for
    std::vector<std::pair<Text, Text>> restores, bareRestores;
    for (const auto &jname : secureNames) {
        // Validate the secure name to be a string
        Text name = jname.isString() ? jname.asString() : Text{};
        if (!name)
            return APERR(Ec::InvalidParam,
                         "'secureParameters.secure' array items must be "
                         "non-empty strings");

        // Only a path the node still declares secret comes back (F26)
        if (!def) continue;
        auto declared = def->secureParameters.find(name);
        if (declared != def->secureParameters.end() &&
            declared->second == PARAM_TYPE::SECURE) {
            restores.emplace_back(name, name);
            continue;
        }

        // A bare name from before the path-addressed tree, at the secret
        // path it stands for. Tried BEFORE the shape test below, because a
        // bare name standing for a leaf inside a branch block looks exactly
        // like a container from the outside: db_arango seals the bare
        // `token` for the declared `token.token`, where `token` is the
        // selector's branch, not an object the node reads members of
        if (!name.contains("."))
            if (auto path = bareNamePath(def, section, name)) {
                bareRestores.emplace_back(name, _mv(path));
                continue;
            }

        // A name whose SHAPE no longer matches the declarations: the node
        // declares members under this path (it was one secret object leaf
        // when the pipe was saved), or it declares an object leaf this name
        // is a member of. Either way the value is still wanted and the
        // restore cannot yet follow the declaration (F47), so it is refused
        // out loud rather than dropped in silence: the next save rebuilds
        // the block from the config alone and would erase the token that
        // still holds the value
        if (auto shape = mismatchedShape(def, name); shape)
            return APERR(Ec::InvalidParam, "'secureParameters.secure' lists",
                         _ts("'", name, "'"), shape,
                         "so its value cannot be put back where this node "
                         "reads it. Enter the value again and save the "
                         "pipeline; saving without it drops the stored value");

        // A path the node still declares, but no longer marks secret: the
        // value is still the node's own setting, so it comes back (#3761).
        // The next save leaves it in plain text, which is what the node's
        // declaration now says it is - the node's author has said this
        // setting is not a secret any more
        std::vector<BranchStep> steps;
        if (declared != def->secureParameters.end() ||
            findLeafSteps(def->serviceSchema["properties"], name, steps))
            restores.emplace_back(name, name);
    }
    // A path the block also lists by itself takes that value, even when
    // asked to overwrite
    for (auto &bare : bareRestores) {
        bool listed = false;
        for (const auto &exact : restores)
            if (exact.second == bare.second) listed = true;
        if (!listed) restores.push_back(_mv(bare));
    }

    // Restore secure parameters into the config tree
    for (const auto &[name, path] : restores) {
        // The listed name must exist in the secure values
        if (!secureValues->isMember(name))
            return APERR(Ec::InvalidParam,
                         "'secureParameters.token' object must contain the "
                         "secure value of",
                         _ts("'", name, "'"));

        // Update the parameter with the decrypted secure value if
        // necessary - at its nested position
        if (overwrite || !findNested(section, path))
            setNested(section, path, (*secureValues)[name]);
    }

    return {};
}

/**
 * @brief Replaces the secure parameter tokens in the pipeline with the values
 * they hold.
 *
 * Decrypts every component the way decrypt() does, restoring each value at
 * its dotted path under the component config and keeping values that are
 * already set, then removes the config's "secureParameters" section. The
 * pipeline then carries plain parameter values, so a process that runs it
 * does not need the key the tokens were encrypted with.
 *
 * A component is opened with the definition the launch will run it as: the
 * launch upgrades a component (validate) before it decrypts, so an older
 * pipe's renamed provider (tool_falkordb is graph_falkordb now) is looked up
 * by its upgraded name here too. The pipe keeps its provider as written; the
 * launch upgrades it as before.
 *
 * @return An Error object.
 */
Error PipelineConfig::resolveSecureParameters() noexcept {
    if (!m_root.isObject() || !m_root.isMember("pipeline") ||
        !m_root["pipeline"].isObject())
        return APERR(Ec::InvalidParam, "'pipeline' is missing or invalid");

    if (!m_root["pipeline"].isMember("components")) return {};
    if (!components().isArray())
        return APERR(Ec::InvalidParam,
                     "'pipeline.components' must be an array");

    // The version the upgrade reads, as validate reads it: none is 0
    const json::Value &pipeline = m_root["pipeline"];
    int version = pipeline["version"].isInt() ? pipeline["version"].asInt() : 0;

    for (auto &component : components()) {
        // Check the structure first so decrypting never reads a malformed
        // section
        if (auto ccode = validateComponent(component)) return ccode;

        // The definition of the component as the launch upgrades it
        json::Value upgraded = component;
        if (auto ccode = upgradeComponent(upgraded, version)) return ccode;
        if (auto ccode =
                decryptWith(component, componentDefinition(upgraded), false))
            return ccode;

        // The encrypted section lives at the config root, the root of the
        // path-addressed stored tree, so that is the one section to drop
        component["config"].removeMember("secureParameters");
    }

    return {};
}

/**
 * @brief Encrypts secure parameters in the pipeline configuration.
 *
 * This function iterates through all components in the pipeline configuration,
 * collects secure parameters, encrypts them, and adds them to the
 * component config under its "secureParameters" section.
 *
 * @return An Error object.
 */
Error PipelineConfig::encrypt() noexcept {
    for (auto &component : components()) {
        if (auto ccode = encryptComponent(component)) return ccode;
    }
    return {};
}

/**
 * @brief Encrypts secure parameters in a specific component of the pipeline
 * configuration.
 *
 * @param component A reference to a JSON object representing the component
 * configuration.
 * @return An Error object.
 */
Error PipelineConfig::encryptComponent(json::Value &component) noexcept {
    Text id = component["id"].asString();
    auto &config = component["config"];

    // Get the type of the service
    auto type = config["type"].asString();
    // If the type is not specified, try to get it from the provider
    if (!type) type = component["provider"].asString();
    // If neither type nor provider is specified, return an error
    if (!type)
        return APERR(Ec::InvalidParam, "Component", id,
                     "must have a 'type' or 'provider' specified");

    // Get the service definition, as the decrypt gets it: the type when it
    // names a service, else the provider
    auto def = componentDefinition(component);
    if (!def) return {};

    // The config object is the root of the stored tree: every registered
    // secure path resolves from it, so a secret under an unselected
    // branch block (kept in the file) is lifted as well
    return encryptSection(def, config);
}

/**
 * @brief Encrypts secure parameters in a specific section of the component
 * configuration.
 *
 * @param def A pointer to a service definition structure.
 * @param section A reference to the component config object, the root of
 * the path-addressed stored tree.
 * @return An Error object.
 */
Error PipelineConfig::encryptSection(IServices::ServiceDefinitionPtr def,
                                     json::Value &section) noexcept {
    // Collect the secure parameters
    json::Value secureNames(json::arrayValue), secureValues(json::objectValue);

    for (const auto &[name, type] : def->secureParameters) {
        // Skip if not secure or not in the config. The name is the leaf's
        // dotted path - a branch secret lives nested in the section
        if (type != PARAM_TYPE::SECURE) continue;
        const auto *value = findNested(section, name);
        if (!value) continue;

        // Store the secure parameter name and value (flat, by path)
        secureNames.append(name);
        secureValues[name] = *value;
        // Remove the secure parameter from its nested position
        removeNested(section, name);
    }

    // If we have secure parameters, encrypt them and add to the config
    if (secureNames) {
        // Encrypt the secure values
        auto encryptedValues =
            crypto::paramTokenEncrypt(secureValues.stringify());
        if (!encryptedValues) return encryptedValues.ccode();

        // Convert the encrypted values to a base64 token
        auto token = crypto::base64Encode(*encryptedValues);

        // Create the secure section with the secure parameters and token
        json::Value secureSection;
        secureSection["secure"] = secureNames;
        secureSection["token"] = token;

        // Add the secure section at the root of the config tree
        section["secureParameters"] = secureSection;
    }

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
            "key": "null://*",
            "name": "Null endpoint",
            "type": "null",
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
            remotePipeline = _mv(python::pyjson::dictToJson(pyRemotePipeline));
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
    TextView memberName = ccode == Ec::Warning ? "warnings" : "errors";
    if (!root.isMember(memberName))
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

}  // namespace engine::store::pipeline
