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
namespace {
//-------------------------------------------------------------------------
/// @details
///		How many bindings the calling thread is building right now: the bind
///		locks it holds across a beginBinding (third round, item 1). Only a
///		thread that holds one can close a cycle of bind locks, so only its
///		waits are timed; a thread building nothing (a lane, a worker's call,
///		a parallel tool call) waits for another's build however long it
///		takes, a cold model load included
//-------------------------------------------------------------------------
thread_local int t_building = 0;

//-------------------------------------------------------------------------
/// @details
///		How long a release waits for a binding another thread is still
///		building before it leaves the end to that build (releaseBinding):
///		putPipe() stays bounded, and the pipe's last call ends it
//-------------------------------------------------------------------------
constexpr auto ReleaseWait = std::chrono::seconds(1);

//-------------------------------------------------------------------------
/// @details
///		Wait for an instance's bind state, the GIL let go (its holder may
///		need it to finish). ready() is asked over and over, each time
///		waiting a slice itself. A thread building nothing waits until it is
///		ready; a thread building a binding waits IServiceFilterInstance::
///		bindWait, counted only while the holder is not building the node's
///		global (holderBuildingGlobal), so a cycle of builders fails and a
///		slow model load never does
///	@param[in]	ready
///		Whether the state is reached; waits a slice when it is not
///	@param[in]	holderBuildingGlobal
///		The instance's m_buildingGlobal
///	@param[in]	bound
///		A bound of its own, whoever waits (a release's ReleaseWait); zero
///		for the policy above
///	@param[in]	building
///		The node whose instance build this waits for, or none. A thread
///		building nothing waits for that build as long as it takes; once
///		it has waited bindWait (time the holder spends building the node's
///		global not counted) it says so, once, and goes on waiting. Its
///		wait never ends when the build waits for it in turn: a node's
///		beginInstance waiting for a worker of its own that touches the
///		node, which the engine cannot tell from a caller that must wait
///	@returns
///		true when ready, false when the wait ran out
//-------------------------------------------------------------------------
template <typename Ready>
bool waitBinding(Ready &&ready, const std::atomic<bool> &holderBuildingGlobal,
                 std::chrono::milliseconds bound = {},
                 const Text *building = nullptr) noexcept {
    std::optional<engine::python::UnlockPython> unlocked;
    if (Py_IsInitialized() && PyGILState_Check()) unlocked.emplace();

    const bool timed = bound.count() > 0 || t_building > 0;
    const auto limit = bound.count() > 0
                           ? bound
                           : IServiceFilterInstance::bindWait;
    auto deadline = std::chrono::steady_clock::now() + limit;
    auto since = std::chrono::steady_clock::now();
    bool said = false;
    for (;;) {
        if (ready()) return true;
        if (!timed) {
            if (!building || said) continue;
            const auto now = std::chrono::steady_clock::now();
            if (holderBuildingGlobal.load())
                since = now;
            else if (now - since >= IServiceFilterInstance::bindWait) {
                LOG(Always, "This thread has waited",
                    IServiceFilterInstance::bindWait.count(), "ms for the",
                    *building,
                    "node's binding to be built on another thread, and goes "
                    "on waiting. If that node's beginInstance waits for a "
                    "worker that uses the node, the two wait for each other "
                    "for ever: a beginInstance must not wait for work that "
                    "uses its own node");
                said = true;
                // A test's hook; this is noexcept, so a hook that throws is
                // logged, never a terminate
                if (IServiceFilterInstance::longBuildWaitSaid) {
                    try {
                        IServiceFilterInstance::longBuildWaitSaid(*building);
                    } catch (...) {
                        LOG(Always, "longBuildWaitSaid: the hook threw");
                    }
                }
            }
            continue;
        }
        const auto now = std::chrono::steady_clock::now();
        if (bound.count() == 0 && holderBuildingGlobal.load())
            deadline = now + limit;
        else if (now >= deadline)
            return false;
    }
}

//-------------------------------------------------------------------------
/// @details
///		Take an instance's bind lock by waitBinding's rules
///	@returns
///		The lock, not owned if the wait ran out
//-------------------------------------------------------------------------
std::unique_lock<std::recursive_timed_mutex> lockBinding(
    std::recursive_timed_mutex &lock,
    const std::atomic<bool> &holderBuildingGlobal,
    std::chrono::milliseconds bound = {},
    const Text *building = nullptr) noexcept {
    std::unique_lock<std::recursive_timed_mutex> held(lock,
                                                      std::try_to_lock);
    if (held.owns_lock()) return held;
    waitBinding(
        [&] { return held.try_lock_for(std::chrono::milliseconds(20)); },
        holderBuildingGlobal, bound, building);
    return held;
}
}  // namespace

