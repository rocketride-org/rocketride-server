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

/**
 * @brief Returns true if we are running a pipeline task
 */
bool Binder::isPipeline() noexcept {
    return m_pInstance->endpoint->isPipeline();
}

/**
 * @brief Binder constructor that initializes the method map with valid method
 * names.
 *
 * This ensures that all valid method names are pre-registered in the method
 * map, even if no instances are bound initially.
 *
 * @param pThis Pointer to the IServiceFilterInstance that owns this Binder.
 */
Binder::Binder(IServiceFilterInstance *pThis) {
    // Save the reference to the parent service filter instance
    m_pInstance = pThis;

    // Populate the method map with predefined method names, initially mapping
    // them to nullptr
    for (const char *name : MethodNames) {
        methodMap.emplace(name, nullptr);
    }
}

/**
 * @brief Binds a method name to a service filter instance.
 *
 * @param methodName The name of the method to bind.
 * @param pInstance A pointer to the IServiceFilterInstance to bind.
 */
Error Binder::bind(const std::string &methodName,
                   IServiceFilterInstance *pInstance) noexcept {
    auto it = methodMap.find(methodName);
    if (it == methodMap.end()) {
        return APERR(Ec::InvalidParam, "Invalid method name", methodName);
    }

    // Lazily initialize the vector when needed
    if (!it->second) {
        it->second = std::make_unique<std::vector<IServiceFilterInstance *>>();
    }

    // Add the instance to the dispatch vector
    it->second->push_back(pInstance);
    return {};  // Success
}

/**
 * @brief RAII nesting counter for Binder::callMethods on one pipe.
 *
 * Increments the pipe's bindDepth for the lifetime of one callMethods call
 * and reports whether this level is past CONST_MAX_BIND_DEPTH. The caller
 * decides what to do with that; the count is always restored on exit, so a
 * failed level leaves the pipe ready for the next request.
 */
class BindDepthGuard {
public:
    explicit BindDepthGuard(std::atomic<int> &depth) noexcept
        : m_depth(depth), m_level(++depth) {}
    ~BindDepthGuard() noexcept { --m_depth; }

    BindDepthGuard(const BindDepthGuard &) = delete;
    BindDepthGuard &operator=(const BindDepthGuard &) = delete;

    bool exceeded() const noexcept {
        return m_level > filter::pipe::CONST_MAX_BIND_DEPTH;
    }

private:
    std::atomic<int> &m_depth;
    int m_level;
};

//-------------------------------------------------------------------------
/// @details
///		The innermost chain mark of the calling thread (InChain); each mark
///		links the one it nests in. Marks live on their thread's stack, so
///		they end in the reverse of the order they began
//-------------------------------------------------------------------------
static thread_local InChain *t_innermostChain = nullptr;
static thread_local uint64_t t_pipeScopeSeq = 0;

InChain::InChain(const ServicePipe &pipe, Kind kind) noexcept
    : m_pipe(pipe.get()),
      m_outer(t_innermostChain),
      m_seq(++t_pipeScopeSeq) {
    // A driver counts the thread in on the pipe only as its outermost mark
    // of it: nested in a call through a handle, the call is counted
    // in flight already; nested in another driver's mark, the thread is in
    if (pipe && kind == Kind::Driver && !isInside(pipe.get())) {
        pipe->driving.fetch_add(1);
        m_driving = pipe;
        // The binding it enters, read after the count-in: refused() judges
        // this one, whatever the slot serves by the time it looks
        m_generation = pipe->generation.load();
    }
    t_innermostChain = this;
}

InChain::~InChain() noexcept {
    t_innermostChain = m_outer;
    if (m_driving) m_driving->driving.fetch_sub(1);
}

bool InChain::isInside(const IServiceFilterInstancePipe *pipe) noexcept {
    for (auto *mark = t_innermostChain; mark; mark = mark->m_outer)
        if (mark->m_pipe == pipe) return true;
    return false;
}

