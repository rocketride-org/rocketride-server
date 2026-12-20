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

#pragma once

namespace engine::store {
//-------------------------------------------------------------------------
///	@details
///		Define the class to handle services
//-------------------------------------------------------------------------
class IServices {
public:
    _const int VERSION = 3;

    //-----------------------------------------------------------------
    /// @details
    ///		Define suported actions by a service for the UI. If you add flags,
    /// you 		should probably add them to the services.cpp as well so
    /// the can be specified in the service definitions
    //-----------------------------------------------------------------
    struct SUPPORTED_ACTIONS {
        _const uint32_t DELETION = BIT(0);  // Supports deletion of an object
        _const uint32_t EXPORT = BIT(1);    // Supports export of an object
        _const uint32_t DOWNLOAD = BIT(2);  // Supports download of an object
    };

    //-----------------------------------------------------------------
    ///	@details
    ///		Define the structures we use to keep track of the service
    ///		definitions
    //-----------------------------------------------------------------
    struct ServiceDefinition {
        //---------------------------------------------------------
        ///	@details
        ///		The title
        //---------------------------------------------------------
        iText title;

        //---------------------------------------------------------
        ///	@details
        ///		The physical type is the actual factory type we need
        ///		to instantiate (filesys, aws, python, etc). This is
        ///		from the "node" field of the definition
        //---------------------------------------------------------
        iText physicalType;

        //---------------------------------------------------------
        ///	@details
        ///		The logical type is the protocol type that can be
        ///		specified (filesys, ms-onedrive, etc). This is from
        ///		the "protocol" fields of the definition
        //---------------------------------------------------------
        iText logicalType;

        //---------------------------------------------------------
        ///	@details
        ///		The class type of the node - what it does
        //---------------------------------------------------------
        json::Value classType;

        //---------------------------------------------------------
        ///	@details
        ///		The prefix used to map Url <-> Path. This is only
        ///		used if we are using the default UrlMapper.
        //---------------------------------------------------------
        Text prefix;

        //---------------------------------------------------------
        ///	@details
        ///		Array of plans this driver is available for. Empty
        ///		if all plans are available
        ///		This is used to register the factory
        //---------------------------------------------------------
        json::Value plans;

        //---------------------------------------------------------
        ///	@details
        ///		The number of components in the prefix - computed
        ///		based on the prefix specified
        //---------------------------------------------------------
        size_t prefixComponents{};

        //---------------------------------------------------------
        ///	@details
        ///		The mapped capabilities flags - actual flags are
        ///		define in Url.hpp
        //---------------------------------------------------------
        uint32_t capabilities{};

        //---------------------------------------------------------
        ///	@details
        ///		The mapped supported actions flags
        //---------------------------------------------------------
        uint32_t supportedActions{};

        //---------------------------------------------------------
        ///	@details
        ///		Path to the defintion file that created this service
        //---------------------------------------------------------
        Path definitionPath;

        //---------------------------------------------------------
        ///	@details
        ///		Optional path used by the node - usually
        ///		points to a script file if specified
        //---------------------------------------------------------
        Path nodePath;

        //---------------------------------------------------------
        ///	@details
        ///		FOR EACH DECLARED PROPERTY'S CONFIG PATH, THE FLAG ITS
        ///		DEFINITION CARRIES: `readonly` or `secret`. Written when
        ///		the definition is registered, and read by the inventory
        ///		that enumerates every secret a shipped node still
        ///		declares.
        ///
        ///		Named for the flags, not for a section: it used to be
        ///		described as the `service.parameters.secureParameters`
        ///		section, which no longer exists - nothing seals a value
        ///		and nothing opens one. The map was never that section;
        ///		it is what the node DECLARES, which is still needed
        //---------------------------------------------------------
        std::map<Text, PARAM_TYPE> flaggedPaths;

        //---------------------------------------------------------
        ///	@details
        ///		The json of the service definition
        //---------------------------------------------------------
        json::Value serviceDefinition;