//-------------------------------------------------------------------------
/// @brief Destructor for IServiceFilterGlobal.
/// @details
///     Forces end of global
//-------------------------------------------------------------------------
IServiceFilterGlobal::~IServiceFilterGlobal() {
    LOGPIPE();
    endFilterGlobal();
}

//-------------------------------------------------------------------------
/// @brief Begin using filter
//-------------------------------------------------------------------------
Error IServiceFilterGlobal::beginFilterGlobal() noexcept { return {}; }

//-------------------------------------------------------------------------
/// @brief Validate using filter
//-------------------------------------------------------------------------
Error IServiceFilterGlobal::validateConfig() noexcept { return {}; }

//-------------------------------------------------------------------------
/// @brief End use of a filter
/// @details
///     Cleans up allocated buffers and resets internal pointers.
//-------------------------------------------------------------------------
Error IServiceFilterGlobal::endFilterGlobal() noexcept {
    // Reset all of our ptrs
    endpoint.reset();
    global.reset();
    return {};
}

//-------------------------------------------------------------------------
/// @brief Destructor for IServiceFilterInstance.
/// @details
///     Forces an end instance
//-------------------------------------------------------------------------
IServiceFilterInstance::~IServiceFilterInstance() {
    LOGPIPE();
    endFilterInstance();
}

//-------------------------------------------------------------------------
/// @brief Begin using filter
//-------------------------------------------------------------------------
Error IServiceFilterInstance::beginFilterInstance() noexcept { return {}; }

