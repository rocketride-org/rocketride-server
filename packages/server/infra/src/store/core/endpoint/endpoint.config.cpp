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

#include <infra.h>

#include <cctype>

namespace rocketride::store {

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

    // A STORED SEALED VALUE IS NEITHER OPENED, CHECKED NOR REFUSED HERE ANY
    // MORE. This read used to decrypt the config's sealed block and put each
    // value back at its registered path, and then refuse two things: a block
    // of the wrong shape, and a setting listed as sealed with no plain value
    // beside it.
    //
    // The engine neither seals a value nor opens one now, so a
    // `secureParameters` block a stored pipeline still carries means nothing
    // on this path, as on every other: it is left exactly where it sits and
    // ignored. An optional setting with no value resolves to nothing, as it
    // always did.
    //
    // WHERE A REQUIRED SETTING WITH NO VALUE IS REFUSED, since it is not
    // here: in rocketlib's config view, which raises on a required leaf with
    // no value ("<key>" is required, lib/rocketlib/config.py), and which is
    // built for a PYTHON node's config - at its start, and at validate for
    // the node's own validateConfig. A C++ node builds no such view: it
    // reads this config directly, so its required settings are refused by
    // the check that node makes for itself, wherever it makes it (azure's
    // account, at its endpoint's setup). This read refuses neither

    // Save the parameters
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
    using namespace rocketride::url;

    // Get the actual unique key from the unencoded parameters
    Text subkey;
    if (auto ccode = getConfigSubKey(subkey)) return ccode;
    if (!subkey) subkey = "*";

    // Build the url
    Url key = builder() << protocol(config.protocol) << component(subkey);

    // The config as it stands: nothing was lifted out of the tree, so
    // nothing has to be put back
    _serviceConfig = config.serviceConfig;

    // Update the settings we need
    _serviceConfig["name"] = config.name;
    _serviceConfig["type"] = config.logicalType;
    _serviceConfig["key"] = (TextView)key;

    // NOTHING IS SEALED ON THE WAY OUT. This wrote each secret into a token
    // in the config's `secureParameters` block and took it out of the tree;
    // the engine no longer seals or opens one, so the config written here is
    // the config as it stands, secrets included where the stored pipeline
    // holds them. A connection is how a secret stays out of a pipeline
    return {};
}

}  // namespace rocketride::store