//-------------------------------------------------------------------------
/// @details
///		The innermost pipe whose chain this thread is inside, or none: a
///		thread with a mark is running node code of that pipe's binding
//-------------------------------------------------------------------------
const IServiceFilterInstancePipe *InChain::innermost() noexcept {
    return t_innermostChain ? t_innermostChain->m_pipe : nullptr;
}

//-------------------------------------------------------------------------
/// @details
///		A driver that counted itself in after a put claimed its binding is
///		refused: the put will not wait for it, and frees the slot. The
///		count-in came first (the constructor), so a put that claimed later
///		sees it and refuses instead. A binding never handed out (generation
///		0) has no put to claim it
//-------------------------------------------------------------------------
Error InChain::refused() const noexcept {
    if (!m_driving) return {};
    const uint64_t generation = m_generation;
    if (!generation) return {};
    // The binding it entered has already ended and the slot serves another:
    // it runs nothing in that one
    if (m_driving->generation.load() != generation)
        return APERR(Ec::InvalidCommand,
                     "The pipe's binding has ended; nothing more runs through "
                     "it");
    if (m_driving->putGeneration.load() != generation) return {};
    if (EndingScope::endingHere(m_driving.get(), generation)) return {};
    return APERR(Ec::InvalidCommand,
                 "The pipe's binding is being put back; nothing more runs "
                 "through it");
}

//-------------------------------------------------------------------------
/// @details
///		The calling thread's innermost ending scope (EndingScope); each
///		links the one it nests in
//-------------------------------------------------------------------------
static thread_local EndingScope *t_innermostEnding = nullptr;

EndingScope::EndingScope(const IServiceFilterInstancePipe *pipe,
                         uint64_t generation) noexcept
    : m_pipe(pipe),
      m_generation(generation),
      m_outer(t_innermostEnding),
      m_seq(++t_pipeScopeSeq) {
    t_innermostEnding = this;
}

EndingScope::~EndingScope() noexcept { t_innermostEnding = m_outer; }

bool EndingScope::endingHere(const IServiceFilterInstancePipe *pipe,
                             uint64_t generation) noexcept {
    if (!pipe || !generation) return false;
    // Only an end in progress on this thread: putPipe() and the endpoint's
    // teardown and a deferred end each hold a scope while they run. The
    // pipe's own ending marks are not read: they outlive the put that set
    // them, until the slot's next get, so a handle used on this thread after
    // its put returned would pass
    for (auto *scope = t_innermostEnding; scope; scope = scope->m_outer)
        if (scope->m_pipe == pipe && scope->m_generation == generation)
            return true;
    return false;
}

const IServiceFilterInstancePipe *EndingScope::innermost() noexcept {
    return t_innermostEnding ? t_innermostEnding->m_pipe : nullptr;
}

const IServiceFilterInstancePipe *innermostPipeScope() noexcept {
    if (!t_innermostChain)
        return t_innermostEnding ? t_innermostEnding->m_pipe : nullptr;
    if (!t_innermostEnding) return t_innermostChain->m_pipe;
    return t_innermostEnding->m_seq > t_innermostChain->m_seq
               ? t_innermostEnding->m_pipe
               : t_innermostChain->m_pipe;
}

