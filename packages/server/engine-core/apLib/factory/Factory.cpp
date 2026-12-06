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

#include <apLib/ap.h>

//
//	This module hosts the factory registry and all mutation of it
//

namespace ap {

//-------------------------------------------------------------------------
/// @details
///		The factory registry for the process
//-------------------------------------------------------------------------
Factory::Set &Factory::factories() noexcept {
    static Set factorySet;
    return factorySet;
}

//-------------------------------------------------------------------------
/// @details
///		Guards the registry, which a node inserts into on first lookup
//-------------------------------------------------------------------------
static async::SharedLock &registryLock() noexcept {
    static async::SharedLock lock;
    return lock;
}

//-------------------------------------------------------------------------
/// @details
///		Find a factory of the given type with the given name
///	@returns
///		The factory, or Ec::FactoryNotFound
//-------------------------------------------------------------------------
ErrorOr<FACTORY> Factory::findFactory(iTextView type,
                                      iTextView name) noexcept {
    {
        auto guard = registryLock().readLock();
        if (auto iter = factories().find({type, name});
            iter != factories().end())
            return *iter;
    }

    // Not registered, so map the node declaring it and look again. Unlocked
    // first - the node registers under the write lock
    loadNode(name);

    // Unconditional: another thread racing the same miss may have mapped the
    // node already, and then loadNode has nothing left to do here
    {
        auto guard = registryLock().readLock();
        if (auto iter = factories().find({type, name});
            iter != factories().end())
            return *iter;
    }

    // A module refused at load says why, by name (R394)
    if (auto refusal = nodeRefusal(name); !refusal.empty())
        return APERRL(Error, Ec::FactoryNotFound, refusal);

    return APERRL(Error, Ec::FactoryNotFound,
                  "Could not find a factory for type:", string::enclose(type),
                  "name:", string::enclose(name));
}

//-------------------------------------------------------------------------
/// @details
///		The declared node modules for the process
//-------------------------------------------------------------------------
Factory::Nodes &Factory::nodes() noexcept {
    static Nodes nodeSet;
    return nodeSet;
}

//-------------------------------------------------------------------------
/// @details
///		Whether this process can host node modules
//-------------------------------------------------------------------------
bool &Factory::nodeModulesSupported() noexcept {
    static bool supported = true;
    return supported;
}

//-------------------------------------------------------------------------
/// @details
///		The engine's layout stamp node modules are checked against at load
///		(R394); 0 until the engine sets it
//-------------------------------------------------------------------------
uint64_t &Factory::nodeAbi() noexcept {
    static uint64_t stamp = 0;
    return stamp;
}

//-------------------------------------------------------------------------
/// @details
///		Serializes node loading. findFactory misses on any thread, while
///		loading mutates both the node set and the factory registry
//-------------------------------------------------------------------------
static async::MutexLock &nodeLock() noexcept {
    static async::MutexLock lock;
    return lock;
}

//-------------------------------------------------------------------------
/// @details
///		Declares a node module, to be loaded when a factory of the same
///		name is first looked up
///	@param[in]	name
///		The factory name the node provides
///	@param[in]	libPath
///		The node's shared library
//-------------------------------------------------------------------------
Error Factory::registerNode(iTextView name,
                            const file::Path &libPath) noexcept {
    auto guard = nodeLock().acquire();

    auto [iter, inserted] = nodes().insert({(iText) name, NODE{libPath}});
    if (!inserted)
        return APERRL(Error, Ec::InvalidParam, "Node already registered",
                      string::enclose(name));

    LOG(Factory, "Register node", string::enclose(name), libPath);
    return Error{};
}

//-------------------------------------------------------------------------
/// @details
///		Maps the node module declaring a factory name and lets its
///		initializeNode register what it provides
///
///		Called with no registry lock held: this holds nodeLock while the node
///		registers under the registry write lock, so the order is always
///		nodeLock -> registryLock
//-------------------------------------------------------------------------
void Factory::loadNode(iTextView name) noexcept {
    auto guard = nodeLock().acquire();

    auto found = nodes().find(name);
    if (found == nodes().end()) return;

    auto &node = found->second;
    if (node.loadAttempted) return;
    node.loadAttempted = true;

    // Skipped where the host does not share the engine module
    if (!nodeModulesSupported()) {
        LOG(Factory, "Node", string::enclose(name),
            "skipped, this host does not share the engine module");
        return;
    }

    // A library may back several services. Once another service loaded it,
    // its factories are registered and its deinit is recorded there, so a
    // second init would register them twice
    for (auto &[other, entry] : nodes()) {
        if (!entry.deinit || entry.libPath != node.libPath) continue;
        LOG(Factory, "Node", string::enclose(name), "shares", node.libPath,
            "with", string::enclose(other));
        return;
    }

    LOG(Factory, "Loading node", string::enclose(name), node.libPath);

    // Logged, not returned - findFactory raises the FactoryNotFound
    if (!file::exists(node.libPath)) {
        LOG(Factory, "The node library", node.libPath, "was not found");
        return;
    }

    // Bound before either runs, so a node missing one is not half-registered
    auto initNode =
        plat::dynamicBind<bool()>(node.libPath, ROCKETRIDE_NODE_INIT);
    if (!initNode) {
        LOG(Factory, "The node", node.libPath, "has no", ROCKETRIDE_NODE_INIT,
            initNode.ccode());
        return;
    }

    auto deinitNode =
        plat::dynamicBind<void()>(node.libPath, ROCKETRIDE_NODE_DEINIT);
    if (!deinitNode) {
        LOG(Factory, "The node", node.libPath, "has no",
            ROCKETRIDE_NODE_DEINIT, deinitNode.ccode());
        return;
    }

    // Let the node register its factories, if it was built against this
    // engine's class layout (admitNode, R394); refused, the lookup that
    // wanted it fails with the refusal's words
    auto abiOf =
        plat::dynamicBind<uint64_t()>(node.libPath, ROCKETRIDE_NODE_ABI);
    bool initialized = false;
    node.refusal = admitNode(name, node.libPath, nodeAbi(),
                             abiOf ? *abiOf : nullptr, *initNode, initialized);
    if (!node.refusal.empty()) return;
    if (!initialized) {
        LOG(Factory, "The node", node.libPath, "failed to initialize");
        (*deinitNode)();
        return;
    }

    // Remember how to unregister them again
    node.deinit = *deinitNode;

    LOG(Factory, "Loaded node", string::enclose(name));
}

//-------------------------------------------------------------------------
/// @details
///		The gate a mapped node module passes before its initializeNode runs
///		(R394). Mapping it has run its static initializers already; what it
///		registers, and every instance the engine makes of it, waits for
///		initializeNode. Its classes derive from the engine's and it reads
///		their members by offset, so a module built against another layout
///		reads and writes the wrong bytes: its exported stamp must be the
///		engine's, or it is refused, loudly, naming the library, and its
///		initializeNode is never called. A module exporting no stamp was
///		built before the check, against a layout nobody can tell: refused
///		too. Taken apart from loadNode so a test hands it a wrong and a
///		missing stamp without building a stale module
///	@param[in]	name
///		The factory name the module was loaded for
///	@param[in]	libPath
///		The module's library, named in the refusal
///	@param[in]	expected
///		The engine's stamp (nodeAbi); 0 checks nothing
///	@param[in]	abiOf
///		The module's rocketrideNodeAbi, null if it exports none
///	@param[in]	init
///		The module's initializeNode
///	@param[out]	initialized
///		What init returned, when it ran; false otherwise
///	@returns
///		The refusal, empty when the module was admitted and init ran
//-------------------------------------------------------------------------
Text Factory::admitNode(iTextView name, const file::Path &libPath,
                        uint64_t expected, RocketrideNodeAbi abiOf,
                        RocketrideNodeInit init, bool &initialized) noexcept {
    initialized = false;
    if (expected) {
        const uint64_t found = abiOf ? abiOf() : 0;
        if (found != expected) {
            Text refusal =
                abiOf ? _ts("The node module ", libPath, " for ",
                            string::enclose(name),
                            " was built against another engine's class "
                            "layout (its stamp ",
                            found, ", this engine's ", expected,
                            "); it is refused. Rebuild it against this "
                            "engine")
                      : _ts("The node module ", libPath, " for ",
                            string::enclose(name), " exports no ",
                            ROCKETRIDE_NODE_ABI,
                            ": it was built before the engine checked node "
                            "layouts, against an unknown one; it is refused. "
                            "Rebuild it against this engine");
            LOG(Always, refusal);
            return refusal;
        }
    }

    initialized = init && init();
    return {};
}

//-------------------------------------------------------------------------
/// @details
///		Why the node module declaring a name was refused at load, empty if
///		it was not (R394)
//-------------------------------------------------------------------------
Text Factory::nodeRefusal(iTextView name) noexcept {
    auto guard = nodeLock().acquire();
    auto found = nodes().find(name);
    return found == nodes().end() ? Text{} : found->second.refusal;
}

//-------------------------------------------------------------------------
/// @details
///		Lets every loaded node pull its factories back out of the registry.
///		They point into the node modules, so this has to run while those
///		are still mapped.
//-------------------------------------------------------------------------
void Factory::unloadNodes() noexcept {
    auto guard = nodeLock().acquire();

    for (auto &[name, node] : nodes()) {
        if (!node.deinit) continue;
        LOG(Factory, "Unloading node", string::enclose(name));
        node.deinit();
        node.deinit = nullptr;
    }

    nodes().clear();
}

//-------------------------------------------------------------------------
/// @details
///		Find all factories of a given type
//-------------------------------------------------------------------------
Factory::Names Factory::getFactories(iTextView type) noexcept {
    auto guard = registryLock().readLock();

    Names result;
    for (const auto &factory : factories()) {
        if (factory.type == type) result.emplace_back(factory.name);
    }
    return result;
}

//-------------------------------------------------------------------------
/// @details
///		Expands a factory's comma-delimited name list into one entry per
///		alias
//-------------------------------------------------------------------------
std::vector<FACTORY> Factory::expand(const FACTORY &factory) noexcept {
    std::vector<FACTORY> result;
    auto fields = string::view::tokenizeArray<10>(factory.name, ',');
    for (auto &&name : fields) {
        if (!name) break;
        result.push_back({factory.type, name, factory.flags, factory.method});
    }
    return result;
}

//-------------------------------------------------------------------------
/// @details
///		Registers a single factory (and each of its aliases)
///	@returns
///		Error
//-------------------------------------------------------------------------
Error Factory::registerFactoryEntry(const FACTORY &factory) noexcept {
    auto guard = registryLock().writeLock();

    auto expansions = expand(factory);
    if (expansions.empty())
        return APERRL(Error, Ec::InvalidParam, "Invalid factory", factory);

    for (auto &expanded : expansions) {
        auto [iter, inserted] = factories().insert(expanded);
        if (!inserted)
            return APERRL(Error, Ec::InvalidParam, "Factory already registered",
                          factory);
        LOG(Factory, "Register", expanded);
    }

    return Error{};
}

//-------------------------------------------------------------------------
/// @details
///		De-registers a single factory (and each of its aliases)
//-------------------------------------------------------------------------
void Factory::deregisterFactoryEntry(const FACTORY &factory) noexcept {
    auto guard = registryLock().writeLock();

    for (auto &expanded : expand(factory)) factories().erase(expanded);
}

}  // namespace ap