//-------------------------------------------------------------------------
/// @details
///		First touch of a binding: bind this instance to the pipe's current
///		generation. Already bound to it: nothing to do. Bound to an older
///		generation (a putPipe() that never ran): that binding is ended
///		first. The generation is recorded BEFORE beginBinding() runs, so a
///		binding whose constructor failed half way is still ended by
///		putPipe() and nothing is left behind for the next holder.
///
///		One thread binds an instance at a time (m_bindLock, review of #3710
///		item 4). The look at the bound generation and the store were apart:
///		two threads touching the node first under one binding (a C++ driver's
///		lane, which binds with the GIL free, and a node's worker) both found
///		it unbound and both ran beginBinding: the control's global slot was
///		taken twice and released once, and the first IInstance was dropped
///		for the second. Held across beginBinding, so a second thread waits
///		until the node is whole rather than finding it half built; the
///		binding thread re-entering (a node's beginInstance reaching its own
///		instance) passes, the lock being recursive.
///
///		Refusals, looked at before any wait and again under the lock: the
///		ending thread's own re-entry (a node's endInstance reaching its
///		instance), and, while putPipe()'s pass ends the binding, any other
///		thread (a call constructing this instance after the pass passed it
///		would leave it bound, R351; review of 262 item 3: refused at once,
///		never left waiting). Another thread's end of an older binding is
///		waited for, then the node is bound (third round, item 5), and an
///		older binding this thread finds is ended before the lock is taken,
///		so no endInstance runs under it.
///
///		The waits follow waitBinding: unbounded for a thread building
///		nothing (a slow model load never fails a waiter, third round item
///		1), bindWait for a thread that is itself building a binding, the
///		only kind that can close a cycle, and never timed while the holder
///		builds the node's global
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IServiceFilterInstance::bindToGeneration() noexcept {
    if (!pipe)
        return APERR(Ec::InvalidCommand, "The instance is not on a pipe");
    const auto me = std::this_thread::get_id();

    // The refusals; a node bound already to the generation, and not being
    // ended, is never refused: nothing is built for it
    const auto refused = [this, me]() -> Error {
        if (m_endingBinding.load() && m_endingBindingThread.load() == me)
            return APERR(Ec::InvalidCommand,
                         "The instance is ending its binding; nothing can be "
                         "bound from inside endInstance");
        const uint64_t generation = pipe->generation.load();
        if (m_boundGeneration.load() == generation && !m_endingBinding.load())
            return {};
        if (pipe->endingGeneration.load() == generation &&
            pipe->endingThread.load() != me)
            return APERR(Ec::InvalidCommand,
                         "The binding is being ended; no node is started for "
                         "it from another thread");
        return {};
    };
    const auto ended = [this] {
        if (!m_endingBinding.load()) return true;
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
        return !m_endingBinding.load();
    };
    const auto cycle = [this](const char *what) {
        return APERR(Ec::Timeout, "This thread, building a binding of its own, "
                     "waited",
                     IServiceFilterInstance::bindWait.count(), "ms for the",
                     pipeType.id, "node's binding", what,
                     "on another thread; a cycle of builders, so this touch "
                     "is refused");
    };

    // Step 1: refused, or another thread's end of a binding of this instance
    // waited for (third round, items 5 and 6)
    if (auto ccode = refused()) return ccode;
    if (!ended() && !waitBinding(ended, m_buildingGlobal))
        return cycle("to end");
    if (auto ccode = refused()) return ccode;

    // Step 2: an older binding (a putPipe() that never ended it) is ended
    // first, outside the lock (third round, item 5). One another thread ends
    // or rebinds meanwhile is no longer this thread's to end
    const uint64_t generation = pipe->generation.load();
    if (const uint64_t older = m_boundGeneration.load();
        older && older != generation)
        if (auto ccode = releaseBindingOf(older);
            ccode && m_boundGeneration.load() == older)
            return ccode;

    // Step 3: one thread builds the node; the others wait for it whole. An
    // end of an older binding another thread began after step 1 looked (a
    // touch that claimed it in its own step 2) is waited for outside the
    // lock as step 1 waits, and the node looked at again (review of #3750:
    // it was refused). The refusals stand: refused() is asked first
    for (;;) {
        // A thread building nothing waiting here says so once it has waited
        // bindWait for the build (waitBinding's building)
        auto bindLock =
            lockBinding(m_bindLock, m_buildingGlobal, {}, &pipeType.id);
        if (!bindLock.owns_lock()) return cycle("to be built");
        if (auto ccode = refused()) return ccode;
        if (m_endingBinding.load()) {
            bindLock.unlock();
            if (!waitBinding(ended, m_buildingGlobal)) return cycle("to end");
            if (auto ccode = refused()) return ccode;
            continue;
        }
        if (m_boundGeneration.load() == generation) return {};
        if (m_boundGeneration.load())
            return APERR(Ec::InvalidCommand, "An older binding of the",
                         pipeType.id,
                         "node could not be ended; nothing is built over it");

        m_boundGeneration.store(generation);
        t_building++;
        auto ccode = beginBinding();
        t_building--;
        return ccode;
    }
}

//-------------------------------------------------------------------------
/// @details
///		End the binding this instance holds, if any (releaseBindingOf, any
///		generation)
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IServiceFilterInstance::releaseBinding() noexcept {
    return releaseBindingOf(0);
}

