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
 * 5. If a component has a "config.secureParameters", it must be an object
 *    with a "secure" array and a "token" string. The config object itself
 *    is the root of the stored tree, so the encrypted section lives there.
 * 6. If a component has a "config.type", it must be a string. Validate and
 *    the run path both WRITE this field when it is absent (the provider's
 *    name) and read it as text thereafter, so a stored one of another type
 *    is refused here rather than carried into every reader of it.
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

    // [Rule 6] A "type" at the config root must be TEXT.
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
    // Only an OBJECT is worth a pointer here: every use below asks it for a
    // member, and isMember on a value that is not an object throws - inside
    // a noexcept function, which ends the process. A component's shape is
    // checked before this runs, but its `parameters` is not part of that
    // check, and validate runs at every START as well as at validate, so a
    // stored pipeline whose parameters is a string reached this on a run
    const auto *params = config.isMember("parameters")
                                 && config["parameters"].isObject()
                             ? &config["parameters"]
                             : nullptr;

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
    // Read rather than reach in, for the same two reasons as the encrypt: a
    // wrong-typed read throws inside a noexcept function, and the non-const
    // operator[] would ADD a null `id` or `config` to a component that has
    // none - validate must not alter what it echoes back
    if (!component.isObject())
        return APERR(Ec::InvalidParam, "Component must be an object");

    Text id = component.lookup<Text>("id");
    if (!component.isMember("config") || !component["config"].isObject())
        return APERR(Ec::InvalidParam, "Component", id,
                     "missing 'config' object");

    auto &config = component["config"];

    // The config object is the root of the stored tree (path-addressed:
    // a root leaf sits directly under it, a branch leaf under its branch
    // block), so the encrypted section lives there and every secure path
    // resolves from there
    if (auto ccode = decryptSection(config, overwrite))
        return APERR(ccode, "Component", id, "config:", ccode.message());

    return {};
}

/**
 * @brief Decrypts secure parameters in a specific component of the pipeline
 * configuration.
 *
 * @param section A reference to the component config object, the root of
 * the path-addressed stored tree.
 * @param overwrite If true, existing parameters will be overwritten with
 *                  the decrypted secure values.
 * @return An Error object.
 */
Error PipelineConfig::decryptSection(json::Value &section,
                                     bool overwrite) noexcept {
    if (!section.isMember("secureParameters")) return {};

    // The block's shape is checked before anything indexes it. json::Value's
    // operator[] THROWS on a non-object, this function is noexcept, and a
    // throw out of a noexcept function is std::terminate - so a config whose
    // block is a string or an array ended the process that read it, rather
    // than failing the config. validateSecureParameters checks the same shape
    // (and is the reason this went unnoticed), but validatePipeline collects
    // that error and calls decrypt() anyway (validate_pipeline.cpp:279-285),
    // so the check has to be here too, where the indexing happens
    const auto &secureParams = section["secureParameters"];
    if (!secureParams.isObject())
        return APERR(Ec::InvalidParam, "'secureParameters' must be an object");
    if (!secureParams["secure"].isArray())
        return APERR(Ec::InvalidParam,
                     "'secureParameters.secure' must be an array");
    if (!secureParams["token"].isString())
        return APERR(Ec::InvalidParam,
                     "'secureParameters.token' must be a string");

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

    // The decoded content is read by member name, so it must be an object
    if (!secureValues->isObject())
        return APERR(Ec::InvalidParam,
                     "'secureParameters.token' must hold an object");

    // Restore secure parameters into the config parameters
    for (const auto &jname : secureNames) {
        // Validate the secure name to be a string and exist in the secure
        // values
        Text name = jname.isString() ? jname.asString() : Text{};
        if (!name)
            return APERR(Ec::InvalidParam,
                         "'secureParameters.secure' array items must be "
                         "non-empty strings");
        if (!secureValues->isMember(name))
            return APERR(Ec::InvalidParam,
                         "'secureParameters.token' object must contain the "
                         "secure value of",
                         _ts("'", name, "'"));

        // Update the parameter with the decrypted secure value if
        // necessary - at its nested position, the name being its path
        if (overwrite || !findNested(section, name))
            setNested(section, name, (*secureValues)[name]);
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

    for (auto &component : components()) {
        // Check the structure first so decrypting never reads a malformed
        // section
        if (auto ccode = validateComponent(component)) return ccode;
        if (auto ccode = decryptComponent(component)) return ccode;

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
    // READ, NEVER REACH IN. Two reasons, and both were faults:
    //
    // operator[] on a value of the wrong type throws, and a throw inside a
    // noexcept function is std::terminate - `config["type"]` on a config
    // that is text, or asString() on a type that is an array, took the
    // process down.
    //
    // And the NON-CONST operator[] INSERTS what it does not find: reading
    // `config["type"]` on a config without one added `"type": null` to the
    // caller's own config, which validate then echoed back as its
    // `converted` pipeline. Saving that pipeline gave a config holding a key
    // no node accepts, and 108 of 178 node types refused to start from it.
    // lookup reads without reaching in
    if (!component.isObject())
        return APERR(Ec::InvalidParam, "Component must be an object");

    Text id = component.lookup<Text>("id");
    if (!component.isMember("config") || !component["config"].isObject())
        return APERR(Ec::InvalidParam, "Component", id,
                     "missing 'config' object");

    auto &config = component["config"];

    // Get the type of the service, then the provider when there is none
    auto type = config.lookup<Text>("type");
    if (!type) type = component.lookup<Text>("provider");
    // If neither type nor provider is specified, return an error
    if (!type)
        return APERR(Ec::InvalidParam, "Component", id,
                     "must have a 'type' or 'provider' specified");

    // Get the service definition for the service type
    auto def = IServices::getServiceDefinition(type);
    if (!def) return {};

    // The config object is the root of the stored tree: every registered
    // secure path resolves from it, so a secret under an unselected
    // branch block (kept in the file) is lifted as well
    return encryptSection(*def, config);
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
        // An empty secret stays in the tree as stored: listed, the server
        // (which never decrypts) would read the setting as holding a value
        if (isEmptyValue(*value)) continue;

        // Store the secure parameter name and value (flat, by path)
        secureNames.append(name);
        secureValues[name] = *value;
        // Remove the secure parameter from its nested position
        removeNested(section, name);
    }

    // If we have secure parameters, encrypt them and add to the config
    if (!secureNames.empty()) {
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
    } else if (section.isMember("secureParameters")) {
        // Nothing to protect. A block from an earlier save goes once every
        // path it lists is back in the tree, which the decrypt that runs
        // first does: so a pipe saved with an empty secret listed is
        // unlisted by a save. A block the decrypt could not open (its paths
        // absent) is kept as it is, never dropped with the secrets in it
        const auto *listed = findNested(section, "secureParameters.secure");
        bool restored = listed && listed->isArray();
        if (restored) {
            for (const auto &name : *listed) {
                if (!name.isString() || !findNested(section, name.asString())) {
                    restored = false;
                    break;
                }
            }
        }
        if (restored) section.removeMember("secureParameters");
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

}  // namespace engine::store::pipeline
