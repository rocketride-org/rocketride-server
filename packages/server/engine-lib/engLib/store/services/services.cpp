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

// The layout stamp node modules are checked against at load; only here
// and in each module's node_abi.cpp, so a change of the headers' content hash
// rebuilds those alone
#include <engLib/store/headers/abi.hpp>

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
// Credential types: a node's connection form (see "Credential types"
// below). Each check returns what is wrong as text, empty when nothing is;
// the caller names the type and the file
//-------------------------------------------------------------------------

//-------------------------------------------------------------------------
/// @details
///		The members a node's "credentials" block declares its connection's
///		form with. A block holding any of them declares the form; one
///		holding none references a type that another node declares
//-------------------------------------------------------------------------
static constexpr std::array<const char *, 4> TypeKeys{"label", "description",
                                                      "properties", "oneOf"};

//-------------------------------------------------------------------------
/// @details
///		Does this node "credentials" block declare its connection's form
///		(rather than reference a type another node declares)?
///	@param[in] block
///		The block as authored
//-------------------------------------------------------------------------
static bool declaresType(const json::Value &block) noexcept {
    if (!block.isObject()) return false;
    for (const auto *key : TypeKeys)
        if (block.isMember(key)) return true;
    return false;
}

//-------------------------------------------------------------------------
/// @details
///		Is every character of text one of the allowed ones, and its length
///		1 to max?
//-------------------------------------------------------------------------
static bool isWord(const std::string &text, const char *allowed,
                   size_t max = 64) noexcept {
    if (text.empty() || text.size() > max) return false;
    for (const auto c : text) {
        const bool alnum = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
                           (c >= 'A' && c <= 'Z');
        if (!alnum && (!c || !std::strchr(allowed, c))) return false;
    }
    return true;
}

//-------------------------------------------------------------------------
/// @details
///		A credential type's name: 1 to 64 lowercase letters, digits or
///		"_"
//-------------------------------------------------------------------------
static bool isTypeName(const std::string &name) noexcept {
    for (const auto c : name)
        if (c >= 'A' && c <= 'Z') return false;
    return isWord(name, "_");
}