/**
 * @brief Invokes all bound service filter instances for the given method.
 *
 * This function checks whether the instance is in target mode and, if
 * applicable, iterates over the bound service filter instances, invoking the
 * provided callback. If no instances are bound, it returns success.
 *
 * @param pThis Pointer to the Binder instance.
 * @param methodName The name of the method to invoke.
 * @param callback A function to execute for each bound IServiceFilterInstance.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::callMethods(
    Binder *pThis, const std::string &methodName,
    std::function<Error(IServiceFilterInstance *)> callback,
    std::function<void(PIPELINE_TRACE_LEVEL, json::Value &)>
        serializeTrace) noexcept {
    Error ccode;

    // Ensure the instance is operating in target mode
    if (pThis->m_pInstance->endpoint->config.endpointMode !=
        ENDPOINT_MODE::TARGET)
        return APERR(Ec::InvalidParam,
                     "This function may only be called when in target mode");

    // The pipe this call runs on - carries the binding's identity and trace
    // level
    auto &pipe = pThis->m_pInstance->pipe;

    // The binding this call runs for is current on this thread while it
    // runs: the C++ egress clients (the S3 and Azure blob signers,
    // the CONNECT tunnel) name it on every request the call's nodes make,
    // so the proxy uses a label only inside its own control's request. A
    // nested call on the same pipe makes the same binding current again
    egress::BindingScope bindingScope{pipe->binding()};

    // Recursion guard: a node that re-enters its own pipe (a sub-pipeline
    // calling itself) nests here once per level. Past the limit the call
    // fails like a node error - the entry carries the code so the caller
    // sees it in the pipe result - and the callback is never invoked.
    BindDepthGuard depth{pipe->bindDepth};

    // This thread is inside the pipe's chain until the lane returns: a node
    // called from here that puts the pipe back is refused
    InChain inChain{pipe, InChain::Kind::Driver};

    // A lane that came in after a put claimed the binding runs nothing: the
    // put does not wait for it and frees the slot (InChain::refused)
    if (auto rc = inChain.refused()) return rc;

    if (depth.exceeded()) {
        ccode = APERR(Ec::Recursion, "Pipeline binding depth exceeded",
                      filter::pipe::CONST_MAX_BIND_DEPTH, methodName);
        if (pThis->m_pInstance->currentEntry
            && !pThis->m_pInstance->currentEntry->objectFailed())
            pThis->m_pInstance->currentEntry->completionCode(ccode);
        return ccode;
    }

    // A cancelled request fails every lane but close. The flush pass
    // (closing) is refused like any lane: a node that has not flushed yet
    // is skipped, since its output would go to a request nobody waits
    // for. close must still run on every node, so each releases what it
    // holds and the pipe frees its slot. The entry carries the code, so
    // the caller sees it in the pipe result, and no node is called - the
    // pipe is in a stable state between calls, so this is the one place a
    // cancel can land without node support
    const bool releasing = methodName == "close";
    auto cancelledError = [&]() -> Error {
        auto ccode =
            APERR(Ec::Cancelled, "Pipeline request cancelled", methodName);
        if (pThis->m_pInstance->currentEntry
            && !pThis->m_pInstance->currentEntry->objectFailed())
            pThis->m_pInstance->currentEntry->completionCode(ccode);
        return ccode;
    };
    if (!releasing && pipe->isCancelled()) return cancelledError();

    // If pipeline mode is disabled, directly invoke the next driver
    if (!pThis->isPipeline()) {
        auto *pDown = pThis->m_pInstance->pDown.get();
        if (ccode = pDown->bindToGeneration()) return ccode;
        return callback(pDown);
    }

    // Locate the method in the method map
    auto it = pThis->methodMap.find(methodName);
    if (it == pThis->methodMap.end() || !it->second)
        return {};  // No bound instances, return success

    // Get the trace level of this binding
    auto traceLevel = pipe->traceLevel;

    // The close lane runs on every node, whatever an earlier node's close
    // answered, so each releases what it holds: its first error is
    // kept and answered once every node has closed. A real error is kept
    // over a skip (PreventDefault) that came before it
    Error firstError;
    auto keepFirst = [&firstError](const Error &code) {
        if (!firstError
            || (firstError.code() == Ec::PreventDefault
                && code.code() != Ec::PreventDefault))
            firstError = code;
    };

    // Iterate over bound instances and invoke the callback
    for (auto *pInstance : *(it->second)) {
        // A cancel that arrived while the previous node ran stops the chain
        // here, at the node boundary, instead of at the next lane; in the
        // flush pass that skips the flush of every node still to come
        if (!releasing && pipe->isCancelled()) return cancelledError();

        // First touch of this instance under the current binding builds
        // its per-binding state (plan 4.1 rule 2). A failure is a node
        // error on the entry, exactly like a failing callback below
        if (ccode = pInstance->bindToGeneration()) {
            if (pInstance->currentEntry
                && !pInstance->currentEntry->objectFailed())
                pInstance->currentEntry->completionCode(ccode);
            if (!releasing) return ccode;
            // The close lane goes on to the next node
            keepFirst(ccode);
            continue;
        }

        // Build enter trace
        json::Value enterTrace;
        if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
            enterTrace["lane"] = methodName.c_str();
            serializeTrace(traceLevel, enterTrace["data"]);
        }

        // Trace that we are entering a level
        pipe->emitTrace("ENTER", pInstance, enterTrace);

        // Call the function
        if (ccode = callback(pInstance)) {
            // Set the completion code on the entry so the error surfaces
            // in the object result (e.g. dropper UI, failedCount stats).
            // Skip PreventDefault — that's a "skip" signal, not an error.
            // Only set if not already failed — preserves the first (root)
            // error when cascading failures occur.
            if (ccode.code() != Ec::PreventDefault
                && pInstance->currentEntry
                && !pInstance->currentEntry->objectFailed())
                pInstance->currentEntry->completionCode(ccode);

            // Build leave trace with error/skip result
            json::Value leaveTrace;
            if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
                leaveTrace["lane"] = methodName.c_str();

                if (ccode.code() == Ec::PreventDefault) {
                    leaveTrace["result"] = "skip";
                    serializeTrace(traceLevel, leaveTrace["data"]);
                } else {
                    leaveTrace["result"] = "error";
                    leaveTrace["error"] = ccode.message();
                }
            }

            // Trace that we are leaving a level
            pipe->emitTrace("LEAVE", pInstance, leaveTrace);

            // Stop on the first error, except on the close lane, which
            // closes every node and answers the first error after
            if (!releasing) break;
            keepFirst(ccode);
        } else {
            // Build leave trace with continue result
            json::Value leaveTrace;
            if (traceLevel >= PIPELINE_TRACE_LEVEL::METADATA) {
                leaveTrace["lane"] = methodName.c_str();
                leaveTrace["result"] = "continue";
                serializeTrace(traceLevel, leaveTrace["data"]);
            }

            // Trace that we are leaving a level
            pipe->emitTrace("LEAVE", pInstance, leaveTrace);
        }
    }
    return releasing ? firstError : ccode;
}

/**
 * @brief Retrieves a list of method names that have active listeners.
 *
 * If the instance is not in pipeline mode, all method names are returned.
 * Otherwise, only the method names with active listeners are included.
 *
 * @return std::vector<std::string> A list of method names with active listeners
 *                                  or all methods if not in pipeline mode.
 */
