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

namespace engine::store {
//-------------------------------------------------------------------------
/// @details
///		Option to force into python mode
//-------------------------------------------------------------------------
static application::Opt ServiceName{"--serviceName"};
static application::Opt ServiceCat{"--serviceCategory"};

//-------------------------------------------------------------------------
/// @details
///		The most JSON values one definition may expand to: each
///		reference copies its property definition, and each hoisted leaf
///		is copied into every branch
//-------------------------------------------------------------------------
static constexpr size_t MaxExpanded = 100000;

//-------------------------------------------------------------------------
/// @details
///		The most JSON values the custom services of one call may expand
///		to together
//-------------------------------------------------------------------------
static constexpr size_t MaxExpandedPerCall = 10 * MaxExpanded;

//-------------------------------------------------------------------------
/// @details
///		The deepest a definition may nest: the JSON objects and arrays of
///		a caller's definition within each other, and property expansions
///		within each other. Both are walked recursively, so a deeper one
///		could exhaust the stack
//-------------------------------------------------------------------------
static constexpr size_t MaxDepth = 64;

//-------------------------------------------------------------------------
/// @details
///		The JSON values one more copy of this value adds
//-------------------------------------------------------------------------
static size_t weigh(const json::Value &value) noexcept {
    size_t total = 1;
    if (value.isObject() || value.isArray())
        for (const auto &item : value) total += weigh(item);
    return total;
}

//-------------------------------------------------------------------------
/// @details
///		Refuses a caller's definition whose JSON nests deeper than
///		MaxDepth. Walked with an explicit stack, so the check itself
///		cannot be what exhausts the thread's stack
///	@param[in] definition
///		The definition, as the caller passed it
//-------------------------------------------------------------------------
static Error checkDepth(const json::Value &definition) noexcept {
    std::vector<std::pair<const json::Value *, size_t>> pending{
        {&definition, 1}};
    while (!pending.empty()) {
        const auto [value, depth] = pending.back();
        pending.pop_back();
        if (!value->isObject() && !value->isArray()) continue;
        if (depth > MaxDepth)
            return APERR(Ec::InvalidParam,
                         "A custom service definition nests deeper than",
                         MaxDepth, "levels");
        for (const auto &item : *value) pending.emplace_back(&item, depth + 1);
    }
    return {};
}

//-------------------------------------------------------------------------
//
//	Each service .json file, located under the services directories, is
//	one of two kinds: a property definition file, or a service definition
//	file.
//
//	Property definitions
//	-----------------------------------
//	A property definition describes a single configuration field. It is
//	stored under a "propertyDefinitions" map, keyed by the property's
//	name (the name is the map key, not a member of the value):
//
//		{
//			"propertyDefinitions": {
//				"aws.bucket": {
//					"type": "string",
//					"title": "Bucket"
//				}
//			}
//		}
//
//	A property definition may describe:
//
//		A plain field:
//			Any simple leaf value. Common members: "type", "title",
//			"description", "default". Flags such as "hidden", "secret",
//			"readonly" and "required" may also be present and are passed
//			through to the final schema as-is - the UI decides how to
//			render them.
//
//			"param": true is the one flag the parser itself acts on: the
//			property becomes a pipeline parameter (a caller may override
//			its value per call), it is described in the resolved schema's
//			"params" list, and the flag is stripped. It is legal on any
//			leaf: a plain field, a plain enum, a leaf inside a selector
//			branch, a selector itself (an enum with property sets: the
//			call's value picks the branch its settings resolve under) and
//			a whole array (the caller always sends the whole list). It is
//			a load error on a grouped subsection (flag its leaves), inside
//			an array item (items have no path of their own), and on a
//			"constant", "oauth2" or "upload" property or one flagged
//			"secret" or "env": a parameter is never credential-shaped.
//			Whether a key SHOULD be a parameter is the node author's cost
//			judgement: a value the IGlobal builds something expensive
//			from stays configuration.
//
//			"tool" rides beside it: whether an LLM may set the value
//			through a tool input schema. It defaults to the value of
//			"param", so "tool": false on a parameter is the only value
//			ever written (a safety switch, a gate, a budget), and
//			"tool": true without "param": true is a load error. It is
//			stripped the same way and carried on the descriptor.
//
//		An enum field:
//			{
//				"type": "string",
//				"enum": [["value", "Label"], ...]
//			}
//			or, when different values should expose different sets of
//			sub-properties, an object keyed by value instead of an array:
//			{
//				"type": "string",
//				"enum": {
//					"value": {
//						"title": "Label",
//						"properties": [ [property specifiers] ]
//					}
//				}
//			}
//
//		A grouped subsection:
//			{
//				"name": "parameters",
//				"properties": [ [property specifiers] ]
//			}
//
//		An array field:
//			{
//				"name": "include",
//				"type": "array",
//				"item": [a property specifier for a single array item]
//			}
//
//	A property specifier (used within any "properties" array, or as the
//	"item" of an array field) is one of:
//		- a bare string: a reference to a property definition (local
//		  propertyDefinitions take precedence over global ones on a name
//		  collision).
//		- {"base": "name", ...overrides}: same, with the listed members
//		  merged/overridden on top of the referenced definition.
//		- a fully inline object carrying its own "name".
//
//	Resolved schema
//	-----------------------------------
//	Every service's "properties" are expanded into a resolved schema
//	(IServices::buildSchema) that carries what the raw file does not:
//
//		"path" on every leaf:
//			The dotted key the leaf's value is stored under in a node's
//			config. For each level's properties (root path = empty) a
//			plain leaf is at parent + leaf; a grouped subsection's
//			children are at parent + group + leaf; a selector (an enum
//			with property sets) is itself a leaf at parent + selector,
//			and each branch's properties resolve at parent + branch -
//			EXCEPT a property referenced by the IDENTICAL specifier in
//			EVERY branch, which is HOISTED to parent (shared across the
//			branches). A nested selector is just a leaf of its level, so
//			the same two rules apply recursively. Hoisting is by
//			specifier identity: one definition referenced in every
//			branch is shared; per-branch definitions (qdrant.cloud.host
//			vs qdrant.local.host, both shortened to "host") are
//			branch-specific. Branch names and leaf names share one
//			namespace per level. An array item resolves per element, so
//			its paths are relative to "<array path>[]".
//
//		"params":
//			The flat, self-contained descriptors of the "param"-flagged
//			properties - {field, type, title, description, default, tool}
//			plus "enum"/"minimum"/"maximum" when the leaf has them and
//			"item" (the expanded item schema) on an array - copied from
//			the resolved leaf so a consumer validates a parameter value
//			from the descriptor alone, never re-walking the schema.
//			"field" is the leaf's "path"; "tool" says whether an LLM may
//			set it. A selector's descriptor lists its branch names as its
//			"enum".
//
//		"capabilities":
//			The node's PROTOCOL_CAPS bitmask - the same value the service
//			summary carries - so a consumer of the resolved schema (the
//			config resolver, which hands it to the node as
//			config.node.capabilities) needs no second lookup.
//
//		"credentials":
//			Only for a node that declares one: its "credentials" block
//			(see below) as authored, with its "properties" expanded like
//			the node's own - each a resolved field with its "path", from
//			the credential's root and in a namespace of their own - so a
//			UI renders the Add credential form from them.
//
//	Property definition file
//	-----------------------------------
//	A property definition file does not define a service itself; it only
//	contributes propertyDefinitions available to every service:
//
//		{
//			"propertyDefinitions": {
//				"aws.bucket": {...}
//			}
//		}
//
//	Service definition file
//	-----------------------------------
//	The service definition file is central to configuration and managing
//	an endpoint type. It defines key information about the endpoint and
//	contains the following attributes:
//
//		"protocol":
//			The protocol of the service. The protocol is specified in
//			its full form ("protocol://")
//
//		"capabilities":
//			The capabilities is an array of strings that are used to
//			customize the behavior of the endpoint
//			"security":
//				When this cap is specified, the endpoint supports
//				reading OS permissions in the permissions filter. Only
//				filsystem type endpoints should use this, but is provided
//				to disable them in smb type endpoints if needed
//			"filesystem"
//				This is a filesystem type driver which uses local
//				open/close/read/write semantics. Note that endpoints
//				like OneDrive should not have this set
//			"substream"
//				The endpoint supports substreams within the target. The
//				only endpoint that currently requires this is the zip://
//				endpoint, which has substreams within the main stream
//			"network"
//				The endpoint requires network access
//			"datanet"
//				The endpoint requires datanet protocol access
//
//      "classType":
//          The type of the node. The following types are currently
//          supported:
//              "embedding"     This is an embedding node
//              "preprocessor"  This is a preprocessing node
//              "store"         This is a store (vector) node
//              "..."           Others as we go along
//
//          This is mainly used by the UI to determine which kinds
//          of nodes can be included. However, we do internally
//          use these on creating configurations and for hiding
//          nodes from the services.json
//
//      "sourceKind": "request" | "listener" | "scan" (sources only)
//          How work reaches the source: every unit of work arrives as a
//          caller's request, it listens on an outside channel, or it reads
//          a store on its own. Passed through to getServiceDefinitions; the
//          server reads an undeclared kind as "scan"
//
//      "register": empty | "filter" | "endpoint"
//          Used to automatically register a python filter or endpoint. If
//          set, registration of the appropriate Factories will be called.
//          This is done so we do not need to recompile and create C++
//          wrappers for new python nodes
//
//		"prefix": (optional)
//			Defines the prefix that will be added to a path when creating
//			a url, or removed from a url when creating a path. This can
//			have multiple components like "File System/Fixed Disks" for
//			example. Legacy source-mode services only; omitted, the url/path
//			conversion is an identity.
//
//      "lanes":
//          An indication for the UI what pipes can be connected to what
//          other pipes. For example:
//              "lanes": {
//                  "object": ["tags"],
//                  "tags": ["text"]
//              }
//
//          In this case, given a source (this is a special type from scan
//          jobs), the driver will produce tags. When the driver recieves
//          tags, it produces text
//
//          Only types the driver actually produces itself should be declared.
//          If it is only passing through data on other lanes, it should
//          not be included.
//
//		"propertyDefinitions":
//			Defines property definitions used locally only to this service
//			definition. The same rules apply as above; on a name collision
//			with a global propertyDefinitions entry, the local one wins.
//
//		"properties":
//			The ordered list of property specifiers shown in the node's
//			config panel. Every reference within it is fully expanded
//			(recursively) into the final schema returned to the caller.
//
//		"credentials": (optional)
//			The credential the node reaches an outside service with:
//				{
//					"type": "qdrant",
//					"properties": ["qdrant.url", "qdrant.apikey"],
//					"scopes": [{"field": "collection"}]
//				}
//			Its "properties" name ordinary property definitions, usually
//			in a shared services.common.*.json, and are expanded like the
//			node's "properties". They are typed in the Add credential
//			form and kept in the keyring, never in the node's config, so
//			none is registered for the config's encrypt/decrypt and none
//			may be a parameter. "type" and "scopes" pass through as
//			authored: the server reads and checks them
//			(ai.modules.task.task_credentials).
//
//	Custom services
//	-----------------------------------
//	A caller may pass its own service definitions with a call (the
//	catalog, pipeline validation and the pipe stack build take an optional
//	"custom" list). Each is parsed by the same parseDefinition and
//	expanded by the same buildSchema as a scanned file - an old-format
//	definition is refused - and is seen only by the lookups of that call
//	(IServices::withCustomServices). Nothing is registered for it: no
//	factory, no url mapper. Its logical type may not be a registered one
//	nor be listed twice, its icon must be inline (a data: URL), a
//	property that contains itself is refused, its JSON and its property
//	expansion nest at most MaxDepth deep, and its expansion is bounded
//	per definition (MaxExpanded) and per call (MaxExpandedPerCall). A
//	call with no custom services (an empty list) adds none: the lookups
//	still see those of any call it runs inside on the same thread.
//
//-------------------------------------------------------------------------

//-------------------------------------------------------------------------
/// @details
///		For all the services we loaded, create/update url mappers
///		for each service in the UrlConfig
//-------------------------------------------------------------------------
Error IServices::declareDefaultUrlMappers() noexcept {
    // For each service
    for (auto const &item : m_services) {
        // Get the logical type
        auto type = item.first;

        // Get the definition
        auto &def = item.second;

        // Create a default mapper
        url::UrlConfig::Mapper defaultMapper = {
            .capabilities = def.capabilities,
            .protocol = def.logicalType,
            .toUrl = [](const iTextView fromProtocol,
                        const file::Path &fromPath, Url &toUrl) -> Error {
                using namespace ap::url;

                // Get our service definition based on the protocol (logical
                // type)
                auto res = IServices::getServiceDefinition(fromProtocol);
                if (!res) return res.ccode();

                // Build it
                toUrl = builder() << protocol(fromProtocol)
                                  << component((*res)->prefix) << fromPath;
                return {};
            },
            .toPath = [](const Url &fromUrl, file::Path &toPath) -> Error {
                // Get our service definition based on the protocol (logical
                // type)
                auto res = IServices::getServiceDefinition(fromUrl.protocol());
                if (!res) return res.ccode();

                // Trim off protocol and File System
                toPath = fromUrl.fullpath().subpth((*res)->prefixComponents);
                return {};
            }};

        // Attempt to get the url mapper. If it is there, we
        // don't need to add a default, but we will update
        // what may be missing
        auto urlMapper = url::UrlConfig::getMapper(type);
        if (urlMapper) {
            // Update the capabilities flags in the url mapper
            (*urlMapper)->capabilities = def.capabilities;

            // If this didn't define a toPath, set it
            if (!(*urlMapper)->toPath)
                (*urlMapper)->toPath = _mv(defaultMapper.toPath);

            // If this didn't define a toUrl, set it
            if (!(*urlMapper)->toUrl)
                (*urlMapper)->toUrl = _mv(defaultMapper.toUrl);
        } else {
            // We will use the entire set we just built
            url::UrlConfig::registerMapper(defaultMapper);
        }
    }

    // And done
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		For a property definition json, load all the properties specified
///		into the global property name space
///	@param[in] definition
///		The full parsed json definition
//-------------------------------------------------------------------------
Error IServices::loadGlobalFields(json::Value &definition) noexcept {
    // Get the propertyDefinitions subkey
    json::Value &definitionFields = definition["propertyDefinitions"];
    if (definitionFields.type() != json::ValueType::objectValue) return {};

    // Get the property member names
    auto members = definitionFields.getMemberNames();

    for (auto &field : members) {
        // Get the property definition and save it into the global list
        m_fields[field] = definitionFields[field];
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		This function will lookup the field in the private field definitions
///		or, if not found there, the global field defintions
///	@param[in] context
///		The context we are working in - holds the private (local)
///		propertyDefinitions of the service being processed
///	@param[in] fieldId
///		The field name
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::lookupField(ServiceContext &context,
                                            TextView fieldId) {
    // Find the private field
    auto privateField = context.privateFields.find(fieldId);

    // Find the global field
    auto globalField = m_fields.find(fieldId);

    if (privateField != context.privateFields.end()) {
        // If both the private and the global fields found
        // then merge them - the private (local) definition wins
        if (globalField != m_fields.end()) {
            auto mergedField = globalField->second;
            mergedField.merge(privateField->second);
            return mergedField;
        }
        // If only private field found
        else {
            return privateField->second;
        }
    }
    // If only global field found
    else if (globalField != m_fields.end()) {
        return globalField->second;
    }

    // Neither the private nor the global field found
    return APERR(Ec::InvalidName, "Field name", fieldId, "was not found in",
                 context.def.definitionPath);
}

//-------------------------------------------------------------------------
/// @details
///		Returns the last dot-separated component of a property reference,
///		or the reference itself if it has no dot. This becomes the
///		property's name in the final schema - the dotted prefix
///		("vector.", "google.", ...) exists only to keep propertyDefinitions
///		keys globally unique, and is not part of the final property name.
///	@param[in] fieldId
///		The property reference to shorten
//-------------------------------------------------------------------------
static Text getShortName(TextView fieldId) noexcept {
    if (!fieldId.contains(".")) return fieldId;
    auto index = fieldId.find_last_of(".");
    return fieldId.substr(index + 1);
}

//-------------------------------------------------------------------------
/// @details
///		Records name as seen within a single "properties" array, failing
///		if it collides with a sibling already recorded - siblings must be
///		unique once their reference prefixes have been stripped down to
///		the short name
///	@param[in,out] seen
///		The names already recorded for this "properties" array
///	@param[in] name
///		The name to record
///	@param[in] context
///		The context we are working in - used for the error message
//-------------------------------------------------------------------------
Error IServices::requireUniqueName(std::vector<Text> &seen, const Text &name,
                                   ServiceContext &context) noexcept {
    for (const auto &existing : seen) {
        if (existing == name)
            return APERR(Ec::InvalidParam, "Duplicate property name", name,
                         "in", context.def.definitionPath);
    }
    seen.push_back(name);
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Counts the JSON values one more expansion copies. A definition
///		listed many times is copied again each time with no cycle, so the
///		copies are what is bounded: per definition always, and per call
///		for custom services (context.total)
///	@param[in] context
///		The context we are working in
///	@param[in] count
///		The JSON values copied
//-------------------------------------------------------------------------
Error IServices::charge(ServiceContext &context, size_t count) noexcept {
    context.expanded += count;
    if (context.expanded > MaxExpanded)
        return APERR(Ec::InvalidParam, "The properties of",
                     context.def.logicalType, "expand to more than",
                     MaxExpanded, "JSON values");
    if (!context.total) return {};
    *context.total += count;
    if (*context.total <= MaxExpandedPerCall) return {};
    return APERR(Ec::InvalidParam, "The custom services expand to more than",
                 MaxExpandedPerCall, "JSON values together");
}

//-------------------------------------------------------------------------
/// @details
///		Joins a path prefix and a leaf name into the dotted "path" the
///		leaf's value is stored under in a node's config
///	@param[in] prefix
///		The path segments of the level the leaf belongs to
///	@param[in] leaf
///		The leaf's (short) name
//-------------------------------------------------------------------------
static Text joinPath(const std::vector<Text> &prefix, TextView leaf) noexcept {
    Text path;
    for (const auto &segment : prefix) path = _ts(path, segment, ".");
    return _ts(path, leaf);
}

//-------------------------------------------------------------------------
/// @details
///		Expands one level's property specifiers - the root "properties",
///		a grouped subsection's "properties" - into the resolved array,
///		requiring the names of the level to be unique. A selector in the
///		level registers its branch names and its hoisted leaves into the
///		same namespace (through context.levelNames)
///	@param[in] context
///		The context we are working in
///	@param[in] specifiers
///		The "properties" array of the level
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::expandProperties(ServiceContext &context,
                                                 json::Value &specifiers) {
    json::Value children(json::arrayValue);
    std::vector<Text> seen;

    // This level's namespace - restored once the level is done
    auto *outerNames = context.levelNames;
    context.levelNames = &seen;

    for (auto &specifier : specifiers) {
        auto res = expandProperty(context, specifier);
        if (!res) return res.ccode();

        if (auto ccode =
                requireUniqueName(seen, res->lookup<Text>("name"), context))
            return ccode;

        children.append(*res);
    }

    context.levelNames = outerNames;
    return children;
}

//-------------------------------------------------------------------------
/// @details
///		Expands the per-value property sets of a selector (an enum field
///		whose "enum" is an object keyed by value). Hoisting is by
///		specifier identity: a specifier listed (JSON-equal) in EVERY
///		branch is branch-invariant, so it is expanded ONCE at the parent
///		path, outside any branch, and that expansion is placed into each
///		branch. Every other specifier resolves at parent + branch, inside
///		the branch. Branch names and hoisted leaves share the parent
///		level's namespace with its sibling leaves
///	@param[in] context
///		The context we are working in
///	@param[in] branches
///		The selector's "enum" object (taken by value, mutated and
///		returned)
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::expandBranches(ServiceContext &context,
                                               json::Value branches) {
    const auto branchNames = branches.getMemberNames();

    // Branch names become path segments at the parent level, so they
    // share its namespace
    for (const auto &branchName : branchNames)
        if (auto ccode = requireUniqueName(*context.levelNames,
                                           Text{branchName}, context))
            return ccode;

    // Intersect the branches' specifier lists - a branch with no
    // properties references nothing, so nothing hoists past it
    std::vector<json::Value> hoisted;
    bool firstBranch = true;
    for (const auto &branchName : branchNames) {
        const auto &branch = branches[branchName];

        std::vector<json::Value> listed;
        if (branch.isMember("properties") && branch["properties"].isArray())
            for (const auto &specifier : branch["properties"])
                listed.push_back(specifier);

        if (firstBranch) {
            hoisted = _mv(listed);
            firstBranch = false;
            continue;
        }

        std::vector<json::Value> kept;
        for (auto &candidate : hoisted)
            for (const auto &specifier : listed)
                if (candidate == specifier) {
                    kept.push_back(candidate);
                    break;
                }
        hoisted = _mv(kept);
    }

    // Expand each hoisted specifier once, at the parent path and outside
    // any branch; its name joins the parent level's namespace. Hoisting is
    // a storage rule only: it decides which key survives a selector switch,
    // never whether a leaf may be a parameter
    std::vector<json::Value> hoistedExpanded;
    for (auto &specifier : hoisted) {
        auto res = expandProperty(context, specifier);
        if (!res) return res.ccode();

        if (auto ccode = requireUniqueName(*context.levelNames,
                                           res->lookup<Text>("name"), context))
            return ccode;

        hoistedExpanded.push_back(*res);
    }

    // Expand every branch
    for (const auto &branchName : branchNames) {
        auto &branch = branches[branchName];
        if (!branch.isMember("properties") || !branch["properties"].isArray())
            continue;

        json::Value children(json::arrayValue);
        std::vector<Text> seen;
        for (auto &specifier : branch["properties"]) {
            // A hoisted specifier reuses its expansion
            size_t index = 0;
            while (index < hoisted.size() && !(hoisted[index] == specifier))
                ++index;

            json::Value child;
            if (index < hoisted.size()) {
                child = hoistedExpanded[index];
                if (auto ccode = charge(context, weigh(child))) return ccode;
            } else {
                // Everything else resolves at parent + branch, inside the
                // branch. A nested selector's branch names and hoists join
                // this branch's namespace. A branch inside an array item is
                // still inside the item, so the item's refusals ("param",
                // "secret") carry into it unchanged
                auto *outerNames = context.levelNames;
                context.pathPrefix.push_back(Text{branchName});
                context.levelNames = &seen;

                auto res = expandProperty(context, specifier);

                context.levelNames = outerNames;
                context.pathPrefix.pop_back();
                if (!res) return res.ccode();

                child = _mv(*res);
            }

            if (auto ccode = requireUniqueName(
                    seen, child.lookup<Text>("name"), context))
                return ccode;

            children.append(child);
        }
        branch["properties"] = _mv(children);
    }

    return branches;
}

//-------------------------------------------------------------------------
/// @details
///		Expands the structural members of an already-resolved property -
///		a grouped subsection's "properties", an array field's "item", or
///		an enum field's per-value "properties" - by recursively expanding
///		every property specifier they contain, each at its own path.
///		Properties with none of these members (plain leaf fields) are
///		returned unchanged.
///	@param[in] context
///		The context we are working in
///	@param[in] property
///		The resolved property definition (taken by value, mutated and
///		returned)
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::expandChildren(ServiceContext &context,
                                               json::Value property) {
    // A grouped subsection - its children resolve under the group's name
    if (property.isMember("properties") && property["properties"].isArray()) {
        context.pathPrefix.push_back(property.lookup<Text>("name"));
        auto res = expandProperties(context, property["properties"]);
        context.pathPrefix.pop_back();
        if (!res) return res.ccode();

        property["properties"] = _mv(*res);
    }

    // An array field - expand its single item specifier. "type": "array"
    // is required so an array field is unambiguous from a plain field that
    // happens to carry an "item" member. Items resolve per element, so the
    // item's paths are relative to "<array path>[]" and nothing inside one
    // may be a parameter or a secret (the array as a whole may be one)
    if (property.isMember("item")) {
        if (property.lookup<Text>("type") != "array")
            return APERR(Ec::InvalidParam,
                         "Array field", property.lookup<Text>("name"),
                         "must declare \"type\": \"array\" in",
                         context.def.definitionPath);

        const auto outerPrefix = context.pathPrefix;
        const auto outerNestedIn = context.nestedIn;
        context.pathPrefix = {_ts(property.lookup<Text>("path"), "[]")};
        context.nestedIn = "an array item";

        auto res = expandProperty(context, property["item"]);

        context.pathPrefix = outerPrefix;
        context.nestedIn = outerNestedIn;
        if (!res) return res.ccode();

        property["item"] = *res;
    }

    // An enum field with per-value property sets
    if (property.isMember("enum") && property["enum"].isObject()) {
        auto res = expandBranches(context, property["enum"]);
        if (!res) return res.ccode();

        property["enum"] = _mv(*res);
    }

    return property;
}

//-------------------------------------------------------------------------
/// @details
///		Acts on a resolved property's "param" and "tool" flags: validates
///		that the property may be a pipeline parameter, records its flat
///		descriptor in context.params, and strips both flags from the
///		schema. Called with the FINAL field - name shortened, every
///		{base, ...} override merged in - so a reference that adds "secret"
///		or "env" is seen. Eligibility is a cost judgement of the node
///		author (plan 5.1): any leaf, selector or whole array may be a
///		parameter; only the credential-shaped kinds may not. An array's
///		descriptor gets its "item" once the item is expanded
///		(expandProperty)
///	@param[in] context
///		The context we are working in
///	@param[in,out] field
///		The resolved property carrying "param" and/or "tool"
//-------------------------------------------------------------------------
Error IServices::applyParam(ServiceContext &context, json::Value &field) {
    const auto name = field.lookup<Text>("name");

    // Neither flag is ever part of the schema
    const auto flag = field.isMember("param") ? field["param"] : json::Value{};
    const auto tool = field.isMember("tool") ? field["tool"] : json::Value{};
    field.removeMember("param");
    field.removeMember("tool");

    if (!flag.isNull() && !flag.isBool())
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath, "must be a boolean");
    if (!tool.isNull() && !tool.isBool())
        return APERR(Ec::InvalidParam, "\"tool\" on property", name, "in",
                     context.def.definitionPath, "must be a boolean");

    // "tool" defaults to "param": an LLM may set exactly what a caller may,
    // unless the author narrows it with "tool": false. A value an LLM sets
    // is always a parameter, so the reverse is a load error
    const bool isParam = flag.isBool() && flag.asBool();
    if (tool.isBool() && tool.asBool() && !isParam)
        return APERR(Ec::InvalidParam, "\"tool\": true on property", name, "in",
                     context.def.definitionPath, "requires \"param\": true");
    if (!isParam) return {};

    // Nothing inside an array item is a parameter: an item has no path of
    // its own and the caller always sends the whole list, so the ARRAY is
    // the parameter
    if (context.nestedIn)
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath, "is not allowed inside",
                     context.nestedIn);

    // A credential's field is never in the pipeline, so no caller sets it
    if (context.credential)
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath,
                     "is not allowed on a credential's field");

    // A grouped subsection is not a value: its leaves are, one by one
    if (field.isMember("properties") && !field.isMember("enum"))
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath,
                     "is not allowed on a group; flag its leaves instead");

    // ... and is never fixed or credential-shaped
    const auto type = field.lookup<Text>("type");
    if (type == "constant" || type == "oauth2" || type == "upload")
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath, "is not allowed on a", type,
                     "property");
    if (field.isMember("secret") && field["secret"].isBool() &&
        field["secret"].asBool())
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath,
                     "is not allowed on a secret property");
    if (field.isMember("env"))
        return APERR(Ec::InvalidParam, "\"param\" on property", name, "in",
                     context.def.definitionPath,
                     "is not allowed on an env-backed property");

    // The self-contained descriptor: copied from the resolved leaf so a
    // consumer validates a value from it alone
    json::Value descriptor;
    descriptor["field"] = field["path"];
    for (const auto *member : {"type", "title", "description", "default"})
        descriptor[member] =
            field.isMember(member) ? field[member] : json::Value{};
    for (const auto *member : {"minimum", "maximum"})
        if (field.isMember(member)) descriptor[member] = field[member];
    descriptor["tool"] = tool.isBool() ? tool.asBool() : true;

    // The enum's values - [["value", "Label"], ...] / ["value", ...] /
    // {"value": {...}} all reduce to the list of values; a selector's are
    // its branch names
    if (field.isMember("enum")) {
        json::Value values(json::arrayValue);
        const auto &options = field["enum"];
        if (options.isObject()) {
            for (const auto &value : options.getMemberNames())
                values.append(value);
        } else {
            for (const auto &option : options)
                values.append(option.isArray() ? option[0] : option);
        }
        descriptor["enum"] = _mv(values);
    }

    context.params.append(descriptor);
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Resolves a single property specifier - a bare string reference, a
///		{"base": name, ...overrides} reference, or an already-inline
///		definition - into its fully expanded final form. Referenced
///		definitions are recursively expanded via expandChildren, so a
///		reference to a grouped subsection, array, or enum field resolves
///		completely. Every leaf gets its "path"; the "param" and "tool"
///		flags are acted on and stripped, and an array parameter's
///		descriptor takes the expanded item schema.
///	@param[in] context
///		The context we are working in
///	@param[in] property
///		The property specifier to expand
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::expandProperty(ServiceContext &context,
                                               json::Value &property) {
    json::Value field;
    Text originalId;

    // A bare string is a reference to a property definition
    if (property.isString()) {
        originalId = property.asString();

        auto resolved = lookupField(context, originalId);
        if (!resolved) return resolved.ccode();
        if (auto ccode = charge(context, weigh(*resolved))) return ccode;

        field = *resolved;
    }
    // A {"base": name, ...overrides} reference
    else if (property.isMember("base")) {
        originalId = property.lookup<Text>("base");

        auto resolved = lookupField(context, originalId);
        if (!resolved) return resolved.ccode();
        if (auto ccode = charge(context, weigh(*resolved))) return ccode;

        field = *resolved;

        // Overlay the overrides (everything but "base") on top - the
        // overrides win over the referenced definition
        auto overrides = property;
        overrides.removeMember("base");
        field.merge(overrides);
    }
    // Already an inline definition
    else {
        field = property;
    }

    // A propertyDefinitions entry may itself be defined as an alias -
    // {"base": name, ...overrides} - of another property (typically to
    // give a global definition a locally-unique name, e.g.
    // "qdrant.cloud.host": {"base": "vector.host", ...}). Keep following
    // "base" until we reach a real definition; each layer's own overrides
    // win over the definition it points to. An alias that leads back to
    // one already followed (itself, or a longer cycle) is a load error
    std::vector<Text> followed;
    if (originalId) followed.push_back(originalId);
    while (field.isMember("base")) {
        auto aliasId = field.lookup<Text>("base");

        for (const auto &earlier : followed)
            if (earlier == aliasId)
                return APERR(Ec::InvalidParam, "Property alias", aliasId,
                             "refers back to itself in",
                             context.def.definitionPath);
        followed.push_back(aliasId);

        auto resolved = lookupField(context, aliasId);
        if (!resolved) return resolved.ccode();
        if (auto ccode = charge(context, weigh(*resolved))) return ccode;

        auto base = *resolved;

        auto overrides = field;
        overrides.removeMember("base");
        base.merge(overrides);

        field = _mv(base);
    }

    // Default the name from whichever reference we resolved, unless a
    // "name" was already set explicitly somewhere along the chain
    if (!field.isMember("name") && originalId) field["name"] = originalId;

    // The dotted reference prefix ("vector.", "google.", ...) exists only
    // to keep propertyDefinitions keys globally unique - shorten it down
    // to the last component for the final schema's property name,
    // regardless of whether "name" came from a reference or was authored
    // inline
    if (field.isMember("name"))
        field["name"] = getShortName(field.lookup<Text>("name"));

    // "description" may be authored as an array of strings for
    // readability - join it into a single string for the final schema.
    // Done here (rather than relying solely on the whole-file
    // resolveDescriptions() pass in init()) so it also applies to
    // descriptions coming from global propertyDefinitions files, which
    // are never run through that pass.
    if (field.isMember("description")) resolveString(field["description"]);

    // The field is final from here on - every override merged, the name
    // shortened. A leaf (anything but a grouped subsection) is addressed
    // by its "path"; a group's children carry the dotted path instead
    const bool isGroup = field.isMember("properties") &&
                         field["properties"].isArray() &&
                         !field.isMember("enum");
    if (!isGroup && field.isMember("name"))
        field["path"] = joinPath(context.pathPrefix, field.lookup<Text>("name"));

    // A "secret" or "readonly" leaf is registered by its path, so the
    // stored config's encrypt/decrypt (endpoint.config.cpp) knows which
    // values to protect. A hoisted leaf is expanded once, so it lands once
    // at its hoisted path; "secret" wins when both flags are set. A leaf
    // without a path (or an empty one) is never registered, and a secret
    // inside an array item is a load error: the encrypt/decrypt walk has
    // no "[]" semantics, so such a value could never be protected. A
    // credential's field is kept in the keyring, not the node's config,
    // so it is never registered
    if (field.isMember("path") && !context.credential) {
        const auto isFlagged = [&field](const char *flag) noexcept {
            return field.isMember(flag) && field[flag].isBool() &&
                   field[flag].asBool();
        };
        const auto path = field.lookup<Text>("path");
        if (path) {
            if (isFlagged("secret") && context.nestedIn == "an array item")
                return APERR(Ec::InvalidParam, "\"secret\" on property",
                             field.lookup<Text>("name"), "in",
                             context.def.definitionPath,
                             "is not allowed inside an array item");
            if (isFlagged("readonly"))
                context.def.secureParameters[path] = PARAM_TYPE::READONLY;
            if (isFlagged("secret"))
                context.def.secureParameters[path] = PARAM_TYPE::SECURE;
        }
    }

    // "param" and "tool" are read, acted on and stripped. The descriptor a
    // parameter adds is the last one when applyParam returns; nothing
    // inside an array item can add another, so an array keeps that index
    // until its item is expanded below
    const auto descriptors = context.params.size();
    if (field.isMember("param") || field.isMember("tool"))
        if (auto ccode = applyParam(context, field)) return ccode;
    const bool described = context.params.size() > descriptors;

    // A property reached again inside its own expansion (a group, branch
    // or array item that lists a property it belongs to) would recurse
    // without end
    for (const auto &id : followed)
        for (const auto &outer : context.chain)
            if (outer == id)
                return APERR(Ec::InvalidParam, "Property", id,
                             "contains itself in",
                             context.def.definitionPath);

    // Expansions nest through references, which a flat set of property
    // definitions can chain without end short of a cycle; each level is a
    // recursion, so the nesting is bounded
    if (context.depth >= MaxDepth)
        return APERR(Ec::InvalidParam, "The properties of",
                     context.def.logicalType, "nest deeper than", MaxDepth,
                     "levels");

    const auto chained = context.chain.size();
    context.chain.insert(context.chain.end(), followed.begin(),
                         followed.end());
    ++context.depth;
    auto expanded = expandChildren(context, _mv(field));
    --context.depth;
    context.chain.resize(chained);

    // An array parameter is validated per element by its item schema, so
    // the descriptor carries the item as the schema resolved it
    if (expanded && described && expanded->isMember("item"))
        context.params[static_cast<int>(descriptors)]["item"] =
            (*expanded)["item"];
    return expanded;
}

