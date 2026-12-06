// =============================================================================
// MIT License
//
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

#include <cctype>

namespace engine::store {
namespace {
//---------------------------------------------------------------------
/// @details
///		Decrypts the secrets within the service config and puts the
///		hidden token values back at their registered paths. The service
///		config is the root of the path-addressed stored tree: a root
///		leaf sits directly under it, a branch leaf under its branch block,
///		and the encrypted section lives at the root
///	@param[inout] service
///		Service config to decrypt
//---------------------------------------------------------------------
Error decryptParameters(json::Value &service) noexcept {
    // Ge the service configuration information
    auto serviceInfo = IServices::getServiceDefinitionFromService(service);
    if (!serviceInfo) return serviceInfo.ccode();

    // If it doesn't have secure parameters, we are done
    if (!service.isMember("secureParameters")) return {};
    auto &secureSection = service["secureParameters"];

    // Find the token
    Text token;
    if (auto ccode = secureSection.lookupAssign("token", token)) return ccode;
    if (!token) return {};

    // Decode the token
    auto decoded = crypto::base64Decode(token);
    if (!decoded) return decoded.ccode();

    // Decrypt the token
    auto plaintext = crypto::paramTokenDecrypt(*decoded);
    if (!plaintext) return plaintext.ccode();

    // Parse the JSON as plain DATA, never the vars subsystem: a secure value
    // is returned exactly as stored. parse() expanded the decrypted content's
    // %name% / $ENV[...] against this process's own environment, which
    // parameter content must never reach. Twin of
    // PipelineConfig::decryptSection, which parses the same way.
    auto res = json::parseData(plaintext->toTextView());
    if (!res) return res.ccode();
    auto secureValues = *res;

    // Extract each from the config
    std::vector<Text> placed;
    for (auto &param : (*serviceInfo)->secureParameters) {
        // Get the key and flags from the parameter specs
        const auto keyName = param.first;
        const auto type = param.second;

        // Based on the type
        switch (type) {
            case PARAM_TYPE::SECURE: {
                // If this is already defined, we can skip it. This
                // allows us to update passwords, etc - the sealed value is
                // accounted for either way, the config's own winning
                if (findNested(service, keyName)) {
                    placed.push_back(keyName);
                    continue;
                }

                // If it not here either, skip it. The token holds the
                // values flat, keyed by the dotted path
                if (!secureValues.isMember(keyName)) continue;

                // Save it back at its nested position
                setNested(service, keyName, secureValues[keyName]);
                placed.push_back(keyName);
                break;
            }
            default:
                // For other types, ignore it
                continue;
        }
    }

    // Nothing the node still declares is dropped in silence. This loop walks
    // the DECLARATIONS, so a sealed value whose name no longer sits at a
    // declared secret path is never even looked at: a name the node does not
    // declare at all is a dropped key and is ignored, as it must be, but
    // anything else is refused out loud. The next save rebuilds this block
    // from the config alone, so the token is the only copy such a value has
    for (const auto &key : secureValues.getMemberNames()) {
        const Text name{key};
        if (std::find(placed.begin(), placed.end(), name) != placed.end())
            continue;
        if (auto why = pipeline::PipelineConfig::unplaceableSecureName(
                *serviceInfo, name);
            why)
            return APERR(Ec::InvalidParam, "'secureParameters.token' holds",
                         _ts("'", name, "'"), why,
                         "so it is not put back where this node reads it. "
                         "Enter the value again and save; saving without it "
                         "drops the stored value");
    }

    // Remove the secure section now
    service.removeMember("secureParameters");
    return {};
}

//---------------------------------------------------------------------
/// @details
///		Encrypts the secrets within the service config. For secure
///		parameters, it places the values into the secure section under
///		their registered path and removes them from the config tree. The
///		service config is the root of the path-addressed stored tree, so a
///		secret inside a selector branch block - selected or not - is
///		lifted as well as a root one
///	@param[in]	config
///		Endpoint configuration, the service definition is looked up on it
///	@param[inout] service
///		Decrypted service config to encrypt in place
//---------------------------------------------------------------------
Error encryptParameters(IServiceConfig &config, json::Value &service) noexcept {
    json::Value secureNames(json::arrayValue);
    json::Value readonlyNames(json::arrayValue);
    json::Value secretValues;

    // Ge the service configuration information
    auto serviceInfo =
        IServices::getServiceDefinitionFromService(config.serviceConfig);
    if (!serviceInfo) return serviceInfo.ccode();

    // Extract each from the config
    for (auto &param : (*serviceInfo)->secureParameters) {
        // Get the key and flags from the parameter specs
        const auto keyName = param.first;
        const auto type = param.second;

        // If we do not have a value on the input, skip this
        const auto *found = findNested(service, keyName);
        if (!found) continue;

        // Get the value
        auto value = *found;

        // Based on the type
        switch (type) {
            case PARAM_TYPE::SECURE:
                // Remove it from the config (at its nested position)
                removeNested(service, keyName);

                // And add it to the secret names for the UI
                secureNames.append(keyName);
                break;

            default:
                // For other types, ignore it
                continue;
        }

        // Copy it over regardless - flat, keyed by the dotted path
        secretValues[keyName] = value;
    }

    // Encrypt secrets
    auto ciphertext = crypto::paramTokenEncrypt(secretValues.stringify());
    if (!ciphertext) return ciphertext.ccode();

    // Convert into a string
    auto token = crypto::base64Encode(*ciphertext);

    // Create secureSection object
    json::Value secureSection;
    secureSection["readonly"] = readonlyNames;
    secureSection["secure"] = secureNames;
    secureSection["token"] = token;

    // Save it at the root of the config tree
    service["secureParameters"] = secureSection;
    return {};
}

}  // namespace

//------------------------------------------------------------------
/// @details
///		Sets up the configuration of the endpoint
///	@param[in]	jobConfig
///		The overall job information - the complete parsed json file
///	@param[in]	taskConfig
///		The task configuration - the config section of the job
///	@param[in]	serviceConfig
///		The service configuration for the endpoint
//------------------------------------------------------------------
Error IServiceEndpoint::setConfig(const json::Value &_jobConfig,
                                  const json::Value &_taskConfig,
                                  const json::Value &_serviceConfig) noexcept {
    Error ccode;

    // Save these first
    config.jobConfig = _jobConfig;
    config.taskConfig = _taskConfig;
    config.serviceConfig = _serviceConfig;

    // Clear the level - this is setup by the bind
    config.level = 0;

    // Lookup the path that we are supposed to strip off before
    // from the source path before sending it to the target
    config.taskConfig.lookupAssign("commonTargetPath", config.commonTargetPath);
    config.taskConfig.lookupAssign("flatten", config.flatten);

    // Read the common settings from the service itself
    if ((ccode = config.serviceConfig.lookupAssign("name", config.name) ||
                 config.serviceConfig.lookupAssign("key", config.key)))
        return ccode;

    // Get the logical type
    auto logicalType = IServiceEndpoint::getLogicalType(config.serviceConfig);
    if (!logicalType) return logicalType.ccode();
    config.logicalType = *logicalType;

    // Get the logical type
    auto physicalType = IServiceEndpoint::getPhysicalType(config.serviceConfig);
    if (!physicalType) return physicalType.ccode();
    config.physicalType = *physicalType;

    // Set the protocol
    config.protocol = config.logicalType + "://";

    // Based on the mode requested
    Text mode = config.serviceConfig.lookup<Text>("mode").lowerCase();
    if (mode == "source")
        config.serviceMode = SERVICE_MODE::SOURCE;
    else if (mode == "target")
        config.serviceMode = SERVICE_MODE::TARGET;
    else
        return APERR(Ec::InvalidParam, "Invalid service mode", mode,
                     "specified");

    // Decrypt our copy of the parameters
    if (ccode = decryptParameters(config.serviceConfig)) return ccode;

    // Save the decrypted parameters
    if (auto ccode =
            config.serviceConfig.lookupAssign("parameters", config.parameters))
        return ccode;

    // Validate the pipeline configuration if it is
    if (config.serviceConfig.isMember("pipeline")) {
        config.pipeline.setRoot(config.serviceConfig);
        if (auto ccode = config.pipeline.validate()) return ccode;
    }

    // Read other common settings from the parameters
    config.parameters.lookupAssign<Dword>("segmentSize", config.segmentSize);

    // Older UIs sent where we are storingdata as basePath
    // not storePath, so, if they did, look for the
    // storePath in the basePath value
    config.parameters.lookupAssign("storePath", config.storePath);
    if (!config.storePath)
        config.parameters.lookupAssign("basePath", config.storePath);

    // Lookup the export update behavior
    config.taskConfig.lookupAssign("update", config.exportUpdateBehaviorName);
    config.exportUpdateBehaviorName.lowerCase();

    // Get the format type
    if (config.exportUpdateBehaviorName == "skip"_tv)
        config.exportUpdateBehavior = EXPORT_UPDATE_BEHAVIOR::SKIP;
    else if (config.exportUpdateBehaviorName == "update"_tv)
        config.exportUpdateBehavior = EXPORT_UPDATE_BEHAVIOR::UPDATE;
    else
        config.exportUpdateBehavior = EXPORT_UPDATE_BEHAVIOR::UNKNOWN;

    // Lookup the pipeline trace level - this is the endpoint DEFAULT, the
    // level a binding gets when getPipe() names none (C++-driven work);
    // every Python binding passes its own
    Text traceLevelStr;
    config.taskConfig.lookupAssign("pipelineTraceLevel", traceLevelStr);
    parseTraceLevel(traceLevelStr, config.pipelineTraceLevel);

    // Done
    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///		Parses a trace level name as it travels on the wire
///	@param[in]	name
///		none / metadata / summary / full (case-insensitive)
///	@param[out]	level
///		Set only when the name is one of the four
///	@returns
///		true when the name was recognized
//-------------------------------------------------------------------------
bool IServiceEndpoint::parseTraceLevel(TextView name,
                                       PIPELINE_TRACE_LEVEL &level) noexcept {
    // Case-insensitive compare against a lower-case name, without
    // allocating: this is noexcept, so a copy of the wire name has no place
    // here. "Full" and "SUMMARY" name the same levels as their lower case
    auto equalsNoCase = [&](const char *lower) noexcept {
        size_t length = 0;
        while (lower[length]) length++;
        if (name.length() != length) return false;
        for (size_t i = 0; i < length; i++)
            if (std::tolower((unsigned char)name.data()[i]) != lower[i])
                return false;
        return true;
    };

    if (equalsNoCase("none"))
        level = PIPELINE_TRACE_LEVEL::NONE;
    else if (equalsNoCase("metadata"))
        level = PIPELINE_TRACE_LEVEL::METADATA;
    else if (equalsNoCase("summary"))
        level = PIPELINE_TRACE_LEVEL::SUMMARY;
    else if (equalsNoCase("full"))
        level = PIPELINE_TRACE_LEVEL::FULL;
    else
        return false;
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		The wire name of a trace level
//-------------------------------------------------------------------------
TextView IServiceEndpoint::traceLevelName(PIPELINE_TRACE_LEVEL level) noexcept {
    switch (level) {
        case PIPELINE_TRACE_LEVEL::METADATA:
            return "metadata"_tv;
        case PIPELINE_TRACE_LEVEL::SUMMARY:
            return "summary"_tv;
        case PIPELINE_TRACE_LEVEL::FULL:
            return "full"_tv;
        default:
            return "none"_tv;
    }
}

//-------------------------------------------------------------------------
/// @details
///		Given a service configuration, encoded or not, this function will
///		encode it and return a json structure that can be returned to
///		the UI
///	@param[out]	serviceConfig
///		Recieves the encoded values to be returned to UI
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IServiceEndpoint::getConfig(json::Value &_serviceConfig) noexcept {
    using namespace ap::url;

    Error ccode;
    // Get the actual unique key from the unencoded parameters
    Text subkey;
    if (auto ccode = getConfigSubKey(subkey)) return ccode;
    if (!subkey) subkey = "*";

    // Build the url
    Url key = builder() << protocol(config.protocol) << component(subkey);

    // Start from the decrypted config: the secrets are back at their
    // registered paths in the tree, where the encrypt walk finds them
    _serviceConfig = config.serviceConfig;

    // Update the settings we need
    _serviceConfig["name"] = config.name;
    _serviceConfig["type"] = config.logicalType;
    _serviceConfig["key"] = (TextView)key;

    // Encrypt the parameters that matter, in place
    if ((ccode = encryptParameters(config, _serviceConfig))) return ccode;

    return {};
}

}  // namespace engine::store