        //---------------------------------------------------------
        ///	@details
        ///		The json of the service shape - this is the
        ///		transformed value of the service definition
        //---------------------------------------------------------
        json::Value serviceSchema;
    };
    using ServiceDefinitionPtr = ServiceDefinition *;
    using ServiceDefinitions = std::map<iText, ServiceDefinition>;

    //-----------------------------------------------------------------
    ///	@details
    ///		A credential type: its resolved form (the one form every node
    ///		of the type declares, settleCredentialTypes) and the first
    ///		file that declares it
    //-----------------------------------------------------------------
    struct CredentialType {
        json::Value schema;
        Path definitionPath;
    };
    using CredentialTypes = std::map<Text, CredentialType>;

public:
    //-----------------------------------------------------------------
    ///	Public API
    //-----------------------------------------------------------------
    //-----------------------------------------------------------------
    ///	@details
    ///		Holds a call's custom services in front of every lookup the
    ///		calling thread makes (getServiceDefinition,
    ///		getServiceSchemas, isCustomService) until it is destroyed.
    ///		Scopes nest: an inner one with services hides the outer
    ///		one's while it lives; an empty one changes nothing. Made by
    ///		withCustomServices. It also holds the credential types the
    ///		call's services settle (settleCallTypes), which every lookup
    ///		of a type on the thread reads before the registered ones
    ///		(findType, getCredentialTypes) while it lives
    //-----------------------------------------------------------------
    class CustomServicesScope {
    public:
        CustomServicesScope(CustomServicesScope &&other) noexcept
            : m_services(_mv(other.m_services)),
              m_types(_mv(other.m_types)),
              m_outer(other.m_outer),
              m_outerTypes(other.m_outerTypes) {
            if (m_outer) {
                t_custom = &m_services;
                t_customTypes = &m_types;
            }
            other.m_outer = std::nullopt;
        }
        CustomServicesScope(const CustomServicesScope &) = delete;
        ~CustomServicesScope() noexcept {
            if (m_outer) {
                t_custom = *m_outer;
                t_customTypes = m_outerTypes;
            }
        }

    private:
        friend class IServices;

        CustomServicesScope() noexcept = default;

        CustomServicesScope(ServiceDefinitions services,
                            CredentialTypes types) noexcept
            : m_services(_mv(services)),
              m_types(_mv(types)),
              m_outer(t_custom),
              m_outerTypes(t_customTypes) {
            t_custom = &m_services;
            t_customTypes = &m_types;
        }

        ServiceDefinitions m_services;
        CredentialTypes m_types;
        std::optional<ServiceDefinitions *> m_outer;
        CredentialTypes *m_outerTypes = nullptr;
    };