//-------------------------------------------------------------------------
/// @details
///		Expands one service definition's "properties" into its resolved
///		schema - see "Resolved schema" at the top of this file
///	@param[in,out] def
///		The service definition; serviceSchema is written
///	@param[in,out] total
///		The JSON values expanded by every definition of one call, or
///		nullptr on the start-up scan
//-------------------------------------------------------------------------
Error IServices::buildSchema(ServiceDefinition &def, size_t *total) {
    // Create the context we pass around
    ServiceContext context(def);
    context.total = total;

    // Get the local propertyDefinitions
    auto localDefs = def.serviceDefinition["propertyDefinitions"];
    if (localDefs.type() == json::ValueType::objectValue) {
        // Get the member names
        auto members = localDefs.getMemberNames();

        // For each property definition, add it to the private fields
        for (auto &field : members) {
            json::Value &fieldValue = localDefs[field];
            context.privateFields[field] = fieldValue;
        }
    }

    // Make a protocol out of it
    Text protocol = def.serviceDefinition.lookup<Text>("protocol");
    Url url = Url{protocol};

    // Make sure we recognized it
    if (!url.protocol())
        return APERR(Ec::InvalidJson, "Protocol missing or invalid in",
                     def.definitionPath);

    // Build up the "type" field so it can be referenced. We put it in
    // the local fields in case someone actually defined a global
    // "type" field - which would be bad
    json::Value typeField;
    typeField["type"] = "constant";
    typeField["default"] = url.protocol();

    // And add it into our private field definitions so we can use it
    context.privateFields["type"] = typeField;

    // Expand the root level
    auto expanded =
        expandProperties(context, def.serviceDefinition["properties"]);
    if (!expanded) return expanded.ccode();

    json::Value schema;

    // A node's credential: its fields expand like the root level, each at
    // its path from the credential's root and in a namespace of their own;
    // its "type" and "scopes" ride along as authored
    if (def.serviceDefinition.isMember("credentials")) {
        auto block = def.serviceDefinition["credentials"];

        context.credential = true;
        auto fields = expandProperties(context, block["properties"]);
        context.credential = false;
        if (!fields) return fields.ccode();

        block["properties"] = _mv(*fields);
        schema["credentials"] = _mv(block);
    }

    // Save the schema
    schema["properties"] = _mv(*expanded);
    schema["params"] = _mv(context.params);

    // The capabilities bitmask - the one carrier of the node's
    // capabilities, so the resolved schema is self-contained for the
    // config resolver (config.node.capabilities reads it here)
    schema["capabilities"] = def.capabilities;

    def.serviceSchema = _mv(schema);

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		This function will walk through a set of services - the
///		registered ones, or the custom ones of a call - and expand their
///		"properties" into the final, fully-resolved schema
///	@param[in,out] services
///		The services to resolve
///	@param[in,out] total
///		The JSON values expanded by every definition of one call, or
///		nullptr on the start-up scan
//-------------------------------------------------------------------------
Error IServices::updateDefinitions(ServiceDefinitions &services,
                                   size_t *total) {
    // For each service
    for (auto &item : services)
        if (auto ccode = buildSchema(item.second, total)) return ccode;

    // And done
    return {};
}

//-------------------------------------------------------------------------
/// @details
/// This function will convert an array of strings to a single string
/// by concatenating them. If the input is already a string, it will return
/// the string as-is. This is mainly used so descriptions can be set up
/// as an array of strings or as a single string.
///
/// @param[in/out] json::Value &value
/// 		The JSON value to resolve
///
//-------------------------------------------------------------------------
void IServices::resolveString(json::Value &value) noexcept {
    if (value.isArray()) {
        std::string concatenatedString;
        for (const auto &item : value) {
            if (item.isString()) {
                concatenatedString += item.asString();
            }
        }
        value = json::Value(concatenatedString);  // Mutate the original value
    }

    // Just leave it alone
    return;
}

//-------------------------------------------------------------------------
/// @brief
///     Resolves all "description" fields within a known fixed schema by
///     converting array values into a single newline-separated string.
///     This mutates the JSON structure directly.
///
/// @details
///     Specifically, it looks for:
///     - `input[i].description`
///     - `input[i].output[j].description`
///
///     If any of those fields are arrays of strings, they are concatenated
///     into a single string with newline (`\n`) separators.
///     If the value is already a string, it is left unchanged.
///
/// @param[in,out] root
///     The root JSON object containing the "input" array to process.
///     This object is modified in place.
///-------------------------------------------------------------------------
void IServices::resolveDescriptions(json::Value &node) noexcept {
    if (node.isObject()) {
        for (auto &key : node.getMemberNames()) {
            json::Value &value = node[key];

            // If this is a "description" field, resolve it
            if (key == "description")
                resolveString(value);
            else
                resolveDescriptions(value);  // recurse
        }
    } else if (node.isArray()) {
        for (auto &item : node) resolveDescriptions(item);  // recurse
    }
}

//-------------------------------------------------------------------------
/// @details
///		Declares the C++ node a service is implemented by, so the factory
///		maps its library the first time one of its factories is looked up
///	@param[in]	def
///		The service definition carrying "node": "cpp"
//-------------------------------------------------------------------------
Error IServices::declareNode(const ServiceDefinition &def) noexcept {
    // The library base name is required - without it there is nothing to load
    if (!def.nodePath)
        return APERR(Ec::InvalidParam,
                     "A cpp node requires a path to its shared library in",
                     def.definitionPath);

    // The node directory is the one holding the definition we just read.
    // Kept as a named local rather than chaining .fileName() off the
    // parent() temporary directly.
    const auto nodeParent = def.definitionPath.parent();
    const auto nodeDir = nodeParent.fileName();

    // Compose the platform's library file name from the base name
#if ROCKETRIDE_PLAT_WIN
    const auto libName = _ts(def.nodePath, ".dll");
#elif ROCKETRIDE_PLAT_MAC
    const auto libName = _ts("lib", def.nodePath, ".dylib");
#else
    const auto libName = _ts("lib", def.nodePath, ".so");
#endif

    // Nodes are always resolved against the executable. In a repo build the
    // definitions come from nodes/src/nodes while the libraries are built
    // into dist/server/nodes - the two halves of a node do not share a
    // directory, which is why this is not relative to definitionPath.
    const auto libPath = application::execDir() / "nodes" / nodeDir / libName;

    LOG(Services, "    Node library  :", libPath);

    // Declared under the logical type its factories register with
    return Factory::registerNode(def.logicalType, libPath);
}

//-------------------------------------------------------------------------
/// @details
///		Rejects a parsed services.*json that is still in the old format.
///		A property definition file declares "propertyDefinitions" (the old
///		format used "fields"); a service definition declares "properties"
///		(the old format used "shape"). Either omission is a hard load
///		error naming the file - there is no runtime acceptance of the old
///		format
///	@param[in] serviceInfo
///		The parsed file
///	@param[in] definitionPath
///		The file's path, for the error
//-------------------------------------------------------------------------
Error IServices::requireNewFormat(const json::Value &serviceInfo,
                                  const Path &definitionPath) {
    // No protocol: a property definition file
    if (!serviceInfo.lookup<iText>("protocol")) {
        if (!serviceInfo.isMember("propertyDefinitions"))
            return APERR(Ec::InvalidJson,
                         "Old-format property definitions (\"fields\") are "
                         "not supported - declare \"propertyDefinitions\" in",
                         definitionPath);
        return {};
    }

    // A service definition
    if (!serviceInfo.isMember("properties"))
        return APERR(Ec::InvalidJson,
                     "Old-format service definition (\"shape\") is not "
                     "supported - declare \"properties\" in",
                     definitionPath);

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Refuses a definition whose members are read later as a type they
///		are not: jsoncpp throws on such a read, which a caller's custom
///		definition must not be able to cause
///	@param[in]	info
///		The definition
///	@param[in]	protocol
///		Its protocol, for the message
//-------------------------------------------------------------------------
static Error checkShape(const json::Value &info, const iText &protocol) {
    const auto refuse = [&](const char *key, const char *what) -> Error {
        return APERR(Ec::InvalidParam, "The", key, "of", protocol, "must be",
                     what);
    };
    const auto isStrings = [](const json::Value &list) {
        if (!list.isArray()) return false;
        for (const auto &item : list)
            if (!item.isString()) return false;
        return true;
    };
    const auto isLane = [](const json::Value &entry) {
        return entry.isObject() &&
               (!entry.isMember("lane") || entry["lane"].isString());
    };

    for (const char *key : {"title", "prefix", "icon"})
        if (info.isMember(key) && !info[key].isString())
            return refuse(key, "a string");

    if (info.isMember("lanes")) {
        const auto &lanes = info["lanes"];
        if (!lanes.isObject())
            return refuse("lanes", "an object of lane lists");
        for (const auto &lane : lanes)
            if (!isStrings(lane))
                return refuse("lanes", "an object of lane lists");
    }

    if (info.isMember("input")) {
        const auto &inputs = info["input"];
        if (!inputs.isArray()) return refuse("input", "a list of lanes");
        for (const auto &input : inputs) {
            if (!isLane(input)) return refuse("input", "a list of lanes");
            if (!input.isMember("output")) continue;
            if (!input["output"].isArray())
                return refuse("input", "a list of lanes");
            for (const auto &output : input["output"])
                if (!isLane(output))
                    return refuse("input", "a list of lanes");
        }
    }

    if (info.isMember("tile") && !isStrings(info["tile"]))
        return refuse("tile", "a list of strings");

    // A node's credential is one object naming its fields, which are
    // expanded like the node's own
    if (info.isMember("credentials")) {
        const auto &block = info["credentials"];
        if (!block.isObject() || !block.isMember("properties") ||
            !isStrings(block["properties"]))
            return refuse("credentials",
                          "one object whose \"properties\" lists property "
                          "definition names");
    }

    // How work reaches a source: one of three words (an undeclared kind is
    // read as "scan" by the server, never decided here)
    if (info.isMember("sourceKind")) {
        const auto &kind = info["sourceKind"];
        if (!kind.isString() ||
            (kind.asString() != "request" && kind.asString() != "listener" &&
             kind.asString() != "scan"))
            return refuse("sourceKind",
                          "one of \"request\", \"listener\" or \"scan\"");
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Turns one service definition into a ServiceDefinition: the
///		start-up scan stores what it returns, a call with custom services
///		keeps it for that call only. An old-format definition is refused.
///		The "properties" are not expanded here - updateDefinitions does
///		that for the whole set
///	@param[in]	serviceInfo
///		The parsed services.json content; it must name a protocol
///	@param[in]	definitionPath
///		The services file it came from: its directory anchors the icon and,
///		for a C++ node, the library. Empty for a definition passed as JSON,
///		whose icon must then be inline (a data: URL)
///	@returns
///		The definition, or nothing when it is a debug-only service in a
///		release build
//-------------------------------------------------------------------------
ErrorOr<std::optional<IServices::ServiceDefinition>> IServices::parseDefinition(
    json::Value serviceInfo, const Path &definitionPath) {
    // Get the type
    iText protocol = serviceInfo.lookup<iText>("protocol");
    if (!protocol)
        return APERR(Ec::InvalidParam, "A service definition needs a protocol",
                     definitionPath);

    // An old-format definition is a hard error naming the file: there is
    // no runtime acceptance of "fields"/"shape"
    if (auto ccode = requireNewFormat(serviceInfo, definitionPath))
        return ccode;

    // Refuse the members read later as a type they are not
    if (auto ccode = checkShape(serviceInfo, protocol)) return ccode;

    // Resolve all the descriptions fields
    resolveDescriptions(serviceInfo);

    // Resolve the icon reference to its absolute file location.
    // The icon field in a services.json is relative to the file's
    // own directory, and only the loader knows where that is. The
    // resolved path is consumed SERVER-SIDE (the Python service
    // catalog reads the file to inline its content) and must never
    // be returned to clients. A definition with no file carries it inline
    if (auto iconName = serviceInfo.lookup<Text>("icon")) {
        if (!definitionPath) {
            if (!iconName.startsWith("data:"))
                return APERR(Ec::InvalidParam, "The icon of", protocol,
                             "must be inline (a data: URL)");
        } else {
            const auto iconPath = (definitionPath.parent() / iconName).resolve();
            if (!file::exists(iconPath))
                LOG(Services, "    Icon          : **** MISSING", iconPath,
                    "****");
            serviceInfo["icon"] = static_cast<const Utf8Chr *>(iconPath);
        }
    }

    // Declare our definition
    IServices::ServiceDefinition def;

    // Parse off the ://
    iTextVector parsed = protocol.split(':');
    if (parsed.empty() || !parsed[0])
        return APERR(Ec::InvalidParam, "No logical type in protocol",
                     protocol);

    // Save the bare logical type (filesys, ms-onedrive, etc)
    def.logicalType = _mv(parsed[0]);
    LOG(Services, "    Logical type  :", def.logicalType);

    // The title defaults to the logical type
    def.title = serviceInfo.lookup<iText>("title", def.logicalType);
    LOG(Services, "    Title         :", def.title);

    // Get the physical type (filesys, python, etc)
    def.physicalType = serviceInfo.lookup<iText>("node");

    // A C++ node names no factory - it registers its own under the
    // logical type, so that is the physical type too
    const bool isCppNode = def.physicalType == "cpp";
    if (!def.physicalType || isCppNode) def.physicalType = def.logicalType;

    LOG(Services, "    Pyhsical type :", def.physicalType);

    // Output description
    if (serviceInfo.isMember("description")) {
        auto msg = serviceInfo["description"].asString();
        if (msg.size() > 60) msg = msg.substr(0, 57) + "...";

        LOG(Services, "    Description   :", msg);
    } else {
        LOG(Services, "    Description   : **** MISSING description ****");
    }

    def.classType = serviceInfo.lookup("classType");
    if (!def.classType) def.classType = json::arrayValue;

    // Get the optional node path
    def.nodePath = serviceInfo.lookup<Text>("path");
    if (def.nodePath) {
        LOG(Services, "    node path:", def.nodePath);
    }

    // Save the service definition path to the file
    def.definitionPath = definitionPath;

    // Get the optional url prefix
    def.prefix = serviceInfo.lookup<Text>("prefix");

    // Get the required plans
    if (serviceInfo.isMember("plans")) {
        auto plans = serviceInfo["plans"];
        if (plans.isArray()) def.plans = plans;
    }

    // Build a path on the prefix so we can count the number of
    // components
    Path prefixPath{def.prefix};
    def.prefixComponents = prefixPath.count();

    // Get the capabilities flags
    iTextVector caps = serviceInfo.lookup<iTextVector>("capabilities");

    bool debugMode = false;

    // We now default to remoting enabled. It is cleared by specifying
    // noremote in the capabilities list
    def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::REMOTING;

    // Parse the capabilities
    for (auto &cap : caps) {
        if (cap == "security")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::SECURITY;
        else if (cap == "filesystem")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::FILESYSTEM;
        else if (cap == "substream")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::SUBSTREAM;
        else if (cap == "network")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::NETWORK;
        else if (cap == "datanet")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::DATANET;
        else if (cap == "sync")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::SYNC;
        else if (cap == "internal")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::INTERNAL;
        else if (cap == "catalog")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::CATALOG;
        else if (cap == "nomonitor")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::NOMONITOR;
        else if (cap == "noinclude")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::NOINCLUDE;
        else if (cap == "invoke")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::INVOKE;
        else if (cap == "gpu")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::GPU;
        else if (cap == "nosaas")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::NOSAAS;
        else if (cap == "focus")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::FOCUS;
        else if (cap == "debug")
            debugMode = true;
        else if (cap == "noremote")
            def.capabilities &= ~url::UrlConfig::PROTOCOL_CAPS::REMOTING;
        else if (cap == "deprecated")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::DEPRECATED;
        else if (cap == "experimental")
            def.capabilities |= url::UrlConfig::PROTOCOL_CAPS::EXPERIMENTAL;
        else
            return APERR(Ec::InvalidParam, "Invalid cap setting", cap, "in",
                         definitionPath);
    }

    if (debugMode) {
#ifdef NDEBUG
        return std::optional<ServiceDefinition>{};
#endif  // NDEBUG
    }

    // Get the capabilities flags
    iTextVector actions = serviceInfo.lookup<iTextVector>("actions");

    // Parse the supported actions
    for (auto &action : actions) {
        if (action == "delete") {
            LOG(Services, "    Action        : Delete");
            def.supportedActions |= SUPPORTED_ACTIONS::DELETION;
        } else if (action == "export") {
            LOG(Services, "    Action        : Export");
            def.supportedActions |= SUPPORTED_ACTIONS::EXPORT;
        } else if (action == "download") {
            LOG(Services, "    Action        : Download");
            def.supportedActions |= SUPPORTED_ACTIONS::DOWNLOAD;
        } else
            return APERR(Ec::InvalidParam, "Invalid action setting", action,
                         "in", definitionPath);
    }

    if (serviceInfo.isMember("config"))
        return APERR(Ec::InvalidParam, "Unexpected config section in",
                     definitionPath);

    // Output the lane info
    if (serviceInfo.isMember("lanes")) {
        // Get the lanes array
        const auto &lanes = serviceInfo["lanes"];

        // Iterate through each lane
        for (const auto &laneId : lanes.getMemberNames()) {
            // Get the lane
            auto lane = lanes[laneId];

            // Get the lane's source
            std::string fmt = "";
            for (const auto &dst : lane) {
                if (!fmt.empty()) fmt += ", ";
                fmt += dst.asString();
            }

            fmt = "[" + fmt + "]";

            // Output the lane and its targets
            LOG(Services, "    Lane          :", laneId, " -> ", fmt);
        }
    }

    // Output the lane info
    if (serviceInfo.isMember("input")) {
        // Get the lanes array
        const auto &inputs = serviceInfo["input"];

        // Iterate through each lane
        for (const auto &input : inputs) {
            // Get the laneId and what it outputs
            auto inputLaneId = input["lane"].asString();
            auto outputs = input["output"];

            // If no description, flag it
            if (!input.isMember("description"))
                inputLaneId += " (no description)";

            // Get the lane's source
            std::string fmt = "";
            for (const auto &output : outputs) {
                auto outputLaneIds = output["lane"].asString();

                // If no description, flag it
                if (!output.isMember("description"))
                    outputLaneIds += " (no description)";

                if (!fmt.empty()) fmt += ", ";

                fmt += outputLaneIds;
            }

            fmt = "[" + fmt + "]";

            // Output the lane and its targets
            LOG(Services, "    Input         :", inputLaneId, " -> ", fmt);
        }
    } else {
        LOG(Services, "    Input param   : **** MISSING input ****");
    }

    // Output the tile info
    if (serviceInfo.isMember("tile")) {
        const auto &params = serviceInfo["tile"];

        // Show all parameters
        for (const auto &param : params) {
            // Output the lane and its targets
            LOG(Services, "    Tile param    :", param.asString());
        }
    } else {
        LOG(Services, "    Tile param    : **** MISSING tile  ****");
    }

    // Output the icon info
    if (serviceInfo.isMember("icon")) {
        LOG(Services, "    Icon param    :", serviceInfo["icon"].asString());
    } else {
        LOG(Services, "    Icon param    : **** MISSING icon ****");
    }

    // Save our service definition info
    def.serviceDefinition = _mv(serviceInfo);

    // A C++ node is loaded from its library: without one there is nothing
    // to load
    if (isCppNode && !def.nodePath)
        return APERR(Ec::InvalidParam,
                     "A cpp node requires a path to its shared library in",
                     definitionPath);

    return std::optional<ServiceDefinition>{_mv(def)};
}

//-------------------------------------------------------------------------
/// @details
///		Puts in place the factories a registered definition's "register"
///		asks for; a C++ node brings its own, so it is only declared. A
///		call's custom services never get here: their code is not on this
///		engine
///	@param[in]	def
///		The registered definition
//-------------------------------------------------------------------------
Error IServices::registerFactories(const ServiceDefinition &def) noexcept {
    // A C++ node brings its own factories, so it is only declared here -
    // the "register" field does not apply
    if (def.serviceDefinition.lookup<iText>("node") == "cpp")
        return declareNode(def);

    // Get the node type field - used to figure out factory registration
    const auto registerType = def.serviceDefinition.lookup<iText>("register");

    // Register the factories if needed
    if (registerType == "filter") {
        LOG(Services, "    Register      : Filter");
        auto factoryGlobal =
            Factory::makeFactory<engine::store::filter::python::IFilterGlobal,
                                 engine::store::pythonBase::IPythonGlobalBase>(
                def.logicalType);

        Factory::registerFactory(factoryGlobal);

        auto factoryInstance = Factory::makeFactory<
            engine::store::filter::python::IFilterInstance,
            engine::store::pythonBase::IPythonInstanceBase>(def.logicalType);

        Factory::registerFactory(factoryInstance);
    }

    if (registerType == "endpoint") {
        LOG(Services, "    Register      : Endpoint");
        auto factoryEndpoint = Factory::makeFactory<
            engine::store::filter::python::IFilterEndpoint,
            engine::store::pythonBase::IPythonEndpointBase>(def.logicalType);

        Factory::registerFactory(factoryEndpoint);

        auto factoryGlobal =
            Factory::makeFactory<engine::store::filter::python::IFilterGlobal,
                                 engine::store::pythonBase::IPythonGlobalBase>(
                def.logicalType);

        Factory::registerFactory(factoryGlobal);

        auto factoryInstance = Factory::makeFactory<
            engine::store::filter::python::IFilterInstance,
            engine::store::pythonBase::IPythonInstanceBase>(def.logicalType);

        Factory::registerFactory(factoryInstance);
    }

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Walks one directory of service definitions. Every services.*json
///		under it (recursively) is parsed, refused if still in the old
///		format, resolved and registered. init() runs it over the nodes
///		tree
///	@param[in] path
///		The directory to walk
///	@param[in] mask
///		The file mask to scan with at this level
//-------------------------------------------------------------------------
Error IServices::loadServices(const Path &path, const Text &mask) noexcept {
    // Get the scanner
    file::FileScanner scanner(path / mask);

    // Start the scan - if nothing found, it's okay
    if (auto ccode = scanner.open()) return {};

    // While we have entries
    _forever() {
        // Get the next file
        auto entry = scanner.next();
        if (!entry) return {};

        // If this is a directory, walk into it
        if (entry->second.isDir) {
            auto newPath = path / entry->first;
            if (auto ccode = loadServices(newPath, (Text) "services.*json"))
                return ccode;
            continue;
        }

        // If this is not a services file, skip it
        if (!entry->first.startsWith("services.")) continue;

        // If this is not a json file, skip it
        if (!entry->first.endsWith(".json")) continue;

        // Get the path
        const auto definitionPath = path / entry->first;

        LOG(Services, "Loading", definitionPath);

        // Get the service info
        auto contents = file::fetch<TextChr>(definitionPath);
        if (!contents) continue;

        // Parse it into json
        auto serviceJson = json::parse(*contents);
        if (!serviceJson)
            return APERR(Ec::InvalidJson, serviceJson.ccode().message(), " in",
                         definitionPath);

        // A file with no protocol only defines global property
        // definitions - refused if still in the old format
        if (!serviceJson->lookup<iText>("protocol")) {
            if (auto ccode = requireNewFormat(*serviceJson, definitionPath))
                return ccode;

            LOG(Services, "    Define global fields");
            loadGlobalFields(*serviceJson);
            continue;
        }

        // Parse it the way a custom service is parsed, then keep it
        auto def = parseDefinition(_mv(*serviceJson), definitionPath);
        if (!def) return def.ccode();
        if (!*def) continue;

        const auto logicalType = (*def)->logicalType;
        m_services[logicalType] = _mv(**def);
        if (auto ccode = registerFactories(m_services[logicalType]))
            return ccode;
    }

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Loads all the service definitions
//-------------------------------------------------------------------------
Error IServices::init() noexcept {
    // The sources path if the engine/engtest is running in the dev mode
    auto rootPath = application::projectDir()
                        ? application::projectDir() / "nodes/src/nodes"
                        : "";
    if (!rootPath || !file::exists(rootPath) || !file::isDir(rootPath))
        // The exec path if the engine is running in the prod mode
        rootPath = application::execDir() / "nodes";
    if (!file::exists(rootPath) || !file::isDir(rootPath)) {
        LOG(Services, "Loading skipped: the nodes directory not found");
        return {};
    }

    // Start at the root
    if (auto ccode = loadServices(rootPath, (Text) "*")) return ccode;

    // Update all the fields
    if (auto ccode = updateDefinitions(m_services)) return ccode;

    // Declare any mappers that we not specifically registered
    // with the physical endpoint driver
    if (auto ccode = declareDefaultUrlMappers()) return ccode;

    // And done

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Parses and resolves the caller's custom services and returns a
///		scope that puts them in front of every lookup this thread makes
///		until the scope is destroyed. A non-empty list replaces the
///		custom services of any scope already active on the thread while
///		it lives. A null or empty list means the call brings no custom
///		services, not that it hides them: the scope is empty and the
///		thread keeps seeing the active ones. The Python surface passes
///		an empty list when its caller names none, so a call made from
///		inside another one (a node's code during a validation) still
///		resolves the nodes that call is processing
///	@param[in] custom
///		A JSON array of service definitions, as in services.json. Each
///		may nest at most MaxDepth deep
//-------------------------------------------------------------------------
ErrorOr<IServices::CustomServicesScope> IServices::withCustomServices(
    const json::Value &custom) noexcept {
    if (!custom || custom.empty()) return CustomServicesScope{};
    if (!custom.isArray())
        return APERR(Ec::InvalidParam, "Custom services must be an array");

    // jsoncpp throws on a member of the wrong type; that refuses the call
    auto resolved = _call([&]() -> ErrorOr<ServiceDefinitions> {
        ServiceDefinitions services;
        for (const auto &serviceInfo : custom) {
            if (!serviceInfo.isObject())
                return APERR(Ec::InvalidParam,
                             "A custom service must be a JSON object");

            // Before anything copies or walks it recursively
            if (auto ccode = checkDepth(serviceInfo)) return ccode;

            auto def = parseDefinition(serviceInfo, {});
            if (!def) return def.ccode();
            if (!*def) continue;

            // Refused rather than shadowing: a pipeline names a node by its
            // logical type, so a custom one must never stand in for a
            // registered one
            const auto logicalType = (*def)->logicalType;
            if (m_services.find(logicalType) != m_services.end())
                return APERR(Ec::InvalidParam, "The custom service",
                             logicalType, "is already registered");
            if (services.find(logicalType) != services.end())
                return APERR(Ec::InvalidParam, "The custom service",
                             logicalType, "is listed twice");
            services[logicalType] = _mv(**def);
        }

        // The same property expansion as the start-up scan, bounded for
        // the whole call as well as per definition
        size_t total = 0;
        if (auto ccode = updateDefinitions(services, &total)) return ccode;
        return _mv(services);
    });
    if (!resolved) return resolved.ccode();

    return CustomServicesScope{_mv(*resolved)};
}

//-------------------------------------------------------------------------
/// @details
///		Deinits the service definitions
//-------------------------------------------------------------------------
Error IServices::deinit() noexcept {
    // Let every C++ node pull its factories back out of the registry, while
    // the node modules are still mapped
    Factory::unloadNodes();

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Returns a ptr to the service configuration
/// @param[in] logicalType
///		The protocol type to find
//-------------------------------------------------------------------------
ErrorOr<IServices::ServiceDefinitionPtr> IServices::getServiceDefinition(
    const Text &logicalType) noexcept {
    // The custom services of the call running on this thread first
    if (t_custom) {
        auto custom = t_custom->find((iTextView)logicalType);
        if (custom != t_custom->end()) return &custom->second;
    }

    // Then the registered ones
    auto def = m_services.find((iTextView)logicalType);

    // If we couldn't find it
    if (def == m_services.end())
        return APERR(Ec::InvalidSchema, "The service", logicalType,
                     "was not found");

    // Return it
    return &def->second;
}

//-------------------------------------------------------------------------
/// @details
///		Is this one of the call's own nodes, not a registered one? Its code
///		is not on this engine, so it has no factory
/// @param[in] logicalType
///		The logical type to look for
//-------------------------------------------------------------------------
bool IServices::isCustomService(const Text &logicalType) noexcept {
    return t_custom && t_custom->count((iTextView)logicalType) &&
           !m_services.count((iTextView)logicalType);
}

//-------------------------------------------------------------------------
/// @details
///		Returns a ptr to the service configuration
/// @param[in] logicalType
///		The protocol type to find
//-------------------------------------------------------------------------
ErrorOr<IServices::ServiceDefinitionPtr>
IServices::getServiceDefinitionFromService(
    const json::Value &service) noexcept {
    // Look up the logical type of the service
    ErrorOr<Text> type = IServiceEndpoint::getLogicalType(service);
    if (!type) return type.ccode();

    // And now, lookup the definition
    return getServiceDefinition(*type);
}

//-------------------------------------------------------------------------
/// @details
///		Returns all the service schemas. This is usually called to return
///		to the UI
/// @param[in] includeInternal
///		Also list the services marked "internal", which the UI never
///		shows. A caller that serves definitions not on this engine's disk
///		(EaaS, for the nodes of the node archive) asks for them: their
///		resolved schema has no other source, since getServiceDefinition
///		sees a custom service only inside the call it came with
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::getServiceSchemas(
    bool includeInternal) noexcept {
    json::Value schemas;

    // The registered services, then the custom ones of the call running
    // on this thread
    std::vector<ServiceDefinitions *> sources{&m_services};
    if (t_custom) sources.push_back(t_custom);

    // For each service
    for (auto *services : sources) {
        for (auto &item : *services) {
            // Get the schema
            auto &def = item.second;

            // Get the logical type
            auto logicalType = def.logicalType;

            // If looking for a specific service, skip the rest
            if (ServiceName && ServiceName.val() != logicalType) continue;

            // If this is marked as internal, skip it unless asked for
            if (!includeInternal &&
                (def.capabilities & url::UrlConfig::PROTOCOL_CAPS::INTERNAL))
                continue;

            // Does the caller wants the whole thing
            if (ServiceCat) {
                // Just a list of the services available, return the sections
                schemas[logicalType]["sections"] = json::arrayValue;
                for (const auto &member : def.serviceSchema.getMemberNames())
                    schemas[logicalType]["sections"].append(member);
            } else {
                // Wants the whole thing: the resolved properties, params
                // and capabilities, and a credential's block with its
                // fields resolved
                schemas[logicalType] = def.serviceSchema;
            }

            // Save some additional info
            schemas[logicalType]["title"] =
                def.serviceDefinition["title"].asString();
            schemas[logicalType]["protocol"] =
                def.serviceDefinition["protocol"].asString();
            // Always emitted: the client contract types these as required
            // (prefix "" / plans null when the node declares neither)
            schemas[logicalType]["prefix"] = def.prefix;
            schemas[logicalType]["plans"] = def.plans;
            schemas[logicalType]["capabilities"] = def.capabilities;
            schemas[logicalType]["classType"] = def.classType;
            schemas[logicalType]["actions"] = def.supportedActions;

            // Copy over the lane info
            if (def.serviceDefinition.isMember("description"))
                schemas[logicalType]["description"] =
                    def.serviceDefinition["description"];

            // Copy over the lane info
            if (def.serviceDefinition.isMember("lanes"))
                schemas[logicalType]["lanes"] = def.serviceDefinition["lanes"];

            // Copy over the input info (replaces lanes)
            if (def.serviceDefinition.isMember("input"))
                schemas[logicalType]["input"] = def.serviceDefinition["input"];

            // Copy over the invoke info
            if (def.serviceDefinition.isMember("invoke"))
                schemas[logicalType]["invoke"] = def.serviceDefinition["invoke"];

            // Copy over how work reaches a source (request, listener, scan)
            if (def.serviceDefinition.isMember("sourceKind"))
                schemas[logicalType]["sourceKind"] =
                    def.serviceDefinition["sourceKind"];

            // Copy over the render info
            if (def.serviceDefinition.isMember("tile"))
                schemas[logicalType]["tile"] = def.serviceDefinition["tile"];

            // Copy over the render info
            if (def.serviceDefinition.isMember("icon"))
                schemas[logicalType]["icon"] = def.serviceDefinition["icon"];

            // Copy over the render info
            if (def.serviceDefinition.isMember("documentation"))
                schemas[logicalType]["documentation"] =
                    def.serviceDefinition["documentation"];
        }
    }

    // Clear all the comments
    schemas.clearComments();

    json::Value res;
    res["services"] = _mv(schemas);
    res["version"] = VERSION;

    // Return the schemas of the services
    return _mv(res);
}

}  // namespace engine::store
