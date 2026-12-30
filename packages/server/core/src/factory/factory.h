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

//
//	This module contains all the static factories
//
#pragma once

namespace rocketride {

// Define the structure that is used to track active factories
struct FACTORY {
    // Name of the type of factory (service, node, channel, etc)
    iTextView type;

    // Name of the resources (datanet, datafile, s3, objstore, etc).
    //
    // Wildcards - Primitive support for a wildcard of .* e.g. access.*
    // will match for any name starting with access
    //
    // Lists - Comma delimited lists are allowed here, the first
    // just will alias this factory to an additional type
    //
    // Single - A single string will require an exact match
    iTextView name;

    // Generic bit mask checkable by the instantiator, realm specific
    uint32_t flags = {};

    // Opaque function ptr link to the factory method
    void *method = nullptr;

    // Render this factory as a string
    template <typename Buffer>
    auto __toString(Buffer &buff) const noexcept {
        buff << "[" << type << "::" << name << "]";
    }
};

// This class contains all the factories to create various objects
class Factory {
public:
    // Log level for factory
    static constexpr auto LogLevel = Lvl::Factory;

    // Alias our factory name list
    using Names = std::vector<iTextView>;

    // Detector for checking if the type declares a FactoryType, if
    // is does the factory will use that type for the result ptr
    template <typename TestType>
    using DetectFactory = std::is_class<typename TestType::Factory>;

    // Detector for checking if the type declares a FactoryType, if
    // is does the factory will use that type for the result ptr
    template <typename TestType>
    using DetectFactoryInterface =
        std::is_class<typename TestType::FactoryInterface>;

    // Detector checks if the class type declares its own object factory
    template <typename ArgType, typename... Args>
    using DetectObjectFactory =
        decltype(std::declval<ArgType &>().objectFactory(
            std::declval<Args>()...));

    // Detect if the type declares a LogLevel
    template <typename T>
    using DetectLogLevel = std::is_enum<decltype(T::LogLevel)>;

    static ROCKETRIDE_CORE_API ErrorOr<FACTORY> findFactory(
        iTextView type, iTextView name) noexcept;
    static ROCKETRIDE_CORE_API Names getFactories(iTextView type) noexcept;

    // Declare a node module, mapped when its name is first looked up
    static ROCKETRIDE_CORE_API Error registerNode(
        iTextView name, const file::Path &libPath) noexcept;

    // Run every loaded node's deinitializeNode, while they are still mapped
    static ROCKETRIDE_CORE_API void unloadNodes() noexcept;

    // Whether this process can host node modules, cleared by a host that
    // linked infra statically and would load a second engine with a node
    static ROCKETRIDE_CORE_API bool &nodeModulesSupported() noexcept;

    // The engine's layout stamp (rocketride::store::abiStamp), set by the engine
    // before it declares a node module: a module whose exported stamp differs,
    // or that exports none, is refused at load, named. 0, never set,
    // checks nothing
    static ROCKETRIDE_CORE_API uint64_t &nodeAbi() noexcept;

    // The gate loadNode puts a mapped node module through: its
    // initializeNode (init) runs only if the layout stamp it exports (abiOf,
    // null when it exports none) is the engine's (expected; 0 checks
    // nothing). A refusal is logged loudly, naming the library, and returned,
    // and init is never called; empty when admitted, initialized then being
    // what init returned
    static ROCKETRIDE_CORE_API Text admitNode(iTextView name,
                                              const file::Path &libPath,
                                              uint64_t expected,
                                              RocketrideNodeAbi abiOf,
                                              RocketrideNodeInit init,
                                              bool &initialized) noexcept;

    // Define the sorter for factories
    struct Sorter {
        // Set the is_transparent flag key to allowing disparate lookups
        using is_transparent = std::true_type;

        // Sort FACTORY instances
        bool operator()(const FACTORY &lhs, const FACTORY &rhs) const noexcept {
            // Compare types first, so we group them by type
            if (lhs.type < rhs.type) return true;
            if (lhs.type > rhs.type) return false;

            // If either is hosting a wildcard, strip it before the comparison
            if (lhs.name.contains(".*") || rhs.name.contains(".*"))
                return lhs.name.slice('.').first < rhs.name.slice('.').first;

            return lhs.name < rhs.name;
        }

        // Alternate compare between a FACTORY and a pair, supports prefix
        // checks against wildcard factory names e.g. access.*
        bool operator()(const std::pair<iTextView, iTextView> &lhs,
                        const FACTORY &rhs) const noexcept {
            return operator()(FACTORY{lhs.first, lhs.second}, rhs);
        }

        bool operator()(const FACTORY &lhs,
                        const std::pair<iTextView, iTextView> &rhs) const noexcept {
            return operator()(FACTORY{rhs.first, rhs.second}, lhs);
        }
    };

    // Alias our sorted factory set
    using Set = std::set<FACTORY, Factory::Sorter>;

    // Primary Ptr management apis
    template <typename T>
    static void objectDeleter(T *) noexcept;

    template <typename T, typename F, bool Log = true>
    static Ptr<T> objectWrapper(Location location, F *instance) noexcept;

    template <typename T, typename C, typename... Args>
    static ErrorOr<Ptr<C>> objectConstructor(Location location,
                                             Args &&...args) noexcept;

    // The type of every method stored in FACTORY::method. Interfaces that
    // share a FactoryType share one root type (InterfaceType::FactoryRoot):
    // makeFactory stores a method of this type and find calls it as this
    // type, so the two meet at the root. Only the class that declares
    // FactoryType names itself FactoryRoot; a derived interface inherits it
    template <typename InterfaceType>
    using Method = ErrorOr<Ptr<typename InterfaceType::FactoryRoot>> (*)(
        Location, typename InterfaceType::FactoryRoot::FactoryArgs &&) noexcept;