    static Error init() noexcept;
    static Error deinit() noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		Loads nodes into this engine. An engine starts with none:
    ///		init() scans nothing. Each call scans the node sources (the
    ///		first call only, and only in an engine started
    ///		--nodes=<folder>: application::nodesSourceDir) and then
    ///		installed nodes, under execDir/nodes. It registers the node
    ///		types that are not registered yet and keeps the ones that
    ///		are, so it can be called again after more nodes are
    ///		installed, and the sources win over an installed copy
    ///		(but not over the core's: see loadNodeSources).
    ///
    ///		With folders, the installed nodes it loads are the shared
    ///		core and the folders named, and no other: a run names the
    ///		nodes its pipeline uses, once they are in place and before
    ///		the pipeline is loaded, so a folder another run installed
    ///		beside them can neither change a type nor refuse its start;
    ///		the server names none and so loads the core alone. A folder
    ///		named that is not there is skipped: its node is one of the
    ///		node sources, or is refused by name when the pipeline loads.
    ///		Without folders, every folder under execDir/nodes is
    ///		loaded: the load of a process that was handed no list (a
    ///		test, a tool, an engine started by hand)
    //-----------------------------------------------------------------
    static Error loadInstalled() noexcept;
    static Error loadInstalled(const std::vector<Text> &folders) noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		Walks the shared core and the node folders named under a
    ///		nodes directory, and no other folder of it, and registers
    ///		what it found, keeping what is registered already. A folder
    ///		named that is not there is skipped; a name that is not a
    ///		plain folder name is refused. loadInstalled runs it over
    ///		execDir/nodes; public so a fixture directory can be loaded
    ///		in a test
    //-----------------------------------------------------------------
    static Error loadNodeFolders(const Path &root,
                                 const std::vector<Text> &folders) noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		Loads a folder of node sources (--nodes=<folder>) and
    ///		resolves what it added. One with no core of its own is
    ///		resolved with the core of the installed nodes, loaded first,
    ///		and is refused when it defines a node type that core defines
    ///		(rocketride.filesys, .null, .zip): the error names both files.
    ///		loadInstalled runs it once, over application::nodesSourceDir;
    ///		public so a fixture directory can be loaded in a test
    //-----------------------------------------------------------------
    static Error loadNodeSources(const Path &sources,
                                 const Path &installed) noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		Makes the first load when none has been made yet. Every read
    ///		of the registry calls it first, so a process that never
    ///		asked for a load (a test, a tool, a C++ task) still sees the
    ///		nodes on disk. A load that fails is logged once and the read
    ///		goes on with what was registered
    //-----------------------------------------------------------------
    static void ensureLoaded() noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		The installed nodes of an engine: execDir/nodes
    //-----------------------------------------------------------------
    static Path installedNodesRoot(const Path &execDir) noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		Walks one directory of service definitions: every
    ///		services.*json under it (recursively) is parsed and refused
    ///		if still in the old format. Once the walk is done the
    ///		credential types are settled (every node's form of a type
    ///		merged, a field two define differently or a reference to an
    ///		undeclared type refused) and only then is anything
    ///		registered, so a refused directory registers nothing.
    ///		init() runs it over the nodes tree; public so a fixture
    ///		directory can be loaded in a test. With keepRegistered, a
    ///		node type or shared field that is registered already is
    ///		left as it is and the directory's own definition of it is
    ///		dropped: the scan of a second root adds, it never replaces
    //-----------------------------------------------------------------
    static Error loadServices(const Path &path, const Text &mask,
                              bool keepRegistered = false) noexcept;

    static ErrorOr<IServices::ServiceDefinitionPtr> getServiceDefinition(
        const Text &type) noexcept;
    static ErrorOr<IServices::ServiceDefinitionPtr>
    getServiceDefinitionFromService(const json::Value &service) noexcept;
    static ErrorOr<json::Value> getServiceSchemas(
        bool includeInternal = false) noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		Every credential type this thread can see, resolved, by
    ///		name: the registered ones (every node's form of a type
    ///		merged) and, in front of them, the ones the calling thread's
    ///		custom services settle (settleCallTypes). Each is {type,
    ///		label, description,
    ///		properties (expanded), oneOf}, description and oneOf only
    ///		when the type has them. See "Credential types" in
    ///		services.cpp
    //-----------------------------------------------------------------
    static ErrorOr<json::Value> getCredentialTypes() noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		Is this one of the calling thread's custom services, not a
    ///		registered one? Its code is not on this engine, so it has no
    ///		factory
    //-----------------------------------------------------------------
    static bool isCustomService(const Text &logicalType) noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		Parses a caller's own service definitions (a JSON array of
    ///		services.json objects) through the same parse and property
    ///		expansion the start-up scan uses - an old-format definition
    ///		is refused - and returns the scope that makes them visible
    ///		to the calling thread for one call. Nothing is registered: no
    ///		factory, no url mapper, and the registry is the same before
    ///		and after. A definition whose logical type is registered or
    ///		listed twice is refused, its icon must be inline (a data:
    ///		URL), its JSON and its property expansion nest at most 64
    ///		deep, and the expansion is bounded per definition and per
    ///		call. A non-empty list replaces the thread's active custom
    ///		services while the scope lives; an empty or null list brings
    ///		none and yields an empty scope, so the active ones stay
    ///		visible
    //-----------------------------------------------------------------
    static ErrorOr<CustomServicesScope> withCustomServices(
        const json::Value &custom) noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		Rejects a parsed services.*json that is still in the old
    ///		format ("fields"/"shape" instead of "propertyDefinitions"/
    ///		"properties"). The error names the file. Public so a
    ///		fixture can be checked without walking the nodes tree
    //-----------------------------------------------------------------
    static Error requireNewFormat(const json::Value &serviceInfo,
                                  const Path &definitionPath);