//-------------------------------------------------------------------------
/// @details
///		The shape of the members that declare a connection's form: an
///		optional "label" (text), an optional "description" (text, or a
///		list of text, joined), the "properties" (the fields a connection
///		holds, as any service's properties are written) and an optional
///		"oneOf" (two or more groups of field names, a connection holding
///		exactly one group)
///	@param[in] decl
///		The block, as authored
//-------------------------------------------------------------------------
static Text checkFormShape(const json::Value &decl) {
    if (!decl.isObject()) return "is not an object";
    if (decl.isMember("label") &&
        (!decl["label"].isString() || decl["label"].asString().empty()))
        return "has a \"label\" that is not non-empty text";
    if (decl.isMember("description")) {
        const auto &description = decl["description"];
        bool text = description.isString();
        if (description.isArray()) {
            text = true;
            for (const auto &part : description)
                if (!part.isString()) text = false;
        }
        if (!text)
            return "has a \"description\" that is not text or a list of text";
    }
    if (!decl["properties"].isArray() || decl["properties"].empty())
        return "has no \"properties\": the fields its connection holds";
    for (const auto &entry : decl["properties"])
        if (!entry.isString() && !entry.isObject())
            return "has a \"properties\" entry that is neither a field name "
                   "nor an object";
    if (decl.isMember("oneOf")) {
        const auto &oneOf = decl["oneOf"];
        bool groups = oneOf.isArray() && oneOf.size() >= 2;
        for (const auto &group : oneOf) {
            if (!groups) break;
            if (!group.isArray() || group.empty()) groups = false;
            for (const auto &member : group)
                if (!member.isString() || member.asString().empty())
                    groups = false;
        }
        if (!groups)
            return "has a \"oneOf\" that is not two or more groups of field "
                   "names";
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The short names of a credential type's expanded fields that hold a
///		value: every leaf with a "path", inside groups and selector
///		branches, but not an array's item (the array is the value)
//-------------------------------------------------------------------------
static void collectFieldNames(const json::Value &properties,
                              std::vector<Text> &names) noexcept {
    for (const auto &property : properties) {
        if (property.isMember("path"))
            names.push_back(property.lookup<Text>("name"));
        if (property.isMember("properties") && property["properties"].isArray())
            collectFieldNames(property["properties"], names);
        if (property.isMember("enum") && property["enum"].isObject())
            for (const auto &branch : property["enum"].getMemberNames()) {
                const auto &fields = property["enum"][branch]["properties"];
                if (fields.isArray()) collectFieldNames(fields, names);
            }
    }
}

//-------------------------------------------------------------------------
/// @details
///		The short names of a credential type's expanded fields it requires
///		("required": true), found where collectFieldNames finds its fields
//-------------------------------------------------------------------------
static void collectRequiredNames(const json::Value &properties,
                                 std::vector<Text> &names) noexcept {
    for (const auto &property : properties) {
        if (property.isMember("path") && property["required"].isBool() &&
            property["required"].asBool())
            names.push_back(property.lookup<Text>("name"));
        if (property.isMember("properties") && property["properties"].isArray())
            collectRequiredNames(property["properties"], names);
        if (property.isMember("enum") && property["enum"].isObject())
            for (const auto &branch : property["enum"].getMemberNames()) {
                const auto &fields = property["enum"][branch]["properties"];
                if (fields.isArray()) collectRequiredNames(fields, names);
            }
    }
}

//-------------------------------------------------------------------------
/// @details
///		A node block's "matches": an object of the connection's field to the
///		node config's path whose value must equal it (azure's account label
///		and its connection's account, R344). The server compares them at a
///		start and a validation; the engine checks only the shape
///	@param[in] block
///		The node's "credentials" block
//-------------------------------------------------------------------------
static Text checkMatches(const json::Value &block) {
    if (!block.isMember("matches")) return {};
    const auto &matches = block["matches"];
    if (!matches.isObject() || matches.empty())
        return "has \"matches\" that is not an object of field to path";
    // A path of only whitespace names none, as the server reads it (it
    // trims a path: task_credentials._read_matches)
    for (const auto &field : matches.getMemberNames())
        if (field.empty() || !matches[field].isString() ||
            matches[field].asString().find_first_not_of(" \t\r\n\f\v") ==
                std::string::npos)
            return _ts("has \"matches\" whose \"", field,
                       "\" names no config path");
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		A node block's "when": an object of the node's root setting to the
///		values under which the declaration applies (one auth mode of a node
///		on a connection, its other modes on none). A null among the values
///		is the setting absent or empty once resolved. The server decides at
///		a start and a validation whether it applies to a node; the engine
///		checks only the shape. Whether each key is a root setting of the
///		node, and each text one its enum lists, is the server's check,
///		which sees the node's schema (task_credentials.read_when)
///	@param[in] block
///		The node's "credentials" block
//-------------------------------------------------------------------------
static Text checkWhen(const json::Value &block) {
    if (!block.isMember("when")) return {};
    const auto &when = block["when"];
    if (!when.isObject() || when.empty())
        return "has \"when\" that is not an object of root setting to values";
    for (const auto &key : when.getMemberNames()) {
        if (key.empty()) return "has \"when\" naming a setting with no name";
        const auto &values = when[key];
        bool listed = values.isArray() && !values.empty();
        // The texts seen so far, in a set: a long list is read once, not
        // searched again for every value. A null is tracked apart
        bool sawNull = false;
        std::unordered_set<std::string> seen;
        for (const auto &value : values) {
            if (!listed) break;
            if (value.isNull()) {
                // Null once: the setting absent or empty
                if (sawNull) listed = false;
                sawNull = true;
            } else if (!value.isString() || value.asString().empty() ||
                       !seen.insert(value.asString()).second)
                listed = false;
        }
        if (!listed)
            return _ts("has \"when\" whose \"", key,
                       "\" is not a list of values, each non-empty text or "
                       "null, and each once");
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Reads a node's "credentials" block: one object naming its "type",
///		and the node's own "scopes", "matches", "needs" and "when". With
///		any of TypeKeys it declares its connection's form (checkFormShape);
///		with none it references a type another node declares
///	@param[in] block
///		The block as authored
//-------------------------------------------------------------------------
static Text checkCredentialsBlock(const json::Value &block) {
    if (!block.isObject()) return "is not one object";
    if (!block["type"].isString() || !isTypeName(block["type"].asString()))
        return "names no \"type\" of 1 to 64 lowercase letters, digits or _";
    if (auto wrong = checkMatches(block)) return wrong;
    if (auto wrong = checkWhen(block)) return wrong;
    // What the node needs of its database ("pgvector"), which its connection's
    // Test checks: a list of known needs, each once, whether the block
    // references a type or declares its form. Whether the type can
    // meet one is the server's check (task_credentials._read_needs)
    if (block.isMember("needs")) {
        const auto &needs = block["needs"];
        bool known = needs.isArray();
        std::vector<std::string> seen;
        for (const auto &need : needs) {
            if (!need.isString() || need.asString() != "pgvector" ||
                std::find(seen.begin(), seen.end(), need.asString()) !=
                    seen.end())
                known = false;
            else
                seen.push_back(need.asString());
        }
        if (!known)
            return "has \"needs\" that are not a list of what the node needs "
                   "of its database, each once: pgvector";
    }
    for (const auto &member : block.getMemberNames())
        if (member != "type" && member != "scopes" && member != "matches" &&
            member != "needs" && member != "when" &&
            std::find_if(TypeKeys.begin(), TypeKeys.end(), [&](const char *key) {
                return member == key;
            }) == TypeKeys.end())
            return _ts("has the unknown member \"", member, "\"");
    if (declaresType(block))
        if (auto wrong = checkFormShape(block))
            return _ts("declares a form that ", wrong);
    if (block.isMember("scopes") && !block["scopes"].isArray())
        return "has \"scopes\" that are not a list";
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Lists names for a message: "a", "a and b", "a, b and c"
//-------------------------------------------------------------------------
static Text joinNames(std::vector<Text> names) {
    std::sort(names.begin(), names.end());
    Text joined;
    for (size_t index = 0; index < names.size(); ++index) {
        if (index && index + 1 == names.size())
            joined += " and ";
        else if (index)
            joined += ", ";
        joined += names[index];
    }
    return joined;
}

//-------------------------------------------------------------------------
/// @details
///		Names a service for a message: its file, or a custom service's
///		logical type (it has no file)
//-------------------------------------------------------------------------
static Text describeService(const IServices::ServiceDefinition &def) {
    if (def.definitionPath) return _ts(def.definitionPath);
    return _ts("the custom service ", def.logicalType);
}

//-------------------------------------------------------------------------
/// @details
///		The label of a connection form that names none: its node's title,
///		else its node's logical type
//-------------------------------------------------------------------------
static Text formLabel(const IServices::ServiceDefinition &def) {
    const auto title = def.serviceDefinition.lookup<Text>("title");
    if (!title.empty()) return title;
    return _ts(def.logicalType);
}

//-------------------------------------------------------------------------
/// @details
///		How one node's resolved form of a type differs from the form the
///		first node of the type gave, in words; empty when the two are the
///		same. Every node of a type declares the same form: the same fields
///		(each by path, by name for a field with none), defined the same and
///		listed in the same order, the same label, description and "oneOf"
///		groups. Nothing is merged: a walk and a call settle a type alike
///		because each takes one form, never a union of several
///	@param[in] first
///		The form the first node of the type gave
///	@param[in] form
///		This node's resolved form
///	@param[in] firstName
///		Who gave the first form, named when it holds a field the other lacks
///	@param[in] formName
///		Who gave this one, named the same way
//-------------------------------------------------------------------------
static Text formDifference(const json::Value &first, const json::Value &form,
                           const Text &firstName, const Text &formName) {
    const auto keyOf = [](const json::Value &field) {
        const auto path = field.lookup<Text>("path");
        return path.empty() ? field.lookup<Text>("name") : path;
    };
    const auto find = [&](const json::Value &fields, const Text &key) {
        for (const auto &field : fields)
            if (keyOf(field) == key) return &field;
        return static_cast<const json::Value *>(nullptr);
    };
    const auto &theirs = first["properties"];
    const auto &ours = form["properties"];
    for (const auto &field : theirs) {
        const auto key = keyOf(field);
        const auto *same = find(ours, key);
        if (!same) return _ts("the field \"", key, "\" is only in ", firstName);
        if (!(*same == field))
            return _ts("it defines the field \"", key, "\" differently");
    }
    for (const auto &field : ours)
        if (!find(theirs, keyOf(field)))
            return _ts("the field \"", keyOf(field), "\" is only in ", formName);
    for (json::ArrayIndex index = 0; index < theirs.size(); ++index)
        if (keyOf(theirs[index]) != keyOf(ours[index]))
            return "its fields are listed in another order";
    if (!(first["label"] == form["label"])) return "its label differs";
    if (!(first["description"] == form["description"]))
        return "its description differs";
    if (!(first["oneOf"] == form["oneOf"]))
        return "its \"oneOf\" groups differ (compared in order)";
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The refusal of a form that differs from the first of its type
///	@param[in] name
///		The type's name
///	@param[in] difference
///		How it differs (formDifference)
///	@param[in] first
///		Who gave the first form
///	@param[in] other
///		Who gave this one
//-------------------------------------------------------------------------
static Error formsDiffer(const Text &name, const Text &difference,
                         const Text &first, const Text &other) {
    return APERR(Ec::InvalidParam, "The credential type", name,
                 "is declared one way in", first, "and another in", other,
                 _ts("(", difference, ")"),
                 "- every node of a type declares the same form");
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
//			"trim": false keeps a connection field's surrounding
//			whitespace: a connection's text field is otherwise trimmed of
//			the spaces, tabs, CRs and LFs around it when it is saved, unless
//			it is multi-line ("format": "textarea"). Only false is
//			meaningful; any other value is a load error. A password field
//			declares it: a password's whitespace is its own. The server's
//			rule is the same (credential_types.py)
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
//			Only for a node that has one: the credential type its block
//			(see below) names or declares, resolved (see "Credential
//			types"), with the node's "scopes" as authored -
//			so a UI renders the Add connection form from its fields.
//
//	Property definition file
//	-----------------------------------
//	A property definition file does not define a service itself (it names
//	no protocol); it contributes propertyDefinitions available to every
//	service:
//
//		{
//			"propertyDefinitions": {
//				"aws.bucket": {...}
//			}
//		}
//
//	That is its only member: any other ("credentials" included) is a load
//	error naming the file. core/services.credentials.json, which held the
//	shared credential types before every node declared its own form, is
//	ignored by its name, unread, when an install upgraded in place still
//	has it.
//
//	Credential types
//	-----------------------------------
//	A credential type is the form of a connection to an outside service:
//	the fields a connection of that type holds. A node that reaches such a
//	service declares the form in its own "credentials" block, beside the
//	block's "type" (the type's name, which a saved connection keeps):
//
//		"label" (optional):
//			What the Add connection form shows. Without one, the label is
//			the title of the first node (by logical type) that declares
//			the type.
//		"description" (optional):
//			A string, or a list of strings, joined.
//		"properties" (required):
//			The connection's fields, written as any service's properties
//			(names, {"base": ...} specifiers or inline objects; local or
//			global definitions), expanded in a namespace of their own:
//			none is the node's config, so none is registered as one of its
//			secret leaves and none may be a parameter. A field's short
//			name is what the node reads out of the fields the credential
//			call hands it. "scopes" (in the list itself, not in a group or
//			branch), when the form has it, is what the connection allows:
//			a list of names, an "array" whose item (when it declares one)
//			is a "string".
//		"oneOf" (optional):
//			Two or more groups of field names: a connection holds exactly
//			one group. Every name is one of the form's fields, none is a
//			field the form requires, and none is in two groups.
//
//	Several nodes may declare one type (the nodes of one provider). The
//	types are settled once the whole directory is scanned, so the order
//	files load in changes nothing. Every node of one type declares the
//	same form: the same fields, defined the same and listed in the same
//	order, the same label, description and "oneOf" groups. A form that
//	differs from the first of its type (by logical type) is refused,
//	naming both files and how it differs; nothing is merged. A block with
//	none of the form's members references a type another node declares.
//
//	core/services.credentials.json, which held the shared types before
//	every node declared its own form, is ignored when an install upgraded
//	in place still has it.
//
//	A type's name is 1 to 64 lowercase letters, digits or "_". A call's
//	custom services (a production install's Python nodes arrive so) may
//	declare forms and reference types, for the call alone
//	(settleCallTypes), by the same rule: each form a call declares is the
//	registered type's form, or, for a type no registered node declares,
//	the form of the call's first declarer of it. One that differs refuses
//	the call.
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
//      "permission": "read" | "write" | "destructive"
//          The most the node can do with any settings. Passed through to
//          getServiceDefinitions; the server counts an undeclared
//          permission as "destructive"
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
//			The credential the node reaches an outside service with. It
//			names a credential type and, with "properties", declares the
//			type's form, the fields its connection holds:
//				{
//					"type": "qdrant",
//					"properties": ["qdrant.url", "qdrant.apikey"],
//					"scopes": [{"field": "collection"}]
//				}
//			Every node of one type declares the same form (see "Credential
//			types"); a block without "properties" references a type
//			another node declares. A form's fields are top-level fields
//			only. "scopes", "needs", "matches" and "when" are the node's
//			own and pass through as authored: the server reads and checks
//			them (ai.modules.task.task_credentials).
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
//	nor be listed twice, the forms it declares settle with the registered
//	ones of their type (settleCallTypes) and may not change a type the
//	engine's own nodes declare, its icon must be
//	inline (a data: URL), a property that contains itself is refused,
//	its JSON and its property expansion nest at most MaxDepth deep, and
//	its expansion is bounded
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
///		The file that held the shared credential types before every node
///		declared its own form, relative to the nodes directory a walk
///		starts at. A copy an earlier release left there is ignored
//-------------------------------------------------------------------------
static constexpr const char *SharedCredentialsDir = "core";
static constexpr const char *SharedCredentialsFile =
    "services.credentials.json";
static constexpr const char *RetiredCoreFiles[] = {
    "services.all.json",
    "services.common.remote.json",
};

//-------------------------------------------------------------------------
/// @details
///		Reads a property definition file (one that names no protocol) into
///		the walk: its propertyDefinitions join the global property name
///		space. "propertyDefinitions" is its only member; anything else
///		refuses the file, so nothing it holds is ever silently ignored. A
///		credential type is the form the nodes that use it declare: the
///		file that held the shared types (SharedCredentialsFile) never gets
///		here, scanServices ignores it by its name
///	@param[in] definition
///		The full parsed json definition
///	@param[in] definitionPath
///		The file, for the errors
///	@param[in,out] scan
///		The walk
//-------------------------------------------------------------------------
Error IServices::readSharedFile(const json::Value &definition,
                                const Path &definitionPath, Scan &scan) {
    for (const auto &member : definition.getMemberNames())
        if (member != "propertyDefinitions")
            return APERR(Ec::InvalidJson, "Unknown member", member,
                         "in the property definition file", definitionPath,
                         "- it may declare only \"propertyDefinitions\"");

    if (definition.isMember("propertyDefinitions")) {
        const auto &fields = definition["propertyDefinitions"];
        if (!fields.isObject())
            return APERR(Ec::InvalidJson,
                         "\"propertyDefinitions\" is not an object in",
                         definitionPath);
        for (const auto &field : fields.getMemberNames())
            scan.fields[field] = fields[field];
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
            // Laid one over the other only as objects: merging into or from
            // anything else throws
            if (!globalField->second.isObject() ||
                !privateField->second.isObject())
                return APERR(Ec::InvalidParam, "The property definition",
                             fieldId, "is not an object, in",
                             context.def.definitionPath);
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

    // Each branch is an object: a string or a number is refused, never read
    // (isMember throws on one)
    for (const auto &branchName : branchNames)
        if (!branches[branchName].isObject())
            return APERR(Ec::InvalidParam, "The selector branch", branchName,
                         "is not an object, in", context.def.definitionPath);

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
    } else if (property.isMember("enum") && property["enum"].isArray()) {
        auto checkPreconfigRef = [&](const json::Value &item) -> Error {
            if (item.isString()) {
                const Text value = item.asString();
                if (value.startsWith("*>preconfig"))
                    return APERR(Ec::InvalidJson,
                                 "Old-format preconfig enum reference", value,
                                 "is not supported - expand profiles into "
                                 "literal enum values in",
                                 context.def.definitionPath);
            }
            return {};
        };
        for (const auto &entry : property["enum"]) {
            if (entry.isArray()) {
                for (const auto &el : entry)
                    if (auto ccode = checkPreconfigRef(el)) return ccode;
            } else if (auto ccode = checkPreconfigRef(entry)) {
                return ccode;
            }
        }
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
        if (!field.isObject()) return APERR(Ec::InvalidParam, "The property definition", originalId,
                         "is not an object, in", context.def.definitionPath);
    }
    // Neither a name nor an object: refused, never read (isMember throws on
    // a number, a boolean or a list)
    else if (!property.isObject()) {
        return APERR(Ec::InvalidParam,
                     "A property entry is neither a field name nor an object, "
                     "in",
                     context.def.definitionPath);
    }
    // A {"base": name, ...overrides} reference
    else if (property.isMember("base")) {
        originalId = property.lookup<Text>("base");

        auto resolved = lookupField(context, originalId);
        if (!resolved) return resolved.ccode();
        if (auto ccode = charge(context, weigh(*resolved))) return ccode;

        field = *resolved;
        if (!field.isObject()) return APERR(Ec::InvalidParam, "The property definition", originalId,
                         "is not an object, in", context.def.definitionPath);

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
        if (!base.isObject()) return APERR(Ec::InvalidParam, "The property definition", aliasId,
                         "is not an object, in", context.def.definitionPath);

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

    // "trim" says only false: a secret that keeps its whitespace; any
    // other value would read as a rule it is not, so it is a load error
    if (field.isMember("trim") &&
        !(field["trim"].isBool() && !field["trim"].asBool()))
        return APERR(Ec::InvalidParam, "\"trim\" on property",
                     field.lookup<Text>("name"), "in",
                     context.def.definitionPath,
                     "may only be false: only \"trim\": false is meaningful");

    // A "secret" or "readonly" leaf is registered by its path. Nothing
    // encrypts or decrypts a stored config any more; the registration is
    // what names a node's secret settings to the editor and the connection
    // machinery, which read it through the RESOLVED schema rather than
    // through this map. It is NOT what the sealed-only refusal reads: that
    // one takes the paths from the stored block's own "secure" array, so a
    // pipeline an older engine saved is judged by what it carries and not
    // by what its node declares today. A hoisted leaf is expanded
    // once, so it lands once at its hoisted path; "secret" wins when both
    // flags are set. A leaf without a path (or an empty one) is never
    // registered, and a secret inside an array item is a load error: a
    // reader addressed by path has no "[]" semantics, so such a value
    // could never be named. A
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
                context.def.flaggedPaths[path] = PARAM_TYPE::READONLY;
            if (isFlagged("secret"))
                context.def.flaggedPaths[path] = PARAM_TYPE::SECURE;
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
///		Resolves one connection form - see "Credential types" at the top of
///		this file: its shape is checked and its fields are expanded like a
///		node's properties (in a namespace of their own, never the node's
///		config). Only the form's members are read (TypeKeys); a shared
///		type's other members are ignored
///	@param[in,out] context
///		The context its fields expand in: a node's (its local property
///		definitions and the walk's global ones), or the walk's for a shared
///		type
///	@param[in] name
///		The type's name
///	@param[in] decl
///		The block, or the shared type, as authored
///	@returns
///		{type, label (when given), description (when given, joined),
///		properties (expanded), oneOf (when given)}
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::resolveCredentialType(ServiceContext &context,
                                                      const Text &name,
                                                      const json::Value &decl) {
    const auto refuse = [&](const Text &wrong) -> Error {
        return APERR(Ec::InvalidParam, "The credential type", name, "in",
                     describeService(context.def), wrong);
    };

    if (!isTypeName(name))
        return refuse(
            "does not have a name of 1 to 64 lowercase letters, "
            "digits or _");
    if (auto wrong = checkFormShape(decl)) return refuse(wrong);

    // Its fields, expanded like the node's properties, in their own
    // namespace and from their own root
    auto specifiers = decl["properties"];
    context.credential = true;
    auto fields = expandProperties(context, specifiers);
    context.credential = false;
    if (!fields) return fields.ccode();

    // A form's fields are top-level fields: the node reads each by its name
    // (fields["host"]) and the server reads the form's top level only, so a
    // field inside a group or a selector's branch would be one neither saw
    for (const auto &field : *fields) {
        if (field.isMember("properties"))
            return refuse(_ts("has the group ", field.lookup<Text>("name"),
                              " among its fields: a form's fields are "
                              "top-level fields only"));
        if (field["enum"].isObject())
            for (const auto &branch : field["enum"].getMemberNames())
                if (field["enum"][branch].isMember("properties"))
                    return refuse(_ts("has the selector ",
                                      field.lookup<Text>("name"),
                                      ", whose branches hold fields: a form's "
                                      "fields are top-level fields only"));
    }

    // A "oneOf" group names the form's fields, each in one group only, and
    // none the form requires: a connection holds one group or another
    if (decl.isMember("oneOf")) {
        std::vector<Text> names, required, grouped;
        collectFieldNames(*fields, names);
        collectRequiredNames(*fields, required);
        for (const auto &group : decl["oneOf"])
            for (const auto &member : group) {
                const Text field{member.asString()};
                if (std::find(names.begin(), names.end(), field) == names.end())
                    return refuse(_ts("has a \"oneOf\" that names $", field,
                                      ", which is none of its fields"));
                if (std::find(required.begin(), required.end(), field) !=
                    required.end())
                    return refuse(_ts(
                        "has a \"oneOf\" that names $", field,
                        ", a field the type requires - a connection holds "
                        "one group or another"));
                if (std::find(grouped.begin(), grouped.end(), field) !=
                    grouped.end())
                    return refuse(_ts("has a \"oneOf\" that names $", field,
                                      " in two groups"));
                grouped.push_back(field);
            }
    }

    // The "scopes" field holds what a connection allows, a list of names,
    // as the server saves it (cmd_credentials.py, _scope_list): a field of
    // another shape would load, and no connection of the type could be
    // saved
    for (const auto &field : *fields) {
        if (field.lookup<Text>("path") != "scopes") continue;
        const auto &item = field["item"];
        if (field.lookup<Text>("type") != "array" ||
            (field.isMember("item") &&
             (!item.isObject() || !item["type"].isString() ||
              item["type"].asString() != "string")))
            return refuse(
                "has a \"scopes\" field that is not a list of names "
                "(\"type\": \"array\" of \"string\" items), where a "
                "connection lists what it allows");
    }

    // The resolved form
    json::Value type;
    type["type"] = name;
    for (const auto *key : TypeKeys)
        if (decl.isMember(key) && std::strcmp(key, "properties"))
            type[key] = decl[key];
    if (type.isMember("description")) resolveString(type["description"]);
    type["properties"] = _mv(*fields);
    return type;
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

    // A node's credential: the type its block names, as settled for it -
    // by the walk (the one form every node of it declares,
    // settleCredentialTypes), or, while a call's custom services are
    // built, by the call (settleCallTypes, by the same rule); the node's
    // "scopes" ride along as authored
    if (def.serviceDefinition.isMember("credentials")) {
        const auto &block = def.serviceDefinition["credentials"];
        if (auto wrong = checkCredentialsBlock(block))
            return APERR(Ec::InvalidParam, "The credentials block of",
                         describeService(def), wrong);

        const auto name = block.lookup<Text>("type");
        const auto *known = findType(name);

        json::Value credential;
        if (known) {
            credential = known->schema;
            if (auto ccode = charge(context, weigh(credential))) return ccode;
        } else if (declaresType(block)) {
            // A definition built on its own, outside a walk or a call: its
            // own form, registered nowhere
            auto resolved = resolveCredentialType(context, name, block);
            if (!resolved) return resolved.ccode();
            credential = _mv(*resolved);
            if (!credential.isMember("label"))
                credential["label"] = formLabel(def);
        } else
            return APERR(Ec::InvalidParam, "The credentials block of",
                         describeService(def), "references the type", name,
                         "which no node declares");

        if (block.isMember("scopes")) credential["scopes"] = block["scopes"];
        schema["credentials"] = _mv(credential);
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

    // A node's library is beside its definition: in the node's installed
    // folder, where the run unpacked the package it downloaded, or in its
    // seed folder, which the build stages it into. The node sources
    // (--nodes=<source tree>) hold a definition and no library; that node's
    // library is the installed one, resolved against the executable, and
    // when the node is not installed (an engine with no server to download
    // it from), the one this build staged in its seed folder.
    auto libPath = nodeParent / libName;
    if (!file::exists(libPath)) {
        libPath = application::execDir() / "nodes" / nodeDir / libName;
        const auto seeded =
            application::execDir() / "seed" / "nodes" / nodeDir / libName;
        if (!file::exists(libPath) && file::exists(seeded)) libPath = seeded;
    }

    LOG(Services, "    Node library  :", libPath);

    // The layout the module must have been built against: this engine's,
    // checked when it is loaded
    Factory::nodeAbi() = abiStamp();

    // Declared under the logical type its factories register with
    return Factory::registerNode(def.logicalType, libPath);
}

//-------------------------------------------------------------------------
/// @details
///		Rejects a parsed services.*json that is still in the old format.
///		A property definition file declares "propertyDefinitions" or
///		"credentials" (the old format used "fields"); a service definition
///		declares "properties" (the old format used "shape"). Either
///		omission is a hard load error naming the file - there is no
///		runtime acceptance of the old format
///	@param[in] serviceInfo
///		The parsed file
///	@param[in] definitionPath
///		The file's path, for the error
//-------------------------------------------------------------------------
Error IServices::requireNewFormat(const json::Value &serviceInfo,
                                  const Path &definitionPath) {
    // No protocol: a property definition file
    if (!serviceInfo.lookup<iText>("protocol")) {
        if (!serviceInfo.isMember("propertyDefinitions") &&
            !serviceInfo.isMember("credentials"))
            return APERR(Ec::InvalidJson,
                         "Old-format property definitions (\"fields\") are "
                         "not supported - declare \"propertyDefinitions\" in",
                         definitionPath);
    } else if (!serviceInfo.isMember("properties")) {
        // A service definition
        return APERR(Ec::InvalidJson,
                     "Old-format service definition (\"shape\") is not "
                     "supported - declare \"properties\" in",
                     definitionPath);
    }

    if (serviceInfo.isMember("fields"))
        return APERR(Ec::InvalidJson,
                     "Old-format \"fields\" is not supported - rename "
                     "\"fields\" to \"propertyDefinitions\" in",
                     definitionPath);

    if (serviceInfo.isMember("shape"))
        return APERR(Ec::InvalidJson,
                     "Old-format \"shape\" is not supported - remove \"shape\" "
                     "and declare \"properties\" in",
                     definitionPath);

    if (serviceInfo.isMember("preconfig"))
        return APERR(Ec::InvalidJson,
                     "Old-format \"preconfig\" is not supported - expand "
                     "profiles into \"properties\" and remove \"preconfig\" in",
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

    // A node's credential is one object that references a type or declares
    // its form
    if (info.isMember("credentials"))
        if (auto wrong = checkCredentialsBlock(info["credentials"]))
            return APERR(Ec::InvalidParam, "The credentials block of", protocol,
                         wrong);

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

    // The most the node can do with any settings (an undeclared permission
    // is read as "destructive" by the server, never decided here)
    if (info.isMember("permission")) {
        const auto &permission = info["permission"];
        if (!permission.isString() ||
            (permission.asString() != "read" &&
             permission.asString() != "write" &&
             permission.asString() != "destructive"))
            return refuse("permission",
                          "one of \"read\", \"write\" or \"destructive\"");
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Visits each condition of a service definition: the "when" of its
///		"credentials" block and of each conditional "legacy.dropped" entry
///		({"key": ..., "when": {...}}). A condition maps a root setting to
///		its values, and a node may key one by a setting named
///		"description": resolveDescriptions must not join that list of
///		values into one text, as it does a description given as lines.
///		Which slots are visited depends only on the members present, never
///		on a condition's value, so two visits find the same slots in the
///		same order
///	@param[in,out] info
///		The service definition as authored
///	@param[in] visit
///		Called with each condition's slot
//-------------------------------------------------------------------------
template <typename Visit>
static void forEachCondition(json::Value &info, Visit &&visit) {
    if (!info.isObject()) return;
    if (info.isMember("credentials")) {
        auto &block = info["credentials"];
        if (block.isObject() && block.isMember("when")) visit(block["when"]);
    }
    if (!info.isMember("legacy")) return;
    auto &legacy = info["legacy"];
    if (!legacy.isObject() || !legacy.isMember("dropped")) return;
    auto &dropped = legacy["dropped"];
    if (!dropped.isArray()) return;
    for (auto &entry : dropped)
        if (entry.isObject() && entry.isMember("when")) visit(entry["when"]);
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

    // Resolve all the descriptions fields. The conditions are set aside
    // first and put back after, unchanged: a "when" keyed by a setting
    // named "description" holds a list of values, never lines of text
    std::vector<json::Value> conditions;
    forEachCondition(serviceInfo, [&](json::Value &when) {
        conditions.emplace_back();
        conditions.back().swap(when);
    });
    resolveDescriptions(serviceInfo);
    size_t restored = 0;
    forEachCondition(serviceInfo, [&](json::Value &when) {
        if (restored < conditions.size()) when.swap(conditions[restored++]);
    });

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
        else if (cap == "multitenant")
            return APERR(Ec::InvalidParam,
                         "The \"multitenant\" capability is retired (engines "
                         "now share by shape) - remove \"multitenant\" from "
                         "\"capabilities\" in",
                         definitionPath);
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
///		Checks a call's custom services' credential blocks: a block that
///		references a type names one a registered node declares or one of
///		them declares. The forms they declare are settled with the
///		registered ones by settleCallTypes
///	@param[in] services
///		The call's custom services
//-------------------------------------------------------------------------
Error IServices::checkDeclarations(const ServiceDefinitions &services) {
    std::set<Text> declared;
    for (const auto &item : services) {
        const auto &block = item.second.serviceDefinition["credentials"];
        if (block.isObject() && block["type"].isString() && declaresType(block))
            declared.insert(Text{block["type"].asString()});
    }
    for (const auto &item : services) {
        const auto &def = item.second;
        if (!def.serviceDefinition.isMember("credentials")) continue;
        const auto &block = def.serviceDefinition["credentials"];
        if (!block["type"].isString() || declaresType(block)) continue;
        const Text name{block["type"].asString()};
        if (m_credentialTypes.find(name) == m_credentialTypes.end() &&
            declared.find(name) == declared.end())
            return APERR(Ec::InvalidParam, "The credentials block of",
                         describeService(def), "references the type", name,
                         "which no node declares");
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Resolves the form a call's custom service declares, in its own
///		context: its local property definitions, over the registered
///		global ones (lookupField). A form with no label takes the
///		service's title (formLabel)
///	@param[in] def
///		The custom service
///	@param[in] block
///		Its credentials block, which declares a form
///	@param[in,out] total
///		The JSON values the call has expanded so far
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::resolveCustomForm(ServiceDefinition &def,
                                                  const json::Value &block,
                                                  size_t *total) {
    // Its local definitions only: lookupField lays them over the registered
    // global ones, local members winning, as the walk's context does. Its
    // expansion counts toward the call's bound (MaxExpandedPerCall)
    ServiceContext context(def);
    context.total = total;
    const auto &local = def.serviceDefinition["propertyDefinitions"];
    if (local.isObject())
        for (const auto &field : local.getMemberNames())
            context.privateFields[field] = local[field];

    auto resolved =
        resolveCredentialType(context, block.lookup<Text>("type"), block);
    if (!resolved) return resolved.ccode();
    if (!resolved->isMember("label")) (*resolved)["label"] = formLabel(def);
    return resolved;
}

//-------------------------------------------------------------------------
/// @details
///		Settles the credential types a call's custom services declare by
///		the walk's own rule (settleCredentialTypes), so a type resolves
///		the same whether its nodes were walked or arrive as custom
///		services (a production install serves its Python nodes so): every
///		declarer of a type declares the same form. A type the engine's own
///		nodes declare is the registered one, and each of the call's forms
///		of it must be that form; for a type no registered node declares,
///		each must be the form of the call's first declarer, by logical
///		type. A form that differs refuses the call, naming how
///		(formDifference). What is settled is the call's alone: it is read
///		before the registered types while the call's scope lives, and
///		never registered
///	@param[in,out] services
///		The call's custom services
///	@param[in,out] total
///		The JSON values the call has expanded so far: the forms resolved
///		here count toward the call's bound, as its definitions do
//-------------------------------------------------------------------------
ErrorOr<IServices::CredentialTypes> IServices::settleCallTypes(
    ServiceDefinitions &services, size_t *total) {
    CredentialTypes settled;
    std::map<Text, Text> firsts;
    for (auto &[logicalType, def] : services) {
        if (!def.serviceDefinition.isMember("credentials")) continue;
        const auto &block = def.serviceDefinition["credentials"];
        if (auto wrong = checkCredentialsBlock(block))
            return APERR(Ec::InvalidParam, "The credentials block of",
                         describeService(def), wrong);
        if (!declaresType(block)) continue;
        auto form = resolveCustomForm(def, block, total);
        if (!form) return form.ccode();

        const auto name = block.lookup<Text>("type");
        const Path path = def.definitionPath.empty()
                              ? Path{_ts("custom service ", logicalType)}
                              : def.definitionPath;
        const auto who = _ts(logicalType, " (", path, ")");
        auto found = settled.find(name);
        if (found == settled.end()) {
            // The first of the call's forms of the type is held against the
            // registered one, if the engine's own nodes declare the type
            if (const auto registered = m_credentialTypes.find(name);
                registered != m_credentialTypes.end()) {
                found = settled.emplace(name, registered->second).first;
                firsts[name] = _ts(registered->second.definitionPath);
            } else {
                settled.emplace(name, CredentialType{_mv(*form), path});
                firsts[name] = who;
                continue;
            }
        }
        if (const auto difference = formDifference(found->second.schema, *form, firsts[name], who);
            !difference.empty())
            return formsDiffer(name, difference, firsts[name], who);
    }
    return settled;
}

//-------------------------------------------------------------------------
/// @details
///		A credential type by name: the call's settled one while a call's
///		custom services are in scope on this thread, else the registered
///		one; nullptr when neither has it
///	@param[in] name
///		The type's name
//-------------------------------------------------------------------------
const IServices::CredentialType *IServices::findType(const Text &name) {
    if (t_customTypes)
        if (const auto found = t_customTypes->find(name);
            found != t_customTypes->end())
            return &found->second;
    if (const auto found = m_credentialTypes.find(name);
        found != m_credentialTypes.end())
        return &found->second;
    return nullptr;
}

//-------------------------------------------------------------------------
/// @details
///		Resolves the form a node's credentials block declares, in the
///		node's own context: its local property definitions laid over the
///		walk's global ones, local members winning, as lookupField does
///		once the walk's definitions are registered. A form with no label
///		takes the node's title (formLabel)
///	@param[in] def
///		The node
///	@param[in] fields
///		The walk's global property definitions
///	@param[in] block
///		The node's credentials block, which declares a form
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::resolveNodeForm(ServiceDefinition &def,
                                                const ServiceFields &fields,
                                                const json::Value &block) {
    ServiceContext context(def);
    context.privateFields = fields;
    const auto &local = def.serviceDefinition["propertyDefinitions"];
    if (local.isObject())
        for (const auto &field : local.getMemberNames()) {
            const auto global = fields.find(field);
            if (global != fields.end() && global->second.isObject() &&
                local[field].isObject()) {
                auto merged = global->second;
                merged.merge(local[field]);
                context.privateFields[field] = _mv(merged);
            } else
                context.privateFields[field] = local[field];
        }

    auto resolved =
        resolveCredentialType(context, block.lookup<Text>("type"), block);
    if (!resolved) return resolved.ccode();
    if (!resolved->isMember("label")) (*resolved)["label"] = formLabel(def);
    return resolved;
}

//-------------------------------------------------------------------------
/// @details
///		Settles the credential types a walk found, once the walk is done,
///		so the order the files were read in changes nothing:
///		- every node's form is resolved in its own context (its local
///		  property definitions over the walk's global ones), and every
///		  node of a type declares the same form: one that differs from
///		  the first, by logical type, is refused, naming both and how
///		  (formDifference). Nothing is merged, so a type is what any one
///		  of its nodes declares, walked or served in a call
///		  (settleCallTypes);
///		- every block that references a type names a settled one.
///		Only when everything holds are the types registered
///	@param[in,out] scan
///		The walk
//-------------------------------------------------------------------------
Error IServices::settleCredentialTypes(Scan &scan) {
    CredentialTypes settled;

    // Step 1: every node's own form, the same for every node of a type, in
    // logical type order
    for (auto &[logicalType, def] : scan.services) {
        if (!def.serviceDefinition.isMember("credentials")) continue;
        const auto &block = def.serviceDefinition["credentials"];
        if (auto wrong = checkCredentialsBlock(block))
            return APERR(Ec::InvalidParam, "The credentials block of",
                         describeService(def), wrong);
        if (!declaresType(block)) continue;

        const auto name = block.lookup<Text>("type");
        auto resolved = resolveNodeForm(def, scan.fields, block);
        if (!resolved) return resolved.ccode();

        const auto found = settled.find(name);
        if (found == settled.end())
            settled.emplace(name, CredentialType{_mv(*resolved), def.definitionPath});
        else if (const auto difference =
                     formDifference(found->second.schema, *resolved, _ts(found->second.definitionPath),
                                    describeService(def));
                 !difference.empty())
            return formsDiffer(name, difference, _ts(found->second.definitionPath),
                               describeService(def));
    }

    // Step 2: a block that references a type names one settled here, or
    // one already registered
    for (const auto &[logicalType, def] : scan.services) {
        if (!def.serviceDefinition.isMember("credentials")) continue;
        const auto &block = def.serviceDefinition["credentials"];
        if (declaresType(block)) continue;
        const auto name = block.lookup<Text>("type");
        if (settled.find(name) == settled.end() &&
            m_credentialTypes.find(name) == m_credentialTypes.end())
            return APERR(Ec::InvalidParam, "The credentials block of",
                         describeService(def), "references the type", name,
                         "which no node declares");
    }

    for (auto &[name, type] : settled) {
        LOG(Services, "Credential type", name);
        m_credentialTypes[name] = _mv(type);
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The refusal of a second services file for a node type
///	@param[in] logicalType
///		The node type
///	@param[in] held
///		The file that defined it first
///	@param[in] second
///		The file that defines it again
//-------------------------------------------------------------------------
static Error definedTwice(const iText &logicalType, const Path &held,
                          const Path &second) noexcept {
    return APERR(Ec::InvalidParam, "The node type", logicalType,
                 "is defined in", held, "and in", second,
                 "- one services file defines each node type; remove "
                 "or rename one of them");
}

//-------------------------------------------------------------------------
/// @details
///		Walks one directory of service definitions, recursively, into
///		scan: a property definition file's property definitions
///		(readSharedFile), and every service definition,
///		parsed and refused if still in the old format, or if another
///		file already defined its node type. Nothing is registered here
///	@param[in] path
///		The directory to walk
///	@param[in] mask
///		The file mask to scan with at this level
///	@param[in,out] scan
///		What the walk found
//-------------------------------------------------------------------------
Error IServices::scanServices(const Path &path, const Text &mask, Scan &scan) {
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
            if (auto ccode =
                    scanServices(newPath, (Text) "services.*json", scan))
                return ccode;
            continue;
        }

        // If this is not a services file, skip it
        if (!entry->first.startsWith("services.")) continue;

        // If this is not a json file, skip it
        if (!entry->first.endsWith(".json")) continue;

        // Get the path
        const auto definitionPath = path / entry->first;

        // The file that held the shared credential types, which an install
        // upgraded in place may still have: ignored by its name, before
        // anything reads it, so neither a truncated copy nor one in an older
        // format can refuse the start
        if (iText{_ts(definitionPath)} ==
            iText{_ts(scan.root / SharedCredentialsDir / SharedCredentialsFile)}) {
            LOG(Always, "The credential types file", definitionPath,
                "is ignored: a credential type is the form its nodes declare");
            continue;
        }

        // Retired 3.6 core definition files removed in 4.0: ignored by name
        // before reading so an in-place upgrade does not abort on them
        bool retiredCore = false;
        for (const char *retiredName : RetiredCoreFiles) {
            if (iText{_ts(definitionPath)} ==
                iText{_ts(scan.root / SharedCredentialsDir / retiredName)}) {
                LOG(Always, "The retired core definition file", definitionPath,
                    "is ignored: it was removed after 3.6 and is no longer "
                    "used");
                retiredCore = true;
                break;
            }
        }
        if (retiredCore) continue;

        LOG(Services, "Loading", definitionPath);

        // Get the service info
        auto contents = file::fetch<TextChr>(definitionPath);
        if (!contents) continue;

        // Parse it into json
        auto serviceJson = json::parse(*contents);
        if (!serviceJson)
            return APERR(Ec::InvalidJson, serviceJson.ccode().message(), " in",
                         definitionPath);

        // A file with no protocol defines global property definitions -
        // refused if still in the old format, or if it holds anything else
        if (!serviceJson->lookup<iText>("protocol")) {
            if (auto ccode = requireNewFormat(*serviceJson, definitionPath))
                return ccode;

            LOG(Services, "    Define global fields and credential types");
            if (auto ccode = readSharedFile(*serviceJson, definitionPath, scan))
                return ccode;
            continue;
        }

        // Parse it the way a custom service is parsed, then keep it
        auto def = parseDefinition(_mv(*serviceJson), definitionPath);
        if (!def) return def.ccode();
        if (!*def) continue;

        // One file per node type: a second file naming a type the walk
        // already holds (in any letter case) stops the start, naming both,
        // rather than standing in for the first by walk order and taking its
        // name, its form and its code
        const auto logicalType = (*def)->logicalType;
        if (auto held = scan.services.find(logicalType);
            held != scan.services.end())
            return definedTwice(logicalType, held->second.definitionPath,
                                definitionPath);
        scan.services[logicalType] = _mv(**def);
    }

    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Walks one directory of service definitions (scanServices), settles
///		the credential types it found (settleCredentialTypes) and only
///		then registers what it found: the global property definitions,
///		then every service and its factories. A refused directory
///		registers nothing. init() runs it over the nodes tree
///	@param[in] path
///		The directory to walk
///	@param[in] mask
///		The file mask to scan with at this level
//-------------------------------------------------------------------------
Error IServices::loadServices(const Path &path, const Text &mask,
                              bool keepRegistered) noexcept {
    Scan scan;
    scan.root = path;
    if (auto ccode = scanServices(path, mask, scan)) return ccode;
    return registerScan(scan, keepRegistered);
}

//-------------------------------------------------------------------------
/// @details
///		Settles the credential types a walk found and registers what it
///		found (see loadServices)
///	@param[in,out] scan
///		The walk
///	@param[in] keepRegistered
///		Leave what is registered as it is, and drop the walk's own
///		definition of it
//-------------------------------------------------------------------------
Error IServices::registerScan(Scan &scan, bool keepRegistered) {
    // A second root adds to what the first registered and never replaces
    // it: the node sources win over an installed copy of the same node
    if (keepRegistered) {
        for (auto it = scan.services.begin(); it != scan.services.end();)
            it = m_services.count(it->first) ? scan.services.erase(it)
                                             : std::next(it);
        for (auto it = scan.fields.begin(); it != scan.fields.end();)
            it = m_fields.count(it->first) ? scan.fields.erase(it)
                                           : std::next(it);
    }

    if (auto ccode = settleCredentialTypes(scan)) return ccode;

    for (auto &[name, field] : scan.fields) m_fields[name] = _mv(field);
    for (auto &[logicalType, def] : scan.services) {
        m_services[logicalType] = _mv(def);
        if (auto ccode = registerFactories(m_services[logicalType]))
            return ccode;
    }
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		The installed nodes of an engine (see the declaration)
//-------------------------------------------------------------------------
Path IServices::installedNodesRoot(const Path &execDir) noexcept {
    return execDir / "nodes";
}

//-------------------------------------------------------------------------
/// @details
///		The node types whose schema has been resolved. The registry is
///		filled by more than one scan (the node sources, then the installed
///		nodes), and a definition is resolved once
//-------------------------------------------------------------------------
static std::set<iText> s_resolved;

//-------------------------------------------------------------------------
/// @details
///		Resolves the schema of every registered definition a scan added,
///		then declares the url mappers no endpoint driver registered. Run
///		after each scan of a nodes root
//-------------------------------------------------------------------------
Error IServices::resolveRegistered() {
    for (auto &item : m_services) {
        if (s_resolved.count(item.first)) continue;
        if (auto ccode = buildSchema(item.second)) return ccode;
        s_resolved.insert(item.first);
    }
    return declareDefaultUrlMappers();
}

//-------------------------------------------------------------------------
/// @details
///		One load at a time: a load changes the registry. Recursive, since
///		a load reads the registry it is filling
//-------------------------------------------------------------------------
static std::recursive_mutex s_loadLock;

//-------------------------------------------------------------------------
/// @details
///		Whether a load has completed (loadInstalled), which ensureLoaded
///		asks before every read of the registry
//-------------------------------------------------------------------------
static std::atomic<bool> s_loaded{false};

//-------------------------------------------------------------------------
/// @details
///		Whether this thread is inside a load: its own reads of the registry
///		must not start another
//-------------------------------------------------------------------------
static thread_local bool t_loading = false;

//-------------------------------------------------------------------------
/// @details
///		Whether the node sources have been scanned: they are scanned by the
///		first load only, an installed node being the only kind that arrives
///		while the engine runs
//-------------------------------------------------------------------------
static bool s_sourcesLoaded = false;

//-------------------------------------------------------------------------
/// @details
///		An engine starts with no node: nothing is scanned here. Nodes are
///		loaded when asked for (loadInstalled), by a run once it has
///		installed the nodes its pipeline names, by the server at its
///		start, and otherwise by the first read of the registry
///		(ensureLoaded)
//-------------------------------------------------------------------------
Error IServices::init() noexcept { return {}; }

//-------------------------------------------------------------------------
/// @details
///		Scans the node sources, once, in an engine started
///		--nodes=<folder>. Called by a load, which holds the load lock
//-------------------------------------------------------------------------
Error IServices::loadSources() {
    const auto sources = application::nodesSourceDir();
    if (s_sourcesLoaded || !sources) return {};
    s_sourcesLoaded = true;
    if (!file::exists(sources) || !file::isDir(sources)) {
        // Said in the default log: the option was given and does nothing
        LOG(Always, "--nodes: the node sources folder was not found at",
            sources, "- nodes come from the installed nodes");
        return {};
    }
    return loadNodeSources(sources, installedNodesRoot(application::execDir()));
}

//-------------------------------------------------------------------------
/// @details
///		Loads a folder of node sources (see the declaration)
///	@param[in] sources
///		The folder of node sources
///	@param[in] installed
///		The installed nodes, whose core stands in for a missing one
//-------------------------------------------------------------------------
Error IServices::loadNodeSources(const Path &sources,
                                 const Path &installed) noexcept {
    // A node's definition is resolved with the shared fields the core
    // holds. A source tree carries its own core, which then is the one
    // used; a folder of nodes without one (a build's seed folder) is
    // resolved with the installed core, loaded first
    if (!file::exists(sources / SharedCredentialsDir)) {
        if (auto ccode = loadNodeFolders(installed, {})) return ccode;
    }

    Scan scan;
    scan.root = sources;
    if (auto ccode = scanServices(sources, (Text) "*", scan)) return ccode;

    // What is registered by now is the installed core, where it was needed. A
    // second file for one of its types is refused, as a second file in one
    // walk is: keeping the core's would drop the folder's without a word
    for (const auto &[logicalType, def] : scan.services)
        if (auto held = m_services.find(logicalType); held != m_services.end())
            return definedTwice(logicalType, held->second.definitionPath,
                                def.definitionPath);

    if (auto ccode = registerScan(scan, true)) return ccode;
    return resolveRegistered();
}

//-------------------------------------------------------------------------
/// @details
///		Loads the shared core and the installed node folders named, and no
///		other folder of the installed nodes (see the declaration)
///	@param[in] folders
///		The names of the node folders under execDir/nodes to load
//-------------------------------------------------------------------------
Error IServices::loadInstalled(const std::vector<Text> &folders) noexcept {
    std::lock_guard lock{s_loadLock};
    const bool outer = !t_loading;
    t_loading = true;
    const auto done = util::Guard{[&] {
        if (outer) t_loading = false;
    }};

    if (auto ccode = loadSources()) return ccode;
    if (auto ccode = loadNodeFolders(
            installedNodesRoot(application::execDir()), folders))
        return ccode;
    if (auto ccode = resolveRegistered()) return ccode;

    s_loaded = true;
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Walks the shared core and the node folders named under a nodes
///		directory, and no other folder of it, in one walk, so the types
///		they declare settle together; then registers what the walk found
///		(see the declaration)
///	@param[in] root
///		The nodes directory
///	@param[in] folders
///		The names of the node folders under it to walk
//-------------------------------------------------------------------------
Error IServices::loadNodeFolders(const Path &root,
                                 const std::vector<Text> &folders) noexcept {
    Scan scan;
    scan.root = root;
    std::vector<Text> names{(Text)SharedCredentialsDir};
    names.insert(names.end(), folders.begin(), folders.end());
    for (const auto &name : names) {
        // A folder name, never a path out of the nodes directory
        if (!name || name.contains("/") || name.contains("\\") ||
            name == "." || name == "..")
            return APERR(Ec::InvalidParam, "Not a node folder name:", name);
        const auto folder = root / name;
        if (!file::exists(folder) || !file::isDir(folder)) continue;
        if (auto ccode = scanServices(folder, (Text) "services.*json", scan))
            return ccode;
    }
    // What is registered is kept: the node sources win over an installed
    // copy of the same node
    return registerScan(scan, true);
}

//-------------------------------------------------------------------------
/// @details
///		Loads every installed node (see the declaration)
//-------------------------------------------------------------------------
Error IServices::loadInstalled() noexcept {
    std::lock_guard lock{s_loadLock};
    const bool outer = !t_loading;
    t_loading = true;
    const auto done = util::Guard{[&] {
        if (outer) t_loading = false;
    }};

    if (auto ccode = loadSources()) return ccode;

    // The installed nodes: every call scans them again, and adds the node
    // types installed since the last one. What is registered is kept, so
    // the node sources win over an installed copy of the same node
    const auto rootPath = installedNodesRoot(application::execDir());
    if (!file::exists(rootPath) || !file::isDir(rootPath)) {
        // Said in the default log: an engine that serves no node at all is
        // otherwise silent about why (the Services category is off)
        LOG(Always, "Loading skipped: the nodes directory not found at",
            rootPath);
    } else {
        if (auto ccode = loadServices(rootPath, (Text) "*", true)) return ccode;

        // Resolve what this scan added, and declare any mappers that were
        // not specifically registered with the physical endpoint driver
        if (auto ccode = resolveRegistered()) return ccode;
    }

    s_loaded = true;
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Makes the first load when none has been made (see the declaration)
//-------------------------------------------------------------------------
void IServices::ensureLoaded() noexcept {
    if (s_loaded || t_loading) return;
    std::lock_guard lock{s_loadLock};
    if (s_loaded) return;
    if (auto ccode = loadInstalled()) {
        // Said in the default log, and not again: the registry stays as far
        // as the load got, and the read that asked goes on with that
        LOG(Always, "The nodes could not be loaded:", ccode);
        s_loaded = true;
    }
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
    // A custom definition is resolved with the shared fields core holds
    ensureLoaded();

    if (!custom || custom.empty()) return CustomServicesScope{};
    if (!custom.isArray())
        return APERR(Ec::InvalidParam, "Custom services must be an array");

    // jsoncpp throws on a member of the wrong type; that refuses the call
    CredentialTypes types;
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

        // A type one of them references is declared, and the types they
        // declare settle with the registered declarers, as a walk of every
        // node would settle them
        if (auto ccode = checkDeclarations(services)) return ccode;
        // One bound for the whole call: the settlement's form expansions
        // and the property expansion of every definition below
        size_t total = 0;
        auto settled = settleCallTypes(services, &total);
        if (!settled) return settled.ccode();
        types = _mv(*settled);

        // The same property expansion as the start-up scan, bounded for
        // the whole call as well as per definition; each service's schema
        // carries its type as the call settled it. The call's types are in
        // front of the registered ones only while its services are built,
        // and then for as long as the scope lives
        struct Overlay {
            CredentialTypes *outer = t_customTypes;
            explicit Overlay(CredentialTypes *types) noexcept {
                t_customTypes = types;
            }
            ~Overlay() noexcept { t_customTypes = outer; }
        } overlay{&types};
        if (auto ccode = updateDefinitions(services, &total)) return ccode;
        return _mv(services);
    });
    if (!resolved) return resolved.ccode();

    return CustomServicesScope{_mv(*resolved), _mv(types)};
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
    ensureLoaded();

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
    ensureLoaded();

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

            // Copy over the most the node can do (read, write, destructive)
            if (def.serviceDefinition.isMember("permission"))
                schemas[logicalType]["permission"] =
                    def.serviceDefinition["permission"];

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

//-------------------------------------------------------------------------
/// @details
///		Returns every credential type this thread can see, resolved, by
///		name: the registered ones (the form every node of a type declares)
///		and, in front of them while a call's custom services are in scope
///		on this thread, the ones the call settled (settleCallTypes), each
///		{type, label, description, properties, oneOf}
//-------------------------------------------------------------------------
ErrorOr<json::Value> IServices::getCredentialTypes() noexcept {
    ensureLoaded();

    // The registered types, and in front of them the types the call's
    // custom services settle (settleCallTypes), while its scope lives
    json::Value types{json::objectValue};
    for (const auto &[name, type] : m_credentialTypes)
        types[name] = type.schema;
    if (t_customTypes)
        for (const auto &[name, type] : *t_customTypes)
            types[name] = type.schema;

    types.clearComments();
    return types;
}

}  // namespace engine::store