//-------------------------------------------------------------------------
/// @details
///		End the binding of the given generation (0: any) if this instance
///		holds it. Claimed under the bind lock, so it is never ended while
///		another thread is still building it, and ended outside it (review of
///		262 item 3: the node's endInstance may wait on a worker that touches
///		the node). Another thread's end in progress is waited for, so the
///		caller never goes on (an endFilterInstance resetting the filter's
///		pointers) under that endInstance (third round, item 6). A binding
///		another thread is still building is waited for ReleaseWait, then
///		left whole (Ec::Timeout, still bound): putPipe() records it on the
///		pipe, and the pipe's last call ends it (third round, item 2)
///	@param[in]	generation
///		The binding to end, 0 for whichever the instance holds
///	@returns
///		Error
//-------------------------------------------------------------------------
Error IServiceFilterInstance::releaseBindingOf(uint64_t generation) noexcept {
    const auto me = std::this_thread::get_id();

    // Another thread's end in progress finishes first: looked at before the
    // lock, and again under it when there is nothing left to claim, since an
    // end claimed between the two looks is still running its endInstance
    // (review of #3750). A wait that runs out (this thread is itself
    // building a binding: bindWait) is this release's Ec::Timeout, never a
    // success with that end still running. The ending thread's own re-entry
    // waits for nothing
    const auto otherEnding = [this, me] {
        return m_endingBinding.load() && m_endingBindingThread.load() != me;
    };
    const auto waitOtherEnd = [this]() -> Error {
        if (waitBinding(
                [this] {
                    if (!m_endingBinding.load()) return true;
                    std::this_thread::sleep_for(std::chrono::milliseconds(1));
                    return !m_endingBinding.load();
                },
                m_buildingGlobal))
            return {};
        return APERR(Ec::Timeout, "The", pipeType.id,
                     "node's binding is being ended on another thread, and "
                     "that end did not finish while this thread waited");
    };
    if (otherEnding())
        if (auto ccode = waitOtherEnd()) return ccode;

    _block() {
        auto bindLock = lockBinding(m_bindLock, m_buildingGlobal,
                                    std::chrono::milliseconds(ReleaseWait));
        if (!bindLock.owns_lock()) {
            auto ccode = APERR(Ec::Timeout, "The", pipeType.id,
                               "node's binding is still being built on another "
                               "thread; it is not ended under it, and is ended "
                               "once the pipe's last call has ended");
            LOG(Always, ccode);
            return ccode;
        }

        // Taken, so the binding is ended once, whichever thread releases it,
        // and only the binding asked for
        uint64_t bound = m_boundGeneration.load();
        if (!bound || (generation && bound != generation)) {
            if (!otherEnding()) return {};
            bindLock.unlock();
            return waitOtherEnd();
        }
        if (!m_boundGeneration.compare_exchange_strong(bound, 0)) return {};
        m_endingBindingThread.store(me);
        m_endingBinding.store(true);
    }

    auto ccode = endBinding();
    m_endingBinding.store(false);
    return ccode;
}

//-------------------------------------------------------------------------
/// @details
///		Whether this instance is bound to the pipe's current generation
//-------------------------------------------------------------------------
bool IServiceFilterInstance::isBound() const noexcept {
    const uint64_t bound = m_boundGeneration.load();
    return pipe && bound && bound == pipe->generation.load();
}

//-------------------------------------------------------------------------
/// @brief End use of a filter
/// @details
///     Cleans up allocated buffers and resets internal pointers.
//-------------------------------------------------------------------------
Error IServiceFilterInstance::endFilterInstance() noexcept {
    // Reset all of our ptrs
    endpoint.reset();
    global.reset();
    instance.reset();
    pipe.reset();
    pDown.reset();

    // Release any Python entry reference under the GIL before teardown or
    // member destruction runs on a thread that does not hold it
    if (pyCurrentEntry) {
#if PY_VERSION_HEX >= 0x030D0000
        const bool canLock = Py_IsInitialized() && !Py_IsFinalizing();
#else
        const bool canLock = Py_IsInitialized() && !_Py_IsFinalizing();
#endif
        if (canLock) {
            engine::python::LockPython lock;
            pyCurrentEntry = {};
        } else {
            (void)pyCurrentEntry.release();
        }
    }

    // Release the tag buffer if allocated
    if (m_pTagBuffer) Memory::release(&m_pTagBuffer);

    // Release the IO buffer if allocated
    if (m_pIOBuffer) Memory::release(&m_pIOBuffer);
    return {};
}
}  // namespace engine::store