std::vector<std::string> Binder::getListeners() noexcept {
    std::vector<std::string> listeners;

    // If not in pipeline mode, return all method names
    if (!isPipeline()) {
        for (const auto &entry : methodMap) {
            listeners.push_back(entry.first);
        }
        return listeners;
    }

    // Otherwise, return only the methods with active listeners
    for (const auto &entry : methodMap) {
        if (entry.second && !entry.second->empty()) {
            listeners.push_back(entry.first);
        }
    }

    return listeners;
}

/**
 * @brief Checks if a given method has any registered listeners.
 *
 * This function searches for the specified method name in the `methodMap` and
 * verifies whether any listeners are bound to it.
 *
 * @param methodName The name of the method to check.
 * @return true if at least one listener is registered for the method, false
 * otherwise.
 */
bool Binder::hasListener(const std::string &methodName) noexcept {
    // Always return true if not in pipeline mode
    if (!isPipeline()) return true;

    // Attempt to find the method in the method map
    auto it = methodMap.find(methodName);

    // Ensure the method exists in the map and has at least one bound instance
    return it != methodMap.end() && it->second && !it->second->empty();
}

/**
 * @brief Opens an entry by delegating to all bound service filter instances.
 *
 * @param entry The entry to open.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::open(Entry &entry) noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->open(entry);
    };

    auto serializeTrace = [](PIPELINE_TRACE_LEVEL, json::Value &) {};

    return callMethods(this, "open", call, serializeTrace);
}

/**
 * @brief Writes a tag to all bound service filter instances.
 *
 * @param pTag Pointer to the tag to write.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeTag(const TAG *pTag) noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeTag(pTag);
    };

    auto serializeTrace = [](PIPELINE_TRACE_LEVEL, json::Value &) {};

    return callMethods(this, "tags", call, serializeTrace);
}

/**
 * @brief Writes text to all bound service filter instances.
 *
 * @param text The text to write.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeText(const Utf16View &text) noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeText(text);
    };

    auto serializeTrace = [&](PIPELINE_TRACE_LEVEL level, json::Value &out) {
        if (level >= PIPELINE_TRACE_LEVEL::METADATA)
            out["length"] = (int)text.length();
        if (level >= PIPELINE_TRACE_LEVEL::FULL)
            out["text"] = _tr<Text>(text).substr(0, 2000);
    };

    return callMethods(this, "text", call, serializeTrace);
}

/**
 * @brief Writes a table to all bound service filter instances.
 *
 * @param text The table data as text.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeTable(const Utf16View &text) noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeTable(text);
    };

    auto serializeTrace = [&](PIPELINE_TRACE_LEVEL level, json::Value &out) {
        if (level >= PIPELINE_TRACE_LEVEL::METADATA)
            out["length"] = (int)text.length();
        if (level >= PIPELINE_TRACE_LEVEL::FULL)
            out["table"] = _tr<Text>(text).substr(0, 2000);
    };

    return callMethods(this, "table", call, serializeTrace);
}

/**
 * @brief Writes words to all bound service filter instances.
 *
 * @param textWords A vector of words to write.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeWords(const WordVector &textWords) noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeWords(textWords);
    };

    auto serializeTrace = [](PIPELINE_TRACE_LEVEL, json::Value &) {};

    return callMethods(this, "words", call, serializeTrace);
}

/**
 * @brief Writes JSON data to all bound service filter instances.
 *
 * @param jsonData A JSON value to write.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeJson(const json::Value &jsonData) noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeJson(jsonData);
    };

    auto serializeTrace = [&](PIPELINE_TRACE_LEVEL level, json::Value &out) {
        if (level >= PIPELINE_TRACE_LEVEL::SUMMARY)
            out["size"] = (int)jsonData.size();
        if (level >= PIPELINE_TRACE_LEVEL::FULL)
            out["json"] = jsonData;
    };

    return callMethods(this, "json", call, serializeTrace);
}

/**
 * @brief Writes audio data to all bound service filter instances.
 *
 * @param action The action to perform on the audio.
 * @param mimeType The mime type of the audio.
 * @param streamData The audio stream data.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeAudio(const AVI_ACTION action, Text &mimeType,
                         const pybind11::bytes &streamData) noexcept {
    // Forward streamData untouched, BEGIN included. The producer describes its own
    // stream there - ai.common.avi.descriptor for a Python node, the parse node's
    // Java extractor for embedded media - and the engine is the pipe that carries it.
    // It used to REPLACE a BEGIN payload with a descriptor built from currentEntry,
    // merging the producer's fields into an identity block (objectId, parent,
    // permissionId, signature, nodeId) and numbering the stream from a counter of its
    // own. Every one of those keys is something a receiver reads off the current
    // object, and the number is the producer's to give, so none of it is the engine's
    // to say. Nothing here holds the GIL any more: there is no py::bytes of ours to
    // build on BEGIN and none to free before returning.
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeAudio(action, mimeType, streamData);
    };

    auto serializeTrace = [&](PIPELINE_TRACE_LEVEL level, json::Value &out) {
        if (level >= PIPELINE_TRACE_LEVEL::METADATA) {
            out["action"] = (int)action;
            out["mimeType"] = mimeType;

            engine::python::LockPython lock;
            out["bufferSize"] = (int)PyBytes_GET_SIZE(streamData.ptr());
        }
    };

    auto rc = callMethods(this, "audio", call, serializeTrace);

    return rc;
}

/**
 * @brief Writes video data to all bound service filter instances.
 *
 * @param action The action to perform on the video.
 * @param mimeType The mime type of the video.
 * @param streamData The video stream data.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeVideo(const AVI_ACTION action, Text &mimeType,
                         const pybind11::bytes &streamData) noexcept {
    // Forward streamData untouched, BEGIN included. The producer describes its own
    // stream there - ai.common.avi.descriptor for a Python node, the parse node's
    // Java extractor for embedded media - and the engine is the pipe that carries it.
    // It used to REPLACE a BEGIN payload with a descriptor built from currentEntry,
    // merging the producer's fields into an identity block (objectId, parent,
    // permissionId, signature, nodeId) and numbering the stream from a counter of its
    // own. Every one of those keys is something a receiver reads off the current
    // object, and the number is the producer's to give, so none of it is the engine's
    // to say. Nothing here holds the GIL any more: there is no py::bytes of ours to
    // build on BEGIN and none to free before returning.
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeVideo(action, mimeType, streamData);
    };

    auto serializeTrace = [&](PIPELINE_TRACE_LEVEL level, json::Value &out) {
        if (level >= PIPELINE_TRACE_LEVEL::METADATA) {
            out["action"] = (int)action;
            out["mimeType"] = mimeType;

            engine::python::LockPython lock;
            out["bufferSize"] = (int)PyBytes_GET_SIZE(streamData.ptr());
        }
    };

    auto rc = callMethods(this, "video", call, serializeTrace);

    return rc;
}

/**
 * @brief Writes image data to all bound service filter instances.
 *
 * @param action The action to perform on the image.
 * @param mimeType The mime type of the image.
 * @param streamData The image stream data.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeImage(const AVI_ACTION action, Text &mimeType,
                         const pybind11::bytes &streamData) noexcept {
    // Forward streamData untouched, BEGIN included. The producer describes its own
    // stream there - ai.common.avi.descriptor for a Python node, the parse node's
    // Java extractor for embedded media - and the engine is the pipe that carries it.
    // It used to REPLACE a BEGIN payload with a descriptor built from currentEntry,
    // merging the producer's fields into an identity block (objectId, parent,
    // permissionId, signature, nodeId) and numbering the stream from a counter of its
    // own. Every one of those keys is something a receiver reads off the current
    // object, and the number is the producer's to give, so none of it is the engine's
    // to say. Nothing here holds the GIL any more: there is no py::bytes of ours to
    // build on BEGIN and none to free before returning.
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeImage(action, mimeType, streamData);
    };

    auto serializeTrace = [&](PIPELINE_TRACE_LEVEL level, json::Value &out) {
        if (level >= PIPELINE_TRACE_LEVEL::METADATA) {
            out["action"] = (int)action;
            out["mimeType"] = mimeType;

            engine::python::LockPython lock;
            out["bufferSize"] = (int)PyBytes_GET_SIZE(streamData.ptr());
        }
    };

    auto rc = callMethods(this, "image", call, serializeTrace);

    return rc;
}

/**
 * @brief Writes questions to all bound service filter instances.
 *
 * @param questions A Python object containing the questions.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeQuestions(const pybind11::object &question) noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeQuestions(question);
    };

    // callMethods is noexcept: a question the trace cannot serialize (such
    // as an integer outside the IEEE-754 double range) leaves an error in the
    // trace instead of ending the engine (#3714)
    auto serializeTrace = [&](PIPELINE_TRACE_LEVEL level, json::Value &out) {
        if (level >= PIPELINE_TRACE_LEVEL::FULL) {
            try {
                engine::python::LockPython lock;
                out["questions"] = engine::python::pyjson::dictToJson(
                    question.attr("model_dump")());
            } catch (...) {
                out["error"] = "The questions could not be serialized";
            }
        }
    };

    return callMethods(this, "questions", call, serializeTrace);
}

/**
 * @brief Writes answers to all bound service filter instances.
 *
 * @param answers A Python object containing the answers.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeAnswers(const pybind11::object &answers) noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeAnswers(answers);
    };

    // As in writeQuestions: an error in the trace, never the engine's end
    auto serializeTrace = [&](PIPELINE_TRACE_LEVEL level, json::Value &out) {
        if (level >= PIPELINE_TRACE_LEVEL::FULL) {
            try {
                engine::python::LockPython lock;
                out["answers"] = engine::python::pyjson::dictToJson(
                    answers.attr("model_dump")());
            } catch (...) {
                out["error"] = "The answers could not be serialized";
            }
        }
    };

    return callMethods(this, "answers", call, serializeTrace);
}

/**
 * @brief Writes classifications to all bound service filter instances.
 *
 * @param classifications A JSON value containing the classifications.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeClassifications(
    const json::Value &classifications, const json::Value &classificationPolicy,
    const json::Value &classificationRules) noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeClassifications(
            classifications, classificationPolicy, classificationRules);
    };

    auto serializeTrace = [&](PIPELINE_TRACE_LEVEL level, json::Value &out) {
        if (level >= PIPELINE_TRACE_LEVEL::SUMMARY)
            out["count"] = (int)classifications.size();
    };

    return callMethods(this, "classifications", call, serializeTrace);
}

/**
 * @brief Writes classification context to all bound service filter instances.
 *
 * @param classifications A JSON value containing the classification context.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeClassificationContext(
    const json::Value &classifications) noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeClassificationContext(classifications);
    };

    auto serializeTrace = [&](PIPELINE_TRACE_LEVEL level, json::Value &out) {
        if (level >= PIPELINE_TRACE_LEVEL::SUMMARY)
            out["count"] = (int)classifications.size();
    };

    return callMethods(this, "classificationContext", call, serializeTrace);
}

/**
 * @brief Writes documents to all bound service filter instances.
 *
 * @param documents A Python object containing the documents.
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::writeDocuments(const pybind11::object &documents) noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->writeDocuments(documents);
    };

    auto serializeTrace = [&](PIPELINE_TRACE_LEVEL level, json::Value &out) {
        if (level >= PIPELINE_TRACE_LEVEL::METADATA) {
            try {
                engine::python::LockPython lock;
                out["count"] = (int)py::len(documents);
                if (level >= PIPELINE_TRACE_LEVEL::FULL) {
                    py::list docDicts;
                    for (auto doc : documents)
                        docDicts.append(doc.attr("toDict")());
                    out["documents"] =
                        engine::python::pyjson::dictToJson(docDicts);
                }
            } catch (...) {
            }
        }
    };

    return callMethods(this, "documents", call, serializeTrace);
}

/**
 * @brief Runs the flush pass (closing) on all bound service filter instances.
 *
 * Each node finishes producing its output here. Refused, like any lane but
 * close, once the request was cancelled.
 *
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::closing() noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->closing();
    };

    auto serializeTrace = [](PIPELINE_TRACE_LEVEL, json::Value &) {};

    return callMethods(this, "closing", call, serializeTrace);
}

/**
 * @brief Closes all bound service filter instances.
 *
 * @return Error Returns an error code if any instance fails, otherwise success.
 */
Error Binder::close() noexcept {
    auto call = localfcn(auto pInstance)->Error {
        return pInstance->close();
    };

    auto serializeTrace = [](PIPELINE_TRACE_LEVEL, json::Value &) {};

    return callMethods(this, "close", call, serializeTrace);
}

}  // namespace engine::store