    //-----------------------------------------------------------------
    ///	@details
    ///		Expands one service definition's "properties" into its
    ///		fully-resolved schema (def.serviceSchema): every leaf
    ///		carries its "path", "params" lists the flat descriptors of
    ///		the "param"-flagged properties, "capabilities" is the
    ///		node's PROTOCOL_CAPS bitmask, and a "credentials" block
    ///		carries the credential type it names or declares, resolved
    ///		(its fields expanded the same way). Public so a fixture
    ///		definition can be resolved without being loaded. total,
    ///		when given, accumulates the JSON values expanded by every
    ///		definition of one call (custom services). A definition of
    ///		the wrong JSON shape may throw
    //-----------------------------------------------------------------
    static Error buildSchema(ServiceDefinition &def, size_t *total = nullptr);

private:
    //-----------------------------------------------------------------
    ///	@details
    ///		Declares the C++ node a service is implemented by, so the
    ///		factory maps its library the first time one of the node's
    ///		factories is looked up
    //-----------------------------------------------------------------
    static Error declareNode(const ServiceDefinition &def) noexcept;

    //-----------------------------------------------------------------
    ///	@details
    ///		Define the structures we use to keep track of the field
    ///		definitions
    //-----------------------------------------------------------------
    using ServiceField = json::Value;
    using ServiceFields = std::map<iText, json::Value>;


    //-----------------------------------------------------------------
    ///	@details
    ///		What one directory walk found, registered only once the
    ///		credential types are settled: the global property
    ///		definitions and the service definitions, whose own forms
    ///		settle the types. root is the nodes directory the walk is
    ///		under
    //-----------------------------------------------------------------
    struct Scan {
        Path root;
        ServiceFields fields;
        ServiceDefinitions services;
    };

    //-------------------------------------------------------------
    // This is the context used to pass to the recursive functions
    //-------------------------------------------------------------
    struct ServiceContext {
        ServiceContext(ServiceDefinition &def) : def(def) {}

        ServiceDefinition &def;
        ServiceFields privateFields;

        // The property references being expanded, outermost first: one
        // reached again inside its own expansion would recurse without end
        std::vector<Text> chain;

        // The property expansions nested so far, each a recursion: bounded
        // by MaxDepth
        size_t depth = 0;

        // JSON values expanded so far for this definition, and by every
        // definition of the call (nullptr on the start-up scan)
        size_t expanded = 0;
        size_t *total = nullptr;

        // The flat descriptors of every "param"-flagged property seen so
        // far, in schema order - becomes schema["params"]
        json::Value params{json::arrayValue};

        // The dotted "path" prefix of the level being expanded: a group
        // pushes its name, a selector branch pushes the branch name, a
        // hoisted leaf pushes nothing
        std::vector<Text> pathPrefix;

        // Empty everywhere but inside an array item, where it names that
        // construct ("an array item") - "param" and "secret" are load
        // errors there: an item has no path of its own, so the array as a
        // whole is the parameter and nothing addressed by path can reach
        // inside it (the sealing walk was one such reader; the resolver
        // still is).
        // Selector branches leave it alone (a branch leaf may be a
        // parameter; a branch inside an item is still inside the item)
        Text nestedIn;