    // This constexpr api builds a FACTORY structure that constructs an
    // ObjectType and returns it as a pointer to the root of InterfaceType.
    // The static_cast refuses to compile an InterfaceType whose FactoryArgs
    // differ from the FactoryArgs of its root
    template <typename ObjectType, typename InterfaceType>
    static constexpr auto makeFactory(iTextView name, uint32_t flags = {}) {
        return FACTORY{
            InterfaceType::FactoryType, name, flags,
            (void *)static_cast<Method<InterfaceType>>(
                objectConstructor<ObjectType,
                                  typename InterfaceType::FactoryRoot,
                                  typename InterfaceType::FactoryArgs>)};
    }

    // Factory client usage, make, open (make + open), find (find + make)
    template <typename T, typename... Args>
    static ErrorOr<Ptr<T>> make(Location location, Args &&...args) noexcept;

    template <typename T, typename... Args>
    static ErrorOr<Ptr<T>> makeFlag(Location location, uint32_t requiredFlags,
                                    Args &&...args) noexcept;

    template <typename T, typename... Args>
    static ErrorOr<Ptr<T>> find(Location location, uint32_t requiredFlags,
                                TextView name, Args &&...args) noexcept;

    // Register a factory in the factory set
    template <typename... Args>
    static Error registerFactory(Args &&...args) noexcept {
        // Use error's || operator here, through the fold expression, will
        // call all factory registrations but return the first error
        return (registerFactoryEntry(args) || ...);
    }

    // De-register a factory
    template <typename... Args>
    static void deregisterFactory(const Args &...args) noexcept {
        (deregisterFactoryEntry(args), ...);
    }

private:
    // Shared mutable state, safe only under the locks factory.cpp holds.
    // The entry points stay exported: a node instantiates the templates
    // above and links them out of engine_abi
    static Set &factories() noexcept;

    // A declared node module, and what we need to unload it again
    struct NODE {
        file::Path libPath;
        RocketrideNodeDeinit deinit = nullptr;

        // Set either way, so a node that cannot load is not retried
        bool loadAttempted = false;

        // Why the loader refused the module, empty if it did not: the
        // lookup that wanted it fails with this, not a bare not-found
        Text refusal;
    };
    using Nodes = std::map<iText, NODE>;

    static Nodes &nodes() noexcept;

    // Maps the node module declaring a factory name, on a lookup miss. The
    // caller re-reads the registry either way - a racing thread may have
    // mapped it first
    static void loadNode(iTextView name) noexcept;

    // Why the node module declaring a factory name was refused at load,
    // empty if it was not
    static Text nodeRefusal(iTextView name) noexcept;

    // Register/de-register a single factory
    static ROCKETRIDE_CORE_API Error
    registerFactoryEntry(const FACTORY &factory) noexcept;
    static ROCKETRIDE_CORE_API void deregisterFactoryEntry(
        const FACTORY &factory) noexcept;

    static std::vector<FACTORY> expand(const FACTORY &factory) noexcept;
#if defined(ROCKETRIDE_FACTORY_DEBUG)
    // Declare our instance structure, it contains callbacks to render
    // the type information and live string conversion for live stats
    // of active instances
    struct Instance {
        // Original location this instance was allocated at
        Location location;

        // Opaque lambda which when called renders the type to a string
        // this allows the type to report additional state information
        // about itself. Note this is only used for debug logging
        // as generally it may not be thread safe to call this.
        std::function<Text()> render;

        // Render this instance as a string
        template <typename Buffer>
        auto __toString(Buffer &buff) const noexcept {
            buff << render();
        }
    };

    // Alias our map map, a map of all active instances pointing to
    // additional information for debug logging
    using InstanceMap = std::map<uintptr_t, Instance>;

    // Static method to ensure static construction order for our global
    // instance tracking map
    static auto lockInstanceMap() noexcept {
        static async::Mutex mutex = {};
        static InstanceMap instances = {};
        return std::make_pair(std::unique_lock{mutex}, std::ref(instances));
    }

    // Adds a tracked instance
    template <typename T>
    static auto addInstance(Location location, T *instance) noexcept {
        auto key = reinterpret_cast<uintptr_t>(instance);
        auto [guard, instances] = lockInstanceMap();

        std::function<Text()> render;
        if constexpr (traits::IsDetected<DetectFactory, T>())
            render = []() noexcept {
                return _ts(util::typeName<T>(), " ", T::Factory);
            };
        else
            render = []() noexcept { return util::typeName<T>(); };

        auto iter = instances.find(key);
        if (iter != instances.end())
            iter->second.render = std::move(render);
        else
            iter =
                instances.emplace(key, Instance{location, std::move(render)}).first;

        ASSERT(instances.find(key) != instances.end());
        return std::make_pair(key, std::ref(iter->second));
    }

    // Removes an instance from the tracked instance list
    template <typename T>
    static auto removeInstance(T *instance) noexcept {
        auto ptr = reinterpret_cast<uintptr_t>(instance);
        auto [guard, instances] = lockInstanceMap();
        auto iter = instances.find(ptr);
        ASSERT(iter != instances.end());
        auto info = std::move(iter->second);
        instances.erase(iter);
        return std::make_pair(ptr, std::move(info));
    }

public:
    // Logs all active instances to the trace file
    static void renderInstances() noexcept {
        // Make a copy
        auto instances = lockInstanceMap().second;
        for (const auto &[ptr, info] : instances)
            log::write(info.location, "{,X} => {}", ptr, info);
    }

    // Gets the total number of instances
    static auto countInstances() noexcept {
        auto [guard, instances] = lockInstanceMap();
        return Count(instances.size());
    }
#endif
};

}  // namespace rocketride