        // The names recorded for the level currently being expanded.
        // A selector registers its branch names and its hoisted leaves
        // here, because they share the level's namespace with its
        // sibling leaves
        std::vector<Text> *levelNames{};

        // Set while a "credentials" block's fields expand. They are typed
        // in the Add credential form and kept in the keyring, never in
        // the node's config: none is registered as one of the config's
        // secret leaves, and none may be a parameter
        bool credential = false;
    };

    //-------------------------------------------------------------
    // Private API
    //-------------------------------------------------------------
    static Error declareDefaultUrlMappers() noexcept;
    static Error scanServices(const Path &path, const Text &mask, Scan &scan);
    static Error readSharedFile(const json::Value &definition,
                                const Path &definitionPath, Scan &scan);
    static Error settleCredentialTypes(Scan &scan);
    static Error registerScan(Scan &scan, bool keepRegistered);
    static Error loadSources();
    static ErrorOr<json::Value> resolveNodeForm(ServiceDefinition &def,
                                                const ServiceFields &fields,
                                                const json::Value &block);
    static ErrorOr<json::Value> resolveCustomForm(ServiceDefinition &def,
                                                  const json::Value &block,
                                                  size_t *total);
    static ErrorOr<CredentialTypes> settleCallTypes(
        ServiceDefinitions &services, size_t *total);
    static const CredentialType *findType(const Text &name);
    static Error checkDeclarations(const ServiceDefinitions &services);
    static ErrorOr<json::Value> resolveCredentialType(ServiceContext &context,
                                                      const Text &name,
                                                      const json::Value &decl);
    static ErrorOr<json::Value> lookupField(ServiceContext &context,
                                            TextView fieldId);
    static ErrorOr<json::Value> expandProperty(ServiceContext &context,
                                               json::Value &property);
    static ErrorOr<json::Value> expandChildren(ServiceContext &context,
                                               json::Value property);
    static ErrorOr<json::Value> expandProperties(ServiceContext &context,
                                                 json::Value &specifiers);
    static ErrorOr<json::Value> expandBranches(ServiceContext &context,
                                               json::Value branches);
    static Error applyParam(ServiceContext &context, json::Value &field);
    static Error requireUniqueName(std::vector<Text> &seen, const Text &name,
                                   ServiceContext &context) noexcept;
    static Error charge(ServiceContext &context, size_t count) noexcept;
    static Error updateDefinitions(ServiceDefinitions &services,
                                   size_t *total = nullptr);
    static Error resolveRegistered();
    static ErrorOr<std::optional<ServiceDefinition>> parseDefinition(
        json::Value serviceInfo, const Path &definitionPath);
    static Error registerFactories(const ServiceDefinition &def) noexcept;
    static void resolveString(json::Value &value) noexcept;
    static void resolveDescriptions(json::Value &value) noexcept;

    //-----------------------------------------------------------------
    /// @details
    ///		Our list of services
    //-----------------------------------------------------------------
    inline static ServiceDefinitions m_services{};

    //-----------------------------------------------------------------
    /// @details
    ///		Our list of global field defintions
    //-----------------------------------------------------------------
    inline static ServiceFields m_fields{};

    //-----------------------------------------------------------------
    /// @details
    ///		The registered credential types, resolved and merged, by
    ///		name
    //-----------------------------------------------------------------
    inline static CredentialTypes m_credentialTypes{};

    //-----------------------------------------------------------------
    /// @details
    ///		The custom services of the call running on this thread, if any
    //-----------------------------------------------------------------
    inline static thread_local ServiceDefinitions *t_custom = nullptr;

    //-----------------------------------------------------------------
    /// @details
    ///		The credential types the custom services of the call running
    ///		on this thread settle, if any: read before m_credentialTypes
    //-----------------------------------------------------------------
    inline static thread_local CredentialTypes *t_customTypes = nullptr;
};

}  // namespace engine::store
